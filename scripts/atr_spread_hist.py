#!/usr/bin/env python3
"""What gate value actually bites: the ATR/spread distribution of a symbol's M5 bars.

The M5 engine refuses to enter while ``ATR < min_atr_spread_mult * spread``
(default 1.35). Raising that number only changes anything if the symbol's bars
actually sit near it; MICRON's ATR/spread turned out to be ~2.6 at the median,
so 2.5 and 3.0 removed one trade each and the whole "cost gate" test was inert.

This script measures the distribution from the raw ticks, so the next gate value
is chosen from data instead of guessed:

    PYTHONPATH=src python3 scripts/atr_spread_hist.py --symbol "NAS100_i"
    PYTHONPATH=src python3 scripts/atr_spread_hist.py --symbol "MICRON TECH CFD_i" --gates 1.35,3,5,8

It builds 300s bars from the ticks (mid = (bid+ask)/2, last tick of each second),
computes Wilder ATR(10) on closed bars, and prints:

  * percentiles of ATR / spread per bar,
  * how many bars survive each candidate gate.

The ratio is scale-free: both ATR and spread are divided by the same
``price_scale`` inside the engine, so the real-price ratio is the engine's ratio.
"""
from __future__ import annotations

import argparse
import gzip
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _safe(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _percentiles(values: list[float], points: tuple[float, ...]) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    out = []
    for p in points:
        idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
        out.append(ordered[idx])
    return out


def bars_and_ratios(
    folder: Path,
    *,
    bar_sec: int = 300,
    atr_len: int = 10,
) -> tuple[int, list[float], list[float]]:
    """Return (bars, ratios, spreads) from one symbol's per-day tick files."""
    files = sorted(folder.glob("*.jsonl.gz"))
    if not files:
        raise SystemExit(f"no *.jsonl.gz under {folder}")

    bars = 0
    ratios: list[float] = []
    spreads: list[float] = []
    atr = 0.0
    prev_close = 0.0
    prev_bucket: int | None = None
    cur: dict[str, float] | None = None
    warm = 0

    def close_bar(b: dict[str, float]) -> None:
        nonlocal atr, prev_close, bars, warm
        bars += 1
        sp = b["spread_sum"] / max(1.0, b["n"])
        if sp > 0:
            spreads.append(sp)
        tr = b["h"] - b["l"]
        if prev_close > 0:
            tr = max(tr, abs(b["h"] - prev_close), abs(b["l"] - prev_close))
        if atr <= 0:
            atr = tr
        else:
            atr = (atr * (atr_len - 1) + tr) / atr_len
        warm += 1
        if warm > atr_len and sp > 0 and atr > 0:
            ratios.append(atr / sp)
        prev_close = b["c"]

    for path in files:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    ts = float(row["ts"])
                    bid = float(row["bid"])
                    ask = float(row["ask"])
                except (ValueError, KeyError, TypeError):
                    continue
                if bid <= 0 or ask < bid:
                    continue
                mid = 0.5 * (bid + ask)
                bucket = int(ts // bar_sec) * bar_sec
                if prev_bucket is not None and bucket != prev_bucket:
                    if cur is not None:
                        close_bar(cur)
                    # a real break (session end, weekend, dead hours) must not
                    # manufacture a giant true range on the next bar
                    if bucket - prev_bucket > 2 * bar_sec:
                        prev_close, atr, warm = 0.0, 0.0, 0
                if bucket != prev_bucket or cur is None:
                    cur = {"o": mid, "h": mid, "l": mid, "c": mid,
                           "spread_sum": ask - bid, "n": 1.0}
                else:
                    cur["h"] = max(cur["h"], mid)
                    cur["l"] = min(cur["l"], mid)
                    cur["c"] = mid
                    cur["spread_sum"] += ask - bid
                    cur["n"] += 1.0
                prev_bucket = bucket
    if cur is not None:
        close_bar(cur)
    return bars, ratios, spreads


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs-dir", default="data_ticks")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--bar-sec", type=int, default=300)
    ap.add_argument("--atr-len", type=int, default=10)
    ap.add_argument("--gates", default="1.35,2,2.5,3,4,5,6,8,10,12",
                    help="candidate min_atr_spread values to score")
    args = ap.parse_args(argv)

    folder = Path(args.logs_dir).expanduser() / _safe(args.symbol)
    if not folder.is_dir():
        raise SystemExit(f"no tick folder {folder}")
    bars, ratios, spreads = bars_and_ratios(folder, bar_sec=args.bar_sec, atr_len=args.atr_len)

    print(f"=== {args.symbol} ===")
    print(f"bars: {bars}  (M{args.bar_sec // 60} built from ticks)  "
          f"scored: {len(ratios)}")
    if not spreads or not ratios:
        print("not enough closed bars to score", file=sys.stderr)
        return 2
    med_spread = sorted(spreads)[len(spreads) // 2]
    print(f"spread (median of bars): {med_spread:.6g}")

    pts = (5, 10, 25, 50, 60, 75, 90, 95)
    vals = _percentiles(ratios, pts)
    print("\nATR / spread percentiles")
    print("| " + " | ".join(f"p{p}" for p in pts) + " |")
    print("|" + "---|" * len(pts))
    print("| " + " | ".join(f"{v:.2f}x" for v in vals) + " |")

    print("\nHow many bars clear each gate")
    print("| gate (ATR >= X x spread) | bars kept | share |")
    print("|---|---|---|")
    total = len(ratios)
    for raw in args.gates.split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            gate = float(raw)
        except ValueError:
            continue
        kept = sum(1 for r in ratios if r >= gate)
        print(f"| {gate:g}x | {kept} | {100.0 * kept / total:.1f}% |")

    print("\nReading: a gate that keeps ~99% changes nothing. The default is 1.35;")
    print("pick the gate where the share starts to drop materially, then run it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
