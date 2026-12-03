#!/usr/bin/env python3
"""Write a SYNTHETIC ``s1_ticks_<SYM>_<YYYYMMDD>.jsonl`` tape for harness tests only.

This is **not market evidence**. It exists so ``audit_entry_exit_latency.py`` can be
exercised (and regression-tested) on a machine that does not hold the owner's real
recordings. The prices are a seeded random walk with a trend leg, a pullback and a
recorder silence; nothing here is calibrated to a broker.

Row shape matches what the V5.16 workers write, so the deployed loader accepts it:
  {"ts": <chart label>, "bid": ..., "ask": ..., "ts_basis": "mt5_chart",
   "received_ts_utc": ..., "m1": {...}}
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


def build_rows(
    *,
    symbol: str,
    start: datetime,
    seconds: int,
    seed: int = 7,
    start_price: float = 3600.0,
    spread: float = 0.40,
    step_sec: int = 1,
    silence: tuple[int, int] | None = None,
    phase_min: int = 60,
) -> list[dict]:
    rng = random.Random(seed)
    rows: list[dict] = []
    price = start_price
    for i in range(0, seconds, step_sec):
        t = start + timedelta(seconds=i)
        # trend up for 25 min, pull back for 6 min, chop, then trend again
        phase = (i // 60) % max(7, int(phase_min))
        up = max(4, int(0.42 * phase_min))
        down = max(up + 2, int(0.52 * phase_min))
        drift = 0.055 if phase < up else (-0.09 if phase < down else 0.004 * rng.uniform(-1, 1))
        price += drift + rng.gauss(0.0, 0.06)
        bid = round(price, 2)
        ask = round(bid + spread, 2)
        if silence and silence[0] <= i < silence[1]:
            continue
        ts = t.timestamp()
        rows.append(
            {
                "ts": ts,
                "bid": bid,
                "ask": ask,
                "ts_basis": "mt5_chart",
                "received_ts_utc": ts + 0.05,
                "symbol": symbol,
            }
        )
    return rows


def write_tape(path: Path, rows: list[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="write a synthetic tick tape (tests only, not market data)")
    ap.add_argument("--out", type=Path, required=True, help="output directory (a logs/ style folder)")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--day", default="2026-12-02")
    ap.add_argument("--hours", type=float, default=8.0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--start-price", type=float, default=3600.0)
    ap.add_argument("--silence-min", type=int, default=7, help="minutes of recorder silence, 0 = none")
    ap.add_argument("--silence-at", type=int, default=90, help="minute index where silence starts")
    args = ap.parse_args(argv)

    day = datetime.strptime(args.day, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    seconds = int(args.hours * 3600)
    silence = (args.silence_at * 60, (args.silence_at + args.silence_min) * 60) if args.silence_min else None
    rows = build_rows(
        symbol=args.symbol,
        start=day,
        seconds=seconds,
        seed=args.seed,
        start_price=args.start_price,
        silence=silence,
    )
    name = f"s1_ticks_{args.symbol.replace(' ', '_')}_{date.fromisoformat(args.day):%Y%m%d}.jsonl"
    n = write_tape(args.out / name, rows)
    print(f"wrote {n} synthetic rows -> {args.out / name}")
    print("WARNING: synthetic random walk for harness tests; never use these numbers as evidence.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
