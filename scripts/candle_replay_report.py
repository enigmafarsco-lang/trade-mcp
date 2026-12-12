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
    TIMEFRAMES,
    aggregate_ticks,
    discover_local_tick_files,
    load_local_tick_files,
    replay_one_candle,
)

VARIANTS = [
    ("absolute", "bar_extreme"),
    ("absolute", "prior_atr"),
    ("range_ratio", "bar_extreme"),
    ("range_ratio", "prior_atr"),
]


def _fmt(value: object, width: int = 10) -> str:
    if value is None:
        return "-".rjust(width)
    if isinstance(value, float):
        return f"{value:.2f}".rjust(width)
    return str(value).rjust(width)


def main() -> int:
    parser = argparse.ArgumentParser(description="Print one-candle replay results; read-only; ORDERS=0")
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to scan")
    parser.add_argument("--timeframes", nargs="*", default=["M1", "M5", "M15", "M30"],
                        choices=sorted(TIMEFRAMES), help="timeframes to replay")
    parser.add_argument("--body-threshold", type=float, default=1.0)
    parser.add_argument("--body-ratio", type=float, default=0.75)
    parser.add_argument("--min-body", type=float, default=0.5)
    parser.add_argument("--stop-buffer", type=float, default=0.05)
    parser.add_argument("--atr-multiple", type=float, default=1.0)
    parser.add_argument("--speed-filter", action="store_true", help="enable the early-candle speed filter")
    parser.add_argument("--speed-threshold", type=float, default=0.8)
    parser.add_argument("--speed-seconds", type=float, default=15.0)
    parser.add_argument("--hours", default=None,
                        help="comma-separated chart-clock hours to allow entries, e.g. 3,4,15,16,17")
    args = parser.parse_args()
    allowed_hours: set[int] | None = None
    if args.hours:
        try:
            allowed_hours = {int(part) for part in args.hours.split(",") if part.strip()}
        except ValueError:
            parser.error("--hours must be comma-separated integers 0..23")
        if not allowed_hours or any(not 0 <= hour <= 23 for hour in allowed_hours):
            parser.error("--hours must be integers 0..23")

    print("Candle replay report | read-only | ORDERS=0 | real Alpari quotes only")
    paths = discover_local_tick_files(args.home)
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
        allowed_hours=allowed_hours,
    )
    if allowed_hours is not None:
        print(f"HOURS: entries allowed only in chart-clock hours {sorted(allowed_hours)}")

    header = (
        f"{'TF':<5} {'variant':<28} {'trades':>7} {'win%':>7} {'net$':>11} "
        f"{'PF':>7} {'avgW':>8} {'avgL':>8} {'W/L':>6} {'2R+':>6} {'maxDD':>9}"
    )
    print()
    print(header)
    print("-" * len(header))
    for tf in args.timeframes:
        seconds = TIMEFRAMES[tf]
        try:
            candles = aggregate_ticks(ticks, seconds)
        except ValueError as exc:
            print(f"{tf:<5} {exc}")
            continue
        if len(candles) < 16:
            print(f"{tf:<5} not enough complete candles ({len(candles)}); need >= 16")
            continue
        for body_model, stop_model in VARIANTS:
            result = replay_one_candle(candles, body_model=body_model, stop_model=stop_model, **settings)
            s = result["summary"]
            if s["trades"] == 0:
                row = f"{tf:<5} {body_model + ' x ' + stop_model:<28} {0:>7}"
                print(row + " " + " ".join("-".rjust(w) for w in (7, 11, 7, 8, 8, 6, 6, 9)))
                continue
            print(
                f"{tf:<5} {body_model + ' x ' + stop_model:<28} "
                f"{s['trades']:>7} {_fmt(s['win_rate_pct'], 7)} {_fmt(s['net_usd'], 11)} "
                f"{_fmt(s['profit_factor'], 7)} {_fmt(s['avg_win_usd'], 8)} {_fmt(s['avg_loss_usd'], 8)} "
                f"{_fmt(s['avg_win_loss_ratio'], 6)} {s['at_least_2r_count']:>6} {_fmt(s['max_drawdown_usd'], 9)}"
            )

    # Hour-of-day table: when do big M1 candles happen (chart clock of the source).
    m1 = aggregate_ticks(ticks, 60)
    if m1:
        buckets: dict[int, list[float]] = {}
        for candle in m1:
            # raw ts may be epoch seconds or ms-scale; normalise to hour-of-day only when epoch-like
            ts = candle.ts
            if ts > 10_000_000_000:
                ts /= 1000.0
            hour = int((ts % 86_400) // 3600)
            buckets.setdefault(hour, []).append(candle.high - candle.low)
        print()
        print("M1 range by chart-clock hour (top 12 by average range; n = candles):")
        print(f"{'hour':>5} {'n':>7} {'avgRange':>10} {'p90Range':>10}")
        ranked = sorted(buckets.items(), key=lambda kv: -sum(kv[1]) / len(kv[1]))
        for hour, ranges in ranked[:12]:
            ranges.sort()
            avg = sum(ranges) / len(ranges)
            p90 = ranges[int(len(ranges) * 0.9)]
            print(f"{hour:>5} {len(ranges):>7} {avg:>10.3f} {p90:>10.3f}")

    print()
    print("Notes: entry is mid-candle after the body trigger (not on close); buy at ask, sell at bid;")
    print("no stop hit means exit at the last quote of that candle. Spread is charged on every entry.")
    print("The >=2R column counts exits whose realised return was at least 2x initial risk.")
    print("ORDERS=0 | no trading connection | no synthetic quotes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
