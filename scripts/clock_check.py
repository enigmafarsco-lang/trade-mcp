#!/usr/bin/env python3
"""اختلاف ساعت بروکر با UTC را مستقیم اندازه بگیر.

    sh ./clock XAUUSD_i --date 2026-12-04

سه بازه با برچسب‌های مختلف می‌خواهد و می‌گوید هر بار چه ساعتی برگشت.
اختلاف = ساعتِ برگشتی منهای ساعتِ خواسته‌شده.

هیچ فرضی نمی‌کنم. اگر اختلاف ۰ بود، UTC است. اگر ۳:۳۰ بود،
ساعت بروکر آن است و همه‌ی تحلیل‌های ساعتی باید جابه‌جا شوند.

ORDERS=0.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.1"


def main() -> int:
    ap = argparse.ArgumentParser(description="measure broker clock offset (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--date", required=True)
    args = ap.parse_args()

    from tick_feed import ReadOnlyTickFeed, extract_ticks, tick_time
    from daytrade_mt5_readonly_check import loopback_native
    from trade_mcp.config import Config, load_dotenv

    for cand in [Path.cwd() / ".env", Path.home() / "trade-mcp-live" / ".env",
                 Path.home() / "lat-audit" / ".env", ROOT / ".env"]:
        if cand.is_file():
            load_dotenv(cand)
    for bare, full in (("MCP_URL", "TRADE_MCP_MCP_URL"), ("MCP_TOKEN", "TRADE_MCP_MCP_TOKEN")):
        if os.environ.get(bare) and not os.environ.get(full):
            os.environ[full] = os.environ[bare]
    cfg = Config.from_env()
    if not cfg.mcp_token:
        print("✗ توکن MT5 پیدا نشد.", file=sys.stderr)
        return 2

    d = datetime.strptime(args.date, "%Y-%m-%d")
    print("=" * 76)
    print(f"CLOCK CHECK  —  {args.symbol}   [v{SCRIPT_VERSION}]")
    print("=" * 76)
    print(f"  ORDERS=0")
    print()

    with loopback_native():
        feed = ReadOnlyTickFeed(cfg.mcp_url, cfg.mcp_token, args.symbol, timeout=90.0)
        try:
            feed.client.connect()
            # ساعت اعلامی خود ترمینال
            clock = feed.client.call_tool("get_time_information", {})
            from trade_mcp.mcpclient import McpHttpClient
            body = McpHttpClient.structured_content(clock)
            print("۱) ساعت اعلامی ترمینال (get_time_information)")
            if isinstance(body, dict):
                for k in ("trade_server_time", "trade_server_last_known_time",
                          "time", "server_time"):
                    if k in body:
                        print(f"   {k} = {body[k]}")
            print(f"   ساعت UTC این ماشین: {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S}")
            print()
        except Exception as e:
            print(f"   ✗ نشد: {type(e).__name__}: {e}")
            print()

        print("۲) ساعت داده‌ی تیک — با چند بازه‌ی مختلف")
        print()
        print(f"   {'خواسته (UTC)':<22s}{'برگشتی':<22s}{'اختلاف':>10s}")
        print("   " + "-" * 56)
        offsets = []
        for hours in (3, 7, 11, 15):
            start = d + timedelta(hours=hours)
            end = start + timedelta(minutes=2)
            try:
                raw = feed.ticks(start, end, limit=100000)
                ts = [tick_time(t) for t in raw]
                ts = [x for x in ts if x is not None]
                if not ts:
                    print(f"   {start:%Y-%m-%d %H:%M}      {'—':<22s}{'بی‌داده':>10s}")
                    continue
                first = datetime.fromtimestamp(min(ts), tz=timezone.utc)
                off = (min(ts) - start.timestamp()) / 3600.0
                offsets.append(off)
                print(f"   {start:%Y-%m-%d %H:%M}      {first:%Y-%m-%d %H:%M}      {off:>+9.2f}h")
            except Exception as e:
                print(f"   {start:%H:%M}  ✗ {type(e).__name__}: {str(e)[:40]}")

        print()
        if offsets:
            avg = sum(offsets) / len(offsets)
            print(f"   میانگین اختلاف: {avg:+.2f} ساعت")
            mm = int(round(abs(avg) * 60))
            print(f"   یعنی: {mm//60}:{mm%60:02d} ساعت")
            print()
            if abs(avg) < 0.05:
                print("   ✓ ساعت تیک‌ها UTC است. تاریخ‌ها درست بودند.")
            else:
                print(f"   ⚠ ساعت تیک‌ها UTC نیست؛ {avg:+.2f} ساعت جابه‌جاست.")
                print("     هر تحلیل ساعتی باید با این اختلاف تنظیم شود.")
                print("     و برای درخواست بازه، باید همین‌قدر جابه‌جا کرد.")
        else:
            print("   ✗ هیچ بازه‌ای داده نداد — نمی‌شود گفت.")
            print("     احتمالاً تاریخ اشتباه است یا بازار آن روز بسته بود.")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
