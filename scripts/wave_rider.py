#!/usr/bin/env python3
"""موج‌سواری روی موج بزرگ، نه پولبک کوچک.

    sh ./wave NAS100_i --days 400

فرق بنیادی با موتور فعلی (M5CandleTrendEngine):

  موتور فعلی                    این ابزار
  ────────────────────────      ──────────────────────────
  سیگنال روی M5                 سیگنال روی H1 (موج بزرگ)
  استاپ ۱.۶×ATR (تنگ)           استاپ ۲.۵×ATR یا زیر سویینگ
  breakeven در ۱.۵×ATR          هیچ breakeven‌ای نیست
  تریل در ۲.۲×ATR               تریل ۳.۰×ATR (فقط برای موج بزرگ)
  خروج در عمر ۳۶ کندل M5        خروج فقط وقتی موج برمی‌گردد
  ≈ ۱۷ معامله در روز            ≈ ۱ معامله در چند روز

منطق موج:
  کندل H1 می‌آید، اگر قیمت از سقفِ تا‌حالا θ×ATR برگردد → آن سقف یک
  «سویینگ تأییدشده» است و موج تمام شده. θ = ۱.۵×ATR.

ورود (کاملاً علّی، فقط کندل بسته):
  موج صعودی تأییدشده و کلوز بالای EMA50 و بدون پوزیشن → خرید در باز
  کندل بعد.

خروج:
  * استاپ ۲.۵×ATR از ورود، یا
  * تریل شاندلیر: بالاترین سقف از ورود منهای ۳.۰×ATR، یا
  * برگشت موج (θ×ATR از سقف).

ریسک: دلارِ ثابت در هر معامله (پیش‌فرض ۵۰ دلار)، پس دو نماد با
قیمت‌های خیلی مختلف قابل مقایسه‌اند.

هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.9"

# ────────────────────────── هسته‌ی محاسبات ──────────────────────────

@dataclass
class WaveParams:
    atr_len: int = 14
    ema_len: int = 50
    # θ: چقدر برگشت لازم است تا یک موج «تمام» حساب شود
    retrace_atr: float = 1.5
    # استاپ اولیه
    stop_atr: float = 2.5
    # تریل شاندلیر از سقف
    trail_atr: float = 3.0
    risk_usd: float = 50.0
    spread: float = 0.0
    usd_per_unit: float = 1.0
    digits: int = 2
    min_stop_spread_mult: float = 3.0
    allow_short: bool = True
    # شیب EMA: موج فقط وقتی معتبر است که EMA هم در همان جهت حرکت کند.
    # slope_atr = 0 یعنی خاموش. ۱.۰ یعنی EMA باید در یک کندل بیش از
    # ۱×ATR جابه‌جا شده باشد — که عملاً خیلی سخت است، پس پیش‌فرض ۰.
    slope_atr: float = 0.0
    ema_slope_len: int = 5


@dataclass
class WaveState:
    atr: float = 0.0
    ema: float = 0.0
    direction: int = 0          # +1 موج صعودی، -1 نزولی، 0 نامعلوم
    run_high: float = 0.0       # سقف موج جاری
    run_low: float = 0.0        # کف موج جاری
    swings: list = field(default_factory=list)
    position: dict | None = None
    trades: list = field(default_factory=list)


def _atr_wilder(bars, n):
    """ATR وایلدر، فقط کندل‌های بسته."""
    out = [0.0] * len(bars)
    trs = []
    for i, b in enumerate(bars):
        h, l = float(b[2]), float(b[3])
        pc = float(bars[i - 1][4]) if i > 0 else float(b[4])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if len(trs) < n:
        return out
    a = sum(trs[:n]) / n
    out[n - 1] = a
    for i in range(n, len(trs)):
        a = (a * (n - 1) + trs[i]) / n
        out[i] = a
    return out


def _ema(vals, n):
    out = [0.0] * len(vals)
    if not vals:
        return out
    k = 2.0 / (n + 1.0)
    e = float(vals[0])
    out[0] = e
    for i in range(1, len(vals)):
        e = float(vals[i]) * k + e * (1 - k)
        out[i] = e
    return out


def backtest_waves(h1_bars: list[list[float]], p: WaveParams,
                   start_i: int = 0) -> dict[str, Any]:
    """بک‌تست موج‌سواری. h1_bars: [ts, open, high, low, close].

    کاملاً علّی: تصمیم با کندل بسته‌ی i، اجرا در باز کندل i+1.
    استاپ و تریل داخل کندل با high/low سنجیده می‌شوند (محافظه‌کارانه).
    """
    closes = [float(b[4]) for b in h1_bars]
    atr = _atr_wilder(h1_bars, p.atr_len)
    ema = _ema(closes, p.ema_len)

    st = WaveState()
    trades: list[dict[str, Any]] = []

    i = max(p.atr_len, p.ema_len, 2)
    while i < len(h1_bars) - 1:
        b = h1_bars[i]
        ts, o, h, l, c = (float(b[0]), float(b[1]), float(b[2]),
                          float(b[3]), float(b[4]))
        a = atr[i]
        if a <= 0:
            i += 1
            continue

        # ── مدیریت پوزیشن باز (با high/low همین کندل) ──
        pos = st.position
        if pos is not None:
            if pos["side"] == "buy":
                pos["peak"] = max(pos["peak"], h)
                trail = pos["peak"] - p.trail_atr * a
                if trail > pos["stop"]:
                    pos["stop"] = trail
                    pos["trailed"] = True
                if l <= pos["stop"]:
                    _close(pos, pos["stop"], ts,
                           "trail" if pos["trailed"] else "stop", p, trades)
                    st.position = None
            else:
                pos["peak"] = min(pos["peak"], l)
                trail = pos["peak"] + p.trail_atr * a
                if trail < pos["stop"]:
                    pos["stop"] = trail
                    pos["trailed"] = True
                if h >= pos["stop"]:
                    _close(pos, pos["stop"], ts,
                           "trail" if pos["trailed"] else "stop", p, trades)
                    st.position = None

        # ── به‌روزرسانی موج (فقط کندل بسته) ──
        # سقف/کف موج جاری را دنبال کن
        if st.direction >= 0:
            st.run_high = max(st.run_high, h) if st.run_high else h
            st.run_low = min(st.run_low, l) if st.run_low else l
        if st.direction <= 0:
            st.run_low = min(st.run_low, l) if st.run_low else l
            st.run_high = max(st.run_high, h) if st.run_high else h

        theta = p.retrace_atr * a
        # موج صعودی تمام شد؟
        if st.direction >= 0 and st.run_high > 0 and (st.run_high - l) >= theta:
            st.swings.append(("up_end", st.run_high, ts))
            st.direction = -1
            st.run_low = l
            st.run_high = 0.0
        elif st.direction <= 0 and st.run_low > 0 and (h - st.run_low) >= theta:
            st.swings.append(("dn_end", st.run_low, ts))
            st.direction = 1
            st.run_high = h
            st.run_low = 0.0

        # ── ورود: باز کندل بعد ──
        if st.position is None and i + 1 < len(h1_bars):
            nxt = h1_bars[i + 1]
            n_open = float(nxt[1])
            slope = 0.0
            if i >= p.ema_slope_len:
                slope = ema[i] - ema[i - p.ema_slope_len]
            up_ok = st.direction > 0 and c > ema[i]
            dn_ok = st.direction < 0 and c < ema[i]
            if p.slope_atr > 0.0:
                up_ok = up_ok and slope > p.slope_atr * a
                dn_ok = dn_ok and slope < -p.slope_atr * a
            if up_ok:
                _open("buy", n_open, a, ts, h1_bars[i + 1][0], p, st)
            elif dn_ok and p.allow_short:
                _open("sell", n_open, a, ts, h1_bars[i + 1][0], p, st)
            if st.position is not None:
                i += 1  # از کندل ورود رد شو، مدیریت از کندل بعد

        i += 1

    # بستن آخرین پوزیشن
    if st.position is not None:
        last = h1_bars[-1]
        _close(st.position, float(last[4]), float(last[0]), "eof", p, trades)
        st.position = None

    return {"trades": trades, "swings": st.swings}


def _open(side, px, atr, sig_ts, fill_ts, p: WaveParams, st: WaveState):
    stop_dist = max(p.stop_atr * atr, p.min_stop_spread_mult * p.spread)
    if stop_dist <= 0:
        return
    lots = p.risk_usd / (stop_dist * p.usd_per_unit) if p.usd_per_unit > 0 else 0.0
    if lots <= 0:
        return
    stop = px - stop_dist if side == "buy" else px + stop_dist
    st.position = {
        "side": side, "entry": px, "stop": stop, "stop0": stop,
        "lots": lots, "peak": px, "opened": float(fill_ts),
        "stop_dist": stop_dist, "trailed": False,
    }


def _close(pos, px, ts, reason, p: WaveParams, out: list):
    diff = (px - pos["entry"]) if pos["side"] == "buy" else (pos["entry"] - px)
    pnl = diff * pos["lots"] * p.usd_per_unit
    out.append({
        "side": pos["side"], "entry": round(pos["entry"], p.digits + 1),
        "exit": round(px, p.digits + 1), "lots": round(pos["lots"], 4),
        "pnl": round(pnl, 2), "reason": reason,
        "opened": pos["opened"], "closed": float(ts),
        "hold_h": round((float(ts) - pos["opened"]) / 3600.0, 1),
        "stop_dist": round(pos["stop_dist"], p.digits + 1),
    })


def summarize(trades) -> dict[str, Any]:
    if not trades:
        return {"n": 0, "net": 0.0, "wr": 0.0, "avg_win": 0.0,
                "avg_loss": 0.0, "hold_h": 0.0, "gross_w": 0.0, "gross_l": 0.0}
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    loss = [t["pnl"] for t in trades if t["pnl"] <= 0]
    return {
        "n": len(trades),
        "net": round(sum(t["pnl"] for t in trades), 2),
        "wr": round(100.0 * len(wins) / len(trades), 1),
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(loss) / len(loss), 2) if loss else 0.0,
        "hold_h": round(sum(t["hold_h"] for t in trades) / len(trades), 1),
        "gross_w": round(sum(wins), 2), "gross_l": round(sum(loss), 2),
    }


def resample(bars: list[list[float]], minutes: int) -> list[list[float]]:
    """M1 → تایم‌فریم بالاتر، فقط کندل‌های کامل."""
    bucket = minutes * 60
    out: list[list[float]] = []
    cur_key = None
    o = h = l = c = 0.0
    for b in bars:
        ts = float(b[0])
        k = int(ts // bucket) * bucket
        if k != cur_key:
            if cur_key is not None:
                out.append([cur_key, o, h, l, c])
            cur_key = k
            o = float(b[1]); h = float(b[2]); l = float(b[3]); c = float(b[4])
        else:
            h = max(h, float(b[2])); l = min(l, float(b[3])); c = float(b[4])
    if cur_key is not None:
        out.append([cur_key, o, h, l, c])
    return out


# ────────────────────────── خط فرمان ──────────────────────────

def _fetch_m1(feed, days: int) -> tuple[list[list[float]], datetime]:
    from daytrade_mt5_readonly_check import find, timestamp
    from wave_rider_fetch import fetch_page
    now_srv = datetime.now(timezone.utc).replace(tzinfo=None)
    try:
        clk = feed._call("get_time_information", {})
        raw = find(clk, "trade_server_time") or find(clk, "trade_server_last_known_time")
        dt = timestamp(raw)
        if dt is not None:
            now_srv = dt.replace(tzinfo=None)
    except Exception:
        pass
    end = now_srv.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    start = end - timedelta(days=days)
    out: list[list[float]] = []
    cur = start
    while cur < end:
        step = min(cur + timedelta(days=1), end)
        out.extend(fetch_page(feed, "M1", cur, step))
        cur = step
    seen, uniq = set(), []
    for b in out:
        t = float(b[0])
        if t not in seen:
            seen.add(t); uniq.append(b)
    return sorted(uniq, key=lambda b: float(b[0])), now_srv


def equity_curve(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """منحنی سرمایه بر اساس ترتیب بسته شدن معاملات."""
    tr = sorted(trades, key=lambda t: float(t["closed"]))
    eq = 0.0
    peak = 0.0
    maxdd = 0.0
    curve = []
    streak = 0
    worst_streak = 0
    first_pos_at = None
    for i, t in enumerate(tr, 1):
        eq += float(t["pnl"])
        peak = max(peak, eq)
        maxdd = max(maxdd, peak - eq)
        if eq > 0 and first_pos_at is None:
            first_pos_at = i
        if t["pnl"] > 0:
            streak = 0
        else:
            streak += 1
            worst_streak = max(worst_streak, streak)
        curve.append((i, round(eq, 2)))
    return {"curve": curve, "max_dd": round(maxdd, 2), "worst_streak": worst_streak,
            "first_positive": first_pos_at, "final": round(eq, 2),
            "peak": round(peak, 2)}


def backtest_stack(series: list[list[float]], p: "WaveParams",
                   max_concurrent: int = 1, confirmed_only: bool = False,
                   scale_in_atr: float = 0.0) -> dict[str, Any]:
    """مثل backtest_waves، ولی تا N معامله‌ی هم‌جهت را هم‌زمان باز نگه می‌دارد.

    دو حالت:

      confirmed_only=False (رفتار قبلی)
          هر کندلی که جهت و شیب هم‌جهت بودند، اگر جا بود، ورود اضافه.

      confirmed_only=True (خواسته‌ی صاحب سیستم)
          فقط وقتی یک موجِ تازه *تأیید* شد:
            - موج قبلی تمام شد و موج تازه شروع شد، و
            - اولین معامله‌ی آن موج در سود رفت به‌اندازه‌ی scale_in_atr×ATR
          آن‌وقت معامله‌ی قبلی بسته می‌شود و یکی تازه باز می‌شود،
          و اگر همان هم بالا رفت، دیگری — تا سقف max_concurrent.

    هر معامله استاپ و تریل خودش را دارد.
    """
    closes = [float(b[4]) for b in series]
    atr = _atr_wilder(series, p.atr_len)
    ema = _ema(closes, p.ema_len)

    st = WaveState()
    open_pos: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []

    def close_all(ts, px, reason):
        for pos in list(open_pos):
            _close(pos, px, ts, reason, p, trades)
            open_pos.remove(pos)

    i = max(p.atr_len, p.ema_len, 2)
    while i < len(series) - 1:
        b = series[i]
        ts, o, h, l, c = (float(b[0]), float(b[1]), float(b[2]),
                          float(b[3]), float(b[4]))
        a = atr[i]
        if a <= 0:
            i += 1
            continue

        # مدیریت هر پوزیشن باز
        for pos in list(open_pos):
            if pos["side"] == "buy":
                pos["peak"] = max(pos["peak"], h)
                t = pos["peak"] - p.trail_atr * a
                if t > pos["stop"]:
                    pos["stop"] = t
                    pos["trailed"] = True
                if l <= pos["stop"]:
                    _close(pos, pos["stop"], ts,
                           "trail" if pos["trailed"] else "stop", p, trades)
                    open_pos.remove(pos)
            else:
                pos["peak"] = min(pos["peak"], l)
                t = pos["peak"] + p.trail_atr * a
                if t < pos["stop"]:
                    pos["stop"] = t
                    pos["trailed"] = True
                if h >= pos["stop"]:
                    _close(pos, pos["stop"], ts,
                           "trail" if pos["trailed"] else "stop", p, trades)
                    open_pos.remove(pos)

        # به‌روزرسانی موج
        st.run_high = max(st.run_high, h) if st.run_high else h
        st.run_low = min(st.run_low, l) if st.run_low else l
        theta = p.retrace_atr * a
        if st.direction >= 0 and st.run_high > 0 and (st.run_high - l) >= theta:
            st.swings.append(("up_end", st.run_high, ts))
            st.direction = -1
            st.run_low = l
            st.run_high = 0.0
        elif st.direction <= 0 and st.run_low > 0 and (h - st.run_low) >= theta:
            st.swings.append(("dn_end", st.run_low, ts))
            st.direction = 1
            st.run_high = h
            st.run_low = 0.0
        if confirmed_only:
            # موج تازه تأیید شد → پوزیشن‌های موج قبلی بسته شوند
            if st.swings and st.swings[-1][2] == ts and open_pos:
                for pos in list(open_pos):
                    mark = c
                    _close(pos, mark, ts, "wave_confirm", p, trades)
                    open_pos.remove(pos)

        # ورود
        if i + 1 < len(series) and st.direction != 0:
            slope = 0.0
            if i >= p.ema_slope_len:
                slope = ema[i] - ema[i - p.ema_slope_len]
            up_ok = st.direction > 0 and c > ema[i]
            dn_ok = st.direction < 0 and c < ema[i]
            if p.slope_atr > 0:
                up_ok = up_ok and slope > p.slope_atr * a
                dn_ok = dn_ok and slope < -p.slope_atr * a

            same_side = [q for q in open_pos
                         if q["side"] == ("buy" if st.direction > 0 else "sell")]
            can_add = len(same_side) < max_concurrent
            allowed = True
            if same_side and max_concurrent > 1:
                last = same_side[-1]
                mark = c
                fav = (mark - last["entry"]) if last["side"] == "buy" else (last["entry"] - mark)
                need = scale_in_atr * a if scale_in_atr > 0 else 0.0
                allowed = fav > need
            if can_add and allowed and (up_ok or (dn_ok and p.allow_short)):
                side = "buy" if up_ok else "sell"
                n_open = float(series[i + 1][1])
                stop_dist = max(p.stop_atr * a, p.min_stop_spread_mult * p.spread)
                if stop_dist > 0 and p.usd_per_unit > 0:
                    lots = p.risk_usd / (stop_dist * p.usd_per_unit)
                    stop = n_open - stop_dist if side == "buy" else n_open + stop_dist
                    open_pos.append({
                        "side": side, "entry": n_open, "stop": stop, "stop0": stop,
                        "lots": lots, "peak": n_open, "opened": float(series[i + 1][0]),
                        "stop_dist": stop_dist, "trailed": False,
                    })
                    i += 1

        i += 1

    if open_pos:
        for pos in list(open_pos):
            _close(pos, float(series[-1][4]), float(series[-1][0]), "eof", p, trades)
            open_pos.remove(pos)

    return {"trades": trades, "swings": []}


def main() -> int:
    ap = argparse.ArgumentParser(description="big-wave trend rider (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--days", type=int, default=400)
    ap.add_argument("--tf", default="H1", choices=["M15", "M30", "H1", "H4"])
    ap.add_argument("--slope-atr", type=float, default=0.5)
    ap.add_argument("--stop-atr", type=float, default=2.5)
    ap.add_argument("--trail-atr", type=float, default=3.0)
    ap.add_argument("--retrace-atr", type=float, default=1.5)
    ap.add_argument("--risk-usd", type=float, default=50.0)
    ap.add_argument("--no-short", action="store_true")
    ap.add_argument("--confirmed", action="store_true",
                    help="فقط با تأیید موج تازه اضافه کن، و اولی را ببند")
    ap.add_argument("--scale-in-atr", type=float, default=0.0,
                    help="برای اضافه کردن، معامله‌ی قبلی باید این‌قدر در سود باشد")
    ap.add_argument("--concurrent", type=int, default=1,
                    help="چند معامله هم‌جهت هم‌زمان باز باشند (پیش‌فرض ۱)")
    ap.add_argument("--bench-runs", type=int, default=200,
                    help="تعداد تکرار ورود تصادفی در --bench")
    ap.add_argument("--bench", action="store_true",
                    help="مقایسه با خرید-و-نگه‌داشتن و نسخه‌های تک‌جهته")
    ap.add_argument("--shuffle", type=int, default=0,
                    help="N آزمون جایگشتی: ترتیب کندل‌ها را بشکن، همان موتور را بزن")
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
        feed = ReadOnlyNativeFeed(app_cfg.mcp_url, app_cfg.mcp_token, sym, timeout=30.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2
        spread = 0.0
        usd_unit = 0.0
        try:
            q = feed.fetch_quote()
            spread = float(q["ask"]) - float(q["bid"])
        except Exception:
            pass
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
        if spread <= 0:
            spread = max(10 ** (-digits) * 2, 1e-6)

        print("=" * 76)
        print(f"WAVE RIDER  —  {sym}   [v{SCRIPT_VERSION}]")
        print("=" * 76)
        print(f"  {args.days} روز  تایم‌فریم {args.tf}  اسپرد {spread:.{digits}f}  $/واحد {usd_unit:.2f}")
        print(f"  استاپ {args.stop_atr}×ATR  تریل {args.trail_atr}×ATR  "
              f"برگشت موج {args.retrace_atr}×ATR  شیب {args.slope_atr}×ATR")
        print(f"  ریسک {args.risk_usd} دلار در هر معامله  ORDERS=0")
        print()
        print("  دانلود M1 ...", flush=True)
        m1, now_srv = _fetch_m1(feed, args.days)

    if not m1:
        print("  ✗ کندلی نیامد.")
        return 1
    f0 = datetime.fromtimestamp(float(m1[0][0]), tz=timezone.utc)
    f1 = datetime.fromtimestamp(float(m1[-1][0]), tz=timezone.utc)
    print(f"  {len(m1)} کندل M1  ({f0:%Y-%m-%d} تا {f1:%Y-%m-%d})")

    mins = {"M15": 15, "M30": 30, "H1": 60, "H4": 240}[args.tf]
    hb = resample(m1, mins)
    print(f"  → {len(hb)} کندل {args.tf}")
    if len(hb) < 300:
        print(f"  ✗ فقط {len(hb)} کندل {args.tf} — برای EMA{50} و ATR{14} و تست معنادار کم است.")
        print(f"    با --days بیشتر دوباره اجرا کن.")
        return 1
    print()

    p = WaveParams(
        stop_atr=args.stop_atr, trail_atr=args.trail_atr,
        retrace_atr=args.retrace_atr, slope_atr=args.slope_atr,
        risk_usd=args.risk_usd, spread=spread, usd_per_unit=usd_unit,
        digits=digits, allow_short=not args.no_short,
    )

    half = len(hb) // 2
    _bt = backtest_stack if args.concurrent > 1 else backtest_waves
    if args.concurrent > 1:
        r1 = _bt(hb[:half + 100], p, args.concurrent, args.confirmed, args.scale_in_atr)
        r2 = _bt(hb[half:], p, args.concurrent, args.confirmed, args.scale_in_atr)
    else:
        r1 = _bt(hb[:half + 100], p)
        r2 = _bt(hb[half:], p)
    s1, s2 = summarize(r1["trades"]), summarize(r2["trades"])
    both = r1["trades"] + r2["trades"]
    st = summarize(both)

    print("=" * 76)
    print("  نتیجه")
    print("=" * 76)
    print(f"  {'':<10s} {'معامله':>7s} {'خالص':>11s} {'برد':>6s} {'میانگین برد':>12s} {'میانگین باخت':>12s}")
    print("  " + "-" * 66)
    for lbl, s in (("نیمه۱", s1), ("نیمه۲", s2), ("کل", st)):
        print(f"  {lbl:<10s} {s['n']:>7d} {s['net']:>+11.2f} {s['wr']:>5.1f}٪ "
              f"{s['avg_win']:>+12.2f} {s['avg_loss']:>+12.2f}")
    print()
    print(f"  میانگین مدت نگه‌داری: {st['hold_h']} ساعت")
    print()

    eq = equity_curve(both)
    print("  منحنی سرمایه (بر اساس ترتیب بسته شدن):")
    print(f"    بیشترین افت از سقف (maxDD):  {eq['max_dd']:>+10.2f}")
    print(f"    سقف سرمایه:                   {eq['peak']:>+10.2f}")
    print(f"    بدترین رشته‌ی باخت پشت‌سرهم:  {eq['worst_streak']:>10d}")
    if eq["first_positive"]:
        print(f"    سرمایه از معامله‌ی شماره:      {eq['first_positive']:>10d} مثبت شد")
    else:
        print("    سرمایه هرگز مثبت نشد")
    # نمونه‌های منحنی
    cur = eq["curve"]
    step = max(1, len(cur) // 10)
    pts = cur[::step]
    if pts and pts[-1][0] != cur[-1][0]:
        pts.append(cur[-1])
    print(f"    مسیر: " + " → ".join(f"{v:+.0f}" for _, v in pts))
    print()

    print("  دلیل خروج:")
    rs: dict[str, list[float]] = {}
    for t in both:
        rs.setdefault(t["reason"], []).append(t["pnl"])
    for r_, v in sorted(rs.items(), key=lambda kv: -sum(kv[1])):
        print(f"    {r_:<8s} {len(v):>4d}  {sum(v):>+10.2f}  (میانگین {sum(v)/len(v):>+7.2f})")
    print()

    longs = [t for t in both if t["side"] == "buy"]
    shorts = [t for t in both if t["side"] == "sell"]
    print(f"  خرید: {len(longs):>4d}  {sum(t['pnl'] for t in longs):>+10.2f}")
    print(f"  فروش: {len(shorts):>4d}  {sum(t['pnl'] for t in shorts):>+10.2f}")
    print()

    if args.bench:
        print("=" * 76)
        print("  بنچمارک  —  آیا این لبه است یا فقط «همیشه خرید در بازار صعودی»؟")
        print("=" * 76)
        # ۱) خرید و نگه‌داشتن، با همان ریسک
        px0, px1 = float(hb[0][4]), float(hb[-1][4])
        chg = (px1 - px0) / px0 * 100.0
        days_span = (float(hb[-1][0]) - float(hb[0][0])) / 86400.0
        print(f"  قیمت: {px0:.2f} → {px1:.2f}   ({chg:+.1f}٪ در {days_span:.0f} روز)")
        print()

        # «همیشه خرید» با همان استاپ/تریل: هر بار که فارغ شد، فوراً دوباره بخرد
        def always_long(bars, pp):
            import copy
            q = copy.copy(pp)
            q.slope_atr = 0.0          # بدون فیلتر
            q.retrace_atr = 0.0        # بدون شرط موج → همیشه در جهت
            st2 = WaveState()
            st2.direction = 1          # همیشه موج صعودی
            tr = []
            i = max(q.atr_len, q.ema_len, 2)
            while i < len(bars) - 1:
                b = bars[i]
                ts, _o, h, l, c = (float(b[0]), float(b[1]), float(b[2]),
                                   float(b[3]), float(b[4]))
                a = _atr_wilder(bars[:i + 1], q.atr_len)[i]
                if a <= 0:
                    i += 1; continue
                if st2.position is not None:
                    pos = st2.position
                    pos["peak"] = max(pos["peak"], h)
                    t = pos["peak"] - q.trail_atr * a
                    if t > pos["stop"]:
                        pos["stop"] = t; pos["trailed"] = True
                    if l <= pos["stop"]:
                        _close(pos, pos["stop"], ts,
                               "trail" if pos["trailed"] else "stop", q, tr)
                        st2.position = None
                st2.direction = 1
                st2.run_high = max(st2.run_high, h) if st2.run_high else h
                st2.run_low = min(st2.run_low, l) if st2.run_low else l
                if st2.position is None and i + 1 < len(bars):
                    _open("buy", float(bars[i + 1][1]), a, ts, bars[i + 1][0], q, st2)
                    if st2.position is not None:
                        i += 1
                i += 1
            if st2.position is not None:
                _close(st2.position, float(bars[-1][4]), float(bars[-1][0]), "eof", q, tr)
            return tr

        al = always_long(hb, p)
        sal = summarize(al)
        _l1 = "همیشه خرید (استاپ/تریل یکسان):"
        print(f"  {_l1:<34s} {len(al):>4d} معامله  {sal['net']:>+10.2f}")
        print()

        # ۲) ورود تصادفی در همان جهت‌های واقعی
        import random as _r2
        rr = _r2.Random(777)
        rnd_nets = []
        for k in range(args.bench_runs):
            # جهت ورود را تصادفی کن، همه‌ی بقیه یکسان
            q = WaveParams(**{**p.__dict__})
            q.slope_atr = 0.0
            st3 = WaveState()
            st3.direction = rr.choice([1, -1])
            st3.run_high = st3.run_low = 0.0
            tr = []
            i = max(q.atr_len, q.ema_len, 2)
            while i < len(hb) - 1:
                b = hb[i]
                ts, _o, h, l, c = (float(b[0]), float(b[1]), float(b[2]),
                                   float(b[3]), float(b[4]))
                a = _atr_wilder(hb[:i + 1], q.atr_len)[i]
                if a <= 0:
                    i += 1; continue
                if st3.position is not None:
                    pos = st3.position
                    if pos["side"] == "buy":
                        pos["peak"] = max(pos["peak"], h)
                        t = pos["peak"] - q.trail_atr * a
                        if t > pos["stop"]: pos["stop"] = t; pos["trailed"] = True
                        if l <= pos["stop"]:
                            _close(pos, pos["stop"], ts, "x", q, tr); st3.position = None
                    else:
                        pos["peak"] = min(pos["peak"], l)
                        t = pos["peak"] + q.trail_atr * a
                        if t < pos["stop"]: pos["stop"] = t; pos["trailed"] = True
                        if h >= pos["stop"]:
                            _close(pos, pos["stop"], ts, "x", q, tr); st3.position = None
                if st3.position is None and i + 1 < len(hb):
                    side = "buy" if rr.random() < 0.5 else "sell"
                    _open(side, float(hb[i + 1][1]), a, ts, hb[i + 1][0], q, st3)
                    if st3.position is not None:
                        i += 1
                i += 1
            if st3.position is not None:
                _close(st3.position, float(hb[-1][4]), float(hb[-1][0]), "eof", q, tr)
            rnd_nets.append(summarize(tr)["net"])
        rnd_nets.sort()
        _l2 = f"ورود تصادفی ({args.bench_runs} بار):"
        _nr = args.bench_runs
        print(f"  {_l2:<34s} میانگین {sum(rnd_nets)/_nr:>+8.2f}  "
              f"میانه {rnd_nets[_nr//2]:>+8.2f}  بهترین {rnd_nets[-1]:>+8.2f}")
        beat = sum(1 for v in rnd_nets if v >= st["net"])
        pctl = 100.0 * beat / _nr
        print(f"  {'':<34s} {beat} از {_nr} بهتر از موج‌سوار  →  p ≈ {pctl:.0f}٪")
        if beat > 0:
            print(f"  {'':<34s} بالاترین تصادفی که موج‌سوار را زد: {rnd_nets[-beat]:>+8.2f}")
        print()

        # ۳) جمع‌بندی
        print("  " + "-" * 72)
        print(f"  موج‌سوار:                 {st['net']:>+10.2f}")
        print(f"  همیشه خرید:               {sal['net']:>+10.2f}")
        print(f"  ورود تصادفی (میانه):      {rnd_nets[_nr//2]:>+10.2f}")
        print()
        if st["net"] <= sal["net"]:
            print("  ✗ همیشه-خرید از موج‌سوار بهتر یا مساوی است.")
            print("    یعنی انتخاب موج، ارزشی اضافه نکرده. این فقط بتا است.")
        elif pctl >= 10.0:
            print(f"  ✗ ورود تصادفی به‌قدر کافی از موج‌سوار جلو زد (p≈{pctl:.0f}٪).")
            print("    انتخاب موج از انتخاب تصادفیِ همان ساختار خروج جدا نیست.")
            print("    یعنی آن چیزی که سود می‌دهد ساختار خروج است، نه تشخیص موج.")
        elif pctl >= 5.0:
            print(f"  ~ موج‌سوار از تصادفی بهتر است ولی نه قاطعانه (p≈{pctl:.0f}٪).")
            print("    با {0} تکرار نمی‌شود گفت لبه است.".format(_nr))
        else:
            print(f"  ✓ موج‌سوار از تصادفی جدا است (p≈{pctl:.0f}٪).")
            print("    انتخاب موج چیزی اضافه کرده که تصادفی نمی‌دهد.")
        print()

    if args.shuffle > 0:
        import random as _rnd
        print("=" * 76)
        print(f"  آزمون جایگشتی  —  {args.shuffle} بار")
        print("=" * 76)
        print("  کندل‌های H1 را برمی‌زنم تا روند و ساختار موج از بین برود،")
        print("  ولی نوسان، دامنه و ATR سر جایشان می‌مانند. اگر نتیجه‌ی")
        print("  واقعی داخل همین بازه باشد، سیستم موج را نمی‌بیند —")
        print("  دارد از نوسان یا گرد کردن لات پول درمی‌آورد.")
        print()
        rng = _rnd.Random(20261205)
        # بازده‌های ساعتی را برمی‌زنیم و مسیر قیمت را از نو می‌سازیم.
        # اگر خود کندل‌ها را برمی‌زدیم، فیلتر شیب EMA هیچ‌وقت رد نمی‌شد و
        # تست به «صفر معامله در برابر صفر معامله» تبدیل می‌شد — بی‌معنا.
        rets = []
        for k in range(1, len(hb)):
            rets.append(float(hb[k][4]) - float(hb[k - 1][4]))
        rngs = []
        nulls = []
        n_tr = []
        for k in range(args.shuffle):
            rng.shuffle(rets)
            px = float(hb[0][4])
            sh = [[float(hb[0][0]), px, px, px, px]]
            for j, d in enumerate(rets, start=1):
                o = px
                px = px + d
                c = px
                pad = abs(d) * 0.6 + 1e-9
                hi = max(o, c) + pad
                lo = min(o, c) - pad
                sh.append([float(hb[j][0]), o, hi, lo, c])
            rr = (_bt(sh, p, args.concurrent, args.confirmed, args.scale_in_atr)
                  if args.concurrent > 1 else _bt(sh, p))
            sm = summarize(rr["trades"])
            nulls.append(sm["net"])
            n_tr.append(sm["n"])
            if (k + 1) % 20 == 0:
                print(f"    {k+1}/{args.shuffle}", flush=True)
        nulls.sort()
        better = sum(1 for v in nulls if v >= st["net"])
        print()
        print(f"  واقعی:        {st['net']:>+10.2f}")
        print(f"  جایگشتی:      میانگین {sum(nulls)/len(nulls):>+8.2f}  "
              f"میانه {nulls[len(nulls)//2]:>+8.2f}")
        print(f"                بهترین {nulls[-1]:>+8.2f}   بدترین {nulls[0]:>+8.2f}")
        print(f"  معاملات جایگشتی: میانگین {sum(n_tr)/max(1,len(n_tr)):.0f}  "
              f"(واقعی {st['n']})")
        if max(n_tr) == 0:
            print("  ✗ هیچ جایگشتی معامله نکرد — تست بی‌معنا است، نتیجه نگیر.")
            print()
            return 1
        print(f"  {better} از {args.shuffle} جایگشتی بهتر از واقعی بودند")
        pct = 100.0 * better / args.shuffle
        print(f"  → p ≈ {pct:.0f}٪")
        print()
        if pct < 5.0:
            print("  ✓ واقعی به‌طور معناداری بهتر از تصادفی است.")
        elif pct < 20.0:
            print("  ~ واقعی بهتر از تصادفی است، ولی نه قاطعانه.")
        else:
            print("  ✗ واقعی از تصادفی جدا نیست. این لبه نیست.")
        print()

    if s2["net"] > 0 and s1["net"] > 0:
        print("  ✓ هر دو نیمه مثبت. این کاندیدای واقعی است — ولی:")
    elif s2["net"] > 0:
        print("  ~ فقط نیمه‌ی دوم مثبت. نیمه‌ی اول منفی بود.")
    else:
        print("  ✗ نیمه‌ی دوم منفی. لبه‌ای نیست.")
    print()
    print("  ⚠ ریسک ۵۰ دلار در هر معامله فرض شده. اگر حساب کوچک است،")
    print("    این عدد را پایین بیاور — وگرنه نتیجه به حجم حساب وابسته می‌شود.")
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


# ────────────────────── منحنی سرمایه و چند معامله هم‌زمان ──────────────────────

if __name__ == "__main__":
    raise SystemExit(main())
