#!/usr/bin/env python3
"""Bigger hedge lot + bigger baskets (more ladder legs): the filter/hedge grid.

Two knobs are swept, everything else stays as in section ۳۲.۲۷ (MA2 200 · averaging 1000 ·
cell ``neg·strong``; hedge in the slope's direction, exit on the change of the gradient
value, the exit rule optimised on the **training months only**):

* ``--legs 6,8,10,12`` — the ladder size of the basket engine. More legs = a bigger basket,
  a different stretch and a different set of entries; the point is to give the filter more
  baskets to keep.
* ``--hedge-lots 0.01,0.05,0.1`` — the fixed lot of the hedge trade. The exits never depend
  on the lot, so each lot is exact without re-running the engine:
  ``pnl(L) = (pnl + commission) * L / 0.01 - commission``.

Reported on the five unseen months only (2026-08 … 2026-12), with the number of trades, win
rate, margin, net, PF, total loss, worst single loss and total lot volume.

    python scripts/ali_hedge_grid.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402
import ali_hedge_report as hedge  # noqa: E402


def features_from_series(trades, ts, month_series: dict[str, Any]) -> list[dict[str, Any]]:
    """The same cells as ``basket_gradient.month_relative_features(ref="trailing")``,
    read straight from the pre-computed series (one pass per month, not per variant)."""
    from bisect import bisect_right

    ts_list = [float(x) for x in ts]
    avg, slope, run_abs = month_series["avg"], month_series["slope"], month_series["run_abs"]
    rows = []
    for trade in trades:
        i = bisect_right(ts_list, int(trade["entry_ts"])) - 1
        if i < 0:
            continue
        g = avg[i]
        sl = slope[i]
        g = None if g != g else float(g)
        sl = None if sl != sl else float(sl)
        abs_mean = float(run_abs[i]) if i < len(run_abs) else None
        rows.append({"pnl": float(trade["pnl"]),
                     "sign": None if g is None else ("pos" if g > 0 else "neg"),
                     "abs_rel": None if (g is None or not abs_mean) else (
                         "strong" if abs(g) > abs_mean else "weak"),
                     "slope_sign": None if sl is None else ("up" if sl > 0 else "down"),
                     "grad": g, "slope": sl})
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="More legs and a bigger hedge lot")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--legs", default="6,8,10,12")
    ap.add_argument("--hedge-lots", default="0.01,0.05,0.1")
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--train", type=int, default=2)
    args = ap.parse_args()

    months = list(args.months)
    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    all_bars = chart_bars.build_bars(rows_all)

    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}
    # the gradient only depends on the ticks, so it is computed once for every leg count
    feat_rows: dict[str, list[dict[str, Any]]] = {}
    series: dict[str, dict[str, Any]] = {}
    for month in months:
        ts, bid, ask = month_data[month]
        avg, slope = basket_gradient.gradient_series(bid, ask, params)
        series[month] = {"avg": avg, "slope": slope, "run_abs": hedge.running_abs(avg)}

    train_months, test_months = months[:args.train], months[args.train:]
    lots = [float(x) for x in str(args.hedge_lots).split(",") if x.strip()]
    legs_list = [int(x) for x in str(args.legs).split(",") if x.strip()]

    summary: list[dict[str, Any]] = []
    detail: dict[int, dict[str, Any]] = {}
    for legs in legs_list:
        # stop_steps = legs: with the default 6 the $15 stop always fires before a 7th leg
        trades = basket.simulate(all_bars, {"maxlegs": legs, "stop_steps": legs})
        print(f"… legs {legs}: {len(trades)} baskets", file=sys.stderr)
        for month in months:
            month_trades = [t for t in trades if str(t["date"])[:7] == month]
            feat_rows[month] = features_from_series(month_trades, month_data[month][0],
                                                    series[month])
        # the filter cell, picked on the training months only
        scored: dict[str, float] = {}
        for m in train_months:
            for row in feat_rows[m]:
                key = hedge.cell_of(row)
                scored[key] = scored.get(key, 0.0) + float(row["pnl"])
        keep_key = max(scored, key=scored.get)
        rejected = {m: [t for t, r in zip([x for x in trades if str(x["date"])[:7] == m],
                                          feat_rows[m]) if hedge.cell_of(r) != keep_key]
                    for m in months}
        # for every exit rule keep the hedge P/L of the training and the test months;
        # the lot does not change the exits, so each (rule, lot) pair is exact by scaling
        rule_train: dict[str, list[float]] = {}
        rule_test: dict[str, list[float]] = {}
        for rule, spec in hedge.EXIT_RULES:
            tr, te = [], []
            for m in months:
                hs = hedge.hedge_trades(rejected[m], *month_data[m], series[m]["avg"],
                                        series[m]["slope"], series[m]["run_abs"], rule, spec)
                (tr if m in train_months else te).extend(h["pnl"] for h in hs)
            rule_train[rule], rule_test[rule] = tr, te
        kept_train = sum(1 for m in train_months for r in feat_rows[m]
                         if hedge.cell_of(r) == keep_key)
        print(f"… legs {legs}: cell {keep_key.replace('|', '·')} "
              f"({kept_train}/{sum(len(feat_rows[m]) for m in train_months)} training "
              f"baskets)", file=sys.stderr)

        # the unseen months
        base, kept, dropped_pnl = [], [], []
        per_month = []
        for m in test_months:
            month_trades = [t for t in trades if str(t["date"])[:7] == m]
            dropped = rejected[m]
            k = [t for t in month_trades if t not in dropped]
            base += [float(t["pnl"]) for t in month_trades]
            kept += [float(t["pnl"]) for t in k]
            dropped_pnl += [float(t["pnl"]) for t in dropped]
            per_month.append({"month": m, "base": [float(t["pnl"]) for t in month_trades],
                              "kept": [float(t["pnl"]) for t in k],
                              "dropped": [float(t["pnl"]) for t in dropped]})
        entry: dict[str, Any] = {"legs": legs, "cell": keep_key, "lots": {},
                                 "base": base, "kept": kept, "dropped": dropped_pnl,
                                 "per_month": per_month, "rules": {}}
        for lot in lots:
            def at(rule: str, pnls: list[float]) -> list[float]:
                return [(p + hedge.COST_PER_LEG) * (lot / hedge.HEDGE_LOT)
                        - hedge.COST_PER_LEG for p in pnls]
            # the exit rule AND the lot are both chosen on the training months only
            best_rule = max(rule_train, key=lambda r: sum(at(r, rule_train[r])))
            test_hedges = at(best_rule, rule_test[best_rule])
            entry["rules"][lot] = best_rule
            entry["lots"][lot] = {
                "rule": best_rule,
                "hedge": test_hedges,
                "train_net": round(sum(at(best_rule, rule_train[best_rule])), 2),
                "combined": kept + dropped_pnl + test_hedges}
        summary.append(entry)

    print(f"\n## Test months ({', '.join(test_months)}) — bigger baskets and bigger hedge lot\n")
    print("| legs | model | trades | win rate | margin | net | PF | total loss | worst | "
          "total lot |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for row in summary:
        st = hedge.stats(row["base"])
        print(f"| {row['legs']} | no filter | {st['n']} | {st['win_rate']:.1f}% | "
              f"{hedge.money(st['avg'])} | {hedge.money(st['net'])} | "
              f"{hedge.pf_text(st['pf'])} | {hedge.money(-st['gross_loss'])} | "
              f"{hedge.money(st['worst'])} | {st['n'] * 0.1:.2f} |")
        st = hedge.stats(row["kept"])
        print(f"| {row['legs']} | filter · drop | {st['n']} | {st['win_rate']:.1f}% | "
              f"{hedge.money(st['avg'])} | {hedge.money(st['net'])} | "
              f"{hedge.pf_text(st['pf'])} | {hedge.money(-st['gross_loss'])} | "
              f"{hedge.money(st['worst'])} | {st['n'] * 0.1:.2f} |")
        dropped_n = len(row["base"]) - len(row["kept"])
        for lot, data in row["lots"].items():
            st = hedge.stats(data["combined"])
            lot_sum = len(row["kept"]) * 0.1 + dropped_n * 0.1 + len(data["hedge"]) * lot
            print(f"| {row['legs']} | filter + hedge {lot:.2f} ({data['rule']}) | "
                  f"{st['n']} | {st['win_rate']:.1f}% | {hedge.money(st['avg'])} | "
                  f"{hedge.money(st['net'])} | {hedge.pf_text(st['pf'])} | "
                  f"{hedge.money(-st['gross_loss'])} | {hedge.money(st['worst'])} | "
                  f"{lot_sum:.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
