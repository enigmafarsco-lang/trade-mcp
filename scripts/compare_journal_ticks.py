#!/usr/bin/env python3
"""Compare a recorded-tick replay with the live journal on the *same* window.

The tick recorder only kept 2026-11-30 18:19 .. 2026-12-04 20:27, while the
9-day journal starts on 11-25. Comparing the whole journal with the replay is
apples-to-oranges; this script cuts the journal to the replay's own first/last
tick and prints per-symbol trades, win rate and net side by side.

    python scripts/compare_journal_ticks.py \
        --journal ~/paper-trades-all-8days.jsonl \
        --ticks out/ticks_5d.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from paper_symbol_report import dedupe, load_journal  # noqa: E402


def _epoch(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _summary(pnls: list[float]) -> tuple[int, int, float, float]:
    wins = sum(1 for p in pnls if p > 0)
    net = sum(pnls)
    win_rate = 100.0 * wins / len(pnls) if pnls else 0.0
    return len(pnls), wins, net, win_rate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journal", action="append", required=True)
    parser.add_argument("--ticks", required=True, help="JSON written by replay_recorded_ticks.py")
    parser.add_argument("--start", default="", help="override window start (UTC ISO)")
    parser.add_argument("--end", default="", help="override window end (UTC ISO)")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.ticks).expanduser().read_text(encoding="utf-8"))
    results = payload if isinstance(payload, list) else [payload]
    results = [r for r in results if isinstance(r, dict) and r.get("ok")]
    if not results:
        print("[ERROR] no ok replay result in --ticks", file=sys.stderr)
        return 2

    start = _epoch(args.start) if args.start else min(_epoch(r["first_bar_utc"]) for r in results)
    end = _epoch(args.end) if args.end else max(_epoch(r["last_bar_utc"]) for r in results)
    print(f"window: {datetime.fromtimestamp(start, tz=timezone.utc)} .. "
          f"{datetime.fromtimestamp(end, tz=timezone.utc)} UTC\n")

    rows: list[dict[str, Any]] = []
    for path in args.journal:
        loaded, skipped = load_journal(Path(path).expanduser())
        loaded, dropped = dedupe(loaded)
        print(f"[journal] {path}: {len(loaded)} rows (skipped {skipped}, dupes {dropped})")
        rows.extend(loaded)

    symbols = sorted({r["symbol"] for r in results} | {r["symbol"] for r in rows})
    print()
    print(f"{'symbol':24s} {'journal n':>9s} {'j win%':>7s} {'j net$':>10s} "
          f"{'ticks n':>8s} {'t win%':>7s} {'t net$':>10s} {'Δn':>5s} {'Δnet$':>10s}")
    for symbol in symbols:
        journal_pnls = [
            float(r["pnl"]) for r in rows
            if r["symbol"] == symbol and start <= r["closed"].timestamp() < end
        ]
        replay = next((r for r in results if r["symbol"] == symbol), None)
        replay_pnls = [
            float(w.get("net_pnl_usd") or 0.0)
            for w in (replay or {}).get("waves", [])
            if start <= float(w.get("closed_at") or 0.0) < end
        ]
        jn, _jw, jnet, jwr = _summary(journal_pnls)
        tn, _tw, tnet, twr = _summary(replay_pnls)
        print(f"{symbol:24s} {jn:9d} {jwr:7.1f} {jnet:10.2f} "
              f"{tn:8d} {twr:7.1f} {tnet:10.2f} {tn - jn:5d} {tnet - jnet:10.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
