#!/usr/bin/env python3
"""news_straddle.py — اگر جهت را نمی‌دانی ولی زمان را می‌دانی.

منطق
----
`news_focus.py` نشان داد در کندل ۱۳:۳۰ جهت **قابل استخراج نیست**
(هر سه ورود، کنترل بازگشت هم مثبت، t<2).

ولی `news_clock.py` نشان داد زمان **هست و قوی است**:
رنج ۱۳:۳۰ میانگین ۹.۶۶$ در برابر ۲.۱۶$، و ۱۲٪ موارد ≥ ۲۰$.

پس بازی درست: **دو طرفه**. سفارش خرید بالای رنج و سفارش فروش پایین آن،
یکی که دیرتر پر شد لغو شود. این «استرادل» است و به جهت نیاز ندارد.

دو نسخه
------
  ۱. **breakout**: سفارش در O±d، حد ضرر s، حد سود t
  ۲. **both-open**: هر دو طرف market در open، با حد ضرر — چون بعد از
     خبر قیمت هر دو طرف را می‌بیند و دامنه بزرگ است

اجرا
----
    python3 news_straddle.py --m1 data/gold_m1_3month.csv
    python3 news_straddle.py --m1 data/gold_m1_3month.csv --grid
"""
from __future__ import annotations

import argparse
import itertools
import statistics
from datetime import datetime, timezone

import numpy as np


def load_m1(path):
    import csv
    ts, o, h, l, c = [], [], [], [], []
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        head = [x.strip().lower() for x in next(rd, [])]
        first = next(rd, None)
        if first is None:
            raise SystemExit("فایل خالی است")

        def f(x):
            try:
                return float(x)
            except Exception:
                return None

        probe = head.index("open") if "open" in head else 2
        oi = None
        for i in range(probe, len(first) - 3):
            if all(f(first[i + k]) is not None for k in range(4)):
                oi = i
                break
        for a in [first] + list(rd):
            v = [f(a[oi + k]) for k in range(4)]
            t = f(a[0])
            if t is None or None in v:
                continue
            ts.append(t); o.append(v[0]); h.append(v[1]); l.append(v[2]); c.append(v[3])
    return (np.array(ts), np.array(o), np.array(h),
            np.array(l), np.array(c))


def one_event(o1, h1, l1, c1, *, trig, sl, tp, spread, max_bars,
              contract=100.0, lot=0.1):
    """یک رویداد استرادل.

    کندل ۰ = کندل خبر. از کندل ۱ به بعد منتظر پر شدن یکی از دو سفارش
    می‌مانیم (بالای O+trig خرید، پایین O-trig فروش).
    """
    for j in range(1, len(o1)):
        side = 0
        entry = 0.0
        # BUG-8: اگر کندل با گپ از قیمت تریگر باز شود، پر شدن واقعی روی
        # open است، نه روی تریگر. بدون این، سود خیالی ساخته می‌شود.
        up, dn = o1[0] + trig, o1[0] - trig
        if o1[j] > up:                    # گپ بالای تریگر خرید
            side, entry = 1, o1[j] + spread / 2.0
        elif o1[j] < dn:                  # گپ زیر تریگر فروش
            side, entry = -1, o1[j] - spread / 2.0
        elif h1[j] >= up:
            side, entry = 1, up + spread / 2.0
        elif l1[j] <= dn:
            side, entry = -1, dn - spread / 2.0
        if side == 0:
            continue
        stop = entry - side * sl
        target = entry + side * tp
        for k in range(j, min(len(o1), j + max_bars)):
            if side > 0:
                if l1[k] <= stop:
                    return (stop - spread / 2.0 - entry) * contract * lot, "sl"
                if h1[k] >= target:
                    return (target - spread / 2.0 - entry) * contract * lot, "tp"
            else:
                if h1[k] >= stop:
                    return (entry - (stop + spread / 2.0)) * contract * lot, "sl"
                if l1[k] <= target:
                    return (entry - (target - spread / 2.0)) * contract * lot, "tp"
        px = c1[min(len(o1) - 1, j + max_bars - 1)]
        return side * (px - entry) * contract * lot, "time"
    return 0.0, "none"


def run(ts, o, h, l, c, *, minute, trig, sl, tp, spread, max_bars, min_range=0.0):
    n = len(c)
    hh = ((ts % 86400) // 3600).astype(int)
    mm = ((ts % 3600) // 60).astype(int)
    mod = hh * 60 + mm
    idx = np.where(mod == minute)[0]
    idx = idx[(idx > 5) & (idx < n - max_bars - 2)]
    out = []
    for i in idx:
        if min_range > 0 and (h[i] - l[i]) < min_range:
            continue
        pnl, why = one_event(o[i:i + max_bars + 2], h[i:i + max_bars + 2],
                             l[i:i + max_bars + 2], c[i:i + max_bars + 2],
                             trig=trig, sl=sl, tp=tp, spread=spread,
                             max_bars=max_bars)
        out.append({"day": int(ts[i] // 86400), "pnl": pnl, "why": why,
                    "rng": float(h[i] - l[i])})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", required=True)
    ap.add_argument("--minute", type=int, default=810)
    ap.add_argument("--spread", type=float, default=1.0)
    ap.add_argument("--grid", action="store_true")
    ap.add_argument("--min-range", type=float, default=0.0)
    a = ap.parse_args(argv)

    ts, o, h, l, c = load_m1(a.m1)
    print("=" * 84)
    print(f"استرادل روی کندل خبر ({a.minute//60:02d}:{a.minute%60:02d} UTC)")
    print("=" * 84)
    print(f"  کندل {len(c):,} | اسپرد {a.spread:g}$ | ۱ لات = ۱۰۰ اونس"
          f" | حجم ۰.۱ لات")
    print()

    combos = (list(itertools.product((3, 5, 8, 12), (6, 10, 20), (10, 20, 40), (10, 30)))
              if a.grid else [(5, 10, 20, 30)])
    rows = []
    for trig, sl, tp, mb in combos:
        ev = run(ts, o, h, l, c, minute=a.minute, trig=trig, sl=sl, tp=tp,
                 spread=a.spread, max_bars=mb, min_range=a.min_range)
        if not ev:
            continue
        p = [x["pnl"] for x in ev]
        wins = sum(1 for x in p if x > 0)
        days = {}
        for x in ev:
            days[x["day"]] = days.get(x["day"], 0.0) + x["pnl"]
        pos = sum(1 for v in days.values() if v > 0)
        sd = statistics.pstdev(p) if len(p) > 1 else 0
        t = statistics.fmean(p) / (sd / len(p) ** 0.5) if sd > 0 else 0
        rows.append(dict(trig=trig, sl=sl, tp=tp, mb=mb, n=len(p),
                         mean=statistics.fmean(p), total=sum(p),
                         win=100 * wins / len(p), t=t,
                         pos_days=pos, days=len(days)))

    rows.sort(key=lambda r: -r["total"])
    print(f"  {'trig':>5}{'SL':>5}{'TP':>5}{'bars':>6}{'n':>5}{'میانگین':>10}"
          f"{'مجموع':>11}{'برد':>7}{'t':>7}{'روز+':>8}")
    for r in rows[:14]:
        print(f"  {r['trig']:>5}{r['sl']:>5}{r['tp']:>5}{r['mb']:>6}{r['n']:>5}"
              f"{r['mean']:>9.2f}${r['total']:>10.0f}${r['win']:>6.0f}%"
              f"{r['t']:>7.2f}{r['pos_days']:>4}/{r['days']:<3}")
    print()

    if rows:
        best = rows[0]
        print(f"  بهترین: trig {best['trig']}$ SL {best['sl']}$ TP {best['tp']}$"
              f" سقف {best['mb']} کندل → مجموع {best['total']:+.0f}$"
              f" | t={best['t']:.2f}")
        if best["t"] < 2:
            print("  t < ۲ → معنادار نیست. با n کوچک، این می‌تواند شانس باشد.")
        # کنترل بدون خبر
        ev_rand = []
        for minute in (810 - 120, 810 + 120, 810 + 240):
            ev_rand += run(ts, o, h, l, c, minute=minute, trig=best["trig"],
                           sl=best["sl"], tp=best["tp"], spread=a.spread,
                           max_bars=best["mb"])
        if ev_rand:
            p = [x["pnl"] for x in ev_rand]
            print(f"  کنترل روی ۲ ساعت جلو/عقب همان روز: n={len(p)}"
                  f" میانگین {statistics.fmean(p):+.2f}$ مجموع {sum(p):+.0f}$")
        print("  اگر کنترل هم مثبت بود، لبه در «خبر» نیست، در «نوسان» است.")
    print()
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
