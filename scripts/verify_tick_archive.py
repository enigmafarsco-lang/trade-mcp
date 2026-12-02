#!/usr/bin/env python3
"""Verify 1-second tick archive integrity over a time window (read-only).

For every s1_ticks_<SYM>_*.jsonl file under --logs-dir, checks the ticks whose
timestamps fall inside [start, end) and reports, per symbol:

  rows            — ticks in window
  coverage        — rows vs expected ~1 tick/sec over the window (%)
  first / last    — time span actually covered
  max_gap_s       — longest silence between consecutive ticks
  gap_count       — number of gaps longer than --max-gap seconds
  frozen_run_max  — longest run of identical (bid, ask) pairs
  bad_rows        — unparseable / non-finite / bid<=0 / ask<bid / negative spread
  out_of_order    — rows whose ts went backwards
  spr_max_%       — worst spread%% of mid price in window

Use it to prove whether the recorder was alive all night (e.g. 22:00 -> 08:00
Tehran) — if coverage is ~100% the system was up and recording; any long gap or
frozen stretch shows exactly when it stopped. Read-only: never writes to the
logs directory, never touches MT5.

Example (on the machine that records logs/):
  python3 scripts/verify_tick_archive.py \
      --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs \
      --start '2026-11-30 18:30' --end '2026-12-01 04:30' --max-gap 60
(times are UTC; 22:00/08:00 Tehran == 18:30Z / 04:30Z)
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

TICK_FILE_RE = __import__("re").compile(r"^s1_ticks_(.+?)_\d{8}")


def _parse_utc(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", required=True, type=Path)
    ap.add_argument("--start", required=True, help="'YYYY-MM-DD HH:MM' UTC")
    ap.add_argument("--end", required=True, help="'YYYY-MM-DD HH:MM' UTC")
    ap.add_argument("--max-gap", type=float, default=60.0, help="gap threshold seconds (default 60)")
    ap.add_argument("--max-rows", type=int, default=6_000_000, help="safety cap per file")
    args = ap.parse_args()

    logs_dir: Path = args.logs_dir.expanduser()
    if not logs_dir.is_dir():
        print(f"logs-dir not found: {logs_dir}", file=sys.stderr)
        return 2
    t0, t1 = _parse_utc(args.start), _parse_utc(args.end)
    if not t1 > t0:
        print("--end must be after --start", file=sys.stderr)
        return 2
    window_s = t1 - t0
    print(f"window: {args.start} .. {args.end} UTC  ({window_s:.0f}s)\n")

    files = [p for p in sorted(logs_dir.glob("s1_ticks_*.jsonl")) if TICK_FILE_RE.match(p.name) and p.stat().st_size]
    if not files:
        print(f"no s1_ticks_*.jsonl under {logs_dir}", file=sys.stderr)
        return 2

    hdr = f"{'symbol':<16} {'rows':>8} {'cov%':>6} {'maxGap_s':>8} {'gaps>60s':>8} {'frozenMax':>9} {'bad':>5} {'oor':>5} {'sprMax%':>8}  first..last (UTC)"
    print(hdr)
    total_rows = 0
    any_symbol = 0
    fully_covered = 0
    for p in files:
        sym = TICK_FILE_RE.match(p.name).group(1)
        rows = 0
        first = last = None
        prev_ts = None
        max_gap = 0.0
        gap_count = 0
        frozen_run = 0
        frozen_max = 0
        prev_q = None
        bad = 0
        oor = 0
        spr_max = 0.0
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if rows >= args.max_rows:
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                        ts = float(r["ts"]); bid = float(r["bid"]); ask = float(r["ask"])
                    except Exception:
                        bad += 1
                        continue
                    if not (t0 <= ts < t1):
                        continue
                    if not (math.isfinite(ts) and math.isfinite(bid) and math.isfinite(ask)) or bid <= 0 or ask < bid:
                        bad += 1
                        continue
                    if first is None:
                        first = ts
                    if prev_ts is not None:
                        if ts < prev_ts:
                            oor += 1
                        else:
                            gap = ts - prev_ts
                            if gap > max_gap:
                                max_gap = gap
                            if gap > args.max_gap:
                                gap_count += 1
                    if prev_q == (bid, ask):
                        frozen_run += 1
                        if frozen_run > frozen_max:
                            frozen_max = frozen_run
                    else:
                        frozen_run = 1
                        prev_q = (bid, ask)
                    mid = 0.5 * (bid + ask)
                    if mid > 0:
                        spr_pct = (ask - bid) / mid * 100.0
                        if spr_pct > spr_max:
                            spr_max = spr_pct
                    prev_ts = ts
                    last = ts
                    rows += 1
        except OSError as e:
            print(f"{sym:<16} ERROR: {e}")
            continue
        if rows == 0:
            continue
        any_symbol += 1
        total_rows += rows
        cov = rows / window_s * 100.0
        if cov >= 90.0:
            fully_covered += 1
        f_s = datetime.fromtimestamp(first, tz=timezone.utc).strftime("%m-%d %H:%M:%S") if first else "-"
        l_s = datetime.fromtimestamp(last, tz=timezone.utc).strftime("%m-%d %H:%M:%S") if last else "-"
        print(f"{sym:<16} {rows:>8} {cov:>6.1f} {max_gap:>8.1f} {gap_count:>8} {frozen_max:>9} {bad:>5} {oor:>5} {spr_max:>8.4f}  {f_s}..{l_s}")

    print(f"\nsymbols with ticks in window: {any_symbol}   fully covered (>=90%): {fully_covered}   total ticks: {total_rows}")
    print("expected ~1 tick per second per symbol if the recorder stayed up the whole window.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
