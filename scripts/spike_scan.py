#!/usr/bin/env python3
"""چند اسپایک واقعاً در یک روز معاملاتی هست؟

    sh ./scan XAUUSD_i --date 2026-12-04

قبل از نوشتن موتور، باید بدانیم چه چیزی شکار می‌کنیم: چند اسپایک در روز،
چقدر بزرگ، چقدر طولانی. حدود ۱۶۴ تیک در دقیقه → ۹۸٬۰۰۰ تیک در روز.
پس یک روز کامل حدود ۰۰ ۶ ساعت دانلود است.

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

SCRIPT_VERSION = "2026-12-05.2"


def main() -> int:
    ap = argparse.ArgumentParser(description="scan a session for spikes (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--hours", default="7-21", help="ساعت UTC شروع-پایان، مثلا 7-21")
    ap.add_argument("--min-mult", type=float, default=4.0)
    ap.add_argument("--window", type=float, default=60.0)
    ap.add_argument("--max-duration", type=float, default=600.0,
                    help="حداکثر مدت اسپایک در ثانیه (پیش‌فرض ۶۰۰ = ۱۰ دقیقه)")
    args = ap.parse_args()

    from tick_feed import ReadOnlyTickFeed, load_ticks, find_spikes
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
    h0, h1 = (float(x) for x in args.hours.split("-"))
    start = d + timedelta(hours=h0)
    end = d + timedelta(hours=h1)

    print("=" * 76)
    print(f"SPIKE SCAN  —  {args.symbol}   [v{SCRIPT_VERSION}]")
    print("=" * 76)
    print(f"  {start:%Y-%m-%d %H:%M} تا {end:%Y-%m-%d %H:%M} UTC  "
          f"({(end-start).total_seconds()/3600:.0f} ساعت)")
    print(f"  اسپایک = حرکت ≥ {args.min_mult}× معمول در {args.window:.0f} ثانیه، "
          f"حداکثر {args.max_duration:.0f} ثانیه")
    print(f"  (بیشتر از این = روند، نه اسپایک — جدا شمرده می‌شود)")
    print(f"  ORDERS=0")
    print()

    with loopback_native():
        feed = ReadOnlyTickFeed(cfg.mcp_url, cfg.mcp_token, args.symbol, timeout=120.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2

        def progress(a, b, n):
            print(f"    {a:%H:%M}→{b:%H:%M}  {n:>7d} تیک", flush=True)

        print("  دانلود تیک...")
        ticks = load_ticks(feed, start, end, chunk_minutes=5, progress=progress)

    if not ticks:
        print("  ✗ تیکی نیامد.")
        return 1

    t0 = datetime.fromtimestamp(ticks[0]["ts"], tz=timezone.utc)
    t1 = datetime.fromtimestamp(ticks[-1]["ts"], tz=timezone.utc)
    dur_min = (ticks[-1]["ts"] - ticks[0]["ts"]) / 60.0
    print()
    print(f"  {len(ticks)} تیک  ({t0:%H:%M} تا {t1:%H:%M})")
    print(f"  {len(ticks)/max(1,dur_min):.0f} تیک در دقیقه")
    print()

    print(f"  یافتن اسپایک (≥{args.min_mult}× در {args.window:.0f}s)...")
    all_spikes = find_spikes(ticks, window_sec=args.window, min_mult=args.min_mult)
    spikes = [s for s in all_spikes if s["dur_sec"] <= args.max_duration]
    longs = [s for s in all_spikes if s["dur_sec"] > args.max_duration]
    print(f"  {len(spikes)} اسپایک (≤{args.max_duration:.0f}s) در {dur_min/60:.1f} ساعت")
    print(f"  = یکی هر {dur_min/max(1,len(spikes)):.0f} دقیقه")
    print(f"  جدا شد: {len(longs)} حرکت بلندتر از {args.max_duration:.0f}s (روند)")
    print()

    if spikes:
        print(f"  {'زمان':>16s} {'مدت':>7s} {'حرکت':>9s} {'×معمول':>8s}")
        print("  " + "-" * 46)
        for s in sorted(spikes, key=lambda x: -x["mult"])[:25]:
            tm = datetime.fromtimestamp(s["start_ts"], tz=timezone.utc)
            print(f"  {tm:%Y-%m-%d %H:%M:%S} {s['dur_sec']:>6.1f}s "
                  f"{s['move']:>+9.2f} {s['mult']:>7.1f}×")
        print()
        durs = sorted(s["dur_sec"] for s in spikes)
        moves = sorted(abs(s["move"]) for s in spikes)
        print(f"  مدت اسپایک‌ها: میانه {durs[len(durs)//2]:.1f}s  "
              f"کمترین {durs[0]:.1f}s  بیشترین {durs[-1]:.1f}s")
        print(f"  اندازه: میانه {moves[len(moves)//2]:.2f}  بیشترین {moves[-1]:.2f}")
        print()
        print(f"  ⓘ «معمول» = میانه‌ی |تغییر| در هر {args.window:.0f} ثانیه.")
        print(f"    یک اسپایک در این تعریف، فقط «حرکت بزرگ» است —")
        print(f"    نه اینکه بشود از آن سود گرفت. آن را موتور می‌گوید.")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
