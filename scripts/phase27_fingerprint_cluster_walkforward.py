#!/usr/bin/env python3
"""
Phase 27: Multi-Scale Fingerprint Clustering & Walk-Forward Policy Engine
=========================================================================
Fast causal tick-level engine on /tmp/*.pkl (Sep-Dec 2026, 5.68M ticks).

Uses exact bid/ask fills (BUY enters at ask, exits at bid; SELL enters at bid, exits at ask).
Entry: Clean Crossover Inception (GS_1000 crosses ±1075 & |MA300 slope| > 0.10)
       + Dual Macro Alignment (MA300 > MA850 > MA2000 for BUY; reversed for SELL),
       cooldown=3,500 ticks.
Window: 6,000 ticks per trade.

- Extracts 14-D Fingerprint Vectors at entry (separating BUY and SELL).
- Online evaluation of 4 candidate policies + Safe Default per trade.
- Stage 1 (Sep 2026): K-Means (K=4 per side) cluster discovery & policy tagging.
- Stage 2 (Oct, Nov, Dec 2026): Strict out-of-sample Walk-Forward evaluation
  with monthly dynamic cluster library expansion (K=2 new clusters per side/month).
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

POLICIES = [
    ("Alpha Runner (TP=$140, Tr60%@$50, SL=$85)", 140.0, 85.0,  50.0, 0.60),
    ("Balanced Trend (TP=$85, SL=$90)",            85.0, 90.0, 999.0, 0.00),
    ("Quick Scalp (TP=$45, SL=$45)",               45.0, 45.0, 999.0, 0.00),
    ("Tight Protective (TP=$60, SL=$35)",          60.0, 35.0, 999.0, 0.00),
]
SAFE_DEFAULT = ("Safe Default (TP=$75, SL=$85)", 75.0, 85.0, 999.0, 0.00)
ALL_POLS = POLICIES + [SAFE_DEFAULT]
N_POL = len(ALL_POLS)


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
    b_m2000 = TickRingBuffer(120)
    b_m850 = TickRingBuffer(250)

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
        gross_pols = [pr[pi] if pr[pi] is not None else last_gpnl for pi in range(N_POL)]
        trades.append({
            "month": month_name,
            "direction": tr["dir"],
            "vector": tr["vec"],
            "mfe": tr["mfe"],
            "mae": tr["mae"],
            "pol_gross": gross_pols,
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

                # MAD of MA100 buffer around current m100 (computed only on entry tick)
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
                    "mfe": -1e9,
                    "mae": 1e9,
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
                if gpnl > tr["mfe"]:
                    tr["mfe"] = gpnl
                if gpnl < tr["mae"]:
                    tr["mae"] = gpnl

                pr = tr["pr"]
                pp = tr["pp"]
                for pi in range(N_POL):
                    if pr[pi] is None:
                        if gpnl > pp[pi]:
                            pp[pi] = gpnl
                        _, tp_v, sl_v, tr_act, tr_r = ALL_POLS[pi]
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


def cluster_trades(trades, n_clusters=4):
    if len(trades) < n_clusters:
        return []
    dim = len(trades[0]["vector"])
    scales = [1.0] * dim
    for d in range(dim):
        vals = [t["vector"][d] for t in trades]
        mv = sum(vals) / len(vals)
        var = sum((x - mv) ** 2 for x in vals) / len(vals)
        scales[d] = math.sqrt(var) if var > 1e-4 else 1.0

    by_gs = sorted(trades, key=lambda t: t["vector"][10])
    step = len(by_gs) // n_clusters
    centroids = [by_gs[min(c * step + step // 2, len(by_gs) - 1)]["vector"][:] for c in range(n_clusters)]

    assignments = [0] * len(trades)
    for _ in range(12):
        for i, tr in enumerate(trades):
            best_c = 0
            best_d = 1e9
            for ci, cv in enumerate(centroids):
                dv = vector_dist(tr["vector"], cv, scales)
                if dv < best_d:
                    best_d = dv
                    best_c = ci
            assignments[i] = best_c
        for ci in range(n_clusters):
            members = [trades[i]["vector"] for i, a in enumerate(assignments) if a == ci]
            if members:
                centroids[ci] = [sum(m[d] for m in members) / len(members) for d in range(dim)]

    clusters = []
    for ci in range(n_clusters):
        ct = [trades[i] for i, a in enumerate(assignments) if a == ci]
        if not ct:
            continue
        best_pi = 0
        best_tot = -1e18
        for pi in range(len(POLICIES)):
            tot = sum(t["pol_gross"][pi] for t in ct)
            if tot > best_tot:
                best_tot = tot
                best_pi = pi
        clusters.append({
            "id": ci,
            "centroid": centroids[ci],
            "scales": scales,
            "size": len(ct),
            "pol_idx": best_pi,
            "tag": POLICIES[best_pi][0],
            "mean_mfe": sum(t["mfe"] for t in ct) / len(ct),
            "mean_mae": sum(t["mae"] for t in ct) / len(ct),
        })
    return clusters


def fmt_curr(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def main():
    t0 = time.time()
    print("=" * 116)
    print("PHASE 27: MULTI-SCALE FINGERPRINT CLUSTERING & WALK-FORWARD POLICY ENGINE")
    print("Dataset: Sep-Dec 2026 (/tmp/sep_ticks.pkl .. /tmp/2026-12-ticks.pkl)")
    print(f"Entry:   Crossover Inception ±{GS_ENTRY_THR:.0f} + Dual Macro (MA300/MA850/MA2000), cooldown={COOLDOWN_TICKS}")
    print(f"Window:  {WINDOW_TICKS} ticks | Fills: Exact bid/ask | Lot: {LOT:.2f} | Costs: $0.50 & $5.00 / ticket")
    print("=" * 116)

    monthly_trades = {}
    total_ticks = 0
    for m, fp in MONTH_FILES:
        if not os.path.exists(fp):
            print(f"  missing {fp}")
            monthly_trades[m] = []
            continue
        nt, trs = extract_month(m, fp)
        total_ticks += nt
        monthly_trades[m] = trs
        print(f"  {m}: {nt:,} ticks | {len(trs)} Dual-Macro Inception trades")

    print(f"\nTotal ticks: {total_ticks:,} | Total trades: {sum(len(v) for v in monthly_trades.values())}")

    # Stage 1: Sep discovery
    print("\n" + "=" * 116)
    print("STAGE 1: FINGERPRINT CLUSTER DISCOVERY ON SEPTEMBER (TRAINING MONTH)")
    print("=" * 116)
    buy_clusters = cluster_trades([t for t in monthly_trades["Sep"] if t["direction"] == "BUY"], 4)
    sell_clusters = cluster_trades([t for t in monthly_trades["Sep"] if t["direction"] == "SELL"], 4)

    print(f"{'Side':<5} | {'Cluster':<7} | {'N':<4} | {'Mean MFE':<10} | {'Mean MAE':<11} | {'Optimal Policy Tag'}")
    print("-" * 116)
    for c in buy_clusters:
        print(f"{'BUY':<5} | C-{c['id']:<5} | {c['size']:<4} | ${c['mean_mfe']:<9.2f} | ${c['mean_mae']:<10.2f} | {c['tag']}")
    for c in sell_clusters:
        print(f"{'SELL':<5} | C-{c['id']:<5} | {c['size']:<4} | ${c['mean_mfe']:<9.2f} | ${c['mean_mae']:<10.2f} | {c['tag']}")

    # Stage 2: OOS Walk-Forward (Oct, Nov, Dec)
    print("\n" + "=" * 116)
    print("STAGE 2: WALK-FORWARD OUT-OF-SAMPLE EVALUATION (OCT, NOV, DEC)")
    print("=" * 116)
    print(f"{'Month (OOS)':<12} | {'N':<4} | {'Fit%':<6} | {'Net ($0.50)':<12} | {'PF':<5} | {'Net ($5.00)':<12} | {'PF':<5} | {'WR':<6}")
    print("-" * 116)

    active_buy = list(buy_clusters)
    active_sell = list(sell_clusters)
    oos_g = []

    for m in ("Oct", "Nov", "Dec"):
        tests = monthly_trades[m]
        if not tests:
            continue
        m_g = []
        fitted = 0
        for tr in tests:
            pool = active_buy if tr["direction"] == "BUY" else active_sell
            best_d = 1e9
            best_c = pool[0]
            for c in pool:
                d = vector_dist(tr["vector"], c["centroid"], c["scales"])
                if d < best_d:
                    best_d = d
                    best_c = c
            if best_d < 3.5:
                fitted += 1
                pi = best_c["pol_idx"]
            else:
                pi = len(POLICIES)  # SAFE_DEFAULT
            m_g.append(tr["pol_gross"][pi])

        oos_g.extend(m_g)
        n05 = [x - 0.50 for x in m_g]
        n50 = [x - 5.00 for x in m_g]
        gp05 = sum(x for x in n05 if x > 0)
        gn05 = abs(sum(x for x in n05 if x <= 0))
        pf05 = gp05 / gn05 if gn05 > 0 else 99.0
        gp50 = sum(x for x in n50 if x > 0)
        gn50 = abs(sum(x for x in n50 if x <= 0))
        pf50 = gp50 / gn50 if gn50 > 0 else 99.0
        wr = sum(1 for x in n05 if x > 0) / len(n05) * 100.0
        print(
            f"Month {m:<6} | {len(tests):<4} | {fitted/len(tests)*100:<5.1f}% | "
            f"{fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | {fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

        nb = [t for t in tests if t["direction"] == "BUY"]
        ns = [t for t in tests if t["direction"] == "SELL"]
        if len(nb) >= 4:
            active_buy.extend(cluster_trades(nb, 2))
        if len(ns) >= 4:
            active_sell.extend(cluster_trades(ns, 2))

    if oos_g:
        n05 = [x - 0.50 for x in oos_g]
        n50 = [x - 5.00 for x in oos_g]
        gp05 = sum(x for x in n05 if x > 0)
        gn05 = abs(sum(x for x in n05 if x <= 0))
        pf05 = gp05 / gn05 if gn05 > 0 else 99.0
        gp50 = sum(x for x in n50 if x > 0)
        gn50 = abs(sum(x for x in n50 if x <= 0))
        pf50 = gp50 / gn50 if gn50 > 0 else 99.0
        wr = sum(1 for x in n05 if x > 0) / len(n05) * 100.0
        print("-" * 116)
        print(
            f"{'TOTAL OOS':<12} | {len(oos_g):<4} | {'-':<6} | "
            f"{fmt_curr(sum(n05)):<12} | {pf05:<5.2f} | {fmt_curr(sum(n50)):<12} | {pf50:<5.2f} | {wr:<5.1f}%"
        )

    print(f"\nElapsed: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
