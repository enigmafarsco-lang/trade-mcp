#!/usr/bin/env python3
"""Replay the ticks that the live paper driver actually recorded.

This is the faithful path for a tick-driven engine: ``logs/s1_ticks_<SYM>_<DAY>.jsonl``
contains the broker bid/ask and the M1 context that live passed to ``on_tick``.
Unlike ``daytrade_multi_symbol_live.py --replay`` this script does **not** call
``reset_segment()`` at session gaps, because live did not either.

Usage:

    python scripts/replay_recorded_ticks.py \
        --logs-dir ~/trade-mcp-live/logs \
        --symbols NAS100_i "MICRON TECH CFD_i" CRUDEF7_i \
        --model v5_m5_pullback \
        --out ~/trade-mcp-live/out/ticks_9d.json

The JSON has the same shape as ``backtest_v5_csv.py --out`` so it can be fed to
``scripts/analyze_v5_json.py``.
"""
from __future__ import annotations

import argparse
import glob
import os
import gzip
import json
import re
import statistics
import sys
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.all_weather_paper import ENGINE_LABELS  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    GOLD_REF_SPREAD,
    NormalizedAllWeatherV5,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
    load_alpari_specs,
)

# Engine risk switches that would silently change both arms of an A/B.
SWITCH_ENV: tuple[str, ...] = (
    "TRADE_MCP_SL_MIN_ATR",
    "TRADE_MCP_MAX_DAILY_LOSS_USD",
    "TRADE_MCP_STOP_STREAK_PAUSE_SEC",
    "TRADE_MCP_STOP_STREAK_COUNT",
    "TRADE_MCP_M5_RESEED_AFTER_GAP",
    "TRADE_MCP_M5_GIVEBACK_ATR",
    "TRADE_MCP_M5_FLAT_BEFORE_CLOSE_MIN",
    "TRADE_MCP_M5_CLOSE_HOUR",
    "TRADE_MCP_M5_MIN_ATR_SPREAD",
)


def apply_risk_env(sl_min_atr: float, giveback_atr: float = 0.0,
                   flat_before_close: float = 0.0) -> list[str]:
    """Set only the switches this run tests; drop the rest and report strays."""
    wanted = {
        "TRADE_MCP_SL_MIN_ATR": sl_min_atr,
        "TRADE_MCP_M5_GIVEBACK_ATR": giveback_atr,
        "TRADE_MCP_M5_FLAT_BEFORE_CLOSE_MIN": flat_before_close,
    }
    stray = [name for name in SWITCH_ENV if name not in wanted and name in os.environ]
    for name in SWITCH_ENV:
        os.environ.pop(name, None)
    for name, value in wanted.items():
        if value > 0:
            os.environ[name] = f"{value:g}"
    return stray


NEUTRAL_M1: dict[str, Any] = {
    "bias": 0,
    "label": "NO_M1",
    "support": None,
    "resistance": None,
    "atr_m1": 0.0,
}


def _safe_symbol(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


_DAY_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _file_day(name: str) -> str:
    found = _DAY_RE.findall(Path(name).name)
    return found[-1] if found else ""


def _load_ticks(logs_dir: Path, symbol: str, day_from: str = "", day_to: str = ""
                ) -> tuple[list[tuple[float, float, float, dict[str, Any]]], int]:
    files = sorted({
        name
        for pattern in (
            f"s1_ticks_{_safe_symbol(symbol)}_*.jsonl",
            f"s1_ticks_{_safe_symbol(symbol)}_*.jsonl.gz",
            f"{_safe_symbol(symbol)}_*.jsonl",
            f"{_safe_symbol(symbol)}_*.jsonl.gz",
        )
        for name in glob.glob(str(logs_dir / pattern))
    } | set(glob.glob(str(logs_dir / "**" / f"{_safe_symbol(symbol)}_*.jsonl.gz"), recursive=True))
      | set(glob.glob(str(logs_dir / "**" / f"{_safe_symbol(symbol)}_*.jsonl"), recursive=True)))
    if day_from or day_to:
        kept = []
        for name in files:
            day = _file_day(name)
            if not day:
                kept.append(name)      # unknown naming: never silently drop
                continue
            if day_from and day < day_from:
                continue
            if day_to and day >= day_to:
                continue
            kept.append(name)
        files = kept
    if not files:
        return [], 0
    ticks: list[tuple[float, float, float, dict[str, Any]]] = []
    raw = 0
    for name in files:
        try:
            if name.endswith(".gz"):
                handle = gzip.open(name, "rt", encoding="utf-8", errors="replace")
            else:
                handle = open(name, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                raw += 1
                try:
                    row = json.loads(line)
                    ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                    bid = float(row["bid"])
                    ask = float(row["ask"])
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    continue
                if ts <= 0 or bid <= 0 or ask <= 0 or ask < bid:
                    continue
                m1 = row.get("m1")
                ticks.append((ts, bid, ask, m1 if isinstance(m1, dict) else None))
    # chronological only when needed: sorting 10M tuples costs more than the check
    if any(ticks[i][0] < ticks[i - 1][0] for i in range(1, len(ticks))):
        print(f"[INFO] {symbol}: ticks were out of order, sorting", file=sys.stderr, flush=True)
        ticks.sort(key=lambda t: t[0])
    deduped: list[tuple[float, float, float, dict[str, Any]]] = []
    last: tuple[float, float, float] | None = None
    for tick in ticks:
        key = (round(tick[0], 3), tick[1], tick[2])
        if key != last:
            deduped.append(tick)
            last = key
    return deduped, raw


def _parse_hours(items: list[str]) -> dict[str, tuple[int, ...]]:
    """SYMBOL=10,14-16 -> {symbol: hours}. Used to test an hour filter for real."""
    out: dict[str, tuple[int, ...]] = {}
    for raw in items:
        symbol, _, spec = raw.partition("=")
        hours: set[int] = set()
        for part in spec.replace(" ", "").split(","):
            if not part:
                continue
            if "-" in part:
                lo, _, hi = part.partition("-")
                hours.update(range(int(lo), int(hi) + 1))
            else:
                hours.add(int(part))
        if not symbol or not hours:
            raise SystemExit(f"--hours needs SYMBOL=10,14-16, got {raw!r}")
        out[symbol] = tuple(sorted(h for h in hours if 0 <= h <= 23))
    return out


def _build_engine(
    *,
    symbol: str,
    ticks: list[tuple[float, float, float, dict[str, Any]]],
    capital: float,
    risk_mult: float,
    model: str,
    hours_mode: str = "24h",
    ref_spread_pin: float = 0.0,
    hours_override: dict[str, tuple[int, ...]] | None = None,
):
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    spec = specs.get(symbol)
    if spec is None:
        raise ValueError(f"{symbol}: no Alpari spec (add it to DEFAULT_ALPARI_SPECS)")

    spreads = sorted(ask - bid for _, bid, ask, _ in ticks)
    ref_spread = spreads[len(spreads) // 2]
    median_spread_raw = ref_spread
    if ref_spread_pin and ref_spread_pin > 0:
        # price_scale drives BOTH the stop distance and the lot size, so an
        # unpinned replay silently changes the risk unit when the sample changes.
        ref_spread = float(ref_spread_pin)
    if ref_spread <= 0:
        ref_spread = 0.40
    mid_ts, mid_bid, mid_ask, _ = ticks[len(ticks) // 2]
    mid_price = 0.5 * (mid_bid + mid_ask)
    usd_per_price_unit = float(spec.usd_per_price_unit(mid_price))
    price_scale = max(ref_spread / GOLD_REF_SPREAD, 1e-7)
    lot_scale, q_lot, _sl_usd, _clamped = compute_risk_parity_lot_scale(
        price_scale=price_scale,
        usd_per_price_unit=usd_per_price_unit,
        volume_min=float(spec.volume_min),
        volume_step=float(spec.volume_step),
    )
    allow_partial = q_lot >= (2.0 * float(spec.volume_min) - 1e-9)
    hours = getattr(spec, "active_hours_srv", None)
    if hours_mode == "spec" and hours:
        active_hours = tuple(int(h) for h in hours)
    else:
        if hours_mode == "spec":
            print(f"[WARN] {symbol}: spec has no active_hours_srv -> 24h", file=sys.stderr, flush=True)
        active_hours = None
    if hours_override and symbol in hours_override:
        active_hours = hours_override[symbol]
        print(f"[INFO] {symbol}: active_hours_srv OVERRIDDEN -> {active_hours}", file=sys.stderr, flush=True)
    print(f"[INFO] {symbol}: active_hours_srv={active_hours or '24h'}", file=sys.stderr, flush=True)
    engine = NormalizedAllWeatherV5(
        symbol=symbol,
        price_scale=price_scale,
        usd_per_price_unit=usd_per_price_unit,
        lot_scale=lot_scale,
        digits=int(spec.digits),
        volume_min=float(spec.volume_min),
        volume_step=float(spec.volume_step),
        initial_capital_usd=float(capital),
        engine_version="v5",
        risk_multiplier=1.0,
        m5_risk_multiplier=float(risk_mult),
        allow_partial_split=allow_partial,
        active_hours_srv=active_hours,
        wave_model=model,
    )
    print(f"[INFO] {symbol}: ref_spread={ref_spread:.4f} "
          f"(median in sample {median_spread_raw:.4f})", file=sys.stderr, flush=True)
    return engine, spec, ref_spread, usd_per_price_unit, price_scale, lot_scale


def _drop_engines(engine: Any, raw: str) -> None:
    """Remove whole engines from the suite (e.g. MACRO_WAVE) without touching the rest.

    The suite steps whatever sits in ``engine_order``, so filtering that list is the
    whole switch: a dropped engine is never ticked, never opens and never closes.
    Names are accepted either raw (MACRO_WAVE_DYN) or as the report labels.
    """
    wanted = {x.strip().upper() for x in raw.replace(",", " ").split() if x.strip()}
    if not wanted:
        return
    suite = getattr(engine, "suite", None)
    if suite is None:
        return
    kept, dropped = [], []
    for name in list(suite.engine_order):
        label = str(ENGINE_LABELS.get(name, name)).upper()
        if label in wanted or str(name).upper() in wanted:
            dropped.append(name)
        else:
            kept.append(name)
    if dropped:
        suite.engine_order = kept
        # `engines` matters as much as the order: the v4/v5 coordination block
        # re-appends SHOCK10_DYN_RUN to the tick order while it is still in the dict,
        # so a dropped news engine would keep trading exactly one trade.
        for name in dropped:
            suite.engines.pop(name, None)
        print(f"[INFO] dropped engines: {', '.join(dropped)} "
              f"(kept: {', '.join(kept) or 'none'})", file=sys.stderr, flush=True)


def _replay_symbol(
    *,
    symbol: str,
    logs_dir: Path,
    capital: float,
    risk_mult: float,
    model: str,
    hours_mode: str,
    reset_on_gap: bool,
    window_start: float,
    window_end: float,
    day_from: str = "",
    day_to: str = "",
    warmup_days: int = 3,
    ref_spread_pin: float = 0.0,
    hours_override: dict[str, tuple[int, ...]] | None = None,
    spread_scale: float = 1.0,
    drop_engines: str = "",
) -> dict[str, Any]:
    t_load0 = time.perf_counter()
    files_day_from, files_day_to = day_from, day_to
    if warmup_days > 0 and day_from:
        start_day = datetime.strptime(day_from, "%Y-%m-%d").date()
        files_day_from = (start_day - timedelta(days=warmup_days)).isoformat()
    ticks, raw = _load_ticks(logs_dir, symbol, files_day_from, files_day_to)
    t_load = time.perf_counter() - t_load0
    print(f"[INFO] {symbol}: {len(ticks):,} ticks (raw {raw:,}) from {logs_dir} "
          f"loaded in {t_load:.1f}s (files {files_day_from or '...'} .. {files_day_to or '...'})",
          file=sys.stderr, flush=True)
    if len(ticks) < 100:
        return {"ok": False, "reason": f"only {len(ticks)} ticks", "symbol": symbol,
                "trades": 0, "net_pnl_usd": 0.0}
    if spread_scale and abs(float(spread_scale) - 1.0) > 1e-12:
        # Cost-sensitivity what-if: keep the mid unchanged and scale ONLY the
        # quoted spread, i.e. "same market, a raw-spread account". Everything the
        # engine charges (entry at ask / exit at bid) follows the new spread; the
        # risk unit stays where --ref-spread pinned it, so the comparison is clean.
        scaled = []
        for ts_i, bid_i, ask_i, meta_i in ticks:
            mid_i = 0.5 * (bid_i + ask_i)
            half_i = 0.5 * (ask_i - bid_i) * float(spread_scale)
            scaled.append((ts_i, mid_i - half_i, mid_i + half_i, meta_i))
        ticks = scaled
        print(f"[INFO] {symbol}: spread scaled x{float(spread_scale):g} "
              f"(mid unchanged; cost what-if)", file=sys.stderr, flush=True)

    engine, spec, ref_spread, usd, price_scale, lot_scale = _build_engine(
        symbol=symbol, ticks=ticks, capital=capital, risk_mult=risk_mult, model=model,
        hours_mode=hours_mode, ref_spread_pin=ref_spread_pin,
        hours_override=hours_override,
    )

    if drop_engines:
        _drop_engines(engine, drop_engines)

    prev_ts = ticks[0][0]
    last_bid = ticks[0][1]
    last_ask = ticks[0][2]
    m1_win: deque[list[float]] = deque(maxlen=220)
    cur_min: int | None = None
    bo = bh = bl = bc = 0.0
    ctx: dict[str, Any] = dict(NEUTRAL_M1)
    ctx_dirty = False
    t_loop0 = time.perf_counter()
    for ts, bid, ask, logged in ticks:
        if reset_on_gap and ts - prev_ts > 300.0:
            engine.reset_segment()
            cur_min = None
        mid = 0.5 * (bid + ask)
        minute = int(ts // 60) * 60
        if cur_min is None:
            cur_min, bo, bh, bl, bc = minute, mid, mid, mid, mid
        elif minute != cur_min:
            m1_win.append([float(cur_min), bo, bh, bl, bc, 1.0])
            ctx_dirty = True
            cur_min, bo, bh, bl, bc = minute, mid, mid, mid, mid
        else:
            bh = max(bh, mid)
            bl = min(bl, mid)
            bc = mid
        if logged and str(logged.get("label") or "") not in ("", "NO_M1"):
            m1 = logged
        else:
            if ctx_dirty:
                ctx = analyze_scale_free_m1_context(list(m1_win), server_now_ts=cur_min or minute)
                ctx_dirty = False
            m1 = ctx
        engine.on_tick(ts, bid, ask, m1)
        prev_ts, last_bid, last_ask = ts, bid, ask

    t_loop = time.perf_counter() - t_loop0
    rate = len(ticks) / t_loop if t_loop > 0 else 0.0
    print(f"[INFO] {symbol}: engine loop {t_loop:.1f}s ({rate:,.0f} ticks/s)",
          file=sys.stderr, flush=True)
    engine.close_open(prev_ts + 1.0, last_bid, last_ask, reason="eof_ticks")
    waves = engine.waves_closed
    if window_start:
        waves = [w for w in waves if float(w.get("opened_at") or 0.0) >= window_start]
    if window_end:
        waves = [w for w in waves if float(w.get("opened_at") or 0.0) < window_end]

    wins = [w for w in waves if float(w.get("net_pnl_usd") or 0.0) > 0]
    losses = [w for w in waves if float(w.get("net_pnl_usd") or 0.0) < 0]
    gross_win = sum(float(w.get("net_pnl_usd") or 0.0) for w in wins)
    gross_loss = abs(sum(float(w.get("net_pnl_usd") or 0.0) for w in losses))
    net = sum(float(w.get("net_pnl_usd") or 0.0) for w in waves)
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    for wave in sorted(waves, key=lambda w: float(w.get("closed_at") or 0.0)):
        equity += float(wave.get("net_pnl_usd") or 0.0)
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)

    return {
        "ok": True,
        "symbol": symbol,
        "bars": len(ticks),
        "first_bar_utc": datetime.fromtimestamp(ticks[0][0], tz=timezone.utc).isoformat(timespec="seconds"),
        "last_bar_utc": datetime.fromtimestamp(ticks[-1][0], tz=timezone.utc).isoformat(timespec="seconds"),
        "spread_median_price": round(ref_spread, 8),
        "spread_pinned": bool(ref_spread_pin and ref_spread_pin > 0),
        "usd_per_price_unit": usd,
        "digits": int(spec.digits),
        "price_scale": price_scale,
        "lot_scale": lot_scale,
        "model": model,
        "risk_mult": risk_mult,
        "sl_min_atr": float(os.environ.get("TRADE_MCP_SL_MIN_ATR") or 0.0),
        "trades": len(waves),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(waves), 1) if waves else 0.0,
        "net_pnl_usd": round(net, 2),
        "avg_per_trade": round(net / len(waves), 2) if waves else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "max_dd_usd": round(max_dd, 2),
        "engines": dict(Counter(str(w.get("engine_label") or w.get("engine") or "?") for w in waves)),
        "waves": waves,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs-dir", default=str(ROOT / "logs"))
    parser.add_argument("--symbols", nargs="+", default=["NAS100_i", "MICRON TECH CFD_i", "CRUDEF7_i"])
    parser.add_argument("--model", default="v5_m5_pullback",
                        help="fallback model for symbols not listed in --model-map")
    parser.add_argument("--model-map", action="append", default=[], metavar="SYMBOL=MODEL",
                        help="per-symbol model, repeatable: --model-map 'NAS100_i=v5_m5_pullback'")
    parser.add_argument("--capital", type=float, default=1000.0)
    parser.add_argument("--risk-mult", type=float, default=1.0)
    parser.add_argument("--hours", action="append", default=[], metavar="SYMBOL=10,14-16",
                        help="override the symbol's session gate, e.g. CRUDEF7_i=14,16")
    parser.add_argument("--day-from", default="",
                        help="only read tick files from this UTC day (YYYY-MM-DD); big speed-up")
    parser.add_argument("--day-to", default="", help="only read tick files before this UTC day")
    parser.add_argument("--drop-engines", default="", metavar="LIST",
                        help="comma list of engines to remove from the suite: "
                             "MACRO_WAVE,NEWS_SHOCK,ZSCORE_MR,FAST_SHOCK6")
    parser.add_argument("--spread-scale", type=float, default=1.0, metavar="F",
                        help="scale the quoted spread around the mid (cost what-if; "
                             "1 = untouched, 0.5 = half the spread of a raw account)")
    parser.add_argument("--ref-spread", type=float, default=0.0,
                        help="pin the reference spread used for price_scale (0 = median of the loaded ticks)")
    parser.add_argument("--warmup-days", type=int, default=3,
                        help="with --day-from, also read this many days before it (default 3)")
    parser.add_argument("--start", default="", help="report trades opened on/after this UTC date")
    parser.add_argument("--end", default="", help="report trades opened before this UTC date")
    parser.add_argument("--sl-min-atr", type=float, default=0.0,
                        help="minimum stop distance in ATR multiples (0 = engine default, i.e. the fixed stop)")
    parser.add_argument("--flat-at-close", type=float, default=0.0, metavar="MIN",
                        help="close every position this many minutes before the session ends, "
                             "and stop opening new ones (0 = off)")
    parser.add_argument("--min-atr-spread", type=float, default=0.0, metavar="X",
                        help="entry gate: require ATR >= X x live spread (0 = engine default 1.35)")
    parser.add_argument("--close-hour", type=int, default=-1, metavar="H",
                        help="hour the flat window ends, in the SAME frame the engine compares "
                             "against, which is the UTC hour of the tick (-1 = derive it from the "
                             "symbol's session spec as max(server hour)+1)")


    parser.add_argument("--giveback-atr", type=float, default=0.0,
                        help="close an in-profit trade once it hands back N x ATR from its peak (0 = off)")
    parser.add_argument("--hours-mode", choices=("24h", "spec"), default="24h",
                        help="24h = old replay behaviour; spec = gate on the symbol's broker hours")
    parser.add_argument("--reset-on-gap", action="store_true",
                        help="old behaviour: reset at >5min gaps (live did NOT do this)")
    parser.add_argument("--out", default="", help="write the full per-symbol JSON list here")
    args = parser.parse_args(argv)

    logs_dir = Path(args.logs_dir).expanduser()
    start_ts = (
        datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        if args.start else 0.0
    )
    end_ts = (
        datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        if args.end else 0.0
    )
    strays = apply_risk_env(args.sl_min_atr, args.giveback_atr, args.flat_at_close)
    if args.close_hour >= 0:
        os.environ["TRADE_MCP_M5_CLOSE_HOUR"] = str(args.close_hour)
    if args.min_atr_spread > 0:
        os.environ["TRADE_MCP_M5_MIN_ATR_SPREAD"] = f"{args.min_atr_spread:g}"
    if strays:
        print(f"[WARN] dropped stray risk switches from the shell: {', '.join(strays)}",
              file=sys.stderr, flush=True)
    print(f"[INFO] sl_min_atr={args.sl_min_atr:g} (0 = fixed stop)", file=sys.stderr, flush=True)
    print(f"[INFO] m5_giveback_atr={args.giveback_atr:g} (0 = off)", file=sys.stderr, flush=True)
    if args.flat_at_close > 0 and args.close_hour < 0:
        print(
            "[WARN] --flat-at-close with --close-hour -1 derives the close as max(server hour)+1 "
            "and then compares it against the tick's UTC hour, so on a feed that ends two hours "
            "before that number the window never opens. Pass --close-hour explicitly (the last "
            "UTC hour the feed is alive) or the flatten does nothing.",
            file=sys.stderr, flush=True)
    print(f"[INFO] m5_flat_before_close={args.flat_at_close:g} min (0 = off) "
          f"close_hour={args.close_hour} min_atr_spread={args.min_atr_spread:g}",
          file=sys.stderr, flush=True)

    model_map: dict[str, str] = {}
    for item in args.model_map:
        if "=" not in item:
            parser.error(f"--model-map needs SYMBOL=MODEL, got {item!r}")
        sym_key, sym_model = item.split("=", 1)
        model_map[sym_key.strip()] = sym_model.strip()
        if sym_key.strip() not in args.symbols:
            print(f"[WARN] --model-map symbol {sym_key!r} is not in --symbols", file=sys.stderr, flush=True)

    hours_override = _parse_hours(args.hours)
    results: list[dict[str, Any]] = []
    for symbol in args.symbols:
        model = model_map.get(symbol, args.model)
        print(f"[INFO] {symbol}: model={model}", file=sys.stderr, flush=True)
        result = _replay_symbol(
            symbol=symbol,
            logs_dir=logs_dir,
            capital=args.capital,
            risk_mult=args.risk_mult,
            model=model,
            hours_mode=args.hours_mode,
            hours_override=hours_override,
            reset_on_gap=args.reset_on_gap,
            window_start=start_ts,
            window_end=end_ts,
            day_from=args.day_from,
            day_to=args.day_to,
            warmup_days=args.warmup_days,
            ref_spread_pin=args.ref_spread,
            spread_scale=args.spread_scale,
            drop_engines=args.drop_engines,
        )
        results.append(result)
        if not result.get("ok"):
            print(f"[SKIP] {symbol}: {result.get('reason')}", file=sys.stderr)
            continue
        print(
            f"\n=== {symbol} ===\n"
            f"ticks={result['bars']:,}  {result['first_bar_utc']} .. {result['last_bar_utc']}\n"
            f"spread_med={result['spread_median_price']}  usd/price={result['usd_per_price_unit']}\n"
            f"trades={result['trades']}  W/L={result['wins']}/{result['losses']}  "
            f"win={result['win_rate_pct']}%  net={result['net_pnl_usd']:+.2f}$  "
            f"PF={result['profit_factor']}  maxDD={result['max_dd_usd']:.2f}$"
        )

    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        print(f"[INFO] JSON: {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
