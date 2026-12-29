#!/usr/bin/env python3
"""In-sample fit on the two training months, then a frozen run on the test months.

The question this answers: «در ماه آموزشی باید فیلتر فیت شود و نزدیک صد درصد بدهد، بعد
پارامترها فریز شود و برویم ماه‌های تستی.»  So the protocol here is literal:

1. **fit** — a brute-force sweep over the filter's own parameters (``ma2``, ``g2``,
   ``avgG`` window, slope window), the strength multiplier ``m`` (a cell is *strong* when
   ``|avgG| > m × ref``) and the kept cell, **scored only on 2026-06 + 2026-07**,
2. **freeze** — the winner is picked by train accuracy (win rate, then net per lot) and
   nothing inside it is touched again,
3. **test** — the frozen filter is applied to 2026-08 … 2026-12 and reported with the
   standard columns.

Nothing is dropped: the kept cell trades at the engine lot, every rejected basket still
trades (0.01 in the "nothing dropped" row), so the *portfolio* win rate can never be
100 % — the fit target is the accuracy of the positions the filter sizes up.

    python scripts/ali_filter_fit.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \\
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12 --train 2
"""

from __future__ import annotations

import argparse
import itertools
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

SIGNS = ("neg", "pos")
STRENGTHS = ("strong", "weak")


def sample(series: dict[str, Any], ts_list: list[float],
           trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach |avgG| and the running reference of every trade at its entry tick."""
    out = []
    avg, ref = series["avg"], series["ref"]
    for trade in trades:
        i = bisect_right(ts_list, int(trade["entry_ts"])) - 1
        if i < 0:
            continue
        a = float(avg[i])
        if a != a:
            continue
        out.append({"month": str(trade["date"])[:7], "sign": "neg" if a < 0 else "pos",
                    "abs": abs(a), "ref": float(ref[i]),
                    "pnl": float(trade["pnl"]),
                    "lot": 0.1 * max(1, int(trade.get("legs") or 1))})
    return out


def cell_of(item: dict[str, Any], m: float) -> str:
    strong = item["abs"] > m * item["ref"] if item["ref"] > 0 else False
    return f"{item['sign']}|{'strong' if strong else 'weak'}"


def stat_block(pnls: list[float], lots: float) -> dict[str, Any]:
    st = hedge.stats(pnls)
    st["lot"] = round(lots, 2)
    st["per_lot"] = round(st["net"] / lots, 2) if lots else 0.0
    st["loss"] = round(-st["gross_loss"], 2)
    return st


def main() -> int:
    ap = argparse.ArgumentParser(description="Fit the filter on 2 months, freeze, test")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--time-stop", type=int, default=2880,
                    help="basket time stop in minutes (2880 = the two-day stop)")
    ap.add_argument("--ma2", default="50,100,200,400,800,1600")
    ap.add_argument("--g2", default="1,2,4,8")
    ap.add_argument("--avg", default="500,1000,2000,4000")
    # the kept cell only uses `avgG` and its reference, so the slope window cannot
    # change the filter; it stays in the CLI for completeness but defaults to one value
    ap.add_argument("--slope", default="100")
    ap.add_argument("--m", default="0.6,0.8,1.0,1.2,1.5,2.0")
    ap.add_argument("--min-train", type=int, default=10)
    ap.add_argument("--floors", default="10,15,20,30,40",
                    help="trade floors for the sensitivity table")
    args = ap.parse_args()

    months = list(args.months)
    train, test = months[:args.train], months[args.train:]
    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(bars, {"time_stop": args.time_stop})
    print(f"… {len(trades)} baskets · time stop {args.time_stop} min", file=sys.stderr)
    by_month: dict[str, list[dict[str, Any]]] = {m: [] for m in months}
    for trade in trades:
        by_month[str(trade["date"])[:7]].append(trade)

    combos = list(itertools.product(
        [int(x) for x in args.ma2.split(",")], [int(x) for x in args.g2.split(",")],
        [int(x) for x in args.avg.split(",")], [int(x) for x in args.slope.split(",")]))
    mults = [float(x) for x in args.m.split(",")]

    tagged: dict[tuple[int, int, int, int], dict[str, list[dict[str, Any]]]] = {}
    for k, (ma2, g2, ga2, sl) in enumerate(combos, 1):
        params = {"ma2_n": ma2, "g2_n": g2, "ga2_w": ga2, "slope_n": sl}
        per_month = {}
        for month in months:
            avg, _ = basket_gradient.gradient_series(month_data[month][1],
                                                     month_data[month][2], params)
            per_month[month] = sample({"avg": avg, "ref": hedge.running_abs(avg)},
                                      [float(x) for x in month_data[month][0]], by_month[month])
        tagged[(ma2, g2, ga2, sl)] = per_month
        if k % 40 == 0:
            print(f"… {k}/{len(combos)} parameter sets", file=sys.stderr)

    candidates = []
    for (ma2, g2, ga2, sl), per_month in tagged.items():
        for m in mults:
            buckets: dict[str, list[dict[str, Any]]] = {}
            for month in train:
                for item in per_month[month]:
                    buckets.setdefault(cell_of(item, m), []).append(item)
            for sign, strength in itertools.product(SIGNS, STRENGTHS):
                cell = f"{sign}|{strength}"
                items = buckets.get(cell, [])
                if len(items) < args.min_train:
                    continue
                st = stat_block([t["pnl"] for t in items], sum(t["lot"] for t in items))
                candidates.append({"ma2": ma2, "g2": g2, "ga2": ga2, "slope": sl, "m": m,
                                   "cell": cell, "train": st})
    candidates.sort(key=lambda r: (r["train"]["win_rate"], r["train"]["per_lot"]), reverse=True)
    best = candidates[0]

    print(f"\n## The fit — scored only on {', '.join(train)} "
          f"({len(candidates)} candidates passed the {args.min_train}-trade floor)\n")
    print("| rank | ma2 | g2 | avgG | slope | m | kept cell | trades | win rate | net | $/lot |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for i, row in enumerate(candidates[:12], 1):
        st = row["train"]
        print(f"| {i} | {row['ma2']} | {row['g2']} | {row['ga2']} | {row['slope']} | "
              f"{row['m']:g} | {row['cell']} | {st['n']} | {st['win_rate']:.1f}% | "
              f"{hedge.money(st['net'])} | ${st['per_lot']:,.2f} |")

    print(f"\n**Frozen winner:** ma2={best['ma2']} · g2={best['g2']} · avgG={best['ga2']} · "
          f"slope={best['slope']} · m={best['m']:g} · keep `{best['cell']}` → train "
          f"{best['train']['n']} trades · {best['train']['win_rate']:.1f}% · "
          f"{hedge.money(best['train']['net'])}.")
    print(f"… best in-sample accuracy found: {best['train']['win_rate']:.1f}% "
          f"(test months never touched during the fit).")

    per_month = tagged[(best["ma2"], best["g2"], best["ga2"], best["slope"])]
    m = best["m"]
    kept_train = [t for month in train for t in per_month[month]
                  if cell_of(t, m) == best["cell"]]
    print(f"\n## Frozen filter, month by month\n")
    print("| month | phase | kept trades | win rate | net (kept) | total lot | $/lot | "
          "nothing dropped | PF | worst |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for month in months:
        items = per_month[month]
        kept = [t for t in items if cell_of(t, m) == best["cell"]]
        st = stat_block([t["pnl"] for t in kept], sum(t["lot"] for t in kept))
        mixed = [t["pnl"] if cell_of(t, m) == best["cell"] else t["pnl"] * 0.01 / t["lot"]
                 for t in items]
        lots = sum(t["lot"] if cell_of(t, m) == best["cell"] else 0.01 for t in items)
        mx = stat_block(mixed, lots)
        print(f"| {month} | {'train' if month in train else '**test**'} | {st['n']} | "
              f"{st['win_rate']:.1f}% | {hedge.money(st['net'])} | {st['lot']:.2f} | "
              f"${st['per_lot']:,.2f} | {hedge.money(mx['net'])} | "
              f"{hedge.pf_text(mx['pf'])} | {hedge.money(mx['worst'])} |")

    print("\n### Train vs test, one frozen model\n")
    print("| period | model | trades | win rate | margin | net | PF | total loss | worst | "
          "total lot | $/lot |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for period, group in (("train", train), ("**test**", test)):
        for label, kept_only in (("kept cell at engine lot", True),
                                 ("nothing dropped (rejected 0.01)", False)):
            items = [t for month in group for t in per_month[month]
                     if (not kept_only) or cell_of(t, m) == best["cell"]]
            pnls, lots = [], 0.0
            for t in items:
                if cell_of(t, m) == best["cell"]:
                    pnls.append(t["pnl"])
                    lots += t["lot"]
                else:
                    pnls.append(t["pnl"] * 0.01 / t["lot"])
                    lots += 0.01
            st = stat_block(pnls, lots)
            print(f"| {period} | {label} | {st['n']} | {st['win_rate']:.1f}% | "
                  f"{hedge.money(st['avg'])} | {hedge.money(st['net'])} | "
                  f"{hedge.pf_text(st['pf'])} | {hedge.money(st['loss'])} | "
                  f"{hedge.money(st['worst'])} | {st['lot']:.2f} | ${st['per_lot']:,.2f} |")

    print("\n### Accuracy vs sample size — the same search, different trade floors\n")
    print("| floor (train trades) | fits at 100 % | best kept cell | train trades | "
          "train win | train net | test trades | test win | test net | test $/lot |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for floor in [int(x) for x in args.floors.split(",")]:
        pool = []
        for (ma2, g2, ga2, sl), per_month in tagged.items():
            for mm in mults:
                buckets: dict[str, list[dict[str, Any]]] = {}
                for month in train:
                    for item in per_month[month]:
                        buckets.setdefault(cell_of(item, mm), []).append(item)
                for sign, strength in itertools.product(SIGNS, STRENGTHS):
                    cell = f"{sign}|{strength}"
                    items = buckets.get(cell, [])
                    if len(items) < floor:
                        continue
                    st = stat_block([t["pnl"] for t in items],
                                    sum(t["lot"] for t in items))
                    pool.append({"ma2": ma2, "g2": g2, "ga2": ga2, "slope": sl, "m": mm,
                                 "cell": cell, "train": st,
                                 "per_month": per_month})
        if not pool:
            print(f"| {floor} | 0 | — | — | — | — | — | — | — | — |")
            continue
        pool.sort(key=lambda r: (r["train"]["win_rate"], r["train"]["per_lot"]), reverse=True)
        pick = pool[0]
        perfect = sum(1 for r in pool if r["train"]["win_rate"] == 100.0)
        te = [t for month in test for t in pick["per_month"][month]
              if cell_of(t, pick["m"]) == pick["cell"]]
        st = stat_block([t["pnl"] for t in te], sum(t["lot"] for t in te))
        print(f"| {floor} | {perfect}/{len(pool)} | ma2={pick['ma2']} g2={pick['g2']} "
              f"avgG={pick['ga2']} m={pick['m']:g} `{pick['cell']}` | "
              f"{pick['train']['n']} | {pick['train']['win_rate']:.1f}% | "
              f"{hedge.money(pick['train']['net'])} | {st['n']} | {st['win_rate']:.1f}% | "
              f"{hedge.money(st['net'])} | ${st['per_lot']:,.2f} |")

    print("\n### How many candidates hit 100 % in-sample?\n")
    perfect = [c for c in candidates if c["train"]["win_rate"] == 100.0]
    print(f"- candidates with 100.0 % on the training months: **{len(perfect)}** "
          f"(of {len(candidates)})")
    if perfect:
        top = sorted(perfect, key=lambda c: c["train"]["per_lot"], reverse=True)[:5]
        print("\n| ma2 | g2 | avgG | slope | m | kept cell | train trades | train net | $/lot | "
              "test trades | test win rate | test net |")
        print("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for c in top:
            pm = tagged[(c["ma2"], c["g2"], c["ga2"], c["slope"])]
            te = [t for month in test for t in pm[month] if cell_of(t, c["m"]) == c["cell"]]
            st = stat_block([t["pnl"] for t in te], sum(t["lot"] for t in te))
            print(f"| {c['ma2']} | {c['g2']} | {c['ga2']} | {c['slope']} | {c['m']:g} | "
                  f"{c['cell']} | {c['train']['n']} | {hedge.money(c['train']['net'])} | "
                  f"${c['train']['per_lot']:,.2f} | {st['n']} | {st['win_rate']:.1f}% | "
                  f"{hedge.money(st['net'])} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
