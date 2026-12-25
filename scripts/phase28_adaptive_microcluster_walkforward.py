#!/usr/bin/env python3
"""
Phase 28: Adaptive High-Resolution Micro-Clustering & Walk-Forward Refinement
==============================================================================
Fast causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10)
       + Dual Macro Alignment (MA300 > MA850 > MA2000 for BUY; reversed for SELL),
       cooldown=3,500 ticks.
Window: 6,000 ticks per trade.

- No arbitrary cluster count limit (leader-follower micro-clustering with radius=1.65).
- 14-D normalized microstructure fingerprint vector per trade.
- Evaluates 6 candidate exit policies online per trade.
- Stage 1 (Sep 2026): High-resolution micro-cluster discovery & policy tagging.
- Stage 2 (Oct, Nov, Dec 2026): Strict out-of-sample Walk-Forward evaluation,
  underperforming cluster refinement (using accumulated history), and novelty spawning.
- Reports at both $0.50 and $5.00 / ticket.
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
MATCH_RADIUS = 1.65

POLICIES = [
    ("Alpha Super-Runner",      160.0,  90.0,  55.0, 0.65),
    ("Extended Trend Rider",    120.0,  85.0,  45.0, 0.60),
    ("Balanced Standard",        85.0,  90.0, 999.0, 0.00),
    ("Solid Base Target",        75.0, 100.0, 999.0, 0.00),
    ("Quick Scalp Harvest",      45.0,  55.0, 999.0, 0.00),
    ("High-Volatility Defense",  65.0,  45.0, 999.0, 0.00),
]
DEFAULT_POL_IDX = 3  # Solid Base Target (TP=$75, SL=$100)
N_POL = len(POLICIES)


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

    b_m20 = TickRingBuffer(20)
    b_m100 = TickRingBuffer(30)
    b_m300 = TickRingBuffer(60)
    b_m850 = TickRingBuffer(250)
    b_m2000 = TickRingBuffer(120)

    b_g200 = TickRingBuffer(200)
    b_g500 = TickRingBuffer(500)
    b_g1000 = TickRingBuffer(1000)
    b_gs_hist = TickRingBuffer(20)
    gs200 = gs500 = gs1000 = 0.0
    c200 = c500 = c1000 = 0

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
            "pol_gross": [pr[pi] if pr[pi] is not None else last_gpnl for pi in range(N_POL)],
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

        b_m20.push(m20)
        b_m100.push(m100)
        b_m300.push(m300)
        b_m850.push(m850)
        b_m2000.push(m2000)

        raw_gs = (m850 - b_m850.get_at_lag(200)) * 100.0 if b_m850.size > 200 else 0.0

        gs200 += raw_gs
        if c200 < 200:
            c200 += 1
        else:
            gs200 -= b_g200.get_oldest()
        b_g200.push(raw_gs)

        gs500 += raw_gs
        if c500 < 500:
            c500 += 1
        else:
            gs500 -= b_g500.get_oldest()
        b_g500.push(raw_gs)

        gs1000 += raw_gs
        if c1000 < 1000:
            c1000 += 1
        else:
            gs1000 -= b_g1000.get_oldest()
        b_g1000.push(raw_gs)
        b_gs_hist.push(gs1000)

        if cooldown > 0:
            cooldown -= 1
        elif global_idx >= 2000:
            f_slope = (m300 - b_m300.get_at_lag(8)) * 100.0 if b_m300.size > 8 else 0.0
            is_buy = (prev_gs <= GS_ENTRY_THR and gs1000 > GS_ENTRY_THR and f_slope > SLOPE_ENTRY_THR and m300 > m850 and m850 > m2000)
            is_sell = (prev_gs >= -GS_ENTRY_THR and gs1000 < -GS_ENTRY_THR and f_slope < -SLOPE_ENTRY_THR and m300 < m850 and m850 < m2000)

            if is_buy or is_sell:
                sgn = 1.0 if is_buy else -1.0
                s_ma20 = (m20 - b_m20.get_at_lag(10)) * 10.0 if b_m20.size > 10 else 0.0
                s_ma100 = (m100 - b_m100.get_at_lag(20)) * 5.0 if b_m100.size > 20 else 0.0
                s_ma300 = (m300 - b_m300.get_at_lag(50)) * 2.0 if b_m300.size > 50 else 0.0
                s_ma2000 = (m2000 - b_m2000.get_at_lag(100)) if b_m2000.size > 100 else 0.0
                dgs = (gs1000 - b_gs_hist.get_at_lag(10)) / 10.0 if b_gs_hist.size > 10 else 0.0

                buf_d = ma100.buf.data
                sz = ma100.buf.size
                noise = (sum(abs(buf_d[k] - m100) for k in range(sz)) / sz) if sz > 0 else 0.0

                vec = [
                    sgn * (m20 - m50),
                    sgn * (m50 - m300),
                    sgn * (m300 - m850),
                    sgn * (m850 - m2000),
                    sgn * s_ma20,
                    sgn * s_ma100,
                    sgn * s_ma300,
                    sgn * s_ma2000,
                    sgn * gs200,
                    sgn * gs500,
                    sgn * gs1000,
                    math.log(abs(gs1000) + 1.0),
                    noise,
                    sgn * dgs,
                ]
                active.append({
                    "dir": "BUY" if is_buy else "SELL",
                    "side": 1 if is_buy else -1,
                    "open_p": ask if is_buy else bid,
                    "vec": vec,
                    "age": 0,
                    "last_gpnl": 0.0,
                    "pr": [None] * N_POL,
                    "pp": [0.0] * N_POL,
                })
                cooldown = COOLDOWN_TICKS

        prev_gs = gs1000

        if active:
            keep = []
            for tr in active:
                gpnl = ((bid - tr["open_p"]) if tr["side"] == 1 else (tr["open_p"] - ask)) * MULT
                tr["last_gpnl"] = gpnl

                pr = tr["pr"]
                pp = tr["pp"]
                for pi in range(N_POL):
                    if pr[pi] is None:
                        if gpnl > pp[pi]:
                            pp[pi] = gpnl
                        _, tp_v, sl_v, tr_act, tr_r = POLICIES[pi]
                        if gpnl >= tp_v:
                            pr[pi] = gpnl
                        else:
                            floor = -sl_v
                            if pp[pi] >= tr_act:
                                tf = pp[pi] * tr_r
                                if tf > floor:
                                    floor = tf
                            if gpnl <= floor:
                                pr[pi] = gpnl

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


def vector_dist(v1, v2, scales):
    s = 0.0
    for a, b, sc in zip(v1, v2, scales):
        d = (a - b) / sc
        s += d * d
    return math.sqrt(s)


def best_policy_idx(trade_list):
    if not trade_list:
        return DEFAULT_POL_IDX
    best_pi = DEFAULT_POL_IDX
    best_net = -1e18
    for pi in range(N_POL):
        net = sum(t["pol_gross"][pi] - 0.50 for t in trade_list)
        if net > best_net:
            best_net = net
            best_pi = pi
    return best_pi


class MicroClusterEngine:
    def __init__(self, match_radius=MATCH_RADIUS):
        self.match_radius = match_radius
        self.clusters = []
        self.scales = None

    def init_scales(self, vecs):
        dim = len(vecs[0])
        self.scales = [1.0] * dim
        for d in range(dim):
            vals = [v[d] for v in vecs]
            mv = sum(vals) / len(vals)
            var = sum((x - mv) ** 2 for x in vals) / len(vals)
            self.scales[d] = math.sqrt(var) if var > 1e-4 else 1.0

    def fit_month_1(self, trades):
        self.init_scales([t["vector"] for t in trades])
        for tr in trades:
            v = tr["vector"]
            d_dir = tr["direction"]
            best_c = None
            best_d = 1e9
            for c in self.clusters:
                if c["direction"] != d_dir:
                    continue
                dv = vector_dist(v, c["centroid"], self.scales)
                if dv < best_d:
                    best_d = dv
                    best_c = c
            if best_c is not None and best_d <= self.match_radius:
                best_c["members"].append(tr)
                n = len(best_c["members"])
                best_c["centroid"] = [(best_c["centroid"][k] * (n - 1) + v[k]) / n for k in range(len(v))]
            else:
                self.clusters.append({
                    "id": len(self.clusters) + 1,
                    "direction": d_dir,
                    "centroid": v[:],
                    "members": [tr],
                    "pol_idx": DEFAULT_POL_IDX,
                })
        for c in self.clusters:
            c["pol_idx"] = best_policy_idx(c["members"])

    def process_month(self, month_name, trades):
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
                dv = vector_dist(v, c["centroid"], self.scales)
                if dv < best_d:
                    best_d = dv
                    best_c = c
            if best_c is not None and best_d <= self.match_radius:
                pi = best_c["pol_idx"]
                g = tr["pol_gross"][pi]
                fitted += 1
                c_res[best_c["id"]].append(g)
                best_c["members"].append(tr)
            else:
                g = tr["pol_gross"][DEFAULT_POL_IDX]
                novel.append(tr)
            gross_list.append(g)

        refined = 0
        for c in self.clusters:
            r = c_res[c["id"]]
            if len(r) >= 2 and sum(r) < 0.0:
                c["pol_idx"] = best_policy_idx(c["members"])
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
                dv = vector_dist(v, c["centroid"], self.scales)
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
                    "pol_idx": best_policy_idx([tr]),
                })
                spawned += 1

        return fitted, len(novel), spawned, refined, gross_list


def fmt_curr(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def main():
    t0 = time.time()
    print("=" * 124)
    print("PHASE 28: ADAPTIVE HIGH-RESOLUTION MICRO-CLUSTERING & WALK-FORWARD REFINEMENT")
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

    engine = MicroClusterEngine(MATCH_RADIUS)
    engine.fit_month_1(monthly_trades["Sep"])
    print(f"\nStage 1 (Sep): Formed {len(engine.clusters)} micro-clusters (radius={MATCH_RADIUS}).")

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
        fitted, n_novel, spawned, refined, g = engine.process_month(m, trs)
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
            f"        | {fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | {fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
