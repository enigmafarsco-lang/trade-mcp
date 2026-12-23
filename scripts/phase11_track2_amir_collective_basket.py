#!/usr/bin/env python3
"""
Phase 11 - Track 2: Autonomous Amir Collective Dollar Basket Engine
- 100% autonomous (no CSV)
- Inception: |mid - EMA20| >= 1.0*ATR AND opposite GS saturation (GS <= -800 / >= +800)
- Confirmation: GS >= +1075 (BUY) / <= -1075 (SELL) AND MA300/lb8 slope
- Conditional layering: max 3 layers, step 1.5*ATR, GS >= +800 & MA2 slope
- Exit: Collective dollar TP (+$25 at 0.10 lot), 60m scratch (+$5), 3h max hold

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


def _build_m5_bars(rows: List[Tuple[float, float, float]]) -> Tuple[List[float], List[float], List[float]]:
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
    atr = [2.5] * nb
    if nb == 0:
        return bar_times, ema20, atr
    k20 = 2.0 / 21.0
    ema20[0] = closes[0]
    atr[0] = max(highs[0] - lows[0], 0.5)
    for i in range(1, nb):
        ema20[i] = closes[i] * k20 + ema20[i - 1] * (1.0 - k20)
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        atr[i] = (atr[i - 1] * 13.0 + tr) / 14.0
    return bar_times, ema20, atr


def run_month(
    rows: List[Tuple[float, float, float]],
    base_lot: float = 0.10,
    target_cash: float = 25.0,
    cost_per_lot_rt: float = 5.0,
    ma1_win: int = 850,
    lb1: int = 200,
    avg_n: int = 16,
    sum_len: int = 1000,
    arm_thr: float = 800.0,
    trig_thr: float = 1075.0,
    ma2_win: int = 300,
    lb2: int = 8,
    max_wait: int = 10000,
) -> Dict[str, float]:
    n = len(rows)
    bar_times, bar_ema, bar_atr = _build_m5_bars(rows)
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
    lot_scale = base_lot / 0.10
    active = None
    armed_dir = 0
    armed_idx = -1
    b_idx = 0

    wins = losses = net_tot = 0.0
    n_baskets = n_tp = n_scr = n_maxt = n_win = n_tickets = 0
    max_float_loss = 0.0
    max_closed_loss = 0.0

    start = max(ma1_win + lb1 + avg_n + sum_len, ma2_win + lb2)
    for i in range(start, n):
        t_now = ts[i]
        while b_idx + 1 < nb and bar_times[b_idx + 1] <= t_now:
            b_idx += 1
        cur_atr = bar_atr[b_idx] if b_idx > 14 else 2.5
        cur_ema = bar_ema[b_idx]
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
            fl = sum(d * (px_out - l[0]) * (l[1] / 0.01) for l in layers)
            if fl < max_float_loss:
                max_float_loss = fl
            elapsed = t_now - active["t0"]

            hit_tp = fl >= target_cash * lot_scale
            hit_scr = (not hit_tp) and elapsed > 3600 and fl >= 5.0 * lot_scale
            hit_maxt = (not hit_tp and not hit_scr) and elapsed > 10800

            if hit_tp or hit_scr or hit_maxt:
                n_baskets += 1
                if hit_tp:
                    n_tp += 1
                elif hit_scr:
                    n_scr += 1
                else:
                    n_maxt += 1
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
                if adv >= 1.5 * cur_atr:
                    gs_turn = (gv >= arm_thr) if d == 1 else (gv <= -arm_thr)
                    if gs_turn and ((d == 1 and ma2_slope > 0) or (d == -1 and ma2_slope < 0)):
                        layers.append((px_in, base_lot * mults[len(layers)]))
        else:
            diff = mid - cur_ema
            if armed_dir == 0:
                if diff <= -1.0 * cur_atr and gv <= -arm_thr:
                    armed_dir = 1
                    armed_idx = i
                elif diff >= 1.0 * cur_atr and gv >= arm_thr:
                    armed_dir = -1
                    armed_idx = i
            if armed_dir != 0:
                if i - armed_idx > max_wait:
                    armed_dir = 0
                elif (armed_dir == 1 and gv >= trig_thr and ma2_slope > 0) or (
                    armed_dir == -1 and gv <= -trig_thr and ma2_slope < 0
                ):
                    px_e = ask[i] if armed_dir == 1 else bid[i]
                    active = {"dir": armed_dir, "t0": t_now, "layers": [(px_e, base_lot)]}
                    armed_dir = 0

    pf = wins / losses if losses > 0 else 99.0
    wr = n_win * 100.0 / n_baskets if n_baskets else 0.0
    return {
        "baskets": n_baskets,
        "tp": n_tp,
        "scr": n_scr,
        "maxt": n_maxt,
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
    parser = argparse.ArgumentParser(description="Phase 11 Track 2 Collective Dollar Basket")
    parser.add_argument("--lot", type=float, default=0.10)
    parser.add_argument("--target", type=float, default=25.0)
    parser.add_argument("--cost-per-lot", type=float, default=5.0)
    args = parser.parse_args()

    print(
        f"Phase 11 Track 2 (Collective Dollar TP=${args.target} + 60m Scratch + 3h MaxHold) | "
        f"lot={args.lot} cost/lot=${args.cost_per_lot:.2f}\n"
    )

    tot = {"baskets": 0, "tp": 0, "scr": 0, "maxt": 0, "tickets": 0, "n_win": 0, "gross_win": 0.0, "gross_loss": 0.0, "net": 0.0, "max_float_loss": 0.0, "max_closed_loss": 0.0}
    for label, path in DEFAULT_PKLS:
        if not os.path.exists(path):
            continue
        with open(path, "rb") as f:
            part = pickle.load(f)
        rows = sorted(((float(r.ts), float(r.bid), float(r.ask)) for r in part), key=lambda r: r[0])
        del part
        v = run_month(rows, base_lot=args.lot, target_cash=args.target, cost_per_lot_rt=args.cost_per_lot)
        print(
            f"  {label} | B={v['baskets']:>3} (TP={v['tp']:>3}, SCR={v['scr']:>2}, 3h={v['maxt']:>2}) | "
            f"Net=${v['net']:>9,.2f} | PF={v['pf']:>5.2f} | WR={v['wr']:>5.1f}% | "
            f"MaxFloatL=-${-v['max_float_loss']:>7,.2f} | MaxClosedL=-${-v['max_closed_loss']:>7,.2f}"
        )
        for k in ("baskets", "tp", "scr", "maxt", "tickets", "n_win", "gross_win", "gross_loss", "net"):
            tot[k] += v[k]
        tot["max_float_loss"] = min(tot["max_float_loss"], v["max_float_loss"])
        tot["max_closed_loss"] = min(tot["max_closed_loss"], v["max_closed_loss"])

    pf = tot["gross_win"] / tot["gross_loss"] if tot["gross_loss"] > 0 else 99.0
    wr = tot["n_win"] * 100.0 / tot["baskets"] if tot["baskets"] else 0.0
    print("-" * 114)
    print(
        f"  TOTAL   | B={tot['baskets']:>3} (TP={tot['tp']:>3}, SCR={tot['scr']:>2}, 3h={tot['maxt']:>2}) | "
        f"Net=${tot['net']:>9,.2f} | PF={pf:>5.2f} | WR={wr:>5.1f}% | "
        f"MaxFloatL=-${-tot['max_float_loss']:>7,.2f} | MaxClosedL=-${-tot['max_closed_loss']:>7,.2f}"
    )


if __name__ == "__main__":
    main()
