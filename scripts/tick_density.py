#!/usr/bin/env python3
"""Tick density and median spread per month -- is the data the same all year?

Every model turned positive in November and December and negative before it. Two
different entry models behaving the same way points at the feed, not the market: a
logger change, a denser recording, a different spread sample. This prints the raw
facts per month so the "good months" can be checked before any model is believed.

Usage:
    python3 scripts/tick_density.py --logs-dir data_ticks --symbol NAS100_i
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path


def _safe_symbol(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _files(logs_dir: Path, symbol: str) -> list[str]:
    token = _safe_symbol(symbol)
    out: set[str] = set()
    for pattern in (f"*{token}_*.jsonl", f"*{token}_*.jsonl.gz"):
        out |= set(glob.glob(str(logs_dir / pattern)))
        out |= set(glob.glob(str(logs_dir / "**" / pattern), recursive=True))
    return sorted(f for f in out if not f.endswith(".done"))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="data_ticks")
    p.add_argument("--symbol", required=True)
    p.add_argument("--sample", type=int, default=20, help="parse every Nth line for the spread (default 20)")
    args = p.parse_args(argv)

    files = _files(Path(args.logs_dir).expanduser(), args.symbol)
    if not files:
        print(f"no files matched {args.symbol}")
        return 1

    per_month: dict[str, dict[str, float]] = defaultdict(lambda: {"days": 0.0, "ticks": 0.0, "spreads": []})
    per_hour: dict[int, int] = defaultdict(int)
    for name in files:
        found = re.search(r"(\d{4}-\d{2}-\d{2})", Path(name).name)
        if not found:
            continue
        month = found.group(1)[:7]
        bucket = per_month[month]
        bucket["days"] += 1
        opener = gzip.open if name.endswith(".gz") else open
        n = 0
        try:
            with opener(name, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    n += 1
                    if n % max(1, args.sample) != 0:
                        continue
                    try:
                        row = json.loads(line)
                        bid = float(row["bid"])
                        ask = float(row["ask"])
                        ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if ask >= bid > 0:
                        bucket["spreads"].append(ask - bid)
                        if ts > 0:
                            per_hour[int((ts % 86400) // 3600)] += max(1, args.sample)
        except OSError:
            continue
        bucket["ticks"] += n

    if not per_month:
        print("no dated files found")
        return 1

    print(f"\n{args.symbol}\n")
    print("| ماه | فایل (روز) | تیک | تیک در روز | اسپرد میانه |")
    print("|---|---|---|---|---|")
    for month in sorted(per_month):
        b = per_month[month]
        days = int(b["days"])
        ticks = int(b["ticks"])
        spread = statistics.median(b["spreads"]) if b["spreads"] else 0.0
        print(f"| {month} | {days} | {ticks:,} | {ticks // max(1, days):,} | {spread:.3f} |")

    if per_hour:
        print("\n**ساعت‌های واقعی فید (ساعت سرور، همان مبنای سشن):**\n")
        print("| ساعت | تیک (تقریبی) |")
        print("|---|---|")
        for hour in sorted(per_hour):
            print(f"| {hour:02d} | {per_hour[hour]:,} |")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
