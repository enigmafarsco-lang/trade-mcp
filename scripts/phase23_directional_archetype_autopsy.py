#!/usr/bin/env python3
"""
Phase 23: Directional Archetype Autopsy & Early-Toxic Abort Gate Lab
=====================================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10, cooldown=3,500).
Window: 6,000 ticks per trade.

Reports:
  1. Archetype distribution (Alpha Runner / Deep Winner / Toxic Loser / Stalled) by BUY vs SELL
  2. Early microstructure PnL at Tick 50, 100, 200 (and % positive at T=100) by archetype
  3. 5 strategies testing Early-Toxic Abort Gates + Kinetic Trailing at $0.50 & $5.00 / ticket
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

STRATEGIES = [
    ("1. Baseline: TP=$75, SL=$100 (No Abort)",          75.0,  100.0, 99999, -999.0, 9999.0, 0.0),
    ("2. Early Abort T=120 (<=-$15) + TP=$75/SL=$100",   75.0,  100.0,   120,  -15.0, 9999.0, 0.0),
    ("3. Early Abort T=100 (<=-$12) + TP=$130/SL=$80",  130.0,   80.0,   100,  -12.0, 9999.0, 0.0),
    ("4. Abort T=120 + Tr65%@+$50 + TP=$160/SL=$90",    160.0,   90.0,   120,  -15.0,   50.0, 0.65),
    ("5. Abort T=100 + Tr70%@+$60 + TP=$180/SL=$85",    180.0,   85.0,   100,  -12.0,   60.0, 0.70),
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
    print("=" * 102)
    print("PHASE 23: DIRECTIONAL ARCHETYPE AUTOPSY & EARLY-TOXIC ABORT GATE LAB")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Clean Crossover Inception (GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f}, cooldown={COOLDOWN_TICKS})")
    print(f"Window:  {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Lot: {LOT:.2f} | Costs: $0.50 & $5.00 / ticket")
    print("=" * 102)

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
    summaries = []  # (side, arch, mfe, mae, p50, p100, p200)
    strat_gross = [[] for _ in range(N_STRAT)]
    strat_aborted = [0] * N_STRAT

    def finalize_trade(tr, last_gpnl):
        if tr["age"] < 500:
            return
        mfe = tr["mfe"]
        mae = tr["mae"]
        pre_mae = tr["pre_mae"]
        if mfe >= 75.0 and pre_mae > -35.0:
            arch = "Alpha Runner"
        elif mfe >= 75.0 and pre_mae <= -35.0:
            arch = "Deep Winner"
        elif mfe < 15.0 and mae <= -50.0:
            arch = "Toxic Loser"
        else:
            arch = "Stalled/Trapped"
        summaries.append((tr["side"], arch, mfe, mae, tr["p50"], tr["p100"], tr["p200"]))
        sr = tr["sr"]
        for si in range(N_STRAT):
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
                        "mfe": -1e9,
                        "mae": 1e9,
                        "run_min": 0.0,
                        "pre_mae": 0.0,
                        "p50": 0.0,
                        "p100": 0.0,
                        "p200": 0.0,
                        "last_gpnl": 0.0,
                        "sr": [None] * N_STRAT,
                        "sp": [0.0] * N_STRAT,
                    })
                    cooldown = COOLDOWN_TICKS

            prev_gs = gs1000

            if active:
                keep = []
                for tr in active:
                    step = tr["age"]
                    gpnl = ((bid - tr["open_p"]) if tr["side"] == 1 else (tr["open_p"] - ask)) * MULT
                    tr["last_gpnl"] = gpnl

                    if gpnl < tr["run_min"]:
                        tr["run_min"] = gpnl
                    if gpnl > tr["mfe"]:
                        tr["mfe"] = gpnl
                        tr["pre_mae"] = tr["run_min"]
                    if gpnl < tr["mae"]:
                        tr["mae"] = gpnl

                    if step == 50:
                        tr["p50"] = gpnl
                    elif step == 100:
                        tr["p100"] = gpnl
                    elif step == 200:
                        tr["p200"] = gpnl

                    sr = tr["sr"]
                    sp = tr["sp"]
                    for si in range(N_STRAT):
                        if sr[si] is None:
                            if gpnl > sp[si]:
                                sp[si] = gpnl
                            _, tp_v, sl_v, ab_t, ab_pnl, tr_act, tr_ratio = STRATEGIES[si]
                            if step == ab_t and gpnl <= ab_pnl:
                                sr[si] = gpnl
                                strat_aborted[si] += 1
                            elif gpnl >= tp_v:
                                sr[si] = gpnl
                            else:
                                floor = -sl_v
                                if sp[si] >= tr_act:
                                    tf = sp[si] * tr_ratio
                                    if tf > floor:
                                        floor = tf
                                if gpnl <= floor:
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

    n_buy = sum(1 for s in summaries if s[0] == 1)
    n_sell = sum(1 for s in summaries if s[0] == -1)
    print(f"\nTotal ticks: {total_ticks:,} | Profiled: {len(summaries)} (BUY: {n_buy}, SELL: {n_sell})")

    print("\n" + "=" * 96)
    print("TABLE 1: TRADE ARCHETYPE DISTRIBUTION BY DIRECTION (BUY vs SELL)")
    print("=" * 96)
    print(f"{'Side':<6} | {'Archetype':<18} | {'Count':<6} | {'Pct':<7} | {'Mean MFE':<12} | {'Mean MAE':<12}")
    print("-" * 96)
    for side_val, side_lbl in ((1, "BUY"), (-1, "SELL")):
        ds = [s for s in summaries if s[0] == side_val]
        nd = max(1, len(ds))
        for arch in ("Alpha Runner", "Deep Winner", "Toxic Loser", "Stalled/Trapped"):
            sub = [s for s in ds if s[1] == arch]
            c = len(sub)
            mfe_a = sum(x[2] for x in sub) / c if c else 0.0
            mae_a = sum(x[3] for x in sub) / c if c else 0.0
            print(f"{side_lbl:<6} | {arch:<18} | {c:<6} | {c/nd*100:<6.1f}% | ${mfe_a:<11.2f} | ${mae_a:<11.2f}")
        print("-" * 96)

    print("\n" + "=" * 96)
    print("TABLE 2: EARLY MICROSTRUCTURE PnL (T=50, T=100, T=200) BY ARCHETYPE")
    print("=" * 96)
    print(f"{'Archetype':<18} | {'N':<5} | {'Mean T=50':<11} | {'Mean T=100':<11} | {'Mean T=200':<11} | {'% Pos at T=100':<14}")
    print("-" * 96)
    for arch in ("Alpha Runner", "Deep Winner", "Toxic Loser", "Stalled/Trapped"):
        sub = [s for s in summaries if s[1] == arch]
        c = len(sub)
        if not c:
            continue
        p50 = sum(x[4] for x in sub) / c
        p100 = sum(x[5] for x in sub) / c
        p200 = sum(x[6] for x in sub) / c
        pos100 = sum(1 for x in sub if x[5] > 0) / c * 100.0
        print(f"{arch:<18} | {c:<5} | {fmt_curr(p50):<11} | {fmt_curr(p100):<11} | {fmt_curr(p200):<11} | {pos100:<13.1f}%")

    print("\n" + "=" * 116)
    print("TABLE 3: EARLY-TOXIC ABORT GATE STRATEGIES ($0.50 & $5.00 / TICKET)")
    print("=" * 116)
    print(f"{'Strategy':<48} | {'Aborts':<6} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 116)
    for si, st in enumerate(STRATEGIES):
        g = strat_gross[si]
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
            f"{st[0]:<48} | {strat_aborted[si]:<6} | {fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | "
            f"{fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
