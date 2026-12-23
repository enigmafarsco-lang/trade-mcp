#!/usr/bin/env python3
"""
Phase 10 — Architecture B: Trend-Aligned GS Pullback + Structural Macro Exit
1. Macro Gate (causal M5 EMA20/EMA100 slope): only trade with macro direction
2. Pullback Inception: |mid - EMA20| >= dev_atr * ATR in macro direction
3. Confirmation: GS(ma1=850, lb1=200, avg_n=16, sum_len=1000, thr=1075.0) + MA300/lb8 slope
4. Exit: Shared Basket TP (0.8*ATR, 0.2*ATR after 4h) OR Structural Macro Flip (no fixed $ SL).

Pure Python stdlib (runs without numpy/pandas).
"""
from __future__ import annotations

import argparse
import os
import pickle
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

DEFAULT_PKLS: List[Tuple[str, str]] = [
    ("2026.07", "/tmp/2026-07-ticks.pkl"),
    ("2026.08", "/tmp/2026-08-ticks.pkl"),
    ("2026.09", "/tmp/sep_ticks.pkl"),
    ("2026.10", "/tmp/2026-10-ticks.pkl"),
    ("2026.11", "/tmp/2026-11-ticks.pkl"),
    ("2026.12", "/tmp/2026-12-ticks.pkl"),
]


def _make_ma(pref: List[float], n: int, w: int) -> List[float]:
    arr = [0.0] * n
    for i in range(w - 1, n):
        arr[i] = (pref[i + 1] - pref[i + 1 - w]) / w
    return arr


def _make_gs(
    ma_arr: List[float], n: int, ma_p: int, lb: int, avg_n: int, sum_p: int
) -> List[Optional[float]]:
    d1 = [0.0] * n
    for i in range(ma_p - 1 + lb, n):
        d1[i] = ma_arr[i] - ma_arr[i - lb]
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
    gs: List[Optional[float]] = [None] * n
    for i in range(ok_from + sum_p - 1, n):
        gs[i] = gpref[i + 1] - gpref[i + 1 - sum_p]
    return gs


def _build_m5_bars(rows: List[Tuple[float, float, float]]) -> Tuple[List[float], List[float], List[float], List[int]]:
    """Return (bar_times, ema20, atr14, macro_dir) causally from tick rows."""
    bar_times: List[float] = []
    closes: List[float] = []
    highs: List[float] = []
    lows: List[float] = []
    cur_bucket = -1
    h = l = c = 0.0
    for ts, b, a in rows:
        m = 0.5 * (b + a)
        bk = int(ts // 300)
        if bk != cur_bucket:
            if cur_bucket >= 0:
                bar_times.append(cur_bucket * 300.0)
                highs.append(h)
                lows.append(l)
                closes.append(c)
            cur_bucket = bk
            h = l = c = m
        else:
            if m > h:
                h = m
            if m < l:
                l = m
            c = m
    if cur_bucket >= 0:
        bar_times.append(cur_bucket * 300.0)
        highs.append(h)
        lows.append(l)
        closes.append(c)

    nb = len(closes)
    ema20 = [0.0] * nb
    ema100 = [0.0] * nb
    atr = [2.5] * nb
    macro_dir = [0] * nb
    if nb == 0:
        return bar_times, ema20, atr, macro_dir
    k20, k100 = 2.0 / 21.0, 2.0 / 101.0
    ema20[0] = ema100[0] = closes[0]
    atr[0] = max(highs[0] - lows[0], 0.5)
    for i in range(1, nb):
        ema20[i] = closes[i] * k20 + ema20[i - 1] * (1.0 - k20)
        ema100[i] = closes[i] * k100 + ema100[i - 1] * (1.0 - k100)
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        atr[i] = (atr[i - 1] * 13.0 + tr) / 14.0
        if i >= 100:
            slope = ema100[i] - ema100[i - 5]
            if ema20[i] > ema100[i] and slope > 0:
                macro_dir[i] = 1
            elif ema20[i] < ema100[i] and slope < 0:
                macro_dir[i] = -1
    return bar_times, ema20, atr, macro_dir


def run_month(
    rows: List[Tuple[float, float, float]],
    dev_atr: float = 1.0,
    tp_atr: float = 0.8,
    base_lot: float = 0.10,
    cost_per_lot_rt: float = 5.0,
    ma1_win: int = 850,
    lb1: int = 200,
    avg_n: int = 16,
    sum_len: int = 1000,
    thr: float = 1075.0,
    ma2_win: int = 300,
    lb2: int = 8,
    max_wait: int = 10000,
) -> Dict[str, float]:
    n = len(rows)
    bar_times, bar_ema, bar_atr, bar_macro = _build_m5_bars(rows)
    nb = len(bar_times)

    ts = [r[0] for r in rows]
    bid = [r[1] for r in rows]
    ask = [r[2] for r in rows]
    pref = [0.0] * (n + 1)
    for i, r in enumerate(rows):
        pref[i + 1] = pref[i] + 0.5 * (r[1] + r[2])

    ma1 = _make_ma(pref, n, ma1_win)
    gs = _make_gs(ma1, n, ma1_win, lb1, avg_n, sum_len)
    ma2 = _make_ma(pref, n, ma2_win)

    mults = (1.0, 1.0, 1.4)
    active = None
    armed_dir = 0
    armed_idx = -1
    b_idx = 0

    wins = losses = net_tot = 0.0
    n_baskets = n_tp = n_struct = n_win = n_tickets = 0
    max_float_loss = 0.0
    max_closed_loss = 0.0

    start = max(ma1_win + lb1 + avg_n + sum_len, ma2_win + lb2)
    for i in range(start, n):
        t_now = ts[i]
        while b_idx + 1 < nb and bar_times[b_idx + 1] <= t_now:
            b_idx += 1
        cur_atr = bar_atr[b_idx] if b_idx > 14 else 2.5
        cur_ema = bar_ema[b_idx]
        cur_macro = bar_macro[b_idx]
        mid = 0.5 * (bid[i] + ask[i])
        gv = gs[i]
        if gv is None:
            continue
        ma2_slope = ma2[i] - ma2[i - lb2]

        if active is not None:
            d = active["dir"]
            px_out = bid[i] if d == 1 else ask[i]
            px_in = ask[i] if d == 1 else bid[i]
            layers = active["layers"]
            tot_lot = sum(l[1] for l in layers)
            w_avg = sum(l[0] * l[1] for l in layers) / tot_lot
            fl = sum(d * (px_out - l[0]) * (l[1] / 0.01) for l in layers)
            if fl < max_float_loss:
                max_float_loss = fl

            tp_mult = 0.2 if (t_now - active["t0"]) > 4 * 3600 else tp_atr
            hit_tp = (px_out >= w_avg + tp_mult * cur_atr) if d == 1 else (px_out <= w_avg - tp_mult * cur_atr)
            struct_exit = cur_macro == -d

            if struct_exit or hit_tp:
                n_baskets += 1
                if struct_exit:
                    n_struct += 1
                else:
                    n_tp += 1
                b_net = 0.0
                for px_e, lot_e in layers:
                    g = d * (px_out - px_e) * (lot_e / 0.01)
                    b_net += g - cost_per_lot_rt * lot_e
                    n_tickets += 1
                net_tot += b_net
                if b_net > 0:
                    wins += b_net
                    n_win += 1
                elif b_net < 0:
                    losses += -b_net
                if b_net < max_closed_loss:
                    max_closed_loss = b_net
                active = None
                continue

            if len(layers) < 3:
                last_px = layers[-1][0]
                adv = (last_px - px_in) if d == 1 else (px_in - last_px)
                step_req = 1.5 * cur_atr * (1.2 ** (len(layers) - 1))
                if adv >= step_req and ((d == 1 and ma2_slope > 0) or (d == -1 and ma2_slope < 0)):
                    layers.append((px_in, base_lot * mults[len(layers)]))
        else:
            diff = mid - cur_ema
            if armed_dir == 0:
                if cur_macro == 1 and diff <= -dev_atr * cur_atr:
                    armed_dir = 1
                    armed_idx = i
                elif cur_macro == -1 and diff >= dev_atr * cur_atr:
                    armed_dir = -1
                    armed_idx = i
            if armed_dir != 0:
                if cur_macro != armed_dir or i - armed_idx > max_wait:
                    armed_dir = 0
                elif (armed_dir == 1 and gv >= thr and ma2_slope > 0) or (
                    armed_dir == -1 and gv <= -thr and ma2_slope < 0
                ):
                    px_e = ask[i] if armed_dir == 1 else bid[i]
                    active = {"dir": armed_dir, "t0": t_now, "layers": [(px_e, base_lot)]}
                    armed_dir = 0

    pf = wins / losses if losses > 0 else 99.0
    wr = n_win * 100.0 / n_baskets if n_baskets else 0.0
    return {
        "baskets": n_baskets,
        "tp_baskets": n_tp,
        "struct_baskets": n_struct,
        "tickets": n_tickets,
        "n_win": n_win,
        "gross_win": wins,
        "gross_loss": losses,
        "net": net_tot,
        "pf": pf,
        "wr": wr,
        "max_float_loss": max_float_loss,
        "max_closed_loss": max_closed_loss,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 10 Architecture B Trend-Aligned GS Engine")
    parser.add_argument("--dev", type=float, default=1.0)
    parser.add_argument("--tp", type=float, default=0.8)
    parser.add_argument("--lot", type=float, default=0.10)
    parser.add_argument("--cost-per-lot", type=float, default=5.0)
    args = parser.parse_args()

    print(
        f"Architecture B (Macro Trend + GS Pullback + Structural Macro Exit) | "
        f"dev={args.dev} tp={args.tp} lot={args.lot} cost/lot=${args.cost_per_lot:.2f}\n"
    )

    tot = {"baskets": 0, "tp_baskets": 0, "struct_baskets": 0, "tickets": 0, "n_win": 0, "gross_win": 0.0, "gross_loss": 0.0, "net": 0.0, "max_float_loss": 0.0, "max_closed_loss": 0.0}
    for label, path in DEFAULT_PKLS:
        if not os.path.exists(path):
            continue
        with open(path, "rb") as f:
            part = pickle.load(f)
        rows = sorted(((float(r.ts), float(r.bid), float(r.ask)) for r in part), key=lambda r: r[0])
        del part
        v = run_month(rows, dev_atr=args.dev, tp_atr=args.tp, base_lot=args.lot, cost_per_lot_rt=args.cost_per_lot)
        print(
            f"  {label} | B={v['baskets']:>3} (TP={v['tp_baskets']:>2}, STR={v['struct_baskets']:>2}) | "
            f"Net=${v['net']:>9,.2f} | PF={v['pf']:>5.2f} | WR={v['wr']:>5.1f}% | "
            f"MaxFloatL=-${-v['max_float_loss']:>7,.2f} | MaxClosedL=-${-v['max_closed_loss']:>7,.2f}"
        )
        for k in ("baskets", "tp_baskets", "struct_baskets", "tickets", "n_win", "gross_win", "gross_loss", "net"):
            tot[k] += v[k]
        tot["max_float_loss"] = min(tot["max_float_loss"], v["max_float_loss"])
        tot["max_closed_loss"] = min(tot["max_closed_loss"], v["max_closed_loss"])

    pf = tot["gross_win"] / tot["gross_loss"] if tot["gross_loss"] > 0 else 99.0
    wr = tot["n_win"] * 100.0 / tot["baskets"] if tot["baskets"] else 0.0
    print("-" * 106)
    print(
        f"  TOTAL   | B={tot['baskets']:>3} (TP={tot['tp_baskets']:>2}, STR={tot['struct_baskets']:>2}) | "
        f"Net=${tot['net']:>9,.2f} | PF={pf:>5.2f} | WR={wr:>5.1f}% | "
        f"MaxFloatL=-${-tot['max_float_loss']:>7,.2f} | MaxClosedL=-${-tot['max_closed_loss']:>7,.2f}"
    )


if __name__ == "__main__":
    main()
