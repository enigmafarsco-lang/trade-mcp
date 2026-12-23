#!/usr/bin/env python3
"""
Phase 30: Dynamic 3-Step Micro-Basket & Pullback Inception Engine
==================================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Dual Macro Trend: MA300 > MA850 > MA2000 & slope_MA300 > 0.08 (BUY; reversed for SELL).
Cooldown: 3,500 ticks. Window: 6,000 ticks.

Track 1 — Pullback Inception (Single 0.10L waiting up to 150 ticks for MA20/MA50 touch):
  1. TP=$85 / SL=$65
  2. TP=$110 / SL=$55
  3. TP=$150 / SL=$60 + Trail 65%@+$45
  4. TP=$180 / SL=$50 + Trail 70%@+$50

Track 2 — 3-Tier Staggered Micro-Basket (0.02L @ GS=500 -> 0.03L @ pullback <=250 ticks
          -> 0.05L @ gain>=$15 within <=500 ticks) with $2,000 initial equity & dynamic DD %:
  B1. Max DD 8% equity + Basket TP=$45
  B2. Max DD 10% equity + Basket TP=$65
  B3. Max DD 12% equity + Trail 60%@+$50 + TP=$120
  B4. Max DD 15% equity + Trail 70%@+$70 + TP=$180

Both at $0.50 and $5.00 / ticket (Track 2 charges commission per leg opened).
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

COOLDOWN_TICKS = 3500
WINDOW_TICKS = 6000
MULT_010 = 10.0  # 0.10 lot = $10 per $1 move

T1_MODELS = [
    ("1. Pullback TP=$85 / SL=$65",               85.0, 65.0, 999.0, 0.00),
    ("2. Pullback TP=$110 / SL=$55",             110.0, 55.0, 999.0, 0.00),
    ("3. Pullback TP=$150 / SL=$60 + Tr65%@45",  150.0, 60.0,  45.0, 0.65),
    ("4. Pullback TP=$180 / SL=$50 + Tr70%@50",  180.0, 50.0,  50.0, 0.70),
]
N_T1 = len(T1_MODELS)

B_MODELS = [
    ("B1: DD 8% eq + TP=$45",                    0.08,  45.0, 999.0, 0.00),
    ("B2: DD 10% eq + TP=$65",                   0.10,  65.0, 999.0, 0.00),
    ("B3: DD 12% eq + Tr60%@50 + TP=$120",       0.12, 120.0,  50.0, 0.60),
    ("B4: DD 15% eq + Tr70%@70 + TP=$180",       0.15, 180.0,  70.0, 0.70),
]
N_B = len(B_MODELS)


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


def pf_wr(net_list):
    gp = sum(x for x in net_list if x > 0)
    gn = abs(sum(x for x in net_list if x <= 0))
    pf = gp / gn if gn > 0 else (99.0 if gp > 0 else 0.0)
    wr = sum(1 for x in net_list if x > 0) / len(net_list) * 100.0 if net_list else 0.0
    return sum(net_list), pf, wr


def main():
    t0 = time.time()
    print("=" * 116)
    print("PHASE 30: DYNAMIC 3-STEP MICRO-BASKET & PULLBACK INCEPTION ENGINE")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print("Macro:   MA300/MA850/MA2000 aligned & |MA300 slope|>0.08 | Cooldown: 3,500 | Window: 6,000 ticks")
    print("Fills:   Exact bid/ask | Initial Equity (Track 2): $2,000 | Costs: $0.50 & $5.00 / ticket")
    print("=" * 116)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No Sep-Dec 2026 tick files found in /tmp.")
        sys.exit(1)

    ma20 = RunningMA(20)
    ma50 = RunningMA(50)
    ma300 = RunningMA(300)
    ma850 = RunningMA(850)
    ma2000 = RunningMA(2000)
    b_m300 = TickRingBuffer(20)
    b_m850 = TickRingBuffer(250)
    b_raw_gs = TickRingBuffer(1000)
    gs1000 = 0.0
    gs_cnt = 0

    prev_gs = 0.0
    last_t1_idx = -COOLDOWN_TICKS
    last_t2_idx = -COOLDOWN_TICKS
    global_idx = 0
    total_ticks = 0

    # Track 1 state
    pending_pb = None  # [side, target_m20, target_m50, age, fallback_p]
    t1_active = []
    t1_gross = [[] for _ in range(N_T1)]

    # Track 2 state
    t2_active = []
    t2_eq05 = [2000.0] * N_B
    t2_eq50 = [2000.0] * N_B
    t2_n05 = [[] for _ in range(N_B)]
    t2_n50 = [[] for _ in range(N_B)]

    def close_t1(tr, last_gpnl):
        for mi in range(N_T1):
            v = tr["r"][mi]
            t1_gross[mi].append(v if v is not None else last_gpnl)

    def close_t2(tr, last_bpnl, n_legs):
        for bi in range(N_B):
            bp = tr["r"][bi] if tr["r"][bi] is not None else last_bpnl
            r05 = bp - n_legs * 0.50
            r50 = bp - n_legs * 5.00
            t2_eq05[bi] += r05
            t2_eq50[bi] += r50
            t2_n05[bi].append(r05)
            t2_n50[bi].append(r50)

    for fpath in files:
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            mid = (bid + ask) * 0.5

            m20 = ma20.update(mid)
            m50 = ma50.update(mid)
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

            if global_idx >= 2000:
                slope = (m300 - b_m300.get_at_lag(8)) * 100.0 if b_m300.size > 8 else 0.0
                macro_buy = (m300 > m850 and m850 > m2000 and slope > 0.08)
                macro_sell = (m300 < m850 and m850 < m2000 and slope < -0.08)

                # Pending Track 1 pullback check
                if pending_pb is not None:
                    p_side, pm20, pm50, p_age, fb_p = pending_pb
                    p_age += 1
                    hit = (p_side == 1 and (bid <= pm20 or bid <= pm50)) or (
                        p_side == -1 and (ask >= pm20 or ask >= pm50)
                    )
                    if hit:
                        ep = ask if p_side == 1 else bid
                        t1_active.append({"side": p_side, "open_p": ep, "age": 0, "last": 0.0, "r": [None] * N_T1, "p": [0.0] * N_T1})
                        last_t1_idx = global_idx
                        pending_pb = None
                    elif p_age >= 150:
                        t1_active.append({"side": p_side, "open_p": fb_p, "age": 0, "last": 0.0, "r": [None] * N_T1, "p": [0.0] * N_T1})
                        last_t1_idx = global_idx
                        pending_pb = None
                    else:
                        pending_pb[3] = p_age
                elif (global_idx - last_t1_idx) >= COOLDOWN_TICKS:
                    if prev_gs <= 1075.0 and gs1000 > 1075.0 and macro_buy:
                        pending_pb = [1, m20, m50, 0, ask]
                    elif prev_gs >= -1075.0 and gs1000 < -1075.0 and macro_sell:
                        pending_pb = [-1, m20, m50, 0, bid]

                # Track 2 staggered basket trigger (GS=500)
                if (global_idx - last_t2_idx) >= COOLDOWN_TICKS:
                    side2 = 0
                    if prev_gs <= 500.0 and gs1000 > 500.0 and macro_buy:
                        side2 = 1
                    elif prev_gs >= -500.0 and gs1000 < -500.0 and macro_sell:
                        side2 = -1
                    if side2 != 0:
                        ep1 = ask if side2 == 1 else bid
                        t2_active.append({
                            "side": side2,
                            "legs": [(0.02, ep1)],
                            "age": 0,
                            "last": 0.0,
                            "r": [None] * N_B,
                            "p": [0.0] * N_B,
                            "max_loss": [max(10.0, t2_eq05[bi] * B_MODELS[bi][1]) for bi in range(N_B)],
                        })
                        last_t2_idx = global_idx

            prev_gs = gs1000

            # Update Track 1 active trades
            if t1_active:
                keep1 = []
                for tr in t1_active:
                    gpnl = ((bid - tr["open_p"]) if tr["side"] == 1 else (tr["open_p"] - ask)) * MULT_010
                    tr["last"] = gpnl
                    rr = tr["r"]
                    pp = tr["p"]
                    for mi in range(N_T1):
                        if rr[mi] is None:
                            if gpnl > pp[mi]:
                                pp[mi] = gpnl
                            _, tp_v, sl_v, tr_act, tr_r = T1_MODELS[mi]
                            if gpnl >= tp_v:
                                rr[mi] = gpnl
                            else:
                                fl = -sl_v
                                if pp[mi] >= tr_act:
                                    tf = pp[mi] * tr_r
                                    if tf > fl:
                                        fl = tf
                                if gpnl <= fl:
                                    rr[mi] = gpnl
                    tr["age"] += 1
                    if tr["age"] >= WINDOW_TICKS:
                        close_t1(tr, gpnl)
                    else:
                        keep1.append(tr)
                t1_active = keep1

            # Update Track 2 active baskets
            if t2_active:
                keep2 = []
                for tr in t2_active:
                    side = tr["side"]
                    legs = tr["legs"]
                    age = tr["age"]

                    if len(legs) == 1 and age < 250:
                        if (side == 1 and bid <= mid) or (side == -1 and ask >= mid):
                            legs.append((0.03, ask if side == 1 else bid))
                    if len(legs) == 2 and age < 500:
                        cur_g = sum(((bid - ep) if side == 1 else (ep - ask)) * (lt * 100.0) for lt, ep in legs)
                        if cur_g >= 15.0:
                            legs.append((0.05, ask if side == 1 else bid))

                    bpnl = sum(((bid - ep) if side == 1 else (ep - ask)) * (lt * 100.0) for lt, ep in legs)
                    tr["last"] = bpnl
                    rr = tr["r"]
                    pp = tr["p"]
                    ml = tr["max_loss"]
                    for bi in range(N_B):
                        if rr[bi] is None:
                            if bpnl > pp[bi]:
                                pp[bi] = bpnl
                            _, _, tp_v, tr_act, tr_r = B_MODELS[bi]
                            if bpnl >= tp_v:
                                rr[bi] = bpnl
                            elif pp[bi] >= tr_act and bpnl <= pp[bi] * tr_r:
                                rr[bi] = bpnl
                            elif bpnl <= -ml[bi]:
                                rr[bi] = bpnl

                    tr["age"] = age + 1
                    if tr["age"] >= WINDOW_TICKS:
                        close_t2(tr, bpnl, len(legs))
                    else:
                        keep2.append(tr)
                t2_active = keep2

            global_idx += 1
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for tr in t1_active:
        close_t1(tr, tr["last"])
    for tr in t2_active:
        close_t2(tr, tr["last"], len(tr["legs"]))

    print(f"\nTotal ticks: {total_ticks:,} | Track 1 trades: {len(t1_gross[0])} | Track 2 baskets: {len(t2_n05[0])}")

    print("\n" + "=" * 116)
    print("TABLE 1: TRACK 1 — PULLBACK INCEPTION (SINGLE 0.10 LOT, WAIT MA20/MA50)")
    print("=" * 116)
    print(f"{'Model':<44} | {'N':<5} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 116)
    for mi, m in enumerate(T1_MODELS):
        g = t1_gross[mi]
        net05, pf05, wr05 = pf_wr([x - 0.50 for x in g])
        net50, pf50, _ = pf_wr([x - 5.00 for x in g])
        print(f"{m[0]:<44} | {len(g):<5} | {fmt_curr(net05):<12} | {pf05:<5.2f} | {fmt_curr(net50):<12} | {pf50:<5.2f} | {wr05:<5.1f}%")

    print("\n" + "=" * 124)
    print("TABLE 2: TRACK 2 — 3-TIER STAGGERED MICRO-BASKET (0.02->0.03->0.05L, $2,000 EQUITY)")
    print("=" * 124)
    print(f"{'Basket Model':<38} | {'N':<4} | {'FinalEq($0.50)':<14} | {'Net($0.50)':<12} | {'PF':<5} | {'Net($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 124)
    for bi, bm in enumerate(B_MODELS):
        net05, pf05, wr05 = pf_wr(t2_n05[bi])
        net50, pf50, _ = pf_wr(t2_n50[bi])
        print(
            f"{bm[0]:<38} | {len(t2_n05[bi]):<4} | ${t2_eq05[bi]:<13,.2f} | "
            f"{fmt_curr(net05):<12} | {pf05:<5.2f} | {fmt_curr(net50):<12} | {pf50:<5.2f} | {wr05:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
