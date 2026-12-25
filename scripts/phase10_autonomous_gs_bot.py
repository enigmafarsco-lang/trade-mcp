#!/usr/bin/env python3
"""
Phase 10 Autonomous Engine — 100% independent GS State-Machine bot (no CSV)

Optimal defaults:
  - ma1_win   = 850, lb1 = 200, avg_n = 16, sum_len = 1000
  - arm_thr   = 800.0   (saturation in opposite direction arms the setup)
  - trig_thr  = 1075.0  (reversal through threshold confirms entry)
  - ma2_win   = 300, lb2 = 8  (micro slope confirmation)
  - max_wait  = 10000 ticks
  - exit_tp   = 6.0 ($ price move) / exit_sl = 6.0 (or macro GS flip)

Uses pure Python stdlib so it runs with or without numpy/pandas.
"""
from __future__ import annotations

import argparse
import collections
import datetime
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


def lot_for_equity(equity: float) -> float:
    if equity <= 500:
        return 0.01
    if equity <= 2000:
        return 0.02
    if equity <= 5000:
        return 0.05
    return 0.10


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


def run_month(
    rows: List[Tuple[float, float, float]],
    ma1_win: int = 850,
    lb1: int = 200,
    avg_n: int = 16,
    sum_len: int = 1000,
    arm_thr: float = 800.0,
    trig_thr: float = 1075.0,
    ma2_win: int = 300,
    lb2: int = 8,
    max_wait: int = 10000,
    tp_dist: float = 8.0,
    sl_dist: float = 8.0,
    base_lot: float = 0.10,
    cost_per_lot_rt: float = 5.0,
) -> Dict[str, float]:
    n = len(rows)
    bid = [r[1] for r in rows]
    ask = [r[2] for r in rows]
    pref = [0.0] * (n + 1)
    for i, r in enumerate(rows):
        pref[i + 1] = pref[i] + 0.5 * (r[1] + r[2])

    ma1 = _make_ma(pref, n, ma1_win)
    gs = _make_gs(ma1, n, ma1_win, lb1, avg_n, sum_len)
    ma2 = _make_ma(pref, n, ma2_win)

    units = base_lot / 0.01
    cost_rt = cost_per_lot_rt * base_lot

    armed_dir = 0
    armed_idx = -1
    pos_dir = 0
    entry_px = 0.0
    worst_float = 0.0

    wins = losses = net_tot = 0.0
    max_float_loss = 0.0
    max_closed_loss = 0.0
    n_trades = n_win = 0

    start = max(ma1_win + lb1 + avg_n + sum_len, ma2_win + lb2)
    for i in range(start, n):
        gv = gs[i]
        if gv is None:
            continue

        # Manage open position
        if pos_dir != 0:
            if pos_dir == 1:
                px = bid[i]
                pnl_raw = (px - entry_px) * units
                if pnl_raw < worst_float:
                    worst_float = pnl_raw
                close = (px - entry_px >= tp_dist) or (entry_px - px >= sl_dist)
            else:
                px = ask[i]
                pnl_raw = (entry_px - px) * units
                if pnl_raw < worst_float:
                    worst_float = pnl_raw
                close = (entry_px - px >= tp_dist) or (px - entry_px >= sl_dist)

            if close:
                net = pnl_raw - cost_rt
                n_trades += 1
                net_tot += net
                if net > 0:
                    wins += net
                    n_win += 1
                elif net < 0:
                    losses += -net
                if worst_float < max_float_loss:
                    max_float_loss = worst_float
                if net < max_closed_loss:
                    max_closed_loss = net
                pos_dir = 0
                armed_dir = 0
                continue
            continue

        # State 1: Arm on opposite saturation
        if armed_dir == 0:
            if gv <= -arm_thr:
                armed_dir = 1
                armed_idx = i
            elif gv >= arm_thr:
                armed_dir = -1
                armed_idx = i
            continue

        # Expire after max_wait ticks
        if i - armed_idx > max_wait:
            armed_dir = 0
            continue

        # State 2 & 3: Reversal GS >= trig_thr + MA2 slope confirmation
        slope = ma2[i] - ma2[i - lb2]
        if armed_dir == 1 and gv >= trig_thr and slope > 0:
            pos_dir = 1
            entry_px = ask[i]
            worst_float = 0.0
            armed_dir = 0
        elif armed_dir == -1 and gv <= -trig_thr and slope < 0:
            pos_dir = -1
            entry_px = bid[i]
            worst_float = 0.0
            armed_dir = 0

    pf = wins / losses if losses > 0 else 99.0
    wr = n_win * 100.0 / n_trades if n_trades else 0.0
    avg = net_tot / n_trades if n_trades else 0.0
    return {
        "n": n_trades,
        "n_win": n_win,
        "gross_win": wins,
        "gross_loss": losses,
        "net": net_tot,
        "pf": pf,
        "wr": wr,
        "avg": avg,
        "max_float_loss": max_float_loss,
        "max_closed_loss": max_closed_loss,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 10 Autonomous GS Bot")
    parser.add_argument("--equity", type=float, default=10000.0)
    parser.add_argument("--cost-per-lot", type=float, default=5.0)
    parser.add_argument("--arm-thr", type=float, default=800.0)
    parser.add_argument("--trig-thr", type=float, default=1075.0)
    parser.add_argument("--ma2-win", type=int, default=300)
    parser.add_argument("--lb2", type=int, default=8)
    parser.add_argument("--max-wait", type=int, default=10000)
    parser.add_argument("--tp", type=float, default=8.0)
    parser.add_argument("--sl", type=float, default=8.0)
    parser.add_argument("--symbol", default="XAUUSD_i")
    parser.add_argument("--ticks-dir", action="append", default=[])
    args = parser.parse_args()

    base_lot = lot_for_equity(args.equity)
    print(
        f"Autonomous GS Bot | Equity=${args.equity:,.0f} -> lot={base_lot:.2f} | "
        f"arm=±{args.arm_thr} trig=±{args.trig_thr} MA{args.ma2_win}/lb{args.lb2} "
        f"wait={args.max_wait} TP={args.tp} SL={args.sl} cost/lot=${args.cost_per_lot:.2f}\n"
    )

    tot = {"n": 0, "n_win": 0, "gross_win": 0.0, "gross_loss": 0.0, "net": 0.0, "max_float_loss": 0.0, "max_closed_loss": 0.0}
    has_pkl = any(os.path.exists(p) for _, p in DEFAULT_PKLS)
    sources: List[Tuple[str, List[Tuple[float, float, float]]]] = []

    if has_pkl:
        for label, path in DEFAULT_PKLS:
            if not os.path.exists(path):
                continue
            with open(path, "rb") as f:
                part = pickle.load(f)
            rows = sorted(((float(r.ts), float(r.bid), float(r.ask)) for r in part), key=lambda r: r[0])
            del part
            sources.append((label, rows))
    else:
        from pathlib import Path
        from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files
        dirs = [Path(d).expanduser() for d in args.ticks_dir] if args.ticks_dir else None
        sym = None if args.symbol.lower() == "all" else args.symbol
        files = discover_local_tick_files(home=None, extra_dirs=dirs, symbol=sym)
        if not files:
            print("No local tick files discovered.")
            sys.exit(1)
        all_ticks = load_local_tick_files(files, max_ticks=10_000_000)
        by_m: Dict[str, List[Tuple[float, float, float]]] = {}
        for t in all_ticks:
            dt = datetime.datetime.fromtimestamp(float(t.ts), tz=datetime.timezone.utc)
            by_m.setdefault(f"{dt.year:04d}.{dt.month:02d}", []).append((float(t.ts), float(t.bid), float(t.ask)))
        for label in sorted(by_m):
            sources.append((label, sorted(by_m[label], key=lambda r: r[0])))

    for label, rows in sources:
        v = run_month(
            rows,
            arm_thr=args.arm_thr,
            trig_thr=args.trig_thr,
            ma2_win=args.ma2_win,
            lb2=args.lb2,
            max_wait=args.max_wait,
            tp_dist=args.tp,
            sl_dist=args.sl,
            base_lot=base_lot,
            cost_per_lot_rt=args.cost_per_lot,
        )
        print(
            f"  {label} | N={int(v['n']):>4} | Gross+=${v['gross_win']:>9,.2f} | "
            f"Gross-=-${v['gross_loss']:>9,.2f} | Net=${v['net']:>9,.2f} | "
            f"PF={v['pf']:>5.2f} | WR={v['wr']:>5.1f}% | Avg=${v['avg']:>6.2f} | "
            f"MaxFloatL=-${-v['max_float_loss']:>7,.2f} | MaxClosedL=-${-v['max_closed_loss']:>7,.2f}"
        )
        for k in ("n", "n_win", "gross_win", "gross_loss", "net"):
            tot[k] += v[k]
        tot["max_float_loss"] = min(tot["max_float_loss"], v["max_float_loss"])
        tot["max_closed_loss"] = min(tot["max_closed_loss"], v["max_closed_loss"])

    pf = tot["gross_win"] / tot["gross_loss"] if tot["gross_loss"] > 0 else 99.0
    wr = tot["n_win"] * 100.0 / tot["n"] if tot["n"] else 0.0
    avg = tot["net"] / tot["n"] if tot["n"] else 0.0
    print("-" * 116)
    print(
        f"  TOTAL   | N={int(tot['n']):>4} | Gross+=${tot['gross_win']:>9,.2f} | "
        f"Gross-=-${tot['gross_loss']:>9,.2f} | Net=${tot['net']:>9,.2f} | "
        f"PF={pf:>5.2f} | WR={wr:>5.1f}% | Avg=${avg:>6.2f} | "
        f"MaxFloatL=-${-tot['max_float_loss']:>7,.2f} | MaxClosedL=-${-tot['max_closed_loss']:>7,.2f}"
    )


if __name__ == "__main__":
    main()
