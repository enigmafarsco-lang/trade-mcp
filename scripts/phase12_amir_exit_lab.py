#!/usr/bin/env python3
"""
Phase 12: Amir Exit Condition Lab (Pure Python stdlib, 100% Causal)
- Uses confirmed Amir entries (MA300/lb8, GS>=1075, max_wait=10000) with DST offsets:
    Sep/Oct = -3h (-10800s), Nov/Dec = -2h (-7200s)
- Part 1: Profile 1000-tick cumulative gradient GS from open -> mid -> close
- Method 1: Dual MA crossover exit (ms1 in {50,300,800,1000}, ms2=2000)
    - 1A: raw crossover exit
    - 1B: crossover exit only after GS crosses relative threshold (GS_mid or zero-cross)
- Method 2: Causal CFAR exit split by side (SELL: win=200, guard=80, mult=1.0; BUY: win=100, guard=0, mult=0.1)
    - MA windows in {20, 50, 100, 150}
    - 2A: raw CFAR exit
    - 2B: CFAR exit only after GS crosses relative threshold
"""
from __future__ import annotations

import bisect
import csv
import os
import pickle
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

MONTHS: List[Tuple[str, str, float]] = [
    ("2026.09", "/tmp/sep_ticks.pkl", -10800.0),
    ("2026.10", "/tmp/2026-10-ticks.pkl", -10800.0),
    ("2026.11", "/tmp/2026-11-ticks.pkl", -7200.0),
    ("2026.12", "/tmp/2026-12-ticks.pkl", -7200.0),
]


def _make_ma(pref: List[float], n: int, w: int) -> List[float]:
    arr = [0.0] * n
    for i in range(w - 1, n):
        arr[i] = (pref[i + 1] - pref[i + 1 - w]) / w
    return arr


def _make_gs(ma_arr: List[float], n: int, ma_p: int, lb: int, avg_n: int, sum_p: int) -> List[float]:
    d1 = [0.0] * n
    for i in range(ma_p - 1 + lb, n):
        d1[i] = (ma_arr[i] - ma_arr[i - lb]) * 100.0
    dpref = [0.0] * (n + 1)
    for i, v in enumerate(d1):
        dpref[i + 1] = dpref[i] + v
    ok_from = ma_p - 1 + lb + avg_n - 1
    ga = [0.0] * n
    for i in range(ok_from, n):
        ga[i] = (dpref[i + 1] - dpref[i + 1 - avg_n]) / avg_n
    gpref = [0.0] * (n + 1)
    for i, v in enumerate(ga):
        gpref[i + 1] = gpref[i] + v
    gs = [0.0] * n
    for i in range(ok_from + sum_p - 1, n):
        gs[i] = gpref[i + 1] - gpref[i + 1 - sum_p]
    return gs


def _load_amir(csv_path: str) -> List[Tuple[str, float, float, int, float]]:
    out = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for r in csv.reader(f):
            if len(r) < 13:
                continue
            if r[2].strip().upper() != "XAUUSD":
                continue
            typ = r[3].strip().lower()
            if typ not in ("buy", "sell"):
                continue
            try:
                t0 = datetime.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                t1 = datetime.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                lot = float(r[4].strip())
                mkey = r[0].strip()[:7]
            except Exception:
                continue
            out.append((mkey, t0, t1, 1 if typ == "buy" else -1, lot))
    return out


def _eval_exits(trades: List[Tuple[float, float, int, float, int, int]], bid: List[float], ask: List[float], cost_per_lot: float = 5.0) -> Dict[str, float]:
    w = l = net = 0.0
    nw = 0
    for _, _, d, lot, i_in, i_out in trades:
        p_in = ask[i_in] if d == 1 else bid[i_in]
        p_out = bid[i_out] if d == 1 else ask[i_out]
        pnl = d * (p_out - p_in) * (lot / 0.01) - cost_per_lot * lot
        net += pnl
        if pnl > 0:
            w += pnl
            nw += 1
        elif pnl < 0:
            l += -pnl
    pf = w / l if l > 0 else 99.0
    wr = nw * 100.0 / len(trades) if trades else 0.0
    return {"n": len(trades), "net": net, "pf": pf, "wr": wr}


def _pct(arr: List[float], p: float) -> float:
    if not arr:
        return 0.0
    k = min(len(arr) - 1, max(0, int(len(arr) * p)))
    return arr[k]


def main() -> None:
    amir_all = _load_amir("ReportHistory-amir.csv")
    gs_open_vals: List[float] = []
    gs_mid_vals: List[float] = []
    gs_close_vals: List[float] = []
    gs_max_vals: List[float] = []
    gs_min_vals: List[float] = []
    gs_rel_mid: List[float] = []
    gs_rel_close: List[float] = []

    # Aggregators for Method 1 & Method 2 across all 4 months
    m1_res: Dict[str, List[float]] = {}
    m2_res: Dict[str, List[float]] = {}
    base_tot = [0, 0.0, 0.0, 0]  # n, w, l, nw

    def add_stat(store: Dict[str, List[float]], key: str, trades: List[Tuple[float, float, int, float, int, int]], bid: List[float], ask: List[float], cost: float = 5.0) -> None:
        if key not in store:
            store[key] = [0, 0.0, 0.0, 0]
        st = store[key]
        for _, _, d, lot, i_in, i_out in trades:
            p_in = ask[i_in] if d == 1 else bid[i_in]
            p_out = bid[i_out] if d == 1 else ask[i_out]
            pnl = d * (p_out - p_in) * (lot / 0.01) - cost * lot
            st[0] += 1
            if pnl > 0:
                st[1] += pnl
                st[3] += 1
            elif pnl < 0:
                st[2] += -pnl

    # Use 2026.11 (highest trade count, 407 confirmed) for detailed GS trajectory table
    # and aggregate ALL 4 months for exit methods
    for mkey, pkl_path, offset in MONTHS:
        if not os.path.exists(pkl_path):
            continue
        with open(pkl_path, "rb") as f:
            part = pickle.load(f)
        rows = sorted(((float(r.ts), float(r.bid), float(r.ask)) for r in part), key=lambda r: r[0])
        del part
        n = len(rows)
        ts = [r[0] for r in rows]
        bid = [r[1] for r in rows]
        ask = [r[2] for r in rows]
        pref = [0.0] * (n + 1)
        for i, r in enumerate(rows):
            pref[i + 1] = pref[i] + 0.5 * (r[1] + r[2])

        ma1 = _make_ma(pref, n, 850)
        gs = _make_gs(ma1, n, 850, 200, 16, 1000)
        ma2 = _make_ma(pref, n, 300)

        # Build confirmed Amir entries for this month
        confirmed: List[Tuple[float, float, int, float, int, int]] = []
        for mk, t0, t1, d, lot in amir_all:
            if mk != mkey:
                continue
            i0 = bisect.bisect_left(ts, t0 + offset)
            i1 = bisect.bisect_left(ts, t1 + offset)
            if i0 >= n - 200 or i1 <= i0 or i1 >= n:
                continue
            # Require confirmation: GS*d >= 1075 and ma2_slope*d > 0 within 10,000 ticks
            end_w = min(i0 + 10000, i1, n - 1)
            hit = -1
            for k in range(max(i0, 2100), end_w):
                if d * gs[k] >= 1075.0 and d * (ma2[k] - ma2[k - 8]) > 0.0:
                    hit = k
                    break
            if hit >= 0:
                confirmed.append((t0, t1, d, lot, hit, i1))

        # Accumulate baseline (Amir real close)
        for _, _, d, lot, i_in, i_out in confirmed:
            p_in = ask[i_in] if d == 1 else bid[i_in]
            p_out = bid[i_out] if d == 1 else ask[i_out]
            pnl = d * (p_out - p_in) * (lot / 0.01) - 5.0 * lot
            base_tot[0] += 1
            if pnl > 0:
                base_tot[1] += pnl
                base_tot[3] += 1
            elif pnl < 0:
                base_tot[2] += -pnl

        # Part 1: GS trajectory profile (sign-aligned by trade dir)
        for _, _, d, lot, i_in, i_out in confirmed:
            i_mid = (i_in + i_out) // 2
            g0 = d * gs[i_in]
            gm = d * gs[i_mid]
            gc = d * gs[i_out]
            # sample up to 50 points for min/max
            step = max(1, (i_out - i_in) // 50)
            vals = [d * gs[k] for k in range(i_in, i_out + 1, step)]
            gs_open_vals.append(g0)
            gs_mid_vals.append(gm)
            gs_close_vals.append(gc)
            gs_max_vals.append(max(vals))
            gs_min_vals.append(min(vals))
            if abs(g0) > 1e-6:
                gs_rel_mid.append(gm / abs(g0))
                gs_rel_close.append(gc / abs(g0))

        # Method 1: Dual MA crossover exit (ms1 in {50,300,800,1000}, ms2=2000)
        ms2 = _make_ma(pref, n, 2000)
        for w1 in (50, 300, 800, 1000):
            ms1 = _make_ma(pref, n, w1)
            tr_a = []
            tr_b = []
            for t0, t1, d, lot, i_in, i_amir_out in confirmed:
                # max search window: 2x Amir hold or 30,000 ticks after entry
                lim = min(n - 1, i_in + 30000)
                ex_a = i_amir_out
                ex_b = i_amir_out
                g0 = max(abs(gs[i_in]), 1075.0)
                passed_rel = False
                for k in range(i_in + 1, lim):
                    diff_prev = d * (ms1[k - 1] - ms2[k - 1])
                    diff_cur = d * (ms1[k] - ms2[k])
                    if not passed_rel and (d * gs[k]) <= 0.5 * g0:
                        passed_rel = True
                    if ex_a == i_amir_out and diff_prev >= 0.0 and diff_cur < 0.0:
                        ex_a = k
                    if ex_b == i_amir_out and passed_rel and diff_prev >= 0.0 and diff_cur < 0.0:
                        ex_b = k
                    if ex_a != i_amir_out and ex_b != i_amir_out:
                        break
                tr_a.append((t0, t1, d, lot, i_in, ex_a))
                tr_b.append((t0, t1, d, lot, i_in, ex_b))
            add_stat(m1_res, f"M1A_ms{w1}_2000", tr_a, bid, ask)
            add_stat(m1_res, f"M1B_ms{w1}_2000_GS50%", tr_b, bid, ask)

        # Method 2: Causal CFAR exit split by side (BUY: win=100, guard=0, mult=0.1; SELL: win=200, guard=80, mult=1.0)
        for mw in (20, 50, 100, 150):
            ma_w = _make_ma(pref, n, mw)
            # signal = |mid - ma_w| prefix sum for O(1) causal CFAR background
            sig = [0.0] * n
            for i in range(mw, n):
                sig[i] = abs(0.5 * (bid[i] + ask[i]) - ma_w[i])
            spref = [0.0] * (n + 1)
            for i, v in enumerate(sig):
                spref[i + 1] = spref[i] + v

            tr_a = []
            tr_b = []
            for t0, t1, d, lot, i_in, i_amir_out in confirmed:
                if d == 1:
                    cwin, cguard, cmult = 100, 0, 0.1
                else:
                    cwin, cguard, cmult = 200, 80, 1.0
                lim = min(n - 1, i_in + 30000)
                ex_a = i_amir_out
                ex_b = i_amir_out
                g0 = max(abs(gs[i_in]), 1075.0)
                passed_rel = False
                for k in range(max(i_in + 1, cwin + cguard + 1), lim):
                    if not passed_rel and (d * gs[k]) <= 0.5 * g0:
                        passed_rel = True
                    # Causal lagging background window
                    hi = k - cguard
                    lo = hi - cwin
                    bg = (spref[hi] - spref[lo]) / cwin
                    # Exit only when signal spikes against trade direction
                    adverse = (d * (0.5 * (bid[k] + ask[k]) - ma_w[k])) < 0.0
                    if adverse and sig[k] > cmult * bg:
                        if ex_a == i_amir_out:
                            ex_a = k
                        if ex_b == i_amir_out and passed_rel:
                            ex_b = k
                    if ex_a != i_amir_out and ex_b != i_amir_out:
                        break
                tr_a.append((t0, t1, d, lot, i_in, ex_a))
                tr_b.append((t0, t1, d, lot, i_in, ex_b))
            add_stat(m2_res, f"M2A_CFAR_ma{mw}", tr_a, bid, ask)
            add_stat(m2_res, f"M2B_CFAR_ma{mw}_GS50%", tr_b, bid, ask)

    # Print Part 1: GS trajectory table
    print("=" * 78)
    print(f"PART 1: GS (1000-tick cumulative, sign-aligned by dir) | N = {len(gs_open_vals)} confirmed trades")
    print("=" * 78)
    for label, arr in [
        ("GS_open  ", gs_open_vals),
        ("GS_mid   ", gs_mid_vals),
        ("GS_close ", gs_close_vals),
        ("GS_max   ", gs_max_vals),
        ("GS_min   ", gs_min_vals),
    ]:
        s = sorted(arr)
        print(
            f"  {label}: p10={_pct(s,0.10):>8.1f} | p25={_pct(s,0.25):>8.1f} | "
            f"med={_pct(s,0.50):>8.1f} | p75={_pct(s,0.75):>8.1f} | p90={_pct(s,0.90):>8.1f}"
        )
    s_rm = sorted(gs_rel_mid)
    s_rc = sorted(gs_rel_close)
    print(f"  GS_mid / |GS_open|  : p25={_pct(s_rm,0.25):>5.2f} | med={_pct(s_rm,0.50):>5.2f} | p75={_pct(s_rm,0.75):>5.2f}")
    print(f"  GS_close / |GS_open|: p25={_pct(s_rc,0.25):>5.2f} | med={_pct(s_rc,0.50):>5.2f} | p75={_pct(s_rc,0.75):>5.2f}")

    def fmt(name: str, st: List[float]) -> None:
        n_t, w, l, nw = st
        net = w - l
        pf = w / l if l > 0 else 99.0
        wr = nw * 100.0 / n_t if n_t else 0.0
        print(f"  {name:<24} | N={int(n_t):>4} | Net=${net:>10,.2f} | PF={pf:>5.2f} | WR={wr:>5.1f}%")

    print("\n" + "=" * 78)
    print("BASELINE (Confirmed Amir entries + Amir real close, $5/lot)")
    print("=" * 78)
    fmt("BASE_AMIR_CLOSE", base_tot)

    print("\n" + "=" * 78)
    print("METHOD 1: Dual MA Crossover (ms1 in {50,300,800,1000}, ms2=2000) | $5/lot")
    print("=" * 78)
    for k in sorted(m1_res.keys()):
        fmt(k, m1_res[k])

    print("\n" + "=" * 78)
    print("METHOD 2: Split CFAR Exit (SELL:200/80/1.0, BUY:100/0/0.1) | $5/lot")
    print("=" * 78)
    for k in sorted(m2_res.keys()):
        fmt(k, m2_res[k])


if __name__ == "__main__":
    main()
