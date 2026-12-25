#!/usr/bin/env python3
"""
Phase 26: Symmetrical Momentum-Wave Rider & Structural Trend-Death Engine
==========================================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10, cooldown=3,500).
Window: 6,000 ticks per trade.

Evaluates 6 symmetrical momentum strategies online at both $0.50 and $5.00 / ticket:
  1. Baseline (Phase 25 best): Dual Macro (MA300>MA850>MA2000) + Fixed TP=$75 / SL=$100
  2. Trend Death Cut: Dual Macro + exit if step>=50, MA300 slope flips & PnL<-$10 + TP=$75/SL=$100
  3. Uncapped Wave Rider: Dual Macro + exit on GS decay (<400) after +$30 peak + SL=$100
  4. Full Symmetrical: Dual Macro + Trend Death + Wave Decay + Trail 60%@+$60 + SL=$90
  5. Master Symmetrical: Dual Macro + MA2000 slope + Full Symmetrical (Trail 65%@+$55, SL=$85)
  6. SuperAlpha: Dual Macro + MA2000 slope + GS accel + Full Symmetrical (Trail 70%@+$50, SL=$80)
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
MULT = LOT * 100.0

# (label, need_slope, need_accel, mode, tp, sl, min_act, tr_act, tr_ratio)
STRATEGIES = [
    ("1. Baseline: DualMacro + Fixed TP=$75/SL=$100",       False, False, "fixed",   75.0, 100.0,  0.0, 9999.0, 0.0),
    ("2. TrendDeathCut + DualMacro + TP=$75/SL=$100",       False, False, "death",   75.0, 100.0,  0.0, 9999.0, 0.0),
    ("3. WaveRider (GS<400 @+$30) + SL=$100",               False, False, "rider",  999.0, 100.0, 30.0, 9999.0, 0.0),
    ("4. FullSym: Death+Wave+Tr60%@60 + SL=$90",            False, False, "sym",    999.0,  90.0, 30.0,   60.0, 0.60),
    ("5. MasterSym: MA2000Slope+Tr65%@55 + SL=$85",         True,  False, "sym",    999.0,  85.0, 30.0,   55.0, 0.65),
    ("6. SuperAlpha: MA2000Slope+Accel+Tr70%@50 + SL=$80",  True,  True,  "sym",    999.0,  80.0, 25.0,   50.0, 0.70),
]
N_STRAT = len(STRATEGIES)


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


def main():
    t0 = time.time()
    print("=" * 116)
    print("PHASE 26: SYMMETRICAL MOMENTUM-WAVE RIDER & STRUCTURAL TREND-DEATH ENGINE")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Clean Crossover Inception (GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f}, cooldown={COOLDOWN_TICKS})")
    print(f"Window:  {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Lot: {LOT:.2f} | Costs: $0.50 & $5.00 / ticket")
    print("=" * 116)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    ma300 = RunningMA(300)
    buf_ma300 = TickRingBuffer(20)
    ma850 = RunningMA(850)
    buf_ma850 = TickRingBuffer(250)
    ma2000 = RunningMA(2000)
    buf_ma2000 = TickRingBuffer(60)
    buf_raw_gs = TickRingBuffer(1000)
    buf_gs_hist = TickRingBuffer(20)
    gs1000 = 0.0
    gs_cnt = 0

    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    total_ticks = 0

    active = []
    strat_gross = [[] for _ in range(N_STRAT)]

    def finalize_trade(tr, last_gpnl):
        if tr["age"] < 300:
            return
        m_dual, m_slope, m_accel = tr["flags"]
        if not m_dual:
            return
        sr = tr["sr"]
        for si in range(N_STRAT):
            if STRATEGIES[si][1] and not m_slope:
                continue
            if STRATEGIES[si][2] and not m_accel:
                continue
            v = sr[si]
            strat_gross[si].append(v if v is not None else last_gpnl)

    for fpath in files:
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            mid = (bid + ask) * 0.5

            m300 = ma300.update(mid)
            buf_ma300.push(m300)
            m850 = ma850.update(mid)
            buf_ma850.push(m850)
            m2000 = ma2000.update(mid)
            buf_ma2000.push(m2000)

            raw_gs = (m850 - buf_ma850.get_at_lag(200)) * 100.0 if buf_ma850.size > 200 else 0.0
            gs1000 += raw_gs
            if gs_cnt < 1000:
                gs_cnt += 1
            else:
                gs1000 -= buf_raw_gs.get_oldest()
            buf_raw_gs.push(raw_gs)
            buf_gs_hist.push(gs1000)

            m300_slope = (buf_ma300.get_latest() - buf_ma300.get_at_lag(8)) * 100.0 if buf_ma300.size > 8 else 0.0

            if cooldown > 0:
                cooldown -= 1
            elif global_idx >= 2000:
                side = 0
                if prev_gs < GS_ENTRY_THR and gs1000 >= GS_ENTRY_THR and m300_slope > SLOPE_ENTRY_THR:
                    side = 1
                elif prev_gs > -GS_ENTRY_THR and gs1000 <= -GS_ENTRY_THR and m300_slope < -SLOPE_ENTRY_THR:
                    side = -1
                if side != 0:
                    m2000_slope = (buf_ma2000.get_latest() - buf_ma2000.get_at_lag(50)) * 100.0 if buf_ma2000.size > 50 else 0.0
                    dgs = (gs1000 - buf_gs_hist.get_at_lag(10)) / 10.0 if buf_gs_hist.size > 10 else 0.0
                    if side == 1:
                        m_dual = (m300 > m850 and m850 > m2000)
                        m_slope = (m2000_slope > 0.0)
                        m_accel = (dgs > 0.0)
                    else:
                        m_dual = (m300 < m850 and m850 < m2000)
                        m_slope = (m2000_slope < 0.0)
                        m_accel = (dgs < 0.0)
                    if m_dual:
                        active.append({
                            "side": side,
                            "open_p": ask if side == 1 else bid,
                            "flags": (m_dual, m_slope, m_accel),
                            "age": 0,
                            "last_gpnl": 0.0,
                            "sr": [None] * N_STRAT,
                            "sp": [0.0] * N_STRAT,
                        })
                    cooldown = COOLDOWN_TICKS

            prev_gs = gs1000

            if active:
                td_buy = (m300_slope < -0.05)
                td_sell = (m300_slope > 0.05)
                wd_buy = (gs1000 < 400.0)
                wd_sell = (gs1000 > -400.0)

                keep = []
                for tr in active:
                    step = tr["age"]
                    side = tr["side"]
                    gpnl = ((bid - tr["open_p"]) if side == 1 else (tr["open_p"] - ask)) * MULT
                    tr["last_gpnl"] = gpnl
                    td = td_buy if side == 1 else td_sell
                    wd = wd_buy if side == 1 else wd_sell

                    sr = tr["sr"]
                    sp = tr["sp"]
                    for si in range(N_STRAT):
                        if sr[si] is None:
                            if gpnl > sp[si]:
                                sp[si] = gpnl
                            _, _, _, mode, tp_v, sl_v, min_act, tr_act, tr_ratio = STRATEGIES[si]
                            if mode == "fixed":
                                if gpnl >= tp_v or gpnl <= -sl_v:
                                    sr[si] = gpnl
                            elif mode == "death":
                                if gpnl >= tp_v or gpnl <= -sl_v:
                                    sr[si] = gpnl
                                elif step >= 50 and td and gpnl < -10.0:
                                    sr[si] = gpnl
                            elif mode == "rider":
                                if sp[si] >= min_act and wd:
                                    sr[si] = gpnl
                                elif gpnl <= -sl_v:
                                    sr[si] = gpnl
                            elif mode == "sym":
                                if sp[si] >= tr_act and gpnl <= sp[si] * tr_ratio:
                                    sr[si] = gpnl
                                elif sp[si] >= min_act and wd:
                                    sr[si] = gpnl
                                elif step >= 40 and td and gpnl < -15.0:
                                    sr[si] = gpnl
                                elif gpnl <= -sl_v:
                                    sr[si] = gpnl

                    tr["age"] = step + 1
                    if tr["age"] >= WINDOW_TICKS:
                        finalize_trade(tr, gpnl)
                    else:
                        keep.append(tr)
                active = keep

            global_idx += 1
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for tr in active:
        finalize_trade(tr, tr["last_gpnl"])

    print(f"\nTotal ticks: {total_ticks:,}")
    print("\n" + "=" * 116)
    print("TABLE 1: SYMMETRICAL MOMENTUM-WAVE RIDER STRATEGIES ($0.50 & $5.00 / TICKET)")
    print("=" * 116)
    print(f"{'Strategy':<50} | {'N':<5} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 116)
    for si, st in enumerate(STRATEGIES):
        g = strat_gross[si]
        if not g:
            continue
        n05 = [x - 0.50 for x in g]
        n50 = [x - 5.00 for x in g]
        gp05 = sum(x for x in n05 if x > 0)
        gn05 = abs(sum(x for x in n05 if x <= 0))
        pf05 = gp05 / gn05 if gn05 > 0 else 99.0
        gp50 = sum(x for x in n50 if x > 0)
        gn50 = abs(sum(x for x in n50 if x <= 0))
        pf50 = gp50 / gn50 if gn50 > 0 else 99.0
        wr = sum(1 for x in n05 if x > 0) / len(n05) * 100.0
        print(
            f"{st[0]:<50} | {len(g):<5} | {fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | "
            f"{fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
