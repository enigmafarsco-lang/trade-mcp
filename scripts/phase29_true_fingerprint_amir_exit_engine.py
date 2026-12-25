#!/usr/bin/env python3
"""
Phase 29: Dense 4-D Fingerprint Clustering & Amir-Style Dynamic Exit Alignment
===============================================================================
Fast causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10)
       + Dual Macro Alignment (MA300 > MA850 > MA2000 for BUY; reversed for SELL),
       cooldown=3,500 ticks.
Window: 6,000 ticks per trade.

- 4-D Dense Microstructural Fingerprint at entry:
    1. Momentum Inception Power (|GS_1000| / 1000)
    2. Macro Trend Slope (|Slope MA300|)
    3. Price Stretch Distance (signed mid - MA300)
    4. Regime Noise Level (MAD of MA100 buffer)
- 4 Amir-style Dynamic Exit Tags evaluated online per trade:
    * Tag A: Momentum Climax Harvest (dGS < -2.0 after Peak >= $50, SL=$90)
    * Tag B: Dynamic MA20/MA50 Trend Rider (Cross Death after Peak >= $35, SL=$85)
    * Tag C: Stretch Scalp Harvest (TP=$65, SL=$70)
    * Tag D: Extended Runner Trailing (Tr70% after $60, Hard TP=$140, SL=$85)
- Walk-Forward (Sep discovery -> Oct, Nov, Dec OOS + refinement + novelty spawning)
  at both $0.50 and $5.00 / ticket.
"""

import math
import os
import pickle
import sys
import time

MONTH_FILES = [
    ("Sep", "/tmp/sep_ticks.pkl"),
    ("Oct", "/tmp/2026-10-ticks.pkl"),
    ("Nov", "/tmp/2026-11-ticks.pkl"),
    ("Dec", "/tmp/2026-12-ticks.pkl"),
]

GS_ENTRY_THR = 1075.0
SLOPE_ENTRY_THR = 0.10
COOLDOWN_TICKS = 3500
WINDOW_TICKS = 6000
LOT = 0.10
MULT = LOT * 100.0
MATCH_RADIUS = 1.85

TAGS = [
    "Tag A: Climax Harvest (dGS<-2 @+$50, SL=$90)",
    "Tag B: MA20/MA50 Rider (@+$35, SL=$85)",
    "Tag C: Stretch Scalp (TP=$65, SL=$70)",
    "Tag D: Extended Trail (Tr70%@60, TP=$140, SL=$85)",
]
DEFAULT_TAG = 1  # Tag B
N_TAGS = len(TAGS)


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


def extract_month(month_name, fpath):
    with open(fpath, "rb") as f:
        ticks = pickle.load(f)
    n_ticks = len(ticks)

    ma20 = RunningMA(20)
    ma50 = RunningMA(50)
    ma100 = RunningMA(100)
    ma300 = RunningMA(300)
    ma850 = RunningMA(850)
    ma2000 = RunningMA(2000)

    b_m300 = TickRingBuffer(20)
    b_m850 = TickRingBuffer(250)
    b_raw_gs = TickRingBuffer(1000)
    b_gs_hist = TickRingBuffer(20)
    gs1000 = 0.0
    gs_cnt = 0

    prev_gs = 0.0
    cooldown = 0
    global_idx = 0
    active = []
    trades = []

    def finalize_trade(tr, last_gpnl):
        pr = tr["pr"]
        trades.append({
            "month": month_name,
            "direction": tr["dir"],
            "vector": tr["vec"],
            "tag_gross": [pr[ti] if pr[ti] is not None else last_gpnl for ti in range(N_TAGS)],
        })

    for row in ticks:
        bid = row.bid
        ask = row.ask
        mid = (bid + ask) * 0.5

        m20 = ma20.update(mid)
        m50 = ma50.update(mid)
        m100 = ma100.update(mid)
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
        b_gs_hist.push(gs1000)

        if cooldown > 0:
            cooldown -= 1
        elif global_idx >= 2000:
            slope = (m300 - b_m300.get_at_lag(8)) * 100.0 if b_m300.size > 8 else 0.0
            is_buy = (prev_gs <= GS_ENTRY_THR and gs1000 > GS_ENTRY_THR and slope > SLOPE_ENTRY_THR and m300 > m850 and m850 > m2000)
            is_sell = (prev_gs >= -GS_ENTRY_THR and gs1000 < -GS_ENTRY_THR and slope < -SLOPE_ENTRY_THR and m300 < m850 and m850 < m2000)

            if is_buy or is_sell:
                stretch = (mid - m300) if is_buy else (m300 - mid)
                buf_d = ma100.buf.data
                sz = ma100.buf.size
                noise = (sum(abs(buf_d[k] - m100) for k in range(sz)) / sz) if sz > 0 else 0.0

                vec = [abs(gs1000) / 1000.0, abs(slope), stretch, noise]
                active.append({
                    "dir": "BUY" if is_buy else "SELL",
                    "side": 1 if is_buy else -1,
                    "open_p": ask if is_buy else bid,
                    "vec": vec,
                    "age": 0,
                    "last_gpnl": 0.0,
                    "pr": [None] * N_TAGS,
                    "pp": [0.0] * N_TAGS,
                })
                cooldown = COOLDOWN_TICKS

        prev_gs = gs1000

        if active:
            dgs_raw = (gs1000 - b_gs_hist.get_at_lag(10)) / 10.0 if b_gs_hist.size > 10 else 0.0
            dc_buy = (m20 < m50)
            dc_sell = (m20 > m50)

            keep = []
            for tr in active:
                side = tr["side"]
                gpnl = ((bid - tr["open_p"]) if side == 1 else (tr["open_p"] - ask)) * MULT
                tr["last_gpnl"] = gpnl
                dgs_dir = dgs_raw if side == 1 else -dgs_raw
                ma_dc = dc_buy if side == 1 else dc_sell

                pr = tr["pr"]
                pp = tr["pp"]
                for ti in range(N_TAGS):
                    if pr[ti] is None:
                        if gpnl > pp[ti]:
                            pp[ti] = gpnl
                        if ti == 0:  # Climax Harvest
                            if gpnl <= -90.0 or (pp[0] >= 50.0 and dgs_dir <= -2.0):
                                pr[0] = gpnl
                        elif ti == 1:  # MA20/MA50 Rider
                            if gpnl <= -85.0 or (pp[1] >= 35.0 and ma_dc):
                                pr[1] = gpnl
                        elif ti == 2:  # Stretch Scalp
                            if gpnl <= -70.0 or gpnl >= 65.0:
                                pr[2] = gpnl
                        elif ti == 3:  # Extended Trail
                            if gpnl <= -85.0 or gpnl >= 140.0 or (pp[3] >= 60.0 and gpnl <= pp[3] * 0.70):
                                pr[3] = gpnl

                tr["age"] += 1
                if tr["age"] >= WINDOW_TICKS:
                    finalize_trade(tr, gpnl)
                else:
                    keep.append(tr)
            active = keep

        global_idx += 1

    for tr in active:
        finalize_trade(tr, tr["last_gpnl"])
    return n_ticks, trades


def vdist(v1, v2, scales):
    s = 0.0
    for a, b, sc in zip(v1, v2, scales):
        d = (a - b) / sc
        s += d * d
    return math.sqrt(s)


def best_tag_idx(trade_list):
    if not trade_list:
        return DEFAULT_TAG
    best_ti = DEFAULT_TAG
    best_net = -1e18
    for ti in range(N_TAGS):
        net = sum(t["tag_gross"][ti] - 0.50 for t in trade_list)
        if net > best_net:
            best_net = net
            best_ti = ti
    return best_ti


class DynamicAmirClusterEngine:
    def __init__(self, match_radius=MATCH_RADIUS):
        self.match_radius = match_radius
        self.clusters = []
        self.scales = [1.0, 1.0, 1.0, 1.0]

    def fit_month_1(self, trades):
        for d in range(4):
            vals = [t["vector"][d] for t in trades]
            mv = sum(vals) / len(vals)
            var = sum((x - mv) ** 2 for x in vals) / len(vals)
            self.scales[d] = math.sqrt(var) if var > 1e-4 else 1.0

        for tr in trades:
            v = tr["vector"]
            d_dir = tr["direction"]
            best_c = None
            best_d = 1e9
            for c in self.clusters:
                if c["direction"] != d_dir:
                    continue
                dv = vdist(v, c["centroid"], self.scales)
                if dv < best_d:
                    best_d = dv
                    best_c = c
            if best_c is not None and best_d <= self.match_radius:
                best_c["members"].append(tr)
                n = len(best_c["members"])
                best_c["centroid"] = [(best_c["centroid"][k] * (n - 1) + v[k]) / n for k in range(4)]
            else:
                self.clusters.append({
                    "id": len(self.clusters) + 1,
                    "direction": d_dir,
                    "centroid": v[:],
                    "members": [tr],
                    "tag_idx": DEFAULT_TAG,
                })
        for c in self.clusters:
            c["tag_idx"] = best_tag_idx(c["members"])

    def process_month(self, trades):
        fitted = 0
        novel = []
        gross_list = []
        c_res = {c["id"]: [] for c in self.clusters}

        for tr in trades:
            v = tr["vector"]
            d_dir = tr["direction"]
            best_c = None
            best_d = 1e9
            for c in self.clusters:
                if c["direction"] != d_dir:
                    continue
                dv = vdist(v, c["centroid"], self.scales)
                if dv < best_d:
                    best_d = dv
                    best_c = c
            if best_c is not None and best_d <= self.match_radius:
                g = tr["tag_gross"][best_c["tag_idx"]]
                fitted += 1
                c_res[best_c["id"]].append(g)
                best_c["members"].append(tr)
            else:
                g = tr["tag_gross"][DEFAULT_TAG]
                novel.append(tr)
            gross_list.append(g)

        refined = 0
        for c in self.clusters:
            r = c_res[c["id"]]
            if len(r) >= 2 and sum(r) < 0.0:
                c["tag_idx"] = best_tag_idx(c["members"])
                refined += 1

        spawned = 0
        for tr in novel:
            v = tr["vector"]
            d_dir = tr["direction"]
            best_c = None
            best_d = 1e9
            for c in self.clusters:
                if c["direction"] != d_dir:
                    continue
                dv = vdist(v, c["centroid"], self.scales)
                if dv < best_d:
                    best_d = dv
                    best_c = c
            if best_c is not None and best_d <= self.match_radius:
                best_c["members"].append(tr)
            else:
                self.clusters.append({
                    "id": len(self.clusters) + 1,
                    "direction": d_dir,
                    "centroid": v[:],
                    "members": [tr],
                    "tag_idx": best_tag_idx([tr]),
                })
                spawned += 1

        return fitted, len(novel), spawned, refined, gross_list


def fmt_curr(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def main():
    t0 = time.time()
    print("=" * 124)
    print("PHASE 29: DENSE 4-D FINGERPRINT CLUSTERING & AMIR-STYLE DYNAMIC EXIT ALIGNMENT")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Crossover Inception ±{GS_ENTRY_THR:.0f} + Dual Macro (MA300/MA850/MA2000), cooldown={COOLDOWN_TICKS}")
    print(f"Radius:  {MATCH_RADIUS} | Window: {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Lot: {LOT:.2f} | Costs: $0.50 & $5.00")
    print("=" * 124)

    monthly_trades = {}
    total_ticks = 0
    for m, fp in MONTH_FILES:
        if not os.path.exists(fp):
            monthly_trades[m] = []
            continue
        nt, trs = extract_month(m, fp)
        total_ticks += nt
        monthly_trades[m] = trs
        print(f"  {m}: {nt:,} ticks | {len(trs)} Dual-Macro Inception trades")

    print(f"\nTotal ticks: {total_ticks:,} | Total trades: {sum(len(v) for v in monthly_trades.values())}")

    engine = DynamicAmirClusterEngine(MATCH_RADIUS)
    engine.fit_month_1(monthly_trades["Sep"])
    print(f"\nStage 1 (Sep): Formed {len(engine.clusters)} dense regime clusters (radius={MATCH_RADIUS}).")
    for c in engine.clusters[:12]:
        print(f"  {c['direction']:<4} | Regime-{c['id']:<3} | N={len(c['members']):<3} | {TAGS[c['tag_idx']]}")

    print("\n" + "=" * 124)
    print("STAGE 2: WALK-FORWARD OOS EVALUATION + REFINEMENT + NOVELTY SPAWNING")
    print("=" * 124)
    print(f"{'Month':<6} | {'N':<4} | {'Fit':<4} | {'Fit%':<6} | {'Novel':<5} | {'NewC':<5} | {'Refined':<7} | {'Net($0.50)':<12} | {'PF':<5} | {'Net($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 124)

    oos_g = []
    for m in ("Oct", "Nov", "Dec"):
        trs = monthly_trades[m]
        if not trs:
            continue
        fitted, n_novel, spawned, refined, g = engine.process_month(trs)
        oos_g.extend(g)
        n05 = [x - 0.50 for x in g]
        n50 = [x - 5.00 for x in g]
        pf05 = sum(x for x in n05 if x > 0) / max(1e-9, abs(sum(x for x in n05 if x <= 0)))
        pf50 = sum(x for x in n50 if x > 0) / max(1e-9, abs(sum(x for x in n50 if x <= 0)))
        wr = sum(1 for x in n05 if x > 0) / len(n05) * 100.0
        print(
            f"{m:<6} | {len(trs):<4} | {fitted:<4} | {fitted/len(trs)*100:<5.1f}% | {n_novel:<5} | "
            f"+{spawned:<4} | {refined:<7} | {fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | {fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    if oos_g:
        n05 = [x - 0.50 for x in oos_g]
        n50 = [x - 5.00 for x in oos_g]
        pf05 = sum(x for x in n05 if x > 0) / max(1e-9, abs(sum(x for x in n05 if x <= 0)))
        pf50 = sum(x for x in n50 if x > 0) / max(1e-9, abs(sum(x for x in n50 if x <= 0)))
        wr = sum(1 for x in n05 if x > 0) / len(n05) * 100.0
        print("-" * 124)
        print(
            f"TOTAL OOS (N={len(oos_g)}, Final Clusters={len(engine.clusters)})"
            f"         | {fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | {fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
