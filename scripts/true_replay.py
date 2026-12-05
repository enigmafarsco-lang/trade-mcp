#!/usr/bin/env python3
"""موتور واقعی روی کندل واقعی M1، tick به tick، روز به روز. لاگ تصمیم نمی‌دهد.

    sh ./replay NAS100_i --days 1
    sh ./replay --all --days 1 --commission-per-lot 3.5

فرقش با `simple`: آن یکی تصمیم‌های خرید/فروش را از *لاگ* می‌خواند. این یکی
موتور را از صفر روی کندل M1 می‌راند و موتور خودش تصمیم می‌گیرد. اگر جواب
این دو یکی نبود، یعنی موتور و لاگ یکی نیستند — و آن خودش یک یافته است.

  * کندل M1 از MT5، فقط خواندن
  * هر کندل M1 = دو tick (open، close) با اسپرد بروکر
  * موتور: M5CandleTrendEngine همان‌طور که لایو اجرا می‌شود
  * هر روز جدا؛ موجودی هر روز از صفر
  * کمیسیون با --commission-per-lot
  * هیچ سفارشی نمی‌رود (ORDERS=0)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.1"


def _clock_day(back: int, now: datetime | None = None) -> datetime:
    base = now or datetime.now(timezone.utc).replace(tzinfo=None)
    d = base - timedelta(days=back)
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


def fetch_range(feed: Any, period: str, start: datetime, end: datetime,
                limit: int = 1450) -> list[list[float]]:
    """کندل در یک بازه‌ی تاریخی مشخص.

    fetch_m1_bars فید فقط «آخرین N دقیقه تا الان» می‌دهد، پس برای روزهای
    گذشته بی‌فایده است. این تابع datetime_from/datetime_to می‌فرستد.
    """
    from daytrade_mt5_readonly_check import Blocked, compact_bars
    try:
        data = feed._call("get_chart_history", {
            "symbol": feed.symbol,
            "period": period,
            "datetime_from": start.isoformat(timespec="seconds"),
            "datetime_to": end.isoformat(timespec="seconds"),
            "limit": int(limit),
        })
        bars, _ = compact_bars(data)
        return bars
    except Blocked as exc:
        if getattr(exc, "reason", None) in ("empty_data", "insufficient_history"):
            return []
        raise


def server_now(feed: Any) -> datetime | None:
    """ساعت سرور بروکر. ساعت سیستم ممکن است اختلاف زمانی داشته باشد."""
    from daytrade_mt5_readonly_check import find, timestamp
    try:
        clock = feed._call("get_time_information", {})
    except Exception:
        return None
    raw = find(clock, "trade_server_time") or find(clock, "trade_server_last_known_time")
    dt = timestamp(raw)
    return dt.replace(tzinfo=None) if dt is not None else None


def _spread_of(feed: Any) -> float:
    try:
        q = feed.fetch_quote()
        s = float(q["ask"]) - float(q["bid"])
        if s > 0:
            return s
    except Exception:
        pass
    return 0.0


def run_symbol(sym: str, days: int, commission: float, risk_mult: float,
               out: list[dict[str, Any]], app_cfg: Any) -> float:
    from daytrade_m1_paper_window import ReadOnlyNativeFeed
    from trade_mcp.m5_candle_trend_engine import (
        M5CandleTrendEngine, build_m5_pullback_config,
    )
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS

    spec = DEFAULT_ALPARI_SPECS[sym]
    digits = int(spec.digits)
    usd_unit = 0.0

    feed = ReadOnlyNativeFeed(app_cfg.mcp_url, app_cfg.mcp_token, sym, timeout=20.0)
    try:
        # فقط دست‌دادن جلسه را می‌کنیم، نه connect() فید.
        # connect() فید، مشخصات نماد را هم می‌خواهد و اگر MT5 یکی از فیلدها را
        # گزارش نکند، «missing_broker_spec» می‌دهد — در حالی که کندل مشکلی ندارد.
        feed.client.connect()
    except Exception as e:
        msg = str(e)
        if "not initialized" in msg:
            print(f"     ✗ جلسه‌ی MCP ساخته نشد: {e}")
        elif "Connection refused" in msg or "cannot reach" in msg:
            print("     ✗ MT5 جواب نمی‌دهد — سرور MCP خاموش است.")
            print("       متاتریدر → Tools → Options → MCP")
        else:
            print(f"     ✗ اتصال: {type(e).__name__}: {e}")
        return None

    # قیمت و اسپرد — ولی شکستش کشنده نیست، چون کندل داریم.
    bid0 = ask0 = 0.0
    try:
        q = feed.fetch_quote()
        bid0, ask0 = float(q["bid"]), float(q["ask"])
    except Exception as e:
        print(f"     ⚠ قیمت زنده نیامد ({type(e).__name__}). اسپرد صفر گرفته می‌شود.")

    # $ هر ۱.۰۰ حرکت برای ۱ لات. اول از مشخصات واقعی بروکر، بعد از جدول ثابت.
    usd_unit = 0.0
    try:
        row = feed._call("get_marketwatch_symbols",
                         {"symbol": sym, "limit": 10, "include_hidden": True})
        from daytrade_m1_paper_window import enrich_spec
        from daytrade_mt5_readonly_check import exact_symbol, find, number
        r = exact_symbol(row, sym)
        tick_size = number(find(r, "trade_tick_size", "tick_size"))
        tick_value = number(find(r, "trade_tick_value", "tick_value"))
        if tick_size > 0 and tick_value > 0:
            usd_unit = tick_value / tick_size
            print(f"     $/واحد از بروکر: {usd_unit:.4f}"
                  f"  (tick_value {tick_value} / tick_size {tick_size})")
    except Exception as e:
        print(f"     ⚠ مشخصات بروکر نیامد ({type(e).__name__}), از جدول ثابت حساب می‌شود")

    if usd_unit <= 0:
        usd_unit = spec.usd_per_price_unit(bid0) if bid0 > 0 else float(spec.contract_size)
        print(f"     $/واحد از جدول: {usd_unit:.4f}")

    now_srv = server_now(feed)
    if now_srv is None:
        print("     ⚠ ساعت سرور نیامد، ساعت سیستم استفاده می‌شود")
        now_srv = datetime.now(timezone.utc).replace(tzinfo=None)

    spread = _spread_of(feed)
    if spread <= 0:
        spread = max(10 ** (-digits) * 2, 1e-6)

    print(f"  ── {sym} ──")
    print(f"     قیمت {bid0:.{digits}f}  اسپرد {spread:.{digits}f}"
          f"  $/واحد {usd_unit:.2f}  digits {digits}")

    # ── کندل را یک بار برای کل بازه بگیر (نه هر روز جدا) ──
    first_day = _clock_day(days, now_srv)
    fetch_start = first_day - timedelta(days=3)   # سه روز گرم‌کردن قبل از اولین روز
    fetch_end = _clock_day(0, now_srv) + timedelta(days=1)

    print(f"     دانلود {fetch_start:%Y-%m-%d} تا {fetch_end:%Y-%m-%d} ...", flush=True)
    all_bars: list[list[float]] = []
    cursor = fetch_start
    while cursor < fetch_end:
        step = min(cursor + timedelta(days=1), fetch_end)
        got = fetch_range(feed, "M1", cursor, step, limit=1450)
        all_bars.extend(got)
        print(f"       {cursor:%Y-%m-%d}: {len(got):>4d}", flush=True)
        cursor = step
    # حذف تکراری‌ها، مرتب بر اساس زمان
    seen_ts = set()
    uniq = []
    for b in all_bars:
        t = float(b[0])
        if t in seen_ts:
            continue
        seen_ts.add(t)
        uniq.append(b)
    all_bars = sorted(uniq, key=lambda b: float(b[0]))
    if not all_bars:
        print("     ✗ هیچ کندلی نیامد.")
        return None
    print(f"     جمع {len(all_bars)} کندل M1 یکتا")

    sym_total = 0.0
    ran_any = False
    for back in range(days, 0, -1):
        day = _clock_day(back, now_srv)
        end = day + timedelta(days=1)
        bars = all_bars
        if not bars:
            continue

        # جدا کردن بارهای همان روز (UTC)
        lo_ts = day.timestamp()
        hi_ts = end.timestamp()
        todays = [b for b in bars if lo_ts <= float(b[0]) < hi_ts]
        warmup = [b for b in bars if float(b[0]) < lo_ts]
        if len(todays) < 30:
            wd = day.strftime("%a")
            print(f"     {day:%Y-%m-%d} ({wd}): فقط {len(todays)} کندل — رد شد")
            continue
        ran_any = True

        cfg = build_m5_pullback_config(
            symbol=sym,
            usd_per_price_unit=usd_unit,
            volume_min=float(spec.volume_min),
            volume_step=float(spec.volume_step),
            digits=digits,
            risk_multiplier=risk_mult,
        )
        eng = M5CandleTrendEngine(cfg=cfg, initial_capital_usd=10000.0)

        # گرم‌کردن با کندل‌های قبل از این روز
        now_ts = float(todays[0][0])
        if len(warmup) < 200:
            print(f"     ⚠ {day:%Y-%m-%d}: فقط {len(warmup)} کندل گرم‌کردن"
                  f" (موتور ۲۰۰+ می‌خواهد تا آماده شود)")
        eng.seed_m1_bars(warmup[-600:], server_now_ts=now_ts)

        closed: list[dict[str, Any]] = []
        for b in todays:
            ts = float(b[0])
            o, c = float(b[1]), float(b[4])
            for px, t in ((o, ts), (c, ts + 59.0)):
                bid = px - spread / 2.0
                ask = px + spread / 2.0
                evs = eng.on_tick(ts=t, bid=bid, ask=ask)
                for ev in evs:
                    if isinstance(ev, dict) and ev.get("type") == "CLOSE_ALL":
                        w = ev.get("wave")
                        if isinstance(w, dict):
                            closed.append(w)

        # هر چه باز مانده، با آخرین قیمت ببند
        last = todays[-1]
        o_last, c_last = float(last[1]), float(last[4])
        ts_last = float(last[0]) + 59.0
        tail = eng.force_close_open(ts=ts_last, bid=c_last - spread / 2.0,
                                    ask=c_last + spread / 2.0, reason="day_end")
        if isinstance(tail, dict):
            closed.append(tail)

        gross = sum(float(w.get("net_pnl_usd", 0.0)) for w in closed)
        lots = sum(abs(float(w.get("total_volume", 0.0))) for w in closed)
        cost = commission * lots
        net = gross - cost
        wins = sum(1 for w in closed if float(w.get("net_pnl_usd", 0.0)) > 0)
        sym_total += net
        print(f"     {day:%Y-%m-%d}  {len(todays):>4d} کندل  {len(closed):>3d} معامله"
              f"  {net:>+9.2f}  برد {wins}/{len(closed) if closed else 0}")
        out.append({"symbol": sym, "day": f"{day:%Y-%m-%d}", "bars": len(todays),
                    "trades": len(closed), "net": round(net, 2),
                    "lots": round(lots, 2)})
    if not ran_any:
        print("     ✗ هیچ روزی اجرا نشد.")
        return None
    return sym_total


def main() -> int:
    ap = argparse.ArgumentParser(description="true engine replay on real M1 bars (ORDERS=0)")
    ap.add_argument("symbols", nargs="*", default=[])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--days", type=int, default=1)
    ap.add_argument("--commission-per-lot", type=float, default=0.0)
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    try:
        from daytrade_m1_paper_window import ReadOnlyNativeFeed  # noqa: F401
        from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine  # noqa: F401
    except Exception as e:
        print(f"✗ ایمپورت شکست خورد: {type(e).__name__}: {e}", file=sys.stderr)
        print("  این باید روی همان ماشین با MT5 باز اجرا شود.", file=sys.stderr)
        return 2

    syms = args.symbols or (["NAS100_i", "XAGUSD_i"] if not args.all else
                            ["NAS100_i", "XAGUSD_i", "XAUUSD_i", "US500_i", "GER40_i",
                             "WTI_i", "USDJPY_i", "GBPJPY_i"])

    print("=" * 80)
    print(f"TRUE REPLAY  —  موتور روی کندل واقعی   [v{SCRIPT_VERSION}]")
    print("=" * 80)
    print(f"  {', '.join(syms)}")
    print(f"  {args.days} روز  کمیسیون {args.commission_per_lot}/لات  ORDERS=0")
    print()

    out: list[dict[str, Any]] = []
    totals: dict[str, float] = {}
    try:
        from trade_mcp.config import Config, load_dotenv
    except Exception as e:
        print(f"✗ ایمپورت config شکست خورد: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    # .env را از همه‌جای محتمل بخوان. روی این ماشین .env در ~/trade-mcp-live
    # است، نه در ~/lat-audit (که فقط کد در آن است).
    tried = []
    for cand in [Path.cwd() / ".env",
                 Path.home() / "trade-mcp-live" / ".env",
                 Path.home() / "lat-audit" / ".env",
                 ROOT / ".env"]:
        tried.append(cand)
        if cand.is_file():
            load_dotenv(cand)
    # Config فقط کلیدهای *با پیشوند* را می‌خواند: TRADE_MCP_MCP_TOKEN.
    # اگر .env کلید بدون پیشوند دارد، همان را دستی منتقل کن.
    for bare, full in (("MCP_URL", "TRADE_MCP_MCP_URL"),
                       ("MCP_TOKEN", "TRADE_MCP_MCP_TOKEN")):
        if os.environ.get(bare) and not os.environ.get(full):
            os.environ[full] = os.environ[bare]

    app_cfg = Config.from_env()

    src = next((str(c) for c in tried if c.is_file()), "(هیچ .env پیدا نشد)")
    if not app_cfg.mcp_token:
        print("✗ توکن MT5 پیدا نشد.", file=sys.stderr)
        print("  .env جست‌وجو شد:", file=sys.stderr)
        for c in tried:
            print(f"    {'✓' if c.is_file() else '✗'} {c}", file=sys.stderr)
        print("  Config فقط این کلیدها را می‌خواند:", file=sys.stderr)
        print("    TRADE_MCP_MCP_URL    (پیشوند TRADE_MCP_ اجباری است)", file=sys.stderr)
        print("    TRADE_MCP_MCP_TOKEN", file=sys.stderr)
        print("  MCP_TOKEN بدون پیشوند هم پذیرفته شد، ولی خالی بود.", file=sys.stderr)
        return 2
    print(f"  MT5: {app_cfg.mcp_url}   (کلید از {src})")
    print()

    failed: list[str] = []
    from daytrade_mt5_readonly_check import loopback_native

    for s in syms:
        try:
            with loopback_native():
                r = run_symbol(s, args.days, args.commission_per_lot,
                               args.risk_mult, out, app_cfg)
            if r is None:
                failed.append(s)
            else:
                totals[s] = r
        except Exception as e:
            print(f"  ✗ {s}: {type(e).__name__}: {e}")
            import traceback
            traceback.print_exc(limit=2)
            failed.append(s)
        print()

    print("=" * 80)
    print("  نتیجه")
    print("=" * 80)
    if not totals:
        print("  ✗ هیچ نمادی اجرا نشد. عددی وجود ندارد.")
        if failed:
            print(f"    شکست خورده: {', '.join(failed)}")
        print()
        print("  ⓘ «جمع صفر» چاپ نمی‌شود، چون صفر نیست — چیزی اجرا نشده.")
        print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
        return 3
    grand = 0.0
    for s, v in totals.items():
        print(f"  {s:16s} {v:>+10.2f}")
        grand += v
    print("  " + "-" * 28)
    print(f"  {'جمع':16s} {grand:>+10.2f}")
    if failed:
        print()
        print(f"  ⚠ این‌ها اجرا نشدند و در جمع نیستند: {', '.join(failed)}")
    print()
    print("  ⓘ این عدد از کندل واقعی و موتور واقعی آمده. لاگ خوانده نشد.")
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(f"  JSON: {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
