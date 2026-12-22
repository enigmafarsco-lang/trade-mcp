"""Build per-month XAUUSD tick CSVs (ts,bid,ask; UTC epoch seconds) from weekly Dukascopy files.

Keeps the last tick per whole second (same rule as the pickle builder in the replay branch)
and filters to the UTC calendar month. Expected counts: Sep 1,495,468; Oct 1,462,473;
Nov 1,637,064; Dec 1,090,008 (partial, ends 2026-12-20).

Usage: python3 research/amir_trades/build_ticks_csv.py /tmp/cfar_cache/weekly /tmp/ticks_csv
"""
import calendar
import gzip
import sys
from pathlib import Path

MONTHS = [(2026, 9), (2026, 10), (2026, 11), (2026, 12)]


def main(weekly_dir, out_dir):
    weekly = sorted(Path(weekly_dir).glob("XAUUSD_*.csv.gz"))
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for y, m in MONTHS:
        lo = calendar.timegm((y, m, 1, 0, 0, 0, 0, 0, 0))
        hi = calendar.timegm((y + (m == 12), 1 if m == 12 else m + 1, 1, 0, 0, 0, 0, 0, 0))
        last = {}  # whole-second -> (ts, bid, ask); later ticks overwrite earlier ones
        for path in weekly:
            with gzip.open(path, "rt") as fh:
                header = fh.readline()
                if "timestamp" not in header:
                    fh.seek(0)
                for line in fh:
                    parts = line.rstrip("\n").split(",")
                    if len(parts) < 3:
                        continue
                    stamp = parts[0].strip()
                    try:
                        date, clock = stamp.split(" ")
                        yy, mm, dd = map(int, date.split("-"))
                        hh, mi, ss = clock.split(":")
                        sec = float(ss)
                        base = calendar.timegm((yy, mm, dd, int(hh), int(mi), 0, 0, 0, 0))
                    except ValueError:
                        continue
                    ts = base + sec
                    if not (lo <= ts < hi):
                        continue
                    ask, bid = float(parts[1]), float(parts[2])
                    last[int(ts)] = (ts, bid, ask)
        out = out_dir / f"{y}-{m:02d}.csv"
        with open(out, "w") as fh:
            fh.write("ts,bid,ask\n")
            for k in sorted(last):
                ts, bid, ask = last[k]
                fh.write(f"{ts:.3f},{bid},{ask}\n")
        print(f"{out}: {len(last)} ticks", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
