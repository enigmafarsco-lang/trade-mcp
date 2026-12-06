#!/usr/bin/env python3
"""Run the causal multi-layer AI paper-trader on a local M1 CSV.

Example:
  PYTHONPATH=src .venv/bin/python scripts/ai_trader_run.py \
    --csv data/xauusd_3month_m1.csv \
    --params research/ai_trader/params/v1_breakout.json \
    --news research/ai_trader/news_events.json \
    --out reports/ai_trader/v1
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from trade_mcp.ai_trader import load_m1_csv, load_news_calendar, run_backtest  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--params", required=True)
    ap.add_argument("--news", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--max-bars", type=int, default=None, help="debug: only first N bars")
    ap.add_argument("--start-date", default=None, help="UTC date, e.g. 2026-08-17 (inclusive)")
    ap.add_argument("--end-date", default=None, help="UTC date, e.g. 2026-12-04 (exclusive)")
    args = ap.parse_args()

    import calendar

    def _ts(date_str: str) -> int:
        y, m, d = (int(x) for x in date_str.split("-"))
        return calendar.timegm((y, m, d, 0, 0, 0))

    bars = load_m1_csv(args.csv)
    if args.start_date:
        ts = _ts(args.start_date)
        bars = [b for b in bars if b.ts >= ts]
    if args.end_date:
        ts = _ts(args.end_date)
        bars = [b for b in bars if b.ts < ts]
    if args.max_bars:
        bars = bars[: args.max_bars]
    params = json.loads(Path(args.params).read_text(encoding="utf-8"))
    news = load_news_calendar(args.news) if args.news else []

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    journal = out_dir / "trades.jsonl"
    if journal.exists():
        journal.unlink()
    report = run_backtest(bars, params, news_events=news, journal_path=journal)
    report_file = out_dir / "report.json"
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # compact stdout summary (no trade dump)
    keep = {k: v for k, v in report.items() if k != "trades"}
    print(json.dumps(keep, ensure_ascii=False, indent=2))
    print(f"\nwrote {report_file}")
    print(f"wrote {journal} ({report['n_trades']} trades)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
