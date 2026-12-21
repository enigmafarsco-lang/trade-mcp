#!/usr/bin/env python3
"""Compact, read-only diagnostic for locally documented Alpari XAUUSD_i tick files."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp.candle_replay import (  # noqa: E402
    discover_local_tick_files,
    load_local_tick_files,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect discovered Alpari bid/ask ticks; ORDERS=0")
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to scan")
    parser.add_argument("--tick-dir", dest="tick_dirs", action="append", type=Path, default=[],
                        help="scan only this folder (and its XAU*/gold subfolders); repeatable")
    args = parser.parse_args()
    paths = discover_local_tick_files(
        args.home, extra_dirs=args.tick_dirs or None, only_extra_dirs=bool(args.tick_dirs),
    )
    m1_candidates = [
        Path("/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files/xauusd_m1_year.csv"),
        args.home / "xauusd_m1_year.csv",
    ]
    m1_files = [path for path in m1_candidates if path.is_file()]
    stats: list[dict] = []
    print("Alpari XAUUSD_i diagnostic | read-only | ORDERS=0")
    if m1_files:
        print(f"M1_CSV: {len(m1_files)} found (OHLC only; not intrabar eligible)")
    if not paths:
        print("TICKS: 0 files found; no synthetic data used")
        return 1
    try:
        ticks = load_local_tick_files(paths, file_stats=stats)
    except ValueError as exc:
        print(f"TICKS: {len(paths)} files found, none usable ({exc})")
        return 1

    raw_rows = sum(item["quotes"] for item in stats)
    duplicates = sum(item["duplicates"] for item in stats)
    bad_lines = sum(item["bad_lines"] for item in stats)
    usable = sum(bool(item["quotes"]) for item in stats)
    failed = [Path(item["path"]).name for item in stats if item.get("error")]
    sample = ticks[::max(1, len(ticks) // 1000)]
    mean_spread = sum(tick.ask - tick.bid for tick in sample) / len(sample)
    print(f"FILES: {usable}/{len(paths)} usable; exact_overlaps_removed={duplicates:,}; malformed_lines_skipped={bad_lines:,}")
    print(f"QUOTES: raw_valid={raw_rows:,}; unique_loaded={len(ticks):,}; spread_sample_mean={mean_spread:.5f} price-units")
    print(f"RANGE: raw_timestamp={ticks[0].ts:.3f} .. {ticks[-1].ts:.3f} (not asserted UTC)")
    if failed:
        print("SKIPPED: " + ", ".join(failed[:8]) + (" …" if len(failed) > 8 else ""))
    print("CLOCK: s1_ticks mt5_chart timestamps are not verified UTC; export DST-offset caveat applies.")
    print("LIMIT: recorder quotes may be throttled; no quotes are invented; M1 OHLC cannot resolve intrabar order.")
    print("ORDERS=0 | no trading connection | no synthetic quotes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
