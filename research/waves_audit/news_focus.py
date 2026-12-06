#!/usr/bin/env python3
"""news_focus.py — فقط کندل خبر. جهت هست یا نه؟

پیدا شد
-------
در سه ماه دادهٔ مالک، کندل ۱۳:۳۰ UTC:
    رنج میانگین ۹.۶۶$ در برابر ۲.۱۶$ بقیه   → ۴.۵ برابر
    رنج ≥ ۵$  در ۴۴٪ موارد در برابر ۳.۸٪
    رنج ≥ ۲۰$ در ۱۲٪ موارد در برابر ۰.۰٪
و بزرگ‌ترین کندل هر ماه ۱۳:۳۰ است (سپتامبر ۷۸$، نوامبر ۴۰$، دسامبر ۵۵$).
این NFP/CPI/PPI است — ۰۸:۳۰ نیویورک.

سؤال
----
«می‌دانم کِی» چیز دیگری است از «می‌دانم کدام طرف». این فایل دومی را
آزمون می‌کند، فقط روی همان کندل، و **ماه به ماه** تا پایداری دیده شود.

سه ورود آزمون می‌شود
-------------------
  A. بستن همان کندل، جهت = جهت کندل            (دیرترین)
  B. بستن کندل، جهت = مخالف کندل               (کنترل: بازگشت)
  C. بستن کندل +۱، جهت = جهت کندل              (صبر یک دقیقه)

برای هر ورود، خروج در ۱، ۲، ۳، ۵، ۱۰ کندل بعد، **با اسپرد**.
و همان، تقسیم‌شده بر ماه.

اجرا
----
    python3 news_focus.py --m1 data/gold_m1_3month.csv
    python3 news_focus.py --m1 data/gold_m1_3month.csv --minute 810 --min-range 5
"""
from __future__ import annotations

import argparse
import collections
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
    ap.add_argument("--minute", type=int, default=810,
                    help="دقیقهٔ روز به UTC (810 = ۱۳:۳۰)")
    ap.add_argument("--min-range", type=float, default=5.0)
    ap.add_argument("--spread", type=float, default=0.60,
                    help="اسپرد واقعی خبر، دلار (کندل ۱۳:۳۰ اسپرد باز دارد)")
    ap.add_argument("--horizons", default="1,2,3,5,10,20")
    a = ap.parse_args(argv)

    ts, o, h, l, c = load_m1(a.m1)
    n = len(c)
    hh = ((ts % 86400) // 3600).astype(int)
    mm = ((ts % 3600) // 60).astype(int)
    mod = hh * 60 + mm
    rng = h - l
    body = c - o
    hs = [int(x) for x in a.horizons.split(",")]

    idx = np.where((mod == a.minute) & (rng >= a.min_range))[0]
    idx = idx[(idx > 5) & (idx < n - max(hs) - 2)]

    print("=" * 90)
    print(f"کندل خبر ({a.minute//60:02d}:{a.minute%60:02d} UTC) — جهت هست؟")
    print("=" * 90)
    print(f"  کندل {n:,} | رویداد با رنج ≥ {a.min_range:g}$: {len(idx)}"
          f" | اسپرد {a.spread:g}$ روی هر معامله")
    if len(idx) < 5:
        print("  نمونهٔ کافی نبود.")
        return 0

    def d(i):
        return datetime.fromtimestamp(ts[i], timezone.utc).strftime("%Y-%m-%d")

    print()
    print("  --- هر کندل خبر ---")
    print(f"  {'تاریخ':<12}{'رنج':>9}{'جهت کندل':>11}{'ادامه تا ۱':>12}"
          f"{'۳':>9}{'۵':>9}{'۱۰':>9}")
    for i in idx:
        sgn = 1 if body[i] > 0 else -1
        fwd = [(c[i + k] - c[i]) * sgn for k in (1, 3, 5, 10)]
        print(f"  {d(i):<12}{rng[i]:>8.1f}${('صعود' if sgn>0 else 'نزول'):>10}"
              f"{fwd[0]:>11.1f}${fwd[1]:>8.1f}${fwd[2]:>8.1f}${fwd[3]:>8.1f}$")
    print()

    def arm(label, entry_bar, sign_rule):
        """entry_bar: کندلی که در بستنش وارد می‌شویم. sign_rule: +1/-1"""
        print(f"  --- {label} ---")
        print(f"  {'افق':>5}{'میانه':>10}{'میانگین':>10}{'٪ مثبت':>9}"
              f"{'t':>7}{'خالص با اسپرد':>15}")
        rows = []
        for k in hs:
            v, net = [], []
            for i in idx:
                e = c[i + entry_bar] - sign_rule(i) * a.spread / 2
                x = c[i + entry_bar + k] + sign_rule(i) * a.spread / 2
                r = sign_rule(i) * (x - e)
                v.append(r)
                net.append(r)
            med = statistics.median(v)
            mean = statistics.fmean(v)
            pos = 100.0 * sum(1 for x in v if x > 0) / len(v)
            sd = statistics.pstdev(v) if len(v) > 1 else 0.0
            t = mean / (sd / len(v) ** 0.5) if sd > 0 else 0.0
            star = " *" if abs(t) >= 2 else ""
            print(f"  {k:>5}{med:>9.2f}${mean:>9.2f}${pos:>8.0f}%"
                  f"{t:>7.2f}{mean:>14.2f}${star}")
            rows.append((k, mean))
        print()
        return rows

    sgn_bar = lambda i: 1 if body[i] > 0 else -1                     # noqa: E731
    sgn_rev = lambda i: -1 if body[i] > 0 else -1                    # noqa: E731

    rA = arm("A. ورود در بستن کندل خبر، جهت = جهت کندل", 0, sgn_bar)
    rB = arm("B. کنترل: جهت = مخالف کندل (بازگشت)", 0, sgn_rev)
    rC = arm("C. صبر یک کندل، جهت = جهت کندل", 1, sgn_bar)

    print("  --- پایداری ماه به ماه (ورود A، افق ۳ کندل) ---")
    by_month = collections.defaultdict(list)
    for i in idx:
        m = datetime.fromtimestamp(ts[i], timezone.utc).strftime("%Y-%m")
        by_month[m].append((c[i + 3] - c[i]) * sgn_bar(i))
    for m in sorted(by_month):
        v = by_month[m]
        print(f"  {m}  n={len(v):>2}  میانه {statistics.median(v):>7.2f}$"
              f"  میانگین {statistics.fmean(v):>7.2f}$"
              f"  مثبت {100*sum(1 for x in v if x>0)/len(v):>3.0f}%")
    print()

    print("  --- تفسیر ---")
    best = max(rC, key=lambda x: x[1])
    print(f"  بهترین ترکیب: ورود C، افق {best[0]} کندل، میانگین {best[1]:+.2f}$")
    if best[1] > 0:
        print("  ولی: نمونه کوچک است، و این درون‌نمونه است. با n کوچک، یک")
        print("  کندل ۷۸ دلاری می‌تواند کل میانگین را بسازد.")
    else:
        print("  هیچ ترکیبی مثبت نشد. یعنی حتی در خبر، جهت پس از کندل نیست.")
    print()
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
