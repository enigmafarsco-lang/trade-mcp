#!/usr/bin/env python3
"""Print the raw ticks around one exit, to tell a real move from a single bad print.

A stop that fills 24 points away from its own level is either a genuine gap or one
teleporting tick. The only way to know is to look at the neighbours of that tick.

Usage:
    python3 scripts/tick_probe.py --logs-dir data_ticks \
        --symbol "MICRON TECH CFD_i" --around 2026-12-03T14:31 --minutes 3
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import statistics
from datetime import datetime, timezone
from pathlib import Path


def _safe_symbol(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _parse_around(raw: str) -> float:
    fmt = "%Y-%m-%dT%H:%M:%S.%f" if "." in raw else "%Y-%m-%dT%H:%M"
    return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp()


def _files(logs_dir: Path, symbol: str) -> list[str]:
    token = _safe_symbol(symbol)
    out: set[str] = set()
    for pattern in (f"*{token}*.jsonl", f"*{token}*.jsonl.gz"):
        out |= set(glob.glob(str(logs_dir / pattern)))
        out |= set(glob.glob(str(logs_dir / "**" / pattern), recursive=True))
    return sorted(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="data_ticks")
    p.add_argument("--symbol", required=True)
    p.add_argument("--around", required=True, help="UTC, e.g. 2026-12-03T14:31")
    p.add_argument("--minutes", type=float, default=3.0, help="half window (default 3)")
    p.add_argument("--limit", type=int, default=60, help="max ticks to print (default 60)")
    args = p.parse_args(argv)

    center = _parse_around(args.around)
    lo, hi = center - args.minutes * 60.0, center + args.minutes * 60.0
    files = _files(Path(args.logs_dir).expanduser(), args.symbol)
    if not files:
        print(f"no tick files matched '{args.symbol}' under {args.logs_dir}", flush=True)
        return 1

    rows: list[tuple[float, float, float]] = []
    for name in files:
        opener = gzip.open if name.endswith(".gz") else open
        try:
            with opener(name, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                        ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                        bid = float(row["bid"])
                        ask = float(row["ask"])
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if lo <= ts <= hi and bid > 0 and ask >= bid:
                        rows.append((ts, bid, ask))
        except OSError:
            continue

    if not rows:
        print(f"no ticks in {args.around} ±{args.minutes:g} min", flush=True)
        return 1

    rows.sort()
    mids = [(b + a) / 2.0 for _t, b, a in rows]
    steps = [abs(mids[i] - mids[i - 1]) for i in range(1, len(mids))]
    med = statistics.median(steps) if steps else 0.0
    print(f"\n{args.symbol}: {len(rows)} ticks in the window · median step {med:.3f} · max step {max(steps) if steps else 0.0:.3f}\n")

    # Always show the spikes themselves, even when the window is truncated around them.
    hot_idx = {
        i
        for i in range(1, len(rows))
        if med > 0 and abs(mids[i] - mids[i - 1]) > 8.0 * med
    }
    if len(rows) <= args.limit:
        show_idx = set(range(len(rows)))
    else:
        head = set(range(args.limit // 2))
        tail = set(range(len(rows) - args.limit // 2, len(rows)))
        show_idx = head | tail | hot_idx | {i - 1 for i in hot_idx if i > 0}
    show = [rows[i] for i in sorted(show_idx)]
    print("| ساعت UTC | bid | ask | mid | جهش |")
    print("|---|---|---|---|---|")
    prev: float | None = None
    for ts, bid, ask in show:
        mid = (bid + ask) / 2.0
        jump = "" if prev is None else f"{mid - prev:+.3f}"
        hot = "" if (prev is None or med <= 0) else (" **!**" if abs(mid - prev) > 8.0 * med else "")
        print(f"| {datetime.fromtimestamp(ts, tz=timezone.utc).strftime('%H:%M:%S')} | {bid:.3f} | {ask:.3f} | {mid:.3f} | {jump}{hot} |")
        prev = mid
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
