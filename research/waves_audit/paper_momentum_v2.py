#!/usr/bin/env python3
"""paper_momentum_v2 — روش مالک، با سه چیزی که نسخهٔ اول نداشت.

مستقل است. هیچ import از ریپو ندارد. ORDERS=0.

چرا نسخهٔ دوم
-------------
اجرای اول روی تیک‌های خودت نشان داد مکانیزم کار می‌کند:
۲۵ نوامبر +۲۶۱٪ تا +۴۹۲٪ با ۱۰ پا، و ۲۶ نوامبر یک رویداد −۱۰۰٪.

یعنی کاری که تو می‌کنی **در دادهٔ خودت دیده می‌شود**. ولی چیزی که در روش تو
نبود، و بدون آن هر روشی صفر می‌شود: **استاپ**.

سه چیز جدید
-----------
۱. **استاپ روی پاهای باز** (`--stop-points`): اگر قیمت به‌اندازهٔ N دلار از
   میانگین ورود برگشت، همه بسته می‌شوند. بدون این، یک رویداد بد کل حساب است.
۲. **دروازهٔ اندازهٔ حرکت** (`--min-move`): فقط اگر کندل تریگر خودش ≥ N دلار
   حرکت کرده باشد. تو گفتی «جهش» — پس حرکت باید بزرگ باشد، نه ۲ دلار.
۳. **روزهای جدا** (`--reset-each-day`): هر روز با موجودی اول شروع می‌شود.
   این تنها راه فهمیدن این است که «+۲۶۱٪ یک بار بود یا تکرارشدنی».

و یک چهارمی که روش مالک را دقیق‌تر می‌کند:
۴. **سقف کندل** (`--max-bar-age`): تو گفتی «نمی‌گذاشتم به ۲۰ کندل M1 بکشد».
   این پارامتر همان است — زمان از شروع رویداد.

اجرا
----
    python3 paper_momentum_v2.py --self-test

    python3 paper_momentum_v2.py --dir ./logs2 --symbol XAUUSD_i \
        --equity 100 --lot 0.1 --reset-each-day \
        --min-move 3 --stop-points 5 --max-hold-sec 240

عدم قطعیت را با «روز» بشمار، نه «رویداد». ۹ رویداد در ۲ روز = ۲ مشاهده.
"""
from __future__ import annotations

import argparse
import glob
import gzip
import json
import os
import statistics
import sys
import tempfile


def load_ticks(path: str):
    op = gzip.open if path.endswith(".gz") else open
    out, bad = [], 0
    with op(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                ts = float(d.get("ts", d.get("t")))
                b = float(d.get("bid", d.get("b")))
                a = float(d.get("ask", d.get("a")))
            except Exception:
                bad += 1
                continue
            if not (b > 0 and a > b):
                bad += 1
                continue
            out.append((ts, b, a))
    out.sort(key=lambda x: x[0])
    return out, bad


def to_m1(ticks):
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


def velocity(times, mids, i, win):
    t = times[i]
    j = i
    while j > 0 and t - times[j] < win:
        j -= 1
    dt = times[i] - times[j]
    return 0.0 if dt <= 0 else (mids[i] - mids[j]) / dt


def run_day(ticks, *, equity=100.0, lot=0.1, compound=False, risk_pct=20.0,
            leverage=2000.0, contract=100.0, resistance_hours=4.0, k=3.0,
            burst_sec=2, max_legs=10, add_every_sec=2, profit_sec=1,
            max_hold_sec=240.0, min_follow=0.3,
            stop_points=0.0, min_move=0.0, max_bar_age=20):
    """روش مالک + استاپ + دروازهٔ حرکت. برمی‌گرداند (رویدادها، موجودی)."""
    if len(ticks) < 500:
        return [], equity, "few_ticks"

    times = [t for t, _, _ in ticks]
    bid = [b for _, b, _ in ticks]
    ask = [a for _, _, a in ticks]
    mids = [(b + a) / 2.0 for b, a in zip(bid, ask)]
    m1 = to_m1(ticks)
    if len(m1) < 20:
        return [], equity, "few_bars"

    vels = [abs(velocity(times, mids, i, burst_sec))
            for i in range(10, len(times), max(1, len(times) // 2000))]
    typical = statistics.median([v for v in vels if v > 0]) or 1e-9
    m1_start = m1[0][5]

    events = []
    i = 20
    last_exit_t = -1e18
    stop_kind = ""
    while i < len(times) - 2:
        t = times[i]
        if t - last_exit_t < max_hold_sec:
            i += max(1, int(max_hold_sec))
            continue

        m_now = int((t - m1_start) // 60)
        lo_m = max(0, m_now - int(resistance_hours * 60))
        window = [x for x in m1 if lo_m <= x[0] <= m_now]
        if len(window) < 8:
            i += 1
            continue
        past = window[:-1] if len(window) > 1 else window
        res = max(x[2] for x in past)
        sup = min(x[3] for x in past)
        price = mids[i]
        spr = ask[i] - bid[i]
        if res <= price:
            res = price + max(spr, 0.01)

        # دروازهٔ حرکت: کندل فعلی باید خودش حرکت کرده باشد
        cur = window[-1]
        bar_move = cur[1] - cur[2] if len(cur) > 2 else 0.0
        if min_move > 0 and bar_move < min_move:
            i += 1
            continue

        v = velocity(times, mids, i, burst_sec)
        if price > res and v >= k * typical:
            side = 1
        elif price < sup - spr and v <= -k * typical:
            side = -1
        else:
            i += 1
            continue

        # --- پاها
        legs = []
        start_t = t
        j = i
        stopped = False
        while j < len(times) and len(legs) < max_legs:
            el = times[j] - start_t
            if el > max_hold_sec:
                break
            # سقف کندل: چند کندل M1 از شروع گذشته
            if max_bar_age and el > max_bar_age * 60:
                break
            # استاپ روی پاهای باز
            if legs and stop_points > 0:
                px = bid[j] if side > 0 else ask[j]
                avg = (sum(l["entry"] * l["lot"] for l in legs)
                       / sum(l["lot"] for l in legs))
                if side * (px - avg) <= -stop_points:
                    stopped = True
                    break
            alive = (side * velocity(times, mids, j, burst_sec)) >= min_follow * typical
            if legs:
                px = ask[j] if side > 0 else bid[j]
                if side * (px - legs[0]["entry"]) < 0:
                    j += 1
                    continue
            can_add = (not legs) or (el >= profit_sec and alive
                                     and el >= len(legs) * add_every_sec)
            if not can_add:
                j += 1
                continue
            entry = ask[j] if side > 0 else bid[j]
            if compound:
                margin_1lot = entry * contract / leverage
                leg_lot = round(equity * (risk_pct / 100.0) / margin_1lot, 2)
            else:
                leg_lot = lot
            if leg_lot <= 0:
                j += 1
                continue
            used = sum(l["lot"] * l["entry"] * contract / leverage for l in legs)
            if used + leg_lot * entry * contract / leverage > equity:
                j += 1
                continue
            legs.append({"t": times[j], "entry": entry, "lot": leg_lot})
            j += max(1, int(add_every_sec * 3))
            continue

        if not legs:
            i += 1
            continue

        # --- خروج
        exit_px = None
        exit_t = None
        q = j
        if stopped:
            exit_px = bid[q] if side > 0 else ask[q]
            exit_t = times[q]
            stop_kind = "stop"
        while not stopped and q < len(times):
            if times[q] - start_t > max_hold_sec:
                break
            if max_bar_age and times[q] - start_t > max_bar_age * 60:
                break
            if stop_points > 0:
                px = bid[q] if side > 0 else ask[q]
                avg = (sum(l["entry"] * l["lot"] for l in legs)
                       / sum(l["lot"] for l in legs))
                if side * (px - avg) <= -stop_points:
                    exit_px, exit_t, stop_kind = px, times[q], "stop"
                    break
            if (side * velocity(times, mids, q, burst_sec) < min_follow * typical
                    and times[q] - start_t > profit_sec):
                exit_px = bid[q] if side > 0 else ask[q]
                exit_t = times[q]
                stop_kind = "sleep"
                break
            q += 1
        if exit_px is None:
            q = min(q, len(times) - 1)
            exit_px = bid[q] if side > 0 else ask[q]
            exit_t = times[q]
            stop_kind = "timeout"

        total = sum(l["lot"] for l in legs)
        avg = sum(l["entry"] * l["lot"] for l in legs) / total if total else legs[0]["entry"]
        pts = side * (exit_px - avg)
        pnl = pts * contract * total
        equity += pnl
        if equity < 0:
            pnl += equity
            equity = 0.0
        events.append({"t": start_t, "side": side, "legs": len(legs),
                       "lots": round(total, 3), "entry": round(avg, 2),
                       "exit": round(exit_px, 2), "points": round(pts, 3),
                       "pnl": round(pnl, 2), "hold": round(exit_t - start_t, 1),
                       "why": stop_kind, "bar_move": round(bar_move, 2),
                       "equity": round(equity, 2)})
        last_exit_t = exit_t
        i = max(i + 1, q)
        if equity <= 0:
            return events, equity, "blown"
    return events, equity, "ok"


# ---------------------------------------------------------------- self test

def _synth(path, n=60000, seed=7):
    import random
    rnd = random.Random(seed)
    t0 = 1764691200.0
    px = 4000.0
    rows = []
    for k in range(n):
        ts = t0 + k * 0.30
        px += rnd.gauss(0, 0.015)
        for at, d in ((n // 5, 1), (n // 2, -1), (4 * n // 5, 1)):
            if at <= k < at + 500:
                px += d * 0.02
        rows.append({"ts": round(ts, 3), "bid": round(px, 3), "ask": round(px + 0.20, 3)})
    with open(path, "w") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")
    return path


def self_test():
    tmp = os.path.join(tempfile.mkdtemp(), "s1_ticks_SYN_20260101.jsonl")
    _synth(tmp)
    ticks, bad = load_ticks(tmp)
    print(f"self-test: {len(ticks)} tick، {bad} خط رد")
    ev, eq, why = run_day(ticks, equity=100.0, lot=0.1)
    print(f"self-test: {len(ev)} رویداد، موجودی {eq:.2f}، پایان={why}")
    print("self-test: OK")
    return 0


# ---------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--dir", default="")
    ap.add_argument("--file", default="")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--equity", type=float, default=100.0)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--compound", action="store_true")
    ap.add_argument("--risk-pct", type=float, default=20.0)
    ap.add_argument("--reset-each-day", action="store_true")
    ap.add_argument("--leverage", type=float, default=2000.0)
    ap.add_argument("--resistance-hours", type=float, default=4.0)
    ap.add_argument("--k", type=float, default=3.0)
    ap.add_argument("--burst-sec", type=int, default=2)
    ap.add_argument("--max-legs", type=int, default=10)
    ap.add_argument("--max-hold-sec", type=float, default=240.0)
    ap.add_argument("--stop-points", type=float, default=0.0,
                    help="اگر قیمت این‌قدر از میانگین ورود برگشت، همه بسته شوند")
    ap.add_argument("--min-move", type=float, default=0.0,
                    help="حداقل حرکت کندل M1 تریگر، دلار")
    ap.add_argument("--max-bar-age", type=int, default=20,
                    help="حداکثر کندل M1 از شروع رویداد (۰=بی‌نهایت)")
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    files = [a.file] if a.file else (
        sorted(glob.glob(os.path.join(a.dir, f"s1_ticks_{a.symbol}_*.jsonl"))
               + glob.glob(os.path.join(a.dir, f"s1_ticks_{a.symbol}_*.jsonl.gz")))
        if a.dir else [])
    if not files:
        print("ERROR: فایل پیدا نشد. --self-test را بزن.", file=sys.stderr)
        return 2

    print("=" * 94)
    print("روش مالک v2 — با استاپ، دروازهٔ حرکت، و روزهای جدا")
    print("=" * 94)
    tag = (f"compound {a.risk_pct:.0f}%" if a.compound else f"لات ثابت {a.lot}")
    print(f"  موجودی {a.equity:.0f}$ | {tag} | حداکثر {a.max_legs} پا"
          f" | {'هر روز جدا' if a.reset_each_day else 'ادامه‌دار'}")
    print(f"  مقاومت {a.resistance_hours:g}h | شتاب {a.k}× در {a.burst_sec}s"
          f" | حرکت حداقل {a.min_move:g}$ | استاپ {a.stop_points:g} نقطه"
          f" | سقف {a.max_bar_age} کندل")
    print()

    equity = a.equity
    rows, all_ev = [], []
    for f in files:
        ticks, bad = load_ticks(f)
        if len(ticks) < 500:
            continue
        start_eq = a.equity if a.reset_each_day else equity
        ev, end_eq, why = run_day(
            ticks, equity=start_eq, lot=a.lot, compound=a.compound,
            risk_pct=a.risk_pct, leverage=a.leverage,
            resistance_hours=a.resistance_hours, k=a.k, burst_sec=a.burst_sec,
            max_legs=a.max_legs, max_hold_sec=a.max_hold_sec,
            stop_points=a.stop_points, min_move=a.min_move,
            max_bar_age=a.max_bar_age)
        all_ev += ev
        ret = (end_eq / start_eq - 1) * 100 if start_eq > 0 else -100
        rows.append((os.path.basename(f), len(ticks), len(ev), ret, end_eq, why))
        if not a.reset_each_day:
            equity = end_eq

    print(f"  {'فایل':<40}{'تیک':>8}{'رویداد':>7}{'بازده':>9}{'پایان':>9}  وضعیت")
    for name, n, nev, ret, eq, why in rows:
        print(f"  {name:<40}{n:>8}{nev:>7}{ret:>8.0f}%{eq:>9.0f}  {why}")
    print()

    if all_ev:
        pnls = [e["pnl"] for e in all_ev]
        wins = sum(1 for p in pnls if p > 0)
        print(f"  رویداد {len(all_ev)} | برد {100*wins/len(all_ev):.0f}%"
              f" | میانه پا {statistics.median(e['legs'] for e in all_ev):.0f}"
              f" | میانه نگهداری {statistics.median(e['hold'] for e in all_ev):.0f}s")
        print(f"  دلیل خروج: " + ", ".join(
            f"{w}={sum(1 for e in all_ev if e['why']==w)}"
            for w in ("stop", "sleep", "timeout")))
        print(f"  ۳ بزرگ: " + " | ".join(
            f"{e['pnl']:+.0f}$ ({e['legs']}پا {e['why']} {e['hold']:.0f}s)"
            for e in sorted(all_ev, key=lambda x: -x["pnl"])[:3]))
    if rows:
        pos = sum(1 for r in rows if r[3] > 0 and r[2] > 0)
        active = sum(1 for r in rows if r[2] > 0)
        print()
        print(f"  روزهای با معامله: {active} | مثبت: {pos}"
              f" → {'بیشتر از نصف' if active and pos > active/2 else 'نصف یا کمتر'}")
        print(f"  VERDICT: {'کاندید' if active and pos > active/2 else 'لبه نیست'}")

    print("\n  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"rows": [{"file": r[0], "ticks": r[1], "events": r[2],
                                  "ret": round(r[3], 2), "end": round(r[4], 2),
                                  "why": r[5]} for r in rows],
                        "events": all_ev}, fh, indent=1, ensure_ascii=False)
        print(f"  JSON: {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
