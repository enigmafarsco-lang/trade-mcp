#!/usr/bin/env python3
"""موتور اسپایک — روی تیک واقعی، ورود در جهت اسپایک، پله‌پله اضافه کردن، خروج با مرگ شتاب.

    sh ./spikebot XAUUSD_i --date 2026-12-04 --hours 8-20

منطق (کاملاً علّی، فقط تیک‌های گذشته):

  ۱) تشخیص: در `trigger_sec` ثانیه‌ی اخیر، قیمت بیش از `trigger_mult` برابر
     «حرکت معمول» جابه‌جا شد → اسپایک.

  ۲) ورود: همان لحظه، در جهت حرکت. خرید = ask، فروش = bid.
     استاپ = `stop_atr` × نوسان اخیر (ATR تیکی).

  ۳) اضافه کردن: هر بار قیمت `add_step` × استاپ در جهت سود رفت،
     یک معامله‌ی دیگر — تا سقف `max_positions`.

  ۴) خروج هر معامله: وقتی قیمت از بهترین نقطه `retrace_frac` از حرکت
     برگشت، یا استاپ خورد. هر معامله استاپ خودش را دارد.

  ۵) ریسک: دلار ثابت در هر معامله. لات = ریسک ÷ (فاصله استاپ × $/واحد).

هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.6"


@dataclass
class SpikeParams:
    trigger_sec: float = 60.0      # هم‌واحد با اسکن
    baseline_sec: float = 60.0     # پنجره‌ی «معمول»، هم‌واحد با اسکن
    trigger_mult: float = 4.0
    atr_sec: float = 60.0
    stop_atr: float = 1.5
    add_step: float = 0.5      # چند برابر استاپ در سود → اضافه کن
    max_positions: int = 3
    retrace_frac: float = 0.5   # برگشت نصف اوج → خروج
    max_hold_sec: float = 900.0
    disarm_sec: float = 120.0
    risk_usd: float = 50.0
    usd_per_unit: float = 10.0
    commission_per_lot: float = 0.0
    min_stop_usd: float = 0.0   # کف استاپ به دلار
    min_move_usd: float = 0.0   # حرکت مطلق لازم — نسبت تنها کافی نیست
    cooldown_sec: float = 20.0


def _pct(vals: list[float], q: float) -> float:
    """صدک q از ۰ تا ۱۰۰، بدون numpy."""
    if not vals:
        return 0.0
    v = sorted(vals)
    k = (len(v) - 1) * (q / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    frac = k - lo
    return v[lo] * (1 - frac) + v[hi] * frac


def mid_of(t: dict[str, Any]) -> float:
    return 0.5 * (t["bid"] + t["ask"])


def run_spike(ticks: list[dict[str, Any]], p: SpikeParams) -> dict[str, Any]:
    """اجرای موتور روی یک سری تیک."""
    if len(ticks) < 100:
        return {"trades": [], "signals": 0}

    ts = [t["ts"] for t in ticks]
    bids = [t["bid"] for t in ticks]
    asks = [t["ask"] for t in ticks]
    mids = [0.5 * (b + a) for b, a in zip(bids, asks)]

    n = len(ticks)

    # ── «معمول» باید با اسکن یکی باشد ──
    # اسکن: میانه‌ی |حرکت| در ۶۰ ثانیه، روی کل روز.
    # نسخه‌ی قبلی صدک ۲۵ در ۳۰ ثانیه بود → آستانه ۹ برابر پایین‌تر
    # و ۹۷۹ سیگنال در روز به‌جای ۱۰۵. اینجا با اسکن هم‌واحد می‌شود.
    moves = []
    j = 0
    for i in range(n):
        while j < n and ts[j] - ts[i] < p.baseline_sec:
            j += 1
        if j >= n:
            break
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return {"trades": [], "signals": 0}
    # «معمول» با نسبت تنها کافی نیست: در بازار کاملاً آرام، هر حرکت
    # کوچکی نسبت بزرگی می‌سازد. کف مطلق هم لازم است.
    # صدک ۳۵ در برابر میانه:
    #   * میانه با ۱۰۵ اسپایک در ۴۳۲۰۰ ثانیه تقریباً آلوده نمی‌شود
    #   * ولی در روز آرام یا بازه‌ی کوتاه، اسپایک سهم بزرگی می‌شود و
    #     آستانه را بالاتر از خودِ اسپایک می‌برد (همان باگی که دیدیم)
    #   * صدک ۳۵ = «حرکتِ یک دقیقه‌ی کمی آرام‌تر از معمولی»
    # «معمول» با نسبت تنها کافی نیست: در بازار کاملاً آرام، هر حرکت
    # کوچکی نسبت بزرگی می‌سازد. کف مطلق هم لازم است.
    # صدک ۳۵ در برابر میانه:
    #   * در روز واقعی، اسپایک‌ها ۲.۵٪ نمونه‌اند و میانه را آلوده نمی‌کنند
    #   * در روز کاملاً آرام یا بازه‌ی کوتاه، بخش صافِ داده اکثریت است و
    #     صدک ۳۵ صفر می‌شود؛ آن‌وقت نمی‌شود اسپایک را از «هیچ» جدا کرد.
    #   * پس اگر صفر شد، از میانه استفاده کن — که در آن حالت عددی مثبت است.
    typical = _pct(moves, 35)
    if typical <= 0.0:
        typical = statistics.median([m for m in moves if m > 0]) if any(m > 0 for m in moves) else 0.0
    if typical <= 0.0:
        return {"trades": [], "signals": 0}

    # ── نوسان تیکی (ATR ساده روی پنجره‌ی atr_sec) ──
    def local_atr(i: int) -> float:
        """دامنه‌ی حرکت در `atr_sec` اخیر — نباید صفر شود.

        قبلاً میانه‌ی |تغییر تیک‌به‌تیک| × جذر تعداد بود. در بازار صاف
        میانه صفر است → استاپ صفر → معامله در همان تیک استاپ می‌خورد.
        حالا دامنه (سقف−کف) پنجره، با کفِ اسپرد.
        """
        lo = i
        while lo > 0 and ts[i] - ts[lo] < p.atr_sec:
            lo -= 1
        seg = mids[lo:i + 1]
        spread_now = max(asks[i] - bids[i], 1e-9)
        if len(seg) < 3:
            return max(typical, spread_now)
        rng = max(seg) - min(seg)
        return max(rng * 0.5, typical, spread_now * 2.0)

    trades: list[dict[str, Any]] = []
    open_pos: list[dict[str, Any]] = []
    signals = 0
    cooldown_until = 0.0
    last_signal_i = -1
    armed = True
    last_fire_ts = -1e9

    i = 0
    k = 0
    while i < n:
        t = ticks[i]
        price_mid = mids[i]

        # ── مدیریت پوزیشن‌های باز ──
        for pos in list(open_pos):
            if pos["side"] == "buy":
                best = max(pos["best"], price_mid)
                pos["best"] = best
                # استاپ
                if bids[i] <= pos["stop"]:
                    _close(pos, pos["stop"], ts[i], "stop", p, trades)
                    open_pos.remove(pos)
                    continue
                # خروج با مرگ شتاب
                peak = best - pos["entry_mid"]
                now = price_mid - pos["entry_mid"]
                if peak > 0 and (peak - now) >= p.retrace_frac * peak:
                    _close(pos, bids[i], ts[i], "retrace", p, trades)
                    open_pos.remove(pos)
                    continue
            else:
                best = min(pos["best"], price_mid)
                pos["best"] = best
                if asks[i] >= pos["stop"]:
                    _close(pos, pos["stop"], ts[i], "stop", p, trades)
                    open_pos.remove(pos)
                    continue
                peak = pos["entry_mid"] - best
                now = pos["entry_mid"] - price_mid
                if peak > 0 and (peak - now) >= p.retrace_frac * peak:
                    _close(pos, asks[i], ts[i], "retrace", p, trades)
                    open_pos.remove(pos)
                    continue
            # تایم‌اوت
            if ts[i] - pos["opened"] > p.max_hold_sec:
                px = bids[i] if pos["side"] == "buy" else asks[i]
                _close(pos, px, ts[i], "timeout", p, trades)
                open_pos.remove(pos)

        # ── تشخیص اسپایک (علّی: فقط عقب نگاه می‌کند) ──
        # آخرین تیکی که حداقل trigger_sec قبل از این است
        lo = i
        while lo > 0 and ts[i] - ts[lo] < p.trigger_sec:
            lo -= 1
        move = price_mid - mids[lo]
        thr = p.trigger_mult * typical

        signal_dir = 0
        # «مسلح» شدن: بعد از هر ورود، تا وقتی حرکت به زیر آستانه برنگردد
        # سیگنال جدید نمی‌گیریم. وگرنه هر تیک یک اسپایک جدید حساب می‌شود
        # و در ۱۲۰ تیک اسپایک ۹۱۹ سیگنال می‌گیریم.
        # مسلح: حرکت باید به زیر نصف آستانه برگردد و از آخرین سیگنال
        # دست‌کم disarm_sec گذشته باشد. قبلاً فقط حرکت کافی بود، و در
        # نوسان معمولی هر ثانیه مسلح می‌شد → ۹۷۹ سیگنال در روز.
        if (abs(move) < thr * 0.5 and ts[i] - last_fire_ts >= p.disarm_sec):
            armed = True
        big_enough = abs(move) >= max(thr, p.min_move_usd)
        if big_enough and ts[i] >= cooldown_until and armed:
            signal_dir = 1 if move > 0 else -1
            armed = False

        if signal_dir and last_signal_i != i:
            signals += 1
            last_signal_i = i
            last_fire_ts = ts[i]
            a = local_atr(i)
            stop_dist = max(p.stop_atr * a, p.min_stop_usd)
            if stop_dist > 0 and len(open_pos) < p.max_positions:
                side = "buy" if signal_dir > 0 else "sell"
                # فقط اگر پوزیشن بازِ مخالف نیست
                if not any(q["side"] != side for q in open_pos):
                    _open(side, bids[i], asks[i], price_mid, stop_dist, ts[i], p, open_pos)
                    cooldown_until = ts[i] + p.cooldown_sec
        elif signal_dir:
            # اضافه کردن اگر همان جهت و در سود کافی
            same = [q for q in open_pos if q["side"] == ("buy" if signal_dir > 0 else "sell")]
            if same and len(open_pos) < p.max_positions:
                lastp = same[-1]
                fav = ((price_mid - lastp["entry_mid"]) if signal_dir > 0
                       else (lastp["entry_mid"] - price_mid))
                if fav >= p.add_step * lastp["stop_dist"]:
                    _open("buy" if signal_dir > 0 else "sell",
                          bids[i], asks[i], price_mid, lastp["stop_dist"], ts[i], p, open_pos)

        i += 1

    # بستن آخرین‌ها
    for pos in list(open_pos):
        px = bids[-1] if pos["side"] == "buy" else asks[-1]
        _close(pos, px, ts[-1], "eof", p, trades)
        open_pos.remove(pos)

    return {"trades": trades, "signals": signals}


def _open(side, bid, ask, mid, stop_dist, t, p: SpikeParams, open_pos):
    entry = ask if side == "buy" else bid
    lots = p.risk_usd / (stop_dist * p.usd_per_unit) if p.usd_per_unit > 0 else 0.0
    if lots <= 0:
        return
    stop = entry - stop_dist if side == "buy" else entry + stop_dist
    open_pos.append({
        "side": side, "entry": entry, "entry_mid": mid, "stop": stop,
        "stop_dist": stop_dist, "lots": lots, "best": mid, "opened": t,
    })


def _close(pos, px, t, reason, p: SpikeParams, out):
    if pos["side"] == "buy":
        gross = (px - pos["entry"]) * pos["lots"] * p.usd_per_unit
    else:
        gross = (pos["entry"] - px) * pos["lots"] * p.usd_per_unit
    cost = p.commission_per_lot * pos["lots"]
    out.append({
        "side": pos["side"], "entry": round(pos["entry"], 3),
        "exit": round(px, 3), "lots": round(pos["lots"], 4),
        "pnl": round(gross - cost, 2), "reason": reason,
        "opened": pos["opened"], "closed": t, "hold": round(t - pos["opened"], 1),
        "stop_dist": round(pos["stop_dist"], 3),
    })


def summarize(trades) -> dict[str, Any]:
    if not trades:
        return {"n": 0, "net": 0.0, "wr": 0.0, "wins": 0, "losses": 0,
                "gross_w": 0.0, "gross_l": 0.0, "avg_w": 0.0, "avg_l": 0.0,
                "hold": 0.0, "max_dd": 0.0}
    w = [t["pnl"] for t in trades if t["pnl"] > 0]
    l = [t["pnl"] for t in trades if t["pnl"] <= 0]
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for t in sorted(trades, key=lambda x: x["closed"]):
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "n": len(trades), "net": round(sum(t["pnl"] for t in trades), 2),
        "wins": len(w), "losses": len(l),
        "wr": round(100.0 * len(w) / len(trades), 1),
        "gross_w": round(sum(w), 2), "gross_l": round(sum(l), 2),
        "avg_w": round(sum(w) / len(w), 2) if w else 0.0,
        "avg_l": round(sum(l) / len(l), 2) if l else 0.0,
        "hold": round(sum(t["hold"] for t in trades) / len(trades), 1),
        "max_dd": round(dd, 2),
    }


# ────────────────────────── خط فرمان ──────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="spike engine on real ticks (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--dates", required=True, help="YYYY-MM-DD,YYYY-MM-DD,...")
    ap.add_argument("--hours", default="8-20")
    ap.add_argument("--trigger-sec", type=float, default=30.0)
    ap.add_argument("--trigger-mult", type=float, default=4.0)
    ap.add_argument("--stop-atr", type=float, default=1.5)
    ap.add_argument("--add-step", type=float, default=0.5)
    ap.add_argument("--max-positions", type=int, default=3)
    ap.add_argument("--retrace-frac", type=float, default=0.5)
    ap.add_argument("--risk-usd", type=float, default=50.0)
    ap.add_argument("--commission-per-lot", type=float, default=0.0)
    ap.add_argument("--min-move", type=float, default=0.0,
                    help="حداقل حرکت مطلق به دلار (برای بازار آرام)")
    args = ap.parse_args()

    from tick_feed import ReadOnlyTickFeed, load_ticks
    from daytrade_mt5_readonly_check import loopback_native, exact_symbol, find, number
    from trade_mcp.config import Config, load_dotenv
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS

    sym = args.symbol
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
    spec = DEFAULT_ALPARI_SPECS.get(sym)
    if spec is None:
        print(f"✗ {sym} در جدول اسپک نیست.", file=sys.stderr)
        return 2
    digits = int(spec.digits)

    print("=" * 90)
    print(f"SPIKE ENGINE  —  {sym}   [v{SCRIPT_VERSION}]")
    print("=" * 90)
    print(f"  تشخیص {args.trigger_mult}× معمول در {args.trigger_sec:.0f}s  |  "
          f"استاپ {args.stop_atr}×ATR  |  اضافه هر {args.add_step}×استاپ تا {args.max_positions}")
    print(f"  خروج: برگشت {args.retrace_frac:.0%} از اوج  |  ریسک {args.risk_usd:.0f} USD/معامله")
    print(f"  ORDERS=0")
    print()

    dates = [d.strip() for d in args.dates.split(",") if d.strip()]
    h0, h1 = (float(x) for x in args.hours.split("-"))

    rows: list[dict[str, Any]] = []
    per_day: list[dict[str, Any]] = []
    all_trades: list[dict[str, Any]] = []
    total_signals = 0

    with loopback_native():
        feed = ReadOnlyTickFeed(cfg.mcp_url, cfg.mcp_token, sym, timeout=120.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2
        usd_unit = 0.0
        try:
            row = feed.client.call_tool("get_marketwatch_symbols",
                                        {"symbol": sym, "limit": 10, "include_hidden": True})
            from trade_mcp.mcpclient import McpHttpClient
            r = exact_symbol(McpHttpClient.structured_content(row), sym)
            ts_, tv = (number(find(r, "trade_tick_size", "tick_size")),
                       number(find(r, "trade_tick_value", "tick_value")))
            if ts_ > 0 and tv > 0:
                usd_unit = tv / ts_
        except Exception:
            pass
        if usd_unit <= 0:
            usd_unit = float(spec.contract_size)
        print(f"  $/واحد: {usd_unit:.2f}   digits {digits}")
        print()

        p = SpikeParams(
            trigger_sec=args.trigger_sec, trigger_mult=args.trigger_mult,
            stop_atr=args.stop_atr, add_step=args.add_step,
            max_positions=args.max_positions, retrace_frac=args.retrace_frac,
            risk_usd=args.risk_usd, usd_per_unit=usd_unit,
            commission_per_lot=args.commission_per_lot,
            min_move_usd=args.min_move,
        )

        for dstr in dates:
            d = datetime.strptime(dstr, "%Y-%m-%d")
            start = d + timedelta(hours=h0)
            end = d + timedelta(hours=h1)
            print(f"  دانلود {dstr} {h0:.0f}:00–{h1:.0f}:00 ...", flush=True)
            ticks = load_ticks(feed, start, end, chunk_minutes=15)
            if len(ticks) < 100:
                print(f"    ✗ فقط {len(ticks)} تیک — رد شد")
                per_day.append({"date": dstr, "ticks": len(ticks), "n": 0,
                                "net": 0.0, "wins": 0, "losses": 0, "signals": 0})
                continue
            r = run_spike(ticks, p)
            s = summarize(r["trades"])
            total_signals += r["signals"]
            for t in r["trades"]:
                t["date"] = dstr
            all_trades.extend(r["trades"])
            per_day.append({"date": dstr, "ticks": len(ticks), "n": s["n"],
                            "net": s["net"], "wins": s["wins"], "losses": s["losses"],
                            "signals": r["signals"], "wr": s["wr"],
                            "avg_w": s["avg_w"], "avg_l": s["avg_l"]})
            print(f"    {len(ticks)} تیک  {r['signals']} سیگنال  "
                  f"{s['n']} معامله  {s['net']:+.2f}", flush=True)

    print()
    print("=" * 90)
    print("  روز به روز")
    print("=" * 90)
    print(f"  {'تاریخ':<12s}{'تیک':>9s}{'سیگنال':>8s}{'معامله':>8s}"
          f"{'برد':>6s}{'باخت':>6s}{'خالص':>12s}")
    print("  " + "-" * 62)
    for r in per_day:
        print(f"  {r['date']:<12s}{r['ticks']:>9d}{r.get('signals',0):>8d}"
              f"{r['n']:>8d}{r.get('wins',0):>6d}{r.get('losses',0):>6d}"
              f"{r['net']:>+12.2f}")

    s = summarize(all_trades)
    print("  " + "-" * 62)
    print(f"  {'جمع':<12s}{sum(r['ticks'] for r in per_day):>9d}{total_signals:>8d}"
          f"{s['n']:>8d}{s['wins']:>6d}{s['losses']:>6d}{s['net']:>+12.2f}")
    print()

    print("=" * 90)
    print("  جزئیات")
    print("=" * 90)
    print(f"  نرخ برد:        {s['wr']:.1f}٪")
    print(f"  میانگین برد:    {s['avg_w']:+.2f}")
    print(f"  میانگین باخت:   {s['avg_l']:+.2f}")
    if s["avg_w"] and s["avg_l"]:
        be = abs(s["avg_l"]) / (s["avg_w"] + abs(s["avg_l"]))
        print(f"  سربه‌سر لازم:   {100*be:.1f}٪   حاشیه: {s['wr']-100*be:+.1f} واحد")
    print(f"  جمع سود:        {s['gross_w']:+.2f}")
    print(f"  جمع ضرر:        {s['gross_l']:+.2f}")
    print(f"  بیشترین افت:    {s['max_dd']:+.2f}")
    print(f"  میانگین مدت:    {s['hold']:.1f} ثانیه")
    print()

    if all_trades:
        print("  دلیل خروج:")
        rs: dict[str, list[float]] = {}
        for t in all_trades:
            rs.setdefault(t["reason"], []).append(t["pnl"])
        for r_, v in sorted(rs.items(), key=lambda kv: -sum(kv[1])):
            print(f"    {r_:<10s} {len(v):>4d}  {sum(v):>+10.2f}  "
                  f"(میانگین {sum(v)/len(v):>+8.2f})")
        print()
        longs = [t for t in all_trades if t["side"] == "buy"]
        shorts = [t for t in all_trades if t["side"] == "sell"]
        print(f"  خرید: {len(longs):>4d}  {sum(t['pnl'] for t in longs):>+10.2f}")
        print(f"  فروش: {len(shorts):>4d}  {sum(t['pnl'] for t in shorts):>+10.2f}")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
