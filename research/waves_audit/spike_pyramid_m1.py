#!/usr/bin/env python3
"""spike_pyramid_m1 — آزمون روش مالک روی کندل M1 واقعی، بدون تیک مصنوعی.

چرا این فایل
------------
`paper_momentum_v3.py --from-m1` تیک مصنوعی می‌سازد. من روی دادهٔ خودت دیدم
که نتیجه‌اش **معنی ندارد**:

    رویداد 732 | برد 7% | میانه پا 1 | میانه نگهداری 8s | دلیل خروج: sleep=732

چرا؟ چون تیک مصنوعی من داخل هر کندل تصادفی است، پس «شتاب ۲ ثانیه‌ای» فقط
نویز است و قاعدهٔ «شتاب کند شد» بعد از ۸ ثانیه شلیک می‌کند. پس هرم ۱۰ پا
هرگز اجرا نمی‌شود (میانه پا = ۱).

**نتیجه: فایل M1 نمی‌تواند هرم ۲ ثانیه‌ای را آزمون کند.** هر عددی از آن
دربارهٔ روش تو، عدد دربارهٔ مولد تیک من است.

این فایل چه می‌کند
------------------
روی کندل واقعی، بدون هیچ تیک ساختگی:

  ۱. سطح = سقف/کف N ساعت قبل (کندل واقعی)
  ۲. تریگر = کندل M1 بسته شود بالای سطح
  ۳. ورود = open کندل بعد (واقعی)
  ۴. هرم = هر کندل بعدی که سبز ببندد، یک پا روی open کندل بعد
  ۵. خروج = اولین کندل قرمز، یا استاپ، یا سقف کندل
  ۶. اسپرد روی هر پا پرداخت می‌شود

این «هر ۲ ثانیه یک پا» نیست — در M1 نمی‌شود. این **معادل M1** آن است:
هر کندل سبز یک پا. اگر روش تو در این نسخهٔ کندل‌به‌کندل هم کار نکند،
پس لبه در «سرعت تیک» است، نه در شکست سطح. اگر کار کند، روش در M1 هم دیده
می‌شود و آن‌وقت ارزش دارد که تیک واقعی جمع کنی.

اجرا
----
    python3 spike_pyramid_m1.py --m1 data/gold_m1_3month.csv --equity 100

    python3 spike_pyramid_m1.py --m1 data/gold_m1_3month.csv \
        --spread 1.0 --stop-points 6 --max-legs 10

عدم قطعیت با «روز» شمرده می‌شود، نه با رویداد.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys

try:
    import numpy as np
except ImportError:                                    # pragma: no cover
    np = None


# ------------------------------------------------------------------ ورودی

def load_m1(path):
    """CSV ماهانه. همان خوانندهٔ v3، اینجا ساده‌تر: ستون‌های عددی آخر."""
    import csv
    ts, o, h, l, c = [], [], [], [], []
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        head = [x.strip().lower() for x in next(rd, [])]
        first = next(rd, None)
        if first is None:
            return None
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
            return None
        for a in [first] + list(rd):
            v = [f(a[oi + k]) for k in range(4)]
            t = f(a[0])
            if t is None or None in v:
                continue
            ts.append(t); o.append(v[0]); h.append(v[1]); l.append(v[2]); c.append(v[3])
    if np is None:
        return dict(ts=ts, o=o, h=h, l=l, c=c, n=len(ts))
    return dict(ts=np.array(ts), o=np.array(o), h=np.array(h),
                l=np.array(l), c=np.array(c), n=len(ts))


# ------------------------------------------------------------------ موتور

def run(data, *, contract=100.0, look_hours=4.0, min_body=0.0, min_range=0.0,
        max_legs=10, stop_points=0.0, max_bars=20, spread=0.30,
        equity=100.0, lot=0.1, compound=False, risk_pct=20.0,
        leverage=2000.0, reset_each_day=True, side_filter=0):
    """هر روز جدا. برمی‌گرداند dict با رویدادها و آمار روزها."""
    ts = data["ts"]; o = data["o"]; h = data["h"]
    l = data["l"]; c = data["c"]
    n = data["n"]
    day = (ts // 86400).astype("int64")
    bars_in = int(look_hours * 60)
    half = spread / 2.0

    # سقف و کف N ساعت قبل، برای هر کندل (بدون کندل جاری)
    # با پنجرهٔ لغزان: rolling max/min سپس یک کندل عقب
    def rolling(a, w, fn):
        out = np.full(n, np.nan)
        for i in range(w, n):
            out[i] = fn(a[i - w:i])
        return out
    # حلقهٔ پایتونی روی ۱۰۸ هزار کندل با پنجرهٔ ۲۴۰ = ۲۶ میلیون عملیات.
    # قابل قبول است ولی کند؛ با numpy از تجمع بلوکی استفاده می‌کنیم.
    res = np.full(n, np.nan)
    sup = np.full(n, np.nan)
    for i in range(bars_in, n):
        lo = i - bars_in
        res[i] = h[lo:i].max()
        sup[i] = l[lo:i].min()

    events = []
    eq = equity
    day_pnl = {}
    cur_day = None
    day_start_eq = equity
    i = bars_in + 1
    while i < n - 2:
        d = day[i]
        if d != cur_day:
            cur_day = d
            day_start_eq = equity if reset_each_day else eq
            eq = day_start_eq
        if np.isnan(res[i]):
            i += 1
            continue
        body = c[i] - o[i]
        bar_rng = h[i] - l[i]
        if bar_rng < min_range:
            i += 1
            continue
        long_sig = c[i] > res[i] and body >= min_body
        short_sig = c[i] < sup[i] and -body >= min_body
        if side_filter > 0:
            short_sig = False
        elif side_filter < 0:
            long_sig = False
        if not (long_sig or short_sig):
            i += 1
            continue
        side = 1 if long_sig else -1

        # پاها: پا ۱ روی open کندل بعد، هر کندل سبز یک پا
        legs = []
        j = i + 1
        stop_hit = False
        while j < n and day[j] == d and len(legs) < max_legs:
            entry = o[j] + (half if side > 0 else -half)   # اسپرد
            # فقط اگر کندل قبلی سبز بوده یا پا اول
            if legs and side * (c[j - 1] - o[j - 1]) <= 0:
                break
            lot_leg = lot
            if compound:
                m1 = max(entry * contract / leverage, 1e-9)
                lot_leg = round(eq * (risk_pct / 100.0) / m1, 2)
            if lot_leg <= 0:
                break
            used = sum(x["lot"] * x["entry"] * contract / leverage for x in legs)
            if used + lot_leg * entry * contract / leverage > eq:
                break
            legs.append({"entry": entry, "lot": lot_leg, "bar": j})
            # استاپ و خروج
            tot = sum(x["lot"] for x in legs)
            avg = sum(x["entry"] * x["lot"] for x in legs) / tot
            if stop_points > 0:
                adverse = (l[j] if side > 0 else h[j])
                if side * (adverse - avg) <= -stop_points:
                    stop_hit = True
                    break
            if len(legs) > 1:
                pass
            j += 1
        if not legs:
            i += 1
            continue

        # خروج: بستن کندل قرمز، یا استاپ، یا سقف کندل
        k = legs[-1]["bar"]
        why = "max_bars"
        exit_px = None
        tot = sum(x["lot"] for x in legs)
        avg = sum(x["entry"] * x["lot"] for x in legs) / tot
        while k < n and day[k] == d:
            if stop_points > 0:
                adverse = l[k] if side > 0 else h[k]
                if side * (adverse - avg) <= -stop_points:
                    why = "stop"
                    exit_px = avg - side * stop_points - half
                    break
            if k > legs[0]["bar"] and side * (c[k] - o[k]) < 0:
                why = "red_bar"
                exit_px = c[k] - side * half
                break
            if k - legs[0]["bar"] >= max_bars:
                why = "max_bars"
                exit_px = c[k] - side * half
                break
            k += 1
        if exit_px is None:
            k = min(k, n - 1)
            exit_px = c[k] - side * half

        pts = side * (exit_px - avg)
        pnl = pts * contract * tot
        eq += pnl
        if eq < 0:
            pnl += eq
            eq = 0.0
        events.append({"day": int(d), "i": int(i), "side": side,
                       "legs": len(legs), "lots": round(tot, 2),
                       "entry": round(float(avg), 2), "exit": round(float(exit_px), 2),
                       "points": round(float(pts), 3), "pnl": round(pnl, 2),
                       "why": why, "bars_held": int(k - legs[0]["bar"]),
                       "eq_after": round(eq, 2)})
        day_pnl[d] = day_pnl.get(d, 0.0) + pnl
        i = k + 1
        if eq <= 0:
            # BUG: این break کل ۹۵ روز را متوقف می‌کرد، نه فقط همان روز.
            # با reset-each-day هر روز باید مستقل ادامه پیدا کند.
            if reset_each_day:
                nxt = np.where(day > d)[0]
                i = int(nxt[0]) if len(nxt) else n
                eq = 0.0
                continue
            break
    return {"events": events, "day_pnl": day_pnl, "final_eq": eq}


# ------------------------------------------------------------------ main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", required=True)
    ap.add_argument("--equity", type=float, default=100.0)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--compound", action="store_true")
    ap.add_argument("--risk-pct", type=float, default=20.0)
    ap.add_argument("--spread", type=float, default=0.30,
                    help="اسپرد پرداختی هر پا، دلار (خبر: ۱ تا ۵)")
    ap.add_argument("--look-hours", type=float, default=4.0)
    ap.add_argument("--min-body", type=float, default=0.0)
    ap.add_argument("--min-range", type=float, default=0.0,
                    help="حداقل رنج کندل تریگر، دلار (جهش واقعی)")
    ap.add_argument("--max-legs", type=int, default=10)
    ap.add_argument("--stop-points", type=float, default=0.0)
    ap.add_argument("--max-bars", type=int, default=20)
    ap.add_argument("--side", type=int, default=0,
                    help="0=هر دو، 1=فقط خرید، -1=فقط فروش")
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    if np is None:
        print("ERROR: numpy لازم است.", file=sys.stderr)
        return 2

    data = load_m1(a.m1)
    if data is None or data["n"] < 1000:
        print("ERROR: کندل کافی خوانده نشد.", file=sys.stderr)
        return 2

    r = run(data, equity=a.equity, lot=a.lot, compound=a.compound,
            risk_pct=a.risk_pct, spread=a.spread,
            look_hours=a.look_hours, min_body=a.min_body, min_range=a.min_range,
            max_legs=a.max_legs, stop_points=a.stop_points,
            max_bars=a.max_bars, side_filter=a.side)

    ev = r["events"]
    print("=" * 92)
    print("روش مالک روی کندل M1 واقعی — بدون تیک مصنوعی")
    print("=" * 92)
    tag = f"compound {a.risk_pct:.0f}%" if a.compound else f"لات ثابت {a.lot}"
    print(f"  کندل {data['n']:,} | {tag} | حداکثر {a.max_legs} پا"
          f" | اسپرد {a.spread:g}$ | سقف {a.max_bars} کندل"
          f" | استاپ {a.stop_points:g} | سطح {a.look_hours:g}h"
          f" | رنج حداقل {a.min_range:g}$")
    print()
    if not ev:
        print("  هیچ رویدادی نبود.")
        return 0

    pnls = [e["pnl"] for e in ev]
    wins = [p for p in pnls if p > 0]
    print(f"  رویداد {len(ev)} | برد {100*len(wins)/len(ev):.0f}%"
          f" | میانه پا {statistics.median(e['legs'] for e in ev):.0f}"
          f" | بیشینه پا {max(e['legs'] for e in ev)}"
          f" | میانه نگهداری {statistics.median(e['bars_held'] for e in ev):.0f} کندل")
    kinds = {}
    for e in ev:
        kinds[e["why"]] = kinds.get(e["why"], 0) + 1
    print("  دلیل خروج: " + ", ".join(f"{k}={v}" for k, v in kinds.items()))
    print(f"  مجموع {sum(pnls):+.0f}$ | میانه هر رویداد "
          f"{statistics.median(pnls):+.1f}$")

    days = sorted(r["day_pnl"])
    pos = sum(1 for d in days if r["day_pnl"][d] > 0)
    print()
    print(f"  روزهای با معامله {len(days)} | مثبت {pos}"
          f" ({100*pos/len(days):.0f}%) | "
          f"{'بیشتر از نصف' if pos > len(days)/2 else 'نصف یا کمتر'}")
    best = max(days, key=lambda d: r["day_pnl"][d])
    worst = min(days, key=lambda d: r["day_pnl"][d])
    from datetime import datetime, timezone
    def dstr(d):
        return datetime.fromtimestamp(d * 86400, timezone.utc).strftime("%Y-%m-%d")
    print(f"  بهترین روز {dstr(best)} {r['day_pnl'][best]:+.0f}$"
          f" | بدترین {dstr(worst)} {r['day_pnl'][worst]:+.0f}$")
    print(f"  VERDICT: {'کاندید' if pos > len(days)/2 else 'لبه نیست'}"
          f"   (واحد = روز)")

    print("\n  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"events": ev,
                       "day_pnl": {dstr(d): round(v, 2) for d, v in r["day_pnl"].items()}},
                      fh, indent=1, ensure_ascii=False)
        print(f"  JSON: {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
