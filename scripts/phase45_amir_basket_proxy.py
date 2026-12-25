#!/usr/bin/env python3
"""
Phase 45: Amir Basket-Exit Proxy Test on 6 Months (Jul-Dec 2026)
================================================================
Tests a pure tick-driven entry + Amir-style basket exit (no per-trade SL,
cluster closing of all open trades at a basket profit target, long holding horizon)
across:
  - Unseen OOS: Jul-Aug 2026 (/tmp/2026-07-ticks.pkl, /tmp/2026-08-ticks.pkl)
  - Main 4 mo:  Sep-Dec 2026 (/tmp/sep_ticks.pkl, /tmp/2026-10..12-ticks.pkl)
Zero lookahead, zero dependency on ReportHistory-amir.csv.
"""
import glob
import math
import os
import pickle
import sys
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

MONTHS = [
    ("2026-07", "UNSEEN", ["2026-07", "jul"]),
    ("2026-08", "UNSEEN", ["2026-08", "aug"]),
    ("2026-09", "MAIN",   ["sep_ticks", "2026-09", "sep"]),
    ("2026-10", "MAIN",   ["2026-10", "oct"]),
    ("2026-11", "MAIN",   ["2026-11", "nov"]),
    ("2026-12", "MAIN",   ["2026-12", "dec"]),
]

CONFIGS = [
    # (id, label, basket_tp_per_trade, max_pos, min_gap_ticks, basket_sl)
    {"id": "B01", "name": "Basket TP=$5/tr  maxP=5  noSL",   "tp_per": 5.0,  "max_pos": 5, "gap": 1500, "bsl": 99999.0},
    {"id": "B02", "name": "Basket TP=$8/tr  maxP=5  noSL",   "tp_per": 8.0,  "max_pos": 5, "gap": 1500, "bsl": 99999.0},
    {"id": "B03", "name": "Basket TP=$5/tr  maxP=8  BSL=$60","tp_per": 5.0,  "max_pos": 8, "gap": 1500, "bsl": 60.0},
    {"id": "B04", "name": "Basket TP=$8/tr  maxP=8  BSL=$80","tp_per": 8.0,  "max_pos": 8, "gap": 1500, "bsl": 80.0},
    {"id": "B05", "name": "Basket TP=$10/tr maxP=5  BSL=$50","tp_per": 10.0, "max_pos": 5, "gap": 2000, "bsl": 50.0},
    {"id": "B06", "name": "Basket TP=$5/tr  maxP=3  BSL=$30","tp_per": 5.0,  "max_pos": 3, "gap": 2000, "bsl": 30.0},
]


def find_pkl(pats):
    for fp in sorted(glob.glob("/tmp/*.pkl")):
        fn = os.path.basename(fp).lower()
        if "raw" in fn:
            continue
        if any(p in fn for p in pats):
            return fp
    return None


def extract_ba(t):
    if isinstance(t, dict):
        return float(t["bid"]), float(t["ask"])
    if hasattr(t, "bid") and hasattr(t, "ask"):
        return float(t.bid), float(t.ask)
    return float(t[1]), float(t[2])


def run_month(ticks, cfg, comm_per_trade=0.05):
    tp_per = cfg["tp_per"]
    max_pos = cfg["max_pos"]
    gap = cfg["gap"]
    bsl = cfg["bsl"]

    ma300_buf = deque(maxlen=300)
    ma850_buf = deque(maxlen=850)
    ma2000_buf = deque(maxlen=2000)
    ma300_hist = deque(maxlen=25)
    grad_buf = deque(maxlen=1000)
    sum300 = sum850 = sum2000 = gs_val = 0.0

    # Open basket: list of (dir: +1/-1, entry_price, entry_idx)
    basket = []
    last_entry = -999999
    closed_baskets = []
    closed_trades = []
    bal = peak = max_dd = 0.0

    for i, t in enumerate(ticks):
        bid, ask = extract_ba(t)
        mid = (bid + ask) * 0.5

        if len(ma300_buf) == 300:
            sum300 -= ma300_buf[0]
        ma300_buf.append(mid)
        sum300 += mid
        ma300 = sum300 / len(ma300_buf)
        ma300_hist.append(ma300)

        if len(ma850_buf) == 850:
            sum850 -= ma850_buf[0]
        ma850_buf.append(mid)
        sum850 += mid
        ma850 = sum850 / len(ma850_buf)

        if len(ma2000_buf) == 2000:
            sum2000 -= ma2000_buf[0]
        ma2000_buf.append(mid)
        sum2000 += mid
        ma2000 = sum2000 / len(ma2000_buf)

        grad = (ma300 - ma300_hist[-21]) / 20.0 * 10000.0 if len(ma300_hist) >= 21 else 0.0
        if len(grad_buf) == 1000:
            gs_val -= grad_buf[0]
        grad_buf.append(grad)
        gs_val += grad

        if basket:
            bpnl = 0.0
            for d, ep, _ in basket:
                bpnl += ((bid - ep) if d == 1 else (ep - ask)) - comm_per_trade
            cur_eq = bal + bpnl
            if cur_eq > peak:
                peak = cur_eq
            dd = peak - cur_eq
            if dd > max_dd:
                max_dd = dd
            target = tp_per * len(basket)
            if bpnl >= target or bpnl <= -bsl:
                for d, ep, ei in basket:
                    p = ((bid - ep) if d == 1 else (ep - ask)) - comm_per_trade
                    closed_trades.append(p)
                closed_baskets.append(bpnl)
                bal += bpnl
                if bal > peak:
                    peak = bal
                basket.clear()
                last_entry = i

        if len(ma2000_buf) < 2000 or len(basket) >= max_pos or (i - last_entry) < gap:
            continue

        # Pure tick-driven entry aligned with macro trend
        if gs_val > 350.0 and ma300 > ma850 > ma2000:
            if not basket or basket[0][0] == 1:
                basket.append((1, ask, i))
                last_entry = i
        elif gs_val < -350.0 and ma300 < ma850 < ma2000:
            if not basket or basket[0][0] == -1:
                basket.append((-1, bid, i))
                last_entry = i

    # Close any remaining basket at month end (mark-to-market)
    if basket:
        bid, ask = extract_ba(ticks[-1])
        bpnl = 0.0
        for d, ep, _ in basket:
            p = ((bid - ep) if d == 1 else (ep - ask)) - comm_per_trade
            bpnl += p
            closed_trades.append(p)
        closed_baskets.append(bpnl)
        bal += bpnl

    return closed_trades, closed_baskets, max_dd


def summarize(trades):
    if not trades:
        return 0, 0.0, 0.0, 0.0
    n = len(trades)
    wr = sum(1 for p in trades if p > 0) / n * 100.0
    net = sum(trades)
    gp = sum(p for p in trades if p > 0)
    gl = -sum(p for p in trades if p < 0)
    pf = gp / gl if gl > 1e-9 else 99.9
    return n, wr, net, pf


def main():
    t0 = time.time()
    print("=" * 120)
    print("Phase 45: Amir Basket-Exit Proxy Test (Pure Tick Entry, Cluster Basket Exit) — 6 Months (Jul-Dec 2026)")
    print("=" * 120)

    loaded = []
    for ym, grp, pats in MONTHS:
        fp = find_pkl(pats)
        if not fp:
            print(f"[-] Missing {ym}")
            continue
        with open(fp, "rb") as f:
            d = pickle.load(f)
        ticks = d if isinstance(d, list) else d.get("ticks", [])
        print(f"  Loaded {ym} ({grp:<6}): {len(ticks):>9,} ticks from {fp}")
        loaded.append((ym, grp, ticks))

    print("\n" + "-" * 120)
    print(f"{'ID':<4} | {'Config':<30} | {'UNSEEN Jul-Aug':<34} | {'MAIN Sep-Dec':<34} | {'MaxDD$':>7}")
    print("-" * 120)
    for cfg in CONFIGS:
        unseen_tr, main_tr = [], []
        worst_dd = 0.0
        for ym, grp, ticks in loaded:
            tr, _bk, dd = run_month(ticks, cfg)
            if dd > worst_dd:
                worst_dd = dd
            if grp == "UNSEEN":
                unseen_tr.extend(tr)
            else:
                main_tr.extend(tr)
        un, uwr, unet, upf = summarize(unseen_tr)
        mn, mwr, mnet, mpf = summarize(main_tr)
        print(
            f"{cfg['id']:<4} | {cfg['name']:<30} | "
            f"N={un:<4} WR={uwr:4.1f}% Net={unet:+7.2f} PF={upf:4.2f} | "
            f"N={mn:<4} WR={mwr:4.1f}% Net={mnet:+7.2f} PF={mpf:4.2f} | "
            f"{worst_dd:7.2f}"
        )
    print("-" * 120)
    print(f"Completed in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
