#!/usr/bin/env python3
"""Hedge the baskets the filter rejects: 0.01 lot **in the slope's direction**, exit on the
change of the gradient *value*.

The filter (cell ``neg·strong`` of the MA2-gradient, learnt on the first two months) rejects
most baskets. Instead of dropping them:

* the rejected basket stays exactly as the engine produced it (previous stop, base lot),
* one second after its entry a **0.01-lot trade in the direction of the average-gradient
  slope** is opened (slope > 0 → buy, slope < 0 → sell),
* that hedge is closed when the **value of the average gradient changes**, according to a
  rule that is *optimised on the training months only*:

    ``grad_zero``     the average gradient crosses zero,
    ``grad_reverse``  the average gradient comes back to its entry value (the move stalls),
    ``grad_delta:K``  the average gradient moves by K × (the month's running mean |avgG|),
    ``slope_flip``    the old rule: the slope changes sign (kept for comparison).

The winner on the training months (by hedge net) is then applied unchanged to the unseen
months, and only that test number counts.

    python scripts/ali_hedge_report.py \
        --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402

OUNCES_PER_LOT = 100.0
HEDGE_LOT = 0.01
COST_PER_LEG = 3.0

EXIT_RULES: list[tuple[str, dict[str, Any]]] = [
    ("grad_zero", {}),
    ("grad_reverse", {}),
    ("grad_delta:0.5", {"k": 0.5}),
    ("grad_delta:1", {"k": 1.0}),
    ("grad_delta:2", {"k": 2.0}),
    ("grad_delta:3", {"k": 3.0}),
    ("slope_flip", {}),
]


def money(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value >= 0 else "−"
    return f"{sign}${abs(value):,.2f}"


def pf_text(value: float | None) -> str:
    return "∞" if (value is None or value > 99) else f"{value:.2f}"


def stats(pnls: list[float]) -> dict[str, Any]:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = float(sum(wins)), float(-sum(losses))
    return {"n": len(pnls),
            "win_rate": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
            "net": round(float(sum(pnls)), 2),
            "avg": round(float(sum(pnls)) / len(pnls), 2) if pnls else 0.0,
            "gross_loss": round(gl, 2),
            "pf": round(gp / gl, 3) if gl > 0 else None,
            "worst": round(min(pnls), 2) if pnls else 0.0}


def cell_of(row: dict[str, Any]) -> str:
    return f"{row.get('sign') or 'pos'}|{row.get('abs_rel') or 'weak'}"


def running_abs(avg) -> np.ndarray:
    """Mean |avgG| since the start of the month, tick by tick (no look-ahead)."""
    values = np.asarray([0.0 if v != v else abs(v) for v in avg], dtype=float)
    n = len(values)
    cum = np.cumsum(values)
    idx = np.arange(1, n + 1)
    return cum / idx


def exit_index(rule: str, spec: dict[str, Any], avg, slope, i_in: int,
               a0: float, s0: float, direction: int) -> int:
    n = len(avg)
    for j in range(i_in + 1, n):
        aj = avg[j]
        if aj != aj:                       # NaN while warming up
            continue
        if rule == "grad_zero":
            if a0 and aj * a0 < 0:
                return j
        elif rule == "grad_reverse":
            # the gradient value stops pushing in the hedge's direction
            if (a0 is not None) and (aj <= a0 if direction > 0 else aj >= a0):
                return j
        elif rule.startswith("grad_delta"):
            if (a0 is not None) and abs(aj - a0) >= spec["k"] * max(s0, 1e-9):
                return j
        elif rule == "slope_flip":
            sj = slope[j]
            if sj == sj and s0 is not None and (sj > 0) != (s0 > 0):
                return j
    return n - 1


def slope_at(slope, j: int) -> float:
    value = slope[j]
    return 0.0 if value != value else float(value)


def hedge_trades(trades, ts, bid, ask, avg, slope, run_abs, rule: str, spec: dict[str, Any],
                 lot: float = HEDGE_LOT) -> list[dict[str, Any]]:
    """0.01 trade in the slope's direction, closed by ``rule`` on the gradient value."""
    ts_list = [float(x) for x in ts]
    out: list[dict[str, Any]] = []
    for trade in trades:
        i0 = bisect_right(ts_list, int(trade["entry_ts"])) - 1
        if i0 < 0 or i0 + 1 >= len(ts_list):
            continue
        i_in = i0 + 1
        s0 = slope[i0]
        direction = 1 if (s0 == s0 and s0 > 0) else -1      # the slope's own direction
        a0 = avg[i0]
        a0 = None if a0 != a0 else float(a0)
        px_in = (float(bid[i_in]) + float(ask[i_in])) / 2.0
        j_out = exit_index(rule, spec, avg, slope, i_in, a0, s0, direction)
        px_out = (float(bid[j_out]) + float(ask[j_out])) / 2.0 if j_out < len(ts_list) - 1 \
            else (float(bid[-1]) + float(ask[-1])) / 2.0
        pnl = direction * (px_out - px_in) * lot * OUNCES_PER_LOT - COST_PER_LEG
        out.append({"pnl": pnl, "dir": direction, "date": trade["date"],
                    "entry_ts": int(ts_list[i_in]), "exit_ts": int(ts_list[j_out]),
                    "entry_px": px_in, "exit_px": px_out, "lot": lot, "legs": 1,
                    "dur_min": round((int(ts_list[j_out]) - int(ts_list[i_in])) / 60.0, 1),
                    "closed_by_month_end": j_out == len(ts_list) - 1})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="0.01 slope-direction hedge, exit optimised")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--lot", type=float, default=HEDGE_LOT)
    args = ap.parse_args()

    months = list(args.months)
    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    all_bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(all_bars, {})
    print(f"… engine: {len(trades)} baskets", file=sys.stderr)

    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}
    feat_rows: dict[str, list[dict[str, Any]]] = {}
    series: dict[str, dict[str, Any]] = {}
    for month in months:
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        ts, bid, ask = month_data[month]
        res = basket_gradient.month_relative_features(
            month_trades, ts, bid, ask, {**params, "ref": "trailing"})
        feat_rows[month] = res["rows"]
        avg, slope = basket_gradient.gradient_series(bid, ask, params)
        series[month] = {"avg": avg, "slope": slope, "run_abs": running_abs(avg)}

    train_months = months[:args.train]
    test_months = months[args.train:]
    # the filter cell is picked on the training months only
    scored: dict[str, float] = {}
    for m in train_months:
        for row in feat_rows[m]:
            scored[cell_of(row)] = scored.get(cell_of(row), 0.0) + float(row["pnl"])
    keep_key = max(scored, key=scored.get)
    rejected = {m: [t for t, r in zip([x for x in trades if str(x["date"])[:7] == m],
                                      feat_rows[m]) if cell_of(r) != keep_key]
                for m in months}
    print(f"… filter keeps {keep_key.replace('|', '·')} "
          f"({money(scored[keep_key])} in training)", file=sys.stderr)

    # ---- optimisation: only the training months decide the exit rule ----
    leaderboard = []
    for rule, spec in EXIT_RULES:
        pnls: list[float] = []
        held: list[float] = []
        for m in train_months:
            hedges = hedge_trades(rejected[m], *month_data[m], series[m]["avg"],
                                  series[m]["slope"], series[m]["run_abs"], rule, spec, args.lot)
            pnls += [h["pnl"] for h in hedges]
            held += [h["dur_min"] for h in hedges]
        st = stats(pnls)
        st.update({"rule": rule, "median_min": sorted(held)[len(held) // 2] if held else 0.0})
        leaderboard.append(st)
    leaderboard.sort(key=lambda s: s["net"], reverse=True)
    best = leaderboard[0]
    print(f"\n## Optimisation on {', '.join(train_months)} only — 0.01 hedge in the "
          f"slope's direction, exit on the gradient value\n")
    print("| exit rule | hedges | win rate | net (train) | PF | median hold |")
    print("|---|---|---|---|---|---|")
    for st in leaderboard:
        print(f"| {st['rule']}{' ✅' if st['rule'] == best['rule'] else ''} | {st['n']} | "
              f"{st['win_rate']:.1f}% | {money(st['net'])} | {pf_text(st['pf'])} | "
              f"{st['median_min']:.0f} min |")

    # ---- the winner, unchanged, on the unseen months ----
    spec = dict(next(s for r, s in EXIT_RULES if r == best["rule"]))
    rule = best["rule"]
    print(f"\n## Chosen on training: `{rule}` — applied unchanged to "
          f"{', '.join(test_months)}\n")
    print("| month | phase | no filter | filter (drop) | filter + hedge | of which hedges |")
    print("|---|---|---|---|---|---|")
    pooled: dict[str, list[float]] = {"base": [], "filter": [], "hedge": [], "hedges": []}
    lots = {"base": 0.0, "filter": 0.0, "hedge": 0.0, "hedges": 0.0}
    for m in months:
        month_trades = [t for t in trades if str(t["date"])[:7] == m]
        dropped = rejected[m]
        kept = [t for t in month_trades if t not in dropped]
        hedges = hedge_trades(dropped, *month_data[m], series[m]["avg"], series[m]["slope"],
                              series[m]["run_abs"], rule, spec, args.lot)
        b = [float(t["pnl"]) for t in month_trades]
        k = [float(t["pnl"]) for t in kept]
        h = [float(t["pnl"]) for t in dropped] + [x["pnl"] for x in hedges]
        if m in test_months:
            pooled["base"] += b
            pooled["filter"] += k
            pooled["hedge"] += k + [float(t["pnl"]) for t in dropped] + [x["pnl"] for x in hedges]
            pooled["hedges"] += [x["pnl"] for x in hedges]
            lots["base"] += len(b) * 0.1
            lots["filter"] += len(k) * 0.1
            lots["hedge"] += len(k) * 0.1 + len(dropped) * 0.1 + len(hedges) * args.lot
            lots["hedges"] += len(hedges) * args.lot
        cell = lambda p: (f"{len(p)} · {stats(p)['win_rate']:.1f}% · "
                          f"{money(stats(p)['net'])} · PF {pf_text(stats(p)['pf'])} · "
                          f"loss {money(-stats(p)['gross_loss'])} · "
                          f"worst {money(stats(p)['worst'])}")
        print(f"| {m} | {'train' if m in train_months else '**test**'} | {cell(b)} | "
              f"{cell(k)} | {cell(k + h)} | {cell([x['pnl'] for x in hedges])} |")

    print(f"\n### Test months pooled ({', '.join(test_months)})\n")
    print("| model | trades | win rate | margin | net | PF | total loss | worst | total lot |")
    print("|---|---|---|---|---|---|---|---|---|")
    for label, key in (("no filter", "base"), ("filter (drop)", "filter"),
                       ("filter + hedge", "hedge"), ("the 0.01 hedges alone", "hedges")):
        s = stats(pooled[key])
        print(f"| {label} | {s['n']} | {s['win_rate']:.1f}% | {money(s['avg'])} | "
              f"{money(s['net'])} | {pf_text(s['pf'])} | {money(-s['gross_loss'])} | "
              f"{money(s['worst'])} | {lots[key]:.2f} |")

    # the exits do not depend on the lot, so an exact lot sweep needs no re-run:
    # pnl(L) = (pnl + commission) * L / 0.01 - commission
    print("\n### Same hedges at other lots (test months)\n")
    print("| hedge lot | hedges | win rate | net | PF | worst | filter + hedge net | total lot |")
    print("|---|---|---|---|---|---|---|---|")
    base_net = sum(pooled["hedge"]) - sum(pooled["hedges"])
    for lot in (0.01, 0.02, 0.03, 0.05, 0.10):
        scaled = [(p + COST_PER_LEG) * (lot / HEDGE_LOT) - COST_PER_LEG
                  for p in pooled["hedges"]]
        s = stats(scaled)
        print(f"| {lot:.2f} | {s['n']} | {s['win_rate']:.1f}% | {money(s['net'])} | "
              f"{pf_text(s['pf'])} | {money(s['worst'])} | {money(base_net + s['net'])} | "
              f"{lots['filter'] + (lots['hedge'] - lots['filter'] - lots['hedges']) + s['n'] * lot:.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
