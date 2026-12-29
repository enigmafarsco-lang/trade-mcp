#!/usr/bin/env python3
"""Two hedges in parallel, and positions may stay open for two days.

Building on «فیلتر + هج» (sections ۳۲.۲۷/۳۲.۳۲), this run asks three things at once:

* **both directions at the same time** — every rejected basket gets a hedge in the
  **average-gradient slope direction** *and* a second hedge in the **opposite direction of
  the basket**, opened together (both one second after the basket entry),
* **two days of room** — the hedge search window is 48 h instead of six hours, and the
  basket's own time stop can also be raised to 48 h (``--basket-days``), so a position is
  not force-closed at the end of the session,
* the exit of every hedge follows either the **change of the gradient value**
  (``grad_delta:3``, the rule chosen in ۳۲.۲۷) or the **slope flip**, whichever variant the
  training months prefer.

Nothing is dropped: rejected baskets keep trading at the engine lot, the hedges are extra.
Hedge lots, plan and exit rule are chosen on the **training months only**, then the winner is
applied unchanged to the unseen months.

    python scripts/ali_hedge_parallel.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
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

from trade_mcp import basket_gradient, chart_bars, gradient_filter  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402
import ali_hedge_report as hedge  # noqa: E402

OUNCES = 100.0
SPREAD = 0.30          # $/oz round turn — Alpari Standard, no commission
TWO_DAYS = 2 * 86400


def hedge_pnl(direction: int, px_in: float, px_out: float, lot: float) -> float:
    return direction * (px_out - px_in) * lot * OUNCES - SPREAD * lot * OUNCES


def build_hedge(ts_list, mid, avg, slope, run_abs, idx: int, direction: int, lot: float,
                rule: str, k: float, horizon: int) -> dict[str, Any]:
    """One hedge: entry one tick after ``idx``, exit by ``rule`` inside the horizon."""
    n = len(ts_list)
    i_in = min(idx + 1, n - 1)
    i_end = min(bisect_right(ts_list, ts_list[i_in] + horizon), n) - 1
    px_in = float(mid[i_in])
    a0 = avg[idx]
    a0 = None if a0 != a0 else float(a0)
    s0 = slope[idx]
    scale = float(run_abs[idx]) if idx < len(run_abs) else 0.0
    j_out, why = i_end, "horizon"
    if i_end > i_in:
        lo, hi = i_in + 1, i_end + 1
        if rule.startswith("grad_delta") and a0 is not None and scale > 0:
            hit = np.abs(avg[lo:hi] - a0) >= k * scale
        else:                                     # slope flip
            seg = slope[lo:hi]
            hit = np.zeros(len(seg), dtype=bool)
            if s0 == s0:
                valid = ~np.isnan(seg)
                hit[valid] = (seg[valid] > 0) != (s0 > 0)
        if hit.any():
            j_out, why = lo + int(np.argmax(hit)), rule
    px_out = float(mid[j_out])
    return {"pnl": hedge_pnl(direction, px_in, px_out, lot), "lot": lot,
            "entry_ts": int(ts_list[i_in]), "exit_ts": int(ts_list[j_out]),
            "entry_px": px_in, "exit_px": px_out, "why": why,
            "minutes": (int(ts_list[j_out]) - int(ts_list[i_in])) / 60.0}


def main() -> int:
    ap = argparse.ArgumentParser(description="Parallel hedges, two-day holding")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--basket-days", default="0.2,2",
                    help="basket time stop in days (0.2 = the engine's 300 minutes)")
    ap.add_argument("--plans", default="slope@0.01,opp@0.01,both@0.01,slope@0.05,opp@0.05,"
                                       "both@0.05,slope@0.01+opp@0.05")
    ap.add_argument("--rules", default="grad_delta:3,slope_flip")
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--cell", default=gradient_filter.KEEP_CELL)
    args = ap.parse_args()

    months = list(args.months)
    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    all_bars = chart_bars.build_bars(rows_all)
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}
    series: dict[str, dict[str, Any]] = {}
    for month in months:
        avg, slope = basket_gradient.gradient_series(month_data[month][1],
                                                     month_data[month][2], params)
        series[month] = {"avg": avg, "slope": slope, "run_abs": hedge.running_abs(avg),
                         "mid": np.asarray([(float(b) + float(a)) / 2.0
                                            for b, a in zip(month_data[month][1],
                                                            month_data[month][2])])}
    train_months, test_months = months[:args.train], months[args.train:]

    plans = []
    for spec in str(args.plans).split(","):
        legs = []
        for part in spec.strip().split("+"):
            side, lot = part.split("@")
            if side == "both":            # one hedge each way, opened together
                legs.append(("slope", float(lot)))
                legs.append(("opp", float(lot)))
            else:
                legs.append((side, float(lot)))
        plans.append({"name": spec.strip(), "legs": legs})
    rules = [r.strip() for r in str(args.rules).split(",") if r.strip()]
    basket_stops = [max(1, int(float(d) * 1440)) for d in str(args.basket_days).split(",")]

    results = []
    for time_stop in basket_stops:
        trades = basket.simulate(all_bars, {"time_stop": time_stop})
        print(f"… basket time stop {time_stop} min · {len(trades)} baskets",
              file=sys.stderr)
        prepared: dict[str, dict[str, Any]] = {}
        for month in months:
            month_trades = [t for t in trades if str(t["date"])[:7] == month]
            rows = gradient_filter.tag(month_trades, month_data[month][0],
                                       month_data[month][1], month_data[month][2],
                                       {**params, "ref": "trailing"})
            kept, rejected = [], []
            for trade, row in zip(month_trades, rows):
                item = {"trade": trade, "row": row,
                        "idx": bisect_right([float(x) for x in month_data[month][0]],
                                            int(trade["entry_ts"])) - 1}
                (kept if row["cell"] == args.cell else rejected).append(item)
            prepared[month] = {"kept": kept, "rejected": rejected, "rows": rows}

        for plan in plans:
            for rule in rules:
                k = 3.0
                hedge_rows: dict[str, list[dict[str, Any]]] = {m: [] for m in months}
                for month in months:
                    data = prepared[month]
                    ser = series[month]
                    ts_list = [float(x) for x in month_data[month][0]]
                    for item in data["rejected"]:
                        idx = item["idx"]
                        s0 = ser["slope"][idx]
                        slope_dir = 1 if (s0 == s0 and s0 > 0) else -1
                        basket_dir = 1 if int(item["trade"]["dir"]) > 0 else -1
                        for side, lot in plan["legs"]:
                            direction = slope_dir if side == "slope" else -basket_dir
                            got = build_hedge(ts_list, ser["mid"], ser["avg"], ser["slope"],
                                              ser["run_abs"], idx, direction, lot, rule, k,
                                              TWO_DAYS)
                            hedge_rows[month].append(got)
                st_tr = hedge.stats([h["pnl"] for m in train_months
                                     for h in hedge_rows[m]])
                results.append({"time_stop": time_stop, "plan": plan["name"], "rule": rule,
                                "hedges": hedge_rows, "train": st_tr,
                                "prepared": prepared, "trades": trades})
                print(f"… stop {time_stop} · {plan['name']} · {rule}: train "
                      f"{st_tr['n']} hedges {hedge.money(st_tr['net'])}", file=sys.stderr)

    results.sort(key=lambda r: r["train"]["net"], reverse=True)
    print(f"\n## Choosing on {', '.join(train_months)} — parallel hedges, two-day window\n")
    print("| basket time stop | hedge plan | exit rule | hedges | win rate | train net | "
          "median hold |")
    print("|---|---|---|---|---|---|---|")
    for row in results[:10]:
        holds = sorted(h["minutes"] for m in train_months for h in row["hedges"][m])
        median = holds[len(holds) // 2] if holds else 0.0
        print(f"| {row['time_stop']} min | {row['plan']} | {row['rule']} | "
              f"{row['train']['n']} | {row['train']['win_rate']:.1f}% | "
              f"{hedge.money(row['train']['net'])} | {median:.0f} min |")
    best = results[0]
    print(f"\n… winner: basket stop {best['time_stop']} min · {best['plan']} · "
          f"{best['rule']}", file=sys.stderr)

    prepared = best["prepared"]
    print(f"\n## Winner on the unseen months ({', '.join(test_months)}): basket stop "
          f"{best['time_stop']} min · hedges {best['plan']} · exit {best['rule']}\n")
    print("| month | phase | no filter | filter (drop) | filter + parallel hedges | "
          "hedges alone |")
    print("|---|---|---|---|---|---|")

    def cell(p):
        st = hedge.stats(p)
        return (f"{len(p)} · {st['win_rate']:.1f}% · {hedge.money(st['net'])} · "
                f"PF {hedge.pf_text(st['pf'])}")

    for month in months:
        data = prepared[month]
        allp = [float(i["trade"]["pnl"]) for i in data["kept"] + data["rejected"]]
        keptp = [float(i["trade"]["pnl"]) for i in data["kept"]]
        hp = [h["pnl"] for h in best["hedges"][month]]
        print(f"| {month} | {'train' if month in train_months else '**test**'} | "
              f"{cell(allp)} | {cell(keptp)} | {cell(allp + hp)} | {cell(hp)} |")

    test_hedges = [h for m in test_months for h in best["hedges"][m]]
    lot_hedges = sum(h["lot"] for h in test_hedges)
    print(f"\n### Unseen months pooled\n")
    print("| model | trades | win rate | margin | net | PF | total loss | worst | total lot |")
    print("|---|---|---|---|---|---|---|---|---|")
    hedge_pnls = [h["pnl"] for h in test_hedges]
    rows = [("no filter · all baskets", [float(i["trade"]["pnl"]) for m in test_months
                                         for i in prepared[m]["kept"] + prepared[m]["rejected"]],
             sum(0.1 * max(1, int(i["trade"].get("legs") or 1)) for m in test_months
                 for i in prepared[m]["kept"] + prepared[m]["rejected"])),
            ("filter · drop (kept only)", [float(i["trade"]["pnl"]) for m in test_months
                                           for i in prepared[m]["kept"]],
             sum(0.1 * max(1, int(i["trade"].get("legs") or 1)) for m in test_months
                 for i in prepared[m]["kept"])),
            ("filter + parallel hedges",
             [float(i["trade"]["pnl"]) for m in test_months
              for i in prepared[m]["kept"] + prepared[m]["rejected"]] + hedge_pnls,
             sum(0.1 * max(1, int(i["trade"].get("legs") or 1)) for m in test_months
                 for i in prepared[m]["kept"] + prepared[m]["rejected"]) + lot_hedges),
            ("the hedges alone", hedge_pnls, lot_hedges)]
    for label, pnls, lot in rows:
        st = hedge.stats(pnls)
        print(f"| {label} | {st['n']} | {st['win_rate']:.1f}% | {hedge.money(st['avg'])} | "
              f"{hedge.money(st['net'])} | {hedge.pf_text(st['pf'])} | "
              f"{hedge.money(-st['gross_loss'])} | {hedge.money(st['worst'])} | {lot:.2f} |")
    holds = sorted(h["minutes"] for h in test_hedges)
    if holds:
        print(f"\nhedge hold: median {holds[len(holds) // 2]:.0f} min · "
              f"p90 {holds[int(len(holds) * 0.9)]:.0f} min · "
              f"max {holds[-1]:.0f} min · closed by horizon "
              f"{sum(1 for h in test_hedges if h['why'] == 'horizon')}/{len(test_hedges)}")

    print(f"\n### Slope leg vs opposite leg vs both — basket stop {best['time_stop']} min\n")
    print("| hedge plan | exit rule | train hedges | train net | test hedges | test win | "
          "test net | test $/lot |")
    print("|---|---|---|---|---|---|---|---|")
    for row in results:
        if row["time_stop"] != best["time_stop"]:
            continue
        tr = row["train"]
        te = hedge.stats([h["pnl"] for m in test_months for h in row["hedges"][m]])
        te_lot = sum(h["lot"] for m in test_months for h in row["hedges"][m])
        per_lot = te["net"] / te_lot if te_lot else 0.0
        print(f"| {row['plan']} | {row['rule']} | {tr['n']} | {hedge.money(tr['net'])} | "
              f"{te['n']} | {te['win_rate']:.1f}% | {hedge.money(te['net'])} | "
              f"${per_lot:,.2f} |")

    print("\n### Basket time stop — pooled on the unseen months\n")
    print("| basket time stop | model | trades | win rate | net | total lot | $/lot |")
    print("|---|---|---|---|---|---|---|")
    seen: set[int] = set()
    for row in results:
        if row["time_stop"] in seen:
            continue
        seen.add(row["time_stop"])
        prep = row["prepared"]
        for label, items in (
                ("no filter · all baskets",
                 [i for m in test_months for i in prep[m]["kept"] + prep[m]["rejected"]]),
                ("filter · kept only",
                 [i for m in test_months for i in prep[m]["kept"]])):
            pnls = [float(i["trade"]["pnl"]) for i in items]
            lot = sum(0.1 * max(1, int(i["trade"].get("legs") or 1)) for i in items)
            st = hedge.stats(pnls)
            per_lot = st["net"] / lot if lot else 0.0
            print(f"| {row['time_stop']} min | {label} | {st['n']} | "
                  f"{st['win_rate']:.1f}% | {hedge.money(st['net'])} | {lot:.2f} | "
                  f"${per_lot:,.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
