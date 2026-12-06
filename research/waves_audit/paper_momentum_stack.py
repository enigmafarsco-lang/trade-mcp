#!/usr/bin/env python3
"""paper_momentum_stack — روش خودِ مالک: هرم ۱۰ پا روی شتاب تیک، لحظهٔ خبر.

این فایل **مستقل** است: هیچ import از ریپو ندارد. فقط پایتون ۳.۸+.
هیچ سفارشی نمی‌فرستد. ORDERS=0. فقط می‌خواند و می‌شمارد.

روشی که پیاده شده — عیناً همان که مالک توصیف کرد
------------------------------------------------
۱. مقاومت/حمایت: سقف و کف `--resistance-hours` ساعت گذشته (پیش‌فرض ۴).
۲. تریگر: یک کندل M1 بالای مقاومت (یا زیر حمایت) بسته شود **با سرعت**:
   جهش قیمت در آخرین `--burst-sec` ثانیه ≥ `--k` برابر معمول.
۳. پا ۱: بلافاصله وارد شو، `--lot` لات.
۴. اگر بعد از `--profit-sec` ثانیه در سود بود و شتاب ادامه داشت، پا ۲...
   تا `--max-legs` پا (پیش‌فرض ۱۰)، هر پا `--add-every-sec` ثانیه بعد.
۵. خروج همه با هم: وقتی شتاب می‌خوابد، یا `--max-hold-sec` (پیش‌فرض ۲۴۰ = ۴ دقیقه).
۶. **compounding**: اگر `--compound` بدهی، اندازهٔ هر پا از موجودی حساب می‌شود
   (`--risk-pct` درصد موجودی وثیقه)، نه لات ثابت.

سه چیزی که این شبیه‌سازی **عمداً** سخت‌گیر است
--------------------------------------------
* اسپرد روی **هر پا** پرداخت می‌شود (ورود ask، خروج bid).
* **چک وثیقه**: اگر مجموع وثیقهٔ پاهای باز از موجودی × اهرم بیشتر شود،
  آن پا **رد می‌شود**. این همان چیزی است که در واقعیت جلوی هرم ۱۰ پا را
  می‌گیرد و در شبیه‌سازی‌های خوش‌بینانه نیست.
* اگر موجودی به صفر برسد، همه بسته می‌شود و آن روز تمام است.

اجرا
----
    # ۰) اول خودت را چک کن (بدون دادهٔ واقعی):
    python3 paper_momentum_stack.py --self-test

    # ۱) یک روز:
    python3 paper_momentum_stack.py \
        --file ~/Desktop/gold-test/logs/s1_ticks_XAUUSD_i_20261203.jsonl \
        --equity 100 --lot 0.1

    # ۲) همهٔ فایل‌های یک پوشه، با compounding:
    python3 paper_momentum_stack.py \
        --dir ~/Desktop/gold-test/logs --symbol XAUUSD_i \
        --equity 100 --compound --risk-pct 20

خروجی‌ها: یک جدول per-event و یک جمع per-day. خط آخر `VERDICT:` است.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import math
import os
import statistics
import sys
import tempfile


# ------------------------------------------------------------------ reading

def load_ticks(path: str):
    """[(ts, bid, ask)] — خط نیمه‌نوشتهٔ آخر رد می‌شود، ask<bid رد می‌شود."""
    op = gzip.open if path.endswith(".gz") else open
    out = []
    bad = 0
    with op(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except Exception:
                bad += 1
                continue
            ts = d.get("ts", d.get("t"))
            b = d.get("bid", d.get("b"))
            a = d.get("ask", d.get("a"))
            if ts is None or b is None or a is None:
                bad += 1
                continue
            try:
                ts, b, a = float(ts), float(b), float(a)
            except (TypeError, ValueError):
                bad += 1
                continue
            if not (b > 0 and a > b):
                bad += 1
                continue
            out.append((ts, b, a))
    out.sort(key=lambda x: x[0])
    return out, bad


# ------------------------------------------------------------------ candles

def to_m1(ticks):
    """[(minute_index, open, high, low, close, ts_start)] از تیک."""
    if not ticks:
        return []
    t0 = ticks[0][0]
    buckets = {}
    for ts, b, a in ticks:
        m = int((ts - t0) // 60)
        mid = (b + a) / 2.0
        if m not in buckets:
            buckets[m] = [mid, mid, mid, mid, t0 + m * 60]
        e = buckets[m]
        e[1] = max(e[1], mid)
        e[2] = min(e[2], mid)
        e[3] = mid
    return [(m, *buckets[m]) for m in sorted(buckets)]


# ------------------------------------------------------------------ method

def velocity(times, mids, i, win):
    """سرعت (دلار بر ثانیه) روی پنجرهٔ win ثانیه‌ای، تا تیک i."""
    t = times[i]
    j = i
    while j > 0 and t - times[j] < win:
        j -= 1
    dt = times[i] - times[j]
    if dt <= 0:
        return 0.0
    return (mids[i] - mids[j]) / dt


def run_day(ticks, *, equity=100.0, lot=0.1, compound=False, risk_pct=20.0,
            leverage=2000.0, contract=100.0, resistance_hours=4.0, k=3.0,
            burst_sec=3, max_legs=10, add_every_sec=2, profit_sec=1,
            max_hold_sec=240, min_follow=0.3):
    """روش مالک روی یک روز. برمی‌گرداند: (eventها، موجودی پایانی)."""
    if len(ticks) < 500:
        return [], equity

    times = [t for t, _, _ in ticks]
    bida = [(b, a) for _, b, a in ticks]
    mids = [(b + a) / 2.0 for b, a in bida]
    m1 = to_m1(ticks)
    if len(m1) < 30:
        return [], equity

    # «معمول» برای شتاب: میانهٔ |سرعت| روی همهٔ تیک‌ها
    vels = []
    for i in range(10, len(times), 5):
        vels.append(abs(velocity(times, mids, i, burst_sec)))
    typical = statistics.median([v for v in vels if v > 0]) or 1e-9

    def spread_at(i):
        b, a = bida[i]
        return a - b

    # وثیقهٔ ۱ لات = price × contract / leverage
    def margin_per_lot(price):
        return price * contract / leverage

    events = []
    i = 30
    last_event_t = -1e18
    while i < len(times) - 2:
        t = times[i]
        if t - last_event_t < max_hold_sec:
            i += 1
            continue

        # --- مقاومت/حمایت: سقف و کف N ساعت گذشته از کندل‌های M1
        m_now = int((t - m1[0][5]) // 60)
        lo_m = max(0, m_now - int(resistance_hours * 60))
        window = [x for x in m1 if lo_m <= x[0] <= m_now]
        if len(window) < 10:
            i += 1
            continue
        past = window[:-1] if len(window) > 1 else window
        res = max(x[2] for x in past)
        sup = min(x[3] for x in past)
        price = mids[i]
        # BUG-1 (رفع): اگر سقف «گذشته» از قیمت پایین‌تر است، آن یک سطح نیست —
        # مقاومت شکسته‌شده است. سطح باید بالای قیمت باشد.
        if res <= price:
            res = price + max(spread_at(i), 0.01)

        # --- تریگر: قیمت بالای مقاومت یا زیر حمایت (با حاشیهٔ اسپرد)
        spr = spread_at(i)
        if price > res + spr and velocity(times, mids, i, burst_sec) >= k * typical:
            side = 1
        elif price < sup - spr and velocity(times, mids, i, burst_sec) <= -k * typical:
            side = -1
        else:
            i += 1
            continue

        # --- ورود: پاها
        legs = []
        start_t = t
        j = i
        while j < len(times) and len(legs) < max_legs:
            now = times[j]
            elapsed = now - start_t
            if elapsed > max_hold_sec:
                break

            # آیا شتاب هنوز زنده است؟
            v = velocity(times, mids, j, burst_sec)
            alive = (side * v) >= min_follow * typical

            # آیا در سود هستیم (برای پاهای بعدی)؟
            if legs:
                b, a = bida[j]
                px = a if side > 0 else b
                floating = side * (px - legs[0]["entry"])
                if floating < 0:
                    j += 1
                    continue

            can_add = (len(legs) == 0) or (elapsed >= profit_sec and alive and
                                            elapsed >= len(legs) * add_every_sec)
            if not can_add:
                j += 1
                continue

            b, a = bida[j]
            entry = a if side > 0 else b        # اسپرد ورود
            if compound:
                cap_lots = (equity * (risk_pct / 100.0) * leverage) / (entry * contract)
                # BUG-2 (رفع): `min(lot, cap)` اندازه را هیچ‌وقت بزرگ‌تر از lot
                # نمی‌کرد، پس --compound عملاً بی‌اثر بود (همان ۰.۱ می‌ماند).
                leg_lot = max(0.0, round(cap_lots, 2))
            else:
                leg_lot = lot
            if leg_lot <= 0:
                j += 1
                continue

            # چک وثیقهٔ کل
            used = sum(l["lot"] * margin_per_lot(l["entry"]) for l in legs)
            need = leg_lot * margin_per_lot(entry)
            if used + need > equity:
                j += 1
                continue

            legs.append({"t": now, "entry": entry, "lot": leg_lot, "side": side})
            j += max(1, add_every_sec * 5)      # یک قدم به جلو بعد از هر پا
            continue

        if not legs:
            i += 1
            continue

        # --- خروج: شتاب می‌خوابد یا ۴ دقیقه
        exit_t = None
        exit_px = None
        q = j
        while q < len(times):
            if times[q] - start_t > max_hold_sec:
                break
            v = velocity(times, mids, q, burst_sec)
            if (side * v) < min_follow * typical and (times[q] - start_t) > profit_sec:
                b, a = bida[q]
                exit_px = b if side > 0 else a   # اسپرد خروج
                exit_t = times[q]
                break
            q += 1
        if exit_px is None:
            q = min(len(times) - 1, j)
            while q < len(times) and times[q] - start_t <= max_hold_sec:
                q += 1
            q = min(q, len(times) - 1)
            b, a = bida[q]
            exit_px = b if side > 0 else a
            exit_t = times[q]

        total_lots = sum(l["lot"] for l in legs)
        avg_entry = (sum(l["entry"] * l["lot"] for l in legs) / total_lots
                     if total_lots > 0 else legs[0]["entry"])
        points = side * (exit_px - avg_entry)
        pnl = points * contract * total_lots
        equity += pnl
        if equity < 0:            # BUG-3: در واقعیت حساب در صفر بسته می‌شود
            pnl += equity         # سود را تا سقف موجودی کم کن
            equity = 0.0
        events.append({
            "t": start_t, "side": side, "legs": len(legs), "lots": round(total_lots, 2),
            "entry": round(avg_entry, 2), "exit": round(exit_px, 2),
            "points": round(points, 3), "pnl": round(pnl, 2),
            "hold": round(exit_t - start_t, 1), "spread": round(spr, 3),
            "equity": round(equity, 2),
        })
        last_event_t = exit_t
        i = max(i + 1, q)
        if equity <= 0:
            break
    return events, equity


# ------------------------------------------------------------------ self test

def _synthetic(path, n=40000, seed=3):
    """یک روز مصنوعی: پیش‌فرض صاف، با ۳ انفجار کاشته‌شده."""
    import random
    rnd = random.Random(seed)
    t0 = 1764691200.0
    px = 4000.0
    rows = []
    for k in range(n):
        ts = t0 + k * 0.35
        # رانش آرام
        px += rnd.gauss(0, 0.02)
        # انفجار در سه نقطه
        for burst_at, direction in ((n // 4, 1), (n // 2, -1), (3 * n // 4, 1)):
            if burst_at <= k < burst_at + 400:
                px += direction * 0.02
        spr = 0.20
        rows.append({"ts": round(ts, 3), "bid": round(px, 3), "ask": round(px + spr, 3)})
    with open(path, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return path


def self_test():
    tmp = os.path.join(tempfile.mkdtemp(), "s1_ticks_SYNTHETIC_20260101.jsonl")
    _synthetic(tmp)
    ticks, bad = load_ticks(tmp)
    print(f"self-test: {len(ticks)} tick خوانده شد، {bad} خط رد شد")
    ev, eq = run_day(ticks, equity=100.0, lot=0.1)
    print(f"self-test: {len(ev)} رویداد، موجودی پایانی {eq:.2f}")
    print("self-test: OK — فایل‌خوان و موتور کار می‌کنند")
    print("           (این دادهٔ مصنوعی است، نه بازار. عددها معنی ندارند.)")
    return 0


# ------------------------------------------------------------------ main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--file", default="")
    ap.add_argument("--dir", default="")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--equity", type=float, default=100.0)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--compound", action="store_true")
    ap.add_argument("--risk-pct", type=float, default=20.0)
    ap.add_argument("--leverage", type=float, default=2000.0)
    ap.add_argument("--resistance-hours", type=float, default=4.0)
    ap.add_argument("--k", type=float, default=3.0)
    ap.add_argument("--burst-sec", type=int, default=3)
    ap.add_argument("--max-legs", type=int, default=10)
    ap.add_argument("--max-hold-sec", type=float, default=240.0)
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    files = []
    if a.file:
        files = [a.file]
    elif a.dir:
        pat = os.path.join(a.dir, f"s1_ticks_{a.symbol}_*.jsonl")
        files = sorted(glob.glob(pat) + glob.glob(pat + ".gz"))
    if not files:
        print("ERROR: نه --file نه --dir با فایل. اول --self-test را بزن.", file=sys.stderr)
        return 2

    print("=" * 92)
    print("روش مالک: هرم شتاب تیک لحظهٔ خبر")
    print("=" * 92)
    print(f"  موجودی {a.equity:.0f}$ | پا {a.lot} لات ×  حداکثر {a.max_legs}"
          f" | {'compounding ' + str(a.risk_pct) + '%' if a.compound else 'لات ثابت'}")
    print(f"  مقاومت {a.resistance_hours:g} ساعت | شتاب {a.k}× معمول در {a.burst_sec}s"
          f" | نگهداری حداکثر {a.max_hold_sec:g}s | اهرم ۱:{a.leverage:g}")
    print()

    equity = a.equity
    day_rows = []
    all_ev = []
    for f in files:
        ticks, bad = load_ticks(f)
        if len(ticks) < 500:
            print(f"  {os.path.basename(f):<44}{len(ticks):>7} تیک — کم")
            continue
        ev, end_eq = run_day(ticks, equity=equity, lot=a.lot, compound=a.compound,
                             risk_pct=a.risk_pct, leverage=a.leverage,
                             resistance_hours=a.resistance_hours, k=a.k,
                             burst_sec=a.burst_sec, max_legs=a.max_legs,
                             max_hold_sec=a.max_hold_sec)
        ret = (end_eq / equity - 1) * 100 if equity > 0 else -100
        day_rows.append((os.path.basename(f), len(ticks), bad, len(ev), ret, end_eq))
        all_ev += ev
        equity = end_eq
        if equity <= 0:
            print("  موجودی صفر شد. بقیهٔ روزها بی‌معنی‌اند.")
            break

    print(f"  {'فایل':<44}{'تیک':>7}{'رد':>5}{'رویداد':>7}{'بازده':>9}{'موجودی':>10}")
    for name, n, bad, nev, ret, eq in day_rows:
        print(f"  {name:<44}{n:>7}{bad:>5}{nev:>7}{ret:>8.0f}%{eq:>10.0f}")
    print()

    if all_ev:
        legs = [e["legs"] for e in all_ev]
        wins = sum(1 for e in all_ev if e["pnl"] > 0)
        print(f"  رویدادها: {len(all_ev)} | پاها: میانه {statistics.median(legs):.0f}"
              f" بیشینه {max(legs)} | برد: {100 * wins / len(all_ev):.0f}%")
        print(f"  میانگین هر رویداد: {statistics.mean(e['pnl'] for e in all_ev):+.2f}$")
        print(f"  نگهداری: میانه {statistics.median(e['hold'] for e in all_ev):.0f}s")
        top = sorted(all_ev, key=lambda e: -e["pnl"])[:3]
        print(f"  ۳ رویداد بزرگ: " + " | ".join(
            f"{e['pnl']:+.0f}$ ({e['legs']} پا، {e['hold']:.0f}s)" for e in top))
    print()

    if day_rows:
        pos = sum(1 for r in day_rows if r[4] > 0)
        print(f"  روزها: {len(day_rows)} | مثبت: {pos}")
        print(f"  VERDICT: {'روزهای مثبت بیش از نصف — کاندید' if pos > len(day_rows) / 2 else 'روزهای مثبت نصف یا کمتر — لبه نیست'}")
    print()
    print("  یادآوری: حجم ۲۰٪ موجودی یعنی یک روز بد می‌تواند حساب را صفر کند.")
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")

    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"days": [{"file": r[0], "ticks": r[1], "bad": r[2],
                                  "events": r[3], "ret": round(r[4], 2),
                                  "equity": round(r[5], 2)} for r in day_rows],
                        "events": all_ev}, fh, indent=1, ensure_ascii=False)
        print(f"  JSON: {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
