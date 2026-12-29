"""Run the four XAUUSD engines over datasets/3month.csv and print/write a report.

    .venv/bin/python scripts/run_engines.py [--csv datasets/3month.csv] [--spread 0.25]
                                             [--out reports/engines_backtest.md]

Offline only. No orders are sent. Results are in USD per 1 oz (0.01 lot on XAUUSD).
"""

from __future__ import annotations

import argparse
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.engines import DEFAULT_TF, ENGINES, backtest, load_m1_csv  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(ROOT / "datasets" / "3month.csv"))
    ap.add_argument("--spread", type=float, default=0.25)
    ap.add_argument("--out", default=str(ROOT / "reports" / "engines_backtest.md"))
    args = ap.parse_args()

    bars = load_m1_csv(args.csv)
    lines = [
        "# XAUUSD engine backtest (offline)",
        "",
        f"Data: `{pathlib.Path(args.csv).name}` - {len(bars):,} M1 bars, "
        f"UTC {bars[0].ts} to {bars[-1].ts}. Spread charged per trade: {args.spread}.",
        "Fill: next bar open. Stop first if both touched in one bar. ATR(14) stop 1.5x, target 2R.",
        "Not financial advice. Not a live-trading result.",
        "",
        "## All-hours, default timeframe per engine",
        "",
        "| engine | TF | trades | win % | net pts | avg pts | PF | max DD pts |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    detail: list[str] = []
    for eng in ENGINES:
        tf = DEFAULT_TF[eng]
        res = backtest(bars, eng, tf, spread=args.spread)
        s = res.summary()
        lines.append(
            f"| {eng} | {tf} | {s['trades']} | {s['win_rate']} | {s['net_points']} | "
            f"{s['avg_points']} | {s['profit_factor']} | {s['max_drawdown_points']} |"
        )
        detail.append(f"### {eng} ({tf}) by entry month")
        detail.append("")
        detail.append("| month | trades | win % | net pts |")
        detail.append("|---|---:|---:|---:|")
        for m, v in res.by_month().items():
            detail.append(f"| {m} | {v['trades']} | {v['win_rate']} | {v['net_points']} |")
        detail.append("")

    lines += ["", "## Monthly breakdown", ""] + detail

    lines += ["## London + New York session only (07:00-20:00 UTC)", "",
              "| engine | TF | trades | win % | net pts | PF |", "|---|---|---:|---:|---:|---:|"]
    for eng in ENGINES:
        tf = DEFAULT_TF[eng]
        s = backtest(bars, eng, tf, spread=args.spread, session_utc=(7, 20)).summary()
        lines.append(f"| {eng} | {tf} | {s['trades']} | {s['win_rate']} | {s['net_points']} | {s['profit_factor']} |")

    text = "\n".join(lines) + "\n"
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
