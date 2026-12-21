#!/usr/bin/env python3
"""Compact, read-only diagnostic for local Alpari XAUUSD_i tick files (no MT5 needed; ORDERS=0)."""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp.candle_replay import (  # noqa: E402
    MAX_LOCAL_TICKS,
    discover_local_tick_files,
    load_local_tick_files,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect discovered local tick files; offline; no MT5 needed; ORDERS=0")
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to scan")
    parser.add_argument("--tick-dir", dest="tick_dirs", action="append", type=Path, default=[],
                        help="scan only this folder (and its symbol subfolders); repeatable")
    parser.add_argument("--tick-file", dest="tick_files", action="append", type=Path, default=[],
                        help="specific tick file(s) to include explicitly; repeatable")
    parser.add_argument("--symbol", default="XAUUSD_i",
                        help="symbol to look for (default XAUUSD_i; pass all to include all s1_ticks symbols)")
    parser.add_argument("--max-ticks", type=int, default=MAX_LOCAL_TICKS,
                        help=f"unique-quote safety cap (default {MAX_LOCAL_TICKS:,}; raise for many months of ticks)")
    args = parser.parse_args()

    sym = None if args.symbol.strip().lower() == "all" else args.symbol.strip()
    explicit = [p.expanduser().resolve() for p in args.tick_files if p.expanduser().is_file()]
    found = explicit + discover_local_tick_files(
        args.home, extra_dirs=args.tick_dirs or None, only_extra_dirs=bool(args.tick_dirs),
        symbol=sym,
    )
    paths = list(dict.fromkeys(found))

    print("Local tick diagnostic | offline file scan (MT5 does NOT need to run) | read-only | ORDERS=0")
    print(f"SYMBOL: {sym or 'all'} | max_ticks cap: {args.max_ticks:,}")

    stats: list[dict] = []
    print(f"FILES DISCOVERED: {len(paths)} file(s) for symbol={sym or 'all'}")
    if not paths:
        print("TICKS: 0 matching files found; no MT5 needed — check --tick-dir <folder> with your s1_ticks files.")
        return 1

    by_dir = Counter(str(p.parent) for p in paths)
    for d, cnt in sorted(by_dir.items())[:12]:
        print(f"DIR: {d}  ->  {cnt} file(s)")
    if len(by_dir) > 12:
        print(f"... and {len(by_dir) - 12} more folders with files")

    try:
        ticks = load_local_tick_files(paths, max_ticks=args.max_ticks, file_stats=stats)
    except ValueError as exc:
        print(f"TICKS: {len(paths)} files found, loading stopped/aborted ({exc})")
        print("HINT: if this mentions the safety limit, run again with a larger cap, e.g. --max-ticks 30000000")
        return 1

    raw_rows = sum(item["quotes"] for item in stats)
    duplicates = sum(item["duplicates"] for item in stats)
    bad_lines = sum(item["bad_lines"] for item in stats)
    usable = sum(bool(item["quotes"]) for item in stats)
    failed = [(Path(item["path"]).name, str(item.get("error") or "")) for item in stats if item.get("error")]
    sample = ticks[::max(1, len(ticks) // 1000)]
    spreads = sorted(tick.ask - tick.bid for tick in sample)
    mean_spread = sum(spreads) / len(spreads) if spreads else 0.0
    med_spread = spreads[len(spreads) // 2] if spreads else 0.0
    print(f"FILES: {usable}/{len(paths)} usable; exact_overlaps_removed={duplicates:,}; malformed_lines_skipped={bad_lines:,}")
    print(f"QUOTES: raw_valid={raw_rows:,}; unique_loaded={len(ticks):,}; spread_mean={mean_spread:.4f}; spread_median={med_spread:.4f} price-units")
    print(f"RANGE: raw_timestamp={ticks[0].ts:.3f} .. {ticks[-1].ts:.3f} (not asserted UTC)")
    if failed:
        print("EMPTY/UNUSABLE FILES (" + str(len(failed)) + "):")
        for name, reason in failed[:12]:
            print(f"  - {name}: {reason}")
        if len(failed) > 12:
            print(f"  ... and {len(failed) - 12} more")
    print("CLOCK: s1_ticks mt5_chart timestamps are not verified UTC; mixing differently-clocked archives can offset streams.")
    print("LIMIT: recorder quotes may be throttled; no quotes are invented.")
    print("ORDERS=0 | MT5 does not need to be open | no synthetic quotes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
