#!/usr/bin/env python3
"""
Phase 12: Momentum-Peak & GS Exhaustion Exit Lab (Pure Python stdlib)
Tests 4 causal exit models on confirmed Amir entries (MA300/lb8, GS>=1075, max_wait=10000):
  Model 1: GS Target Threshold (25k..75k)
  Model 2: Peak GS Trailing Drop (peak_start x drop_pct)
  Model 3: Milestone GS + Tight Price Trailing (milestone x trail_dist$)
  Model 4: Hybrid Target TP ($) + GS Cap
"""
from __future__ import annotations

import bisect
import csv
import itertools
import os
import pickle
from datetime import datetime, timezone
from typing import Dict, List, Tuple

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
            if len(r) < 13 or r[2].strip().upper() != "XAUUSD":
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


def _add(store: Dict[str, List[float]], key: str, pnl: float) -> None:
    if key not in store:
        store[key] = [0.0, 0.0, 0.0, 0.0]  # n, win_sum, loss_sum, win_cnt
    st = store[key]
    st[0] += 1.0
    if pnl > 0:
        st[1] += pnl
        st[3] += 1.0
    elif pnl < 0:
        st[2] += -pnl


def main() -> None:
    amir_all = _load_amir("ReportHistory-amir.csv")
    cost_per_lot = 5.0
    base_st = [0.0, 0.0, 0.0, 0.0]

    m1_st: Dict[str, List[float]] = {}
    m2_st: Dict[str, List[float]] = {}
    m3_st: Dict[str, List[float]] = {}
    m4_st: Dict[str, List[float]] = {}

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

        confirmed: List[Tuple[int, int, int, float, float]] = []
        for mk, t0, t1, d, lot in amir_all:
            if mk != mkey:
                continue
            i0 = bisect.bisect_left(ts, t0 + offset)
            i1 = bisect.bisect_left(ts, t1 + offset)
            if i0 >= n - 200 or i1 <= i0 or i1 >= n:
                continue
            end_w = min(i0 + 10000, i1, n - 1)
            hit = -1
            for k in range(max(i0, 2100), end_w):
                if d * gs[k] >= 1075.0 and d * (ma2[k] - ma2[k - 8]) > 0.0:
                    hit = k
                    break
            if hit >= 0:
                p_in = ask[hit] if d == 1 else bid[hit]
                confirmed.append((hit, i1, d, lot, p_in))

        for i_in, i_amir_out, d, lot, p_in in confirmed:
            p_out_b = bid[i_amir_out] if d == 1 else ask[i_amir_out]
            pnl_b = d * (p_out_b - p_in) * (lot / 0.01) - cost_per_lot * lot
            base_st[0] += 1.0
            if pnl_b > 0:
                base_st[1] += pnl_b
                base_st[3] += 1.0
            elif pnl_b < 0:
                base_st[2] += -pnl_b

            lim = min(i_in + 25000, n - 1)

            # Model 1: GS Target Threshold
            for thr in (25000, 35000, 45000, 55000, 65000, 75000):
                ex = lim
                for k in range(i_in + 5, lim):
                    if d * gs[k] >= thr:
                        ex = k
                        break
                p_out = bid[ex] if d == 1 else ask[ex]
                _add(m1_st, f"GS_Target={thr}", d * (p_out - p_in) * (lot / 0.01) - cost_per_lot * lot)

            # Model 2: Peak GS Trailing Drop
            for ps, dp in itertools.product((30000, 45000, 60000), (0.15, 0.25, 0.35)):
                ex = lim
                mx = 0.0
                for k in range(i_in + 5, lim):
                    cg = d * gs[k]
                    if cg > mx:
                        mx = cg
                    if mx >= ps and cg <= mx * (1.0 - dp):
                        ex = k
                        break
                p_out = bid[ex] if d == 1 else ask[ex]
                _add(m2_st, f"Peak={ps}_Drop={int(dp*100)}%", d * (p_out - p_in) * (lot / 0.01) - cost_per_lot * lot)

            # Model 3: Milestone GS + Tight Price Trailing
            for ms, td in itertools.product((20000, 35000, 50000), (1.0, 1.5, 2.0, 3.0)):
                ex = lim
                armed = False
                best_px = p_in
                for k in range(i_in + 5, lim):
                    px = bid[k] if d == 1 else ask[k]
                    if not armed:
                        if d * gs[k] >= ms:
                            armed = True
                            best_px = px
                    else:
                        if d == 1:
                            if px > best_px:
                                best_px = px
                            if px <= best_px - td:
                                ex = k
                                break
                        else:
                            if px < best_px:
                                best_px = px
                            if px >= best_px + td:
                                ex = k
                                break
                p_out = bid[ex] if d == 1 else ask[ex]
                _add(m3_st, f"MS={ms}_Trail={td:.1f}$", d * (p_out - p_in) * (lot / 0.01) - cost_per_lot * lot)

            # Model 4: Hybrid Target TP ($) + GS Cap
            for tp_d, gcap in itertools.product((2.0, 3.0, 4.0, 5.0), (45000, 60000)):
                ex = lim
                for k in range(i_in + 5, lim):
                    px = bid[k] if d == 1 else ask[k]
                    if d * (px - p_in) >= tp_d or d * gs[k] >= gcap:
                        ex = k
                        break
                p_out = bid[ex] if d == 1 else ask[ex]
                _add(m4_st, f"TP={tp_d:.1f}$_Cap={gcap}", d * (p_out - p_in) * (lot / 0.01) - cost_per_lot * lot)

    base_net = base_st[1] - base_st[2]

    def show(title: str, store: Dict[str, List[float]]) -> None:
        print(f"\n{'='*78}\n{title}\n{'='*78}")
        for k, st in sorted(store.items(), key=lambda kv: kv[1][1] - kv[1][2], reverse=True):
            nt, w, l, nw = st
            net = w - l
            pf = w / l if l > 0 else 99.0
            wr = nw * 100.0 / nt if nt else 0.0
            pct = net * 100.0 / base_net if base_net > 0 else 0.0
            print(f"  {k:<24} | Net=${net:>10,.2f} | PF={pf:>5.2f} | WR={wr:>5.1f}% | vs BASE={pct:>6.1f}%")

    print("=" * 78)
    print(f"BASELINE (Confirmed Amir entries + Amir real close, $5/lot)")
    print(f"  N={int(base_st[0])} | Net=${base_net:>10,.2f} | PF={base_st[1]/base_st[2]:.2f} | WR={base_st[3]*100/base_st[0]:.1f}%")
    print("=" * 78)

    show("MODEL 1: GS Target Threshold (25k..75k)", m1_st)
    show("MODEL 2: Peak GS Trailing Drop", m2_st)
    show("MODEL 3: Milestone GS + Tight Price Trailing", m3_st)
    show("MODEL 4: Hybrid Target TP ($) + GS Cap", m4_st)


if __name__ == "__main__":
    main()
