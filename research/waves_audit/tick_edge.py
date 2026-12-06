#!/usr/bin/env python3
"""tick_edge — آیا در ثانیه‌ها لبه هست؟ روی تیک واقعی خودت.

این تنها آزمونی است که روش تو را در حوزه‌ای می‌سنجد که در آن پول درآوردی.

سؤال
----
بعد از هر تریگر (شکست سطح + شتاب)، قیمت در ۱، ۲، ۵، ۱۰، ۳۰، ۶۰ و ۱۲۰
**ثانیه** بعد کجاست؟ و آن حرکت چند برابر اسپرد است؟

اگر «سرعت تیک» همان چیزی باشد که تو دیدی، باید اینجا دیده شود:
حرکت Signed مثبت و بزرگ در برابر اسپرد، در ۱ تا ۵ ثانیه.

اگر اینجا هم صفر بود، پس آن چیزی که تو دیدی یا
  الف) با چشم و روی چارت بوده، نه در ماشین (کمی امکان‌پذیر)،
  ب) یا فقط در چند خبر خاص بوده و نه در کل روز،
  ج) یا اسپرد در آن لحظه‌ها آن‌قدر باز می‌شده که CFD نشان نمی‌دهد.

اجرا
----
    python3 tick_edge.py --dir ./logs2 --symbol XAUUSD_i
    python3 tick_edge.py --dir ./logs2 --symbol XAUUSD_i --k 2 --min-range 2

ORDRES=0. هیچ سفارشی فرستاده نمی‌شود.
"""
from __future__ import annotations

import argparse
import bisect
import glob
import gzip
import json
import os
import statistics
import sys


HORIZONS = (1, 2, 3, 5, 10, 30, 60, 120)


def load_ticks(path):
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


def velocity(times, mids, i, win):
    j = bisect.bisect_left(times, times[i] - win)
    if j >= i:
        j = i - 1
    if j < 0:
        return 0.0
    dt = times[i] - times[j]
    return 0.0 if dt <= 0 else (mids[i] - mids[j]) / dt


def analyse(ticks, *, look_hours=4.0, k=3.0, burst=2.0, min_range=0.0,
            cooldown=30.0):
    n = len(ticks)
    if n < 500:
        return None
    times = [t for t, _, _ in ticks]
    bid = [b for _, b, _ in ticks]
    ask = [a for _, _, a in ticks]
    mids = [(b + a) * 0.5 for b, a in zip(bid, ask)]

    t0 = times[0]
    bar = [int((t - t0) // 60.0) for t in times]
    nb = bar[-1] + 1
    bh = [0.0] * nb
    bl = [1e18] * nb
    for m, mid in zip(bar, mids):
        if mid > bh[m]:
            bh[m] = mid
        if mid < bl[m]:
            bl[m] = mid

    step = max(1, n // 1200)
    tv = [abs(velocity(times, mids, i, burst))
          for i in range(20, n, step)]
    tv = [x for x in tv if x > 0]
    if not tv:
        return None
    typical = statistics.median(tv)

    look = max(2, int(look_hours * 60))
    rows = []
    i = 30
    next_free = 0.0
    while i < n - 1:
        if times[i] < next_free:
            i += 1
            continue
        m = bar[i]
        lo = max(0, m - look)
        hi = max(1, m)
        if hi - lo < 8:
            i += 1
            continue
        res = max(bh[lo:hi])
        sup = min(bl[lo:hi])
        price = mids[i]
        spr = ask[i] - bid[i]
        if min_range > 0:
            prev = bar[i] - 1
            if prev < 0 or (bh[prev] - bl[prev]) < min_range:
                i += 1
                continue
        v = velocity(times, mids, i, burst)
        if price > res and v >= k * typical:
            side = 1
        elif price < sup - spr and v <= -k * typical:
            side = -1
        else:
            i += 1
            continue

        entry = ask[i] if side > 0 else bid[i]
        rec = {"t": times[i], "side": side, "spread": spr,
               "v_over": v / typical}
        ok = True
        for hz in HORIZONS:
            j = bisect.bisect_left(times, times[i] + hz)
            if j >= n:
                ok = False
                break
            mark = bid[j] if side > 0 else ask[j]   # خروج با اسپرد
            rec[hz] = side * (mark - entry)
        if ok:
            rows.append(rec)
        next_free = times[i] + cooldown

    return {"rows": rows, "typical": typical, "n_ticks": n,
            "spread_med": statistics.median(r["spread"] for r in rows)
            if rows else 0.0}


def report(res, name, min_n=10):
    if not res:
        print(f"  {name}: دادهٔ کافی نبود")
        return
    rows = res["rows"]
    print(f"  {name}  ({res['n_ticks']:,} تیک، {res['typical']:.4f}$/s معمول)")
    if not rows:
        print("    هیچ تریگری نبود")
        return
    print(f"    تریگر {len(rows)} | اسپرد میانه {res['spread_med']:.2f}$")
    print(f"    {'ثانیه':>6}{'میانه':>10}{'میانگین':>10}{'٪ مثبت':>8}"
          f"{'t':>7}{'÷ اسپرد':>10}")
    for hz in HORIZONS:
        v = [r[hz] for r in rows]
        mean = statistics.fmean(v)
        med = statistics.median(v)
        pos = 100.0 * sum(1 for x in v if x > 0) / len(v)
        sd = statistics.pstdev(v) if len(v) > 1 else 0.0
        t = mean / (sd / len(v) ** 0.5) if sd > 0 else 0.0
        ratio = mean / res["spread_med"] if res["spread_med"] else 0.0
        star = " *" if abs(t) >= 2 else ""
        print(f"    {hz:>6}{med:>10.2f}{mean:>10.2f}{pos:>7.0f}%"
              f"{t:>7.2f}{ratio:>10.2f}{star}")
    print()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--look-hours", type=float, default=4.0)
    ap.add_argument("--k", type=float, default=3.0)
    ap.add_argument("--burst-sec", type=float, default=2.0)
    ap.add_argument("--min-range", type=float, default=0.0)
    ap.add_argument("--cooldown", type=float, default=30.0)
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    files = sorted(glob.glob(os.path.join(a.dir, f"s1_ticks_{a.symbol}_*.jsonl")))
    if not files:
        print("ERROR: فایل تیک پیدا نشد.", file=sys.stderr)
        return 2

    print("=" * 80)
    print("آیا در ثانیه‌ها لبه هست؟ — تیک واقعی")
    print("=" * 80)
    print(f"  سطح {a.look_hours:g}h | شتاب {a.k}× در {a.burst_sec:g}s"
          f" | رنج حداقل {a.min_range:g}$ | فاصله {a.cooldown:g}s")
    print()

    all_rows = []
    for f in files:
        ticks, bad = load_ticks(f)
        if len(ticks) < 500:
            continue
        r = analyse(ticks, look_hours=a.look_hours, k=a.k,
                    burst=a.burst_sec, min_range=a.min_range,
                    cooldown=a.cooldown)
        if r:
            report(r, os.path.basename(f))
            all_rows += r["rows"]

    if len(files) > 1 and all_rows:
        print("=" * 80)
        print(f"  جمع همه: {len(all_rows)} تریگر")
        print(f"  {'ثانیه':>6}{'میانه':>10}{'میانگین':>10}{'٪ مثبت':>8}{'t':>7}")
        for hz in HORIZONS:
            v = [r[hz] for r in all_rows]
            mean = statistics.fmean(v)
            med = statistics.median(v)
            pos = 100.0 * sum(1 for x in v if x > 0) / len(v)
            sd = statistics.pstdev(v) if len(v) > 1 else 0.0
            t = mean / (sd / len(v) ** 0.5) if sd > 0 else 0.0
            star = " *" if abs(t) >= 2 else ""
            print(f"    {hz:>6}{med:>10.2f}{mean:>10.2f}{pos:>7.0f}%"
                  f"{t:>7.2f}{star}")
        print()
        print("  * = معنادار آماری (|t| ≥ ۲). ولی حتی معنادار هم اگر ÷ اسپرد"
              "\n    کمتر از ۱ باشد، بعد از هزینهٔ واقعی خبر سود نمی‌دهد.")

    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump(all_rows[:3000], fh, indent=1, ensure_ascii=False)
        print(f"  JSON: {a.json}")

    print("\n  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
