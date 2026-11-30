#!/usr/bin/env python3
"""Read-Only Full-Broker Alpari All-Symbols V5 Scanner & Backtester (ORDERS=0).

Scans EVERY symbol available on the user's Alpari MT5 server (~202 symbols across Indices,
Index Futures, Metals, Energy, Crypto, FX Majors/Crosses/Exotics, and Stocks/CFDs):

  Phase 1 — Bulk Market Watch Discovery (`get_marketwatch_symbols`, include_hidden=True):
            Reads real broker spread, digits, contract size, profit currency, min/step lot,
            and exact risk-parity USD sizing for every live symbol.
  Phase 2 — Fast Wave-Anatomy Screen (recent M1 bars -> `ATR_M1 / Spread` & `P90_5m / Spread`):
            Separates genuine wave-friendly instruments from spread-heavy/illiquid symbols.
  Phase 3 — Exact Causal All-Weather V5 Backtest (`NormalizedAllWeatherV5`) on Top Candidates
            + all 13 current Studio symbols over multi-day real Alpari M1 history:
            Evaluates Net PnL, Win Rate, Profit Factor, Max DD, R/DD, and Engine breakdown
            with exact broker spreads & risk-parity sizing ($5.60 SL risk at 1x, zero lookahead).
  Phase 4 — Ranked Terminal Tables (Top Overall, Top NEW Gems not in Studio, Current 13 Checkup,
            Asset-Class Summary) + Resilient JSON Report (auto-fallback to logs/studio_state/).

Strictly read-only (`TRADE_MCP_ALLOW_TRADING=false`, `ORDERS=0`, NEVER imports execution modules).
"""

from __future__ import annotations

import argparse
import contextlib
import math
import os
import sys
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Hard read-only lock before importing any project module
os.environ["TRADE_MCP_ALLOW_TRADING"] = "false"
os.environ["TRADE_MCP_PAPER_TRADING"] = "false"

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from daytrade_m1_paper_window import ReadOnlyNativeFeed  # noqa: E402
from daytrade_mt5_readonly_check import (  # noqa: E402
    Blocked,
    compact_bars,
    exact_symbol,
    loopback_native,
    timestamp,
)

from trade_mcp.bridge.native import find, records  # noqa: E402
from trade_mcp.config import Config, load_dotenv  # noqa: E402
from trade_mcp.m1_momentum import clean_ohlcv_bars  # noqa: E402
from trade_mcp.mcpclient import McpError  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    GOLD_REF_SPREAD,
    NormalizedAllWeatherV5,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
)
from trade_mcp.studio_app import ALL_STUDIO_SYMBOLS, write_resilient_json  # noqa: E402

CURRENT_STUDIO_SET: set[str] = {sym for sym, _, _ in ALL_STUDIO_SYMBOLS}

CRYPTO_PREFIXES: tuple[str, ...] = (
    "BITCOIN",
    "ETHEREUM",
    "BTC",
    "ETH",
    "SOL",
    "XRP",
    "RIPPLE",
    "LTC",
    "LITECOIN",
    "ADA",
    "CARDANO",
    "DOGE",
    "BNB",
    "AVAX",
    "LINK",
    "DOT",
    "MATIC",
    "TON",
    "BCH",
    "XLM",
    "UNI",
    "SHIB",
    "TRX",
    "NEAR",
    "ATOM",
    "APT",
    "SUI",
)

INDEX_KEYWORDS: tuple[str, ...] = (
    "NAS100",
    "USTEC",
    "US100",
    "US30",
    "WS30",
    "DJI",
    "US500",
    "SP500",
    "SPX",
    "US400",
    "US2000",
    "GER40",
    "GER30",
    "DAX",
    "DE40",
    "UK100",
    "FTSE",
    "FRA40",
    "CAC40",
    "EU50",
    "STOXX",
    "NETH25",
    "SPA35",
    "SWI20",
    "JP225",
    "NIKKEI",
    "HK50",
    "HSI",
    "AUS200",
    "CN50",
    "CHINA50",
    "VIX",
    "DXY",
    "USDX",
)

ENERGY_KEYWORDS: tuple[str, ...] = (
    "WTI",
    "BRN",
    "BRENT",
    "XTI",
    "XBR",
    "USOIL",
    "UKOIL",
    "NGAS",
    "NATGAS",
    "XNG",
    "GAS",
    "OIL",
    "CL",
)

METAL_PREFIXES: tuple[str, ...] = (
    "XAU",
    "XAG",
    "XPT",
    "XPD",
    "GOLD",
    "SILVER",
    "COPPER",
    "XCU",
    "PLAT",
    "PALL",
)

FX_CCYS: set[str] = {
    "USD",
    "EUR",
    "GBP",
    "JPY",
    "CHF",
    "CAD",
    "AUD",
    "NZD",
    "SEK",
    "NOK",
    "DKK",
    "SGD",
    "HKD",
    "ZAR",
    "MXN",
    "TRY",
    "PLN",
    "CNH",
    "CZK",
    "HUF",
    "ILS",
    "THB",
    "RUB",
    "BRL",
}

FX_MAJORS: set[str] = {"EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD"}


def _opt_float(row: dict[str, Any], *aliases: str) -> float | None:
    raw = find(row, *aliases)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        v = float(raw)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _base_ticker(symbol: str) -> str:
    up = str(symbol or "").strip().upper()
    for suffix in ("_I", ".I", "_M", ".M", "_PRO", ".PRO", "_ECN", ".ECN", "_RAW", ".RAW", "+"):
        if up.endswith(suffix) and len(up) > len(suffix):
            up = up[: -len(suffix)]
            break
    return up


def classify_symbol(symbol: str, description: str = "", path_hint: str = "") -> str:
    """Classify an Alpari MT5 symbol into a clear trading asset class."""
    core = _base_ticker(symbol)
    desc_u = f"{description} {path_hint}".upper()

    if any(core.startswith(p) for p in CRYPTO_PREFIXES) or "CRYPTO" in desc_u:
        return "CRYPTO"
    if any(core.startswith(p) for p in METAL_PREFIXES) or "GOLD" in desc_u or "SILVER" in desc_u or "METAL" in desc_u:
        return "METAL"
    if any(k in core for k in ENERGY_KEYWORDS) or "CRUDE" in desc_u or "BRENT" in desc_u or "ENERGY" in desc_u:
        return "ENERGY"
    if any(k in core for k in INDEX_KEYWORDS) or "INDEX" in desc_u or "INDICES" in desc_u:
        # Distinguish quarterly futures contracts like NAS100Z6_i / GER40Z6_i / SP500Z6_i / US30Z6_i
        if len(core) >= 6 and core[-1].isdigit() and core[-2] in "FGHJKMNQUVXZ":
            return "INDEX_FUT"
        return "INDEX"
    if len(core) == 6 and core[:3] in FX_CCYS and core[3:] in FX_CCYS:
        if core in FX_MAJORS:
            return "FX_MAJOR"
        if core[:3] in {"EUR", "GBP", "AUD", "NZD", "CAD", "CHF", "JPY"} and core[3:] in {
            "EUR",
            "GBP",
            "AUD",
            "NZD",
            "CAD",
            "CHF",
            "JPY",
        }:
            return "FX_CROSS"
        return "FX_EXOTIC"
    if "STOCK" in desc_u or "EQUIT" in desc_u or "SHARE" in desc_u or "CFD" in desc_u:
        return "STOCK"
    return "OTHER"


def _compute_usd_per_price_unit(
    *,
    bid: float,
    point: float,
    tick_size: float,
    tick_value: float | None,
    contract_size: float | None,
    currency_profit: str,
    currency_base: str,
    fx_rates: dict[str, float],
) -> float:
    """Compute exact USD value of a +1.00 price move at 1.00 lot."""
    if tick_value is not None and tick_value > 0.0 and tick_size > 0.0:
        return float(tick_value) / float(tick_size)

    csize = float(contract_size or 0.0)
    if csize <= 0.0:
        return 0.0
    cp = currency_profit.upper().strip()
    cb = currency_base.upper().strip()
    if cp == "USD" or not cp:
        return csize
    if cb == "USD" and bid > 0.0:
        return csize / bid
    if f"{cp}_USD" in fx_rates and fx_rates[f"{cp}_USD"] > 0.0:
        return csize * fx_rates[f"{cp}_USD"]
    if f"USD_{cp}" in fx_rates and fx_rates[f"USD_{cp}"] > 0.0:
        return csize / fx_rates[f"USD_{cp}"]
    # Conservative fallback conversion factors if exotic FX rate wasn't in Market Watch
    fallback_to_usd = {
        "EUR": 1.08,
        "GBP": 1.28,
        "AUD": 0.65,
        "NZD": 0.59,
        "CHF": 1.13,
        "CAD": 0.72,
        "JPY": 1.0 / 155.0,
        "HKD": 1.0 / 7.8,
        "SGD": 0.74,
        "SEK": 0.092,
        "NOK": 0.090,
        "ZAR": 0.055,
        "MXN": 0.050,
    }
    if cp in fallback_to_usd:
        return csize * fallback_to_usd[cp]
    del point
    return csize


def _parse_symbol_row(
    row: dict[str, Any],
    *,
    fx_rates: dict[str, float],
) -> dict[str, Any] | None:
    """Parse one MT5 symbol row into normalized quote + contract economics."""
    sym = str(find(row, "name", "symbol") or "").strip()
    if not sym:
        return None
    bid = _opt_float(row, "bid")
    ask = _opt_float(row, "ask")
    digits_f = _opt_float(row, "digits")
    digits = int(digits_f) if (digits_f is not None and digits_f >= 0) else 2
    point = _opt_float(row, "point") or (10.0 ** (-digits))
    tick_size = _opt_float(row, "trade_tick_size", "tick_size") or point
    tick_value = _opt_float(row, "trade_tick_value", "tick_value")
    contract_size = _opt_float(row, "trade_contract_size", "contract_size")
    c_prof = str(find(row, "currency_profit", "profit_currency") or "").strip().upper()
    c_base = str(find(row, "currency_base", "base_currency") or "").strip().upper()
    desc = str(find(row, "description") or "").strip()
    path_hint = str(find(row, "path", "category") or "").strip()
    vol_min = _opt_float(row, "volume_min", "min_volume") or 0.01
    vol_step = _opt_float(row, "volume_step", "volume_step_size") or 0.01
    visible = bool(find(row, "visible", "select") or False)

    # Record live FX conversion rates when quotes are present
    if bid is not None and bid > 0.0 and c_base and c_prof:
        if c_prof == "USD" and c_base in {"EUR", "GBP", "AUD", "NZD"}:
            fx_rates[f"{c_base}_USD"] = bid
        elif c_base == "USD" and c_prof in {"JPY", "CAD", "CHF", "SEK", "NOK", "SGD", "HKD", "ZAR", "MXN", "CNH"}:
            fx_rates[f"USD_{c_prof}"] = bid

    has_quote = (bid is not None and ask is not None and 0.0 < bid <= ask <= 1e12)
    spread = round(max(0.0, float(ask) - float(bid)), max(digits + 1, 6)) if has_quote else 0.0
    if has_quote and spread <= 0.0:
        spread_pts = _opt_float(row, "spread")
        if spread_pts is not None and spread_pts > 0.0:
            spread = round(spread_pts * point, max(digits + 1, 6))
        else:
            spread = point

    usd_per_unit = (
        _compute_usd_per_price_unit(
            bid=float(bid or 0.0),
            point=point,
            tick_size=tick_size,
            tick_value=tick_value,
            contract_size=contract_size,
            currency_profit=c_prof,
            currency_base=c_base,
            fx_rates=fx_rates,
        )
        if has_quote
        else 0.0
    )

    asset_class = classify_symbol(sym, desc, path_hint)
    return {
        "symbol": sym,
        "asset_class": asset_class,
        "description": desc,
        "visible": visible,
        "has_quote": has_quote,
        "bid": float(bid or 0.0),
        "ask": float(ask or 0.0),
        "spread": spread,
        "digits": digits,
        "point": point,
        "contract_size": float(contract_size or 0.0),
        "currency_base": c_base,
        "currency_profit": c_prof,
        "volume_min": vol_min,
        "volume_step": vol_step,
        "usd_per_price_unit": usd_per_unit,
    }


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round(q * (len(sorted_vals) - 1)))))
    return float(sorted_vals[idx])


def compute_wave_anatomy(bars: list[list[float]], spread: float) -> dict[str, float]:
    """Compute M1 ATR/Spread and 5-minute impulse/Spread wave quality ratios."""
    clean = clean_ohlcv_bars(bars)
    if len(clean) < 20 or spread <= 0.0:
        return {
            "bars": float(len(clean)),
            "days": 0.0,
            "atr_m1": 0.0,
            "atr_to_spread": 0.0,
            "p90_5m_spreads": 0.0,
            "max_5m_spreads": 0.0,
        }
    ranges = sorted(max(0.0, float(b[2]) - float(b[3])) for b in clean)
    atr_m1 = sum(ranges) / len(ranges)
    med_m1 = _quantile(ranges, 0.50)

    moves_5m: list[float] = []
    for i in range(5, len(clean)):
        if (float(clean[i][0]) - float(clean[i - 5][0])) <= 420.0:
            hi5 = max(float(clean[j][2]) for j in range(i - 4, i + 1))
            lo5 = min(float(clean[j][3]) for j in range(i - 4, i + 1))
            moves_5m.append(hi5 - lo5)
    moves_5m.sort()
    p90_5m = _quantile(moves_5m, 0.90) if moves_5m else 0.0
    max_5m = moves_5m[-1] if moves_5m else 0.0
    days = max(0.0, (float(clean[-1][0]) - float(clean[0][0])) / 86400.0)
    return {
        "bars": float(len(clean)),
        "days": round(days, 2),
        "atr_m1": round(atr_m1, 6),
        "med_m1": round(med_m1, 6),
        "atr_to_spread": round(atr_m1 / spread, 3),
        "p90_5m_spreads": round(p90_5m / spread, 2),
        "max_5m_spreads": round(max_5m / spread, 2),
    }


def _default_active_hours(asset_class: str, symbol: str) -> tuple[int, ...] | None:
    core = _base_ticker(symbol)
    if asset_class in ("METAL", "CRYPTO"):
        return None
    if asset_class in ("INDEX", "INDEX_FUT"):
        if any(k in core for k in ("GER", "DE40", "DAX", "UK100", "FTSE", "FRA40", "EU50", "NETH25", "SPA35", "SWI20")):
            return tuple(range(9, 21))
        if any(k in core for k in ("JP225", "NIKKEI", "HK50", "AUS200", "CN50")):
            return tuple(range(2, 16))
        return tuple(range(10, 23))
    if asset_class == "ENERGY":
        return tuple(range(9, 22))
    if asset_class == "STOCK":
        return tuple(range(15, 23))
    if "JPY" in core:
        return tuple(range(2, 20))
    return tuple(range(9, 20))


def backtest_symbol_v5_on_m1(
    *,
    symbol: str,
    asset_class: str,
    bars: list[list[float]],
    spread: float,
    usd_per_price_unit: float,
    digits: int,
    volume_min: float = 0.01,
    volume_step: float = 0.01,
    risk_mult: float = 1.0,
) -> dict[str, Any]:
    """Run strictly causal `NormalizedAllWeatherV5` replay on M1 OHLC bars with real broker spread.

    Each M1 bar is expanded causally into 4 intra-minute Bid/Ask ticks (O -> L -> H -> C for bullish
    bars; O -> H -> L -> C for bearish bars) with strictly closed prior M1 bars fed to M1 S/R context
    (ZERO lookahead). Wide-range spike bars apply a conservative +15% spread expansion.
    """
    clean = clean_ohlcv_bars(bars)
    if len(clean) < 60 or spread <= 0.0 or usd_per_price_unit <= 0.0:
        return {
            "ok": False,
            "reason": "insufficient_data",
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0.0,
            "net_pnl_usd": 0.0,
            "max_dd_usd": 0.0,
            "profit_factor": 0.0,
            "r_dd": 0.0,
            "engines": {},
        }

    price_scale = max(float(spread) / GOLD_REF_SPREAD, 1e-7)
    lot_scale, real_vsnap_lot, actual_sl_usd, min_lot_clamped = compute_risk_parity_lot_scale(
        price_scale=price_scale,
        usd_per_price_unit=usd_per_price_unit,
        volume_min=volume_min,
        volume_step=volume_step,
    )
    eng = NormalizedAllWeatherV5(
        symbol=symbol,
        price_scale=price_scale,
        usd_per_price_unit=usd_per_price_unit,
        lot_scale=lot_scale,
        digits=digits,
        initial_capital_usd=1000.0,
        engine_version="v5",
        risk_multiplier=float(risk_mult),
        allow_partial_split=True,
        active_hours_srv=_default_active_hours(asset_class, symbol),
        enable_crypto_wave=(asset_class == "CRYPTO"),
    )

    # Compute rolling ATR estimate for conservative spread widening on volatility spike bars
    avg_bar_rng = max(
        sum(max(0.0, float(b[2]) - float(b[3])) for b in clean[: min(200, len(clean))]) / min(200, len(clean)),
        spread,
    )

    # Seed first 120 bars for clean HTF warmup, then replay remaining bars causally
    seed_n = min(120, max(30, len(clean) // 6))
    if seed_n > 0:
        eng.seed_m1_bars(clean[:seed_n], server_now_ts=float(clean[seed_n - 1][0]) + 60.0, spread=spread)

    m1_win: deque[list[float]] = deque(clean[:seed_n], maxlen=200)
    prev_bar_ts = float(clean[seed_n - 1][0])
    last_bid = float(clean[seed_n - 1][4]) - 0.5 * spread
    last_ask = float(clean[seed_n - 1][4]) + 0.5 * spread

    for bar in clean[seed_n:]:
        bts = float(bar[0])
        o, h, low, c = float(bar[1]), float(bar[2]), float(bar[3]), float(bar[4])
        if o <= 0.0 or h < low:
            continue

        # Handle overnight/weekend session gaps cleanly without lookahead
        gap = bts - prev_bar_ts
        if gap > 7200.0:
            eng.close_open(prev_bar_ts + 59.0, last_bid, last_ask, reason="session_gap")
            eng.reset_segment()
        elif gap > 300.0:
            eng.reset_segment()

        # Strictly closed M1 context (prior bars ONLY — zero lookahead on current bar!)
        m1_ctx = analyze_scale_free_m1_context(list(m1_win), server_now_ts=bts)

        # Conservative spread widening (+15%) during >3x ATR spike bars
        bar_rng = max(0.0, h - low)
        sp_bar = spread * (1.15 if bar_rng > 3.0 * avg_bar_rng else 1.0)
        half_sp = 0.5 * sp_bar

        path_px = (o, low, h, c) if c >= o else (o, h, low, c)
        # 12 smooth 5-second interpolated ticks (0, 5, 10, ..., 55s) so 8s/10s/30s/60s velocity
        # windows work faithfully without triggering fake single-tick teleport blocks on big M1 bars.
        t_idx = 0
        for seg in range(3):
            a_px, z_px = path_px[seg], path_px[seg + 1]
            for step in range(4):
                mid = a_px + (z_px - a_px) * ((step + 1) / 4.0)
                bid = mid - half_sp
                ask = mid + half_sp
                if bid > 0.0:
                    eng.on_tick(ts=bts + t_idx * 5.0, bid=bid, ask=ask, m1_context=m1_ctx)
                    last_bid, last_ask = bid, ask
                t_idx += 1

        m1_win.append(bar)
        prev_bar_ts = bts

    eng.close_open(prev_bar_ts + 59.0, last_bid, last_ask, reason="eof_scan")

    waves = eng.waves_closed
    eq = 0.0
    peak = 0.0
    max_dd = 0.0
    gross_win = 0.0
    gross_loss = 0.0
    wins = 0
    losses = 0
    eng_pnl: dict[str, float] = {}
    eng_cnt: Counter[str] = Counter()

    for w in waves:
        p = float(w.get("net_pnl_usd", w.get("pnl_usd", 0.0)) or 0.0)
        eq += p
        if eq > peak:
            peak = eq
        dd = peak - eq
        if dd > max_dd:
            max_dd = dd
        if p > 0.0:
            wins += 1
            gross_win += p
        else:
            losses += 1
            gross_loss += abs(p)
        elbl = str(w.get("engine_label") or w.get("engine") or w.get("regime") or "V5")
        eng_pnl[elbl] = round(eng_pnl.get(elbl, 0.0) + p, 2)
        eng_cnt[elbl] += 1

    total_tr = wins + losses
    pf = (gross_win / gross_loss) if gross_loss > 1e-9 else (99.0 if gross_win > 0.0 else 0.0)
    r_dd = (eq / max_dd) if max_dd > 1e-9 else (eq if eq > 0.0 else 0.0)
    top_eng = max(eng_pnl.items(), key=lambda kv: kv[1])[0] if eng_pnl else "-"

    return {
        "ok": True,
        "trades": total_tr,
        "wins": wins,
        "losses": losses,
        "win_rate": round((100.0 * wins / total_tr), 1) if total_tr else 0.0,
        "net_pnl_usd": round(eq, 2),
        "max_dd_usd": round(max_dd, 2),
        "profit_factor": round(min(pf, 99.0), 2),
        "r_dd": round(r_dd, 2),
        "lot_scale": lot_scale,
        "vsnap_lot": real_vsnap_lot,
        "sl_risk_usd": actual_sl_usd,
        "min_lot_clamped": min_lot_clamped,
        "top_engine": top_eng,
        "engines": {k: {"trades": int(eng_cnt[k]), "pnl_usd": v} for k, v in eng_pnl.items()},
    }


def assign_verdict(symbol: str, anatomy: dict[str, float], bt: dict[str, Any]) -> str:
    """Assign an actionable verdict for Studio selection."""
    atr_sp = float(anatomy.get("atr_to_spread", 0.0))
    net = float(bt.get("net_pnl_usd", 0.0))
    tr = int(bt.get("trades", 0))
    pf = float(bt.get("profit_factor", 0.0))
    is_new = symbol not in CURRENT_STUDIO_SET

    if net > 0.0 and tr >= 3 and pf >= 1.25 and atr_sp >= 0.70:
        return "TOP_GEM_NEW" if is_new else "PROVEN_CORE"
    if net > 0.0 and tr >= 2 and pf >= 1.05:
        return "PROMISING_NEW" if is_new else "KEEP_ACTIVE"
    if atr_sp >= 0.90 and net >= -3.0:
        return "WATCH_WAVE"
    return "SKIP"


def _fetch_server_now(feed: ReadOnlyNativeFeed) -> datetime:
    try:
        clock = feed._call("get_time_information", {})
        raw_t = find(clock, "trade_server_time") or find(clock, "trade_server_last_known_time")
        dt = timestamp(raw_t)
        if dt is not None:
            return dt.replace(tzinfo=None)
    except Exception:
        pass
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _fetch_m1_bars_window(
    feed: ReadOnlyNativeFeed,
    *,
    symbol: str,
    now_dt: datetime,
    days: int,
) -> list[list[float]]:
    """Fetch `days` days of M1 bars cleanly in 20-hour chunks (stays well below 1500-bar broker cap)."""
    merged: dict[int, list[float]] = {}
    total_hours = int(days) * 24
    chunk_h = 20
    for h_off in range(total_hours, 0, -chunk_h):
        dt_from = now_dt - timedelta(hours=h_off)
        dt_to = now_dt - timedelta(hours=max(0, h_off - chunk_h)) + timedelta(minutes=2)
        try:
            body = feed._call(
                "get_chart_history",
                {
                    "symbol": symbol,
                    "period": "M1",
                    "datetime_from": dt_from.isoformat(timespec="seconds"),
                    "datetime_to": dt_to.isoformat(timespec="seconds"),
                    "limit": 1250,
                },
            )
            bars, _ = compact_bars(body)
            for b in bars:
                merged[int(float(b[0]))] = b
        except Exception:
            continue
    return [merged[k] for k in sorted(merged)]


def _fetch_m1_quick_probe(
    feed: ReadOnlyNativeFeed,
    *,
    symbol: str,
    now_dt: datetime,
    hours: int = 96,
) -> list[list[float]]:
    """Fast single-call M1 probe (looks back 96h so Monday morning still captures Friday's bars)."""
    dt_from = now_dt - timedelta(hours=hours)
    dt_to = now_dt + timedelta(minutes=2)
    try:
        body = feed._call(
            "get_chart_history",
            {
                "symbol": symbol,
                "period": "M1",
                "datetime_from": dt_from.isoformat(timespec="seconds"),
                "datetime_to": dt_to.isoformat(timespec="seconds"),
                "limit": 400,
            },
        )
        bars, _ = compact_bars(body)
        return bars
    except Exception:
        return []


def _discover_all_live_symbols(
    feed: ReadOnlyNativeFeed,
    *,
    subscribe_hidden: bool,
    max_subscribe: int,
) -> tuple[list[dict[str, Any]], int, dict[str, float]]:
    """Read all ~202 broker symbols from MT5, subscribe hidden non-exotic gems if needed, and compute specs."""
    raw = feed._call("get_marketwatch_symbols", {"limit": 500, "include_hidden": True})
    rows = records(raw, "symbols", "data", "items", "rows")
    total_count = len(rows)

    fx_rates: dict[str, float] = {}
    # Pass A: harvest live FX rates first
    for row in rows:
        if isinstance(row, dict):
            _parse_symbol_row(row, fx_rates=fx_rates)

    parsed: list[dict[str, Any]] = []
    need_subscribe: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        info = _parse_symbol_row(row, fx_rates=fx_rates)
        if info is None:
            continue
        if info["has_quote"] and info["usd_per_price_unit"] > 0.0:
            parsed.append(info)
        else:
            need_subscribe.append(info)

    # Pass B: subscribe hidden symbols (prioritizing Indices, Futures, Energy, Metals, Crypto, FX Majors/Crosses, Stocks)
    if subscribe_hidden and need_subscribe:
        prio_order = {
            "INDEX": 0,
            "INDEX_FUT": 1,
            "METAL": 2,
            "ENERGY": 3,
            "CRYPTO": 4,
            "FX_MAJOR": 5,
            "STOCK": 6,
            "FX_CROSS": 7,
            "OTHER": 8,
            "FX_EXOTIC": 9,
        }
        need_subscribe.sort(key=lambda x: (0 if x["symbol"] in CURRENT_STUDIO_SET else 1, prio_order.get(x["asset_class"], 9), x["symbol"]))
        to_sub = need_subscribe[:max_subscribe]
        subbed_syms: list[str] = []
        for item in to_sub:
            sym = item["symbol"]
            with contextlib.suppress(Exception):
                feed.client.call_tool("add_marketwatch_symbol", {"symbol": sym})
                subbed_syms.append(sym)
        if subbed_syms:
            time.sleep(1.5)
            for sym in subbed_syms:
                try:
                    row = exact_symbol(
                        feed._call("get_marketwatch_symbols", {"symbol": sym, "limit": 10, "include_hidden": True}),
                        sym,
                    )
                    info = _parse_symbol_row(row, fx_rates=fx_rates)
                    if info is not None and info["has_quote"] and info["usd_per_price_unit"] > 0.0:
                        parsed.append(info)
                except (Blocked, McpError, Exception):
                    continue

    # Deduplicate by symbol name
    by_sym: dict[str, dict[str, Any]] = {}
    for item in parsed:
        by_sym[item["symbol"]] = item
    return list(by_sym.values()), total_count, fx_rates


def _run_mock_scan(*, risk_mult: float) -> dict[str, Any]:
    """Fast synthetic 6-symbol offline scan (includes NEW index/energy gems + spread-heavy FX) for pytest/CI."""
    t0 = int(datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc).timestamp())
    specs = [
        ("XAUUSD_i", "METAL", 3650.0, 0.40, 1.0, 100.0, 2),
        ("NAS100_i", "INDEX", 27000.0, 2.8, 7.0, 1.0, 1),
        ("UK100_i", "INDEX", 8350.0, 1.2, 3.2, 1.28, 1),       # NEW gem candidate
        ("BRN_i", "ENERGY", 87.5, 0.05, 0.13, 1000.0, 2),       # NEW energy candidate
        ("FRA40_i", "INDEX", 7550.0, 1.4, 3.6, 1.08, 1),        # NEW index candidate
        ("EURTRY_i", "FX_EXOTIC", 37.2, 0.08, 0.01, 100000.0 / 37.2, 4),  # spread-heavy junk
    ]
    results: list[dict[str, Any]] = []
    for sym, aclass, p0, sp, unit, usd_u, dig in specs:
        bars: list[list[float]] = []
        px = p0
        for i in range(600):
            ts = float(t0 + i * 60)
            if 150 <= i < 153:
                delta = 4.5 * unit
            elif 153 <= i < 168:
                delta = 0.85 * unit
            elif 260 <= i < 263:
                delta = -4.8 * unit
            elif 263 <= i < 278:
                delta = -0.8 * unit
            elif 380 <= i < 383:
                delta = 4.6 * unit
            elif 383 <= i < 398:
                delta = 0.75 * unit
            else:
                delta = 0.35 * unit * math.sin(i * 0.65)
            o = px
            c = max(p0 * 0.5, o + delta)
            hi = max(o, c) + 0.30 * unit
            lo = min(o, c) - 0.30 * unit
            bars.append([ts, round(o, dig), round(hi, dig), round(lo, dig), round(c, dig), 50.0])
            px = c
        anat = compute_wave_anatomy(bars, sp)
        bt = backtest_symbol_v5_on_m1(
            symbol=sym,
            asset_class=aclass,
            bars=bars,
            spread=sp,
            usd_per_price_unit=usd_u,
            digits=dig,
            risk_mult=risk_mult,
        )
        verdict = assign_verdict(sym, anat, bt)
        results.append(
            {
                "symbol": sym,
                "asset_class": aclass,
                "in_current_studio": sym in CURRENT_STUDIO_SET,
                "bid": p0,
                "spread": sp,
                "digits": dig,
                "usd_per_price_unit": round(usd_u, 4),
                "anatomy": anat,
                "backtest": bt,
                "verdict": verdict,
            }
        )
    return _assemble_report(
        mode="mock",
        total_broker_symbols=len(specs),
        live_symbols_count=len(specs),
        days=2,
        risk_mult=risk_mult,
        results=results,
    )


def _assemble_report(
    *,
    mode: str,
    total_broker_symbols: int,
    live_symbols_count: int,
    days: int,
    risk_mult: float,
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    def _rank_key(r: dict[str, Any]) -> tuple[float, float, float]:
        bt = r["backtest"]
        anat = r["anatomy"]
        net = float(bt.get("net_pnl_usd", 0.0))
        r_dd = float(bt.get("r_dd", 0.0))
        atr_sp = float(anat.get("atr_to_spread", 0.0))
        # Prioritize profitable symbols with strong R/DD & high ATR/Spread
        score = net + 2.0 * min(max(r_dd, -5.0), 10.0) + 3.0 * min(atr_sp, 5.0)
        return (score, net, atr_sp)

    ranked = sorted(results, key=_rank_key, reverse=True)
    new_gems = [
        r
        for r in ranked
        if (not r["in_current_studio"])
        and (
            r["verdict"] in ("TOP_GEM_NEW", "PROMISING_NEW")
            or (r["anatomy"].get("atr_to_spread", 0.0) >= 0.85 and r["backtest"].get("net_pnl_usd", 0.0) >= 0.0)
        )
    ]
    by_class: dict[str, dict[str, Any]] = {}
    for r in ranked:
        ac = r["asset_class"]
        entry = by_class.setdefault(ac, {"count": 0, "profitable": 0, "sum_net_usd": 0.0, "best_symbol": "", "best_net_usd": -1e9})
        net = float(r["backtest"].get("net_pnl_usd", 0.0))
        entry["count"] += 1
        if net > 0.0:
            entry["profitable"] += 1
        entry["sum_net_usd"] = round(entry["sum_net_usd"] + net, 2)
        if net > entry["best_net_usd"]:
            entry["best_net_usd"] = net
            entry["best_symbol"] = r["symbol"]

    return {
        "schema": "alpari_all_v5_scan_v1",
        "orders_submitted": 0,
        "mode": mode,
        "scanned_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "days_tested": days,
        "risk_multiplier": risk_mult,
        "total_broker_symbols": total_broker_symbols,
        "live_symbols_count": live_symbols_count,
        "backtested_count": len(ranked),
        "new_gems_count": len(new_gems),
        "ranked_results": ranked,
        "new_gems": new_gems[:20],
        "by_asset_class": by_class,
    }


def _fmt_usd(v: float) -> str:
    return f"+${v:.2f}" if v >= 0 else f"-${abs(v):.2f}"


def print_scan_report(report: dict[str, Any]) -> None:
    ranked = report["ranked_results"]
    new_gems = report["new_gems"]
    print()
    print("=" * 116)
    print(
        f" ALPARI FULL-BROKER V5 SCANNER (ORDERS=0) | Mode={report['mode']} | "
        f"Broker Symbols={report['total_broker_symbols']} | Live={report['live_symbols_count']} | "
        f"V5 Backtested={report['backtested_count']} | Window={report['days_tested']}d | Risk={report['risk_multiplier']}x"
    )
    print("=" * 116)

    hdr = (
        f"{'#':>2} {'TAG':5s} {'SYMBOL':14s} {'CLASS':9s} {'SPREAD':>9s} {'ATR/SP':>6s} {'5M90/S':>6s} "
        f"{'TR':>3s} {'W/L':>6s} {'PF':>5s} {'NET USD':>9s} {'MAXDD':>7s} {'R/DD':>5s} {'TOP_ENG':11s} {'VERDICT'}"
    )
    print("\n[1] TOP 30 SYMBOLS ACROSS ENTIRE ALPARI BROKER (All-Weather V5 Causal M1 Replay)")
    print(hdr)
    print("-" * 116)
    for idx, r in enumerate(ranked[:30], 1):
        tag = "[CUR]" if r["in_current_studio"] else "[NEW]"
        anat = r["anatomy"]
        bt = r["backtest"]
        wl = f"{bt['wins']}/{bt['losses']}"
        print(
            f"{idx:2d} {tag:5s} {r['symbol']:14s} {r['asset_class']:9s} "
            f"{r['spread']:9.5g} {anat.get('atr_to_spread', 0.0):6.2f} {anat.get('p90_5m_spreads', 0.0):6.1f} "
            f"{bt['trades']:3d} {wl:>6s} {bt['profit_factor']:5.2f} {_fmt_usd(bt['net_pnl_usd']):>9s} "
            f"${bt['max_dd_usd']:6.2f} {bt['r_dd']:5.2f} {str(bt.get('top_engine', '-'))[:11]:11s} {r['verdict']}"
        )

    print("\n[2] TOP NEW GEMS NOT YET IN YOUR 13-SYMBOL STUDIO")
    if not new_gems:
        print("  (No new symbol beat the profitability + wave-ratio threshold in this window.)")
    else:
        print(hdr)
        print("-" * 116)
        for idx, r in enumerate(new_gems[:15], 1):
            anat = r["anatomy"]
            bt = r["backtest"]
            wl = f"{bt['wins']}/{bt['losses']}"
            print(
                f"{idx:2d} [NEW] {r['symbol']:14s} {r['asset_class']:9s} "
                f"{r['spread']:9.5g} {anat.get('atr_to_spread', 0.0):6.2f} {anat.get('p90_5m_spreads', 0.0):6.1f} "
                f"{bt['trades']:3d} {wl:>6s} {bt['profit_factor']:5.2f} {_fmt_usd(bt['net_pnl_usd']):>9s} "
                f"${bt['max_dd_usd']:6.2f} {bt['r_dd']:5.2f} {str(bt.get('top_engine', '-'))[:11]:11s} {r['verdict']}"
            )

    print("\n[3] CURRENT 13 STUDIO SYMBOLS CHECKUP")
    cur_rows = [r for r in ranked if r["in_current_studio"]]
    print(hdr)
    print("-" * 116)
    for idx, r in enumerate(cur_rows, 1):
        anat = r["anatomy"]
        bt = r["backtest"]
        wl = f"{bt['wins']}/{bt['losses']}"
        print(
            f"{idx:2d} [CUR] {r['symbol']:14s} {r['asset_class']:9s} "
            f"{r['spread']:9.5g} {anat.get('atr_to_spread', 0.0):6.2f} {anat.get('p90_5m_spreads', 0.0):6.1f} "
            f"{bt['trades']:3d} {wl:>6s} {bt['profit_factor']:5.2f} {_fmt_usd(bt['net_pnl_usd']):>9s} "
            f"${bt['max_dd_usd']:6.2f} {bt['r_dd']:5.2f} {str(bt.get('top_engine', '-'))[:11]:11s} {r['verdict']}"
        )

    print("\n[4] ASSET-CLASS SUMMARY")
    for ac, st in sorted(report["by_asset_class"].items(), key=lambda kv: kv[1]["sum_net_usd"], reverse=True):
        print(
            f"  {ac:10s} | tested={st['count']:2d} | profitable={st['profitable']:2d} | "
            f"sum_net={_fmt_usd(st['sum_net_usd']):>9s} | best={st['best_symbol']} ({_fmt_usd(st['best_net_usd'])})"
        )
    print("=" * 116)


def run_live_scan(
    *,
    days: int,
    top_backtest: int,
    min_atr_spread: float,
    risk_mult: float,
    subscribe_hidden: bool,
    max_subscribe: int,
) -> dict[str, Any]:
    load_dotenv()
    cfg = Config.from_env()
    with loopback_native():
        feed = ReadOnlyNativeFeed(cfg.mcp_url, cfg.mcp_token, "XAUUSD_i", timeout=20.0)
        feed.client.connect()
        try:
            now_dt = _fetch_server_now(feed)
            print(f"[SCAN] Server time: {now_dt.isoformat(sep=' ')} | Discovering ALL Alpari MT5 symbols...", flush=True)
            live_syms, total_count, fx_rates = _discover_all_live_symbols(
                feed,
                subscribe_hidden=subscribe_hidden,
                max_subscribe=max_subscribe,
            )
            print(
                f"[SCAN] Discovered {total_count} broker symbols -> {len(live_syms)} live tradable quotes "
                f"(FX conv loaded: {len(fx_rates)}).",
                flush=True,
            )

            # Phase 2: Quick 96-hour M1 probe on ALL live symbols (spans weekends!) to measure real ATR/Spread
            probed: list[tuple[dict[str, Any], dict[str, float]]] = []
            print(f"[SCAN] Phase 2: Fast wave-anatomy probe across {len(live_syms)} live symbols...", flush=True)
            for idx, info in enumerate(live_syms, 1):
                sym = info["symbol"]
                bars_q = _fetch_m1_quick_probe(feed, symbol=sym, now_dt=now_dt, hours=96)
                anat_q = compute_wave_anatomy(bars_q, info["spread"])
                probed.append((info, anat_q))
                if idx % 25 == 0 or idx == len(live_syms):
                    print(f"  ... probed {idx}/{len(live_syms)} symbols", flush=True)

            # Select all 13 current Studio symbols + top new candidates by ATR/Spread & 5m wave ratio
            probed.sort(
                key=lambda x: (
                    x[1].get("atr_to_spread", 0.0) + 0.15 * x[1].get("p90_5m_spreads", 0.0),
                    x[1].get("bars", 0.0),
                ),
                reverse=True,
            )
            selected: list[dict[str, Any]] = []
            seen_sel: set[str] = set()
            # Always include current 13 Studio symbols first
            for info, _ in probed:
                if info["symbol"] in CURRENT_STUDIO_SET and info["symbol"] not in seen_sel:
                    selected.append(info)
                    seen_sel.add(info["symbol"])
            # Then include top NEW symbols passing min_atr_spread up to top_backtest
            for info, anat_q in probed:
                if len(selected) >= top_backtest:
                    break
                if info["symbol"] in seen_sel:
                    continue
                if anat_q.get("bars", 0.0) < 30:
                    continue
                if anat_q.get("atr_to_spread", 0.0) >= min_atr_spread or info["asset_class"] in (
                    "INDEX",
                    "INDEX_FUT",
                    "METAL",
                    "ENERGY",
                    "CRYPTO",
                ):
                    selected.append(info)
                    seen_sel.add(info["symbol"])

            print(
                f"[SCAN] Phase 3: Running full {days}-day causal All-Weather V5 backtest on {len(selected)} qualified symbols...",
                flush=True,
            )
            results: list[dict[str, Any]] = []
            for idx, info in enumerate(selected, 1):
                sym = info["symbol"]
                bars = _fetch_m1_bars_window(feed, symbol=sym, now_dt=now_dt, days=days)
                anat = compute_wave_anatomy(bars, info["spread"])
                bt = backtest_symbol_v5_on_m1(
                    symbol=sym,
                    asset_class=info["asset_class"],
                    bars=bars,
                    spread=info["spread"],
                    usd_per_price_unit=info["usd_per_price_unit"],
                    digits=info["digits"],
                    volume_min=info["volume_min"],
                    volume_step=info["volume_step"],
                    risk_mult=risk_mult,
                )
                verdict = assign_verdict(sym, anat, bt)
                results.append(
                    {
                        "symbol": sym,
                        "asset_class": info["asset_class"],
                        "description": info["description"],
                        "in_current_studio": sym in CURRENT_STUDIO_SET,
                        "bid": info["bid"],
                        "ask": info["ask"],
                        "spread": info["spread"],
                        "digits": info["digits"],
                        "contract_size": info["contract_size"],
                        "currency_profit": info["currency_profit"],
                        "volume_min": info["volume_min"],
                        "volume_step": info["volume_step"],
                        "usd_per_price_unit": round(info["usd_per_price_unit"], 4),
                        "anatomy": anat,
                        "backtest": bt,
                        "verdict": verdict,
                    }
                )
                print(
                    f"  [{idx:2d}/{len(selected)}] {sym:14s} ({info['asset_class']:9s}) | "
                    f"bars={int(anat['bars']):4d} | ATR/sp={anat['atr_to_spread']:4.2f} | "
                    f"tr={bt['trades']:2d} ({bt['wins']}W/{bt['losses']}L) | "
                    f"Net={_fmt_usd(bt['net_pnl_usd']):>8s} | {verdict}",
                    flush=True,
                )
        finally:
            with contextlib.suppress(Exception):
                feed.client.close()

    return _assemble_report(
        mode="live_mt5_readonly",
        total_broker_symbols=total_count,
        live_symbols_count=len(live_syms),
        days=days,
        risk_mult=risk_mult,
        results=results,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only Full-Broker Alpari All-Symbols V5 Scanner (ORDERS=0).")
    parser.add_argument("--days", type=int, default=7, help="Calendar days of M1 history to backtest (default: 7 = ~5 full trading days).")
    parser.add_argument("--top-backtest", type=int, default=55, help="Max symbols to run full multi-day V5 backtest on (default: 55).")
    parser.add_argument("--min-atr-spread", type=float, default=0.35, help="Min quick-probe ATR/Spread to qualify for full V5 backtest (default: 0.35).")
    parser.add_argument("--risk-mult", type=float, default=1.0, help="Risk multiplier for V5 simulation (default: 1.0).")
    parser.add_argument("--no-subscribe-hidden", action="store_true", help="Do not subscribe hidden Market Watch symbols.")
    parser.add_argument("--max-subscribe", type=int, default=220, help="Max hidden symbols to subscribe for quote inspection (default: 220).")
    parser.add_argument("--out", default="reports/paper_live/alpari_all_v5_scan.json", help="Output JSON report path.")
    parser.add_argument("--mock", action="store_true", help="Run fast synthetic offline smoke test (no MT5 needed).")
    args = parser.parse_args(argv)

    if args.mock:
        report = _run_mock_scan(risk_mult=float(args.risk_mult))
    else:
        report = run_live_scan(
            days=max(1, min(14, int(args.days))),
            top_backtest=max(13, min(250, int(args.top_backtest))),
            min_atr_spread=max(0.05, float(args.min_atr_spread)),
            risk_mult=max(0.5, float(args.risk_mult)),
            subscribe_hidden=not args.no_subscribe_hidden,
            max_subscribe=max(0, min(250, int(args.max_subscribe))),
        )

    print_scan_report(report)
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = ROOT / out_path
    saved = write_resilient_json(out_path, report, root=ROOT)
    print(f"[SAVED] Full scan report -> {saved}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
