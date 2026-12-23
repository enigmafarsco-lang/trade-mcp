#!/usr/bin/env python3
"""
Phase 17: User's Custom Structural Exit & Stop Lab on Filtered Algorithmic Entries
===================================================================================
Single-pass fast evaluation of all custom exit methods on OUR OWN filtered
algorithmic entries (GS >= 1075 & MA300 slope > 0.10, cooldown = 800 ticks),
NOT on raw unfiltered Amir trades.

Pure Python stdlib, strictly causal, real bid/ask fills on Sep-Dec 2026 pickles.
"""

import os
import pickle
from datetime import datetime, timezone

TICK_FILES = [
    "/tmp/sep_ticks.pkl",
    "/tmp/2026-10-ticks.pkl",
    "/tmp/2026-11-ticks.pkl",
    "/tmp/2026-12-ticks.pkl",
]

COSTS = (0.50, 5.00)
LOT_SIZE = 0.10
OZ = LOT_SIZE * 100.0  # $10 per $1 move


def extract_tick(tick):
    """Support trade_mcp.candle_replay.Tick(ts, bid, ask), tuple/list, or dict."""
    if hasattr(tick, "ts") and hasattr(tick, "bid") and hasattr(tick, "ask"):
        t_val = tick.ts
        bid = float(tick.bid)
        ask = float(tick.ask)
    elif isinstance(tick, dict):
        t_val = tick.get("time", tick.get("dt", tick.get("ts")))
        bid = float(tick.get("bid", tick.get("price", 0.0)))
        ask = float(tick.get("ask", bid + 0.15))
    elif isinstance(tick, (tuple, list)) and len(tick) >= 2:
        t_val = tick[0]
        bid = float(tick[1])
        ask = float(tick[2]) if len(tick) > 2 else bid + 0.15
    else:
        return None
    if isinstance(t_val, (int, float)):
        t_dt = float(t_val)
    elif isinstance(t_val, datetime):
        if t_val.tzinfo is None:
            t_val = t_val.replace(tzinfo=timezone.utc)
        t_dt = t_val.timestamp()
    else:
        return None
    return t_dt, bid, ask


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
        return self.data[(self.head - 1 + self.capacity) % self.capacity]

    def get_at_lag(self, lag):
        if lag >= self.size:
            return self.data[0]
        return self.data[(self.head - 1 - lag + self.capacity) % self.capacity]


class RunningMA:
    __slots__ = ("length", "buf", "running_sum", "count", "cur")

    def __init__(self, length):
        self.length = length
        self.buf = TickRingBuffer(length + 4)
        self.running_sum = 0.0
        self.count = 0
        self.cur = 0.0

    def update(self, val):
        self.buf.push(val)
        self.running_sum += val
        if self.count < self.length:
            self.count += 1
        else:
            self.running_sum -= self.buf.get_at_lag(self.length)
        self.cur = self.running_sum / self.count
        return self.cur


class CausalCFAR:
    __slots__ = ("win_len", "guard_len", "thr", "buf", "ref_sum", "ref_count")

    def __init__(self, win_len, guard_len, thr):
        self.win_len = win_len
        self.guard_len = guard_len
        self.thr = thr * 0.10
        self.buf = TickRingBuffer(win_len + guard_len + 4)
        self.ref_sum = 0.0
        self.ref_count = 0

    def update(self, val):
        self.buf.push(val)
        if self.buf.size > self.guard_len:
            self.ref_sum += self.buf.get_at_lag(self.guard_len)
            if self.ref_count < self.win_len:
                self.ref_count += 1
            else:
                self.ref_sum -= self.buf.get_at_lag(self.guard_len + self.win_len)

    def triggered(self, val, side):
        if self.ref_count < max(20, self.win_len // 2):
            return False
        diff = val - (self.ref_sum / self.ref_count)
        return (diff < -self.thr) if side == 1 else (diff > self.thr)


class FullIndicatorSuite:
    def __init__(self):
        self.ma850 = RunningMA(850)
        self.buf_ma850 = TickRingBuffer(205)
        self.buf_raw_gs = TickRingBuffer(1002)
        self.gs_sum = 0.0
        self.gs_count = 0

        self.ma300 = RunningMA(300)
        self.buf_ma300 = TickRingBuffer(12)

        self.buf_raw_gs960 = TickRingBuffer(962)
        self.gs960_sum = 0.0
        self.gs960_count = 0

        self.ms_50 = RunningMA(50)
        self.ms_800 = RunningMA(800)
        self.ms_1000 = RunningMA(1000)
        self.ms_2000 = RunningMA(2000)

        self.ma_dir_20 = RunningMA(20)
        self.ma_dir_50 = RunningMA(50)
        self.ma_dir_100 = RunningMA(100)
        self.ma_dir_150 = RunningMA(150)

        self.cfar_sell = CausalCFAR(200, 80, 1.0)
        self.cfar_buy = CausalCFAR(100, 0, 0.1)

    def update(self, price):
        m850 = self.ma850.update(price)
        self.buf_ma850.push(m850)
        m300 = self.ma300.update(price)
        self.buf_ma300.push(m300)

        raw_gs = (m850 - self.buf_ma850.get_at_lag(200)) * 100.0 if self.buf_ma850.size > 200 else 0.0

        self.gs_sum += raw_gs
        if self.gs_count < 1000:
            self.gs_count += 1
        else:
            self.gs_sum -= self.buf_raw_gs.get_oldest()
        self.buf_raw_gs.push(raw_gs)

        self.gs960_sum += raw_gs
        if self.gs960_count < 960:
            self.gs960_count += 1
        else:
            self.gs960_sum -= self.buf_raw_gs960.get_oldest()
        self.buf_raw_gs960.push(raw_gs)

        self.ms_50.update(price)
        self.ms_800.update(price)
        self.ms_1000.update(price)
        self.ms_2000.update(price)

        self.ma_dir_20.update(price)
        self.ma_dir_50.update(price)
        self.ma_dir_100.update(price)
        self.ma_dir_150.update(price)

        self.cfar_sell.update(price)
        self.cfar_buy.update(price)

    def get_slope(self):
        if self.buf_ma300.size > 8:
            return (self.buf_ma300.get_latest() - self.buf_ma300.get_at_lag(8)) * 100.0
        return 0.0


def fmt_money(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def summarize(closed_gross, cost, max_float_loss):
    nets = [g - cost for g in closed_gross]
    wins = [x for x in nets if x > 0]
    losses = [x for x in nets if x <= 0]
    loss_sum = abs(sum(losses))
    pf = (sum(wins) / loss_sum) if loss_sum > 0 else (999.0 if wins else 0.0)
    wr = (len(wins) / len(nets) * 100.0) if nets else 0.0
    return {
        "net": sum(nets),
        "pf": pf,
        "wr": wr,
        "trades": len(nets),
        "wins": len(wins),
        "losses": len(losses),
        "max_dd": max_float_loss + cost if max_float_loss > 0 else 0.0,
    }


def main():
    print("=" * 88)
    print("PHASE 17: USER'S CUSTOM EXIT & STOP LAB ON ALGORITHMIC FILTERED ENTRIES")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print("Entry:   Own GS>=1075 & MA300 slope>0.10 (cooldown=800 ticks), NO raw Amir trades")
    print("Lot:     0.10 (single position, no grid) | Costs: $0.50 & $5.00 / ticket")
    print("=" * 88)

    # Pass 1: generate filtered entries + trajectory profile in one shot
    print("\n[Pass 1/2] Generating filtered entries & profiling GS trajectory...")
    eng = FullIndicatorSuite()
    entries = []
    active_prof = []
    profiles = []
    cooldown = 0
    total_ticks = 0

    for fpath in TICK_FILES:
        if not os.path.exists(fpath):
            continue
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        for tick in ticks:
            nt = extract_tick(tick)
            if nt is None:
                continue
            t_ts, bid, ask = nt
            total_ticks += 1
            eng.update(0.5 * (bid + ask))
            gs = eng.gs_sum
            abs_gs = abs(gs)

            if active_prof:
                keep = []
                for tr in active_prof:
                    side, open_p, hist = tr
                    pnl = (bid - open_p) if side == 1 else (open_p - ask)
                    hist.append(abs_gs)
                    if len(hist) >= 1500 or pnl >= 2.50 or pnl <= -3.00:
                        n = len(hist)
                        profiles.append((hist[0], hist[n // 4], hist[n // 2], hist[(3 * n) // 4], max(hist), hist[-1]))
                    else:
                        keep.append(tr)
                active_prof = keep

            if cooldown > 0:
                cooldown -= 1
                continue
            slope = eng.get_slope()
            if gs >= 1075.0 and slope > 0.10:
                entries.append((t_ts, 1, ask))
                active_prof.append([1, ask, [abs_gs]])
                cooldown = 800
            elif gs <= -1075.0 and slope < -0.10:
                entries.append((t_ts, -1, bid))
                active_prof.append([-1, bid, [abs_gs]])
                cooldown = 800
        print(f"  {os.path.basename(fpath)}: {len(ticks):,} ticks | entries={len(entries)}")

    m = len(profiles)
    avg_0 = sum(p[0] for p in profiles) / m
    avg_25 = sum(p[1] for p in profiles) / m
    avg_50 = sum(p[2] for p in profiles) / m
    avg_75 = sum(p[3] for p in profiles) / m
    avg_pk = sum(p[4] for p in profiles) / m
    avg_en = sum(p[5] for p in profiles) / m

    print(f"\nTotal ticks: {total_ticks:,} | Filtered entries: {len(entries)} | Profiled: {m}")
    print("\n--- STEP 1: GS MOMENTUM TRAJECTORY PROFILING TABLE ---")
    print(f"  GS at Inception (0%):  {avg_0:>12.1f}")
    print(f"  GS at 25% Life:        {avg_25:>12.1f}")
    print(f"  GS at 50% Midpoint:    {avg_50:>12.1f}")
    print(f"  GS at 75% Life:        {avg_75:>12.1f}")
    print(f"  GS Peak Maximum:       {avg_pk:>12.1f}")
    print(f"  GS at Exit (100%):     {avg_en:>12.1f}")

    # Define all configs for single-pass Pass 2
    configs = [
        ("1A", "ms1=50   vs ms2=2000", 50, 0.0, 0),
        ("1A", "ms1=300  vs ms2=2000", 300, 0.0, 0),
        ("1A", "ms1=800  vs ms2=2000", 800, 0.0, 0),
        ("1A", "ms1=1000 vs ms2=2000", 1000, 0.0, 0),
        ("1B", f"ms1=300_RelGS={avg_50*0.75:.0f}", 300, avg_50 * 0.75, 0),
        ("1B", f"ms1=300_RelGS={avg_50:.0f}", 300, avg_50, 0),
        ("1B", f"ms1=300_RelGS={avg_50*1.25:.0f}", 300, avg_50 * 1.25, 0),
        ("1B", f"ms1=800_RelGS={avg_50*0.75:.0f}", 800, avg_50 * 0.75, 0),
        ("1B", f"ms1=800_RelGS={avg_50:.0f}", 800, avg_50, 0),
        ("1B", f"ms1=800_RelGS={avg_50*1.25:.0f}", 800, avg_50 * 1.25, 0),
        ("2B", "DirMA=20  (No Timer)", 0, 0.0, 20),
        ("2B", "DirMA=50  (No Timer)", 0, 0.0, 50),
        ("2B", "DirMA=100 (No Timer)", 0, 0.0, 100),
        ("2B", "DirMA=150 (No Timer)", 0, 0.0, 150),
        ("2A", "DirMA=50  + GSTimer", 0, avg_50, 50),
        ("2A", "DirMA=100 + GSTimer", 0, avg_50, 100),
        ("3",  "GS960 Decay Inversion", 0, 0.0, 0),
    ]
    n_cfg = len(configs)
    active = [None] * n_cfg   # [side, open_p, peak_gs, ticks_held]
    closed = [[] for _ in range(n_cfg)]
    max_fl = [0.0] * n_cfg

    print(f"\n[Pass 2/2] Evaluating all {n_cfg} exit configs in ONE single tick pass...")
    eng = FullIndicatorSuite()
    e_idx = 0
    n_ent = len(entries)
    last_bid = last_ask = 0.0

    for fpath in TICK_FILES:
        if not os.path.exists(fpath):
            continue
        with open(fpath, "rb") as f:
            ticks = pickle.load(f)
        for tick in ticks:
            nt = extract_tick(tick)
            if nt is None:
                continue
            t_ts, bid, ask = nt
            last_bid, last_ask = bid, ask
            price = 0.5 * (bid + ask)
            eng.update(price)

            new_side = 0
            while e_idx < n_ent and entries[e_idx][0] <= t_ts:
                new_side = entries[e_idx][1]
                e_idx += 1

            abs_gs = abs(eng.gs_sum)
            gs960 = eng.gs960_sum
            ms2 = eng.ms_2000.cur
            ms1_map = {50: eng.ms_50.cur, 300: eng.ma300.cur, 800: eng.ms_800.cur, 1000: eng.ms_1000.cur}
            dma_map = {20: eng.ma_dir_20.cur, 50: eng.ma_dir_50.cur, 100: eng.ma_dir_100.cur, 150: eng.ma_dir_150.cur}
            cfar_b = eng.cfar_buy.triggered(price, 1)
            cfar_s = eng.cfar_sell.triggered(price, -1)

            for ci in range(n_cfg):
                tr = active[ci]
                if tr is None:
                    if new_side != 0:
                        active[ci] = [new_side, ask if new_side == 1 else bid, abs_gs, 0]
                    continue

                side, open_p, peak_gs, held = tr
                held += 1
                if abs_gs > peak_gs:
                    peak_gs = abs_gs
                tr[2] = peak_gs
                tr[3] = held

                gross = ((bid - open_p) if side == 1 else (open_p - ask)) * OZ
                if gross < 0 and -gross > max_fl[ci]:
                    max_fl[ci] = -gross

                mode, _, ms1_len, rel_gs, dma_len = configs[ci]
                close = False
                if mode == "1A":
                    m1 = ms1_map[ms1_len]
                    close = (m1 < ms2) if side == 1 else (m1 > ms2)
                elif mode == "1B":
                    if peak_gs >= rel_gs:
                        m1 = ms1_map[ms1_len]
                        close = (m1 < ms2) if side == 1 else (m1 > ms2)
                elif mode == "2B":
                    dm = dma_map[dma_len]
                    close = (cfar_b or price < dm) if side == 1 else (cfar_s or price > dm)
                elif mode == "2A":
                    if held > 100 and peak_gs >= rel_gs:
                        dm = dma_map[dma_len]
                        close = (cfar_b or price < dm) if side == 1 else (cfar_s or price > dm)
                elif mode == "3":
                    close = (gs960 <= 150.0) if side == 1 else (gs960 >= -150.0)

                if close:
                    closed[ci].append(gross)
                    active[ci] = None
        print(f"  done {os.path.basename(fpath)}")

    for ci in range(n_cfg):
        tr = active[ci]
        if tr is not None:
            side, open_p, _, _ = tr
            closed[ci].append(((last_bid - open_p) if side == 1 else (open_p - last_ask)) * OZ)

    for cost in COSTS:
        print("\n" + "#" * 88)
        print(f"  COMMISSION: ${cost:.2f} / TICKET")
        print("#" * 88)
        cur_mode = None
        for ci, (mode, label, _, _, _) in enumerate(configs):
            if mode != cur_mode:
                cur_mode = mode
                print(f"\n--- METHOD {mode} ---")
            r = summarize(closed[ci], cost, max_fl[ci])
            print(f"  {label:<25} | Net: {fmt_money(r['net']):<12} | PF: {r['pf']:<5.2f} | WR: {r['wr']:<5.1f}% | N: {r['trades']:<4} | W/L: {r['wins']}/{r['losses']:<4} | MaxFloatL: -${r['max_dd']:,.2f}")


if __name__ == "__main__":
    main()
