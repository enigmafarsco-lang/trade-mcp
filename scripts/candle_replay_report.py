#!/usr/bin/env python3
"""Read-only CLI report for one-candle Alpari gold research (ORDERS=0).

Discovers the documented local bid/ask tick files, replays the four
body x stop combinations on M1/M5/M15/M30, and prints one compact table
plus an hour-of-day range table. No orders, no synthetic quotes.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp.candle_replay import (  # noqa: E402
    OPTIMIZABLE_PARAMS,
    TIMEFRAMES,
    discover_local_tick_files,
    hour_range_rows,
    load_local_tick_files,
    optimize_settings,
    parse_allowed_times,
    report_matrix,
)


def _fmt(value: object, width: int = 10) -> str:
    if value is None:
        return "-".rjust(width)
    if isinstance(value, float):
        return f"{value:.2f}".rjust(width)
    return str(value).rjust(width)


def main() -> int:
    parser = argparse.ArgumentParser(description="Print one-candle replay results; read-only; ORDERS=0")
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to scan")
    parser.add_argument("--tick-dir", dest="tick_dirs", action="append", type=Path, default=[],
                        help="scan only this folder (and its XAU*/gold subfolders); repeatable")
    parser.add_argument("--timeframes", nargs="*", default=["M1", "M5", "M15", "M30"],
                        choices=sorted(TIMEFRAMES), help="timeframes to replay")
    parser.add_argument("--body-threshold", type=float, default=1.0,
                        help="model-1 body trigger as a multiple of prior ATR14 (default 1.0)")
    parser.add_argument("--body-ratio", type=float, default=0.75)
    parser.add_argument("--min-body", type=float, default=0.5,
                        help="model-2 minimum body as a multiple of prior ATR14 (default 0.5)")
    parser.add_argument("--stop-buffer", type=float, default=0.05)
    parser.add_argument("--atr-multiple", type=float, default=1.0)
    parser.add_argument("--speed-filter", action="store_true", help="enable the early-candle speed filter")
    parser.add_argument("--speed-threshold", type=float, default=0.8)
    parser.add_argument("--speed-seconds", type=float, default=15.0)
    parser.add_argument("--hours", default=None,
                        help="chart-clock time filter: H, H:MM or H:MM-H:MM items, e.g. 3,4,15:30-17:00")
    parser.add_argument("--max-entry-pct", type=float, default=100.0,
                        help="refuse new entries after this %% of the candle (100 = off; needs full settings)")
    parser.add_argument("--confirm-ticks", type=int, default=0,
                        help="require the body to stay beyond the threshold for N consecutive quotes (0 = off)")
    parser.add_argument("--entry-delay", type=float, default=0.0,
                        help="seconds after candle open before new entries are allowed (0 = off)")
    parser.add_argument("--opt", action="append", default=[], metavar="KEY=V1,V2",
                        help="optimizable grid parameter (repeatable), e.g. --opt body_threshold=0.5,0.75,1.0")
    parser.add_argument("--objective", choices=["net", "pf", "two_r"], default="net",
                        help="optimizer ranking objective (default net)")
    parser.add_argument("--min-trades", type=int, default=10,
                        help="optimizer: ignore rows with fewer trades (default 10)")
    parser.add_argument("--min-days", type=int, default=0,
                        help="optimizer: ignore rows whose trades all sit on fewer days (anti one-day overfit; 0 = off)")
    parser.add_argument("--time-budget", type=float, default=0.0,
                        help="optimizer: stop after N seconds and rank the tested subset (0 = off)")
    parser.add_argument("--max-replays", type=int, default=800,
                        help="optimizer: hard cap on unique replays (default 800)")
    parser.add_argument("--top", type=int, default=20,
                        help="optimizer: how many ranked rows to print (default 20)")
    args = parser.parse_args()
    allowed_windows: list[tuple[int, int]] | None = None
    if args.hours:
        try:
            allowed_windows = parse_allowed_times(args.hours)
        except ValueError as exc:
            parser.error(str(exc))

    print("Candle replay report | read-only | ORDERS=0 | real Alpari quotes only")
    paths = discover_local_tick_files(
        args.home, extra_dirs=args.tick_dirs or None, only_extra_dirs=bool(args.tick_dirs),
    )
    if not paths:
        print("TICKS: 0 files found in the documented locations; no synthetic data used.")
        print("Expected: ~/trade-mcp-live/logs/s1_ticks_XAUUSD_i_*.jsonl and siblings.")
        return 1
    stats: list[dict] = []
    try:
        ticks = load_local_tick_files(paths, file_stats=stats)
    except ValueError as exc:
        print(f"TICKS: {len(paths)} files found, none usable ({exc})")
        return 1

    duplicates = sum(item["duplicates"] for item in stats)
    bad_lines = sum(item["bad_lines"] for item in stats)
    sample = ticks[::max(1, len(ticks) // 1000)]
    spreads = sorted(tick.ask - tick.bid for tick in sample)
    mean_spread = sum(spreads) / len(spreads)
    p50 = spreads[len(spreads) // 2]
    p90 = spreads[int(len(spreads) * 0.9)]
    print(f"FILES: {len(paths)} | unique quotes: {len(ticks):,} | overlaps removed: {duplicates:,} | bad lines skipped: {bad_lines:,}")
    print(f"RANGE: raw ts {ticks[0].ts:.3f} .. {ticks[-1].ts:.3f} (chart clock, not asserted UTC)")
    print(f"SPREAD: mean={mean_spread:.4f}  p50={p50:.4f}  p90={p90:.4f} price-units")

    settings = dict(
        body_threshold=args.body_threshold,
        body_ratio=args.body_ratio,
        min_body=args.min_body,
        stop_buffer=args.stop_buffer,
        atr_multiple=args.atr_multiple,
        speed_filter_enabled=args.speed_filter,
        minimum_speed=args.speed_threshold,
        speed_window_seconds=args.speed_seconds,
        allowed_windows=allowed_windows,
        max_entry_pct=args.max_entry_pct,
        confirm_ticks=args.confirm_ticks,
        min_entry_delay_seconds=args.entry_delay,
    )
    if allowed_windows is not None:
        window_text = ", ".join(
            f"{start // 60:02d}:{start % 60:02d}-{end // 60:02d}:{end % 60:02d}"
            for start, end in allowed_windows
        )
        print(f"HOURS: entries allowed only in chart-clock windows [{window_text}]")

    if args.opt:
        grid: dict[str, list] = {}
        for item in args.opt:
            if "=" not in item:
                parser.error(f"--opt expects KEY=V1,V2 (got {item!r})")
            key, _, raw_values = item.partition("=")
            key = key.strip()
            if key not in OPTIMIZABLE_PARAMS:
                parser.error(
                    f"--opt key {key!r} is not optimizable; choose one of: "
                    f"{', '.join(sorted(OPTIMIZABLE_PARAMS))}"
                )
            values = []
            for part in raw_values.split(","):
                part = part.strip()
                if not part:
                    continue
                if key == "speed_filter_enabled":
                    low = part.lower()
                    if low in {"true", "1", "on"}:
                        values.append(True)
                    elif low in {"false", "0", "off"}:
                        values.append(False)
                    else:
                        parser.error(f"--opt {key} accepts true/false (got {part!r})")
                else:
                    try:
                        values.append(int(part))
                    except ValueError:
                        try:
                            values.append(float(part))
                        except ValueError:
                            parser.error(f"--opt {key} has non-numeric value {part!r}")
            if not values:
                parser.error(f"--opt {key} has no values")
            grid[key] = values
        print(
            f"OPTIMIZE: {len(grid)} parameter(s) ticked "
            f"({', '.join(sorted(grid))}) | objective={args.objective} | min_trades={args.min_trades} "
            f"| min_days={args.min_days} | timeframes={','.join(args.timeframes)}"
        )
        result = optimize_settings(
            ticks,
            timeframes=args.timeframes,
            grid=grid,
            base=settings,
            objective=args.objective,
            min_trades=args.min_trades,
            min_days=args.min_days,
            top=args.top,
            max_replays=args.max_replays,
            time_budget_seconds=(args.time_budget or None),
        )
        print(
            f"OPTIMIZE: {result['combos']} combo(s) x {len(result['timeframes'])} timeframe(s) -> "
            f"{result['unique_replays']} unique replay(s) in {result['elapsed_seconds']}s "
            f"| matched rows: {result['matched']}"
        )
        if result.get("partial"):
            print(
                f"OPTIMIZE: TIME BUDGET hit - {result['tested_combos']}/{result['combos']} combos tested; "
                "the ranking covers that subset only (stable random order)."
            )
        for err in result["errors"]:
            print(f"OPTIMIZE: skipped {err['tf']}: {err['error']}")
        print()
        header = (
            f"{'#':>3} {'TF':<5} {'params':<52} {'variant':<26} {'trades':>7} {'days':>5} "
            f"{'win%':>7} {'net$':>11} {'PF':>7} {'2R+':>6} {'maxDD':>9}"
        )
        print(header)
        print("-" * len(header))
        for rank, row in enumerate(result["rows"], start=1):
            params = " ".join(f"{k}={v}" for k, v in row["params"].items())
            label = row["body_model"] + " x " + row["stop_model"]
            print(
                f"{rank:>3} {row['tf']:<5} {params:<52} {label:<26} {row['trades']:>7} "
                f"{_fmt(row.get('days_with_trades'), 5)} "
                f"{_fmt(row['win_rate_pct'], 7)} {_fmt(row['net_usd'], 11)} "
                f"{_fmt(row['profit_factor'], 7)} {row['at_least_2r_count']:>6} "
                f"{_fmt(row['max_drawdown_usd'], 9)}"
            )
        if not result["rows"]:
            print("(no combo reached --min-trades/--min-days; lower them or widen the grid)")
        print()
        print("Paste this ranked table back for the optimum to be chosen and explained.")
        print("ORDERS=0 | no trading connection | no synthetic quotes")
        return 0

    rows = report_matrix(ticks, timeframes=args.timeframes, settings=settings)

    header = (
        f"{'TF':<5} {'variant':<28} {'trades':>7} {'days':>5} {'win%':>7} {'net$':>11} "
        f"{'PF':>7} {'avgW':>8} {'avgL':>8} {'W/L':>6} {'2R+':>6} {'maxDD':>9}"
    )
    print()
    print(header)
    print("-" * len(header))
    for row in rows:
        if "error" in row:
            print(f"{row['tf']:<5} {row['error']}")
            continue
        label = row["body_model"] + " x " + row["stop_model"]
        if row["trades"] == 0:
            empty = f"{row['tf']:<5} {label:<28} {0:>7}"
            print(empty + " " + " ".join("-".rjust(w) for w in (5, 7, 11, 7, 8, 8, 6, 6, 9)))
            continue
        print(
            f"{row['tf']:<5} {label:<28} "
            f"{row['trades']:>7} {_fmt(row.get('days_with_trades'), 5)} "
            f"{_fmt(row['win_rate_pct'], 7)} {_fmt(row['net_usd'], 11)} "
            f"{_fmt(row['profit_factor'], 7)} {_fmt(row['avg_win_usd'], 8)} {_fmt(row['avg_loss_usd'], 8)} "
            f"{_fmt(row['avg_win_loss_ratio'], 6)} {row['at_least_2r_count']:>6} {_fmt(row['max_drawdown_usd'], 9)}"
        )

    # Hour-of-day table: when do big M1 candles happen (chart clock of the source).
    hour_rows = hour_range_rows(ticks)
    if hour_rows:
        print()
        print("M1 range by chart-clock hour (top 12 by average range; n = candles):")
        print(f"{'hour':>5} {'n':>7} {'avgRange':>10} {'p90Range':>10}")
        for entry in hour_rows:
            print(f"{entry['hour']:>5} {entry['n']:>7} {entry['avg_range']:>10.3f} {entry['p90_range']:>10.3f}")

    print()
    print("Notes: entry is mid-candle after the body trigger (not on close); buy at ask, sell at bid;")
    print("no stop hit means exit at the last quote of that candle. Spread is charged on every entry.")
    print("Body thresholds are multiples of prior ATR14 (not fixed dollars): 1.0 = body >= one prior ATR.")
    print("Speed filter (if enabled) measures trailing N-quote momentum at the entry moment.")
    print("The >=2R column counts exits whose realised return was at least 2x initial risk.")
    print("ORDERS=0 | no trading connection | no synthetic quotes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
