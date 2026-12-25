#!/usr/bin/env python3
"""
Phase 20: Complete Asymmetric Alpha Momentum Engine
====================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Evaluates all 12 configs simultaneously in ONE single tick pass at both $0.50 and $5.00 / ticket:
  - Config A (6): Inflection Climax (d2GS<=0, vel<=-1.0, ln|GS|>=10.5) + Early Kill-Switch
                  KillT in (250, 400, 600) x MacroAlign in (True, False)
  - Config B (3): Inverse GS (1/GS_960) Rebound + Early Kill-Switch (KillT=400, Macro=True)
                  Rebound in (3.0x, 4.5x, 6.0x)
  - Config C (3): Dynamic ATR Trail (ln|GS|>=10.8) + Early Kill-Switch (KillT=400, Macro=True)
                  Trail in (1.5, 2.5, 3.5) * ATR

Entry: Crossover Inception (GS crosses ±1075 & |MA300 slope|>0.10), optional Macro align
       (MA300 >= MA850 >= MA2000 for Buy, reversed for Sell), cooldown=1500 after exit.
Layers:
  1. Early Kill-Switch (ticks <= kill_ticks: |GS| <= 600 or price crosses MA20 against trade)
  2. Asymmetric CFAR Profit-Lock Shield (ticks > 100 and net_pnl > 0)
  3. Mathematical Climax Exit (Inflection / Inverse GS Rebound / Dynamic ATR Trail)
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
KILL_GS = 600.0
EXIT_COOLDOWN = 1500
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


class CausalCFAR:
    __slots__ = ("win_len", "guard_len", "threshold_factor", "buf_full", "ref_sum", "ref_count")

    def __init__(self, win_len=200, guard_len=80, threshold_factor=1.0):
        self.win_len = win_len
        self.guard_len = guard_len
        self.threshold_factor = threshold_factor
        self.buf_full = TickRingBuffer(win_len + guard_len + 10)
        self.ref_sum = 0.0
        self.ref_count = 0

    def update(self, val):
        self.buf_full.push(val)
        if self.buf_full.size > self.guard_len:
            self.ref_sum += self.buf_full.get_at_lag(self.guard_len)
            if self.ref_count < self.win_len:
                self.ref_count += 1
            else:
                self.ref_sum -= self.buf_full.get_at_lag(self.guard_len + self.win_len)

    def is_triggered(self, val, side):
        if self.ref_count < max(20, self.win_len // 2):
            return False
        diff = val - (self.ref_sum / self.ref_count)
        if side == 1:
            return diff < (-self.threshold_factor * 0.12)
        return diff > (self.threshold_factor * 0.12)


class AsymmetricAlphaEngine:
    def __init__(self):
        self.ma20 = RunningMA(20)
        self.ma300 = RunningMA(300)
        self.ma850 = RunningMA(850)
        self.ma2000 = RunningMA(2000)

        self.buf_ma850 = TickRingBuffer(250)
        self.buf_ma300 = TickRingBuffer(20)

        self.buf_raw_gs1000 = TickRingBuffer(1000)
        self.gs1000_sum = 0.0
        self.gs1000_count = 0

        self.buf_raw_gs960 = TickRingBuffer(960)
        self.gs960_sum = 0.0
        self.gs960_count = 0

        self.buf_gs_hist = TickRingBuffer(200)

        self.prev_p = None
        self.buf_tr = TickRingBuffer(1000)
        self.tr_sum = 0.0
        self.tr_count = 0
        self.current_atr = 1.0

        self.cfar_sell = CausalCFAR(win_len=200, guard_len=80, threshold_factor=1.0)
        self.cfar_buy = CausalCFAR(win_len=100, guard_len=0, threshold_factor=0.1)

    def update(self, price):
        m20 = self.ma20.update(price)
        m300 = self.ma300.update(price)
        m850 = self.ma850.update(price)
        self.ma2000.update(price)

        self.buf_ma850.push(m850)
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

        self.cfar_sell.update(price)
        self.cfar_buy.update(price)
        return m20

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


def build_configs():
    configs = []
    for kt in (250, 400, 600):
        for align in (True, False):
            configs.append({
                "group": "CONFIG A: INFLECTION CLIMAX (d2GS<=0) + EARLY KILL-SWITCH",
                "label": f"KillT={kt}_Macro={align}",
                "macro": align,
                "kill_ticks": kt,
                "tp_mode": "INFLECTION",
            })
    for r_m in (3.0, 4.5, 6.0):
        configs.append({
            "group": "CONFIG B: INVERSE GS (1/GS_960) REBOUND + EARLY KILL-SWITCH",
            "label": f"Rebound={r_m:.1f}x_Macro=True",
            "macro": True,
            "kill_ticks": 400,
            "tp_mode": "INV_REBOUND",
            "rebound_mult": r_m,
        })
    for trail in (1.5, 2.5, 3.5):
        configs.append({
            "group": "CONFIG C: DYNAMIC ATR TRAIL + EARLY KILL-SWITCH",
            "label": f"Trail={trail:.1f}*ATR_Macro=True",
            "macro": True,
            "kill_ticks": 400,
            "tp_mode": "DYNAMIC_TRAIL",
            "trail_atr": trail,
        })
    return configs


def main():
    t0 = time.time()
    print("=" * 94)
    print("PHASE 20: COMPLETE ASYMMETRIC ALPHA MOMENTUM ENGINE LAB (SEP-DEC 2026)")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Crossover Inception GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f}, exit cooldown={EXIT_COOLDOWN}")
    print(f"Lot:     {LOT:.2f} (single position) | Costs: $0.50 & $5.00 / ticket")
    print("=" * 94)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    configs = build_configs()
    n_cfg = len(configs)
    engine = AsymmetricAlphaEngine()

    # Per-config state: None or [side, open_p, min_inv_gs, peak_p, ticks]
    states = [None] * n_cfg
    cooldowns = [0] * n_cfg
    gross_pnls = [[] for _ in range(n_cfg)]
    max_float_loss_gross = [0.0] * n_cfg

    prev_gs = 0.0
    total_ticks = 0
    last_bid = 0.0
    last_ask = 0.0

    for fpath in files:
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            last_bid = bid
            last_ask = ask
            price = (bid + ask) * 0.5
            m20 = engine.update(price)

            curr_gs = engine.gs1000_sum
            slope = engine.get_slope()
            atr = engine.current_atr
            m300 = engine.ma300.get_current()
            m850 = engine.ma850.get_current()
            m2000 = engine.ma2000.get_current()

            inv_gs = engine.get_inv_gs960()
            log_gs = engine.get_log_gs()
            vel = engine.get_d1_velocity(50)
            acc = engine.get_d2_acceleration(50)

            cfar_buy_trig = engine.cfar_buy.is_triggered(price, 1)
            cfar_sell_trig = engine.cfar_sell.is_triggered(price, -1)

            buy_cross = (prev_gs < GS_ENTRY_THR and curr_gs >= GS_ENTRY_THR and slope > SLOPE_ENTRY_THR)
            sell_cross = (prev_gs > -GS_ENTRY_THR and curr_gs <= -GS_ENTRY_THR and slope < -SLOPE_ENTRY_THR)
            buy_macro = (m300 >= m850 >= m2000)
            sell_macro = (m300 <= m850 <= m2000)

            for i in range(n_cfg):
                if cooldowns[i] > 0:
                    cooldowns[i] -= 1

                st = states[i]
                cfg = configs[i]

                if st is not None:
                    side, open_p, min_inv, peak_p, age = st
                    age += 1
                    st[4] = age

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

                    close = False
                    # Layer 1: Early Kill-Switch
                    if age <= cfg["kill_ticks"]:
                        if (side == 1 and (curr_gs <= KILL_GS or price < m20)) or (
                            side == -1 and (curr_gs >= -KILL_GS or price > m20)
                        ):
                            close = True
                    # Layer 2: Asymmetric CFAR profit-lock shield
                    if not close and age > 100 and gpnl > 0.50:
                        if (side == 1 and cfar_buy_trig) or (side == -1 and cfar_sell_trig):
                            close = True
                    # Layer 3: Mathematical climax exits
                    if not close:
                        tp = cfg["tp_mode"]
                        if tp == "INFLECTION":
                            if log_gs >= 10.5 and acc <= 0.0 and vel <= -1.0:
                                close = True
                        elif tp == "INV_REBOUND":
                            if min_inv <= 2.5e-5 and inv_gs >= (min_inv * cfg["rebound_mult"]):
                                close = True
                        elif tp == "DYNAMIC_TRAIL":
                            if log_gs >= 10.8:
                                if (side == 1 and bid <= (peak_p - cfg["trail_atr"] * atr)) or (
                                    side == -1 and ask >= (peak_p + cfg["trail_atr"] * atr)
                                ):
                                    close = True

                    if close:
                        gross_pnls[i].append(gpnl)
                        states[i] = None
                        cooldowns[i] = EXIT_COOLDOWN

                elif cooldowns[i] == 0:
                    if buy_cross and (buy_macro or not cfg["macro"]):
                        states[i] = [1, ask, inv_gs, ask, 0]
                    elif sell_cross and (sell_macro or not cfg["macro"]):
                        states[i] = [-1, bid, inv_gs, bid, 0]

            prev_gs = curr_gs
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for i in range(n_cfg):
        st = states[i]
        if st is not None:
            side, open_p, _, _, _ = st
            gpnl = ((last_bid - open_p) if side == 1 else (open_p - last_ask)) * MULT
            gross_pnls[i].append(gpnl)

    print(f"\nTotal ticks processed: {total_ticks:,}")

    for cost in COSTS:
        print("\n" + "#" * 94)
        print(f"  ASYMMETRIC ALPHA RUNS (COMMISSION: ${cost:.2f} / TICKET)")
        print("#" * 94)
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
                f"  {cfg['label']:<26} | Net: {fmt_curr(total_net):<12} | PF: {pf:<5.2f} | "
                f"WR: {wr:<5.1f}% | N: {len(net_list):<4} | W/L: {n_w}/{n_l} | MaxFloatL: -${max_fl:,.2f}"
            )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
