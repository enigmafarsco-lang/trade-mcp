"""Build a calendar-year XAUUSD dataset from weekly Dukascopy tick CSV.gz files.

    .venv/bin/python scripts/build_tick_dataset.py SRC_DIR [--year 2026]

Outputs (all under data/, which is gitignored):
  data/ticks/ticks_YYYY-MM.csv   ts,bid,ask  last tick per whole second (UTC month)
  data/m1/XAUUSD_YYYY_M1_mid.csv  3month.csv format; OHLC of mid=(bid+ask)/2 per UTC minute
  data/m1/spread_by_hour.json     mean/median-ish spread (ask-bid) per UTC hour, all months

Ticks are read in file order; the script asserts timestamps never go backwards.
"""

from __future__ import annotations

import argparse
import calendar
import gzip
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("--year", type=int, default=2026)
    args = ap.parse_args()
    year = args.year
    files = sorted(pathlib.Path(args.src).glob(f"XAUUSD_{year}_w*.csv.gz"))
    if not files:
        sys.exit("no weekly files found")

    tick_dir = ROOT / "data" / "ticks"
    m1_dir = ROOT / "data" / "m1"
    tick_dir.mkdir(parents=True, exist_ok=True)
    m1_dir.mkdir(parents=True, exist_ok=True)

    m1_path = m1_dir / f"XAUUSD_{year}_M1_mid.csv"
    m1_fh = open(m1_path, "w", encoding="utf-8", newline="\n")  # noqa: SIM115 (closed below)
    m1_fh.write("ts,datetime,open,high,low,close,\n")

    cur_month = None
    tick_fh = None
    tick_last = None  # (second_key, ts, bid, ask)
    minute_key = None
    minute_ts = 0
    o = h = lo = c = 0.0
    last_ts_str = ""
    total = 0
    minutes = 0
    spread_sum = [0.0] * 24
    spread_n = [0] * 24
    ticks_per_month: dict[str, int] = {}
    month_seconds: dict[str, int] = {}

    def flush_tick() -> None:
        nonlocal tick_last
        if tick_last is not None and tick_fh is not None:
            _, ts, bid, ask = tick_last
            tick_fh.write(f"{ts:.3f},{bid},{ask}\n")
            key = tick_last[0][:7]
            month_seconds[key] = month_seconds.get(key, 0) + 1
        tick_last = None

    def flush_minute() -> None:
        nonlocal minutes
        if minute_key is None:
            return
        dt = minute_key  # 'YYYY-MM-DD HH:MM'
        date, clock = dt.split(" ")
        hh = int(clock[:2])
        mm = clock[3:5]
        m1_fh.write(
            f"{minute_ts},{date},{hh % 12 or 12}:{mm}:00 {'AM' if hh < 12 else 'PM'},"
            f"{o:.3f},{h:.3f},{lo:.3f},{c:.3f},\n"
        )
        minutes += 1

    def open_month(month_key: str) -> None:
        nonlocal tick_fh
        if tick_fh is not None:
            tick_fh.close()
        tick_fh = open(tick_dir / f"ticks_{month_key}.csv", "w", encoding="utf-8", newline="\n")  # noqa: SIM115
        tick_fh.write("ts,bid,ask\n")

    for path in files:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            header = fh.readline()
            if "timestamp" not in header:
                fh.seek(0)
            for line in fh:
                parts = line.split(",", 3)
                if len(parts) < 3:
                    continue
                s = parts[0]
                if s < last_ts_str:
                    raise SystemExit(f"timestamps go backwards at {s} in {path.name}")
                last_ts_str = s
                if not s.startswith(f"{year}-"):
                    continue
                ask = float(parts[1])
                bid = float(parts[2])
                mkey = s[:16]
                month_key = s[:7]
                if month_key != cur_month:
                    flush_tick()
                    flush_minute()
                    minute_key = None
                    cur_month = month_key
                    open_month(month_key)
                    ticks_per_month[month_key] = 0
                ticks_per_month[month_key] += 1
                total += 1
                hour = int(s[11:13])
                spread_sum[hour] += ask - bid
                spread_n[hour] += 1

                mid = (bid + ask) * 0.5
                if mkey != minute_key:
                    flush_minute()
                    minute_key = mkey
                    y, mo, d = int(s[0:4]), int(s[5:7]), int(s[8:10])
                    minute_ts = calendar.timegm((y, mo, d, hour, int(s[14:16]), 0, 0, 0, 0))
                    o = h = lo = c = mid
                else:
                    if mid > h:
                        h = mid
                    if mid < lo:
                        lo = mid
                    c = mid

                skey = s[:19]
                sec = calendar.timegm((int(s[0:4]), int(s[5:7]), int(s[8:10]), hour, int(s[14:16]), int(s[17:19]), 0, 0, 0)) + int(s[20:23] or 0) / 1000.0
                if tick_last is None or tick_last[0] != skey:
                    flush_tick()
                tick_last = (skey, sec, bid, ask)
    flush_tick()
    flush_minute()
    m1_fh.close()
    if tick_fh is not None:
        tick_fh.close()

    spread_hour = {
        f"{h:02d}": {"n": spread_n[h], "mean_spread": round(spread_sum[h] / spread_n[h], 4)}
        for h in range(24) if spread_n[h]
    }
    (m1_dir / f"spread_by_hour_{year}.json").write_text(
        json.dumps({"ticks": total, "m1_bars": minutes, "by_utc_hour": spread_hour,
                    "ticks_per_month": ticks_per_month, "seconds_kept_per_month": month_seconds},
                   indent=2),
        encoding="utf-8",
    )
    print(f"ticks={total} m1_bars={minutes} months={len(ticks_per_month)}")


if __name__ == "__main__":
    main()
