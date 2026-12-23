#!/usr/bin/env python3
"""
Phase 22: Real-Scale Empirical TP/SL Grid & Kinetic Dynamic Models Optimizer
============================================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (exact same engine as Phase 19/21:
       GS_1000 crosses ±1075 & |MA300 slope| > 0.10, cooldown=3,500 ticks).
Tracking Window: 6,000 ticks per trade.

Evaluates online (minimal RAM):
  - Experiment A: 48 Fixed Dollar-Scale TP/SL Barriers
      TP in ($20, $35, $50, $75, $100, $130, $160, $200)
      SL in ($15, $25, $35, $50, $70, $100)
  - Experiment B: 5 Kinetic Multi-Stage Models (K1..K5)
      Structural SL + Breakeven lock (+$3) + High-Water-Mark trailing + Hard TP
Both at $0.50 and $5.00 / ticket on 0.10 lot ($10 per $1 XAUUSD move).
"""

import os
import pickle
import sys
import time

TICK_FILES = [
    "/tmp/sep_ticks.pkl",
    "/tmp/2026-10-ticks.pkl",
    "/tmp/2026-11-ticks.pkl",
    "/tmp/2026-12-ticks.pkl",
]

GS_ENTRY_THR = 1075.0
SLOPE_ENTRY_THR = 0.10
COOLDOWN_TICKS = 3500
WINDOW_TICKS = 6000
LOT = 0.10
MULT = LOT * 100.0  # $10 per $1 move

TP_GRID = (20.0, 35.0, 50.0, 75.0, 100.0, 130.0, 160.0, 200.0)
SL_GRID = (15.0, 25.0, 35.0, 50.0, 70.0, 100.0)
BARRIERS = [(tp, sl) for sl in SL_GRID for tp in TP_GRID]
N_BAR = len(BARRIERS)

KINETIC_MODELS = [
    ("K1: SL-$45 + TP+$130 [P75 Base]", 45.0, 130.0, 1e9, 1e9, 0.0),
    ("K2: SL-$45 + BE+$25 + TP+$130", 45.0, 130.0, 25.0, 1e9, 0.0),
    ("K3: SL-$50 + BE+$30 + Tr65%@60 + TP+$160", 50.0, 160.0, 30.0, 60.0, 0.65),
    ("K4: SL-$40 + BE+$25 + Tr75%@50 + TP+$100", 40.0, 100.0, 25.0, 50.0, 0.75),
    ("K5: SL-$70 + BE+$35 + Tr70%@75 + TP+$200", 70.0, 200.0, 35.0, 75.0, 0.70),
]
N_KIN = len(KINETIC_MODELS)


class TickRingBuffer:
    __slots__ = ("capacity", "data", "size", "head")

    def __init__(self, capacity):
        self.capacity = capacity
        self.data = [0.0] * capacity
        self.size = 0
        self.head = 0

    def push(self, val):
        self.data[self.head] = val
        self.head = (self.head + 1) % self.capacity
        if self.size < self.capacity:
            self.size += 1

    def get_oldest(self):
        return self.data[0] if self.size < self.capacity else self.data[self.head]

    def get_latest(self):
        return self.data[(self.head - 1) % self.capacity]

    def get_at_lag(self, lag):
        if lag >= self.size:
            return self.data[0]
        return self.data[(self.head - 1 - lag) % self.capacity]


class RunningMA:
    __slots__ = ("length", "buf", "running_sum", "count")

    def __init__(self, length):
        self.length = length
        self.buf = TickRingBuffer(length + 10)
        self.running_sum = 0.0
        self.count = 0

    def update(self, val):
        self.buf.push(val)
        self.running_sum += val
        if self.count < self.length:
            self.count += 1
        else:
            self.running_sum -= self.buf.get_at_lag(self.length)
        return self.running_sum / self.count


def fmt_curr(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def stats_from_gross(gross_list, cost):
    net_list = [g - cost for g in gross_list]
    total_net = sum(net_list)
    gp = sum(x for x in net_list if x > 0)
    gn = abs(sum(x for x in net_list if x <= 0))
    pf = (gp / gn) if gn > 0 else (999.0 if gp > 0 else 0.0)
    wins = sum(1 for x in net_list if x > 0)
    wr = (wins / len(net_list) * 100.0) if net_list else 0.0
    cum = 0.0
    peak = 0.0
    mdd = 0.0
    for x in net_list:
        cum += x
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > mdd:
            mdd = dd
    return total_net, pf, wr, wins, len(net_list) - wins, mdd


def main():
    t0 = time.time()
    print("=" * 96)
    print("PHASE 22: REAL-SCALE DOLLAR TP/SL GRID & KINETIC DYNAMIC MODELS OPTIMIZER")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Clean Crossover Inception (GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f}, cooldown={COOLDOWN_TICKS})")
    print(f"Window:  {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Lot: {LOT:.2f} | Costs: $0.50 & $5.00 / ticket")
    print("=" * 96)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    ma850 = RunningMA(850)
    buf_ma850 = TickRingBuffer(250)
    ma300 = RunningMA(300)
    buf_ma300 = TickRingBuffer(20)
    buf_raw_gs = TickRingBuffer(1000)
    gs1000 = 0.0
    gs_cnt = 0

    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    total_ticks = 0

    active = []
    bar_gross = [[] for _ in range(N_BAR)]
    kin_gross = [[] for _ in range(N_KIN)]

    def finalize_trade(tr, last_gpnl):
        br = tr["bar"]
        for bi in range(N_BAR):
            v = br[bi]
            bar_gross[bi].append(v if v is not None else last_gpnl)
        kr = tr["kin"]
        for ki in range(N_KIN):
            v = kr[ki]
            kin_gross[ki].append(v if v is not None else last_gpnl)

    for fpath in files:
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            mid = (bid + ask) * 0.5

            m850 = ma850.update(mid)
            buf_ma850.push(m850)
            m300 = ma300.update(mid)
            buf_ma300.push(m300)

            raw_gs = (m850 - buf_ma850.get_at_lag(200)) * 100.0 if buf_ma850.size > 200 else 0.0
            gs1000 += raw_gs
            if gs_cnt < 1000:
                gs_cnt += 1
            else:
                gs1000 -= buf_raw_gs.get_oldest()
            buf_raw_gs.push(raw_gs)

            if cooldown > 0:
                cooldown -= 1
            elif global_idx >= 2000:
                slope = (buf_ma300.get_latest() - buf_ma300.get_at_lag(8)) * 100.0 if buf_ma300.size > 8 else 0.0
                side = 0
                if prev_gs < GS_ENTRY_THR and gs1000 >= GS_ENTRY_THR and slope > SLOPE_ENTRY_THR:
                    side = 1
                elif prev_gs > -GS_ENTRY_THR and gs1000 <= -GS_ENTRY_THR and slope < -SLOPE_ENTRY_THR:
                    side = -1
                if side != 0:
                    active.append({
                        "side": side,
                        "open_p": ask if side == 1 else bid,
                        "age": 0,
                        "last_gpnl": 0.0,
                        "bar": [None] * N_BAR,
                        "kin": [None] * N_KIN,
                        "k_peak": [0.0] * N_KIN,
                    })
                    cooldown = COOLDOWN_TICKS

            prev_gs = gs1000

            if active:
                keep = []
                for tr in active:
                    tr["age"] += 1
                    gpnl = ((bid - tr["open_p"]) if tr["side"] == 1 else (tr["open_p"] - ask)) * MULT
                    tr["last_gpnl"] = gpnl

                    br = tr["bar"]
                    for bi in range(N_BAR):
                        if br[bi] is None:
                            tp, sl = BARRIERS[bi]
                            if gpnl >= tp:
                                br[bi] = gpnl
                            elif gpnl <= -sl:
                                br[bi] = gpnl

                    kr = tr["kin"]
                    kp = tr["k_peak"]
                    for ki in range(N_KIN):
                        if kr[ki] is None:
                            if gpnl > kp[ki]:
                                kp[ki] = gpnl
                            _, sl_v, tp_v, be_act, tr_act, tr_ratio = KINETIC_MODELS[ki]
                            if gpnl >= tp_v:
                                kr[ki] = gpnl
                            else:
                                floor = -sl_v
                                if kp[ki] >= be_act and 3.0 > floor:
                                    floor = 3.0
                                if kp[ki] >= tr_act:
                                    tf = kp[ki] * tr_ratio
                                    if tf > floor:
                                        floor = tf
                                if gpnl <= floor:
                                    kr[ki] = gpnl

                    if tr["age"] >= WINDOW_TICKS:
                        finalize_trade(tr, gpnl)
                    else:
                        keep.append(tr)
                active = keep

            global_idx += 1
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for tr in active:
        finalize_trade(tr, tr["last_gpnl"])

    n_trades = len(bar_gross[0]) if bar_gross else 0
    print(f"\nTotal ticks: {total_ticks:,} | Valid crossover trades: {n_trades}")

    rows = []
    for bi, (tp, sl) in enumerate(BARRIERS):
        s05 = stats_from_gross(bar_gross[bi], 0.50)
        s50 = stats_from_gross(bar_gross[bi], 5.00)
        rows.append((tp, sl, s05, s50))

    print("\n" + "=" * 96)
    print("TABLE 1: TOP 10 REAL-SCALE DOLLAR TP/SL BARRIERS (COMMISSION = $0.50 / TICKET)")
    print("=" * 96)
    print(f"{'Rank':<5} | {'TP ($)':<7} | {'SL ($)':<7} | {'Net ($0.50)':<13} | {'PF':<6} | {'WR':<7} | {'W/L':<9} | {'MaxDD':<10}")
    print("-" * 96)
    for rank, (tp, sl, s05, _) in enumerate(sorted(rows, key=lambda x: x[2][0], reverse=True)[:10], 1):
        net, pf, wr, w, l, mdd = s05
        print(f"{rank:<5} | ${tp:<6.1f} | ${sl:<6.1f} | {fmt_curr(net):<13} | {pf:<6.2f} | {wr:<5.1f}% | {w}/{l:<4} | ${mdd:,.2f}")

    print("\n" + "=" * 96)
    print("TABLE 2: TOP 10 REAL-SCALE DOLLAR TP/SL BARRIERS (COMMISSION = $5.00 / TICKET)")
    print("=" * 96)
    print(f"{'Rank':<5} | {'TP ($)':<7} | {'SL ($)':<7} | {'Net ($5.00)':<13} | {'PF':<6} | {'WR':<7} | {'W/L':<9} | {'MaxDD':<10}")
    print("-" * 96)
    for rank, (tp, sl, _, s50) in enumerate(sorted(rows, key=lambda x: x[3][0], reverse=True)[:10], 1):
        net, pf, wr, w, l, mdd = s50
        print(f"{rank:<5} | ${tp:<6.1f} | ${sl:<6.1f} | {fmt_curr(net):<13} | {pf:<6.2f} | {wr:<5.1f}% | {w}/{l:<4} | ${mdd:,.2f}")

    print("\n" + "=" * 112)
    print("TABLE 3: KINETIC MULTI-STAGE DYNAMIC MODELS (K1..K5)")
    print("=" * 112)
    print(f"{'Model':<42} | {'Net ($0.50)':<12} | {'PF':<5} | {'WR':<6} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 112)
    for ki, km in enumerate(KINETIC_MODELS):
        net05, pf05, wr05, _, _, _ = stats_from_gross(kin_gross[ki], 0.50)
        net50, pf50, wr50, _, _, _ = stats_from_gross(kin_gross[ki], 5.00)
        print(f"{km[0]:<42} | {fmt_curr(net05):<12} | {pf05:<5.2f} | {wr05:<5.1f}% | {fmt_curr(net50):<12} | {pf50:<5.2f} | {wr50:<5.1f}%")

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
