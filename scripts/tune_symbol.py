#!/usr/bin/env python3
"""تنظیم مخصوص یک نماد: انتخاب از نیمه‌ی اول، سنجش روی نیمه‌ی دوم.

    sh ./tune NAS100_i --days 30

چرا: یک تنظیم M5 pullback روی شش نماد زدم. فقط NAS100_i مثبت شد
(+139) و پنج تای دیگر از -193 تا -992. یک پارامتر که برای یک نماد
درست است، برای نماد دیگر معنای دیگری دارد.

روش (همان قاعده‌ای که صاحب سیستم خواست):
  ۱) کندل روزها را یک بار دانلود می‌کند
  ۲) روزها به دو نیمه‌ی زمانی تقسیم می‌شوند
  ۳) هر ترکیب پارامتر روی *نیمه‌ی اول* اجرا می‌شود، بهترین انتخاب می‌شود
  ۴) همان ترکیب روی *نیمه‌ی دوم* اجرا می‌شود — این عدد تنها عدد معتبر است
  ۵) و برای مقایسه: بهترین ترکیب روی نیمه‌ی دوم هم جست‌وجو می‌شود
     تا معلوم شود چقدر «انتخاب» و چقدر «لبه» است

هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import true_replay as tr  # noqa: E402

SCRIPT_VERSION = "2026-12-05.4"

GRID = {
    "sl_atr_mult": (1.2, 1.6, 2.0, 2.4),
    "trail_arm_atr": (1.8, 2.2, 3.0),
    "be_arm_atr": (1.0, 1.5, 2.5),
}


def build(cfg_base, **over):
    for k, v in over.items():
        setattr(cfg_base, k, v)
    return cfg_base


def run_days(bars_all, day_list, sym, digits, usd_unit, spread, commission,
             spec, params, warmup_bars: int = 800) -> float:
    from trade_mcp.m5_candle_trend_engine import (
        M5CandleTrendEngine, build_m5_pullback_config,
    )
    total = 0.0
    for day in day_list:
        day = datetime.combine(day, datetime.min.time()) if not isinstance(day, datetime) else day
        end = day + timedelta(days=1)
        lo_ts, hi_ts = day.timestamp(), end.timestamp()
        todays = [b for b in bars_all if lo_ts <= float(b[0]) < hi_ts]
        warmup = [b for b in bars_all if float(b[0]) < lo_ts]
        if len(todays) < 200 or len(warmup) < 200:
            continue
        cfg = build_m5_pullback_config(
            symbol=sym, usd_per_price_unit=usd_unit,
            volume_min=float(spec.volume_min), volume_step=float(spec.volume_step),
            digits=digits, risk_multiplier=1.0)
        for k, v in params.items():
            setattr(cfg, k, v)
        eng = M5CandleTrendEngine(cfg=cfg, initial_capital_usd=10000.0)
        eng.seed_m1_bars(warmup[-warmup_bars:], server_now_ts=float(todays[0][0]))
        closed = []
        for b in todays:
            ts, o, c = float(b[0]), float(b[1]), float(b[4])
            for px, t in ((o, ts), (c, ts + 59.0)):
                for ev in eng.on_tick(ts=t, bid=px - spread / 2.0, ask=px + spread / 2.0):
                    if isinstance(ev, dict) and ev.get("type") == "CLOSE_ALL":
                        w = ev.get("wave")
                        if isinstance(w, dict):
                            closed.append(w)
        tail = eng.force_close_open(ts=float(todays[-1][0]) + 59.0,
                                    bid=float(todays[-1][4]) - spread / 2.0,
                                    ask=float(todays[-1][4]) + spread / 2.0,
                                    reason="day_end")
        if isinstance(tail, dict):
            closed.append(tail)
        gross = sum(float(w.get("net_pnl_usd", 0.0)) for w in closed)
        lots = sum(abs(float(w.get("total_volume", 0.0))) for w in closed)
        total += gross - commission * lots
    return total


def main() -> int:
    ap = argparse.ArgumentParser(description="per-symbol parameter tuning (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--commission-per-lot", type=float, default=3.5)
    ap.add_argument("--warmup-scan", action="store_true",
                    help="همان تنظیم را با طول‌های مختلف گرم‌کردن بزن")
    ap.add_argument("--by-day", action="store_true",
                    help="روز به روز چاپ کن تا با replay مقایسه شود")
    ap.add_argument("--three", action="store_true",
                    help="سه تنظیم ثابت روی کل بازه، نیمه‌به‌نیمه — نه جست‌وجو")
    args = ap.parse_args()

    sym = args.symbol
    from daytrade_m1_paper_window import ReadOnlyNativeFeed
    from daytrade_mt5_readonly_check import loopback_native
    from trade_mcp.config import Config, load_dotenv
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS
    from daytrade_mt5_readonly_check import exact_symbol, find, number

    # .env و کلیدها — همان کاری که true_replay می‌کند
    for cand in [Path.cwd() / ".env", Path.home() / "trade-mcp-live" / ".env",
                 Path.home() / "lat-audit" / ".env", ROOT / ".env"]:
        if cand.is_file():
            load_dotenv(cand)
    import os
    for bare, full in (("MCP_URL", "TRADE_MCP_MCP_URL"), ("MCP_TOKEN", "TRADE_MCP_MCP_TOKEN")):
        if os.environ.get(bare) and not os.environ.get(full):
            os.environ[full] = os.environ[bare]
    cfg_app = Config.from_env()
    if not cfg_app.mcp_token:
        print("✗ توکن MT5 پیدا نشد.", file=sys.stderr)
        return 2

    spec = DEFAULT_ALPARI_SPECS.get(sym)
    if spec is None:
        print(f"✗ {sym} در جدول اسپک نیست.", file=sys.stderr)
        return 2
    digits = int(spec.digits)

    with loopback_native():
        feed = ReadOnlyNativeFeed(cfg_app.mcp_url, cfg_app.mcp_token, sym, timeout=20.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2

        now_srv = tr.server_now(feed) or datetime.now(timezone.utc).replace(tzinfo=None)
        spread = tr._spread_of(feed) or max(10 ** (-digits) * 2, 1e-6)

        usd_unit = 0.0
        try:
            row = feed._call("get_marketwatch_symbols",
                             {"symbol": sym, "limit": 10, "include_hidden": True})
            r = exact_symbol(row, sym)
            ts_, tv = number(find(r, "trade_tick_size", "tick_size")), number(find(r, "trade_tick_value", "tick_value"))
            if ts_ > 0 and tv > 0:
                usd_unit = tv / ts_
        except Exception:
            pass
        if usd_unit <= 0:
            try:
                q = feed.fetch_quote()
                usd_unit = spec.usd_per_price_unit(float(q["bid"]))
            except Exception:
                usd_unit = float(spec.contract_size)

        print(f"{'='*76}")
        print(f"TUNE  —  {sym}   [v{SCRIPT_VERSION}]")
        print(f"{'='*76}")
        print(f"  {args.days} روز  اسپرد {spread:.{digits}f}  $/واحد {usd_unit:.2f}")
        print(f"  کمیسیون {args.commission_per_lot}/لات  ORDERS=0")
        print()

        start = (now_srv - timedelta(days=args.days + 3)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        end = now_srv.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        bars_all: list[list[float]] = []
        cur = start
        print("  دانلود...", flush=True)
        while cur < end:
            step = min(cur + timedelta(days=1), end)
            bars_all.extend(tr.fetch_range(feed, "M1", cur, step, limit=1450))
            cur = step
        seen, uniq = set(), []
        for b in bars_all:
            t = float(b[0])
            if t not in seen:
                seen.add(t)
                uniq.append(b)
        bars_all = sorted(uniq, key=lambda b: float(b[0]))
        print(f"  {len(bars_all)} کندل M1")
        if bars_all:
            f0 = datetime.fromtimestamp(float(bars_all[0][0]), tz=timezone.utc)
            f1 = datetime.fromtimestamp(float(bars_all[-1][0]), tz=timezone.utc)
            print(f"  پوشش: {f0:%Y-%m-%d %H:%M} تا {f1:%Y-%m-%d %H:%M} UTC")

    # روزهای معاملاتی
    days_all = sorted({datetime.fromtimestamp(float(b[0]), tz=timezone.utc).strftime("%Y-%m-%d")
                       for b in bars_all})
    usable = []
    for d in days_all:
        day = datetime.strptime(d, "%Y-%m-%d")
        lo, hi = day.timestamp(), (day + timedelta(days=1)).timestamp()
        if sum(1 for b in bars_all if lo <= float(b[0]) < hi) >= 200:
            usable.append(day)
    usable = usable[-args.days:]
    half = len(usable) // 2
    d1, d2 = usable[:half], usable[half:]
    print(f"  روزهای قابل استفاده: {len(usable)}  (نیمه۱ {len(d1)}، نیمه۲ {len(d2)})")
    print()

    if args.warmup_scan:
        print(f"{'='*76}")
        print("  WARMUP SCAN  —  همان تنظیم، فقط طول گرم‌کردن عوض می‌شود")
        print(f"{'='*76}")
        print("  اگر عدد با طول گرم‌کردن عوض شود، لبه نیست — initialization است.")
        print()
        print(f"  {'کندل':>6s} {'نیمه۱':>10s} {'نیمه۲':>10s} {'جمع':>10s}")
        print("  " + "-" * 40)
        for w in (300, 400, 500, 600, 800, 1000, 1200):
            a = run_days(bars_all, d1, sym, digits, usd_unit, spread,
                         args.commission_per_lot, spec, {}, w)
            b = run_days(bars_all, d2, sym, digits, usd_unit, spread,
                         args.commission_per_lot, spec, {}, w)
            print(f"  {w:>6d} {a:>+10.2f} {b:>+10.2f} {a+b:>+10.2f}")
        print()
        return 0

    if args.three:
        THREE = [
            ("فعلی",        {}),
            ("استاپ بازتر",  {"sl_atr_mult": 2.2}),
            ("تریل دیرتر",   {"trail_arm_atr": 3.0}),
        ]
        print(f"{'='*76}")
        print("  سه تنظیم ثابت  —  جست‌وجو نه، انتخاب نه. هر سه گزارش می‌شوند.")
        print(f"{'='*76}")
        print(f"  بازه: {usable[0]:%Y-%m-%d} تا {usable[-1]:%Y-%m-%d}  ({len(usable)} روز)")
        print(f"  نیمه۱: {len(d1)} روز   نیمه۲: {len(d2)} روز")
        print()
        print(f"  {'تنظیم':<14s} {'نیمه۱':>10s} {'نیمه۲':>10s} {'کل':>10s}")
        print("  " + "-" * 48)
        for name, par in THREE:
            a = run_days(bars_all, d1, sym, digits, usd_unit, spread,
                         args.commission_per_lot, spec, par)
            b = run_days(bars_all, d2, sym, digits, usd_unit, spread,
                         args.commission_per_lot, spec, par)
            print(f"  {name:<14s} {a:>+10.2f} {b:>+10.2f} {a+b:>+10.2f}")
        print()
        print("  قاعده‌ی خواندن: هر سه باید مثبت باشند. اگر یکی مثبت و")
        print("  دو تای دیگر منفی، آن یکی شانس است — نه لبه.")
        print()
        print("  ⓘ ریپلی هر کندل را دو نقطه می‌بیند؛ لایو هر تیک.")
        print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
        return 0

    if args.by_day:
        print(f"{'='*76}")
        print("  BY DAY  —  با تنظیم فعلی، هر روز جدا (برای مقایسه با replay)")
        print(f"{'='*76}")
        from trade_mcp.m5_candle_trend_engine import (
            M5CandleTrendEngine, build_m5_pullback_config,
        )
        tot = 0.0
        for day in usable:
            v = run_days(bars_all, [day], sym, digits, usd_unit, spread,
                         args.commission_per_lot, spec, {})
            tot += v
            print(f"  {day:%Y-%m-%d}  {v:>+9.2f}")
        print("  " + "-" * 30)
        print(f"  جمع {tot:>+9.2f}")
        print()
        return 0

    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    print(f"  {len(combos)} ترکیب پارامتر. اجرا روی نیمه‌ی اول...", flush=True)
    res1 = []
    for i, p in enumerate(combos, 1):
        v = run_days(bars_all, d1, sym, digits, usd_unit, spread,
                     args.commission_per_lot, spec, p)
        res1.append((v, p))
        if i % 6 == 0 or i == len(combos):
            print(f"    {i}/{len(combos)}", flush=True)
    res1.sort(key=lambda t: -t[0])
    best1, par1 = res1[0]

    print()
    print(f"{'='*76}")
    print("  نتیجه")
    print(f"{'='*76}")
    print(f"  بهترین روی نیمه‌ی اول: {best1:+.2f}   {par1}")
    print()
    print("  همان پارامتر روی نیمه‌ی دوم:")
    v2 = run_days(bars_all, d2, sym, digits, usd_unit, spread,
                  args.commission_per_lot, spec, par1)
    print(f"    {v2:+.2f}")
    print()

    base = {}
    v1b = run_days(bars_all, d1, sym, digits, usd_unit, spread, args.commission_per_lot, spec, base)
    v2b = run_days(bars_all, d2, sym, digits, usd_unit, spread, args.commission_per_lot, spec, base)
    print(f"  تنظیم فعلی (بدون تغییر):  نیمه۱ {v1b:+.2f}   نیمه۲ {v2b:+.2f}")
    print()

    if v2 > 0 and v2 > v2b:
        print("  ✓ پارامتر انتخاب‌شده روی نیمه‌ی دوم هم بهتر از تنظیم فعلی است.")
        print("    این یک علامت است. با ÷ نیمه‌ی ۱۵ روزه، هنوز اثبات نیست.")
    elif v2 > 0:
        print("  ~ نیمه‌ی دوم مثبت است ولی بهتر از تنظیم فعلی نیست.")
        print("    یعنی «بهترین» نیمه‌ی اول، چیز بهتری نبود.")
    else:
        print("  ✗ روی نیمه‌ی دوم منفی شد. پارامتر به نیمه‌ی اول برازش شده بود.")
        print("    این همان چیزی است که باید می‌ترسیدیم.")

    print()
    print(f"  ⓘ {len(combos)} ترکیب تست شد. انتخاب از آینده نمی‌داند،")
    print("    ولی جست‌وجو خودش یک آزمون است — احتمال اینکه یکی‌شان")
    print("    شانسی خوب باشد کم نیست.")
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
