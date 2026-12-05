#!/usr/bin/env python3
"""آیا بروکر تیک تاریخی می‌دهد؟ و اگر نه، اسپایک با M1 چقدر قابل دیدن است؟

    sh ./spike --check XAUUSD_i

دو کار:

  ۱) فهرست ابزارهای MCP را می‌خواند و دنبال ابزار تیک تاریخی می‌گردد
     (copy_ticks_range، get_tick_history، …). فقط initialize + tools/list.

  ۲) M1 یک روز را می‌گیرد و نشان می‌دهد یک «اسپایک ۱ تا ۱۰ دقیقه‌ای»
     در M1 چه شکلی است — چند کندل، چه دامنه‌ای، و آیا دو نقطه در هر
     کندل کافی است که اسپایک را ببیند یا نه.

هیچ سفارشی نمی‌رود. ORDERS=0.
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

TICK_WORDS = ("tick", "quote")
RANGE_WORDS = ("history", "historical", "range", "copy", "ticks")


def is_tick_tool(name: str) -> bool:
    low = name.lower()
    if not any(w in low for w in TICK_WORDS):
        return False
    if not any(w in low for w in RANGE_WORDS):
        return False
    if any(w in low for w in ("trade", "order", "send", "delete", "modify", "write")):
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="spike feasibility check (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--check", action="store_true", help="فقط بررسی توانایی بروکر")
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
    print(f"SPIKE CHECK  —  {args.symbol}   [v{SCRIPT_VERSION}]")
    print("=" * 76)

    with loopback_native():
        feed = ReadOnlyNativeFeed(cfg.mcp_url, cfg.mcp_token, args.symbol, timeout=30.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2

        print("\n۱) ابزارهای MCP")
        try:
            tools = feed.client.list_tools()
            names = sorted(t.get("name", "") for t in tools if isinstance(t, dict))
            print(f"   {len(names)} ابزار:")
            for n in names:
                print(f"     {n}")
            spikes = [n for n in names if is_tick_tool(n)]
            print()
            if spikes:
                print(f"   ✓ ابزار تیک تاریخی پیدا شد: {spikes}")
                print("     → می‌توان اسپایک را روی تیک واقعی تست کرد.")
            else:
                print("   ✗ هیچ ابزار تیک تاریخی اعلام نشده.")
                print("     → اسپایک فقط با M1 قابل دیدن است، یا اصلاً نیست.")
                print("     ⚠ «اعلام نشده» با «وجود ندارد» یکی نیست —")
                print("       متاتریدر ممکن است ابزاری داشته باشد که فهرست نمی‌کند.")
        except Exception as e:
            print(f"   ✗ فهرست ابزارها نیامد: {type(e).__name__}: {e}")

        print("\n۲) اسپایک در M1 چه شکلی است")
        import true_replay as tr
        now = tr.server_now(feed) or datetime.now(timezone.utc).replace(tzinfo=None)
        end = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        start = end - timedelta(days=8)
        bars: list[list[float]] = []
        cur = start
        while cur < end:
            step = min(cur + timedelta(days=1), end)
            bars.extend(tr.fetch_range(feed, "M1", cur, step, limit=1450))
            cur = step
    if not bars:
        print("   ✗ کندلی نیامد")
        return 1

    seen, uniq = set(), []
    for b in bars:
        t = float(b[0])
        if t not in seen:
            seen.add(t)
            uniq.append(b)
    bars = sorted(uniq, key=lambda b: float(b[0]))
    print(f"   {len(bars)} کندل M1")

    # اسپایک: حرکت بزرگ در ۱ تا ۱۰ کندل
    ranges = [(float(b[2]) - float(b[3])) for b in bars]
    avg_r = sum(ranges) / len(ranges)
    print(f"   میانگین دامنه‌ی کندل M1: {avg_r:.5f}")

    # دنبال ران‌های ۱ تا ۱۰ کندلی با حرکت بزرگ
    print()
    print(f"   {'کندل':>5s} {'قیمت اول':>12s} {'قیمت آخر':>12s} {'حرکت':>10s} {'×دامنه':>8s}")
    print("   " + "-" * 52)
    found = 0
    i = 0
    while i < len(bars) - 1 and found < 15:
        best = None
        for k in (1, 2, 3, 5, 10):
            if i + k >= len(bars):
                break
            p0 = float(bars[i][1])
            p1 = float(bars[i + k - 1][4])
            move = abs(p1 - p0)
            # دامنه‌ی کل بازه
            hi = max(float(bars[j][2]) for j in range(i, i + k))
            lo = min(float(bars[j][3]) for j in range(i, i + k))
            span = hi - lo
            if span >= 8.0 * avg_r:
                best = (k, p0, p1, move, span / avg_r)
                break
        if best:
            k, p0, p1, move, mult = best
            t = datetime.fromtimestamp(float(bars[i][0]), tz=timezone.utc)
            print(f"   {k:>3d}× {p0:>11.2f} {p1:>12.2f} {move:>+10.2f} {mult:>8.1f}×  {t:%Y-%m-%d %H:%M}")
            found += 1
            i += k
        else:
            i += 1

    if not found:
        print("   هیچ ران ۸×دامنه در این ۸ روز پیدا نشد.")
    print()
    print("   ⓘ دامنه‌ی کندل M1 = سقف منهای کف. یک اسپایک ۳ دقیقه‌ای")
    print("     در حداکثر ۳ کندل M1 دیده می‌شود، با ۶ نقطه (باز/بسته هر کندل).")
    print("     اگر اسپایک داخل یک کندل شروع و تمام شود، فقط سقف و کفش را")
    print("     می‌بینیم — نه ترتیب. این محدودیت داده است، نه باگ.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
