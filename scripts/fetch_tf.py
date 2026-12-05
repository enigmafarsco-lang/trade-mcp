#!/usr/bin/env python3
"""دانلود کندل MT5 در چند تایم‌فریم و ذخیره به CSV.

    sh ./tf NAS100_i --days 90
    sh ./tf NAS100_i --days 400 --timeframes M1,M5,M15,H1,H4

برای هر تایم‌فریم یک فایل در ~/tf-data/<نماد>_<tf>.csv می‌نویسد:
    time,open,high,low,close,volume

سقف هر درخواست ۱۴۵۰ کندل است (سقف MT5). پس صفحه‌صفحه دانلود می‌شود و
اندازه‌ی صفحه بر اساس تایم‌فریم انتخاب می‌شود تا سقف رد نشود:
    M1  → ۱ روز      (~1378 کندل)
    M5  → ۴ روز      (~1150 کندل)
    M15 → ۱۲ روز     (~1150 کندل)
    H1  → ۳۰ روز     (~720 کندل)
    H4  → ۹۰ روز     (~540 کندل)
    D1  → ۳۰۰ روز    (~215 کندل)

هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.1"

CHUNK_DAYS = {"M1": 1, "M5": 4, "M15": 12, "M30": 20, "H1": 30, "H4": 90, "D1": 300, "W1": 1400}


def fetch_page(feed: Any, period: str, start: datetime, end: datetime,
               limit: int = 1450) -> list[list[float]]:
    from daytrade_mt5_readonly_check import Blocked, compact_bars
    data = feed._call("get_chart_history", {
        "symbol": feed.symbol,
        "period": period,
        "datetime_from": start.isoformat(timespec="seconds"),
        "datetime_to": end.isoformat(timespec="seconds"),
        "limit": limit,
    })
    bars, _ = compact_bars(data)
    return bars


def main() -> int:
    ap = argparse.ArgumentParser(description="fetch MT5 candles to CSV (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--timeframes", default="M1,M5,M15,H1,H4,D1")
    ap.add_argument("--out", default=str(Path.home() / "tf-data"))
    ap.add_argument("--retries", type=int, default=2)
    args = ap.parse_args()

    sym = args.symbol
    tfs = [t.strip().upper() for t in args.timeframes.split(",") if t.strip()]

    from daytrade_m1_paper_window import ReadOnlyNativeFeed
    from daytrade_mt5_readonly_check import Blocked, loopback_native
    from trade_mcp.config import Config, load_dotenv
    from trade_mcp.mcpclient import McpError

    for cand in [Path.cwd() / ".env", Path.home() / "trade-mcp-live" / ".env",
                 Path.home() / "lat-audit" / ".env", ROOT / ".env"]:
        if cand.is_file():
            load_dotenv(cand)
    for bare, full in (("MCP_URL", "TRADE_MCP_MCP_URL"), ("MCP_TOKEN", "TRADE_MCP_MCP_TOKEN")):
        if os.environ.get(bare) and not os.environ.get(full):
            os.environ[full] = os.environ[bare]
    app_cfg = Config.from_env()
    if not app_cfg.mcp_token:
        print("✗ توکن MT5 پیدا نشد.", file=sys.stderr)
        return 2

    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    print("=" * 74)
    print(f"FETCH  —  {sym}   [v{SCRIPT_VERSION}]")
    print("=" * 74)
    print(f"  {args.days} روز  تایم‌فریم‌ها: {', '.join(tfs)}")
    print(f"  خروجی: {out_dir}")
    print(f"  ORDERS=0")
    print()

    with loopback_native():
        feed = ReadOnlyNativeFeed(app_cfg.mcp_url, app_cfg.mcp_token, sym, timeout=30.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2
        try:
            now_srv = datetime.now(timezone.utc).replace(tzinfo=None)
            from daytrade_mt5_readonly_check import find, timestamp
            clk = feed._call("get_time_information", {})
            raw = find(clk, "trade_server_time") or find(clk, "trade_server_last_known_time")
            dt = timestamp(raw)
            if dt is not None:
                now_srv = dt.replace(tzinfo=None)
        except Exception:
            pass

        for tf in tfs:
            step_days = CHUNK_DAYS.get(tf, 30)
            end_label = now_srv.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
            print(f"  ── {tf} (صفحه {step_days} روز) ──")
            collected: list[list[float]] = []
            offset = 0
            empty_streak = 0
            pages = 0
            while offset < args.days:
                step = min(step_days, args.days - offset)
                chunk_end = end_label - timedelta(days=offset)
                chunk_start = chunk_end - timedelta(days=step)
                rows: list[list[float]] = []
                for attempt in range(args.retries + 1):
                    try:
                        rows = fetch_page(feed, tf, chunk_start, chunk_end)
                    except Blocked as exc:
                        if getattr(exc, "reason", "") in ("empty_data", "insufficient_history",
                                                          "tool_error", "invalid_data"):
                            rows = []
                        else:
                            raise
                    except McpError:
                        rows = []
                    if rows:
                        break
                    if attempt < args.retries:
                        time.sleep(0.30 * (attempt + 1))
                pages += 1
                if rows:
                    collected.extend(rows)
                    empty_streak = 0
                else:
                    empty_streak += 1
                offset += step
                if empty_streak >= 4:
                    print(f"     {chunk_start:%Y-%m-%d}: ۴ صفحه‌ی خالی پشت‌سرهم — "
                          f"احتمالاً تاریخ پوشش بروکر تمام شد")
                    break

            seen, uniq = set(), []
            for b in collected:
                t = float(b[0])
                if t not in seen:
                    seen.add(t)
                    uniq.append(b)
            uniq.sort(key=lambda b: float(b[0]))

            if not uniq:
                print(f"     ✗ هیچ کندلی نیامد")
                continue

            path = out_dir / f"{sym}_{tf}.csv"
            with path.open("w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["time", "open", "high", "low", "close", "volume"])
                for b in uniq:
                    ts = datetime.fromtimestamp(float(b[0]), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    w.writerow([ts, b[1], b[2], b[3], b[4], b[5] if len(b) > 5 else ""])
            f0 = datetime.fromtimestamp(float(uniq[0][0]), tz=timezone.utc)
            f1 = datetime.fromtimestamp(float(uniq[-1][0]), tz=timezone.utc)
            span = (f1 - f0).days
            print(f"     {len(uniq):>7d} کندل  {pages} صفحه  {f0:%Y-%m-%d} تا {f1:%Y-%m-%d}  ({span} روز)")
            print(f"     → {path}")

    print()
    print(f"  تمام. فایل‌ها در {out_dir}  —  ORDERS=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
