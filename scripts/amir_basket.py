#!/usr/bin/env python3
# scripts/amir_basket.py  —  python amir_basket.py basket ReportHistory-amir.csv
#                                        [--bars m5.csv] [--gap 10] [--split-side]
from __future__ import annotations
import argparse, csv, re
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean, median
from typing import Optional

USD_PER_LOT_PER_DOLLAR = 100.0   # XAUUSD: 1 lot = 100 oz
FMT = ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y-%m-%d %H:%M:%S",
       "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
       "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M")


def fnum(x) -> float:
    if x is None:
        return 0.0
    s = str(x).replace("\u00a0", " ").strip().replace(" ", "")
    if not s or s in {"-", "—", "N/A"}:
        return 0.0
    neg = s.startswith("-")
    s = s.lstrip("-").strip("()")
    if "," in s and "." not in s and len(s.split(",")[-1]) in (1, 2):
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    try:
        v = float(s)
    except ValueError:
        return 0.0
    return -v if neg else v


def ptime(x) -> Optional[datetime]:
    s = re.sub(r"\s+", " ", str(x or "").replace("\u00a0", " ").strip())
    for f in FMT:
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    return None


def cells(line: str):
    d = ";" if ";" in line else ("\t" if "\t" in line else ",")
    return [c.strip() for c in next(csv.reader([line], delimiter=d))]


def _n(c: str) -> str:
    return re.sub(r"[^a-z0-9]", "", c.lower())


def map_header(header):
    idx, t, p = {}, 0, 0
    for i, h in enumerate(header):
        k = _n(h)
        if k in ("time", "datetime", "opentime"):
            idx["open_time" if t == 0 else "close_time"] = i; t += 1
        elif k == "price":
            idx["open_price" if p == 0 else "close_price"] = i; p += 1
        elif k in ("position", "positionid", "pos", "ticket"): idx["pos"] = i
        elif k in ("symbol", "asset"): idx["symbol"] = i
        elif k == "type": idx["type"] = i
        elif k == "volume": idx["volume"] = i
        elif k == "sl": idx["sl"] = i
        elif k == "tp": idx["tp"] = i
        elif k in ("commission", "comm"): idx["commission"] = i
        elif k == "swap": idx["swap"] = i
        elif k == "profit": idx["profit"] = i
    return idx


STOP_WORDS = {"orders", "deals", "summary", "openpositions", "balance", "balances"}


@dataclass
class Pos:
    pid: str = ""
    symbol: str = ""
    side: str = ""
    volume: float = 0.0
    open_price: float = 0.0
    tp: float = 0.0
    open_time: Optional[datetime] = None
    close_time: Optional[datetime] = None
    close_price: float = 0.0
    net: float = 0.0

    @property
    def is_buy(self) -> bool:
        return "sell" not in self.side.lower()


def load_positions(path):
    raw = open(path, encoding="utf-8-sig", errors="ignore").read().splitlines()
    idx, agg = None, {}
    for line in raw:
        if not line.strip():
            continue
        c = cells(line)
        if c and _n(c[0]) in STOP_WORDS:
            break
        small = [_n(x) for x in c]
        if "position" in small and "symbol" in small and "type" in small:
            idx = map_header(c); continue
        if not idx:
            continue
        g = lambda k: c[idx[k]] if k in idx and idx[k] < len(c) else ""
        ot = ptime(g("open_time"))
        if not ot:
            continue
        p = Pos(pid=g("pos"), symbol=g("symbol"), side=g("type"),
                volume=fnum(g("volume")), open_price=fnum(g("open_price")),
                tp=fnum(g("tp")), open_time=ot,
                close_time=ptime(g("close_time")) or ot,
                close_price=fnum(g("close_price")),
                net=fnum(g("profit")) + fnum(g("commission")) + fnum(g("swap")))
        if p.pid in agg:
            a = agg[p.pid]
            a.volume += p.volume; a.net += p.net
            a.open_time = min(a.open_time, p.open_time)
            a.close_time = max(a.close_time, p.close_time)
        else:
            agg[p.pid] = p
    return sorted(agg.values(), key=lambda x: x.open_time)


def load_bars(path):
    lines = open(path, encoding="utf-8-sig", errors="ignore").read().splitlines()
    hi, lo, cl, start = 2, 3, 4, 0
    head = [_n(x) for x in cells(lines[0])] if lines else []
    if any(h in ("high", "h") for h in head):
        start = 1
        ix = {n: k for k, n in enumerate(head)}
        hi = next(ix[h] for h in ("high", "h") if h in ix)
        lo = next(ix[h] for h in ("low", "l") if h in ix)
        cl = next((ix[h] for h in ("close", "c") if h in ix), hi)
    bars = []
    for line in lines[start:]:
        c = cells(line)
        if len(c) <= max(hi, lo):
            continue
        t = ptime(c[0])
        if t:
            bars.append((t, fnum(c[hi]), fnum(c[lo]), fnum(c[cl])))
    bars.sort(key=lambda b: b[0])
    return bars


def segment(ps, gap_min=10.0, split_side=False):
    out, cur = [], []
    for p in ps:
        if cur:
            last_close = max(x.close_time for x in cur)
            same = (p.symbol == cur[-1].symbol) and (not split_side or p.is_buy == cur[-1].is_buy)
            if (p.open_time - last_close) > timedelta(minutes=gap_min) or not same:
                out.append(cur); cur = []
        cur.append(p)
    if cur:
        out.append(cur)
    return out


def floating(basket, price):
    tot = 0.0
    for p in basket:
        if p.is_buy:
            tot += p.volume * USD_PER_LOT_PER_DOLLAR * (price - p.open_price)
        else:
            tot += p.volume * USD_PER_LOT_PER_DOLLAR * (p.open_price - price)
    return tot


def mae(basket, bars):
    t0 = min(p.open_time for p in basket)
    t1 = max(p.close_time for p in basket)
    worst = 0.0
    for t, h, l, _ in bars:
        if t < t0 - timedelta(minutes=5):
            continue
        if t > t1:
            break
        live = [p for p in basket if p.open_time <= t]
        if not live:
            continue
        px = l if live[0].is_buy else h
        worst = min(worst, floating(live, px))
    return worst


def single_lot(basket, bars, lot=0.01):
    first = basket[0]
    t0, t1 = first.open_time, max(p.close_time for p in basket)
    exit_px = None
    for t, h, l, c in bars:
        if t >= t1:
            exit_px = c; break
    if exit_px is None:
        return 0.0, 0.0
    d = 1 if first.is_buy else -1
    pnl = d * lot * USD_PER_LOT_PER_DOLLAR * (exit_px - first.open_price)
    worst = 0.0
    for t, h, l, _ in bars:
        if t < t0:
            continue
        if t > t1:
            break
        px = l if first.is_buy else h
        worst = min(worst, d * lot * USD_PER_LOT_PER_DOLLAR * (px - first.open_price))
    return pnl, worst


def run(path, bars_path=None, gap=10.0, split_side=False):
    ps = load_positions(path)
    bs = segment(ps, gap, split_side)
    bars = load_bars(bars_path) if bars_path else []

    print(f"=== گزارش سبد امیر (gap={gap}m) ===")
    print(f"پوزیشن‌ها: {len(ps)} | سبدها: {len(bs)} | میانگین لِگ: {len(ps)/len(bs):.1f}")
    print(f"حجم کل: {sum(p.volume for p in ps):.2f} لات | سود کل: {sum(p.net for p in ps):,.2f}")

    buys = [p for p in ps if p.is_buy]
    sells = [p for p in ps if not p.is_buy]
    for name, grp in (("خرید", buys), ("فروش", sells)):
        if grp:
            print(f"  {name}: n={len(grp)} vol={sum(p.volume for p in grp):.2f} "
                  f"net={sum(p.net for p in grp):,.2f} "
                  f"avg={mean(p.net for p in grp):+,.2f}")

    nets = [sum(p.net for p in b) for b in bs]
    legs = [len(b) for b in bs]
    print(f"\nسود هر سبد: میانگین={mean(nets):+,.2f} میانه={median(nets):+,.2f} "
          f"بدترین={min(nets):+,.2f} بهترین={max(nets):+,.2f}")
    print(f"لِگ هر سبد: میانه={median(legs):.0f} حداکثر={max(legs)}")
    print(f"سبد سودده: {sum(1 for n in nets if n > 0)}/{len(nets)}")

    print("\nنمونه نردبان حجم (۵ سبد نخست):")
    for b in bs[:5]:
        v = [round(p.volume, 2) for p in sorted(b, key=lambda x: x.open_time)]
        print("  ", v[:20], "..." if len(v) > 20 else "")

    steps, tps = [], []
    for b in bs:
        seq = sorted(b, key=lambda x: x.open_time)
        for i in range(1, len(seq)):
            d = seq[i].open_price - seq[i - 1].open_price
            if seq[i].is_buy and d < 0:
                steps.append(-d)
            elif (not seq[i].is_buy) and d > 0:
                steps.append(d)
        for p in seq:
            if p.tp > 0:
                tps.append(abs(p.tp - p.open_price))
    if steps:
        print(f"\nفاصله افزودن (خلاف جهت): میانه={median(steps):.2f}$ "
              f"میانگین={mean(steps):.2f}$ n={len(steps)}")
    if tps:
        print(f"فاصله TP از ورود: میانه={median(tps):.2f}$ n={len(tps)}")

    if bars:
        ms = [mae(b, bars) for b in bs]
        print(f"\n--- ریسک ---")
        print(f"MAE (بدترین ضرر شناور هر سبد): میانگین={mean(ms):,.2f}$ "
              f"p90={sorted(ms)[int(len(ms)*0.9)]:,.2f}$ بدترین={min(ms):,.2f}$")
        if min(ms) < 0:
            print(f"نسبت سود/ریسک: میانگین سود سبد {mean(nets):,.2f}$ ÷ ماکس MAE {abs(min(ms)):,.2f}$ "
                  f"= {mean(nets)/abs(min(ms)):.2f}")
        cf = [single_lot(b, bars) for b in bs]
        print(f"ضدآزمون تک‌لات: سود={sum(x[0] for x in cf):,.2f}$ "
              f"بدترین MAE={min(x[1] for x in cf):,.2f}$")
        print(f"سبد واقعی: سود={sum(nets):,.2f}$ بدترین MAE={min(ms):,.2f}$")

    print("\n--- حساسیت خوشه‌بندی (gap) ---")
    for g in (2, 5, 10, 30, 60):
        print(f"  gap={g:2d}m -> {len(segment(ps, g, split_side))} سبد")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", nargs="?", default="basket")
    ap.add_argument("csv")
    ap.add_argument("--bars")
    ap.add_argument("--gap", type=float, default=10.0)
    ap.add_argument("--split-side", action="store_true")
    args = ap.parse_args()
    run(args.csv, args.bars, args.gap, args.split_side)
