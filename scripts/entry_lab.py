#!/usr/bin/env python3
"""لایه‌ی ورود: کدام فیلتر چند معامله را رد می‌کند، و چه چیزی از دست می‌رود.

    sh ./lab NAS100_i --days 90

`tune` فقط استاپ و تریل را می‌دید. ولی موتور قبل از اینکه اصلاً به استاپ برسد،
چهار فیلتر ورود دارد که هیچ‌کدام پارامتر ورودی نبودند:

    min_atr_spread_mult   1.35    ورود فقط اگر ATR به‌قدر کافی از اسپرد بزرگ باشد
    max_climax_atr        2.0     ورود نکن اگر قیمت از EMA خیلی دور شده
    max_bar_range_atr     2.6     ورود نکن بعد از کندل خسته
    min_sl_spread_mult    3.0     کف استاپ نسبت به اسپرد
    min_stop_atr_mult     0.0     کف استاپ نسبت به ATR (پیش‌فرض خاموش)

همین‌طور شمارنده‌های gate_stats موتور: چند سیگنال ساخته شد، چند تا در
کول‌داون یا گیت «کندل تازه» مرد، و چند تا واقعاً باز شد.

این ابزار هیچ‌کدام را انتخاب نمی‌کند. همه را گزارش می‌کند و می‌گوید هر
تغییر چند معامله و چند دلار جابه‌جا کرد. هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import true_replay as tr  # noqa: E402

SCRIPT_VERSION = "2026-12-05.1"


def run_span(bars_all, days_list, sym, digits, usd_unit, spread, commission,
             spec, params: dict[str, Any]) -> dict[str, Any]:
    """کل بازه با یک تنظیم. آمار تجمعی gate و لیست معاملات بسته‌شده."""
    from trade_mcp.m5_candle_trend_engine import (
        M5CandleTrendEngine, build_m5_pullback_config,
    )
    from collections import Counter

    gates: Counter = Counter()
    signals = 0
    trades: list[dict[str, Any]] = []
    per_day: list[tuple[str, float]] = []

    for day in days_list:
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
        eng.seed_m1_bars(warmup[-800:], server_now_ts=float(todays[0][0]))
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

        gates.update(eng.gate_stats)
        signals += int(eng.gate_total)
        for w in closed:
            t = dict(w)
            t["_day"] = f"{day:%Y-%m-%d}"
            trades.append(t)
        gross = sum(float(w.get("net_pnl_usd", 0.0)) for w in closed)
        lots = sum(abs(float(w.get("total_volume", 0.0))) for w in closed)
        per_day.append((f"{day:%Y-%m-%d}", gross - commission * lots))

    gross = sum(float(w.get("net_pnl_usd", 0.0)) for w in trades)
    lots = sum(abs(float(w.get("total_volume", 0.0))) for w in trades)
    return {
        "net": gross - commission * lots,
        "trades": trades,
        "per_day": per_day,
        "gates": gates,
        "signals": signals,
    }


def reasons(trades) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for t in trades:
        r = str(t.get("exit_reason") or t.get("close_reason") or "?")
        out.setdefault(r, []).append(float(t.get("net_pnl_usd", 0.0)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="entry-filter lab (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--commission-per-lot", type=float, default=3.5)
    args = ap.parse_args()

    sym = args.symbol
    from daytrade_m1_paper_window import ReadOnlyNativeFeed
    from daytrade_mt5_readonly_check import loopback_native, exact_symbol, find, number
    from trade_mcp.config import Config, load_dotenv
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS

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

    spec = DEFAULT_ALPARI_SPECS.get(sym)
    if spec is None:
        print(f"✗ {sym} در جدول اسپک نیست.", file=sys.stderr)
        return 2
    digits = int(spec.digits)

    with loopback_native():
        feed = ReadOnlyNativeFeed(app_cfg.mcp_url, app_cfg.mcp_token, sym, timeout=20.0)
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
                usd_unit = spec.usd_per_price_unit(float(feed.fetch_quote()["bid"]))
            except Exception:
                usd_unit = float(spec.contract_size)

        print(f"{'='*78}")
        print(f"ENTRY LAB  —  {sym}   [v{SCRIPT_VERSION}]")
        print(f"{'='*78}")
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
                seen.add(t); uniq.append(b)
        bars_all = sorted(uniq, key=lambda b: float(b[0]))
        print(f"  {len(bars_all)} کندل M1  ({len(bars_all)//1440} روز تقریبی)")

    days = []
    for d in sorted({datetime.fromtimestamp(float(b[0]), tz=timezone.utc).strftime("%Y-%m-%d")
                     for b in bars_all}):
        day = datetime.strptime(d, "%Y-%m-%d")
        lo, hi = day.timestamp(), (day + timedelta(days=1)).timestamp()
        if sum(1 for b in bars_all if lo <= float(b[0]) < hi) >= 200:
            days.append(day)
    days = days[-args.days:]
    half = len(days) // 2
    d1, d2 = days[:half], days[half:]
    print(f"  روزهای قابل استفاده: {len(days)}  (نیمه۱ {len(d1)}، نیمه۲ {len(d2)})")
    print()

    # ── ۱) پایه ──
    print(f"{'='*78}")
    print("  ۱) پایه — تنظیم فعلی")
    print(f"{'='*78}")
    base1 = run_span(bars_all, d1, sym, digits, usd_unit, spread, args.commission_per_lot, spec, {})
    base2 = run_span(bars_all, d2, sym, digits, usd_unit, spread, args.commission_per_lot, spec, {})
    print(f"  نیمه۱ {base1['net']:>+10.2f}  ({len(base1['trades'])} معامله)")
    print(f"  نیمه۲ {base2['net']:>+10.2f}  ({len(base2['trades'])} معامله)")
    print(f"  کل    {base1['net']+base2['net']:>+10.2f}  ({len(base1['trades'])+len(base2['trades'])} معامله)")
    print()

    # ── ۲) گیت‌های ورود ──
    print(f"{'='*78}")
    print("  ۲) سیگنال‌ها و گیت‌ها — چند سیگنال ساخته شد و کجا مرد")
    print(f"{'='*78}")
    g = base1["gates"] + base2["gates"]
    sig = base1["signals"] + base2["signals"]
    print(f"  سیگنال کامل (cand_side):     {sig}")
    for k in ("reached_open_path", "cooldown", "not_fresh_bar",
              "sibling_engine_open", "m1_impulse_veto", "m1_counter_veto",
              "entry_guard"):
        v = g.get(k, 0)
        if v:
            print(f"  {k:<28s} {v:>7d}   ({100.0*v/max(1,sig):.1f}٪)")
    opened = len(base1["trades"]) + len(base2["trades"])
    _lbl = "واقعاً باز شد"
    print(f"  {_lbl:<28s} {opened:>7d}   ({100.0*opened/max(1,sig):.1f}٪)")
    print()
    print("  ⓘ گیت‌های دیگر (spread_ok / not_climax / session) قبل از سیگنال")
    print("    فیلتر می‌کنند، پس در این شمارش نیستند. برای دیدن آن‌ها، بخش ۳.")
    print()

    # ── ۳) فیلترهای ورود، یکی‌یکی ──
    print(f"{'='*78}")
    print("  ۳) فیلترهای ورود — هر کدام تنها تغییر می‌کند")
    print(f"{'='*78}")
    tests = [
        ("پایه", {}),
        ("ATR/اسپرد 1.0", {"min_atr_spread_mult": 1.0}),
        ("ATR/اسپرد 2.0", {"min_atr_spread_mult": 2.0}),
        ("ATR/اسپرد 3.0", {"min_atr_spread_mult": 3.0}),
        ("کلیماکس 1.2", {"max_climax_atr": 1.2}),
        ("کلیماکس 3.0", {"max_climax_atr": 3.0}),
        ("کندل خسته 1.8", {"max_bar_range_atr": 1.8}),
        ("کندل خسته 4.0", {"max_bar_range_atr": 4.0}),
        ("کف استاپ 2.0", {"min_stop_atr_mult": 2.0}),
        ("کف استاپ 2.5", {"min_stop_atr_mult": 2.5}),
        ("کف اسپرد 5.0", {"min_sl_spread_mult": 5.0}),
        ("کول‌داون 0", {"cooldown_sec": 0.0}),
        ("کول‌داون 600", {"cooldown_sec": 600.0}),
        ("حداکثر نگه‌داری 18", {"max_hold_bars": 18}),
        ("حداکثر نگه‌داری 72", {"max_hold_bars": 72}),
    ]
    print(f"  {'تغییر':<20s} {'نیمه۱':>10s} {'نیمه۲':>10s} {'کل':>10s} {'معامله':>8s} {'ضد پایه':>9s}")
    print("  " + "-" * 74)
    base_tot = base1["net"] + base2["net"]
    base_n = len(base1["trades"]) + len(base2["trades"])
    for name, par in tests:
        a = run_span(bars_all, d1, sym, digits, usd_unit, spread, args.commission_per_lot, spec, par)
        b = run_span(bars_all, d2, sym, digits, usd_unit, spread, args.commission_per_lot, spec, par)
        tot = a["net"] + b["net"]
        n = len(a["trades"]) + len(b["trades"])
        mark = "—" if name == "پایه" else f"{tot-base_tot:+.2f}"
        print(f"  {name:<20s} {a['net']:>+10.2f} {b['net']:>+10.2f} {tot:>+10.2f}"
              f" {n:>8d} {mark:>9s}")
    print()

    # ── ۴) چرا معامله‌ها بسته می‌شوند ──
    print(f"{'='*78}")
    print("  ۴) دلیل بسته شدن — پایه")
    print(f"{'='*78}")
    rs = reasons(base1["trades"] + base2["trades"])
    print(f"  {'دلیل':<16s} {'تعداد':>7s} {'جمع':>11s} {'میانگین':>10s}")
    print("  " + "-" * 48)
    for r, v in sorted(rs.items(), key=lambda kv: sum(kv[1])):
        print(f"  {r:<16s} {len(v):>7d} {sum(v):>+11.2f} {sum(v)/len(v):>+10.2f}")
    print()
    print("  ⓘ اگر یک دلیل همیشه مثبت و یکی همیشه منفی است، موتور")
    print("    دارد روی تفاوت این دو کار می‌کند — نه روی جهت بازار.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
