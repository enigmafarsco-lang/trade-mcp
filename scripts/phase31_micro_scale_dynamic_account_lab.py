#!/usr/bin/env python3
"""
Phase 31: Micro-Scale Dynamic Account & Floating Risk Engine
=============================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Early Seeding @ GS=±350 crossover + Dual Macro (MA300/MA850/MA2000 & |MA300 slope|>0.06),
       cooldown=3,000 ticks, window=6,000 ticks.
Initial Capital: $2,000 | Dynamic DD Budget = base_dd + (profit_buf * max(0, balance - 2000)).

Models:
  M1: Single 0.01L, TP=$10, baseDD=$150, buf=30%
  M2: 2-leg (0.01L + 0.02L@-$2.0), TP=$8, baseDD=$200, buf=40%
  M3: 3-leg (0.01L + 0.01L@-$1.5 + 0.02L@-$3.5), TP=$12, baseDD=$250, buf=50%
  M4: 4-leg (0.01L + 0.01L@-$1.5 + 0.02L@-$3.0 + 0.02L@-$5.0), TP=$16, baseDD=$300, buf=50%
  M5: 3-leg (0.01L + 0.02L@-$2.0 + 0.03L@-$4.0), TP=$25, Tr60%@+$12, baseDD=$350, buf=60%

Reports both:
  - Table 1: Standard Broker Commission ($0.05 per 0.01 lot = $5/lot)
  - Table 2: Fixed Ticket Commission ($0.50 per ticket opened)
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

COOLDOWN_TICKS = 3000
WINDOW_TICKS = 6000
GS_THR = 350.0
SLOPE_THR = 0.06

MODELS = [
    ("M1: Single 0.01L | TP=$10",                 ((0.0, 0.01),),                                          10.0, 999.0, 0.00, 150.0, 0.30),
    ("M2: 2-leg (0.01+0.02@2) | TP=$8",           ((0.0, 0.01), (2.0, 0.02)),                               8.0, 999.0, 0.00, 200.0, 0.40),
    ("M3: 3-leg (0.01+0.01+0.02) | TP=$12",       ((0.0, 0.01), (1.5, 0.01), (3.5, 0.02)),                 12.0, 999.0, 0.00, 250.0, 0.50),
    ("M4: 4-leg (0.01+0.01+0.02+0.02) | TP=$16",  ((0.0, 0.01), (1.5, 0.01), (3.0, 0.02), (5.0, 0.02)),    16.0, 999.0, 0.00, 300.0, 0.50),
    ("M5: 3-leg (0.01+0.02+0.03) | TP=$25+Tr60",  ((0.0, 0.01), (2.0, 0.02), (4.0, 0.03)),                 25.0,  12.0, 0.60, 350.0, 0.60),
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
    print("=" * 120)
    print("PHASE 31: MICRO-SCALE DYNAMIC ACCOUNT & FLOATING RISK ENGINE")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   GS=±{GS_THR:.0f} crossover + Dual Macro (MA300/MA850/MA2000 & |slope|>{SLOPE_THR:.2f}), cooldown={COOLDOWN_TICKS}")
    print(f"Window:  {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Initial Capital: $2,000")
    print("=" * 120)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    ma300 = RunningMA(300)
    ma850 = RunningMA(850)
    ma2000 = RunningMA(2000)
    b_m300 = TickRingBuffer(20)
    b_m850 = TickRingBuffer(250)
    b_raw_gs = TickRingBuffer(1000)
    gs1000 = 0.0
    gs_cnt = 0

    prev_gs = 0.0
    last_entry_idx = -COOLDOWN_TICKS
    global_idx = 0
    total_ticks = 0

    # Per-model tracking for BOTH commission modes
    bal_std = [2000.0] * N_MOD
    bal_fix = [2000.0] * N_MOD
    max_fl = [0.0] * N_MOD
    hist_std = [[] for _ in range(N_MOD)]
    hist_fix = [[] for _ in range(N_MOD)]

    active = []  # each basket shares entry; maintains per-model leg lists & exit states

    def finalize_basket(tr):
        for mi in range(N_MOD):
            bp = tr["res"][mi] if tr["res"][mi] is not None else tr["last"][mi]
            legs = tr["legs"][mi]
            tot_lot = sum(l[0] for l in legs)
            c_std = (tot_lot / 0.01) * 0.05
            c_fix = len(legs) * 0.50
            r_std = bp - c_std
            r_fix = bp - c_fix
            bal_std[mi] += r_std
            bal_fix[mi] += r_fix
            hist_std[mi].append(r_std)
            hist_fix[mi].append(r_fix)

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
            m850 = ma850.update(mid)
            m2000 = ma2000.update(mid)
            b_m300.push(m300)
            b_m850.push(m850)

            raw_gs = (m850 - b_m850.get_at_lag(200)) * 100.0 if b_m850.size > 200 else 0.0
            gs1000 += raw_gs
            if gs_cnt < 1000:
                gs_cnt += 1
            else:
                gs1000 -= b_raw_gs.get_oldest()
            b_raw_gs.push(raw_gs)

            if global_idx >= 2000 and (global_idx - last_entry_idx) >= COOLDOWN_TICKS:
                slope = (m300 - b_m300.get_at_lag(8)) * 100.0 if b_m300.size > 8 else 0.0
                side = 0
                if prev_gs <= GS_THR and gs1000 > GS_THR and m300 > m850 and m850 > m2000 and slope > SLOPE_THR:
                    side = 1
                elif prev_gs >= -GS_THR and gs1000 < -GS_THR and m300 < m850 and m850 < m2000 and slope < -SLOPE_THR:
                    side = -1
                if side != 0:
                    ep = ask if side == 1 else bid
                    active.append({
                        "side": side,
                        "ep_seed": ep,
                        "age": 0,
                        "legs": [[(MODELS[mi][1][0][1], ep)] for mi in range(N_MOD)],
                        "peak": [0.0] * N_MOD,
                        "res": [None] * N_MOD,
                        "last": [0.0] * N_MOD,
                        "allow_dd": [
                            MODELS[mi][5] + max(0.0, bal_std[mi] - 2000.0) * MODELS[mi][6]
                            for mi in range(N_MOD)
                        ],
                    })
                    last_entry_idx = global_idx

            prev_gs = gs1000

            if active:
                keep = []
                for tr in active:
                    side = tr["side"]
                    ep_s = tr["ep_seed"]
                    age = tr["age"]
                    cur_exit_p = bid if side == 1 else ask
                    adv_dist = (ep_s - cur_exit_p) if side == 1 else (cur_exit_p - ep_s)

                    for mi in range(N_MOD):
                        if tr["res"][mi] is not None:
                            continue
                        _, plan, tp_v, tr_act, tr_r, _, _ = MODELS[mi]
                        legs = tr["legs"][mi]
                        if len(legs) < len(plan) and age < 1500:
                            req_drop, new_lot = plan[len(legs)]
                            if adv_dist >= req_drop:
                                legs.append((new_lot, ask if side == 1 else bid))

                        bpnl = sum(
                            ((bid - ep) if side == 1 else (ep - ask)) * (lt * 100.0)
                            for lt, ep in legs
                        )
                        tr["last"][mi] = bpnl
                        if bpnl > tr["peak"][mi]:
                            tr["peak"][mi] = bpnl
                        if bpnl < 0 and -bpnl > max_fl[mi]:
                            max_fl[mi] = -bpnl

                        if bpnl >= tp_v:
                            tr["res"][mi] = bpnl
                        elif tr["peak"][mi] >= tr_act and bpnl <= tr["peak"][mi] * tr_r:
                            tr["res"][mi] = bpnl
                        elif bpnl <= -tr["allow_dd"][mi]:
                            tr["res"][mi] = bpnl

                    tr["age"] = age + 1
                    if tr["age"] >= WINDOW_TICKS:
                        finalize_basket(tr)
                    else:
                        keep.append(tr)
                active = keep

            global_idx += 1
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for tr in active:
        finalize_basket(tr)

    n_baskets = len(hist_std[0]) if hist_std else 0
    print(f"\nTotal ticks: {total_ticks:,} | Total baskets: {n_baskets}")

    for title, hist, bals in (
        ("TABLE 1: STANDARD BROKER COMMISSION ($0.05 / 0.01L = $5/Lot)", hist_std, bal_std),
        ("TABLE 2: FIXED TICKET COMMISSION ($0.50 / TICKET OPENED)", hist_fix, bal_fix),
    ):
        print("\n" + "=" * 118)
        print(title)
        print("=" * 118)
        print(f"{'Model':<42} | {'FinalBal':<11} | {'NetPnL':<12} | {'PF':<5} | {'WR':<6} | {'MaxFloatDD':<11} | {'N':<4}")
        print("-" * 118)
        for mi in range(N_MOD):
            h = hist[mi]
            gp = sum(x for x in h if x > 0)
            gn = abs(sum(x for x in h if x <= 0))
            pf = gp / gn if gn > 0 else 99.0
            wr = sum(1 for x in h if x > 0) / len(h) * 100.0 if h else 0.0
            net = bals[mi] - 2000.0
            print(
                f"{MODELS[mi][0]:<42} | ${bals[mi]:<10,.2f} | {fmt_curr(net):<12} | "
                f"{pf:<5.2f} | {wr:<5.1f}% | -${max_fl[mi]:<10,.2f} | {len(h):<4}"
            )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
