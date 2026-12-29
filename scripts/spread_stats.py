"""Median / p90 bid-ask spread per session from the monthly tick CSVs (every Nth tick).

    .venv/bin/python scripts/spread_stats.py [--step 20] [--out reports/spread_stats_2026.md]
"""

from __future__ import annotations

import argparse
import glob
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

# name -> membership test on UTC hour and minute-of-day
SESSIONS = {
    "rollover 21:00-22:30": lambda m: 21 * 60 <= m < 22 * 60 + 30,
    "asia 22:30-07:00": lambda m: m >= 22 * 60 + 30 or m < 7 * 60,
    "london 07:00-13:00": lambda m: 7 * 60 <= m < 13 * 60,
    "ny/overlap 13:00-21:00": lambda m: 13 * 60 <= m < 21 * 60,
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--step", type=int, default=20)
    ap.add_argument("--year", type=int, default=2026)
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    buckets = {k: [] for k in SESSIONS}
    out_path = pathlib.Path(args.out) if args.out else ROOT / "reports" / f"spread_stats_{args.year}.md"
    for path in sorted(glob.glob(str(ROOT / "data" / "ticks" / f"ticks_{args.year}-*.csv"))):
        with open(path, encoding="utf-8") as fh:
            next(fh)
            for i, line in enumerate(fh):
                if i % args.step:
                    continue
                ts_s, bid_s, ask_s = line.rstrip("\n").split(",")
                # ts is epoch seconds; minute-of-day UTC from epoch
                mins = (int(float(ts_s)) // 60) % 1440
                spread = float(ask_s) - float(bid_s)
                for name, test in SESSIONS.items():
                    if test(mins):
                        buckets[name].append(spread)
                        break
    lines = [f"# Spread by session ({args.year} tick data, every {args.step}th tick)", "",
             "| session (UTC) | n | median | p90 | mean |", "|---|---:|---:|---:|---:|"]
    for name, vals in buckets.items():
        vals.sort()
        n = len(vals)
        med = vals[n // 2]
        p90 = vals[int(n * 0.9)]
        mean = sum(vals) / n
        lines.append(f"| {name} | {n} | {med:.3f} | {p90:.3f} | {mean:.3f} |")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
