#!/usr/bin/env python3
"""
Phase 25: Macro MA2000 Alignment, Asymmetric CFAR & Multi-Scale Momentum Harmony
=================================================================================
Fast SINGLE-PASS causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10, cooldown=3,500).
Window: 6,000 ticks per trade.

Evaluates online:
  - Table 1: 6 filter combinations on TP=$75 / SL=$100
      1. Baseline (no extra filter)
      2. Macro MA850 align (MA300 vs MA850)
      3. Dual Macro (MA850 + MA2000)
      4. Macro MA850 + Asymmetric CFAR (BUY: W=100/G=0/T=0.1, SELL: W=200/G=80/T=1.0)
      5. Macro MA850 + GS200/GS500 Harmony
      6. Dual Macro + CFAR + Harmony
  - Table 2: 24 TP/SL barriers (TP in 60..150, SL in 60..100) on the Macro850+CFAR+Harmony pool
Both at $0.50 and $5.00 / ticket.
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

TP_GRID = (60.0, 75.0, 90.0, 110.0, 130.0, 150.0)
SL_GRID = (60.0, 75.0, 85.0, 100.0)
BARRIERS = [(tp, sl) for sl in SL_GRID for tp in TP_GRID]
N_BAR = len(BARRIERS)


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


def calc_stats(gross_list, cost):
    net = [g - cost for g in gross_list]
    gp = sum(x for x in net if x > 0)
    gn = abs(sum(x for x in net if x <= 0))
    pf = gp / gn if gn > 0 else (99.0 if gp > 0 else 0.0)
    wr = sum(1 for x in net if x > 0) / len(net) * 100.0 if net else 0.0
    return sum(net), pf, wr


def main():
    t0 = time.time()
    print("=" * 116)
    print("PHASE 25: MACRO MA2000, ASYMMETRIC CFAR & MULTI-SCALE MOMENTUM HARMONY")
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

    buf_g200 = TickRingBuffer(200)
    buf_g500 = TickRingBuffer(500)
    buf_g1000 = TickRingBuffer(1000)
    gs200 = gs500 = gs1000 = 0.0
    c200 = c500 = c1000 = 0

    buf_pwr = TickRingBuffer(210)
    pwr_buy_sum = 0.0
    pwr_buy_cnt = 0
    pwr_sell_sum = 0.0
    pwr_sell_cnt = 0

    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    total_ticks = 0

    active = []
    # Base TP=75/SL=100 gross + flags for each trade
    trade_flags = []  # (m850, m2000, cfar, harm, gpnl_base)
    bar_gross = [[] for _ in range(N_BAR)]  # for Macro850+CFAR+Harmony pool

    def finalize_trade(tr, last_gpnl):
        if tr["age"] < 300:
            return
        gp_base = tr["base"] if tr["base"] is not None else last_gpnl
        m850_ok, m2000_ok, cfar_ok, harm_ok = tr["flags"]
        trade_flags.append((m850_ok, m2000_ok, cfar_ok, harm_ok, gp_base))
        if m850_ok and cfar_ok and harm_ok:
            br = tr["bar"]
            for bi in range(N_BAR):
                v = br[bi]
                bar_gross[bi].append(v if v is not None else last_gpnl)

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

            raw_gs = (m850 - buf_ma850.get_at_lag(200)) * 100.0 if buf_ma850.size > 200 else 0.0
            gsq = raw_gs * raw_gs

            gs200 += raw_gs
            if c200 < 200:
                c200 += 1
            else:
                gs200 -= buf_g200.get_oldest()
            buf_g200.push(raw_gs)

            gs500 += raw_gs
            if c500 < 500:
                c500 += 1
            else:
                gs500 -= buf_g500.get_oldest()
            buf_g500.push(raw_gs)

            gs1000 += raw_gs
            if c1000 < 1000:
                c1000 += 1
            else:
                gs1000 -= buf_g1000.get_oldest()
            buf_g1000.push(raw_gs)

            # Running CFAR power buffers (O(1))
            buf_pwr.push(gsq)
            pwr_buy_sum += gsq
            if pwr_buy_cnt < 100:
                pwr_buy_cnt += 1
            else:
                pwr_buy_sum -= buf_pwr.get_at_lag(100)

            if buf_pwr.size > 80:
                pwr_sell_sum += buf_pwr.get_at_lag(80)
                if pwr_sell_cnt < 120:
                    pwr_sell_cnt += 1
                else:
                    pwr_sell_sum -= buf_pwr.get_at_lag(200)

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
                    if side == 1:
                        m850_ok = m300 > m850
                        m2000_ok = (m300 > m2000 and m850 > m2000)
                        harm_ok = (gs200 > 0.0 and gs500 > 0.0)
                        bg = (pwr_buy_sum / pwr_buy_cnt) if pwr_buy_cnt >= 50 else 0.0
                        cfar_ok = (gsq / (bg + 1e-6)) >= 0.10 if pwr_buy_cnt >= 50 else True
                    else:
                        m850_ok = m300 < m850
                        m2000_ok = (m300 < m2000 and m850 < m2000)
                        harm_ok = (gs200 < 0.0 and gs500 < 0.0)
                        bg = (pwr_sell_sum / pwr_sell_cnt) if pwr_sell_cnt >= 60 else 0.0
                        cfar_ok = (gsq / (bg + 1e-6)) >= 1.00 if pwr_sell_cnt >= 60 else True

                    active.append({
                        "side": side,
                        "open_p": ask if side == 1 else bid,
                        "flags": (m850_ok, m2000_ok, cfar_ok, harm_ok),
                        "age": 0,
                        "last_gpnl": 0.0,
                        "base": None,
                        "bar": [None] * N_BAR if (m850_ok and cfar_ok and harm_ok) else None,
                    })
                    cooldown = COOLDOWN_TICKS

            prev_gs = gs1000

            if active:
                keep = []
                for tr in active:
                    gpnl = ((bid - tr["open_p"]) if tr["side"] == 1 else (tr["open_p"] - ask)) * MULT
                    tr["last_gpnl"] = gpnl

                    if tr["base"] is None:
                        if gpnl >= 75.0 or gpnl <= -100.0:
                            tr["base"] = gpnl

                    br = tr["bar"]
                    if br is not None:
                        for bi in range(N_BAR):
                            if br[bi] is None:
                                tp, sl = BARRIERS[bi]
                                if gpnl >= tp or gpnl <= -sl:
                                    br[bi] = gpnl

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

    print(f"\nTotal ticks: {total_ticks:,} | Valid crossover trades: {len(trade_flags)}")

    filters = [
        ("1. Baseline (no extra filter)",               lambda t: True),
        ("2. Macro MA850 Align (MA300 vs MA850)",       lambda t: t[0]),
        ("3. Dual Macro (MA850 + MA2000)",              lambda t: t[0] and t[1]),
        ("4. Macro MA850 + Asymmetric CFAR",            lambda t: t[0] and t[2]),
        ("5. Macro MA850 + GS200/500 Harmony",          lambda t: t[0] and t[3]),
        ("6. Dual Macro + CFAR + Harmony",              lambda t: t[0] and t[1] and t[2] and t[3]),
    ]

    print("\n" + "=" * 116)
    print("TABLE 1: FILTER COMPARISON ON BASELINE TP=$75 / SL=$100")
    print("=" * 116)
    print(f"{'Filter Configuration':<44} | {'N':<5} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 116)
    for label, fn in filters:
        sub = [t[4] for t in trade_flags if fn(t)]
        if not sub:
            continue
        net05, pf05, wr05 = calc_stats(sub, 0.50)
        net50, pf50, _ = calc_stats(sub, 5.00)
        print(f"{label:<44} | {len(sub):<5} | {fmt_curr(net05):<12} | {pf05:<5.2f} | {fmt_curr(net50):<12} | {pf50:<5.2f} | {wr05:<5.1f}%")

    n_pool = len(bar_gross[0]) if bar_gross else 0
    if n_pool > 0:
        rows = []
        for bi, (tp, sl) in enumerate(BARRIERS):
            s05 = calc_stats(bar_gross[bi], 0.50)
            s50 = calc_stats(bar_gross[bi], 5.00)
            rows.append((tp, sl, s05, s50))
        rows.sort(key=lambda x: x[2][0], reverse=True)

        print("\n" + "=" * 96)
        print(f"TABLE 2: TOP 8 TP/SL BARRIERS ON Macro850+CFAR+Harmony POOL (N={n_pool})")
        print("=" * 96)
        print(f"{'Rank':<5} | {'TP ($)':<7} | {'SL ($)':<7} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
        print("-" * 96)
        for rank, (tp, sl, s05, s50) in enumerate(rows[:8], 1):
            print(
                f"{rank:<5} | ${tp:<6.1f} | ${sl:<6.1f} | {fmt_curr(s05[0]):<12} | {s05[1]:<5.2f} | "
                f"{fmt_curr(s50[0]):<12} | {s50[1]:<5.2f} | {s05[2]:<5.1f}%"
            )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
