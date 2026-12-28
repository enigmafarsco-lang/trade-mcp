#!/usr/bin/env python3
"""Grid over the gradient windows: two training months, the rest is the test.

Protocol (the only one used here):

1. the basket engine runs over the whole 7-month window once,
2. «فیلتر علی» is **learnt on the first two months only** (`--train 2`): the cells of
   the gradient (sign of ``avgG`` × stronger/weaker than the month's running average
   ``|avgG|``, no look-ahead) are scored on those two months, the best cell keeps a lot
   and every other cell is dropped,
3. the remaining months are **test** — nothing from them is used to pick the cell,

and for every (MA2 window, gradient averaging window) pair the same three variants are
reported: the optimised model with no filter (flat 0.1 lot), the filter with a flat
0.1 lot, and the filter with its own lots. Each cell shows the number of trades, the
win rate, the margin per trade and the net profit.

    python scripts/ali_grid_report.py \
        --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12 \
        --ma2 200,860 --avg 1000,1500,2000,2500,3000
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import ali_filter, basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402


def money(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value >= 0 else "−"
    return f"{sign}${abs(value):,.2f}"


def pf_text(value: float | None) -> str:
    if value is None or value > 99:
        return "∞"
    return f"{value:.2f}"


def bars_to_rows(bars: dict[str, Any]) -> list[tuple[int, float, float, float, float, float]]:
    m0 = int(bars["m0"])
    out = []
    for i in range(len(bars["C"])):
        close = bars["C"][i]
        if not (close == close):          # NaN gap
            continue
        out.append((int((m0 + i) * 60), float(bars["O"][i]), float(bars["H"][i]),
                    float(bars["L"][i]), float(close), float(bars["N"][i])))
    return out


def month_files(tick_dir: Path, month: str) -> list[Path]:
    files = sorted(tick_dir.glob(f"*_{month}-*.jsonl.gz"))
    if not files:
        raise SystemExit(f"{tick_dir}: no tick files for {month}")
    return files


def load_months(tick_dir: Path, months: list[str]):
    data: dict[str, tuple[Any, Any, Any]] = {}
    rows_all = []
    for month in months:
        files = month_files(tick_dir, month)
        ts, bid, ask = basket.load_points(files)
        bars = basket.minute_bars(ts, bid, ask)
        rows = bars_to_rows(bars)
        data[month] = (ts, bid, ask)
        rows_all.extend(rows)
        print(f"… {month}: {len(ts):,} ticks · {len(rows):,} minutes", file=sys.stderr)
    return data, rows_all


def run_config(month_data, trades, months, train_count, params) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for month in months:
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        ts, bid, ask = month_data[month]
        cells = basket_gradient.month_relative_features(
            month_trades, ts, bid, ask, {**params, "ref": "trailing"})
        for trade, cell in zip(month_trades, cells["rows"]):
            rows.append({"date": trade["date"], "pnl": float(trade["pnl"]),
                         "legs": trade.get("legs", 1), "grad": cell.get("grad"),
                         "slope": cell.get("slope"), "sign": cell.get("sign"),
                         "abs_rel": cell.get("abs_rel"),
                         "slope_sign": cell.get("slope_sign")})
    return ali_filter.plan_train(rows, {"rule": "cells", "keep": 1, "min_wr": 0.0,
                                        "max_lot": 0.15, "train_count": train_count})


def lots_text(stats: dict[str, Any]) -> str:
    info = stats.get("lots") or {}
    if not info:
        return "—"
    values = info.get("values") or []
    if len(values) <= 1:
        return f"{info.get('avg', 0):.2f}"
    return f"{values[0]:.2f}–{values[-1]:.2f} (avg {info.get('avg', 0):.2f})"


def line(stats: dict[str, Any]) -> str:
    """One cell of the comparison: trades, win rate, net, PF, total loss, total lot."""
    return (f"{stats['n']} · {stats['win_rate']:.1f}% · {money(stats['net'])} · "
            f"PF {pf_text(stats.get('profit_factor'))} · "
            f"loss {money(-float(stats.get('gross_loss') or 0.0))} · "
            f"lot {stats.get('total_lot', 0):.2f}")


def main() -> int:
    ap = argparse.ArgumentParser(description="MA2/avg grid: 2 months train, rest test")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--ma2", default="200,860")
    ap.add_argument("--avg", default="1000,1500,2000,2500,3000")
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--detail", action="store_true", help="per-month table of the first config")
    args = ap.parse_args()

    tick_dir = Path(args.tick_dir)
    months = list(args.months)
    month_data, rows_all = load_months(tick_dir, months)
    all_bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(all_bars, {})
    print(f"… engine: {basket.count_bars(all_bars):,} bars · {len(trades)} baskets",
          file=sys.stderr)

    ma2_list = [int(x) for x in str(args.ma2).split(",") if x.strip()]
    avg_list = [int(x) for x in str(args.avg).split(",") if x.strip()]
    results: list[dict[str, Any]] = []
    first: dict[str, Any] | None = None
    for ma2 in ma2_list:
        for avg in avg_list:
            params = {"ma2_n": ma2, "g2_n": args.g2, "ga2_w": avg, "slope_n": args.slope}
            plan = run_config(month_data, trades, months, args.train, params)
            if "error" in plan:
                print(f"… {ma2}/{avg}: {plan['error']}", file=sys.stderr)
                continue
            cell = next((c for c in plan["cells"] if c["lot"] > 0), {})
            results.append({"ma2": ma2, "avg": avg, "cell": cell.get("key", "—"),
                            "lot": cell.get("lot", 0.0),
                            "train": plan["phases"]["train"], "test": plan["phases"]["test"],
                            "plan": plan})
            if first is None:
                first = plan
            print(f"… ma2 {ma2} · avg {avg}: kept {cell.get('key')} "
                  f"(train {cell.get('n')} baskets, avg {money(cell.get('avg'))})",
                  file=sys.stderr)

    print("\n## Grid — filter learnt on the first "
          f"{args.train} months ({', '.join(months[:args.train])}), tested on "
          f"{', '.join(months[args.train:])}\n")
    print("| MA2 | avg | model | trades | win rate | margin | net | PF | total loss | worst loss | total lot |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for res in results:
        name = f"MA2 {res['ma2']} · avg {res['avg']}"
        kept = f" ({res['cell'].replace('|', '·')})"
        for key, label in (("base", "no filter"), ("fixed", "filter · flat 0.1"),
                           ("var", "filter · variable lot")):
            st = res["test"][key]
            print(f"| {name} | {label}{kept if key != 'base' else ''} | {st['n']} | "
                  f"{st['win_rate']:.1f}% | {money(st['avg'])} | {money(st['net'])} | "
                  f"{pf_text(st.get('profit_factor'))} | "
                  f"{money(-float(st.get('gross_loss') or 0.0))} | "
                  f"{money(st.get('worst'))} | {st.get('total_lot', 0):.2f} "
                  f"({lots_text(st)}) |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")

    if args.detail and first:
        print("\n## Per month — first configuration\n")
        print("| month | phase | no filter | filter · flat 0.1 | filter · variable lot |")
        print("|---|---|---|---|---|")
        print("| | | trades · win rate · net · PF · total loss · total lot | | |")
        for m in first["monthly"]:
            print(f"| {m['month']} | {'train' if m['phase'] == 'train' else '**test**'} | "
                  f"{line(m['base'])} | {line(m['fixed'])} | {line(m['var'])} |")
        print(f"| **test total** | — | {line(first['phases']['test']['base'])} | "
              f"{line(first['phases']['test']['fixed'])} | "
              f"{line(first['phases']['test']['var'])} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
