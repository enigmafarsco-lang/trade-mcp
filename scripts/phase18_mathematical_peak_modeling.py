#!/usr/bin/env python3
"""
Phase 18: Mathematical Turning Point Modeling & Peak Gradient Regression Lab
==============================================================================
Fast 2-pass causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Pass 1: Generates our own filtered algorithmic entries (GS >= 1075 & MA300 slope > 0.10,
        cooldown=800 ticks) and profiles the 6-stage mathematical progression matrix:
        GS_1000, GS_960, ln(|GS|), 1/GS_960, d1 velocity (dGS/dt), d2 acceleration (d2GS/dt2).

Pass 2: Evaluates all 23 causal exit configurations simultaneously in ONE single tick pass
        at both $0.50 and $5.00 / ticket:
          - Model A: Inflection Point (d2GS/dt2 <= 0 + velocity decay after GS saturation)
          - Model B: Inverse Gradient Rebound (1/GS_960 surge from floor)
          - Model C: Log-Momentum Plateau Decay (ln(|GS|) saturation)
          - Model D: Hybrid Mathematical Turning Point (Inflection + ms1(800) vs ms2(2000))
"""

import math
import os
import pickle
import sys
import time
from collections import deque

TICK_FILES = [
    "/tmp/sep_ticks.pkl",
    "/tmp/2026-10-ticks.pkl",
    "/tmp/2026-11-ticks.pkl",
    "/tmp/2026-12-ticks.pkl",
]

GS_ENTRY_THR = 1075.0
SLOPE_ENTRY_THR = 0.10
COOLDOWN_TICKS = 800
LOT = 0.10
MULT = LOT * 100.0  # $10 per $1 move in XAUUSD
COSTS = (0.50, 5.00)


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

    def get_current(self):
        return (self.running_sum / self.count) if self.count > 0 else 0.0


class MathematicalFeatureEngine:
    def __init__(self):
        self.ma850 = RunningMA(850)
        self.buf_ma850 = TickRingBuffer(250)

        self.buf_raw_gs1000 = TickRingBuffer(1000)
        self.gs1000_sum = 0.0
        self.gs1000_count = 0

        self.buf_raw_gs960 = TickRingBuffer(960)
        self.gs960_sum = 0.0
        self.gs960_count = 0

        self.buf_gs_hist = TickRingBuffer(200)

        self.ma300 = RunningMA(300)
        self.buf_ma300 = TickRingBuffer(20)

        self.ms800 = RunningMA(800)
        self.ms2000 = RunningMA(2000)

    def update(self, price):
        m850 = self.ma850.update(price)
        self.buf_ma850.push(m850)

        m300 = self.ma300.update(price)
        self.buf_ma300.push(m300)

        if self.buf_ma850.size > 200:
            raw_gs = (m850 - self.buf_ma850.get_at_lag(200)) * 100.0
        else:
            raw_gs = 0.0

        self.gs1000_sum += raw_gs
        if self.gs1000_count < 1000:
            self.gs1000_count += 1
        else:
            self.gs1000_sum -= self.buf_raw_gs1000.get_oldest()
        self.buf_raw_gs1000.push(raw_gs)

        self.gs960_sum += raw_gs
        if self.gs960_count < 960:
            self.gs960_count += 1
        else:
            self.gs960_sum -= self.buf_raw_gs960.get_oldest()
        self.buf_raw_gs960.push(raw_gs)

        self.buf_gs_hist.push(self.gs1000_sum)

        self.ms800.update(price)
        self.ms2000.update(price)

    def get_slope(self):
        if self.buf_ma300.size > 8:
            return (self.buf_ma300.get_latest() - self.buf_ma300.get_at_lag(8)) * 100.0
        return 0.0

    def get_d1_velocity(self, lag=50):
        if self.buf_gs_hist.size > lag:
            return (self.buf_gs_hist.get_latest() - self.buf_gs_hist.get_at_lag(lag)) / float(lag)
        return 0.0

    def get_d2_acceleration(self, lag=50):
        if self.buf_gs_hist.size > (2 * lag):
            now_gs = self.buf_gs_hist.get_latest()
            mid_gs = self.buf_gs_hist.get_at_lag(lag)
            old_gs = self.buf_gs_hist.get_at_lag(2 * lag)
            return ((now_gs - mid_gs) - (mid_gs - old_gs)) / float(lag * lag)
        return 0.0

    def get_inv_gs960(self):
        v = abs(self.gs960_sum)
        return (1.0 / v) if v > 1.0 else 1.0

    def get_log_gs(self):
        v = abs(self.gs1000_sum)
        return math.log(v) if v > 1.0 else 0.0


def fmt_curr(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def load_ticks(fpath):
    with open(fpath, "rb") as f:
        return pickle.load(f)


def build_configs():
    configs = []
    # Model A: Inflection Point (d2GS/dt2 <= 0 + vel <= v_decay after saturation)
    for sat_thr in (35000.0, 50000.0, 65000.0):
        for v_decay in (0.0, -2.0, -5.0):
            configs.append({
                "group": "MODEL A",
                "label": f"Sat_GS={sat_thr:.0f}_VDecay={v_decay:.1f}",
                "mode": "INFLECTION",
                "sat_thr": sat_thr,
                "v_decay": v_decay,
            })
    # Model B: Inverse Gradient Rebound
    for floor_thr in (40000.0, 60000.0):
        for rebound_pct in (0.12, 0.20, 0.30):
            configs.append({
                "group": "MODEL B",
                "label": f"Floor_GS={floor_thr:.0f}_Rebound={int(rebound_pct*100)}%",
                "mode": "INV_REBOUND",
                "sat_thr": floor_thr,
                "rebound_pct": rebound_pct,
            })
    # Model C: Log-Momentum Plateau Decay
    for log_thr in (10.5, 10.9, 11.2):
        for slope_rev in (True, False):
            configs.append({
                "group": "MODEL C",
                "label": f"Log_Thr={log_thr:.2f}_SlopeRev={slope_rev}",
                "mode": "LOG_PLATEAU",
                "log_thr": log_thr,
                "slope_rev": slope_rev,
            })
    # Model D: Hybrid Mathematical Turning Point
    for sat_thr in (45000.0, 60000.0):
        configs.append({
            "group": "MODEL D",
            "label": f"Unified_Sat={sat_thr:.0f}",
            "mode": "HYBRID_MATH",
            "sat_thr": sat_thr,
        })
    return configs


def pass1_entries_and_trajectory(files):
    print("\n[Pass 1/2] Generating filtered entries & profiling 6-stage math matrix...")
    engine = MathematicalFeatureEngine()
    entries = []  # (tick_idx, side)
    last_entry_idx = -COOLDOWN_TICKS
    global_idx = 0
    total_ticks = 0

    # Sample active positions for up to 2000 ticks (or until cooldown ends) to build trajectory
    active = []  # each: dict(snaps list)
    stages = ("0%", "25%", "50%", "75%", "peak", "exit")
    stage_sums = {s: [0.0] * 6 for s in stages}
    stage_cnt = 0

    def finalize_sample(snaps):
        nonlocal stage_cnt
        n = len(snaps)
        if n < 4:
            return
        peak = max(snaps, key=lambda x: x[0])
        picks = {
            "0%": snaps[0],
            "25%": snaps[int(n * 0.25)],
            "50%": snaps[int(n * 0.50)],
            "75%": snaps[int(n * 0.75)],
            "peak": peak,
            "exit": snaps[-1],
        }
        for s, vec in picks.items():
            acc = stage_sums[s]
            for i in range(6):
                acc[i] += vec[i]
        stage_cnt += 1

    for fpath in files:
        if not os.path.exists(fpath):
            continue
        ticks = load_ticks(fpath)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            price = (bid + ask) * 0.5
            engine.update(price)

            gs1000 = engine.gs1000_sum
            slope = engine.get_slope()

            if global_idx >= 2000 and (global_idx - last_entry_idx) >= COOLDOWN_TICKS:
                side = 0
                if gs1000 >= GS_ENTRY_THR and slope > SLOPE_ENTRY_THR:
                    side = 1
                elif gs1000 <= -GS_ENTRY_THR and slope < -SLOPE_ENTRY_THR:
                    side = -1
                if side != 0:
                    entries.append((global_idx, side))
                    last_entry_idx = global_idx
                    active.append({"age": 0, "snaps": []})

            if active:
                if global_idx % 10 == 0 or any(a["age"] == 0 for a in active):
                    vec = (
                        abs(gs1000),
                        abs(engine.gs960_sum),
                        engine.get_log_gs(),
                        engine.get_inv_gs960(),
                        engine.get_d1_velocity(50),
                        engine.get_d2_acceleration(50),
                    )
                else:
                    vec = None
                keep = []
                for a in active:
                    if vec is not None:
                        a["snaps"].append(vec)
                    a["age"] += 1
                    if a["age"] >= 1500:
                        finalize_sample(a["snaps"])
                    else:
                        keep.append(a)
                active = keep

            global_idx += 1
        print(f"  {os.path.basename(fpath)}: {n_ticks:,} ticks | entries={len(entries)}")

    for a in active:
        finalize_sample(a["snaps"])

    print(f"\nTotal ticks: {total_ticks:,} | Filtered entries: {len(entries)} | Profiled: {stage_cnt}")
    print("\n" + "=" * 97)
    print("MATHEMATICAL PROGRESSION MATRIX (AVERAGED ACROSS FILTERED ENTRIES, 1500-TICK WINDOW)")
    print("=" * 97)
    print(f"| {'Stage in Trade':<15} | {'Mean GS_1000':>12} | {'Mean GS_960':>12} | {'ln(|GS|)':>8} | {'1/GS_960 (x1e-5)':>16} | {'Vel (dGS)':>11} | {'Accel (d2GS)':>12} |")
    print(f"|{'-'*17}|{'-'*14}|{'-'*14}|{'-'*10}|{'-'*18}|{'-'*13}|{'-'*14}|")
    for s in stages:
        acc = stage_sums[s]
        c = max(1, stage_cnt)
        lbl = f"Stage: {s}" if s not in ("peak", "exit") else ("Peak Climax" if s == "peak" else "Window Exit")
        print(
            f"| {lbl:<15} | {acc[0]/c:>12.1f} | {acc[1]/c:>12.1f} | {acc[2]/c:>8.3f} | "
            f"{(acc[3]/c)*1e5:>16.4f} | {acc[4]/c:>11.2f} | {acc[5]/c:>12.4f} |"
        )
    print("=" * 97)
    return entries


def pass2_evaluate_all(files, entries, configs):
    print("\n[Pass 2/2] Evaluating all 23 mathematical exit configs in ONE single tick pass...")
    engine = MathematicalFeatureEngine()
    n_cfg = len(configs)
    entry_set = {idx: side for idx, side in entries}

    # Per-config state
    states = [None] * n_cfg  # None or [side, open_price, min_inv_gs, saturated]
    gross_pnls = [[] for _ in range(n_cfg)]
    max_float_loss_gross = [0.0] * n_cfg

    global_idx = 0
    last_bid = 0.0
    last_ask = 0.0

    for fpath in files:
        if not os.path.exists(fpath):
            continue
        ticks = load_ticks(fpath)
        for row in ticks:
            bid = row.bid
            ask = row.ask
            last_bid = bid
            last_ask = ask
            price = (bid + ask) * 0.5
            engine.update(price)

            gs1000_abs = abs(engine.gs1000_sum)
            inv_gs = engine.get_inv_gs960()
            log_gs = engine.get_log_gs()
            vel = engine.get_d1_velocity(50)
            acc = engine.get_d2_acceleration(50)
            slope = engine.get_slope()
            ms800 = engine.ms800.get_current()
            ms2000 = engine.ms2000.get_current()

            sig_side = entry_set.get(global_idx, 0)

            for i in range(n_cfg):
                st = states[i]
                if st is None:
                    if sig_side != 0:
                        open_p = ask if sig_side == 1 else bid
                        states[i] = [sig_side, open_p, inv_gs, False]
                    continue

                side, open_p, min_inv, sat = st
                if inv_gs < min_inv:
                    st[2] = min_inv
                    min_inv = inv_gs

                cfg = configs[i]
                mode = cfg["mode"]
                if not sat and mode != "LOG_PLATEAU" and gs1000_abs >= cfg["sat_thr"]:
                    st[3] = True
                    sat = True

                gpnl = ((bid - open_p) if side == 1 else (open_p - ask)) * MULT
                if gpnl < 0 and -gpnl > max_float_loss_gross[i]:
                    max_float_loss_gross[i] = -gpnl

                close = False
                if mode == "INFLECTION":
                    if sat and acc <= 0.0 and vel <= cfg["v_decay"]:
                        close = True
                elif mode == "INV_REBOUND":
                    if sat and min_inv > 0.0 and ((inv_gs - min_inv) / min_inv) >= cfg["rebound_pct"]:
                        close = True
                elif mode == "LOG_PLATEAU":
                    if log_gs >= cfg["log_thr"]:
                        if cfg["slope_rev"]:
                            if (side == 1 and slope < 0.0) or (side == -1 and slope > 0.0):
                                close = True
                        else:
                            if vel <= 0.0:
                                close = True
                elif mode == "HYBRID_MATH":
                    if sat and acc <= 0.0:
                        if (side == 1 and ms800 < ms2000) or (side == -1 and ms800 > ms2000):
                            close = True

                if close:
                    gross_pnls[i].append(gpnl)
                    states[i] = None

            global_idx += 1
        print(f"  done {os.path.basename(fpath)}")

    # Close remaining open positions at end of dataset
    for i in range(n_cfg):
        st = states[i]
        if st is not None:
            side, open_p, _, _ = st
            gpnl = ((last_bid - open_p) if side == 1 else (open_p - last_ask)) * MULT
            gross_pnls[i].append(gpnl)

    for cost in COSTS:
        print("\n" + "#" * 92)
        print(f"  COMMISSION: ${cost:.2f} / TICKET")
        print("#" * 92)
        cur_group = None
        for i, cfg in enumerate(configs):
            if cfg["group"] != cur_group:
                cur_group = cfg["group"]
                print(f"\n--- {cur_group} ---")
            net_list = [g - cost for g in gross_pnls[i]]
            total_net = sum(net_list)
            wins = sum(x for x in net_list if x > 0)
            losses = sum(x for x in net_list if x <= 0)
            n_w = sum(1 for x in net_list if x > 0)
            n_l = len(net_list) - n_w
            pf = (wins / abs(losses)) if losses != 0 else (999.0 if wins > 0 else 0.0)
            wr = (n_w / len(net_list) * 100.0) if net_list else 0.0
            max_fl = max_float_loss_gross[i] + cost
            print(
                f"  {cfg['label']:<28} | Net: {fmt_curr(total_net):<12} | PF: {pf:<5.2f} | "
                f"WR: {wr:<5.1f}% | N: {len(net_list):<4} | W/L: {n_w}/{n_l} | MaxFloatL: -${max_fl:,.2f}"
            )


def main():
    t0 = time.time()
    print("=" * 92)
    print("PHASE 18: MATHEMATICAL PEAK MODELING & GRADIENT TRAJECTORY REGRESSION")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Own GS>={GS_ENTRY_THR:.0f} & MA300 slope>{SLOPE_ENTRY_THR:.2f} (cooldown={COOLDOWN_TICKS} ticks)")
    print(f"Lot:     {LOT:.2f} (single position) | Costs: $0.50 & $5.00 / ticket")
    print("=" * 92)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    configs = build_configs()
    entries = pass1_entries_and_trajectory(files)
    pass2_evaluate_all(files, entries, configs)
    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
