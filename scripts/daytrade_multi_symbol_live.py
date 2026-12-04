"""Unified Multi-Symbol All-Weather V5 Live Paper Monitor & Tick Recorder (ORDERS=0).

Runs the cross-market-proven, bug-fixed `NormalizedAllWeatherV5` (`COMBO_AW_V5_24H`) on non-Gold
broker symbols in a single terminal window, with optional simultaneous tick recording (`--record`).

Production V5 safeguards built into every symbol:
  - 60m/120m HTF counter-trend guard on VSNAP6 + MACRO_WAVE (B6_HTF120_DYN_L1),
  - 200-bar M1 startup warmup seeding 120m HTF & ZSCORE_MR from tick #1,
  - Scale-free M1 ATR & S/R analyzer (`analyze_scale_free_m1_context` — accurate for Silver/FX/Indices),
  - Cross-engine single-tick anti-teleport guard (4.5x scale / 90s cooldown across all 4 engines),
  - Stale-quote market-freeze detector (300s) + post-reopen gap warmup (120s),
  - Active-day spread anchoring for `price_scale` (immune to midnight rollover wide-spread startups),
  - 10s frozen-quote throttle on recorded ticks (prevents weekend/rollover bloat).

STRICTLY READ-ONLY / PAPER-ONLY: ORDERS=0 (`TRADE_MCP_ALLOW_TRADING=false`).

Usage:
  # Instant offline synthetic verification (no MT5 needed)
  python3 scripts/daytrade_multi_symbol_live.py --mock

  # Offline replay on all recorded non-Gold logs through the exact live V5 code path
  python3 scripts/daytrade_multi_symbol_live.py --replay --preset top4

  # Monday live paper trading (Window 2 alongside Gold V5 Window 1)
  python3 scripts/daytrade_multi_symbol_live.py --preset top4 --record
  python3 scripts/daytrade_multi_symbol_live.py --preset proven --record
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import threading
from queue import Queue, Empty, Full
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from audit_multi_symbol_waves import (  # noqa: E402
    discover_recorded_symbol_files,
    load_deduplicated_symbol_segments,
)
from daytrade_m1_paper_window import ReadOnlyNativeFeed  # noqa: E402
from daytrade_mt5_readonly_check import compact_bars, loopback_native  # noqa: E402
from record_multi_ticks_live import (  # noqa: E402
    _daily_tick_path,
    _fetch_all_symbols_rows,
    _fetch_batch_quotes,
    _format_tick_line,
    _open_private_append,
    _safe_float,
    _server_now,
    _write_atomic_json,
)

from trade_mcp.bridge.native import find  # noqa: E402
from trade_mcp.market_time import ChartClock  # noqa: E402
from trade_mcp.paper_closes import PaperCloseQueue  # noqa: E402
from trade_mcp.worker_lock import WorkerAlreadyRunning, live_worker_lock  # noqa: E402
from trade_mcp.config import Config, load_dotenv  # noqa: E402
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    DEFAULT_WAVE_MODEL,
    GOLD_REF_SL_RISK_USD,
    GOLD_REF_SPREAD,
    WAVE_MODEL_CHOICES,
    AlpariSymbolSpec,
    NormalizedAllWeatherV5,
    analyze_scale_free_m1_context,
    compute_risk_parity_lot_scale,
    load_alpari_specs,
    normalize_wave_model,
)


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

# Verified active-session median spreads from full-week Alpari tick audits.
# Anchoring price_scale to active-session median spread prevents midnight wide-spread distortion.
ACTIVE_MEDIAN_SPREAD_DEFAULTS: dict[str, float] = {
    "NAS100_i": 3.90,     # S = 9.75 (168,854 active ticks)
    "XAGUSD_i": 0.028,    # S = 0.070 (194,312 active ticks)
    "US500_i": 1.30,      # S = 3.25 (49,510 active ticks)
    "GER40_i": 3.60,      # S = 9.00 (208,248 active ticks)
    "US30_i": 7.10,       # Verified from Alpari scan
    "WTI_i": 0.07,        # Verified from Alpari scan
    "BITCOIN_i": 48.0,    # Active-session median (prevents $70-$90 open spikes inflating thresholds)
    "ETHEREUM_i": 1.75,   # Active-session median (prevents $2.66-$3.69 open spikes inflating thresholds)
    "USDJPY_i": 0.015,    # Verified from Alpari scan
    "GBPUSD_i": 0.00021,  # Verified from Alpari scan
    "GBPJPY_i": 0.052,    # Verified from Alpari scan
    "EURJPY_i": 0.046,    # Verified from Alpari scan
    "XAUUSD_i": 0.40,     # S = 1.00 (Gold reference)
    # High-ATR/Spread Alpari gems from 200-symbol live scan (added alongside existing 13; tightened dynamically by live spread)
    "AUDJPY_i": 0.025,
    "BRENTF7_i": 0.05,
    "CRUDEF7_i": 0.05,
    "DJCJPC_i": 5.0,
    "SOXX ETF CFD_i": 0.15,
    "TQQQUS ETF CFD_i": 0.09,
    "UPRO ETF CFD_i": 0.13,
    "MICRON TECH CFD_i": 0.99,
    "PALANTIR TECH CFD_i": 0.19,
}

PRESET_DEFINITIONS: dict[str, tuple[list[str], list[str]]] = {
    # (proven_active_symbols, watchlist_paper_symbols)
    "proven": (["NAS100_i", "XAGUSD_i"], []),
    "top4": (["NAS100_i", "XAGUSD_i"], ["US500_i", "GER40_i"]),
    "all": (
        ["NAS100_i", "XAGUSD_i"],
        [
            "US500_i",
            "GER40_i",
            "US30_i",
            "WTI_i",
            "BITCOIN_i",
            "ETHEREUM_i",
            "USDJPY_i",
            "GBPUSD_i",
            "GBPJPY_i",
            "EURJPY_i",
            # Newly added high-ATR/Spread Alpari gems (zero removals)
            "AUDJPY_i",
            "BRENTF7_i",
            "CRUDEF7_i",
            "DJCJPC_i",
            "SOXX ETF CFD_i",
            "TQQQUS ETF CFD_i",
            "UPRO ETF CFD_i",
            "MICRON TECH CFD_i",
            "PALANTIR TECH CFD_i",
        ],
    ),
}


def _fmt_usd(val: float) -> str:
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def _ensure_in_reports_or_logs(path: Path) -> Path:
    resolved = path.resolve()
    allowed_roots = ((ROOT / "reports").resolve(), (ROOT / "logs").resolve())
    for base in allowed_roots:
        if resolved == base or base in resolved.parents:
            return resolved
    raise ValueError(f"Output path must stay inside reports/ or logs/: {path}")


# Symbols whose reference spreads were verified across multi-day full-week tick audits.
AUDITED_MEDIAN_SYMBOLS: frozenset[str] = frozenset({
    "XAUUSD_i",
    "NAS100_i",
    "XAGUSD_i",
    "US500_i",
    "GER40_i",
})


def _select_live_ref_spread(symbol: str, ref_spreads: dict[str, float], live_sp: float) -> float:
    """Pick calibration spread: keep audited medians anchored; let tighter live spreads tighten unaudited symbols.

    Prevents a single wide Friday scan snapshot (e.g. ETHEREUM_i=$3.69 vs live $1.45, BITCOIN_i=$90.35)
    from inflating breakout thresholds by 2.5x while protecting closed-market FX/Indices from wide weekend spreads.
    """
    base = float(ref_spreads.get(symbol, 0.0) or 0.0)
    live = float(live_sp or 0.0)
    if symbol in AUDITED_MEDIAN_SYMBOLS and base > 0.0:
        return base
    if base > 0.0 and live > 0.0:
        return min(base, live)
    return base if base > 0.0 else (live if live > 0.0 else 0.40)


def _load_reference_spreads() -> dict[str, float]:
    """Merge verified defaults with observed spreads from audit/scan JSON reports."""
    spreads = dict(ACTIVE_MEDIAN_SPREAD_DEFAULTS)
    scan_path = ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json"
    if scan_path.exists():
        try:
            payload = json.loads(scan_path.read_text(encoding="utf-8"))
            for row in payload.get("candidates", []):
                if not isinstance(row, dict):
                    continue
                sym = str(row.get("symbol") or "").strip()
                sp = _safe_float(row.get("spread_price"), 0.0)
                if sym and sp > 0.0 and sym not in spreads:
                    spreads[sym] = sp
        except (OSError, json.JSONDecodeError):
            pass
    for full_scan in (
        ROOT / "reports" / "paper_live" / "alpari_all_v5_scan.json",
        ROOT / "logs" / "studio_state" / "alpari_all_v5_scan.json",
    ):
        if full_scan.exists():
            try:
                payload = json.loads(full_scan.read_bytes().decode("utf-8", errors="replace"))
                for row in payload.get("ranked_results", []):
                    if not isinstance(row, dict):
                        continue
                    sym = str(row.get("symbol") or "").strip()
                    sp = _safe_float(row.get("spread"), 0.0)
                    if sym and sp > 0.0 and sym not in AUDITED_MEDIAN_SYMBOLS:
                        spreads[sym] = sp
            except (OSError, ValueError, json.JSONDecodeError):
                pass
    audit_path = ROOT / "reports" / "paper_live" / "multi_symbol_wave_audit.json"
    if audit_path.exists():
        try:
            payload = json.loads(audit_path.read_text(encoding="utf-8"))
            for row in payload.get("symbols", []):
                if not isinstance(row, dict):
                    continue
                sym = str(row.get("symbol") or "").strip()
                ms = row.get("microstructure", {})
                sp = _safe_float(ms.get("median_spread"), 0.0) if isinstance(ms, dict) else 0.0
                if sym and sp > 0.0:
                    spreads[sym] = sp
        except (OSError, json.JSONDecodeError):
            pass
    return spreads


def _fetch_m1_bars_4h(feed: ReadOnlyNativeFeed, *, symbol: str, now_label: datetime, limit: int = 200) -> list[list[float]]:
    start = now_label - timedelta(hours=4)
    end = now_label + timedelta(minutes=2)
    body = feed._call(
        "get_chart_history",
        {
            "symbol": symbol,
            "period": "M1",
            "datetime_from": start.isoformat(timespec="seconds"),
            "datetime_to": end.isoformat(timespec="seconds"),
            "limit": limit,
        },
    )
    bars, _ = compact_bars(body, clock=getattr(feed, "chart_clock", None))
    return bars


def _override_specs_from_live_rows(
    specs: dict[str, AlpariSymbolSpec],
    live_rows: list[dict[str, Any]],
) -> dict[str, AlpariSymbolSpec]:
    out = dict(specs)
    # Harvest live FX rates (EURUSD, GBPUSD, USDJPY, ...) first for exact cross-currency $/unit
    fx_rates: dict[str, float] = {}
    for row in live_rows:
        if not isinstance(row, dict):
            continue
        bid_f = _safe_float(find(row, "bid"), 0.0)
        cb = str(find(row, "currency_base", "base_currency") or "").upper().strip()
        cp = str(find(row, "currency_profit", "profit_currency") or "").upper().strip()
        if bid_f > 0.0 and cb and cp:
            if cp == "USD" and cb in {"EUR", "GBP", "AUD", "NZD"}:
                fx_rates[f"{cb}_USD"] = bid_f
            elif cb == "USD" and cp in {"JPY", "CAD", "CHF"}:
                fx_rates[f"USD_{cp}"] = bid_f

    for row in live_rows:
        if not isinstance(row, dict):
            continue
        sym = str(find(row, "name", "symbol", "symbol_name") or "").strip()
        if not sym:
            continue
        base = out.get(sym)
        csize = _safe_float(find(row, "trade_contract_size", "contract_size"), base.contract_size if base else 1.0)
        cprof = str(find(row, "currency_profit", "profit_currency") or (base.currency_profit if base else "USD")).upper()
        cbase = str(find(row, "currency_base", "base_currency") or "").upper()
        digits = int(_safe_float(find(row, "digits"), base.digits if base else 2))
        point = _safe_float(find(row, "point"), 10.0 ** (-max(0, min(6, digits))))
        tsize = _safe_float(find(row, "trade_tick_size", "tick_size"), point)
        tval = _safe_float(find(row, "trade_tick_value", "tick_value"), 0.0)
        bid_f = _safe_float(find(row, "bid"), 0.0)
        vmin = _safe_float(find(row, "volume_min"), base.volume_min if base else 0.01)
        vstep = _safe_float(find(row, "volume_step"), base.volume_step if base else 0.01)

        usd_ov = base.usd_per_unit_override if base else 0.0
        if tval > 0.0 and tsize > 0.0:
            usd_ov = tval / tsize
        elif csize > 0.0 and cprof:
            if cprof == "USD":
                usd_ov = csize
            elif cbase == "USD" and bid_f > 0.0:
                usd_ov = csize / bid_f
            elif f"{cprof}_USD" in fx_rates:
                usd_ov = csize * fx_rates[f"{cprof}_USD"]
            elif f"USD_{cprof}" in fx_rates and fx_rates[f"USD_{cprof}"] > 0.0:
                usd_ov = csize / fx_rates[f"USD_{cprof}"]

        out[sym] = AlpariSymbolSpec(
            symbol=sym,
            asset_class=base.asset_class if base else "OTHER",
            contract_size=max(csize, 1e-6),
            currency_profit=cprof or "USD",
            digits=max(0, min(6, digits)),
            volume_min=max(vmin, 0.01),
            volume_step=max(vstep, 0.01),
            active_hours_srv=base.active_hours_srv if base else None,
            usd_per_unit_override=usd_ov if usd_ov > 0.0 else 0.0,
        )
    return out


def resolve_symbol_plan(args: argparse.Namespace) -> tuple[list[str], list[str]]:
    """Return `(active_symbols, watchlist_symbols)` from CLI args."""
    if args.symbols:
        seen: set[str] = set()
        custom: list[str] = []
        for s in args.symbols:
            clean = s.strip()
            if clean and clean not in seen:
                seen.add(clean)
                custom.append(clean)
        active, watch = custom, []
    else:
        active, watch = PRESET_DEFINITIONS[args.preset]
        active, watch = list(active), list(watch)

    # --exclude: برداشتن نماد از هر فهرستی که --preset/--symbols داده.
    # عمداً بعد از resolve اعمال می‌شود تا با هر preseti کار کند. اگر همه‌ی
    # نمادهای فعال حذف شوند، این خطا است نه یک اجرای خالی.
    drop = {s.strip() for s in (getattr(args, "exclude", None) or []) if s and s.strip()}
    if drop:
        unknown = drop - set(active) - set(watch)
        if unknown:
            print(
                f"  [warn] --exclude: {', '.join(sorted(unknown))} در این فهرست نبود، "
                "ندیده گرفته شد.",
                file=sys.stderr,
            )
        kept_active = [s for s in active if s not in drop]
        kept_watch = [s for s in watch if s not in drop]
        if not kept_active:
            raise SystemExit(
                f"--exclude همه‌ی نمادهای فعال را برداشت (فهرست: {', '.join(active)}). "
                "چیزی برای معامله نماند."
            )
        print(
            f"  [exclude] {len(drop)} نماد برداشته شد: {', '.join(sorted(drop))}"
            f"   ({len(active)} → {len(kept_active)} فعال)",
            file=sys.stderr,
        )
        active, watch = kept_active, kept_watch
    return active, watch


def build_symbol_engine(
    symbol: str,
    *,
    spec: AlpariSymbolSpec,
    ref_spread: float,
    mid_price: float,
    capital_usd: float,
    risk_mult: float,
    session_hours_only: bool = False,
    wave_model: str = DEFAULT_WAVE_MODEL,
) -> tuple[NormalizedAllWeatherV5, dict[str, Any]]:
    """Build a risk-parity-calibrated `NormalizedAllWeatherV5` engine for one symbol."""
    wm = normalize_wave_model(wave_model)
    price_scale = max(ref_spread / GOLD_REF_SPREAD, 1e-5)
    usd_per_unit = spec.usd_per_price_unit(mid_price)
    lot_scale, q_vsnap_lot, actual_sl_usd, min_lot_clamped = compute_risk_parity_lot_scale(
        price_scale=price_scale,
        usd_per_price_unit=usd_per_unit,
        target_vsnap_sl_usd=GOLD_REF_SL_RISK_USD * float(risk_mult),
        volume_min=spec.volume_min,
        volume_step=spec.volume_step,
    )
    allow_partial = q_vsnap_lot >= (2.0 * spec.volume_min - 1e-9)
    active_hrs = spec.active_hours_srv if session_hours_only else None
    eng = NormalizedAllWeatherV5(
        symbol=symbol,
        price_scale=price_scale,
        usd_per_price_unit=usd_per_unit,
        lot_scale=lot_scale,
        digits=spec.digits,
        volume_min=spec.volume_min,
        volume_step=spec.volume_step,
        initial_capital_usd=capital_usd,
        active_hours_srv=active_hrs,
        allow_partial_split=allow_partial,
        risk_multiplier=1.0,  # risk_mult is already baked cleanly into quantized lot_scale
        m5_risk_multiplier=float(risk_mult),
        wave_model=wm,
    )
    meta = {
        "symbol": symbol,
        "asset_class": spec.asset_class,
        "wave_model": wm,
        "ref_spread": round(ref_spread, max(2, spec.digits + 1)),
        "price_scale": round(price_scale, 5),
        "usd_per_unit": round(usd_per_unit, 4),
        "lot_scale": round(lot_scale, 4),
        "vsnap_lot": round(q_vsnap_lot, 2),
        "sl_risk_usd": round(actual_sl_usd, 2),
        "min_lot_clamped": min_lot_clamped,
        "allow_partial_split": allow_partial,
        "active_hours": list(active_hrs) if active_hrs is not None else "24H",
    }
    return eng, meta


_M1Update = tuple[dict[str, Any], list[list[float]], float]


class _BackgroundM1Refresh:
    """Bounded read-only history worker; never mutates trading engines.

    Each reader exclusively owns its connection. Main-loop reads
    and submissions are nonblocking; at most one queued task per symbol.
    """

    def __init__(self, feed_factory: Any, symbols: list[str]):
        self._factory = feed_factory
        self._jobs: Queue = Queue(maxsize=max(1, len(symbols)))
        self._results: Queue = Queue()
        self._pending: set[str] = set()
        self._stop = threading.Event()
        self._sub_retry: dict[str, float] = {}
        # One slow contract must not serialize the initial warm-up for the portfolio.
        for _ in range(min(2, len(symbols))):
            threading.Thread(target=self._run, daemon=True, name="paper-m1-history").start()

    def submit(self, symbol: str, now_label: datetime, server_ts: float, clock: ChartClock | None = None,
               *, missing_quote: bool = False) -> None:
        if symbol in self._pending or self._stop.is_set():
            return
        try:
            mono = time.monotonic()
            subscribe = missing_quote and mono >= self._sub_retry.get(symbol, 0.0)
            self._jobs.put_nowait((symbol, now_label, server_ts, clock, subscribe, missing_quote))
            if subscribe:
                self._sub_retry[symbol] = mono + 60.0
        except Full:
            return
        self._pending.add(symbol)

    def collect(self) -> dict[str, _M1Update | None]:
        updates = {}
        while True:
            try:
                symbol, result, attempted = self._results.get_nowait()
            except Empty:
                return updates
            self._pending.discard(symbol)
            if attempted:
                updates[symbol] = result

    def close(self) -> None:
        # Do not wait for a slow network call on engine shutdown/reconnect.
        self._stop.set()

    def _run(self) -> None:
        feed = None
        try:
            while not self._stop.is_set():
                try:
                    symbol, label, stamp, clock, subscribe, missing = self._jobs.get(timeout=0.1)
                except Empty:
                    continue
                result = None
                try:
                    if feed is None:
                        feed = self._factory()
                        feed.client.connect()
                    feed.chart_clock = clock
                    if subscribe:
                        # Market Watch subscription only, never a substitute quote or order.
                        feed.client.call_tool("add_marketwatch_symbol", {"symbol": symbol})
                    if not missing:
                        bars = _fetch_m1_bars_4h(feed, symbol=symbol, now_label=label, limit=200)
                        result = (analyze_scale_free_m1_context(bars, server_now_ts=stamp), bars, stamp)
                except Exception:
                    if feed is not None:
                        with contextlib.suppress(Exception):
                            feed.client.close()
                    feed = None
                self._results.put((symbol, result, not missing))
        finally:
            if feed is not None:
                with contextlib.suppress(Exception):
                    feed.client.close()


def _apply_m1_updates(
    updates: dict[str, _M1Update | None], engines: dict[str, NormalizedAllWeatherV5],
    metas: dict[str, dict[str, Any]], contexts: dict[str, dict[str, Any]], seeded_counts: dict[str, int],
) -> None:
    """Only the quote thread touches an engine, so nothing races the close path.

    * first successful history  -> full warm-up (the only time this used to happen);
    * later history while FLAT  -> advisory M5 re-seed. After a >120s hole or a frozen
      feed the engine's candles are gone, and without this it needed
      max(ema_slow, atr_len+2) fresh closed bars (105 min on M5) before it could
      signal again. Read-only history only; the position is never touched.
    """
    for sym, update in updates.items():
        if update is None:
            continue
        ctx, bars, as_of = update
        contexts[sym] = ctx
        eng = engines.get(sym)
        if eng is None:
            continue
        try:
            if seeded_counts.get(sym, 0) == 0:
                seeded_counts[sym] = eng.seed_m1_bars(
                    bars, server_now_ts=as_of, spread=metas[sym]["ref_spread"])
            elif hasattr(eng, "maybe_reseed_m5") and not eng._has_open_position():
                eng.maybe_reseed_m5(bars, server_now_ts=as_of)
        except (TypeError, ValueError, ArithmeticError) as exc:
            print(f"[WARN] {sym} M1 warmup pending: {exc}", file=sys.stderr, flush=True)


def _apply_studio_paper_closes(
    *, queue: PaperCloseQueue, engines: dict[str, Any], quotes: dict[str, Any],
    active_syms: list[str], monitored: set[str], trades_fh: Any, now_ts: float,
    engine_started_unix: float, worker_session_id: str | None = None,
) -> bool:
    """Consume requests only with a fresh quote, on the engine thread. Never call MT5."""
    closed_any = False
    try:
        for req in queue.poll():
            sym = str(req.get("symbol") or "").strip()
            stamp = _safe_float(req.get("ts"))
            if not sym or stamp <= 0:
                queue.finish(req, "rejected", reason="invalid_request")
                continue
            if req.get("worker_session_id") is not None and req["worker_session_id"] != worker_session_id:
                queue.finish(req, "stale", reason="different_worker_session")
                continue
            if req.get("worker_session_id") is None and stamp < engine_started_unix:
                queue.finish(req, "stale", reason="request_predates_worker")
                continue
            if sym not in monitored or sym.upper() == "XAUUSD_I":
                queue.finish(req, "rejected", reason="symbol_not_monitored")
                continue
            eng, quote = engines.get(sym), quotes.get(sym) or {}
            bid, ask = _safe_float(quote.get("bid")), _safe_float(quote.get("ask"))
            if eng is None or not (0 < bid <= ask):
                continue  # Pending. Never substitute the previous tick or a snapshot price.
            if not eng._has_open_position():
                queue.finish(req, "no_open_position")
                continue
            queue.begin(req)
            fills = []
            try:
                events = eng.close_open(now_ts, bid, ask, reason="STUDIO_PAPER_CLOSE")
                role = "PROVEN" if sym in active_syms else "WATCH"
                for ev in events:
                    if ev.get("type") != "CLOSE_ALL":
                        continue
                    wave = dict(ev["wave"])
                    wave.update(symbol=sym, role=role, reason="STUDIO_PAPER_CLOSE", request_id=req["id"],
                                recorded_utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
                    trades_fh.write(json.dumps(wave, ensure_ascii=False) + "\n")
                    trades_fh.flush()
                    os.fsync(trades_fh.fileno())
                    fills.append({key: wave.get(key) for key in (
                        "engine", "wave_id", "side", "total_volume", "exit_price", "net_pnl_usd")})
                    closed_any = True
                    _print_trade_event(sym, role, ev, ts=now_ts, sym_realized=eng.realized_pnl_usd)
            except Exception as exc:
                # A close may have changed engine state before the exception. Do not retry it.
                queue.finish(req, "unconfirmed", reason=str(exc), journaled_fills=fills)
                continue
            if fills and not eng._has_open_position():
                queue.finish(req, "closed", fills=fills, engine_ts=now_ts, quote_bid=bid, quote_ask=ask,
                             net_pnl_usd=round(sum(_safe_float(f["net_pnl_usd"]) for f in fills), 2))
            else:
                queue.finish(req, "unconfirmed", reason="incomplete_engine_exit", journaled_fills=fills)
    except OSError as exc:
        print(f"[WARN] PAPER close journal: {exc}", file=sys.stderr, flush=True)
    return closed_any


def _print_trade_event(symbol: str, role: str, ev: dict[str, Any], *, ts: float, sym_realized: float) -> None:
    t_str = _utc_iso(ts)[11:19]
    etype = str(ev.get("type", ""))
    lbl = str(ev.get("engine_label", ev.get("engine", "")))
    side = str(ev.get("side", "")).upper()
    tag = f"[{role}:{symbol}]"
    if etype == "OPEN_L1":
        print(
            f"[{t_str}] {tag:16s} OPEN  {side:4s} {float(ev.get('leg_lot', 0.0)):.2f} lot @ {ev.get('entry')} "
            f"| SL {ev.get('stop')} | {lbl}",
            flush=True,
        )
    elif etype == "FIRE_ADD":
        print(
            f"[{t_str}] {tag:16s} ADD   {side:4s} +{float(ev.get('leg_lot', 0.0)):.2f} "
            f"(tot {float(ev.get('total_volume', 0.0)):.2f}) @ {ev.get('add_price')} | SL->{ev.get('stop')} | {lbl}",
            flush=True,
        )
    elif etype == "PARTIAL_TP":
        banked = float(ev.get("banked_pnl_usd", ev.get("partial_pnl_usd", 0.0)))
        print(
            f"[{t_str}] {tag:16s} P50%  {side:4s} -{float(ev.get('closed_volume', 0.0)):.2f} @ {ev.get('price')} "
            f"| Banked {_fmt_usd(banked)} | Rem {float(ev.get('remaining_volume', 0.0)):.2f} | SL->{ev.get('stop')} | {lbl}",
            flush=True,
        )
    elif etype == "CLOSE_ALL":
        w = ev.get("wave", {})
        if not isinstance(w, dict):
            return
        w_side = str(w.get("side", side)).upper()
        pnl = float(w.get("net_pnl_usd", 0.0))
        mark = "WIN " if pnl > 0 else "LOSS"
        print(
            f"[{t_str}] {tag:16s} CLOSE {mark} {w_side:4s} {float(w.get('total_volume', 0.0)):.2f} lot "
            f"{w.get('avg_entry')}->{w.get('exit_price')} | {_fmt_usd(pnl)} | "
            f"SymTot {_fmt_usd(sym_realized)} | {lbl} ({w.get('close_reason', w.get('exit_reason', ''))})",
            flush=True,
        )


def _compute_portfolio_totals(
    symbols: list[str],
    engines: dict[str, NormalizedAllWeatherV5],
    last_quotes: dict[str, tuple[float, float]],
) -> dict[str, Any]:
    realized = 0.0
    floating = 0.0
    trades = 0
    wins = 0
    losses = 0
    gross_w = 0.0
    gross_l = 0.0
    sum_dd = 0.0
    open_cnt = 0
    for sym in symbols:
        eng = engines.get(sym)
        if eng is None:
            continue
        bid, ask = last_quotes.get(sym, (0.0, 0.0))
        acct = eng.account_summary(bid, ask)
        # ``net_profit_usd`` historically meant equity-inclusive P&L in the
        # base suite but realized-only P&L when auxiliary engines exist.
        # Always aggregate the explicit realized field and add floating once.
        realized += float(acct.get("realized_pnl_usd", acct["net_profit_usd"]))
        floating += float(acct["floating_pnl_usd"])
        trades += int(acct["trades_count"])
        wins += int(acct["wins"])
        losses += int(acct["losses"])
        sum_dd += float(acct["max_dd_usd"])
        open_cnt += len(eng.open_positions(bid, ask))
        for w in eng.waves_closed:
            p = float(w["net_pnl_usd"])
            if p > 0:
                gross_w += p
            else:
                gross_l += abs(p)
    pf = round(gross_w / gross_l, 2) if gross_l > 0 else (99.9 if gross_w > 0 else None)
    wr = round(100.0 * wins / trades, 1) if trades > 0 else 0.0
    return {
        "symbols": list(symbols),
        "realized_pnl_usd": round(realized, 2),
        "floating_pnl_usd": round(floating, 2),
        "total_pnl_usd": round(realized + floating, 2),
        "sum_symbol_max_dd_usd": round(sum_dd, 2),
        "trades_count": trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": wr,
        "pf": pf,
        "open_positions_count": open_cnt,
    }


def _unpack_tick(tick: Any) -> tuple[float, float, float]:
    """Unpack either `(ts, bid, ask, ...)` tuples or `{'ts','bid','ask'}` dicts."""
    if isinstance(tick, dict):
        return float(tick["ts"]), float(tick["bid"]), float(tick["ask"])
    return float(tick[0]), float(tick[1]), float(tick[2])


def _print_dashboard(
    *,
    active_syms: list[str],
    watch_syms: list[str],
    engines: dict[str, NormalizedAllWeatherV5],
    metas: dict[str, dict[str, Any]],
    last_quotes: dict[str, tuple[float, float]],
    tick_counts: dict[str, int],
    rec_counts: dict[str, int],
    now_ts: float,
    elapsed_min: float,
    recording: bool,
) -> None:
    del metas, tick_counts, rec_counts
    t_str = _utc_iso(now_ts)[:19].replace("T", " ")
    total = _compute_portfolio_totals(active_syms + watch_syms, engines, last_quotes)
    rec_lbl = "REC=ON" if recording else "REC=OFF"
    print(f"\n{'=' * 68}", flush=True)
    print(
        f" MULTI-SYMBOL ALL-WEATHER V5 PAPER  |  {t_str}  |  ORDERS=0  |  {rec_lbl}",
        flush=True,
    )
    print("-" * 82, flush=True)
    print(f"{'SYMBOL':18s} {'PRICE':>10s} {'STATUS':>16s} {'TRADES':>7s} {'PROFIT / LOSS':>16s}", flush=True)
    for role, syms in (("PROVEN", active_syms), ("WATCH", watch_syms)):
        for sym in syms:
            eng = engines.get(sym)
            if eng is None:
                print(f"{sym:18s} {'—':>10s} {'NO_QUOTE':>16s}", flush=True)
                continue
            bid, ask = last_quotes.get(sym, (0.0, 0.0))
            d = eng.digits
            acct = eng.account_summary(bid, ask)
            radar = eng.radar_summary(bid, ask)
            sym_total = float(acct.get("realized_pnl_usd", acct["net_profit_usd"])) + float(acct["floating_pnl_usd"])
            label = sym if role == "PROVEN" else f"{sym} (watch)"
            st_lbl = radar["status"]
            if st_lbl == "MARKET_CLOSED":
                st_txt = "CLOSED"
            elif st_lbl == "IN_TRADE":
                st_txt = "IN TRADE"
            elif st_lbl == "SCANNING":
                mv_p = abs(float(radar.get("move_primary", radar["move_60s"])))
                nd_p = float(radar.get("need_primary", radar["need_60s"]))
                st_txt = f"SCAN {radar['pct_to_trigger']:>3d}% ({mv_p:.{min(2, d)}f}/{nd_p:.{min(2, d)}f})"
                if len(st_txt) > 16:
                    st_txt = f"SCAN {radar['pct_to_trigger']:>3d}%"
            else:
                st_txt = st_lbl
            print(
                f"{label:18s} {bid:10.{d}f} {st_txt:>16s} {acct['trades_count']:6d}   {_fmt_usd(sym_total):>14s}",
                flush=True,
            )
            for pos in eng.open_positions(bid, ask):
                print(
                    f"   OPEN {sym}: {pos['side']:4s} {pos['volume']:.2f} @ {pos['avg_entry']} "
                    f"| SL {pos['stop']} | {_fmt_usd(pos['pnl_usd'])}",
                    flush=True,
                )
    print("-" * 82, flush=True)
    print(f" SESSION PROFIT / LOSS: {_fmt_usd(total['total_pnl_usd'])} (all {len(active_syms + watch_syms)} PAPER symbols)", flush=True)
    print("=" * 82, flush=True)


def _build_snapshot(
    *,
    started_utc: str,
    preset: str,
    risk_mult: float,
    active_syms: list[str],
    watch_syms: list[str],
    engines: dict[str, NormalizedAllWeatherV5],
    metas: dict[str, dict[str, Any]],
    last_quotes: dict[str, tuple[float, float]],
    tick_counts: dict[str, int],
    rec_counts: dict[str, int],
    seeded_counts: dict[str, int],
    reconnect_count: int,
    consecutive_errors: int,
    mode: str,
    worker_session_id: str | None = None,
    quote_receipts: dict[str, float] | None = None,
    initial_history: set[str] | None = None,
    wave_model: str = DEFAULT_WAVE_MODEL,
) -> dict[str, Any]:
    per_sym: dict[str, Any] = {}
    for role, syms in (("proven", active_syms), ("watchlist", watch_syms)):
        for sym in syms:
            eng = engines.get(sym)
            if eng is None:
                per_sym[sym] = {"role": role, "ticks_processed": 0, "ticks_recorded": 0, "seeded_m1_bars": 0,
                                "radar": {"status": "NO_QUOTE"}, "open_positions": []}
                continue
            bid, ask = last_quotes.get(sym, (0.0, 0.0))
            acct = eng.account_summary(bid, ask)
            per_sym[sym] = {
                "role": role,
                "meta": metas.get(sym, {}),
                "quote": {"bid": bid, "ask": ask, "spread": round(max(0.0, ask - bid), max(2, eng.digits + 1))},
                "radar": eng.radar_summary(bid, ask),
                "account": acct,
                "open_positions": eng.open_positions(bid, ask),
                "initial_history_pending": sym in (initial_history or ()),
                "last_quote_received_ts": (quote_receipts or {}).get(sym),
                "ticks_processed": tick_counts.get(sym, 0),
                "ticks_recorded": rec_counts.get(sym, 0),
                "seeded_m1_bars": seeded_counts.get(sym, 0),
                "recent_trades": eng.waves_closed[-15:],
            }
    return {
        "schema": "multi_symbol_aw_v5_live_v1",
        "engine_time_basis": "mt5_chart",
        "worker_session_id": worker_session_id,
        "mode": mode,
        "paper_only": True,
        "orders_submitted": 0,
        "engine_version": "v5",
        "wave_model": normalize_wave_model(wave_model),
        "preset": preset,
        "risk_multiplier": risk_mult,
        "started_utc": started_utc,
        "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "reconnect_count": reconnect_count,
        "consecutive_errors": consecutive_errors,
        "proven_portfolio": _compute_portfolio_totals(active_syms, engines, last_quotes),
        "watchlist_summary": _compute_portfolio_totals(watch_syms, engines, last_quotes),
        "symbols": per_sym,
    }


def _make_mock_symbol_ticks(symbol: str, *, base_px: float, spread: float, scale: float) -> list[tuple[float, float, float]]:
    """Generate a synthetic tick stream with a clean impulse wave + a bad-tick teleport spike."""
    t0 = 1795860000.0  # 2026-11-26 10:00 UTC
    ticks: list[tuple[float, float, float]] = []
    px = base_px
    # 15m quiet baseline
    for i in range(900):
        px = base_px + (0.15 * scale) * ((i % 7) - 3) / 3.0
        ticks.append((t0 + i, round(px, 4), round(px + spread, 4)))
    # Inject a single-tick 6x bad-tick spike that MUST be blocked by the V5 teleport guard
    spike_ts = t0 + 901
    ticks.append((spike_ts, round(base_px + 6.5 * scale, 4), round(base_px + 6.5 * scale + spread, 4)))
    ticks.append((spike_ts + 1, round(base_px, 4), round(base_px + spread, 4)))
    # 120s cooldown absorption, then clean multi-step bullish wave (+12x scale over 40s)
    for i in range(130):
        ticks.append((spike_ts + 2 + i, round(base_px, 4), round(base_px + spread, 4)))
    wave_t0 = spike_ts + 135
    for i in range(180):
        if i < 20:
            px = base_px + (0.35 * scale) * i
        elif i < 90:
            px = base_px + (7.0 * scale) + (0.12 * scale) * (i - 20)
        else:
            px = base_px + (15.4 * scale) - (0.06 * scale) * (i - 90)
        ticks.append((wave_t0 + i, round(px, 4), round(px + spread, 4)))
    return ticks


def _run_mock(args: argparse.Namespace, report_path: Path | None) -> int:
    active_syms, watch_syms = resolve_symbol_plan(args)
    all_syms = active_syms + watch_syms
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    ref_spreads = _load_reference_spreads()

    mock_prices = {
        "NAS100_i": 25300.0,
        "XAGUSD_i": 44.500,
        "US500_i": 6820.0,
        "GER40_i": 23800.0,
        "US30_i": 50400.0,
        "WTI_i": 84.20,
        "BITCOIN_i": 60300.0,
        "ETHEREUM_i": 1688.0,
        "USDJPY_i": 159.300,
        "GBPUSD_i": 1.31040,
        "GBPJPY_i": 208.750,
        "EURJPY_i": 174.750,
    }
    engines: dict[str, NormalizedAllWeatherV5] = {}
    metas: dict[str, dict[str, Any]] = {}
    last_quotes: dict[str, tuple[float, float]] = {}
    tick_counts: dict[str, int] = {}
    rec_counts: dict[str, int] = {}
    seeded_counts: dict[str, int] = {}
    started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for sym in all_syms:
        spec = specs.get(sym, AlpariSymbolSpec(sym, "OTHER", 1.0, "USD", 2))
        ref_sp = ref_spreads.get(sym, 0.40)
        base_px = mock_prices.get(sym, 1000.0)
        eng, meta = build_symbol_engine(
            sym,
            spec=spec,
            ref_spread=ref_sp,
            mid_price=base_px,
            capital_usd=args.capital,
            risk_mult=args.risk_mult,
            session_hours_only=args.session_hours_only,
            wave_model=args.model,
        )
        engines[sym] = eng
        metas[sym] = meta
        seeded_counts[sym] = 0
        ticks = _make_mock_symbol_ticks(sym, base_px=base_px, spread=ref_sp, scale=eng.price_scale)
        role = "PROVEN" if sym in active_syms else "WATCH"
        m1_ctx = {"bias": 1, "label": "BULL_TREND", "support": base_px - 2 * eng.price_scale, "resistance": base_px + 2 * eng.price_scale, "atr_m1": eng.price_scale}
        last_ts, last_bid, last_ask = 0.0, base_px, base_px + ref_sp
        for ts, bid, ask in ticks:
            evs = eng.on_tick(ts, bid, ask, m1_ctx)
            for ev in evs:
                _print_trade_event(sym, role, ev, ts=ts, sym_realized=eng.realized_pnl_usd)
            last_ts, last_bid, last_ask = ts, bid, ask
        eng.close_open(last_ts, last_bid, last_ask, reason="eof_mock")
        last_quotes[sym] = (last_bid, last_ask)
        tick_counts[sym] = len(ticks)
        rec_counts[sym] = 0

    _print_dashboard(
        active_syms=active_syms,
        watch_syms=watch_syms,
        engines=engines,
        metas=metas,
        last_quotes=last_quotes,
        tick_counts=tick_counts,
        rec_counts=rec_counts,
        now_ts=1795861300.0,
        elapsed_min=20.0,
        recording=False,
    )
    if report_path is not None:
        snap = _build_snapshot(
            started_utc=started_utc,
            preset=args.preset,
            risk_mult=args.risk_mult,
            active_syms=active_syms,
            watch_syms=watch_syms,
            engines=engines,
            metas=metas,
            last_quotes=last_quotes,
            tick_counts=tick_counts,
            rec_counts=rec_counts,
            seeded_counts=seeded_counts,
            reconnect_count=0,
            consecutive_errors=0,
            mode="mock",
            wave_model=args.model,
        )
        _write_atomic_json(report_path, snap)
    return 0


def _run_replay(args: argparse.Namespace, report_path: Path | None) -> int:
    active_syms, watch_syms = resolve_symbol_plan(args)
    all_syms = active_syms + watch_syms
    logs_dir = Path(args.logs_dir)
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    ref_spreads = _load_reference_spreads()
    file_map = discover_recorded_symbol_files(logs_dir)

    engines: dict[str, NormalizedAllWeatherV5] = {}
    metas: dict[str, dict[str, Any]] = {}
    last_quotes: dict[str, tuple[float, float]] = {}
    tick_counts: dict[str, int] = {}
    rec_counts: dict[str, int] = {}
    seeded_counts: dict[str, int] = {}
    started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    latest_ts = 0.0  # archived engine/chart time, not the replay host clock

    print("=" * 96)
    print(f"MULTI-SYMBOL ALL-WEATHER V5 OFFLINE REPLAY  |  preset={args.preset}  |  risk={args.risk_mult:.2g}x  |  ORDERS=0")
    print("=" * 96)

    for sym in all_syms:
        files = file_map.get(sym, [])
        if not files:
            print(f"  [SKIP] {sym}: no recorded logs/s1_ticks_{sym}_*.jsonl files found in {logs_dir}")
            continue
        segs, raw_cnt = load_deduplicated_symbol_segments(files, gap_split_sec=120.0, freeze_split_sec=300.0)
        all_t = [t for seg in segs for t in seg]
        if len(all_t) < 100:
            print(f"  [SKIP] {sym}: only {len(all_t)} active ticks after freeze stripping")
            continue

        spreads_obs = sorted(max(0.0, _unpack_tick(t)[2] - _unpack_tick(t)[1]) for t in all_t)
        med_sp = spreads_obs[len(spreads_obs) // 2]
        ref_sp = med_sp if med_sp > 0 else ref_spreads.get(sym, 0.40)
        _, mid_b, mid_a = _unpack_tick(all_t[len(all_t) // 2])
        mid_px = 0.5 * (mid_b + mid_a)
        spec = specs.get(sym, AlpariSymbolSpec(sym, "OTHER", 1.0, "USD", 2))
        eng, meta = build_symbol_engine(
            sym,
            spec=spec,
            ref_spread=ref_sp,
            mid_price=mid_px,
            capital_usd=args.capital,
            risk_mult=args.risk_mult,
            session_hours_only=args.session_hours_only,
            wave_model=args.model,
        )
        engines[sym] = eng
        metas[sym] = meta
        seeded_counts[sym] = 0
        role = "PROVEN" if sym in active_syms else "WATCH"

        # Causal scale-free M1 bar builder during offline replay
        m1_bars: list[list[float]] = []
        cur_min: int | None = None
        bo = bh = bl = bc = 0.0
        cur_ctx: dict[str, Any] = {"bias": 0, "label": "INSUFFICIENT_M1", "support": None, "resistance": None, "atr_m1": 0.0}
        last_ts, last_bid, last_ask = _unpack_tick(all_t[0])

        for si, seg in enumerate(segs):
            if si > 0:
                eng.reset_segment()
                cur_min = None
            for t in seg:
                ts, bid, ask = _unpack_tick(t)
                mid = 0.5 * (bid + ask)
                m = int(ts // 60) * 60
                if cur_min is None:
                    cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
                elif m != cur_min:
                    m1_bars.append([float(cur_min), bo, bh, bl, bc, 1.0])
                    if len(m1_bars) > 220:
                        m1_bars = m1_bars[-220:]
                    cur_ctx = analyze_scale_free_m1_context(m1_bars)
                    cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
                else:
                    if mid > bh:
                        bh = mid
                    if mid < bl:
                        bl = mid
                    bc = mid

                evs = eng.on_tick(ts, bid, ask, cur_ctx)
                for ev in evs:
                    if args.verbose or ev.get("type") == "CLOSE_ALL":
                        _print_trade_event(sym, role, ev, ts=ts, sym_realized=eng.realized_pnl_usd)
                last_ts, last_bid, last_ask = ts, bid, ask
            eng.close_open(last_ts, last_bid, last_ask, reason="eof_seg")

        last_quotes[sym] = (last_bid, last_ask)
        tick_counts[sym] = len(all_t)
        rec_counts[sym] = raw_cnt
        latest_ts = max(latest_ts, last_ts)

    _print_dashboard(
        active_syms=[s for s in active_syms if s in engines],
        watch_syms=[s for s in watch_syms if s in engines],
        engines=engines,
        metas=metas,
        last_quotes=last_quotes,
        tick_counts=tick_counts,
        rec_counts=rec_counts,
        now_ts=latest_ts,
        elapsed_min=0.0,
        recording=False,
    )
    if report_path is not None:
        snap = _build_snapshot(
            started_utc=started_utc,
            preset=args.preset,
            risk_mult=args.risk_mult,
            active_syms=[s for s in active_syms if s in engines],
            watch_syms=[s for s in watch_syms if s in engines],
            engines=engines,
            metas=metas,
            last_quotes=last_quotes,
            tick_counts=tick_counts,
            rec_counts=rec_counts,
            seeded_counts=seeded_counts,
            reconnect_count=0,
            consecutive_errors=0,
            mode="replay",
            wave_model=args.model,
        )
        _write_atomic_json(report_path, snap)
        print(f"Saved replay report -> {report_path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified Multi-Symbol All-Weather V5 Live Paper Monitor & Tick Recorder (ORDERS=0)"
    )
    parser.add_argument(
        "--preset",
        default="proven",
        choices=tuple(PRESET_DEFINITIONS.keys()),
        help="Symbol preset: 'proven' (NAS100_i+XAGUSD_i), 'top4' (4 symbols), or 'all' (all 21 non-Gold Alpari symbols)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_WAVE_MODEL,
        choices=WAVE_MODEL_CHOICES,
        help="Strategy model (default: v5_m5_pullback — V5 + M5 EMA Pullback Pro; all prior models remain selectable)",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=[],
        help="Optional custom list of broker symbols (overrides --preset)",
    )
    parser.add_argument(
        "--exclude",
        nargs="+",
        default=[],
        help=(
            "Symbols to drop from whatever --preset/--symbols resolves to. "
            "Walk-forward on 903 trades: AUDJPY_i and US30_i were the worst symbols in the "
            "first half AND the second half, and dropping exactly those two beat 95%% of random "
            "two-symbol drops on the held-out half at all three time cuts. This is an avoidance, "
            "not an edge: it cuts the loss, it does not turn it into a profit."
        ),
    )
    parser.add_argument("--capital", type=float, default=1000.0, help="Starting paper balance per symbol USD (default 1000)")
    parser.add_argument(
        "--risk-mult",
        type=float,
        default=1.0,
        help="Risk-parity lot multiplier across symbols (default 1.0; e.g. 1.5 or 2.0)",
    )
    parser.add_argument(
        "--session-hours-only",
        action="store_true",
        help="Restrict entries to each symbol's primary exchange session hours (default: 24h with V5 HTF+freeze guards)",
    )
    parser.add_argument("--poll-seconds", type=float, default=0.50, help="Batch quote poll interval (default 0.50s)")
    parser.add_argument("--status-seconds", type=float, default=15.0, help="Dashboard print interval (default 15s)")
    parser.add_argument("--report-seconds", type=float, default=30.0, help="JSON snapshot interval (default 30s)")
    parser.add_argument("--minutes", type=float, default=0.0, help="Run duration in minutes (0 = until Ctrl+C)")
    parser.add_argument("--record", action="store_true", help="Simultaneously record throttled ticks to logs/s1_ticks_<SYM>_<DATE>.jsonl")
    parser.add_argument("--report-file", default="", help="Atomic JSON status path (defaults to reports/paper_live/multi_symbol_aw_v5_live.json)")
    parser.add_argument("--trades-log", default="", help="Closed trades JSONL path (defaults to logs/multi_symbol_aw_v5_trades.jsonl)")
    parser.add_argument("--logs-dir", default=str(ROOT / "logs"), help="Tick logs directory for --replay (default logs/)")
    parser.add_argument("--replay", action="store_true", help="Offline replay on recorded non-Gold tick logs (no MT5 needed)")
    parser.add_argument("--mock", action="store_true", help="Instant synthetic smoke test verifying V5 + teleport guard (no MT5 needed)")
    parser.add_argument("--verbose", action="store_true", help="Print OPEN/ADD/P50 events during --replay")
    args = parser.parse_args(argv)

    os.environ["TRADE_MCP_ALLOW_TRADING"] = "false"
    os.environ["TRADE_MCP_PAPER_TRADING"] = "true"

    if args.report_file:
        report_path = _ensure_in_reports_or_logs(Path(args.report_file))
    elif not args.mock and not args.replay:
        rm_sfx = "" if abs(args.risk_mult - 1.0) < 1e-6 else f"_r{args.risk_mult:.2g}x".replace(".", "p")
        report_path = _ensure_in_reports_or_logs(
            ROOT / "reports" / "paper_live" / f"multi_symbol_aw_v5_live{rm_sfx}.json"
        )
    else:
        report_path = None

    if args.mock:
        return _run_mock(args, report_path)
    if args.replay:
        return _run_replay(args, report_path)

    try:
        with live_worker_lock(ROOT, "multi_paper") as session:
            return _run_live(args, report_path, session)
    except WorkerAlreadyRunning as exc:
        print(f"[BLOCKED] {exc}", file=sys.stderr, flush=True)
        return 2


def _run_live(args: argparse.Namespace, report_path: Path | None, session: str) -> int:
    engine_started_unix = time.time()
    trades_log_path = _ensure_in_reports_or_logs(
        Path(args.trades_log) if args.trades_log else (ROOT / "logs" / "multi_symbol_aw_v5_trades.jsonl")
    )

    active_syms, watch_syms = resolve_symbol_plan(args)
    all_syms = active_syms + watch_syms
    specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
    ref_spreads = _load_reference_spreads()

    stop_requested = False

    def _handle_signal(_sig: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGBREAK"):  # Windows Studio sends CTRL_BREAK_EVENT to the child group
        signal.signal(signal.SIGBREAK, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    load_dotenv(ROOT / ".env")
    cfg = Config.from_env()
    started_utc = datetime.now(timezone.utc).isoformat(timespec="seconds")
    engines: dict[str, NormalizedAllWeatherV5] = {}
    metas: dict[str, dict[str, Any]] = {}
    m1_ctxs: dict[str, dict[str, Any]] = {s: {"bias": 0, "label": "WARMUP", "support": None, "resistance": None, "atr_m1": 0.0} for s in all_syms}
    initial_history: set[str] = set()
    quote_receipts: dict[str, float] = {}
    last_quotes: dict[str, tuple[float, float]] = {}
    tick_counts: dict[str, int] = {s: 0 for s in all_syms}
    rec_counts: dict[str, int] = {s: 0 for s in all_syms}
    seeded_counts: dict[str, int] = {s: 0 for s in all_syms}
    last_rec_quote: dict[str, tuple[float, float] | None] = {s: None for s in all_syms}
    last_rec_change_ts: dict[str, float] = {s: 0.0 for s in all_syms}
    last_rec_write_ts: dict[str, float] = {s: 0.0 for s in all_syms}
    tick_fhs: dict[str, Any] = {}
    open_day = ""

    close_queue = PaperCloseQueue(ROOT / "logs")
    monitored = set(all_syms)
    trades_fh = _open_private_append(trades_log_path)
    reconnect_count = 0
    consecutive_errors = 0
    start_mono = time.monotonic()
    last_status_mono = 0.0
    last_report_mono = -float("inf")
    last_m1_mono = 0.0
    chart_origin = 0.0

    def _rotate_tick_files(utc_day: str) -> None:
        nonlocal open_day
        if not args.record or utc_day == open_day:
            return
        for fh in tick_fhs.values():
            try:
                fh.flush()
                fh.close()
            except Exception:
                pass
        tick_fhs.clear()
        for sym in all_syms:
            p = _daily_tick_path(sym, utc_day, logs_dir=ROOT / "logs")
            tick_fhs[sym] = _open_private_append(p)
        open_day = utc_day
        print(f"[REC] Recording ticks for {len(all_syms)} symbols into logs/s1_ticks_*_{utc_day}.jsonl", flush=True)

    print("=" * 96)
    print(f"MULTI-SYMBOL ALL-WEATHER V5 LIVE PAPER  |  preset={args.preset}  |  risk={args.risk_mult:.2g}x  |  ORDERS=0")
    print(f"  PROVEN ACTIVE : {', '.join(active_syms)}")
    if watch_syms:
        print(f"  WATCH SHADOW  : {', '.join(watch_syms)}")
    print(f"  REPORT FILE   : {report_path}")
    print(f"  TRADES LOG    : {trades_log_path}")
    print("=" * 96, flush=True)

    try:
        while not stop_requested:
            feed: ReadOnlyNativeFeed | None = None
            history_worker = None
            try:
                with loopback_native():
                    feed = ReadOnlyNativeFeed(cfg.mcp_url, cfg.mcp_token, all_syms[0], timeout=20.0)
                    feed.client.connect()
                    srv_ts, srv_dt = _server_now(feed)
                    chart_origin = srv_ts - time.monotonic()

                    # One contract-spec read. Missing symbols are subscribed off-loop;
                    # never wait for 21 individual quotes or history fetches here.
                    if len(engines) < len(all_syms):
                        specs = _override_specs_from_live_rows(specs, _fetch_all_symbols_rows(feed, include_hidden=True, limit=1000))

                    history_worker = _BackgroundM1Refresh(
                        lambda: ReadOnlyNativeFeed(cfg.mcp_url, cfg.mcp_token, all_syms[0], timeout=8.0),
                        all_syms,
                    )
                    m1_rr_idx = 0
                    m1_step_sec = max(2.5, 24.0 / max(1, len(all_syms)))
                    anchor_ts, anchor_label = srv_ts, srv_dt
                    last_clock_mono = time.monotonic()
                    last_pos_m1_mono = 0.0
                    last_min_marker = -1

                    while not stop_requested:
                        loop_t0 = time.monotonic()
                        elapsed_min = (loop_t0 - start_mono) / 60.0
                        if args.minutes > 0.0 and elapsed_min >= args.minutes:
                            stop_requested = True
                            break

                        try:
                            # History scheduling only: network reads run off the quote/close loop.
                            # M1 refresh policy:
                            #   1) symbols WITH open positions refresh every ~5s
                            #   2) right after each minute roll, everyone else refreshes once
                            #   3) fallback: staggered round-robin so warmup never stalls
                            if (loop_t0 - last_clock_mono) >= 20.0:
                                srv_ts, srv_dt = _server_now(feed)
                                chart_origin = srv_ts - time.monotonic()
                                anchor_ts, anchor_label = srv_ts, srv_dt
                                last_clock_mono = loop_t0
                            else:
                                srv_ts = time.monotonic() + chart_origin
                                srv_dt = anchor_label + timedelta(seconds=srv_ts - anchor_ts)

                            quotes = _fetch_batch_quotes(feed, all_syms, individual_fallback=False)
                            for sym, q in quotes.items():
                                if sym in engines:
                                    continue
                                # Calibrate only on an actual bid/ask, never a made-up midpoint.
                                bid, ask = q["bid"], q["ask"]
                                ref = _select_live_ref_spread(sym, ref_spreads, ask - bid)
                                engines[sym], metas[sym] = build_symbol_engine(
                                    sym, spec=specs.get(sym, AlpariSymbolSpec(sym, "OTHER", 1.0, "USD", 2)),
                                    ref_spread=ref, mid_price=(bid + ask) / 2, capital_usd=args.capital,
                                    risk_mult=args.risk_mult, session_hours_only=args.session_hours_only, wave_model=args.model)
                                initial_history.add(sym)

                            def _refresh_m1(sym_m1: str) -> None:
                                history_worker.submit(sym_m1, srv_dt, srv_ts, feed.chart_clock, missing_quote=sym_m1 not in quotes)

                            updates = history_worker.collect()
                            _apply_m1_updates(updates, engines, metas, m1_ctxs, seeded_counts)
                            # A failed first seed falls back to the engine's own live-bar
                            # warm-up, just like the synchronous worker. A subscription
                            # alone is never a history attempt. Successful late seed retries
                            # still apply on this thread, without resetting live state.
                            initial_history.difference_update(updates)
                            for sym in all_syms:
                                if sym in initial_history and sym in quotes:
                                    _refresh_m1(sym)
                            pos_syms = [
                                s for s in all_syms
                                if s in engines and engines[s]._has_open_position()
                            ]
                            if pos_syms and (loop_t0 - last_pos_m1_mono) >= 5.0:
                                for s in pos_syms:
                                    _refresh_m1(s)
                                last_pos_m1_mono = loop_t0
                                last_m1_mono = loop_t0

                            cur_min_marker = int(srv_ts // 60)
                            if cur_min_marker != last_min_marker:
                                for s in all_syms:
                                    if s not in pos_syms:
                                        _refresh_m1(s)
                                last_min_marker = cur_min_marker
                                last_m1_mono = loop_t0
                            elif not pos_syms and (loop_t0 - last_m1_mono) >= m1_step_sec and all_syms:
                                sym_m1 = all_syms[m1_rr_idx % len(all_syms)]
                                m1_rr_idx += 1
                                _refresh_m1(sym_m1)
                                last_m1_mono = loop_t0

                            now_ts = time.monotonic() + chart_origin
                            utc_day = datetime.now(timezone.utc).strftime("%Y%m%d")
                            _rotate_tick_files(utc_day)
                            consecutive_errors = 0

                            # Studio manual PAPER close (button in Studio UI) — engine
                            # executes via its own close path so P&L lands in the log.
                            if _apply_studio_paper_closes(
                                queue=close_queue, monitored=monitored,
                                engines=engines,
                                quotes=quotes,
                                active_syms=active_syms,
                                trades_fh=trades_fh,
                                now_ts=now_ts,
                                engine_started_unix=engine_started_unix, worker_session_id=session,
                            ):
                                last_report_mono = -float("inf")  # publish even if host just booted

                            for sym in all_syms:
                                q = quotes.get(sym)
                                if not q:
                                    continue
                                bid_now, ask_now = float(q["bid"]), float(q["ask"])
                                if bid_now <= 0.0 or ask_now < bid_now:
                                    continue
                                last_quotes[sym] = (bid_now, ask_now)
                                quote_receipts[sym] = time.time()

                                # Throttled tick recording (10s throttle after 30s of identical frozen quote)
                                if args.record and sym in tick_fhs:
                                    q_rec = (bid_now, ask_now)
                                    should_write = True
                                    if q_rec != last_rec_quote[sym]:
                                        last_rec_quote[sym] = q_rec
                                        last_rec_change_ts[sym] = now_ts
                                    elif (now_ts - last_rec_change_ts[sym]) >= 30.0 and (now_ts - last_rec_write_ts[sym]) < 10.0:
                                        should_write = False
                                    if should_write:
                                        tick_fhs[sym].write(_format_tick_line(now_ts, bid_now, ask_now, m1_ctxs[sym]))
                                        last_rec_write_ts[sym] = now_ts
                                        rec_counts[sym] += 1
                                        if rec_counts[sym] % 20 == 0:
                                            tick_fhs[sym].flush()

                                eng = engines.get(sym)
                                if eng is None or sym in initial_history:
                                    continue  # record quotes while this symbol awaits its own first M1 result
                                role = "PROVEN" if sym in active_syms else "WATCH"
                                evs = eng.on_tick(now_ts, bid_now, ask_now, m1_ctxs[sym])
                                tick_counts[sym] += 1
                                for ev in evs:
                                    _print_trade_event(sym, role, ev, ts=now_ts, sym_realized=eng.realized_pnl_usd)
                                    if ev.get("type") == "CLOSE_ALL":
                                        w = dict(ev["wave"])
                                        w["role"] = role
                                        w["recorded_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                                        trades_fh.write(json.dumps(w, ensure_ascii=False) + "\n")
                                        trades_fh.flush()

                            if (loop_t0 - last_status_mono) >= args.status_seconds:
                                _print_dashboard(
                                    active_syms=active_syms,
                                    watch_syms=watch_syms,
                                    engines=engines,
                                    metas=metas,
                                    last_quotes=last_quotes,
                                    tick_counts=tick_counts,
                                    rec_counts=rec_counts,
                                    now_ts=now_ts,
                                    elapsed_min=elapsed_min,
                                    recording=args.record,
                                )
                                last_status_mono = loop_t0

                            if report_path is not None and (loop_t0 - last_report_mono) >= args.report_seconds:
                                snap = _build_snapshot(
                                    started_utc=started_utc,
                                    preset=args.preset,
                                    risk_mult=args.risk_mult,
                                    active_syms=active_syms,
                                    watch_syms=watch_syms,
                                    engines=engines,
                                    metas=metas,
                                    last_quotes=last_quotes,
                                    tick_counts=tick_counts,
                                    rec_counts=rec_counts,
                                    seeded_counts=seeded_counts,
                                    reconnect_count=reconnect_count,
                                    consecutive_errors=consecutive_errors,
                                    mode="live",
                                    worker_session_id=session, quote_receipts=quote_receipts, initial_history=initial_history,
                                    wave_model=args.model,
                                )
                                try:
                                    _write_atomic_json(report_path, snap)
                                except OSError as exc:
                                    print(
                                        f"[WARN] report write failed ({report_path.name}): {exc}",
                                        flush=True,
                                    )
                                last_report_mono = loop_t0

                        except Exception as exc:
                            consecutive_errors += 1
                            print(f"[WARN] poll error ({consecutive_errors}): {exc}", flush=True)
                            if consecutive_errors >= 5:
                                raise

                        sleep_left = args.poll_seconds - (time.monotonic() - loop_t0)
                        if sleep_left > 0.0:
                            time.sleep(sleep_left)

            except Exception as exc:
                if stop_requested:
                    break
                reconnect_count += 1
                print(f"[RECONNECT #{reconnect_count}] Feed error: {exc} — retrying in 3s...", flush=True)
                time.sleep(3.0)
            finally:
                if history_worker is not None:
                    history_worker.close()
                if feed is not None:
                    with contextlib.suppress(Exception):
                        feed.client.close()
    finally:
        try:
            close_queue.flush()
        except OSError as exc:
            print(f"[WARN] PAPER close result not persisted: {exc}", file=sys.stderr, flush=True)
        # Final atomic snapshot + clean file handles (never leave half-written JSON)
        now_ts = time.monotonic() + chart_origin
        if report_path is not None:
            try:
                snap = _build_snapshot(
                    started_utc=started_utc,
                    preset=args.preset,
                    risk_mult=args.risk_mult,
                    active_syms=active_syms,
                    watch_syms=watch_syms,
                    engines=engines,
                    metas=metas,
                    last_quotes=last_quotes,
                    tick_counts=tick_counts,
                    rec_counts=rec_counts,
                    seeded_counts=seeded_counts,
                    reconnect_count=reconnect_count,
                    consecutive_errors=consecutive_errors,
                    mode="live_stopped",
                    worker_session_id=session,
                    wave_model=args.model,
                )
                _write_atomic_json(report_path, snap)
            except Exception:
                pass
        # Journal the positions that were still open when the loop stopped. Without
        # this a Ctrl+C silently drops every live basket: the trade never reaches the
        # journal, so the next audit reads a smaller and systematically different sample
        # than what actually traded. Closed at the last quote we saw and labelled
        # `eof_seg` so the audit can treat the row for what it is -- a paper-out of an
        # unfinished position, not a strategy exit. A missing exit is worse than a
        # labelled one.
        if engines:
            now_close = time.monotonic() + chart_origin
            for sym, eng in engines.items():
                if not getattr(eng, "_has_open_position", None) or not eng._has_open_position():
                    continue
                last = last_quotes.get(sym) or (0.0, 0.0)
                bid_e, ask_e = float(last[0] or 0.0), float(last[1] or 0.0)
                if bid_e <= 0.0 or ask_e <= 0.0:
                    print(f"[WARN] {sym}: پوزیشن باز ماند ولی قیمت آخر نبود — ردیف نشد", flush=True)
                    continue
                with contextlib.suppress(Exception):
                    for ev in eng.close_open(now_close, bid_e, ask_e, reason="eof_seg"):
                        if ev.get("type") == "CLOSE_ALL":
                            w = dict(ev["wave"])
                            w["role"] = "PROVEN" if sym in active_syms else "WATCH"
                            w["recorded_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                            trades_fh.write(json.dumps(w, ensure_ascii=False) + "\n")
                            print(
                                f"[EOF] {sym}: پوزیشن باز با قیمت آخر بسته شد "
                                f"({w.get('net_pnl_usd', 0.0):+.2f}) و در لاگ نوشته شد",
                                flush=True,
                            )
        for fh in tick_fhs.values():
            try:
                fh.flush()
                fh.close()
            except Exception:
                pass
        try:
            trades_fh.flush()
            trades_fh.close()
        except Exception:
            pass
        if engines:
            _print_dashboard(
                active_syms=active_syms,
                watch_syms=watch_syms,
                engines=engines,
                metas=metas,
                last_quotes=last_quotes,
                tick_counts=tick_counts,
                rec_counts=rec_counts,
                now_ts=now_ts,
                elapsed_min=(time.monotonic() - start_mono) / 60.0,
                recording=args.record,
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
