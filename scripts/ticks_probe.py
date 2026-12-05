#!/usr/bin/env python3
"""بررسی شکل داده‌ی get_chart_ticks_history.

    sh ./ticks XAUUSD_i

چرا: پیش از نوشتن موتور اسپایک باید بدانم این ابزار چه می‌دهد —
تعداد تیک در دقیقه، بازارسال، بازه‌ی مجاز، و شکل هر تیک.
هیچ فرضی نمی‌کنم؛ چاپ می‌کنم.

ORDERS=0.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.1"


def call_ticks(feed, symbol: str, start: datetime, end: datetime, limit: int = 1450):
    return feed._call("get_chart_ticks_history", {
        "symbol": symbol,
        "datetime_from": start.isoformat(timespec="seconds"),
        "datetime_to": end.isoformat(timespec="seconds"),
        "limit": int(limit),
    })


def main() -> int:
    ap = argparse.ArgumentParser(description="probe tick history shape (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--minutes", type=int, default=10)
    args = ap.parse_args()

    from daytrade_m1_paper_window import ReadOnlyNativeFeed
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

    print("=" * 76)
    print(f"TICKS PROBE  —  {args.symbol}   [v{SCRIPT_VERSION}]")
    print("=" * 76)
    print(f"  ORDERS=0")
    print()

    with loopback_native():
        feed = ReadOnlyNativeFeed(cfg.mcp_url, cfg.mcp_token, args.symbol, timeout=60.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        start = now - timedelta(minutes=args.minutes)
        print(f"۱) درخواست {args.minutes} دقیقه‌ی اخیر")
        print(f"   از {start:%Y-%m-%d %H:%M:%S} تا {now:%Y-%m-%d %H:%M:%S} UTC")
        try:
            raw = call_ticks(feed, args.symbol, start, now, limit=200000)
        except Exception as e:
            print(f"   ✗ خطا: {type(e).__name__}: {e}")
            raw = None

        if raw is None:
            print("\n   ⓘ بدون داده نمی‌شود ادامه داد.")
            return 1

        print(f"\n۲) شکل پاسخ (خام)")
        print(f"   نوع: {type(raw).__name__}")
        if isinstance(raw, dict):
            print(f"   کلیدها: {sorted(raw.keys())}")
            for k, v in raw.items():
                if isinstance(v, list):
                    print(f"     {k}: {len(v)} عضو")
                    if v:
                        print(f"       نمونه[0]: {json.dumps(v[0], ensure_ascii=False)[:200]}")
                else:
                    print(f"     {k} = {str(v)[:120]}")
        elif isinstance(raw, list):
            print(f"   {len(raw)} عضو")
            if raw:
                print(f"   نمونه[0]: {json.dumps(raw[0], ensure_ascii=False)[:300]}")
                print(f"   نمونه[-1]: {json.dumps(raw[-1], ensure_ascii=False)[:300]}")

        # استخراج لیست تیک
        ticks = None
        if isinstance(raw, dict):
            for k in ("ticks", "data", "items", "result", "history"):
                if isinstance(raw.get(k), list):
                    ticks = raw[k]
                    print(f"\n   لیست تیک از کلید «{k}»")
                    break
        elif isinstance(raw, list):
            ticks = raw
        if not ticks:
            print("\n   ✗ لیست تیک پیدا نشد — باید با سازنده‌ی همین فایل هماهنگ شود.")
            return 1

        print(f"\n۳) {len(ticks)} تیک در {args.minutes} دقیقه")
        if len(ticks) < 2:
            print("   ✗ کمتر از ۲ تیک — بازارسالی نیست یا بازه‌اش بسته است.")
            print("   ⓘ ممکن است همین حالا بازار بسته باشد. روز معاملاتی را امتحان کن.")
            return 1

        def field(t, *names):
            for n in names:
                if isinstance(t, dict) and n in t:
                    return t[n]
            return None

        t0 = field(ticks[0], "time", "timestamp", "datetime")
        t1 = field(ticks[-1], "time", "timestamp", "datetime")
        print(f"   اولین: {t0}")
        print(f"   آخرین: {t1}")
        has_bid = all(field(t, "bid") is not None for t in ticks[:5])
        has_ask = all(field(t, "ask") is not None for t in ticks[:5])
        print(f"   bid دارد: {has_bid}   ask دارد: {has_ask}")

        # توزیع فاصله‌ی زمانی
        ts = []
        for t in ticks:
            v = field(t, "time", "timestamp", "datetime")
            if isinstance(v, (int, float)):
                ts.append(float(v))
            elif isinstance(v, str):
                try:
                    ts.append(datetime.fromisoformat(v.replace("Z", "")).timestamp())
                except Exception:
                    pass
        if len(ts) > 10:
            gaps = [ts[i + 1] - ts[i] for i in range(len(ts) - 1)]
            gaps.sort()
            med = gaps[len(gaps) // 2]
            print(f"\n۴) فاصله‌ی تیک‌ها")
            print(f"   میانه: {med:.2f} ثانیه   →  {60.0/med:.1f} تیک در دقیقه" if med > 0 else "   میانه صفر")
            print(f"   کمترین: {gaps[0]:.2f}s   بیشترین: {gaps[-1]:.2f}s")
            print(f"   کل بازه: {ts[-1]-ts[0]:.1f} ثانیه")

        print()
        print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
