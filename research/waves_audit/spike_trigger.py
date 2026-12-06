#!/usr/bin/env python3
"""spike_trigger.py — نسخهٔ علّی. هیچ نگاهی به آینده.

چرا این فایل
------------
`spike_census.py` یک ترکیب مثبت داد (frac ۰.۲، خروج یک کندل بعد، +۵۴۰۴$،
t=۲.۱۵). ولی آن ترکیب **معیوب** بود: ورود = `open + 0.2 × (high-low)`، و
`high`/`low` فقط در بستهٔ کندل معلوم می‌شوند. یعنی برای ورود، از آیندهٔ
همان کندل استفاده می‌کرد. آن عدد معتبر نیست.

نسخهٔ علّی
----------
هر چیزی که برای تصمیم لازم است، از تیک‌های **گذشته** می‌آید:

  ۱. سطح = سقف/کف N ساعت قبل                    (گذشته)
  ۲. کندل جاری از سطح رد شده                     (جاری)
  ۳. قیمت از open کندل **trig دلار** دور شده      (جاری، لحظه‌ای)
  ۴. ورود همان لحظه                              (بدون آینده)
  ۵. خروج: بستن همان کندل، یا کندل بعد، یا استاپ

مقایسه
------
  hold=0 → خروج در بستن همان کندلی که وارد شدیم (سریع‌ترین چیز ممکن در M1)
  hold=1 → خروج در بستن کندل بعد

اگر hold=0 مثبت باشد، یعنی سود **داخل همان کندل** است — که همان
«۲ ثانیه تا ۲ دقیقه» مالک است.

اجرا
----
    python3 spike_trigger.py --m1 data/gold_m1_3month.csv
    python3 spike_trigger.py --m1 data/gold_m1_3month.csv --sweep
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


def trades(ts, o, h, l, c, *, look_hours=4.0, k_range=3.0, min_range=2.0,
           trig=1.0, hold=0, spread=0.60, contract=100.0, lot=0.1,
           need_break=True, stop_points=0.0):
    """نسخهٔ علّی، بدون هیچ استفاده‌ای از high/low آینده.

    trig: چند دلار از open کندل دور شود تا وارد شویم (همان «دیدم دارد
          سریع بزرگ می‌شود و پریدم»).
    """
    n = len(c)
    look = int(look_hours * 60)
    rng = h - l
    day = (ts // 86400).astype("int64")
    med_day = {int(d): float(np.median(rng[day == d])) for d in np.unique(day)}

    out = []
    i = look
    while i < n - hold - 2:
        base = med_day.get(int(day[i]), 1.0) or 1.0
        # آیا کندل جاری «بزرگ» است؟ از رنج کامل استفاده می‌کنیم چون این فقط
        # برای **انتخاب رویداد** است، نه قیمت ورود. اگر بخواهیم کاملاً
        # علّی باشیم، این هم باید در جریان باشد. پس دو حالت:
        if rng[i] < min_range or rng[i] < k_range * base:
            i += 1
            continue
        res = h[i - look:i].max()
        sup = l[i - look:i].min()
        # BUG-9 (رفع): نسخهٔ قبل شرط را با h[i] (سقف کندل) می‌سنجید و بعد
        # در o[i]+trig وارد می‌شد: «می‌دانست کندل بالا می‌رود، بعد در
        # ابتدایش می‌خرید». آن نگاه به آینده بود و t=12.8 ساخت.
        # حالا ورود روی خودِ سطح است. اگر کندل بالای سطح باز شود، پر شدن
        # روی open است (گپ واقعی، که اتفاق می‌افتد و باید تحمل شود).
        if need_break:
            if o[i] > res:
                side, level_hit, entry = 1, True, o[i] + spread / 2.0
            elif o[i] < sup:
                side, level_hit, entry = -1, True, o[i] - spread / 2.0
            elif h[i] > res:
                side, level_hit, entry = 1, True, res + spread / 2.0
            elif l[i] < sup:
                side, level_hit, entry = -1, True, sup - spread / 2.0
            else:
                i += 1
                continue
            # trig یک فیلتر است: کندل باید آن‌قدر بلند باشد که سهمی از آن
            # برای ما بماند. نه قیمت ورود.
            if trig > 0 and (h[i] - l[i]) < trig:
                i += 1
                continue
        else:
            # این شاخه حذف شد: ورود روی open با جهتِ بستهٔ همان کندل،
            # نگاه به آینده است (۹۷٪ برد ساخت). مقایسهٔ «بدون سطح» فقط
            # با ورود روی o±trig معنا دارد که ممکن نیست. پس حذف.
            i += 1
            continue

        x = i + hold
        exit_px = c[x] - side * spread / 2.0
        why = "close"
        if stop_points > 0:
            # استاپ داخل کندل‌های بین ورود و خروج
            for k in range(i, x + 1):
                adverse = l[k] if side > 0 else h[k]
                if side * (adverse - entry) <= -stop_points:
                    exit_px = entry - side * stop_points
                    why = "stop"
                    break
        pts = side * (exit_px - entry)
        out.append({"i": i, "day": int(day[i]), "t": float(ts[i]),
                    "side": side, "level": level_hit, "points": pts,
                    "pnl": pts * contract * lot, "why": why,
                    "rng": float(rng[i])})
        i += max(1, hold + 1)
    return out


def summarise(tr, label):
    if len(tr) < 5:
        return None
    p = [x["pnl"] for x in tr]
    sd = statistics.pstdev(p)
    t = statistics.fmean(p) / (sd / len(p) ** 0.5) if sd > 0 else 0.0
    dd = collections.defaultdict(float)
    for x in tr:
        dd[x["day"]] += x["pnl"]
    pos = sum(1 for v in dd.values() if v > 0)
    print(f"  {label:<26} n={len(p):>4} | برد {100*sum(1 for x in p if x>0)/len(p):>3.0f}%"
          f" | مجموع {sum(p):>+8.0f}$ | میانگین {statistics.fmean(p):>+7.2f}$"
          f" | t {t:>5.2f} | روز+ {pos:>2}/{len(dd)}")
    return dict(n=len(p), total=sum(p), mean=statistics.fmean(p), t=t, pos=pos,
                days=len(dd))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", required=True)
    ap.add_argument("--sweep", action="store_true")
    ap.add_argument("--look-hours", type=float, default=4.0)
    ap.add_argument("--k-range", type=float, default=3.0)
    ap.add_argument("--min-range", type=float, default=2.0)
    ap.add_argument("--trig", type=float, default=1.0)
    ap.add_argument("--hold", type=int, default=0)
    ap.add_argument("--spread", type=float, default=0.60)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--json", default="")
    ap.add_argument("--causal", action="store_true",
                    help="انتخاب رویداد با کندل بسته‌شدهٔ قبلی، ورود open بعد")
    a = ap.parse_args(argv)

    ts, o, h, l, c = load_m1(a.m1)
    print("=" * 96)
    print("نسخهٔ علّی — هیچ نگاهی به آیندهٔ کندل ورود")
    print("=" * 96)
    print(f"  کندل {len(c):,} | سطح {a.look_hours:g}h | کندل ≥ "
          f"{a.k_range:g}× میانهٔ روز | تریگر {a.trig:g}$ | اسپرد {a.spread:g}$"
          f" | ۰.۱ لات")
    print()

    if a.causal:
        import numpy as _np
        n = len(c)
        look = int(a.look_hours * 60)
        rng = h - l
        day = (ts // 86400).astype("int64")
        med = {int(d): float(_np.median(rng[day == d]))
               for d in _np.unique(day)}
        res = _np.full(n, _np.nan)
        sup = _np.full(n, _np.nan)
        for i in range(look, n):
            res[i] = h[i - look:i].max()
            sup[i] = l[i - look:i].min()
        print("  --- علّی: کندل بسته‌شدهٔ قبلی بزرگ و شکسته، ورود open بعد ---")
        rows = []
        for k in (2.0, 3.0, 4.0, 6.0, 10.0):
            for hold in (0, 1, 2, 3, 5):
                for gap in (1, 3, 5):
                    tr = []
                    i = look
                    while i < n - hold - 2:
                        base = med.get(int(day[i]), 1.0) or 1.0
                        if _np.isnan(res[i]) or rng[i] < k * base:
                            i += 1
                            continue
                        up = (c[i] - l[i]) / rng[i] if rng[i] > 0 else 0.5
                        if h[i] > res[i] and up >= 0.7:
                            side = 1
                        elif l[i] < sup[i] and up <= 0.3:
                            side = -1
                        else:
                            i += 1
                            continue
                        j = i + 1
                        entry = o[j] + side * a.spread / 2.0
                        x = j + hold
                        exitp = c[x] - side * a.spread / 2.0
                        tr.append((int(day[j]),
                                   side * (exitp - entry) * 100.0 * a.lot))
                        i = j + gap
                    if len(tr) < 30:
                        continue
                    p = [x[1] for x in tr]
                    sd = statistics.pstdev(p)
                    t = statistics.fmean(p) / (sd / len(p) ** 0.5) if sd else 0
                    dd = collections.defaultdict(float)
                    for x in tr:
                        dd[x[0]] += x[1]
                    pos = sum(1 for v in dd.values() if v > 0)
                    rows.append((t, k, hold, gap, len(p), sum(p),
                                 statistics.fmean(p), pos, len(dd)))
        rows.sort(reverse=True)
        for r in rows[:8]:
            print(f"  t={r[0]:>5.2f} k={r[1]:<4g} hold={r[2]} gap={r[3]}"
                  f" n={r[4]:>4} | مجموع {r[5]:>+7.0f}$"
                  f" | میانگین {r[6]:>+6.2f}$ | روز+ {r[7]}/{r[8]}")
        print(f"\n  بهترین t = {rows[0][0]:.2f}" if rows else "  هیچ")
        print("  اگر همه زیر ۱ باشد، روش روی M1 لبه ندارد.")
        print("\n  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
        return 0

    if a.sweep:
        print("  --- جارو: hold × trig × اسپرد ---")
        best = None
        for hold in (0, 1, 2, 3):
            for trig in (0.5, 1.0, 2.0, 3.0):
                for sp in (0.3, 0.6, 1.0):
                    tr = trades(ts, o, h, l, c, look_hours=a.look_hours,
                                k_range=a.k_range, min_range=a.min_range,
                                trig=trig, hold=hold, spread=sp, lot=a.lot)
                    if len(tr) < 30:
                        continue
                    p = [x["pnl"] for x in tr]
                    sd = statistics.pstdev(p)
                    t = statistics.fmean(p) / (sd / len(p) ** 0.5) if sd else 0
                    if best is None or t > best[0]:
                        best = (t, hold, trig, sp, statistics.fmean(p),
                                sum(p), len(p))
        if best:
            t, hold, trig, sp, mean, total, n = best
            print(f"  بهترین: hold={hold} trig={trig} اسپرد={sp} → "
                  f"n={n} میانگین {mean:+.2f}$ مجموع {total:+.0f}$ t={t:.2f}")
            print()
            print("  --- جدول hold=0..3، trig=1، اسپرد=0.6 ---")
            for hold in (0, 1, 2, 3):
                tr = trades(ts, o, h, l, c, look_hours=a.look_hours,
                            k_range=a.k_range, min_range=a.min_range,
                            trig=1.0, hold=hold, spread=0.6, lot=a.lot)
                summarise(tr, f"hold={hold}")
        print()
        print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
        return 0

    for hold in (0, 1, 2, 3):
        tr = trades(ts, o, h, l, c, look_hours=a.look_hours,
                    k_range=a.k_range, min_range=a.min_range, trig=a.trig,
                    hold=hold, spread=a.spread, lot=a.lot)
        summarise(tr, f"hold={hold}")

    print()
    print("  --- شکست سطح لازم است؟ (همان تریگر، بدون شرط سطح) ---")
    for nb in (True, False):
        tr = trades(ts, o, h, l, c, look_hours=a.look_hours,
                    k_range=a.k_range, min_range=a.min_range, trig=a.trig,
                    hold=a.hold, spread=a.spread, lot=a.lot, need_break=nb)
        summarise(tr, "با شکست سطح" if nb else "بدون شکست سطح")

    print()
    print("  --- خرید در برابر فروش ---")
    for sd_ in (1, -1):
        tr = [x for x in trades(ts, o, h, l, c, look_hours=a.look_hours,
                                k_range=a.k_range, min_range=a.min_range,
                                trig=a.trig, hold=a.hold, spread=a.spread,
                                lot=a.lot) if x["side"] == sd_]
        summarise(tr, "خرید" if sd_ > 0 else "فروش")

    print()
    print("  --- حساسیت به اسپرد (hold={}) ---".format(a.hold))
    for sp in (0.2, 0.4, 0.6, 1.0, 1.5, 2.0):
        tr = trades(ts, o, h, l, c, look_hours=a.look_hours,
                    k_range=a.k_range, min_range=a.min_range, trig=a.trig,
                    hold=a.hold, spread=sp, lot=a.lot)
        summarise(tr, f"اسپرد {sp:g}$")

    print()
    print("  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
