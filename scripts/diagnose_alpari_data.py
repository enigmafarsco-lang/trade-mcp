#!/usr/bin/env python3
"""Compact, read-only diagnostic for locally documented Alpari XAUUSD_i tick files."""
from __future__ import annotations

import argparse
import gzip
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp.candle_replay import discover_local_tick_files, parse_ticks  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect discovered Alpari bid/ask tick files; ORDERS=0")
    parser.add_argument("--home", type=Path, default=Path.home(), help="home directory to scan")
    args = parser.parse_args()
    paths = discover_local_tick_files(args.home)
    m1_candidates = [
        Path("/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files/xauusd_m1_year.csv"),
        args.home / "xauusd_m1_year.csv",
    ]
    m1_files = [path for path in m1_candidates if path.is_file()]
    print("Alpari XAUUSD_i local-data diagnostic | read-only | ORDERS=0")
    for path in m1_files:
        print(f"OHLC_ONLY {path} | candle data; cannot validate intrabar trigger/stop order")
    if not paths:
        print("DISCOVERED: 0 bid/ask tick files")
        print("RESULT: no intrabar-eligible tick path matched; no synthetic data used")
        return 1

    good = 0
    total_ticks = 0
    spreads: list[float] = []
    for path in paths:
        try:
            opener = gzip.open if path.suffix.lower() == ".gz" else open
            with opener(path, "rt", encoding="utf-8-sig") as stream:
                ticks = parse_ticks(stream.read(), path.name.removesuffix(".gz"))
            good += 1
            total_ticks += len(ticks)
            spreads.extend(t.ask - t.bid for t in ticks[::max(1, len(ticks) // 1000)])
            print(f"OK  {path} | quotes={len(ticks):,} | first={ticks[0].ts:.3f} last={ticks[-1].ts:.3f}")
        except (OSError, UnicodeError, ValueError) as exc:
            print(f"BAD {path} | {str(exc).splitlines()[0][:180]}")
    if good:
        avg_spread = sum(spreads) / len(spreads)
        print(f"SUMMARY: files_ok={good}/{len(paths)} quotes={total_ticks:,} sampled_spread_mean={avg_spread:.5f} price-units")
        print("CLOCK: raw timestamps preserved; s1_ticks_* mt5_chart labels are NOT verified UTC. Export DST offset caveat applies.")
        print("LIMIT: recorded/throttled quotes are not continuous raw ticks; M1 OHLC cannot verify intrabar order.")
        print("ORDERS=0 | no trading connection | no synthetic quotes")
        return 0
    print("RESULT: no usable bid/ask tick file; no synthetic data used")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
