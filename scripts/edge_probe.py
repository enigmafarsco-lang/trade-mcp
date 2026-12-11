#!/usr/bin/env python3
"""Does the price continue or revert? A bar-level answer, before any new entry rule.

Both entry models in this repo are trend-following (pullback continuation, supertrend
flip) and both lost every month for six months. Rather than tune them again, measure
the market itself: after a move of one minute, how often does the next move keep the
same sign? A symbol that reverts more than it continues cannot pay a trend entry, no
matter how the stop is set.

Usage:
    python3 scripts/edge_probe.py --symbol NAS100_i --from 2026-06-01 --to 2026-12-10
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def _safe_symbol(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _files(logs_dir: Path, symbol: str, day_from: str, day_to: str) -> list[str]:
    token = _safe_symbol(symbol)
    out: set[str] = set()
    for pattern in (f"*{token}_*.jsonl", f"*{token}_*.jsonl.gz"):
        out |= set(glob.glob(str(logs_dir / pattern)))
        out |= set(glob.glob(str(logs_dir / "**" / pattern), recursive=True))
    kept = []
    for name in sorted(out):
        if name.endswith(".done"):
            continue
        if day_from or day_to:
            day = Path(name).name
            stamp = ""
            for chunk in day.replace(".gz", "").split("_"):
                if len(chunk) >= 10 and chunk[4] == "-" and chunk[:4].isdigit():
                    stamp = chunk[:10]
                    break
            if day_from and stamp and stamp < day_from:
                continue
            if day_to and stamp and stamp > day_to:
                continue
        kept.append(name)
    return kept


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="data_ticks")
    p.add_argument("--symbol", required=True)
    p.add_argument("--from", dest="day_from", default="")
    p.add_argument("--to", dest="day_to", default="")
    p.add_argument("--by-month", action="store_true",
                   help="one row per month: spread, average move and continuation")
    p.add_argument("--horizon", type=int, default=5, help="horizon for --by-month (default 5m)")
    args = p.parse_args(argv)

    files = _files(Path(args.logs_dir).expanduser(), args.symbol, args.day_from, args.day_to)
    if not files:
        print("no files matched")
        return 1

    closes: dict[int, float] = {}
    spreads: list[float] = []
    month_spreads: dict[str, list[float]] = defaultdict(list)
    for name in files:
        opener = gzip.open if name.endswith(".gz") else open
        try:
            with opener(name, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                        bid = float(row["bid"])
                        ask = float(row["ask"])
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if bid <= 0 or ask < bid:
                        continue
                    closes[int(ts // 60)] = 0.5 * (bid + ask)  # close of the M1 bar
                    spreads.append(ask - bid)
                    month_spreads[datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")].append(ask - bid)
        except OSError:
            continue

    minutes = sorted(closes)
    if len(minutes) < 500:
        print(f"only {len(minutes)} M1 bars -- not enough")
        return 1

    def _runs(minute_keys: list[int]) -> list[list[float]]:
        """Keep contiguous runs only, so a weekend gap is not read as a move."""
        runs: list[list[float]] = []
        cur: list[float] = []
        for i, m in enumerate(minute_keys):
            if i and m - minute_keys[i - 1] > 3:
                if len(cur) > 30:
                    runs.append(cur)
                cur = []
            cur.append(closes[m])
        if len(cur) > 30:
            runs.append(cur)
        return runs

    def _stats(runs: list[list[float]], spread_med: float, horizon: int
               ) -> tuple[float, float, float]:
        same = total = 0
        moves: list[float] = []
        for run in runs:
            for i in range(len(run) - horizon):
                step = run[i + horizon] - run[i]
                if step == 0:
                    continue
                nxt = run[i + horizon + 1] - run[i + horizon] if i + horizon + 1 < len(run) else 0.0
                if nxt != 0:
                    total += 1
                    same += 1 if (step > 0) == (nxt > 0) else 0
                moves.append(abs(step))
        cont = 100.0 * same / total if total else 0.0
        avg_move = statistics.mean(moves) if moves else 0.0
        ratio = avg_move / spread_med if spread_med else 0.0
        return cont, avg_move, ratio

    if args.by_month:
        print(f"\n{args.symbol}: move and continuation per month (horizon {args.horizon}m)\n")
        print(f"| ماه | سشن | کندل M1 | اسپرد | حرکت @{args.horizon}m | حرکت÷اسپرد | ادامه |")
        print("|---|---|---|---|---|---|---|")
        by_month: dict[str, list[int]] = defaultdict(list)
        for m in minutes:
            by_month[datetime.fromtimestamp(m * 60, tz=timezone.utc).strftime("%Y-%m")].append(m)
        for month in sorted(by_month):
            keys = by_month[month]
            runs_m = _runs(keys)
            sp = statistics.median(month_spreads[month]) if month_spreads[month] else 0.0
            cont, move, ratio = _stats(runs_m, sp, args.horizon)
            print(f"| {month} | {len(runs_m)} | {len(keys)} | {sp:.3f} | {move:.3f} | "
                  f"{ratio:.1f}× | {cont:.1f}% |")
        return 0

    runs = _runs(minutes)

    spread_med = statistics.median(spreads) if spreads else 0.0
    print(f"\n{args.symbol}: {len(minutes):,} M1 bars in {len(runs)} sessions · median spread {spread_med:.3f}\n")
    print("| افق (دقیقه) | ادامه (٪) | برگشت (٪) | میانگین حرکت | حرکت ÷ اسپرد |")
    print("|---|---|---|---|---|")

    for horizon in (1, 5, 15, 30):
        cont, avg_move, ratio = _stats(runs, spread_med, horizon)
        print(
            f"| {horizon} | {cont:.1f}% | {100.0 - cont:.1f}% | {avg_move:.3f} | {ratio:.1f}× |"
        )
    print(
        "\n> ادامه بالای ۵۰٪ یعنی روند تکرار می‌شود؛ زیر ۵۰٪ یعنی برگشت. "
        "«حرکت ÷ اسپرد» باید از ۱ بیشتر باشد وگرنه هزینهٔ معامله از خودِ حرکت بزرگ‌تر است.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
