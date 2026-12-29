#!/usr/bin/env python3
"""Tag any engine's trades with the gradient filter (keep ``neg|strong``).

Give it the trades of whatever engine you are testing (a CSV with ``entry_ts`` and,
optionally, ``pnl``; epoch seconds, UTC) and the 1-second quotes, and it prints/writes one
row per trade with the cell of the gradient at its entry and whether the filter keeps it.

    # the filter itself, in words and numbers
    python scripts/gradient_filter_tag.py --describe

    # tag a CSV: entry_ts,pnl  ->  adds month, avgG, slope, ref, sign, abs_rel, cell, kept
    python scripts/gradient_filter_tag.py --trades my_engine.csv --out tagged.csv \
        --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka --months 2026-08 2026-09

    # same thing straight from the basket engine's own trades
    python scripts/gradient_filter_tag.py --basket --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import chart_bars, gradient_filter  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402


def month_of(trade: dict[str, Any]) -> str:
    """``YYYY-MM`` of a trade: its ``date`` when it has one, else from ``entry_ts``."""
    date = str(trade.get("date") or "")
    if date:
        return date[:7]
    stamp = float(trade.get("entry_ts") or 0.0)
    return datetime.fromtimestamp(stamp, tz=timezone.utc).strftime("%Y-%m") if stamp else ""


def bars_to_rows(bars: dict[str, Any]) -> list[tuple[int, float, float, float, float, float]]:
    m0 = int(bars["m0"])
    out = []
    for i in range(len(bars["C"])):
        close = bars["C"][i]
        if not (close == close):
            continue
        out.append((int((m0 + i) * 60), float(bars["O"][i]), float(bars["H"][i]),
                    float(bars["L"][i]), float(close), float(bars["N"][i])))
    return out


def read_trades(path: Path) -> list[dict[str, Any]]:
    trades: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            entry = row.get("entry_ts") or row.get("ts") or row.get("entry")
            if entry in (None, ""):
                continue
            trades.append({"entry_ts": float(entry),
                           "pnl": float(row.get("pnl") or 0.0),
                           "date": row.get("date") or ""})
    return trades


def main() -> int:
    ap = argparse.ArgumentParser(description="Tag trades with the gradient filter")
    ap.add_argument("--describe", action="store_true", help="print the filter and exit")
    ap.add_argument("--trades", default=None, help="CSV with entry_ts[,pnl]")
    ap.add_argument("--basket", action="store_true", help="use the basket engine's trades")
    ap.add_argument("--tick-dir", default=None, help="folder of daily tick files")
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--out", default=None, help="write the tagged CSV here")
    ap.add_argument("--ma2", type=int, default=gradient_filter.FILTER_PARAMS["ma2_n"])
    ap.add_argument("--g2", type=int, default=gradient_filter.FILTER_PARAMS["g2_n"])
    ap.add_argument("--avg", type=int, default=gradient_filter.FILTER_PARAMS["ga2_w"])
    ap.add_argument("--slope", type=int, default=gradient_filter.FILTER_PARAMS["slope_n"])
    ap.add_argument("--ref", choices=("trailing", "month"), default="trailing")
    ap.add_argument("--keep", default=gradient_filter.KEEP_CELL,
                    help="cell to keep, e.g. neg|strong or pos|weak")
    args = ap.parse_args()

    if args.describe or (not args.trades and not args.basket):
        print(gradient_filter.describe())
        if not args.describe:
            print("\n(pass --trades FILE or --basket to tag real trades)")
        return 0
    if not args.tick_dir:
        raise SystemExit("--tick-dir is required to tag trades")

    tick_dir = Path(args.tick_dir)
    months = args.months or sorted({p.name.rsplit("_", 1)[-1][:7] for p in
                                    tick_dir.glob("*_*.jsonl.gz")})
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg,
              "slope_n": args.slope, "ref": args.ref}

    all_trades = read_trades(Path(args.trades)) if args.trades else []
    rows: list[dict[str, Any]] = []
    for month in months:
        files = sorted(tick_dir.glob(f"*_{month}-*.jsonl.gz"))
        if not files:
            print(f"… no ticks for {month}", file=sys.stderr)
            continue
        ts, bid, ask = basket.load_points(files)
        if args.basket:
            bars = chart_bars.build_bars(bars_to_rows(basket.minute_bars(ts, bid, ask)))
            month_trades = [t for t in basket.simulate(bars, {})
                            if str(t["date"])[:7] == month]
        else:
            month_trades = [t for t in all_trades if month_of(t) in ("", month)]
        month_trades = [t for t in month_trades if month_of(t) in ("", month)]
        rows.extend(gradient_filter.tag(month_trades, ts, bid, ask, params))
        print(f"… {month}: {len(month_trades)} trades tagged", file=sys.stderr)

    for row in rows:
        row["kept"] = gradient_filter.is_kept(row, args.keep)
    summary = gradient_filter.summarise(rows)
    print(f"\n## {gradient_filter.describe()}\n")
    print("| cell | trades | net pnl | kept |")
    print("|---|---|---|---|")
    for cell, data in summary["cells"].items():
        print(f"| {cell.replace('|', '·')} | {data['n']} | {data['pnl']:+,.2f} | "
              f"{'✅' if data['kept'] else ''} |")
    print(f"\nkept: {summary['kept']['n']} trades, {summary['kept']['pnl']:+,.2f} · "
          f"dropped: {summary['dropped']['n']} trades, {summary['dropped']['pnl']:+,.2f}")

    if args.out:
        fields = ["month", "date", "entry_ts", "pnl", "grad", "slope", "abs_mean",
                  "sign", "abs_rel", "cell", "kept"]
        with Path(args.out).open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        print(f"\n… wrote {len(rows)} rows to {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
