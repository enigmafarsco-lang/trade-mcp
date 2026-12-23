#!/usr/bin/env python3
"""
Phase 19: Clean Momentum Inception & Mathematical Turning Point Exit Lab
=========================================================================
Fast 2-pass causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Fixes the entry overtrading flaw from Phase 18 by replacing the static GS threshold
with true Crossover Inception:
  - BUY:  prev_gs < 1075 and curr_gs >= 1075 and MA300 slope > 0.10
  - SELL: prev_gs > -1075 and curr_gs <= -1075 and MA300 slope < -0.10
  - Cooldown: 3,500 ticks (~15-20 min swing separation)

Evaluates all 12 mathematical exit configs simultaneously in ONE single tick pass
at both $0.50 and $5.00 / ticket:
  - Model 1: Inverse Gradient (1/GS_960) Rebound from Floor (3.0x, 5.0x, 8.0x, 12.0x)
  - Model 2: Acceleration Inflection Point (d2GS<=0 + vel<=-0.5, -1.5, -3.0)
  - Model 3: Log Saturation (ln|GS|>=11.0) + Dynamic ATR Trailing (1.5, 2.5, 3.5, 5.0)
  - Model 4: Unified Hybrid Turning Point (Inflection + MA800/MA2000 cross)
"""

import math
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
LOT = 0.10
MULT = LOT * 100.0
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


class MathematicalTurningPointEngine:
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

        self.prev_p = None
        self.buf_tr = TickRingBuffer(1000)
        self.tr_sum = 0.0
        self.tr_count = 0
        self.current_atr = 1.0

    def update(self, price):
        m850 = self.ma850.update(price)
        self.buf_ma850.push(m850)

        m300 = self.ma300.update(price)
        self.buf_ma300.push(m300)

        if self.prev_p is not None:
            tr = abs(price - self.prev_p)
            self.tr_sum += tr
            if self.tr_count < 1000:
                self.tr_count += 1
            else:
                self.tr_sum -= self.buf_tr.get_oldest()
            self.buf_tr.push(tr)
            if self.tr_count > 0:
                self.current_atr = max(0.20, self.tr_sum / self.tr_count)
        self.prev_p = price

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
    for r_mult in (3.0, 5.0, 8.0, 12.0):
        configs.append({
            "group": "MODEL 1: INVERSE GRADIENT (1/GS_960) REBOUND",
            "label": f"Rebound_Factor={r_mult:<4.1f}x",
            "mode": "INV_REBOUND",
            "rebound_mult": r_mult,
        })
    for v_dec in (-0.5, -1.5, -3.0):
        configs.append({
            "group": "MODEL 2: ACCELERATION INFLECTION POINT (d2GS<=0)",
            "label": f"V_Decay_Thr={v_dec:<5.1f}",
            "mode": "INFLECTION",
            "v_decay": v_dec,
        })
    for trail in (1.5, 2.5, 3.5, 5.0):
        configs.append({
            "group": "MODEL 3: LOG SATURATION (ln|GS|>=11.0) + ATR TRAIL",
            "label": f"ATR_Trail={trail:<4.1f}*ATR",
            "mode": "LOG_ATR_TRAIL",
            "log_sat": 11.0,
            "atr_trail": trail,
        })
    configs.append({
        "group": "MODEL 4: UNIFIED HYBRID TURNING POINT (INFLECTION + MA800/2000)",
        "label": "Unified Inflection+MA",
        "mode": "UNIFIED",
    })
    return configs


def pass1_clean_entries(files):
    print("\n[Pass 1/2] Generating clean crossover inception entries...")
    engine = MathematicalTurningPointEngine()
    entries = []
    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    total_ticks = 0

    for fpath in files:
        ticks = load_ticks(fpath)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            price = (row.bid + row.ask) * 0.5
            engine.update(price)
            curr_gs = engine.gs1000_sum

            if cooldown > 0:
                cooldown -= 1
            elif global_idx >= 2000:
                slope = engine.get_slope()
                if prev_gs < GS_ENTRY_THR and curr_gs >= GS_ENTRY_THR and slope > SLOPE_ENTRY_THR:
                    entries.append((global_idx, 1, curr_gs))
                    cooldown = COOLDOWN_TICKS
                elif prev_gs > -GS_ENTRY_THR and curr_gs <= -GS_ENTRY_THR and slope < -SLOPE_ENTRY_THR:
                    entries.append((global_idx, -1, curr_gs))
                    cooldown = COOLDOWN_TICKS

            prev_gs = curr_gs
            global_idx += 1
        print(f"  {os.path.basename(fpath)}: {n_ticks:,} ticks | entries={len(entries)}")

    avg_gs = (sum(abs(e[2]) for e in entries) / len(entries)) if entries else 0.0
    print(f"\nTotal ticks: {total_ticks:,} | Clean crossover entries: {len(entries)} | Avg |GS| at entry: {avg_gs:.1f}")
    return {e[0]: e[1] for e in entries}


def pass2_evaluate_all(files, entry_map, configs):
    print("\n[Pass 2/2] Evaluating all 12 mathematical exit configs in ONE single tick pass...")
    engine = MathematicalTurningPointEngine()
    n_cfg = len(configs)
    states = [None] * n_cfg  # None or [side, open_price, min_inv_gs, peak_price]
    gross_pnls = [[] for _ in range(n_cfg)]
    max_float_loss_gross = [0.0] * n_cfg

    global_idx = 0
    last_bid = 0.0
    last_ask = 0.0

    for fpath in files:
        ticks = load_ticks(fpath)
        for row in ticks:
            bid = row.bid
            ask = row.ask
            last_bid = bid
            last_ask = ask
            price = (bid + ask) * 0.5
            engine.update(price)

            inv_gs = engine.get_inv_gs960()
            log_gs = engine.get_log_gs()
            vel = engine.get_d1_velocity(50)
            acc = engine.get_d2_acceleration(50)
            atr = engine.current_atr
            ms800 = engine.ms800.get_current()
            ms2000 = engine.ms2000.get_current()

            sig_side = entry_map.get(global_idx, 0)

            for i in range(n_cfg):
                st = states[i]
                if st is None:
                    if sig_side != 0:
                        open_p = ask if sig_side == 1 else bid
                        states[i] = [sig_side, open_p, inv_gs, open_p]
                    continue

                side, open_p, min_inv, peak_p = st
                if inv_gs < min_inv:
                    st[2] = inv_gs
                    min_inv = inv_gs

                if side == 1:
                    if bid > peak_p:
                        st[3] = bid
                        peak_p = bid
                    gpnl = (bid - open_p) * MULT
                else:
                    if ask < peak_p:
                        st[3] = ask
                        peak_p = ask
                    gpnl = (open_p - ask) * MULT

                if gpnl < 0 and -gpnl > max_float_loss_gross[i]:
                    max_float_loss_gross[i] = -gpnl

                cfg = configs[i]
                mode = cfg["mode"]
                close = False

                if mode == "INV_REBOUND":
                    if min_inv <= 2.0e-5 and inv_gs >= (min_inv * cfg["rebound_mult"]):
                        close = True
                elif mode == "INFLECTION":
                    if log_gs >= 10.5 and acc <= 0.0 and vel <= cfg["v_decay"]:
                        close = True
                elif mode == "LOG_ATR_TRAIL":
                    if log_gs >= cfg["log_sat"]:
                        if side == 1 and bid <= (peak_p - cfg["atr_trail"] * atr):
                            close = True
                        elif side == -1 and ask >= (peak_p + cfg["atr_trail"] * atr):
                            close = True
                elif mode == "UNIFIED":
                    if log_gs >= 10.8 and acc <= 0.0:
                        if (side == 1 and ms800 < ms2000) or (side == -1 and ms800 > ms2000):
                            close = True

                if close:
                    gross_pnls[i].append(gpnl)
                    states[i] = None

            global_idx += 1
        print(f"  done {os.path.basename(fpath)}")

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
                f"  {cfg['label']:<24} | Net: {fmt_curr(total_net):<12} | PF: {pf:<5.2f} | "
                f"WR: {wr:<5.1f}% | N: {len(net_list):<4} | W/L: {n_w}/{n_l} | MaxFloatL: -${max_fl:,.2f}"
            )


def main():
    t0 = time.time()
    print("=" * 92)
    print("PHASE 19: CLEAN MOMENTUM INCEPTION & MATHEMATICAL TURNING POINT EXIT LAB")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Crossover Inception GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f} (cooldown={COOLDOWN_TICKS})")
    print(f"Lot:     {LOT:.2f} (single position) | Costs: $0.50 & $5.00 / ticket")
    print("=" * 92)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    configs = build_configs()
    entry_map = pass1_clean_entries(files)
    pass2_evaluate_all(files, entry_map, configs)
    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
