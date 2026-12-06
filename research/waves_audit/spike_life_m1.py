#!/usr/bin/env python3
"""spike_life_m1 — عمر جهش روی کندل واقعی.

ادعای مالک (نقل):
    «خرس‌ها یا گاوها فقط توی ۱ کندل یا نهایت ۱۰ تا کندل M1 وارد نمی‌شوند...
     اگر قرار بود آن‌ها ۳۰ کندل کار کنند، این‌طوری هرکی می‌رفت رویشان
     معامله می‌کرد و کلی سود می‌کرد. ولی این‌طوری نیست.»

این ادعا **روی M1 قابل آزمون است** و به تیک نیازی ندارد:
برای هر کندل بزرگ، حرکت بعدی از «بستن همان کندل» را در ۱، ۲، ۳، ۵، ۱۰،
۲۰، ۳۰، ۶۰ کندل بعد اندازه می‌گیریم.

سه سؤال
------
۱. آن حرکت **ادامه** دارد یا برمی‌گردد؟
۲. اگر ادامه دارد، در چند کندل به اوج می‌رسد؟
۳. بعد از اوج، چقدر پس می‌دهد؟ (این همان چیزی است که مالک می‌گوید
   «سریع ببند»)

اجرا
----
    python3 spike_life_m1.py --m1 data/gold_m1_3month.csv
    python3 spike_life_m1.py --m1 data/gold_m1_3month.csv --min-range 10
"""
from __future__ import annotations

import argparse
import statistics
import sys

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
    return (np.array(ts), np.array(o), np.array(h), np.array(l), np.array(c))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", required=True)
    ap.add_argument("--min-range", type=float, default=5.0,
                    help="حداقل رنج کندل تریگر، دلار")
    ap.add_argument("--horizons", default="1,2,3,5,10,20,30,60")
    a = ap.parse_args(argv)

    ts, o, h, l, c = load_m1(a.m1)
    n = len(c)
    rng = h - l
    body = c - o
    hs = [int(x) for x in a.horizons.split(",")]
    H = max(hs)

    # کندل‌های بزرگ: رنج ≥ آستانه و بدنه ≥ ۵۰٪ رنج
    big = np.where((rng >= a.min_range) & (np.abs(body) >= 0.5 * rng))[0]
    big = big[(big > 10) & (big < n - H - 1)]

    print("=" * 88)
    print("عمر جهش روی کندل واقعی M1")
    print("=" * 88)
    print(f"  کندل {n:,} | آستانهٔ رنج {a.min_range:g}$ | رویداد {len(big)}")
    print(f"  روزها: {len(np.unique(ts[big] // 86400))}")
    print()

    up = big[body[big] > 0]
    dn = big[body[big] < 0]
    print(f"  از این {len(big)}: صعودی {len(up)} | نزولی {len(dn)}")
    print()

    def table(idx, sign, label):
        if len(idx) == 0:
            return
        print(f"  --- {label} (n={len(idx)}) ---")
        print(f"  {'افق':>5}{'میانه ادامه':>14}{'میانگین':>11}{'٪ مثبت':>9}"
              f"{'t':>7}   (دلار، به نفع معامله‌گر)")
        for hz in hs:
            # حرکت از بستن کندل تریگر تا بستن کندل +hz
            fwd = (c[idx + hz] - c[idx]) * sign
            med = float(np.median(fwd))
            mean = float(fwd.mean())
            pos = float((fwd > 0).mean() * 100)
            sd = float(fwd.std())
            t = mean / (sd / np.sqrt(len(fwd))) if sd > 0 else 0.0
            star = "*" if abs(t) >= 2 else " "
            print(f"  {hz:>4}{med:>14.2f}{mean:>11.2f}{pos:>8.0f}%{t:>7.2f}{star}")
        # کجا اوج می‌گیرد
        best_h, best_med = None, -1e9
        for hz in hs:
            m = float(np.median((c[idx + hz] - c[idx]) * sign))
            if m > best_med:
                best_med, best_h = m, hz
        print(f"  اوج میانه در افق {best_h} کندل: {best_med:+.2f}$")
        print()

    table(up, +1, "کندل‌های بزرگ صعودی → ادامهٔ صعود")
    table(dn, -1, "کندل‌های بزرگ نزولی → ادامهٔ نزول")

    # چقدر از حرکت در ۳ کندل اول است
    print("  --- سهم ۳ کندل اول از کل حرکت تا افق ۱۰ ---")
    for lbl, idx, sign in (("صعودی", up, +1), ("نزولی", dn, -1)):
        if len(idx) == 0:
            continue
        f10 = (c[idx + 10] - c[idx]) * sign
        f3 = (c[idx + 3] - c[idx]) * sign
        # فقط آن‌هایی که تا افق ۱۰ حرکت مثبت داشتند
        m = f10 > 0.5
        if m.sum() < 5:
            print(f"  {lbl}: نمونهٔ کافی نبود")
            continue
        share = float(np.median(f3[m] / f10[m]) * 100)
        print(f"  {lbl}: از {int(m.sum())} رویداد با حرکت مثبت تا ۱۰ کندل،"
              f" میانهٔ سهم ۳ کندل اول = {share:.0f}%")

    print()
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
