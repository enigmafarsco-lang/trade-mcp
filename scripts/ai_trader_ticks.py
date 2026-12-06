#!/usr/bin/env python3
"""Replay the multi-layer AI paper-trader on raw tick data (true bid/ask fills).

Example (the owner's second-tick export):

  PYTHONPATH=src python3 scripts/ai_trader_ticks.py \
    --ticks ~/gold-second-ticks-XAUUSD/gold-second-ticks-2026-11-25_to_2026-12-04_9days.jsonl \
    --params research/ai_trader/params/v3c_mom_s9.json \
    --news research/ai_trader/news_events.json \
    --out reports/ai_trader/ticks9d

First sanity check the file layout without running anything:

  PYTHONPATH=src python3 scripts/ai_trader_ticks.py --probe FILE
"""
from __future__ import annotations

import argparse
import calendar
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from trade_mcp.ai_trader import load_news_calendar  # noqa: E402
from trade_mcp.tick_replay import iter_ticks, probe_tick_file, run_tick_backtest  # noqa: E402


def _ts(date_str: str) -> float:
    y, m, d = (int(x) for x in date_str.split("-"))
    return float(calendar.timegm((y, m, d, 0, 0, 0)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", required=True, help="JSONL tick file (e.g. Alpari second ticks)")
    ap.add_argument("--params", help="parameter JSON (same files as the M1 engine)")
    ap.add_argument("--news", default=None)
    ap.add_argument("--out", help="output directory (report.json + trades.jsonl)")
    ap.add_argument("--probe", action="store_true", help="only show the detected schema of the first tick and exit")
    ap.add_argument("--naive-timezone", default="UTC",
                    help="timezone for timestamps without offset (default UTC); use +02:00 for broker wall-clock")
    ap.add_argument("--max-ticks", type=int, default=None)
    ap.add_argument("--start-date", default=None, help="UTC date YYYY-MM-DD inclusive")
    ap.add_argument("--end-date", default=None, help="UTC date YYYY-MM-DD exclusive")
    ap.add_argument("--journal", action="store_true", help="also write trades.jsonl")
    args = ap.parse_args()

    if args.probe:
        print(json.dumps(probe_tick_file(args.ticks, naive_tz=args.naive_timezone), indent=2))
        return 0
    if not args.params or not args.out:
        ap.error("--params and --out are required unless --probe is used")

    params = json.loads(Path(args.params).read_text(encoding="utf-8"))
    news = load_news_calendar(args.news) if args.news else []
    start = _ts(args.start_date) if args.start_date else None
    end = _ts(args.end_date) if args.end_date else None

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    journal = out_dir / "trades.jsonl" if args.journal else None
    if journal and journal.exists():
        journal.unlink()

    ticks = iter_ticks(args.ticks, naive_tz=args.naive_timezone,
                       max_ticks=args.max_ticks, start_ts=start, end_ts=end)
    report = run_tick_backtest(ticks, params, news_events=news, journal_path=journal)
    report_file = out_dir / "report.json"
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    keep = {k: v for k, v in report.items() if k != "trades"}
    print(json.dumps(keep, ensure_ascii=False, indent=2))
    print(f"\nwrote {report_file}")
    if journal:
        print(f"wrote {journal} ({report['n_trades']} trades)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
