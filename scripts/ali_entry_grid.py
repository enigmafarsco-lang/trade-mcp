#!/usr/bin/env python3
"""More baskets through the same filter: which entry settings add trades without diluting.

The Alpari **Standard** demo in the screenshot is commission-free (spread-only), so the cost
model here is the spread and nothing else:

    cost per leg = spread_oz × lot × 100        (a round turn pays the spread once)

With ``spread = 0.30`` and lot 0.1 that is exactly the ``$3 per leg`` the engine has always
used, i.e. the old settings already describe a no-commission account with a 30-point gold
spread. ``--spread 0.60`` doubles it for a wider feed.

The question is the other half: the filter only accepts one cell of the gradient
(``neg·strong``), so most baskets are thrown away. Which engine settings create **more**
baskets that land in that cell, while the margin / PF / worst loss stay put? The variants are
scored on the **training months** (first two), and the winner is then shown on the unseen
months.

    python scripts/ali_entry_grid.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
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
import ali_hedge_report as hedge  # noqa: E402

OUNCES = 100.0
BASE_LOT = 0.1
ENGINE_COST = 3.0      # what the engine already charges per leg per 0.1 lot

# name -> engine settings on top of DEFAULT_SETTINGS
VARIANTS: dict[str, dict[str, Any]] = {
    "base (خط پایه)": {},
    "z ≤ 2.0": {"max_entry_z": 2.0},
    "z ≤ 2.5": {"max_entry_z": 2.5},
    "kσ 1.8": {"k_sigma": 1.8},
    "kσ 1.6": {"k_sigma": 1.6},
    "depth ≤ $3": {"max_depth_dollars": 3.0},
    "depth ≤ $4": {"max_depth_dollars": 4.0},
    "σ ≤ $8": {"max_sig0": 8.0},
    "hours 12-13 open": {"skip_hours": (0, 1, 2, 3, 4, 5)},
    "target $0.75": {"delta": 0.75},
    "target $1.25": {"delta": 1.25},
    "time stop 180": {"time_stop": 180},
    "step $2": {"step": 2.0, "stop_steps": 7},
    "kσ 1.8 + z 2.0 + depth $3": {"k_sigma": 1.8, "max_entry_z": 2.0,
                                  "max_depth_dollars": 3.0},
    "kσ 1.8 + z 2.5 + hours 12-13": {"k_sigma": 1.8, "max_entry_z": 2.5,
                                     "skip_hours": (0, 1, 2, 3, 4, 5)},
    "target 0.75 + time 180": {"delta": 0.75, "time_stop": 180},
}


def features_from_series(trades, ts, month_series) -> list[dict[str, Any]]:
    ts_list = [float(x) for x in ts]
    avg, slope, run_abs = month_series["avg"], month_series["slope"], month_series["run_abs"]
    rows = []
    for trade in trades:
        i = bisect_right(ts_list, int(trade["entry_ts"])) - 1
        if i < 0:
            continue
        g, sl = avg[i], slope[i]
        g = None if g != g else float(g)
        sl = None if sl != sl else float(sl)
        abs_mean = float(run_abs[i]) if i < len(run_abs) else 0.0
        rows.append({"pnl": float(trade["pnl"]), "legs": int(trade.get("legs") or 1),
                     "sign": None if g is None else ("pos" if g > 0 else "neg"),
                     "abs_rel": None if (g is None or not abs_mean) else (
                         "strong" if abs(g) > abs_mean else "weak"),
                     "slope": None if sl is None else sl})
    return rows


def real_pnl(pnl: float, legs: int, spread: float) -> float:
    """Engine P/L (mid prices, $3/leg) restated for a spread-only, commission-free account."""
    legs = max(1, legs)
    extra = spread * BASE_LOT * OUNCES - ENGINE_COST        # $ per leg at 0.1 lot
    return pnl - extra * legs


def main() -> int:
    ap = argparse.ArgumentParser(description="More baskets through the gradient filter")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--spread", type=float, default=0.30,
                    help="round-turn spread in dollars per ounce (0.30 = the $3/leg engine)")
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
    series: dict[str, dict[str, Any]] = {}
    for month in months:
        avg, slope = basket_gradient.gradient_series(month_data[month][1],
                                                     month_data[month][2], params)
        series[month] = {"avg": avg, "slope": slope, "run_abs": hedge.running_abs(avg)}

    train_months, test_months = months[:args.train], months[args.train:]
    print(f"… spread model: ${args.spread:.2f}/oz round turn, commission 0 "
          f"(= ${args.spread * BASE_LOT * OUNCES:.2f} per leg at 0.1 lot)", file=sys.stderr)

    results = []
    for name, settings in VARIANTS.items():
        trades = basket.simulate(all_bars, settings)
        per_month = {}
        for month in months:
            month_trades = [t for t in trades if str(t["date"])[:7] == month]
            per_month[month] = (month_trades,
                                features_from_series(month_trades, month_data[month][0],
                                                     series[month]))
        # the cell the filter keeps is learnt on the training months only
        scored: dict[str, float] = {}
        for m in train_months:
            for row in per_month[m][1]:
                key = f"{row['sign']}|{row['abs_rel']}"
                scored[key] = scored.get(key, 0.0) + row["pnl"]
        keep = max(scored, key=scored.get)

        stats: dict[str, dict[str, list[float]]] = {}
        for phase, mset in (("train", train_months), ("test", test_months)):
            allp, kept = [], []
            for m in mset:
                for trade, row in zip(*per_month[m]):
                    key = f"{row['sign']}|{row['abs_rel']}"
                    p = real_pnl(float(trade["pnl"]), row["legs"], args.spread)
                    allp.append(p)
                    if key == keep:
                        kept.append(p)
            stats[phase] = {"all": allp, "kept": kept}
        results.append({"name": name, "keep": keep, "stats": stats,
                        "settings": settings})
        tr = hedge.stats(stats["train"]["kept"])
        print(f"… {name}: kept cell {keep.replace('|', '·')} · train "
              f"{len(tr['n'] and [0]) if False else tr['n']} baskets · {hedge.money(tr['net'])}",
              file=sys.stderr)

    base = results[0]["stats"]["train"]["kept"]
    base_pf = hedge.stats(base)["pf"] or 0.0
    # score: training net of the filtered portfolio, but only if PF does not fall below base
    ranked = sorted(results, key=lambda r: hedge.stats(r["stats"]["train"]["kept"])["net"],
                    reverse=True)
    eligible = [r for r in ranked
                if (hedge.stats(r["stats"]["train"]["kept"])["pf"] or 0.0) >= base_pf]
    winner = eligible[0] if eligible else ranked[0]

    print("\n## What each setting does — training months (filtered portfolio, 0.1 lot)\n")
    print("| setting | baskets after filter | win rate | margin | net | PF | worst |")
    print("|---|---|---|---|---|---|---|")
    for r in ranked:
        st = hedge.stats(r["stats"]["train"]["kept"])
        mark = " ✅" if r is winner else ""
        print(f"| {r['name']}{mark} | {st['n']} | {st['win_rate']:.1f}% | "
              f"{hedge.money(st['avg'])} | {hedge.money(st['net'])} | "
              f"{hedge.pf_text(st['pf'])} | {hedge.money(st['worst'])} |")
    print("| base — all baskets (no filter) | "
          f"{len(base) + len(results[0]['stats']['train']['all']) - len(base)} | — | — | "
          f"{hedge.money(sum(results[0]['stats']['train']['all']))} | "
          f"{hedge.pf_text(hedge.stats(results[0]['stats']['train']['all'])['pf'])} | — |")

    print(f"\n## Winner on training: «{winner['name']}» — the unseen months\n")
    print("| month | phase | all baskets (no filter) | after filter | filter · 2× lot |")
    print("|---|---|---|---|---|")
    # per-month detail of the winner, rebuilt from its own trades
    trades = basket.simulate(all_bars, winner["settings"])
    pooled = {"all": [], "kept": [], "kept2": []}
    for month in months:
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        rows = features_from_series(month_trades, month_data[month][0], series[month])
        allp, kept = [], []
        for trade, row in zip(month_trades, rows):
            p = real_pnl(float(trade["pnl"]), row["legs"], args.spread)
            allp.append(p)
            if f"{row['sign']}|{row['abs_rel']}" == winner["keep"]:
                kept.append(p * 2.0)          # 0.2 lot instead of 0.1
        cell = lambda p: (f"{len(p)} · {hedge.stats(p)['win_rate']:.1f}% · "
                          f"{hedge.money(hedge.stats(p)['net'])} · "
                          f"PF {hedge.pf_text(hedge.stats(p)['pf'])}")
        kept_only = [p / 2.0 for p in kept]
        if month in test_months:
            pooled["all"] += allp
            pooled["kept"] += kept_only
            pooled["kept2"] += kept
        print(f"| {month} | {'train' if month in train_months else '**test**'} | "
              f"{cell(allp)} | {cell(kept_only)} | {cell(kept)} |")

    print(f"\n### Unseen months pooled ({', '.join(test_months)}), spread "
          f"${args.spread:.2f}/oz, no commission\n")
    print("| model | trades | win rate | margin | net | PF | total loss | worst | total lot |")
    print("|---|---|---|---|---|---|---|---|---|")
    for label, key, lot in (("all baskets · 0.1", "all", 0.1),
                            ("after filter · 0.1", "kept", 0.1),
                            ("after filter · 0.2", "kept2", 0.2)):
        st = hedge.stats(pooled[key])
        print(f"| {label} | {st['n']} | {st['win_rate']:.1f}% | {hedge.money(st['avg'])} | "
              f"{hedge.money(st['net'])} | {hedge.pf_text(st['pf'])} | "
              f"{hedge.money(-st['gross_loss'])} | {hedge.money(st['worst'])} | "
              f"{st['n'] * lot:.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
