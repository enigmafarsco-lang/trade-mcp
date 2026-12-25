#!/usr/bin/env python3
import sys, bisect
from datetime import timedelta
import numpy as np
from amir_starter import parse_mt5_report, parse_candles


def sign(p):
    return 1 if p.direction == "BUY" else -1


def best_offset(pos, c, tol=0.5):
    t = [x[0] for x in c]
    res = []
    for h in range(-12, 13):
        hit = 0
        for p in pos:
            x = p.open_time + timedelta(hours=h)
            i = bisect.bisect_right(t, x) - 1
            if i >= 0 and x - t[i] < timedelta(minutes=5):
                hit += c[i][3] - tol <= p.open_price <= c[i][2] + tol
        res.append((hit / len(pos), -abs(h), h))
    r, _, h = max(res)
    return h, r


def baskets(pos, gap_min):
    out = []
    for d in ("BUY", "SELL"):
        end = None
        for p in sorted((q for q in pos if q.direction == d), key=lambda q: q.open_time):
            if end is None or p.open_time > end + timedelta(minutes=gap_min):
                out.append([p])
                end = p.close_time
            else:
                out[-1].append(p)
                end = max(end, p.close_time)
    return out


def main(report, candles):
    pos, c = parse_mt5_report(report), parse_candles(candles)
    h, r = best_offset(pos, c)
    print(f"ساعت: offset={h:+d}h | تطابق قیمت ورود={r:.1%}")
    if r < 0.8:
        sys.exit("STOP: قیمت‌ها با کندل‌ها نمی‌خوانند (ساعت، نماد یا بروکر را بررسی کنید).")
    for p in pos:
        p.open_time += timedelta(hours=h)
        p.close_time += timedelta(hours=h)
    for g in (0, 1, 10):
        print(f"استارتر جدا برای هر جهت، فاصله {g} دقیقه: {len(baskets(pos, g))}")
    B = baskets(pos, 0)
    n = np.array([len(b) for b in B])
    print(f"تعداد پوزیشن هر سبد: میانه={np.median(n):.0f} p90={np.percentile(n, 90):.0f} max={n.max()}")
    against, dist, ratio = [], [], []
    for b in B:
        for k in range(1, len(b)):
            p = b[k]
            live = [q for q in b[:k] if q.close_time > p.open_time]
            if not live:
                continue
            q = live[-1]
            m = (p.open_price - q.open_price) * sign(p)
            against.append(m < 0)
            dist.append(abs(m))
            if q.volume:
                ratio.append(p.volume / q.volume)
    if against:
        print(
            f"افزودن خلاف جهت قیمت: {np.mean(against):.1%} | فاصله میانه={np.median(dist):.2f}$ "
            f"| نسبت حجم میانه={np.median(ratio):.2f} p90={np.percentile(ratio, 90):.2f}"
        )
    k = [
        p.profit / ((p.close_price - p.open_price) * sign(p) * p.volume)
        for p in pos
        if p.volume and abs(p.close_price - p.open_price) > 0.5
    ]
    size = float(np.median(k))
    print(f"ارزش هر ۱$ حرکت برای ۱ لات: {size:.1f}")
    op = sorted(pos, key=lambda p: p.open_time)
    j, live, realized, worst, maxlot, peak, dd = 0, [], 0.0, (0.0, None), 0.0, 0.0, 0.0
    for t, o, hi, lo, cl, _ in c:
        end = t + timedelta(minutes=5)
        while j < len(op) and op[j].open_time < end:
            live.append(op[j])
            j += 1
        realized += sum(p.profit for p in live if p.close_time < end)
        live = [p for p in live if p.close_time >= end]
        fl = min(sum((x - p.open_price) * sign(p) * p.volume * size for p in live) for x in (lo, hi))
        maxlot = max(maxlot, sum(p.volume for p in live))
        if fl < worst[0]:
            worst = (fl, t)
        peak = max(peak, realized)
        dd = max(dd, peak - (realized + fl))
    print(f"بدترین ضرر شناور: {worst[0]:,.0f}$ در {worst[1]}")
    print(f"بیشترین افت سرمایه (با شناور): {dd:,.0f}$ | بیشترین لات همزمان: {maxlot:.2f}")
    net = sorted(sum(p.profit for p in b) for b in B)
    print(f"سبدها: {len(net)} | سودده: {np.mean(np.array(net) > 0):.1%} | ۵ بدترین: {[round(x) for x in net[:5]]}")


if __name__ == "__main__":
    main(*sys.argv[1:3])
