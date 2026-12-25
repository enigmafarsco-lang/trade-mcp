#!/usr/bin/env python3
"""
Phase 21: Pure Empirical Data Profiler & MFE/MAE Distribution Lab
==================================================================
Fast SINGLE-PASS causal tick-level profiler on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Entry: Clean Crossover Inception (GS crosses ±1075 & |MA300 slope|>0.10, cooldown=3500 ticks).
Tracking Window: 4,000 ticks per trade.

Generated Analytical Tables:
  1. MFE (Maximum Favorable Excursion) & MAE (Maximum Adverse Excursion) Quantiles ($ & ATR)
  2. Pre-Peak Drawdown Distribution for Winning Runners (Non-Destructive SL Discovery)
  3. Mathematical Momentum Anatomy at Exact Peak Price (MFE)
  4. Joint Empirical Barrier Grid: 30 combinations of TP (1.0..3.5 ATR) x SL (1.0..3.0 ATR)
     at both $0.50 and $5.00 / ticket (computed online with minimal RAM).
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
WINDOW_TICKS = 4000
LOT = 0.10
MULT = LOT * 100.0
TP_GRID = (1.0, 1.5, 2.0, 2.5, 3.0, 3.5)
SL_GRID = (1.0, 1.5, 2.0, 2.5, 3.0)
BARRIERS = [(tp, sl) for tp in TP_GRID for sl in SL_GRID]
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


class ProfilerIndicatorEngine:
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


def quantile(arr, q):
    if not arr:
        return 0.0
    s = sorted(arr)
    k = (len(s) - 1) * q
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[int(f)] * (c - k) + s[int(c)] * (k - f)


def main():
    t0 = time.time()
    print("=" * 95)
    print("PHASE 21: PURE EMPIRICAL DATA PROFILER & MFE/MAE DISTRIBUTION LAB")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Clean Crossover Inception (GS crosses ±{GS_ENTRY_THR:.0f} & |MA300 slope|>{SLOPE_ENTRY_THR:.2f}, cooldown={COOLDOWN_TICKS})")
    print(f"Window:  {WINDOW_TICKS} ticks | Lot: {LOT:.2f} | Costs: $0.50 & $5.00 / ticket")
    print("=" * 95)

    files = [f for f in TICK_FILES if os.path.exists(f)]
    if not files:
        print("Error: No tick pickle files found in /tmp.")
        sys.exit(1)

    engine = ProfilerIndicatorEngine()
    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    total_ticks = 0

    active_tracks = []
    finished_stats = []  # lightweight summary tuples
    barrier_gross_pnls = [[] for _ in range(N_BAR)]

    def finalize_track(tr, last_fav_p):
        finished_stats.append((
            tr["mfe_price"],
            tr["mfe_atr"],
            tr["mae_price"],
            tr["mae_atr"],
            tr["ticks_to_mfe"],
            tr["mae_before_mfe_atr"],
            tr["mfe_snap"],
        ))
        bar_res = tr["bar_res"]
        for bi in range(N_BAR):
            val = bar_res[bi]
            barrier_gross_pnls[bi].append((val if val is not None else last_fav_p) * MULT)

    for fpath in files:
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        n_ticks = len(ticks)
        total_ticks += n_ticks
        for row in ticks:
            bid = row.bid
            ask = row.ask
            price = (bid + ask) * 0.5
            engine.update(price)

            if cooldown > 0:
                cooldown -= 1

            curr_gs = engine.gs1000_sum

            if cooldown == 0 and global_idx >= 2000:
                slope = engine.get_slope()
                side = 0
                if prev_gs < GS_ENTRY_THR and curr_gs >= GS_ENTRY_THR and slope > SLOPE_ENTRY_THR:
                    side = 1
                elif prev_gs > -GS_ENTRY_THR and curr_gs <= -GS_ENTRY_THR and slope < -SLOPE_ENTRY_THR:
                    side = -1
                if side != 0:
                    active_tracks.append({
                        "side": side,
                        "open_p": ask if side == 1 else bid,
                        "open_atr": engine.current_atr,
                        "ticks_held": 0,
                        "mfe_price": 0.0,
                        "mae_price": 0.0,
                        "mfe_atr": 0.0,
                        "mae_atr": 0.0,
                        "ticks_to_mfe": 0,
                        "mae_before_mfe_atr": 0.0,
                        "curr_mae_atr": 0.0,
                        "mfe_snap": None,
                        "bar_res": [None] * N_BAR,
                        "last_fav_p": 0.0,
                    })
                    cooldown = COOLDOWN_TICKS

            prev_gs = curr_gs

            if active_tracks:
                keep = []
                for tr in active_tracks:
                    tr["ticks_held"] += 1
                    if tr["side"] == 1:
                        fav_p = bid - tr["open_p"]
                        adv_p = tr["open_p"] - ask
                    else:
                        fav_p = tr["open_p"] - ask
                        adv_p = bid - tr["open_p"]
                    tr["last_fav_p"] = fav_p

                    inv_atr = 1.0 / tr["open_atr"]
                    fav_atr = fav_p * inv_atr
                    adv_atr = adv_p * inv_atr

                    if adv_atr > tr["curr_mae_atr"]:
                        tr["curr_mae_atr"] = adv_atr

                    if fav_p > tr["mfe_price"]:
                        tr["mfe_price"] = fav_p
                        tr["mfe_atr"] = fav_atr
                        tr["ticks_to_mfe"] = tr["ticks_held"]
                        tr["mae_before_mfe_atr"] = tr["curr_mae_atr"]
                        tr["mfe_snap"] = (
                            abs(curr_gs),
                            abs(engine.gs960_sum),
                            engine.get_log_gs(),
                            engine.get_inv_gs960(),
                            engine.get_d1_velocity(50),
                            engine.get_d2_acceleration(50),
                        )

                    if adv_p > tr["mae_price"]:
                        tr["mae_price"] = adv_p
                        tr["mae_atr"] = adv_atr

                    bar_res = tr["bar_res"]
                    for bi in range(N_BAR):
                        if bar_res[bi] is None:
                            tp, sl = BARRIERS[bi]
                            if fav_atr >= tp:
                                bar_res[bi] = fav_p
                            elif adv_atr >= sl:
                                bar_res[bi] = -adv_p

                    if tr["ticks_held"] >= WINDOW_TICKS:
                        finalize_track(tr, fav_p)
                    else:
                        keep.append(tr)
                active_tracks = keep

            global_idx += 1
        print(f"  done {os.path.basename(fpath)} ({n_ticks:,} ticks)")

    for tr in active_tracks:
        finalize_track(tr, tr["last_fav_p"])

    N = len(finished_stats)
    print(f"\nTotal ticks: {total_ticks:,} | Empirically Profiled N = {N} Pristine Crossover Trades.")

    mfes_usd = [t[0] * MULT for t in finished_stats]
    mfes_atr = [t[1] for t in finished_stats]
    maes_usd = [t[2] * MULT for t in finished_stats]
    maes_atr = [t[3] for t in finished_stats]
    times_to_mfe = [t[4] for t in finished_stats]

    print("\n" + "=" * 95)
    print("TABLE 1: MAXIMUM FAVORABLE (MFE) & ADVERSE (MAE) EXCURSION QUANTILES")
    print("=" * 95)
    print(f"| {'Metric':<27} | {'p10':<7} | {'p25':<7} | {'Median (p50)':<12} | {'p75':<7} | {'p90':<7} | {'Max':<7} |")
    print(f"|{'-'*29}|{'-'*9}|{'-'*9}|{'-'*14}|{'-'*9}|{'-'*9}|{'-'*9}|")
    print(f"| {'Peak Profit MFE ($/0.10L)':<27} | ${quantile(mfes_usd, 0.10):<6.2f} | ${quantile(mfes_usd, 0.25):<6.2f} | ${quantile(mfes_usd, 0.50):<11.2f} | ${quantile(mfes_usd, 0.75):<6.2f} | ${quantile(mfes_usd, 0.90):<6.2f} | ${max(mfes_usd):<6.2f} |")
    print(f"| {'Peak Profit MFE (ATR Units)':<27} | {quantile(mfes_atr, 0.10):<7.2f} | {quantile(mfes_atr, 0.25):<7.2f} | {quantile(mfes_atr, 0.50):<12.2f} | {quantile(mfes_atr, 0.75):<7.2f} | {quantile(mfes_atr, 0.90):<7.2f} | {max(mfes_atr):<7.2f} |")
    print(f"| {'Max Drawdown MAE ($/0.10L)':<27} | ${quantile(maes_usd, 0.10):<6.2f} | ${quantile(maes_usd, 0.25):<6.2f} | ${quantile(maes_usd, 0.50):<11.2f} | ${quantile(maes_usd, 0.75):<6.2f} | ${quantile(maes_usd, 0.90):<6.2f} | ${max(maes_usd):<6.2f} |")
    print(f"| {'Max Drawdown MAE (ATR)':<27} | {quantile(maes_atr, 0.10):<7.2f} | {quantile(maes_atr, 0.25):<7.2f} | {quantile(maes_atr, 0.50):<12.2f} | {quantile(maes_atr, 0.75):<7.2f} | {quantile(maes_atr, 0.90):<7.2f} | {max(maes_atr):<7.2f} |")
    print(f"| {'Time to Peak MFE (Ticks)':<27} | {quantile(times_to_mfe, 0.10):<7.0f} | {quantile(times_to_mfe, 0.25):<7.0f} | {quantile(times_to_mfe, 0.50):<12.0f} | {quantile(times_to_mfe, 0.75):<7.0f} | {quantile(times_to_mfe, 0.90):<7.0f} | {max(times_to_mfe):<7.0f} |")
    print("=" * 95)

    print("\n" + "=" * 95)
    print("TABLE 2: PRE-PEAK DRAWDOWN OF WINNERS (HOW MUCH NOISE DO REAL WINNERS ENDURE?)")
    print("=" * 95)
    print(f"| {'Winner Category':<28} | {'N Trades':<8} | {'Median Pre-Peak MAE':<21} | {'p75 Pre-Peak MAE':<18} | {'p90 Pre-Peak MAE':<16} |")
    print(f"|{'-'*30}|{'-'*10}|{'-'*23}|{'-'*20}|{'-'*18}|")
    for min_mfe in (1.0, 1.5, 2.0, 2.5, 3.0):
        pre_maes = [t[5] for t in finished_stats if t[1] >= min_mfe]
        if pre_maes:
            print(
                f"| MFE >= +{min_mfe:.1f} ATR Runners      | {len(pre_maes):<8} | "
                f"{quantile(pre_maes, 0.50):<17.2f} ATR | {quantile(pre_maes, 0.75):<14.2f} ATR | "
                f"{quantile(pre_maes, 0.90):<12.2f} ATR |"
            )
    print("=" * 95)

    snaps = [t[6] for t in finished_stats if t[6] is not None]
    if snaps:
        c = len(snaps)
        print("\n" + "=" * 95)
        print("TABLE 3: MATHEMATICAL MOMENTUM ANATOMY AT THE EXACT TICK OF PEAK PRICE (MFE)")
        print("=" * 95)
        print(f"| {'Metric':<32} | {'Empirical Value at Peak Price MFE':>33} |")
        print(f"|{'-'*34}|{'-'*35}|")
        print(f"| {'Mean GS_1000 at Peak Price':<32} | {sum(s[0] for s in snaps)/c:>33.1f} |")
        print(f"| {'Mean GS_960 at Peak Price':<32} | {sum(s[1] for s in snaps)/c:>33.1f} |")
        print(f"| {'Mean ln(|GS|) at Peak Price':<32} | {sum(s[2] for s in snaps)/c:>33.3f} |")
        print(f"| {'Mean 1/GS_960 (x1e-5) at Peak':<32} | {(sum(s[3] for s in snaps)/c)*1e5:>33.4f} |")
        print(f"| {'Mean Velocity (dGS/dt) at Peak':<32} | {sum(s[4] for s in snaps)/c:>33.2f} |")
        print(f"| {'Mean Acceleration (d2GS) at Peak':<32} | {sum(s[5] for s in snaps)/c:>33.4f} |")
        print("=" * 95)

    for cost in (0.50, 5.00):
        print("\n" + "=" * 105)
        print(f"TABLE 4: JOINT EMPIRICAL TP / SL BARRIER GRID SIMULATION (COMMISSION = ${cost:.2f} / TICKET)")
        print("=" * 105)
        print(f"| {'TP (ATR)':<9} | {'SL (ATR)':<9} | {'WR (%)':<8} | {'Net Profit ($)':<14} | {'PF':<6} | {'Max DD ($)':<11} | {'Avg ($)':<9} |")
        print(f"|{'-'*11}|{'-'*11}|{'-'*10}|{'-'*16}|{'-'*8}|{'-'*13}|{'-'*11}|")

        best_row = None
        best_net = -1e18

        for bi, (tp, sl) in enumerate(BARRIERS):
            pnls = [g - cost for g in barrier_gross_pnls[bi]]
            total_net = sum(pnls)
            wins = sum(p for p in pnls if p > 0)
            losses = sum(p for p in pnls if p <= 0)
            n_w = sum(1 for p in pnls if p > 0)
            pf = (wins / abs(losses)) if losses != 0 else (999.0 if wins > 0 else 0.0)
            wr = (n_w / len(pnls)) * 100.0 if pnls else 0.0
            avg_t = total_net / len(pnls) if pnls else 0.0

            cum = 0.0
            peak = 0.0
            mdd = 0.0
            for p in pnls:
                cum += p
                if cum > peak:
                    peak = cum
                dd = peak - cum
                if dd > mdd:
                    mdd = dd

            net_str = f"+${total_net:,.2f}" if total_net >= 0 else f"-${abs(total_net):,.2f}"
            avg_str = f"+${avg_t:.2f}" if avg_t >= 0 else f"-${abs(avg_t):.2f}"
            if total_net > best_net:
                best_net = total_net
                best_row = (tp, sl, wr, net_str, pf, mdd, avg_str)

            print(f"| +{tp:<8.1f} | -{sl:<8.1f} | {wr:<8.1f} | {net_str:<14} | {pf:<6.2f} | ${mdd:<10.2f} | {avg_str:<9} |")

        print("=" * 105)
        if best_row:
            print(f"BEST AT ${cost:.2f}: TP=+{best_row[0]:.1f} ATR | SL=-{best_row[1]:.1f} ATR | Net: {best_row[3]} | PF: {best_row[4]:.2f} | WR: {best_row[2]:.1f}% | MaxDD: ${best_row[5]:,.2f}")
        print("=" * 105)

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
