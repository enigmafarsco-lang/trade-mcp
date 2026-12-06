#!/usr/bin/env python3
"""news_clock.py — ایندکس ساعت خبر: کدام دقیقه‌ها حرکت می‌سازند.

چرا
---
در سه ماه دادهٔ مالک، **۷ از ۱۰ کندل بزرگ دقیقاً ساعت ۱۳:۳۰ UTC** بودند:

    2026-09-04 13:30  رنج 77.92$
    2026-09-11 13:30  رنج 58.63$
    2026-12-04 13:30  رنج 55.17$
    2026-10-02 13:30  رنج 40.78$
    2026-11-10 13:30  رنج 40.14$
    2026-10-14 13:30  رنج 37.21$
    2026-11-06 13:30  رنج 33.43$

این‌ها NFP / CPI / PPI هستند: ساعت ۰۸:۳۰ نیویورک.

نکتهٔ آماری
----------
کندل ۱۳:۳۰ در ۴۴٪ موارد رنج ≥ ۵$ دارد. بقیهٔ کندل‌ها ۳.۸٪.
یعنی بهترین دقیقهٔ روز **۴.۵ برابر** میانگین است، و بزرگ‌ترین کندل‌های
کل دوره در آن هستند.

آنچه این فایل حساب می‌کند
------------------------
برای هر دقیقهٔ روز، میانگین/میانهٔ حرکت **بی‌جهت** در ۵، ۱۵، ۳۰ و ۶۰
دقیقهٔ بعد. اگر بهترین دقیقه‌ها در سه ماه **پایدار** باشند، می‌توان روی
آن‌ها تمرکز کرد. اگر تصادفی بودند، همین را نشان می‌دهیم.

اجرا
----
    python3 news_clock.py --m1 data/gold_m1_3month.csv
    python3 news_clock.py --m1 data/gold_m1_3month.csv --top 20 --min-n 40
"""
from __future__ import annotations

import argparse
import collections
import statistics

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
        if oi is None:
            raise SystemExit("ستون‌ها پیدا نشد")
        for a in [first] + list(rd):
            v = [f(a[oi + k]) for k in range(4)]
            t = f(a[0])
            if t is None or None in v:
                continue
            ts.append(t); o.append(v[0]); h.append(v[1]); l.append(v[2]); c.append(v[3])
    return np.array(ts), np.array(o), np.array(h), np.array(l), np.array(c)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", required=True)
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--min-n", type=int, default=40)
    a = ap.parse_args(argv)

    ts, o, h, l, c = load_m1(a.m1)
    n = len(c)
    days = ts // 86400
    hh = ((ts % 86400) // 3600).astype(int)
    mm = ((ts % 3600) // 60).astype(int)
    mod = hh * 60 + mm
    rng = h - l

    print("=" * 86)
    print("ساعت خبر — کدام دقیقه‌ها حرکت می‌سازند")
    print("=" * 86)
    print(f"  کندل {n:,} | روز {len(np.unique(days))} | ناحیهٔ زمانی فایل: UTC")
    print()

    # حرکت بی‌جهت در افق‌ها
    horizons = (1, 5, 15, 30, 60)
    F = {}
    for hz in horizons:
        f = np.full(n, np.nan)
        f[:-hz] = np.abs(c[hz:] - c[:-hz])
        F[hz] = f

    print("  --- ۱۴ دقیقهٔ برتر بر اساس میانگین |حرکت ۳۰ دقیقه‌ای| ---")
    print(f"  {'دقیقه UTC':<12}{'میانگین':>11}{'میانه':>10}{'|۵دق|':>9}"
          f"{'|۱۵دق|':>10}{'|۶۰دق|':>10}{'رنج کندل':>11}{'n':>6}")
    scored = []
    for m in range(1440):
        mask = mod == m
        cnt = int(mask.sum())
        if cnt < a.min_n:
            continue
        m30 = np.nanmean(F[30][mask])
        if np.isnan(m30):
            continue
        scored.append((m, m30, cnt))
    scored.sort(key=lambda x: -x[1])
    for m, m30, cnt in scored[:a.top]:
        mask = mod == m
        vals = {hz: np.nanmean(F[hz][mask]) for hz in horizons}
        print(f"  {m//60:02d}:{m%60:02d}{'':<7}{m30:>9.2f}${np.nanmedian(F[30][mask]):>9.2f}$"
              f"{vals[5]:>8.2f}${vals[15]:>9.2f}${vals[60]:>9.2f}$"
              f"{np.mean(rng[mask]):>10.2f}${cnt:>6}")
    print()

    # کندل 13:30 ویژه
    j = 13 * 60 + 30
    ins = rng[mod == j]
    out = rng[mod != j]
    print(f"  --- کندل ۱۳:۳۰ در برابر بقیه ---")
    print(f"  13:30  n={len(ins)}  میانه {np.median(ins):.2f}$  "
          f"میانگین {np.mean(ins):.2f}$  بیشینه {np.max(ins):.2f}$")
    print(f"  بقیه   n={len(out):,}  میانه {np.median(out):.2f}$  "
          f"میانگین {np.mean(out):.2f}$")
    print(f"  نسبت میانگین: {np.mean(ins)/np.mean(out):.1f}×")
    for thr in (5, 10, 20):
        print(f"  سهم رنج ≥ {thr:>2}$:  13:30 → "
              f"{100*np.mean(ins>=thr):>4.0f}%      بقیه → "
              f"{100*np.mean(out>=thr):>4.1f}%")
    print()

    # پایداری: آیا در هر ماه هم بهترین است؟
    print("  --- پایداری: ۵ کندل بزرگ هر ماه ---")
    months = {}
    for i in range(n):
        months.setdefault((ts[i] // 86400) // 30, []).append(i)
    from datetime import datetime, timezone
    for mk in sorted(months):
        idx = np.array(months[mk])
        top = idx[np.argsort(-rng[idx])[:5]]
        span = f"{datetime.fromtimestamp(ts[idx[0]], timezone.utc):%Y-%m}~"\
               f"{datetime.fromtimestamp(ts[idx[-1]], timezone.utc):%d}"
        mins = ", ".join(
            f"{int(mod[i])//60:02d}:{int(mod[i])%60:02d}/{rng[i]:.0f}$"
            for i in top)
        print(f"  {span:<14} {mins}")
    print()
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
