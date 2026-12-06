#!/usr/bin/env python3
"""spike_census.py — همهٔ رویدادها را خودم پیدا کن، و با ورود وسط کندل بسنج.

مالک گفت: «من فقط چنتا نمونه برات گذاشتم، این همش نیست، خودت باید بگردی
و توی داده ها پیداشون کنی.»

و یک چیز مهم‌تر گفت: «وقتی کندل M1 داشت سریع بزرگ می‌شد، سریع معامله را
باز می‌کردم.»

یعنی ورود **وسط کندل** است، نه در بسته‌شدنش. تمام آزمون‌های قبلی من یا در
بستهٔ کندل ورود می‌گرفتند (دیر، چون کندل بزرگ شده) یا روی open کندل بعد.
آن، بخش اول حرکت را از دست می‌دهد — و بخش اول حرکت همان چیزی است که
مالک می‌گوید پولش را ساخت.

چطور ورود وسط کندل را از M1 بسازیم
-----------------------------------
M1 نمی‌گوید قیمت داخل کندل چه مسیری رفت. ولی یک فرض منصفانه وجود دارد:
وقتی کندل «دارد سریع بزرگ می‌شود» و تو می‌پری، در **میانهٔ** رنج نهایی
هستی. نه در open (خیلی زود) و نه در close (خیلی دیر).

پس ورود = open + frac × (جهت × رنج)، با frac پیش‌فرض ۰.۵. و frac را
۰.۳ و ۰.۷ هم می‌بَریم تا ببینیم نتیجه چقدر به این فرض حساس است. اگر با
frac=۰.۷ هم مثبت باشد، یعنی روش به فرض من وابسته نیست.

سه چیز که این فایل می‌دهد
------------------------
۱. **سرشماری**: چند رویداد، در چند روز، در چه ساعت‌هایی — همه‌شان، نه ۵ تا
۲. **فهرست ۳۰ رویداد بزرگ** با تاریخ و ساعت، تا مالک بشناسد
۳. **آزمون روش او** روی همهٔ آن‌ها، با ورود وسط کندل و ۱۰ پا

اجرا
----
    python3 spike_census.py --m1 data/gold_m1_3month.csv
    python3 spike_census.py --m1 data/gold_m1_3month.csv --frac 0.3 0.5 0.7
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
    return (np.array(ts), np.array(o), np.array(h),
            np.array(l), np.array(c))


def find_events(ts, o, h, l, c, *, look_hours, k_range, min_range, edge=True):
    """رویداد = کندلی که هم سطح چندساعته را بشکند، هم «سریع بزرگ شود».

    «سریع بزرگ شدن» دو شرط:
      - رنج کندل ≥ k_range × میانهٔ رنج همان روز
      - کندل نزدیک انتهای خودش ببندد (جهت‌دار باشد، نه دوطرفه)

    سطح از کندل‌های **قبل** گرفته می‌شود (باگ B-1 درس گرفته).
    """
    n = len(o)
    look = int(look_hours * 60)
    rng = h - l
    body = c - o
    day = (ts // 86400).astype("int64")

    # میانهٔ رنج هر روز — مقیاس «معمولِ همان روز»
    med_day = {}
    for d in np.unique(day):
        m = day == d
        med_day[int(d)] = float(np.median(rng[m]))

    ev = []
    for i in range(look, n - 2):
        if rng[i] < min_range:
            continue
        base = med_day.get(int(day[i]), 1.0) or 1.0
        if rng[i] < k_range * base:
            continue
        if edge:
            # کندل باید در ۲۵٪ بالایی (صعود) یا پایینی (نزول) ببندد
            up_close = (c[i] - l[i]) / rng[i] if rng[i] > 0 else 0.5
            if not (up_close >= 0.75 or up_close <= 0.25):
                continue
        res = h[i - look:i].max()
        sup = l[i - look:i].min()
        if h[i] > res:
            ev.append((i, 1, float(rng[i])))
        elif l[i] < sup:
            ev.append((i, -1, float(rng[i])))
    return ev


def backtest(ts, o, h, l, c, ev, *, frac, max_legs, lot, spread, contract,
             max_bars, stop_points, compound, equity, risk_pct, leverage):
    """روش مالک روی رویدادها، با ورود وسط کندل.

    ورود: open + frac × جهت × رنج کندل تریگر  ← همان «وسطِ بزرگ شدن»
    پاها: هر کندل بعدی که در جهت ببندد، یک پا روی open کندل بعد
    خروج: کندل قرمز، یا استاپ، یا max_bars
    """
    n = len(c)
    out = []
    for (i, side, _r) in ev:
        entry0 = o[i] + side * frac * (h[i] - l[i]) + side * spread / 2.0
        legs = [entry0]
        eq = equity
        j = i + 1
        exit_px = None
        why = "max_bars"
        while j < n and len(legs) < max_legs and (j - i) <= max_bars:
            # کندل قبلی سبز بود؟ اگر نه، هرم متوقف
            if side * (c[j - 1] - o[j - 1]) <= 0:
                break
            px = o[j] + side * spread / 2.0
            legs.append(px)
            j += 1
        k = i + 1
        while k < n and (k - i) <= max_bars:
            avg = sum(legs) / len(legs)
            if stop_points > 0:
                adverse = l[k] if side > 0 else h[k]
                if side * (adverse - avg) <= -stop_points:
                    exit_px = avg - side * stop_points - side * spread / 2.0
                    why = "stop"
                    break
            if k >= i + 1 and side * (c[k] - o[k]) < 0:
                exit_px = c[k] - side * spread / 2.0
                why = "red"
                break
            k += 1
        if exit_px is None:
            kk = min(n - 1, i + max_bars)
            exit_px = c[kk] - side * spread / 2.0
        tot = lot * len(legs)
        avg = sum(legs) / len(legs)
        pts = side * (exit_px - avg)
        pnl = pts * contract * tot
        eq += pnl
        if eq < 0:
            pnl += eq
            eq = 0.0
        out.append({"i": i, "day": int(ts[i] // 86400), "t": float(ts[i]),
                    "side": side, "legs": len(legs), "entry": avg,
                    "exit": exit_px, "points": pts, "pnl": pnl, "why": why})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", required=True)
    ap.add_argument("--look-hours", type=float, default=4.0)
    ap.add_argument("--k-range", type=float, default=3.0,
                    help="رنج کندل ≥ k × میانهٔ رنج همان روز")
    ap.add_argument("--min-range", type=float, default=2.0)
    ap.add_argument("--frac", type=float, nargs="*", default=[0.3, 0.5, 0.7])
    ap.add_argument("--max-legs", type=int, default=10)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--spread", type=float, default=0.60)
    ap.add_argument("--max-bars", type=int, default=20)
    ap.add_argument("--stop-points", type=float, default=0.0)
    a = ap.parse_args(argv)

    ts, o, h, l, c = load_m1(a.m1)
    n = len(c)
    hh = ((ts % 86400) // 3600).astype(int)
    mm = ((ts % 3600) // 60).astype(int)
    mod = hh * 60 + mm

    ev = find_events(ts, o, h, l, c, look_hours=a.look_hours,
                     k_range=a.k_range, min_range=a.min_range)

    print("=" * 92)
    print("سرشماری جهش‌ها — خودم در داده گشتم")
    print("=" * 92)
    print(f"  کندل {n:,} | روز {len(np.unique(ts // 86400))} | "
          f"سطح {a.look_hours:g}h | کندل ≥ {a.k_range:g}× میانهٔ روز "
          f"و ≥ {a.min_range:g}$ | رویداد: {len(ev)}")
    print()

    if not ev:
        print("  هیچ رویدادی نبود — آستانه‌ها را کم کن.")
        return 0

    days = collections.Counter(int(ts[i] // 86400) for i, _, _ in ev)
    print(f"  روی {len(days)} روز از {len(np.unique(ts // 86400))} روز "
          f"| میانه {statistics.median(days.values()):.0f} رویداد در هر روز معامله")
    print()

    # ساعت
    hrs = collections.Counter()
    for i, _, _ in ev:
        hrs[int(hh[i])] += 1
    print("  --- توزیع ساعتی (UTC) ---")
    tot = len(ev)
    for h_, cnt in sorted(hrs.items(), key=lambda x: -x[1])[:10]:
        bar = "█" * int(60 * cnt / tot)
        print(f"  {h_:02d}:00  {cnt:>4}  {100*cnt/tot:>5.1f}%  {bar}")
    print()

    # چقدرش خبر است
    news = sum(1 for i, _, _ in ev if mod[i] == 810)
    near = sum(1 for i, _, _ in ev if 805 <= mod[i] <= 815)
    print(f"  دقیقاً ۱۳:۳۰: {news} ({100*news/tot:.0f}%)"
          f" | ۱۳:۲۵–۱۳:۳۵: {near} ({100*near/tot:.0f}%)")
    print(f"  باقی — نه خبر: {tot-near} ({100*(tot-near)/tot:.0f}%)  "
          f"← این‌ها نمونه‌هایی هستند که مالک نداده بود")
    print()

    # ۳۰ رویداد بزرگ
    print("  --- ۳۰ رویداد بزرگ (با تاریخ، تا مالک بشناسد) ---")
    print(f"  {'تاریخ':<12}{'ساعت':>7}{'جهت':>7}{'رنج':>9}{'سطح شکسته':>13}")
    for i, side, r in sorted(ev, key=lambda x: -x[2])[:30]:
        d = datetime.fromtimestamp(ts[i], timezone.utc)
        res = h[max(0, i - int(a.look_hours * 60)):i].max()
        sup = l[max(0, i - int(a.look_hours * 60)):i].min()
        kind = "سقف ۴h" if side > 0 else "کف ۴h"
        print(f"  {d:%Y-%m-%d}  {d:%H:%M:>2}  {'صعود' if side>0 else 'نزول':>6}"
              f"{r:>8.1f}${kind:>12}") if False else \
            print(f"  {d:%Y-%m-%d}   {d:%H:%M}  {'صعود' if side>0 else 'نزول':>6}"
                  f"{r:>8.1f}${kind:>12}")
    print()

    # آزمون روش
    print("=" * 92)
    print("روش مالک روی این رویدادها — با ورود وسط کندل")
    print("=" * 92)
    print(f"  ورود = open + frac×رنج | {a.max_legs} پا × {a.lot} لات"
          f" | اسپرد {a.spread:g}$ | سقف {a.max_bars} کندل")
    print()
    for frac in a.frac:
        tr = backtest(ts, o, h, l, c, ev, frac=frac, max_legs=a.max_legs,
                      lot=a.lot, spread=a.spread, contract=100.0,
                      max_bars=a.max_bars, stop_points=a.stop_points,
                      compound=False, equity=100.0, risk_pct=20.0,
                      leverage=2000.0)
        p = [x["pnl"] for x in tr]
        wins = sum(1 for x in p if x > 0)
        med_legs = statistics.median(x["legs"] for x in tr)
        dd = collections.defaultdict(float)
        for x in tr:
            dd[x["day"]] += x["pnl"]
        pos = sum(1 for v in dd.values() if v > 0)
        sd = statistics.pstdev(p) if len(p) > 1 else 0
        t = statistics.fmean(p) / (sd / len(p) ** 0.5) if sd > 0 else 0
        print(f"  frac={frac:.1f}  رویداد {len(p):>4} | برد {100*wins/len(p):>3.0f}%"
              f" | میانه پا {med_legs:>2.0f} | مجموع {sum(p):>+8.0f}$"
              f" | میانگین {statistics.fmean(p):>+7.1f}$ | t {t:>5.2f}"
              f" | روز+ {pos}/{len(dd)}")
    print()

    # کنترل: همان روش، روی کندل‌هایی که سطح را نشکستند
    print("  --- کنترل: کندل‌های بزرگ که سطح را نشکستند ---")
    fake = []
    look = int(a.look_hours * 60)
    rng = h - l
    med_day = {}
    for d in np.unique(ts // 86400):
        m = (ts // 86400) == d
        med_day[int(d)] = float(np.median(rng[m]))
    for i in range(look, n - 2):
        if rng[i] < a.min_range or rng[i] < a.k_range * med_day.get(int((ts[i]//86400)), 1.0):
            continue
        res = h[i - look:i].max()
        sup = l[i - look:i].min()
        if h[i] > res or l[i] < sup:
            continue
        up_close = (c[i] - l[i]) / rng[i]
        if up_close >= 0.75:
            fake.append((i, 1, float(rng[i])))
        elif up_close <= 0.25:
            fake.append((i, -1, float(rng[i])))
        if len(fake) >= len(ev) * 3:
            break
    if fake:
        tr = backtest(ts, o, h, l, c, fake, frac=0.5, max_legs=a.max_legs,
                      lot=a.lot, spread=a.spread, contract=100.0,
                      max_bars=a.max_bars, stop_points=a.stop_points,
                      compound=False, equity=100.0, risk_pct=20.0,
                      leverage=2000.0)
        p = [x["pnl"] for x in tr]
        print(f"  n={len(p)} | برد {100*sum(1 for x in p if x>0)/len(p):.0f}%"
              f" | مجموع {sum(p):+.0f}$ | میانگین {statistics.fmean(p):+.1f}$")
        print("  اگر کنترل هم شبیه باشد، «شکست سطح» نقشی ندارد — فقط"
              "\n  «کندل بزرگ» کار می‌کند. اگر کنترل منفی باشد، شکست سطح ارزش دارد.")
    print()
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
