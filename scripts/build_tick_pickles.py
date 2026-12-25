"""Build month tick pickles (trade_mcp.candle_replay.Tick lists) from weekly CSVs.

Usage:
  .venv/bin/python scripts/build_tick_pickles.py \
    --weekly-dirs /tmp/cfar_cache/weekly --month 2026-09 --out /tmp/sep_ticks.pkl
Multiple --weekly-dirs allowed. Rows are filtered to the UTC calendar month.
"""
from __future__ import annotations

import argparse
import calendar
import gzip
import pickle
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def build(weekly_dirs: list[str], year: int, month: int, per_second: bool = False) -> list:
    from trade_mcp.candle_replay import Tick

    lo = calendar.timegm((year, month, 1, 0, 0, 0, 0, 0, 0))
    hi = calendar.timegm((year + (month == 12), 1 if month == 12 else month + 1, 1, 0, 0, 0, 0, 0, 0))
    files = sorted({p for d in weekly_dirs for p in Path(d).glob("XAUUSD_*.csv.gz")})
    ticks = []
    day_cache: dict[str, float] = {}
    for path in files:
        with gzip.open(path, "rt") as fh:
            header = fh.readline()
            if "timestamp" not in header:
                fh.seek(0)
            for line in fh:
                parts = line.split(",")
                if len(parts) < 3:
                    continue
                stamp = parts[0]
                day = stamp[:10]
                base = day_cache.get(day)
                if base is None:
                    y, m, d = int(day[:4]), int(day[5:7]), int(day[8:10])
                    if (y, m) not in {(year, month)} and not (lo <= calendar.timegm((y, m, d, 0, 0, 0, 0, 0, 0)) < hi):
                        day_cache[day] = -1.0
                        continue
                    base = calendar.timegm((y, m, d, 0, 0, 0, 0, 0, 0))
                    day_cache[day] = float(base)
                if base < 0:
                    continue
                try:
                    hh = int(stamp[11:13]); mm = int(stamp[14:16]); ss = float(stamp[17:])
                    ts = base + hh * 3600 + mm * 60 + ss
                    ask = float(parts[1])
                    bid = float(parts[2])
                except ValueError:
                    continue
                if lo <= ts < hi:
                    if per_second and ticks and int(ticks[-1].ts) == int(ts):
                        ticks[-1] = Tick(ts=ts, bid=bid, ask=ask)  # last tick in the second wins
                    else:
                        ticks.append(Tick(ts=ts, bid=bid, ask=ask))
        print(f"[build] {path.name}: cumulative ticks={len(ticks)}", flush=True)
    ticks.sort(key=lambda t: t.ts)
    return ticks


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--weekly-dirs", nargs="+", required=True)
    ap.add_argument("--month", required=True, help="YYYY-MM")
    ap.add_argument("--out", required=True)
    ap.add_argument("--per-second", action="store_true", help="keep last tick per whole second (matches earlier pickles)")
    args = ap.parse_args(argv)
    y, m = int(args.month[:4]), int(args.month[5:7])
    ticks = build(args.weekly_dirs, y, m, per_second=args.per_second)
    Path(args.out).write_bytes(pickle.dumps(ticks, protocol=4))
    if ticks:
        print(f"[write] {args.out}: {len(ticks)} ticks {ticks[0].ts:.0f}..{ticks[-1].ts:.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
