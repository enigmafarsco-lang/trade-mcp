#!/usr/bin/env python3
"""
Phase 24: Structural Invalidation & Directional Macro Alignment Lab
====================================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10, cooldown=3,500).
Window: 6,000 ticks per trade.

Evaluates 6 structural benchmark models at both $0.50 and $5.00 / ticket:
  1. Baseline: Fixed TP=$75 / SL=$100
  2. Macro MA Alignment (MA300 vs MA850) + TP=$75 / SL=$100
  3. Structural GS Inversion (GS1000 flips across 0 while PnL<0) + TP=$90 / SL=$100
  4. MA50/MA300 Death Cross (while PnL<0) + TP=$120 / SL=$100
  5. Asymmetric Directional (BUY=$110/$85, SELL=$85/$75) + GS Inversion
  6. Combined: Macro Align + GS Inversion + Trail 60% after +$50 + Asym TP/SL (BUY=$130/$85, SELL=$95/$75)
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

MODELS = [
    # (label, macro_only, tp_b, sl_b, tp_s, sl_s, use_gs_inv, use_ma_cross, tr_act, tr_ratio)
    ("1. Baseline: Fixed TP=$75 / SL=$100",                   False,  75.0, 100.0,  75.0, 100.0, False, False, 9999.0, 0.0),
    ("2. Macro Align (MA300 vs MA850) + TP=$75/SL=$100",      True,   75.0, 100.0,  75.0, 100.0, False, False, 9999.0, 0.0),
    ("3. GS Inversion (GS<0) + TP=$90/SL=$100",               False,  90.0, 100.0,  90.0, 100.0, True,  False, 9999.0, 0.0),
    ("4. MA50/MA300 Death Cross + TP=$120/SL=$100",           False, 120.0, 100.0, 120.0, 100.0, False, True,  9999.0, 0.0),
    ("5. Asym TP/SL (B:110/85, S:85/75) + GS Inv",            False, 110.0,  85.0,  85.0,  75.0, True,  False, 9999.0, 0.0),
    ("6. Combined: Macro+GSInv+Tr60%@50+Asym TP/SL",          True,  130.0,  85.0,  95.0,  75.0, True,  False,   50.0, 0.60),
]
N_MOD = len(MODELS)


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
    print("PHASE 24: STRUCTURAL INVALIDATION & DIRECTIONAL MACRO ALIGNMENT LAB")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Clean Crossover Inception (GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f}, cooldown={COOLDOWN_TICKS})")
    print(f"Window:  {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Lot: {LOT:.2f} | Costs: $0.50 & $5.00 / ticket")
    print("=" * 116)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    ma50 = RunningMA(50)
    ma300 = RunningMA(300)
    buf_ma300 = TickRingBuffer(20)
    ma850 = RunningMA(850)
    buf_ma850 = TickRingBuffer(250)
    buf_raw_gs = TickRingBuffer(1000)
    gs1000 = 0.0
    gs_cnt = 0

    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    total_ticks = 0

    active = []
    mod_gross = [[] for _ in range(N_MOD)]

    def finalize_trade(tr, last_gpnl):
        if tr["age"] < 300:
            return
        mr = tr["mr"]
        for mi in range(N_MOD):
            if MODELS[mi][1] and not tr["macro_aligned"]:
                continue
            v = mr[mi]
            mod_gross[mi].append(v if v is not None else last_gpnl)

    for fpath in files:
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            mid = (bid + ask) * 0.5

            m50 = ma50.update(mid)
            m300 = ma300.update(mid)
            buf_ma300.push(m300)
            m850 = ma850.update(mid)
            buf_ma850.push(m850)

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
                    macro_ok = (m300 > m850) if side == 1 else (m300 < m850)
                    active.append({
                        "side": side,
                        "open_p": ask if side == 1 else bid,
                        "macro_aligned": macro_ok,
                        "age": 0,
                        "last_gpnl": 0.0,
                        "mr": [None] * N_MOD,
                        "mp": [0.0] * N_MOD,
                    })
                    cooldown = COOLDOWN_TICKS

            prev_gs = gs1000

            if active:
                gs_inv_buy = (gs1000 < 0.0)
                gs_inv_sell = (gs1000 > 0.0)
                ma_dc_buy = (m50 < m300)
                ma_dc_sell = (m50 > m300)

                keep = []
                for tr in active:
                    side = tr["side"]
                    gpnl = ((bid - tr["open_p"]) if side == 1 else (tr["open_p"] - ask)) * MULT
                    tr["last_gpnl"] = gpnl
                    s_inv = gs_inv_buy if side == 1 else gs_inv_sell
                    m_dc = ma_dc_buy if side == 1 else ma_dc_sell

                    mr = tr["mr"]
                    mp = tr["mp"]
                    for mi in range(N_MOD):
                        if mr[mi] is None:
                            if gpnl > mp[mi]:
                                mp[mi] = gpnl
                            _, _, tp_b, sl_b, tp_s, sl_s, use_inv, use_dc, tr_act, tr_ratio = MODELS[mi]
                            tp_v = tp_b if side == 1 else tp_s
                            sl_v = sl_b if side == 1 else sl_s
                            if gpnl >= tp_v:
                                mr[mi] = gpnl
                            else:
                                floor = -sl_v
                                if mp[mi] >= tr_act:
                                    tf = mp[mi] * tr_ratio
                                    if tf > floor:
                                        floor = tf
                                if gpnl <= floor:
                                    mr[mi] = gpnl
                                elif use_inv and s_inv and gpnl < 0.0:
                                    mr[mi] = gpnl
                                elif use_dc and m_dc and gpnl < 0.0:
                                    mr[mi] = gpnl

                    tr["age"] += 1
                    if tr["age"] >= WINDOW_TICKS:
                        finalize_trade(tr, gpnl)
                    else:
                        keep.append(tr)
                active = keep

            global_idx += 1
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for tr in active:
        finalize_trade(tr, tr["last_gpnl"])

    print(f"\nTotal ticks: {total_ticks:,} | Raw crossover trades: {len(mod_gross[0])}")
    print("\n" + "=" * 116)
    print("TABLE 1: STRUCTURAL INVALIDATION & MACRO ALIGNMENT BENCHMARK ($0.50 & $5.00 / TICKET)")
    print("=" * 116)
    print(f"{'Model':<48} | {'N':<5} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 116)
    for mi, m in enumerate(MODELS):
        g = mod_gross[mi]
        n05 = [x - 0.50 for x in g]
        n50 = [x - 5.00 for x in g]
        gp05 = sum(x for x in n05 if x > 0)
        gn05 = abs(sum(x for x in n05 if x <= 0))
        pf05 = gp05 / gn05 if gn05 > 0 else 99.0
        gp50 = sum(x for x in n50 if x > 0)
        gn50 = abs(sum(x for x in n50 if x <= 0))
        pf50 = gp50 / gn50 if gn50 > 0 else 99.0
        wr = sum(1 for x in n05 if x > 0) / len(n05) * 100.0 if n05 else 0.0
        print(
            f"{m[0]:<48} | {len(g):<5} | {fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | "
            f"{fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
