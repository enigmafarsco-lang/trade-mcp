#!/usr/bin/env python3
"""Offline audit: WHY entries are late and exits are late (read-only, ORDERS=0).

Three live complaints are made measurable here, and every headline number is
decomposed so a cause is never assumed:

  1. LATE EXIT  -- ``st_flip_exit`` / ``counter_streak_exit_bars`` are evaluated only
                   on CLOSED M5 bars, so between bar boundaries the only fast path is
                   the hard stop / trailing stop. Measured as "green then loss" and as
                   the give-back between the in-trade peak and the realised exit.
  2. LATE ENTRY -- any >120s recorder gap and any frozen quote (>``stale_freeze_sec``)
                   calls ``reset_buffers()``; a feed reopen also blocks entries for
                   ``reopen_warmup_sec``. After that the engine needs
                   ``max(ema_slow, atr_len + 2)`` fresh closed M5 bars before it can
                   fire again (21 bars = 105 min of silence). The live workers only
                   re-seed M1 history at STARTUP, never after a gap.
  3. NO RE-ENTRY-- a flat engine cannot act on the same symbol for a fixed
                   ``cooldown_sec`` after every close, and the multi-symbol wrapper
                   mutes the whole symbol for 2s while any sibling engine holds a
                   basket. Measured as the number of fresh set-ups lost inside the
                   cooldown window after each exit.

Input is the owner's own recorder output (``logs/s1_ticks_<SYM>_<YYYYMMDD>.jsonl``,
V5.16 ``ts`` / ``bid`` / ``ask`` / ``ts_basis=mt5_chart`` / ``received_ts_utc`` rows).
It is read with the same loader the deployed offline replay uses
(``audit_multi_symbol_waves.load_deduplicated_symbol_segments``) and the same M1
context analyser as the live multi-symbol worker
(``multi_symbol_aw_v4.analyze_scale_free_m1_context``). No bridge, no worker, no
order path, no dotenv, and nothing is written next to the input tapes.

Usage
-----
  # 1) what the owner's tapes show today (no code change)
  PYTHONPATH=src python3 scripts/audit_entry_exit_latency.py \\
      --logs-dir ~/trade-mcp-live/logs --days 2026-12-02

  # 2) entry/exit variants on exactly the same tapes (strictly causal, defaults untouched)
  PYTHONPATH=src python3 scripts/audit_entry_exit_latency.py \\
      --logs-dir ~/trade-mcp-live/logs --variants

  # 3) A/B this working tree against a pinned pristine checkout (same tapes, subprocess)
  PYTHONPATH=src python3 scripts/audit_entry_exit_latency.py \\
      --logs-dir ~/trade-mcp-live/logs --pristine /tmp/trade-mcp-fe4407a

  # 4) only the sub-second Studio manual close (needs the request/result journals)
  PYTHONPATH=src python3 scripts/audit_entry_exit_latency.py \\
      --logs-dir ~/trade-mcp-live/logs --close-journal

  # 5) machine-readable artifact for a review commit
  PYTHONPATH=src python3 scripts/audit_entry_exit_latency.py \\
      --logs-dir ~/trade-mcp-live/logs --variants --json-out reports/research/entry-exit-latency.json

Exit 2 means invalid input or no usable quotes. Exit 0 means the report ran -- never
that a strategy is profitable.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# A pinned re-run of a pristine checkout must import THAT tree, not this one.
if not os.environ.get("TRADE_MCP_AUDIT_PIN_PATH"):
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT / "scripts"))  # also under python -I -S

from audit_multi_symbol_waves import load_deduplicated_symbol_segments  # noqa: E402

from trade_mcp.m5_candle_trend_engine import (  # noqa: E402
    M5CandleTrendEngine,
    build_m5_pullback_config,
    build_m5_supertrend_config,
)
from trade_mcp.multi_symbol_aw_v4 import (  # noqa: E402
    DEFAULT_ALPARI_SPECS,
    analyze_scale_free_m1_context,
)

MODELS = {"ema_pullback": build_m5_pullback_config, "supertrend_flip": build_m5_supertrend_config}
SIDE = {"buy": 1, "sell": -1}
GAP_SEC = 120.0


# --------------------------------------------------------------------------- #
# input discovery
# --------------------------------------------------------------------------- #
def resolve_symbol(stem: str) -> str:
    """Recorder names replace spaces with '_' (``SOXX ETF CFD_i`` -> ``SOXX_ETF_CFD_i``)."""
    if stem in DEFAULT_ALPARI_SPECS:
        return stem
    for name in DEFAULT_ALPARI_SPECS:
        if name.replace(" ", "_") == stem:
            return name
    return stem.replace("_", " ")


def the_day(name: str | date | None) -> date:
    if isinstance(name, date):
        return name
    if name in (None, ""):
        return date.today()
    if name == "today":
        return date.today()
    if name == "yesterday":
        return date.today() - timedelta(days=1)
    return datetime.strptime(name, "%Y-%m-%d").date()


def tick_path(logs: Path, symbol: str, day: date) -> Path:
    return logs / f"s1_ticks_{symbol.replace(' ', '_')}_{day:%Y%m%d}.jsonl"


def discover(logs: Path) -> dict[str, set[date]]:
    """Recorded (symbol, day) pairs, keyed by the name inside the FILE, not always by space."""
    out: dict[str, set[date]] = defaultdict(set)
    for f in logs.glob("s1_ticks_*.jsonl"):
        stem = f.name[len("s1_ticks_") : -len(".jsonl")]
        symbol, sep, raw = stem.rpartition("_")
        if not sep:
            continue
        try:
            out[resolve_symbol(symbol)].add(datetime.strptime(raw, "%Y%m%d").date())
        except ValueError:
            continue
    return out


# --------------------------------------------------------------------------- #
# sessions
# --------------------------------------------------------------------------- #
@dataclass(slots=True)
class Session:
    """One symbol-day of quotes plus the silent spans that reset the engine."""

    symbol: str
    day: date
    quotes: list[tuple[float, float, float, dict[str, Any]]]
    segments: int
    meta: dict[str, Any]
    silent: list[tuple[float, float]] = field(default_factory=list)

    @property
    def silent_total(self) -> float:
        return sum(b - a for a, b in self.silent)

    @property
    def longest_silence(self) -> float:
        return max((b - a for a, b in self.silent), default=0.0)


def attach_context(
    segs: list[list[tuple[float, float, float, dict[str, Any]]]],
) -> list[list[tuple[float, float, float, dict[str, Any]]]]:
    """Attach the deployed live M1 context to every tick (closed M1 bars only)."""
    ctx: dict[str, Any] = {
        "bias": 0,
        "label": "INSUFFICIENT_M1",
        "support": None,
        "resistance": None,
        "atr_m1": 0.0,
    }
    m1: list[list[float]] = []
    cur_min: int | None = None
    bo = bh = bl = bc = 0.0
    for seg in segs:
        for i, tup in enumerate(seg):
            ts, bid, ask = tup[0], tup[1], tup[2]
            mid = 0.5 * (bid + ask)
            m = int(ts // 60) * 60
            if cur_min is None:
                cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
            elif m != cur_min:
                m1.append([float(cur_min), bo, bh, bl, bc, 1.0])
                if len(m1) > 220:
                    m1 = m1[-220:]
                ctx = analyze_scale_free_m1_context(m1)
                cur_min, bo, bh, bl, bc = m, mid, mid, mid, mid
            else:
                bh, bl, bc = max(bh, mid), min(bl, mid), mid
            seg[i] = (ts, bid, ask, ctx)
    return segs


def load_session(logs: Path, symbol: str, day: date) -> Session | None:
    path = tick_path(logs, symbol, day)
    if not path.is_file():
        return None
    segs, meta = load_deduplicated_symbol_segments([path], gap_split_sec=GAP_SEC, freeze_split_sec=300.0)
    segs = attach_context(segs)
    quotes = [t for seg in segs for t in seg]
    if len(quotes) < 100:
        return None
    silent = [(a[0], b[0]) for a, b in zip(quotes, quotes[1:], strict=False) if b[0] - a[0] > GAP_SEC]
    return Session(symbol=symbol, day=day, quotes=quotes, segments=len(segs), meta=meta, silent=silent)


# --------------------------------------------------------------------------- #
# engine + replay
# --------------------------------------------------------------------------- #
def build_engine(
    symbol: str,
    mid_px: float,
    *,
    model: str = "ema_pullback",
    risk_mult: float = 1.0,
    overrides: dict[str, Any] | None = None,
    capital: float = 1000.0,
    session_hours_only: bool = False,
) -> M5CandleTrendEngine:
    """Mirror the live worker: native prices, symbol USD unit, gold safety caps.

    ``session_hours_only`` is False by default because the Studio starts the
    multi-symbol worker WITHOUT ``--session-hours-only``: the deployed engine takes
    24h entries guarded by the HTF/freeze rules. Restricting it to each exchange's
    own hours here would replay a different engine than the one being complained
    about, which is exactly how an earlier run under-counted the real trades.
    """
    is_gold = symbol.upper().startswith("XAUUSD")
    spec = DEFAULT_ALPARI_SPECS.get(symbol)
    hours = (spec.active_hours_srv if spec is not None else None) if session_hours_only else None
    if is_gold:
        kw: dict[str, Any] = dict(
            symbol=symbol, usd_per_price_unit=100.0, volume_min=0.01, volume_step=0.01,
            digits=2, risk_multiplier=risk_mult, active_server_hours=hours,
        )
    elif spec is not None:
        kw = dict(
            symbol=symbol,
            usd_per_price_unit=spec.usd_per_price_unit(mid_px),
            volume_min=float(spec.volume_min),
            volume_step=float(spec.volume_step),
            digits=int(spec.digits),
            risk_multiplier=risk_mult,
            active_server_hours=hours,
        )
    else:
        kw = dict(
            symbol=symbol, usd_per_price_unit=1.0, volume_min=0.01, volume_step=0.01,
            digits=2, risk_multiplier=risk_mult, active_server_hours=hours,
        )
    eng = M5CandleTrendEngine(cfg=MODELS[model](**kw), initial_capital_usd=float(capital))
    for key, value in (overrides or {}).items():
        setattr(eng.cfg, key, value)
    return eng


@dataclass
class Trade:
    side: str
    opened: float
    closed: float
    entry: float
    exit: float
    lot: float
    pnl: float
    reason: str
    stop_at_entry: float
    entry_into_bar: float
    exit_into_bar: float
    hold_s: float
    mfe_usd: float = 0.0
    mae_usd: float = 0.0
    peak_at_s: float = 0.0
    bars_from_peak: int = 0

    @property
    def stop_dist(self) -> float:
        return abs(self.entry - self.stop_at_entry)

    @property
    def giveback(self) -> float:
        return round(max(0.0, self.mfe_usd - self.pnl), 4)


def replay(
    session: Session,
    *,
    model: str = "ema_pullback",
    risk_mult: float = 1.0,
    overrides: dict[str, Any] | None = None,
    reset_on_gap: bool = True,
) -> tuple[list[Trade], dict[str, Any]]:
    """Run the real engine over one session.

    ``reset_on_gap`` reproduces the deployed replay/live behaviour: each >120s gap
    starts a new segment and the engine buffers are reset (candle + indicator
    warm-up restarts). ``False`` measures "keep the candles through the silence".
    """
    quotes = session.quotes
    mid_px = 0.5 * (quotes[len(quotes) // 2][1] + quotes[len(quotes) // 2][2])
    eng = build_engine(session.symbol, mid_px, model=model, risk_mult=risk_mult, overrides=overrides)
    warm_need = max(eng.cfg.ema_slow, eng.cfg.atr_len + 2)

    groups: list[list[tuple[float, float, float, dict[str, Any]]]]
    if reset_on_gap:
        groups = [[quotes[0]]]
        for prev, nxt in zip(quotes, quotes[1:], strict=False):
            if nxt[0] - prev[0] > GAP_SEC:
                groups.append([])
            groups[-1].append(nxt)
    else:
        groups = [quotes]

    trades: list[Trade] = []
    live: dict[str, Any] | None = None
    warm_blocked = 0.0
    warm_quotes = 0
    resets = 0
    reset_at: float | None = None
    for gi, group in enumerate(groups):
        if gi > 0:
            eng.reset_buffers()
            resets += 1
            reset_at = group[0][0]
        for ts, bid, ask, ctx in group:
            had = eng.basket
            events = eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=ctx)
            # How long does the engine stay unable to signal after the hole?
            # Without a re-seed it must rebuild warm_need closed M5 bars from fresh
            # ticks only.
            if reset_at is not None and len(eng._bars) >= warm_need:
                warm_blocked += ts - reset_at
                warm_quotes += 1
                reset_at = None
            b = eng.basket
            if had is None and b is not None:
                live = {
                    "side": str(b["side"]),
                    "entry": float(b["avg_entry"]),
                    "lot": float(b["total_volume"]),
                    "stop": float(b["stop"]),
                    "mfe": 0.0,
                    "mae": 0.0,
                    "peak_at": float(ts),
                }
            elif live is not None and b is not None:
                sgn = SIDE[live["side"]]
                unit = float(live["lot"]) * float(eng.cfg.usd_per_price_unit)
                now = sgn * ((bid if sgn == 1 else ask) - float(live["entry"])) * unit
                if now > live["mfe"]:
                    live["mfe"], live["peak_at"] = now, float(ts)
                if now < live["mae"]:
                    live["mae"] = now
            for ev in events:
                if ev.get("type") != "CLOSE_ALL" or not isinstance(ev.get("wave"), dict):
                    continue
                w = ev["wave"]
                rt = live or {"mfe": 0.0, "mae": 0.0, "peak_at": 0.0, "stop": float(w["avg_entry"])}
                opened, closed = float(w["opened_at"]), float(w["closed_at"])
                trades.append(
                    Trade(
                        side=str(w["side"]),
                        opened=opened,
                        closed=closed,
                        entry=float(w["avg_entry"]),
                        exit=float(w["exit_price"]),
                        lot=float(w["total_volume"]),
                        pnl=float(w["net_pnl_usd"]),
                        reason=str(w["exit_reason"]),
                        stop_at_entry=float(rt["stop"]),
                        entry_into_bar=round((opened % 300.0) / 300.0, 3),
                        exit_into_bar=round((closed % 300.0) / 300.0, 3),
                        hold_s=round(closed - opened, 1),
                        mfe_usd=round(float(rt["mfe"]), 2),
                        mae_usd=round(float(rt["mae"]), 2),
                        peak_at_s=round(float(rt["peak_at"]) - opened, 1) if rt["peak_at"] else 0.0,
                        bars_from_peak=max(0, int((closed - float(rt["peak_at"])) // 300.0)) if rt["peak_at"] else 0,
                    )
                )
                live = None
    if reset_at is not None and groups and groups[-1]:
        # never rewarmed before the tape ended: it was blocked for the rest of the session
        warm_blocked += groups[-1][-1][0] - reset_at
    stats = {
        "resets": resets,
        "warm_need_bars": warm_need,
        "warm_blocked_min": round(warm_blocked / 60.0, 1),
        "rewarm_quotes": warm_quotes,
        "reseed_events": int(getattr(eng, "_reseed_events", 0) or 0),
        "reseed_bars": int(getattr(eng, "_reseed_bars", 0) or 0),
        "segments": len(groups),
    }
    return trades, stats


# --------------------------------------------------------------------------- #
# metrics
# --------------------------------------------------------------------------- #
def money(x: float) -> str:
    return f"{x:+.2f}"


def summarize(trades: list[Trade]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0, "net": 0.0, "wr": 0.0, "pf": None, "hold_s_med": 0.0, "reasons": {}}
    wins = [t for t in trades if t.pnl > 0]
    gl = -sum(t.pnl for t in trades if t.pnl < 0)
    gw = sum(t.pnl for t in wins)
    return {
        "trades": len(trades),
        "net": round(sum(t.pnl for t in trades), 2),
        "wr": round(100.0 * len(wins) / len(trades), 1),
        "pf": round(gw / gl, 2) if gl > 0 else None,
        "hold_s_med": round(median(t.hold_s for t in trades), 1),
        "reasons": dict(Counter(t.reason for t in trades).most_common()),
    }


def lateness(trades: list[Trade]) -> dict[str, Any]:
    if not trades:
        return {}
    green_then_loss = [t for t in trades if t.mfe_usd >= 0.30 and t.pnl <= 0]
    return {
        "green_then_loss_n": len(green_then_loss),
        "green_then_loss_usd": round(sum(t.pnl for t in green_then_loss), 2),
        "giveback_usd": round(sum(t.giveback for t in trades), 2),
        "peak_mfe_usd": round(sum(max(0.0, t.mfe_usd) for t in trades), 2),
        # A closed trade can never realise more than its own in-trade peak, so one
        # loss bigger than the whole measured MFE must not turn the ratio into a
        # meaningless -1.7e9%. Clamp per trade and say so in the report.
        "kept_pct_of_peak": round(
            100.0 * sum(min(t.pnl, max(0.0, t.mfe_usd)) for t in trades)
            / max(1e-9, sum(max(0.0, t.mfe_usd) for t in trades)),
            1,
        ),
        "median_bars_peak_to_exit": round(median(t.bars_from_peak for t in trades), 1),
        "exits_inside_first_half_of_bar": round(
            100.0 * sum(1 for t in trades if t.exit_into_bar < 0.5) / len(trades), 1
        ),
        "entries_inside_first_half_of_bar": round(
            100.0 * sum(1 for t in trades if t.entry_into_bar < 0.5) / len(trades), 1
        ),
    }


def reentry_lost(trades: list[Trade], cooldown: float) -> int:
    """Closes followed by ANOTHER close on the same symbol within the cooldown window.

    If the engine could re-enter at all, only the fixed cooldown can pace it; a close
    that lands inside the window of the previous close therefore proves the cooldown
    was hit (or that no set-up appeared, which is the honest ambiguity).
    """
    n = 0
    for a, b in zip(trades, trades[1:], strict=False):
        if b.opened - a.closed < cooldown:
            n += 1
    return n


# --------------------------------------------------------------------------- #
# REAL trade ledgers (ground truth: what the live engine actually did)
# --------------------------------------------------------------------------- #
LEDGER_OPEN = ("opened_utc", "opened_at", "open_time", "open_at", "entry_time", "entry_ts", "created_utc")
LEDGER_CLOSE = ("closed_utc", "closed_at", "close_time", "exit_time", "exit_ts")
LEDGER_ENTRY = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
LEDGER_EXIT = ("exit_price", "close_price", "price_close", "exit")
LEDGER_PNL = ("net_pnl_usd", "pnl_usd", "profit_usd", "pnl", "profit")
LEDGER_SIDE = ("side", "type", "action")
# `stop_at_entry` first: `stop_final` is the trailing stop at the moment of the exit,
# so using it would make every trail exit look like a perfect stop-out.
LEDGER_STOP = ("stop_at_entry", "initial_stop", "stop", "sl", "stop_price", "sl_price")
LEDGER_PEAK = ("peak_favorable", "best_px", "peak_price", "mfe_price", "max_price", "peak")
LEDGER_ATR = ("atr_at_entry", "atr_entry", "atr")
# Distance (not price) of the ORIGINAL stop from the fill. The champions engine has
# always journalled this, so the stop anatomy works on historical rows for that file
# even though `stop_at_entry` only exists on newer ones.
LEDGER_STOP_DIST = ("initial_stop_dist_price", "stop_dist_price", "sl_dist")
LEDGER_SPREAD = ("entry_spread_price", "spread_price", "spread")
LEDGER_QTY = ("total_volume", "volume", "lots", "qty")
# NOTE: ``reason`` must stay LAST. In the shipped journals ``reason`` is the
# dispatch label (e.g. a CALM leg routed to a strategy close) while ``exit_reason``
# is the real exit. Reading ``reason`` first silently renamed thousands of rows.
LEDGER_REASON = ("exit_reason", "close_reason", "reason")


def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def _epoch(value: Any) -> float:
    """Accept ISO-8601 (with Z) or an epoch number; 0.0 when it cannot be parsed."""
    if value is None:
        return 0.0
    try:
        f = float(value)
        return f if f > 1e9 else 0.0
    except (TypeError, ValueError):
        pass
    s = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _journal_files(logs: Path, explicit: list[Path] | None) -> list[Path]:
    if explicit:
        return [f for f in explicit if f.is_file()]
    return sorted(p for p in logs.glob("*trades*.jsonl") if p.is_file()) + sorted(
        p for p in logs.glob("*journal*.jsonl") if p.is_file()
    )


def read_ledger_rows(files: list[Path]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    rows: list[dict[str, Any]] = []
    skipped: dict[str, int] = Counter()
    for f in files:
        with f.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    skipped["torn_or_partial_line"] += 1
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    skipped["unparsable_line"] += 1
                    continue
                if not isinstance(row, dict):
                    skipped["not_an_object"] += 1
                    continue
                side = str(_pick(row, LEDGER_SIDE) or "?").lower()
                opened = _epoch(_pick(row, LEDGER_OPEN))
                closed = _epoch(_pick(row, LEDGER_CLOSE))
                if opened <= 0.0 or closed <= 0.0:
                    skipped["no_open_or_close_timestamp"] += 1
                    continue
                rows.append(
                    {
                        "origin": "journal",
                        "symbol": str(row.get("symbol") or row.get("sym") or UNKNOWN_SYMBOL),
                        "no_symbol": not bool(row.get("symbol") or row.get("sym")),
                        "engine": str(row.get("engine") or row.get("model") or "?"),
                        "side": side,
                        "opened": opened,
                        "closed": closed,
                        "entry": _num(_pick(row, LEDGER_ENTRY)),
                        "exit": _num(_pick(row, LEDGER_EXIT)),
                        "pnl": _num(_pick(row, LEDGER_PNL)),
                        "reason": str(_pick(row, LEDGER_REASON) or "?"),
                        "stop": _num(_pick(row, LEDGER_STOP)),
                        "peak": _mfe(row, side, _num(_pick(row, LEDGER_ENTRY))),
                        "atr": _num(_pick(row, LEDGER_ATR)),
                        "stop_dist": _num(_pick(row, LEDGER_STOP_DIST)),
                        "spread": _num(_pick(row, LEDGER_SPREAD)),
                        "qty": _num(_pick(row, LEDGER_QTY)),
                        "keys": sorted(row.keys()),
                        "clock_skew": (closed - opened) < -CLOCK_SKEW_TOLERANCE_SEC,
                        "file": f.name,
                    }
                )
    return rows, dict(skipped)


def max_plausible_hold_h() -> float:
    """Longest hold a paper basket can survive: max_hold_bars x M5, plus a weekend gap."""
    return 72.0


def ledger_verify(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Independent per-record recount, so a disagreement can be localised immediately."""
    per_file: dict[str, dict[str, Any]] = {}
    per_reason: dict[str, dict[str, Any]] = {}
    for r in rows:
        f = per_file.setdefault(r["file"], {"rows": 0, "net": 0.0})
        f["rows"] += 1
        f["net"] = round(f["net"] + r["pnl"], 2)
        g = per_reason.setdefault(f"{r['file']}::{r['reason']}", {"rows": 0, "net": 0.0})
        g["rows"] += 1
        g["net"] = round(g["net"] + r["pnl"], 2)
    return {"per_file": per_file, "per_reason": per_reason}


def ledger_report(rows: list[dict[str, Any]], *, cooldown: float = 180.0) -> dict[str, Any]:
    """Outcome by exit reason, by symbol and by hour: the engine's actual record.

    Unlike the tape replay this needs no assumptions about the feed, so it is the
    honest place to ask "does the exit rule lose money, or is the entry the problem".
    """
    if not rows:
        return {"trades": 0, "cooldown": cooldown}
    rows = sorted(rows, key=lambda r: r["opened"])
    by_reason: dict[str, dict[str, Any]] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    by_hour: dict[int, dict[str, Any]] = {}

    def bump(bucket: dict[Any, dict[str, Any]], key: Any, pnl: float, hold: float) -> None:
        b = bucket.setdefault(key, {"trades": 0, "net": 0.0, "wins": 0, "losses": 0, "holds": [], "size": 0.0})
        b["trades"] += 1
        b["net"] = round(b["net"] + pnl, 2)
        b["wins"] += 1 if pnl > 0 else 0
        b["losses"] += 1 if pnl < 0 else 0
        b["holds"].append(hold)
        b["size"] = round(b.get("size", 0.0) + abs(pnl), 2)

    for r in rows:
        hold = max(0.0, r["closed"] - r["opened"])
        bump(by_reason, r["reason"], r["pnl"], hold)
        bump(by_symbol, r["symbol"], r["pnl"], hold)
        bump(by_hour, datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour, r["pnl"], hold)

    def finish(bucket: dict[Any, dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for key, b in bucket.items():
            b = dict(b)
            b["key"] = key
            b["wr"] = round(100.0 * b["wins"] / b["trades"], 1)
            hs = sorted(b.pop("holds"))
            b["hold_min_med"] = round(hs[len(hs) // 2] / 60.0, 1) if hs else 0.0
            out.append(b)
        return sorted(out, key=lambda x: x["net"])

    nets = [r["pnl"] for r in rows]
    wins = [n for n in nets if n > 0]
    gl = -sum(n for n in nets if n < 0)
    holds = sorted(
        max(0.0, r["closed"] - r["opened"]) for r in rows if not r.get("clock_skew")
    )
    lost = 0
    by_symbol_rows: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_symbol_rows.setdefault(r["symbol"], []).append(r)
    for seq in by_symbol_rows.values():
        seq.sort(key=lambda r: r["opened"])
        lost += sum(1 for a, b in zip(seq, seq[1:], strict=False) if b["opened"] - a["closed"] < cooldown)
    # A "trade" that claims to have been open longer than a paper engine can hold a
    # basket (max_hold_bars=36 x M5 = 3h, plus a weekend gap) is a re-imported broker
    # reading, not a trade. Report it separately instead of letting it dominate.
    max_hold_s = max_plausible_hold_h() * 3600.0
    long_rows = [r for r in rows if (r["closed"] - r["opened"]) > max_hold_s]
    dup_key: Counter = Counter((r["symbol"], round(r["closed"]), round(r["pnl"], 2)) for r in rows)
    dup_rows = [r for r in rows if dup_key[(r["symbol"], round(r["closed"]), round(r["pnl"], 2))] > 1]
    clean = [r for r in rows if r not in long_rows and r not in dup_rows]
    skewed = [r for r in rows if r.get("clock_skew")]
    clean_nets = [r["pnl"] for r in clean]
    total_nets = [r["pnl"] for r in rows]
    notes: list[str] = []
    if len(rows) >= 70 and any(
        key in ("hard_sl", "hard_stop_loss") and b["trades"] / len(rows) > 0.30
        for key, b in by_reason.items()
    ) and lost / max(1, len(rows)) > 0.6:
        notes.append(
            "one exit reason owns >30% of the trades AND most re-entries land inside the cooldown: "
            "the same broker stop is probably being imported once per restart (reconcile-on-startup), "
            "so these rows over-count. Treat the exit-reason split as INFLATED until de-duplicated."
        )
    if long_rows or dup_rows:
        notes.append(
            f"{len(long_rows)} row(s) claim a hold longer than {max_plausible_hold_h():.0f}h and "
            f"{len(dup_rows)} row(s) repeat the same symbol+close time+P&L; they are priced OUT of "
            "`clean_*` below. Check whether a broker reconciliation re-journals closed positions."
        )
    return {
        "notes": notes,
        "max_plausible_hold_h": max_plausible_hold_h(),
        "suspicious_long_rows": len(long_rows),
        "duplicate_rows": len(dup_rows),
        "net_all_rows": round(sum(total_nets), 2),
        "net_clean_rows": round(sum(clean_nets), 2),
        "trades_clean": len(clean),
        "trades": len(rows),
        "net": round(sum(nets), 2),
        "wr": round(100.0 * len(wins) / len(rows), 1),
        "pf": round(sum(wins) / gl, 2) if gl > 0 else None,
        "hold_min_med": round(holds[len(holds) // 2] / 60.0, 1) if holds else 0.0,
        "clock_skew_rows": len(skewed),
        "clock_skew_examples": [
            {
                "symbol": r["symbol"],
                "file": r["file"],
                "closed_utc": datetime.fromtimestamp(r["closed"], tz=timezone.utc).strftime("%m-%d %H:%M"),
                "hold_min": round((r["closed"] - r["opened"]) / 60.0, 1),
            }
            for r in sorted(skewed, key=lambda r: r["closed"] - r["opened"])[:5]
        ],
        "cooldown": cooldown,
        "reentry_inside_cooldown": lost,
        "by_reason": finish(by_reason),
        "by_symbol": finish(by_symbol),
        "by_hour": finish(by_hour),
    }


# --------------------------------------------------------------------------- #
# HYPOTHESIS TESTS on the real trades (no replay: filter, then re-sum)
# --------------------------------------------------------------------------- #
def _mfe(row: dict[str, Any], side: str, entry: float) -> float:
    """Largest favourable excursion in price units, whichever way the journal stored it.

    `peak_favorable` is already an excursion; `best_px` is an absolute price, so it has
    to be signed against the entry. Getting this wrong makes every trade look as if it
    never went green, which is exactly the question the audit is here to answer.
    """
    if row.get("peak_favorable") is not None:
        return _num(row["peak_favorable"])
    best = _num(_pick(row, LEDGER_PEAK))
    if best <= 0.0 or entry <= 0.0:
        return 0.0
    # 0.5 x entry is a safe split: no intraday instrument's MFE reaches half its price
    if best > 0.5 * entry:
        return (best - entry) if side != "sell" else (entry - best)
    return best


def stop_anatomy(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the stop really was, relative to the entry that was really filled.

    For every stopped-out trade with a recorded `stop` this answers:
      * did the exit happen AT the stop (R ~= 1) or BEYOND it (R > 1: slippage / gap),
      * was the risk smaller than 1 ATR (R small in ATR terms => noise stop),
      * how much of the in-trade peak was handed back before the stop.
    """
    stopped = [r for r in rows if r["reason"] in STOP_REASONS]
    for r in stopped:
        if r.get("stop", 0.0) <= 0 and r.get("stop_dist", 0.0) > 0 and r["entry"] > 0:
            sgn0 = 1.0 if r["side"] == "buy" else -1.0
            r["stop"] = r["entry"] - sgn0 * r["stop_dist"]
    have_stop = [r for r in stopped if r["entry"] > 0 and r.get("stop", 0.0) > 0]
    rs: list[float] = []
    beyond = 0
    short = 0
    for r in have_stop:
        sgn = 1.0 if r["side"] == "buy" else -1.0
        risk = abs(r["entry"] - r["stop"])
        if risk <= 0:
            continue
        move = sgn * (r["exit"] - r["entry"])
        rr = -move / risk
        rs.append(rr)
        if rr > 1.05:
            beyond += 1
        if rr < 0.95:
            short += 1
    # Stop distance expressed in ATR units: below 1.0 ATR a stop is inside the bar's
    # ordinary range, which is where the "stopped out in 30 seconds" cohort comes from.
    # Only newer journals carry `atr_at_entry`, so this degrades to "n/a" on old files.
    in_atr: list[float] = []
    atr_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in have_stop:
        if r.get("atr", 0.0) <= 0:
            continue
        units = abs(r["entry"] - r["stop"]) / r["atr"]
        in_atr.append(units)
        key = (
            "<0.75 ATR (inside noise)"
            if units < 0.75
            else "0.75-1.00 ATR"
            if units < 1.0
            else "1.00-1.60 ATR"
            if units < 1.6
            else ">=1.60 ATR"
        )
        atr_buckets[key].append(r)

    spread_mult: list[float] = []
    for r in have_stop:
        if r.get("spread", 0.0) <= 0:
            continue
        spread_mult.append(abs(r["entry"] - r["stop"]) / r["spread"])

    give_back: list[float] = []
    for r in have_stop:
        mfe = float(r.get("peak") or 0.0)
        if mfe <= 0.0:
            continue
        sgn = 1.0 if r["side"] == "buy" else -1.0
        give_back.append(100.0 * (mfe - sgn * (r["exit"] - r["entry"])) / mfe)
    return {
        "stop_rows": len(stopped),
        "stop_rows_with_price": len(have_stop),
        "r_median": round(median(rs), 2) if rs else None,
        "r_p10": round(sorted(rs)[len(rs) // 10], 2) if rs else None,
        "r_p90": round(sorted(rs)[min(len(rs) - 1, 9 * len(rs) // 10)], 2) if rs else None,
        "exited_beyond_stop": beyond,
        "exited_before_stop": short,
        "peak_rows": len(give_back),
        "giveback_pct_median": round(median(give_back), 1) if give_back else None,
        "atr_rows": len(in_atr),
        "stop_atr_median": round(median(in_atr), 2) if in_atr else None,
        "atr_buckets": {k: _bucket(v) for k, v in atr_buckets.items()},
        "spread_mult_median": round(median(spread_mult), 1) if spread_mult else None,
        "spread_mult_rows": len(spread_mult),
    }


def fill_quality(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Did the fill land where the engine thought it did?

    Both engines take a market order but P&L is computed from `avg_entry`, so a wide
    spread at entry is a loss that appears on the first tick. When the engine also
    journals its own idea of the spread (`entry_spread_price`), the two are comparable:

      drag_prices = |avg_entry - leg1_entry|      (fill error, in price units)

    A cluster of stop-outs at a few dollars of loss is the signature of the stop being
    only a couple of spreads away, not of the market being wrong.
    """
    drag: list[float] = []
    per_file: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        ref = r.get("leg1_entry") or 0.0
        if ref <= 0.0 or r["entry"] <= 0.0:
            continue
        d = abs(r["entry"] - ref)
        if d <= 0.0:
            continue
        drag.append(d)
        per_file[r["file"]].append(d)
    stop_losers = [
        -r["pnl"]
        for r in rows
        if r["reason"] in STOP_REASONS and r["pnl"] < 0
    ]
    return {
        "rows_with_two_entries": len(drag),
        "fill_drag_median": round(median(drag), 4) if drag else None,
        "fill_drag_p90": round(sorted(drag)[min(len(drag) - 1, 9 * len(drag) // 10)], 4) if drag else None,
        "fill_drag_per_file": {
            k: {"rows": len(v), "median": round(median(v), 4)} for k, v in sorted(per_file.items())
        },
        "stop_loss_median_usd": round(median(stop_losers), 2) if stop_losers else None,
    }


def instant_stop_anatomy(rows: list[dict[str, Any]], window: float | None = None) -> dict[str, Any]:
    """Are the "stopped out in seconds" trades stopped, or filled badly?

    A stop placed at `sl_dist` can only lose `sl_dist` (R=1). When those trades lose
    2-3x the symbol's own typical stop loss, the size on them was larger - i.e. the loss
    is a position-size effect on the fastest trades, not a bad stop level. That is a
    completely different remedy (size, not stop), so the two are separated here instead
    of being lumped into one "instant stop" number.
    """
    if window is None:
        window = INSTANT_STOP_SEC
    stop_median: dict[str, float] = {}
    for sym in {r["symbol"] for r in rows}:
        losses = sorted(-r["pnl"] for r in rows if r["symbol"] == sym and r["reason"] in STOP_REASONS and r["pnl"] < 0)
        if losses:
            stop_median[sym] = median(losses)
    fast = [
        r
        for r in rows
        if r["reason"] in STOP_REASONS
        and not r.get("clock_skew")
        and 0 <= r["closed"] - r["opened"] <= window
    ]
    ratios: list[float] = []
    sizes_fast: list[float] = []
    sizes_other: list[float] = []
    for r in fast:
        med = stop_median.get(r["symbol"], 0.0)
        if med > 0 and r["pnl"] < 0:
            ratios.append(-r["pnl"] / med)
        if r.get("qty", 0.0) > 0:
            sizes_fast.append(r["qty"])
    fast_ids = {id(r) for r in fast}
    for r in rows:
        if id(r) in fast_ids or r["reason"] not in STOP_REASONS:
            continue
        if r.get("qty", 0.0) > 0:
            sizes_other.append(r["qty"])
    return {
        "fast_trades": len(fast),
        "fast_net": round(sum(r["pnl"] for r in fast), 2),
        "x_normal_stop_median": round(median(ratios), 2) if ratios else None,
        "x_normal_stop_rows": len(ratios),
        "size_fast_median": round(median(sizes_fast), 3) if sizes_fast else None,
        "size_slow_stop_median": round(median(sizes_other), 3) if sizes_other else None,
        "size_rows": len(sizes_fast) + len(sizes_other),
    }


def worst_trades(rows: list[dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
    """The individual trades that cost the most, with enough context to explain them.

    An average loss far above the symbol's median stop cannot be a stop: the stop was
    placed there and honoured (R~1). It is either a gap through the stop or a position
    whose size is out of line, and both look identical in an aggregate table.
    """
    stop_median_by_symbol: dict[str, float] = {}
    for sym in {r["symbol"] for r in rows}:
        losses = sorted(-r["pnl"] for r in rows if r["symbol"] == sym and r["reason"] in STOP_REASONS and r["pnl"] < 0)
        if losses:
            stop_median_by_symbol[sym] = median(losses)
    out: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda r: r["pnl"])[:limit]:
        med = stop_median_by_symbol.get(r["symbol"], 0.0)
        mult = round(-r["pnl"] / med, 2) if med > 0 and r["pnl"] < 0 else None
        hold_min = (r["closed"] - r["opened"]) / 60.0
        if r.get("clock_skew"):
            verdict = "clock skew"
        elif hold_min >= 60.0:
            verdict = "held too long"
        elif mult is not None and mult >= 1.8:
            verdict = "gap / oversize"
        else:
            verdict = "normal stop"
        out.append(
            {
                "verdict": verdict,
                "symbol": r["symbol"],
                "utc": datetime.fromtimestamp(r["closed"], tz=timezone.utc).strftime("%m-%d %H:%M"),
                "hold_min": round((r["closed"] - r["opened"]) / 60.0, 1),
                "net": round(r["pnl"], 2),
                "reason": r["reason"],
                "stop_median_for_symbol": round(med, 2) if med else None,
                "x_normal_stop": mult,
                "gap_or_size_suspect": verdict == "gap / oversize",
            }
        )
    return out


def key_census(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Which journal keys actually exist, so nothing is guessed by name again."""
    per_file: dict[str, Counter] = {}
    for r in rows:
        per_file.setdefault(r["file"], Counter()).update(r.get("keys") or [])
    return {f: dict(c.most_common()) for f, c in per_file.items()}


def _group(rows: list[dict[str, Any]], key) -> dict[Any, list[dict[str, Any]]]:
    out: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        out[key(r)].append(r)
    return out


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _bucket(rows: list[dict[str, Any]]) -> dict[str, Any]:
    nets = [r["pnl"] for r in rows]
    wins = [n for n in nets if n > 0]
    gl = -sum(n for n in nets if n < 0)
    return {
        "trades": len(rows),
        "net": round(sum(nets), 2),
        "wr": round(100.0 * len(wins) / len(rows), 1) if rows else 0.0,
        "pf": round(sum(wins) / gl, 2) if gl > 0 else None,
    }


# Journals written before the symbol was added to the close record have no `symbol`.
# Tagging them `?` made a phantom symbol rank 3rd among the worst symbols, so they are
# now excluded from the per-symbol ranking (and reported separately) instead.
UNKNOWN_SYMBOL = "?<no symbol in journal>"
STOP_REASONS = frozenset({"hard_sl", "hard_stop_loss", "stop_loss", "broker_sl_hit"})
INSTANT_STOP_SEC = 180.0
# A close stamped BEFORE its open is not a fast trade: it is two clocks in one record.
# Broker server time (UTC+2/+3) leaking into `opened_at` is the usual cause, and those
# rows otherwise land in every "fast exit" bucket and poison the hold medians.
CLOCK_SKEW_TOLERANCE_SEC = 60.0


def _after_stop_reentry(rows: list[dict[str, Any]], window: float = 300.0) -> dict[str, Any]:
    """Did the trade open right after a stop on the SAME symbol lose again?

    This is the "cooldown" question answered from the record instead of the config:
    a 180s cooldown that the engine resets on the next bar is not a cooldown at all.
    """
    last: dict[str, dict[str, Any]] = {}
    tagged: list[dict[str, Any]] = []
    clean: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda r: r["opened"]):
        prev = last.get(r["symbol"])
        if (
            prev is not None
            and prev["reason"] in STOP_REASONS
            and 0.0 <= r["opened"] - prev["closed"] <= window
        ):
            tagged.append(r)
        else:
            clean.append(r)
        last[r["symbol"]] = r
    return {
        "window_sec": window,
        "after_stop": _bucket(tagged),
        "other": _bucket(clean),
    }


def _worst_cells(rows: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    cells: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["symbol"] == UNKNOWN_SYMBOL:
            continue
        cells[(r["symbol"], datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour)].append(r)
    out = [
        {"symbol": sym, "hour_utc": hr, **_bucket(rs)}
        for (sym, hr), rs in cells.items()
        if len(rs) >= 3
    ]
    return sorted(out, key=lambda c: c["net"])[:limit]


def hypothesis_tests(
    rows: list[dict[str, Any]],
    *,
    bad_symbols: tuple[str, ...] = (),
    drop_hours_utc: tuple[int, ...] = (),
    min_trades: int = 8,
) -> dict[str, Any]:
    """Every cheap, structurally-justified variant measured on the SAME real trades.

    A filter here is not a strategy change: it answers only "what would these extra
    trades have added?" so the owner can decide with their own record.
    """
    if not rows:
        return {"base": {"trades": 0}}
    base = _bucket(rows)

    def keep(pred) -> dict[str, Any]:
        return _bucket([r for r in rows if pred(r)])

    hour = {r["reason"]: r for r in ()}  # placeholder, keeps the linter honest
    del hour
    hours = tuple(sorted({datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour for r in rows}))
    by_hour = {h: keep(lambda r, h=h: datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour == h) for h in hours}
    by_symbol = {
        sym: keep(lambda r, sym=sym: r["symbol"] == sym)
        for sym in {r["symbol"] for r in rows}
        if sym != UNKNOWN_SYMBOL
    }
    unknown = [r for r in rows if r["symbol"] == UNKNOWN_SYMBOL]
    unknown_bucket = _bucket(unknown)
    by_reason = {rs: keep(lambda r, rs=rs: r["reason"] == rs) for rs in {r["reason"] for r in rows}}

    # 1) drop the named losing symbols
    sym_drop = keep(lambda r: r["symbol"] not in set(bad_symbols)) if bad_symbols else dict(base, dropped=0)
    sym_drop["dropped"] = base["trades"] - sym_drop["trades"]

    # 2) drop thin-hours windows
    hour_drop = (
        keep(lambda r: datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in set(drop_hours_utc))
        if drop_hours_utc
        else dict(base, dropped=0)
    )
    hour_drop["dropped"] = base["trades"] - hour_drop["trades"]

    # 3) both
    both = keep(
        lambda r: r["symbol"] not in set(bad_symbols)
        and datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in set(drop_hours_utc)
    )
    both["dropped"] = base["trades"] - both["trades"]

    # 4) counterfactual: every stop hit is cut at 1/3 of its loss
    stops = {"hard_sl", "hard_stop_loss", "stop_loss", "broker_sl_hit"}
    stop_rows = [r for r in rows if r["reason"] in stops]
    cut = dict(base)
    cut["net"] = round(base["net"] - (2.0 / 3.0) * sum(r["pnl"] for r in stop_rows), 2)
    cut["assumption"] = "every stop loss is 1/3 of its recorded size (give-back exit armed earlier)"
    cut["stop_trades"] = len(stop_rows)
    cut["stop_net"] = round(sum(r["pnl"] for r in stop_rows), 2)

    # 5) what the winners are worth per exit rule: keep only the profitable rules
    winners = {k: v for k, v in by_reason.items() if v["net"] > 0}
    keep_winners = _bucket([r for r in rows if r["reason"] in winners])

    # 7) the instant-stop cohort: entered and stopped out almost immediately
    instant = [
        r
        for r in rows
        if r["reason"] in STOP_REASONS
        and not r.get("clock_skew")
        and r["closed"] - r["opened"] <= INSTANT_STOP_SEC
    ]
    instant_ids = {id(r) for r in instant}
    no_instant = _bucket([r for r in rows if id(r) not in instant_ids])
    no_instant["dropped"] = base["trades"] - no_instant["trades"]
    instant_symbols = Counter(r["symbol"] for r in instant).most_common(6)

    # 7b) stops that exited BEFORE the recorded stop price: pure fill/spread cost
    short_exit = [
        r
        for r in rows
        if r["reason"] in STOP_REASONS and r["entry"] > 0 and r.get("stop", 0.0) > 0
        and (1.0 if r["side"] == "buy" else -1.0) * (r["exit"] - r["entry"])
        > -(abs(r["entry"] - r["stop"]))
    ]

    # 8) all stops at breakeven: an arithmetic ceiling, not a forecast
    stops_all = [r for r in rows if r["reason"] in STOP_REASONS]
    breakeven = dict(base)
    breakeven["net"] = round(base["net"] - sum(r["pnl"] for r in stops_all), 2)

    # 9) concentration by day: one bad day or every day?
    by_day = {d: _bucket(rs) for d, rs in _group(rows, lambda r: _day(r["closed"])).items()}
    days_sorted = sorted(by_day.items(), key=lambda kv: kv[1]["net"])

    worst_symbols = sorted(by_symbol.items(), key=lambda kv: kv[1]["net"])[:6]
    return {
        "base": base,
        "drop_bad_symbols": sym_drop,
        "drop_thin_hours": hour_drop,
        "drop_both": both,
        "stops_cut_to_one_third": cut,
        "keep_only_profitable_exit_rules": keep_winners,
        "worst_symbols": [{"symbol": k, **v} for k, v in worst_symbols],
        "unknown_symbol_rows": unknown_bucket,
        "unknown_symbol_engines": Counter(r["engine"] for r in unknown).most_common(8),
        "worst_hours": sorted(by_hour.items(), key=lambda kv: kv[1]["net"])[:6],
        "by_hour": by_hour,
        "instant_stop_cohort": {**_bucket(instant), "symbols": instant_symbols},
        "drop_instant_stops": dict(no_instant, note="market orders filled at the far side of the spread"),
        "after_stop_reentry": _after_stop_reentry(rows),
        "stops_at_breakeven": breakeven,
        "worst_cells": _worst_cells(rows),
        "short_stops": {**_bucket(short_exit), "count": len(short_exit)},
        "worst_days": [{"day": d, **v} for d, v in days_sorted[:5]],
        "day_count": len(by_day),
    }


def print_hypotheses(tests: dict[str, Any]) -> None:
    if not tests.get("base", {}).get("trades"):
        return
    base = tests["base"]
    print()
    print("=" * 120)
    print("HYPOTHESIS TESTS on the SAME real trades  |  filters + a counterfactual, no replay")
    print("=" * 120)
    print(f"  {'variant':42s} {'trades':>6s} {'net$':>10s} {'delta$':>10s} {'WR':>6s} {'PF':>6s}")
    print("  " + "-" * 88)
    name = {
        "base": "A) as deployed (baseline)",
        "drop_bad_symbols": "B) drop the named losing symbols",
        "drop_thin_hours": "C) drop the named UTC hours",
        "drop_both": "D) drop both (B+C)",
    }
    for key in ("base", "drop_bad_symbols", "drop_thin_hours", "drop_both"):
        v = tests.get(key) or {}
        if not v.get("trades") and key != "base":
            continue
        pf = "-" if v.get("pf") is None else f"{v['pf']:.2f}"
        print(
            f"  {name[key]:42s} {v['trades']:>6d} {v['net']:>+10.2f} {v['net'] - base['net']:>+10.2f} "
            f"{v['wr']:>5.1f}% {pf:>6s}"
        )
    cut = tests.get("stops_cut_to_one_third") or {}
    if cut:
        print()
        print(
            f"  E) counterfactual, every stop cut to 1/3 of its loss ({cut['stop_trades']} stop trades, "
            f"${cut['stop_net']:+.2f} today):  net ${cut['net']:+.2f} "
            f"({cut['net'] - base['net']:+.2f})"
        )
        print("     " + cut["assumption"])
    inst = tests.get("instant_stop_cohort") or {}
    if inst.get("trades"):
        print()
        print(
            f"  G) instant stops (stopped out within {INSTANT_STOP_SEC / 60:.0f} min of entry): "
            f"{inst['trades']} trades, ${inst['net']:+.2f}, WR {inst['wr']:.1f}%"
        )
        print(f"     worst symbols: {', '.join(f'{k}({v})' for k, v in inst['symbols'])}")
        print("     " + str((tests.get("drop_instant_stops") or {}).get("note", "")))
        drop = tests.get("drop_instant_stops") or {}
        if drop:
            print(
                f"     without them: {drop['trades']} trades, ${drop['net']:+.2f} "
                f"({drop['net'] - base['net']:+.2f}), WR {drop['wr']:.1f}%"
            )
    be = tests.get("stops_at_breakeven") or {}
    if be:
        print(
            f"  H) every stop exits at 0 instead of its loss: net ${be['net']:+.2f} "
            "(ARITHMETIC CEILING, not a forecast: a different stop changes which trades win)"
        )
    rr = (tests.get("after_stop_reentry") or {}).get("after_stop")
    oo = (tests.get("after_stop_reentry") or {}).get("other")
    if rr and oo:
        print(
            f"  I) re-entered within 300s of a stop on the same symbol: {rr['trades']} trades, "
            f"${rr['net']:+.2f}, WR {rr['wr']:.1f}%  |  all other trades: ${oo['net']:+.2f}, WR {oo['wr']:.1f}%"
        )
    unk = tests.get("unknown_symbol_rows") or {}
    if unk.get("trades"):
        print()
        print(
            f"  RISK) {unk['trades']} rows have no symbol in the journal: ${unk['net']:+.2f}, WR {unk['wr']:.1f}%"
        )
        eng = tests.get("unknown_symbol_engines") or []
        if eng:
            print(f"        engines: {', '.join(f'{k}({v})' for k, v in eng)}")
        print("        they are EXCLUDED from the per-symbol ranking and from worst cells;")
        print("        the all-weather journals must start writing `symbol` on the close record.")
    cells = tests.get("worst_cells") or []
    if cells:
        print()
        print(f"  WORST SYMBOL x HOUR CELLS (>=3 trades)  |  {tests.get('day_count')} trading days in the record")
        for c in cells[:8]:
            print(
                f"    {c['symbol']:>14s} h{c['hour_utc']:02d}  {c['trades']:>3d} trades  "
                f"${c['net']:>+9.2f}  WR {c['wr']:>5.1f}%"
            )
    days = tests.get("worst_days") or []
    if days:
        print("  WORST DAYS (UTC close date)")
        for d in days[:5]:
            print(f"    {d['day']}  {d['trades']:>3d} trades  ${d['net']:>+9.2f}  WR {d['wr']:>5.1f}%")
    win = tests.get("keep_only_profitable_exit_rules") or {}
    if win:
        print(
            f"  F) keep only the profitable exit rules: net ${win['net']:+.2f} "
            f"on {win['trades']} trades (the losing rules are what to fix, not the winning ones)"
        )


def print_instant(inst: dict[str, Any]) -> None:
    if not inst.get("fast_trades"):
        return
    print()
    print("=" * 120)
    print("INSTANT STOPS  |  a stop level problem, or a size problem on the fastest trades?")
    print("=" * 120)
    print(f"  {inst['fast_trades']} trades closed within {INSTANT_STOP_SEC / 60:.0f} min at a stop: ${inst['fast_net']:+.2f}")
    if inst.get("x_normal_stop_median") is not None:
        x = inst["x_normal_stop_median"]
        verdict = (
            "matches the stop distance -> the LEVEL is the problem (ATR floor helps)"
            if x <= 1.25
            else "far larger than the stop distance -> SIZE / slippage is the problem"
        )
        print(f"  their loss / the symbol's normal stop loss (median, {inst['x_normal_stop_rows']} rows): {x:.2f}x")
        print(f"  => {verdict}")
    if inst.get("size_rows"):
        print(
            f"  journal volume  fast stops median={inst['size_fast_median']}  "
            f"other stops median={inst['size_slow_stop_median']}"
        )


def print_worst(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    print()
    print("=" * 120)
    print("WORST SINGLE TRADES  |  is the loss a stop, a gap, or a position that is too big?")
    print("=" * 120)
    print(
        f"  {'close (UTC)':12s} {'symbol':>12s} {'hold':>7s} {'net$':>9s} {'reason':>18s} "
        f"{'vs symbol stop':>15s}  verdict"
    )
    for r in rows:
        ratio = "n/a" if r.get("x_normal_stop") is None else f"{r['x_normal_stop']:.1f}x"
        print(
            f"  {r['utc']:12s} {r['symbol']:>12s} {r['hold_min']:>6.1f}m {r['net']:>+9.2f} "
            f"{r['reason']:>18s} {ratio:>15s}  {r['verdict']}"
        )


def print_fills(fq: dict[str, Any], ledger: dict[str, Any]) -> None:
    if not fq.get("rows_with_two_entries"):
        return
    print()
    print("=" * 120)
    print("FILL QUALITY  |  did the fill land where the engine thought it did?")
    print("=" * 120)
    print(
        f"  rows with both avg_entry and leg1_entry: {fq['rows_with_two_entries']}   "
        f"fill drag median={fq['fill_drag_median']} price units  p90={fq['fill_drag_p90']}"
    )
    for fname, v in fq["fill_drag_per_file"].items():
        print(f"    {fname:42s} rows={v['rows']:>4d}  median drag={v['median']}")
    if fq.get("stop_loss_median_usd") is not None:
        print(f"  median STOP loss: ${fq['stop_loss_median_usd']:.2f}")
        cooldown_trades = ledger.get("reentry_inside_cooldown")
        if cooldown_trades:
            print(f"  trades entered while still cooling down: {cooldown_trades}")


def print_stops(st: dict[str, Any]) -> None:
    if not st.get("stop_rows"):
        return
    print()
    print("=" * 120)
    print("STOP ANATOMY  |  was the exit at the stop, beyond it, or before it?")
    print("=" * 120)
    print(f"  stopped-out trades: {st['stop_rows']}  (with a recorded stop price: {st['stop_rows_with_price']})")
    if st.get("r_median") is not None:
        print(
            f"  realised R multiple of the stop  p10={st['r_p10']}  median={st['r_median']}  p90={st['r_p90']}"
            "   (1.00 = exactly at the stop, >1 = slipped past it, <1 = closed before it)"
        )
        print(f"  exited beyond the stop: {st['exited_beyond_stop']}   exited before the stop: {st['exited_before_stop']}")
    if st.get("stop_atr_median") is not None:
        print(
            f"  stop distance in ATR units (median over {st['atr_rows']} trades): "
            f"{st['stop_atr_median']:.2f} ATR"
        )
        for key in ("<0.75 ATR (inside noise)", "0.75-1.00 ATR", "1.00-1.60 ATR", ">=1.60 ATR"):
            b = st["atr_buckets"].get(key)
            if not b:
                continue
            pf = "-" if b.get("pf") is None else f"{b['pf']:.2f}"
            print(f"    {key:28s} {b['trades']:>4d} trades  ${b['net']:>+9.2f}  WR {b['wr']:>5.1f}%  PF {pf}")
    if st.get("spread_mult_median") is not None:
        print(
            f"  stop distance in spreads (median over {st['spread_mult_rows']} trades): "
            f"{st['spread_mult_median']:.1f}x the entry spread"
            + ("   <-- a stop this close is inside normal fills" if st["spread_mult_median"] < 3.0 else "")
        )
    if st.get("giveback_pct_median") is not None:
        print(
            f"  in-trade peak handed back before the stop (median): {st['giveback_pct_median']}% "
            f"over {st['peak_rows']} trades that were green at some point"
        )


def print_ledger(report: dict[str, Any], files: list[Path]) -> None:
    print()
    print("=" * 120)
    print("REAL TRADE LEDGERS  |  what the live engine actually did  |  no replay, no assumptions")
    print("=" * 120)
    for f in files:
        print(f"  input: {f}")
    if not report.get("trades"):
        print("  no closed trades with an open+close timestamp were found")
        return
    if report.get("trades"):
        print(
            f"  rows={report['trades']}  net=${report['net']:+.2f}   |   clean rows={report['trades_clean']}"
            f"  net=${report['net_clean_rows']:+.2f}   |   duplicate rows={report['duplicate_rows']}"
            f"  over-{report['max_plausible_hold_h']:.0f}h rows={report['suspicious_long_rows']}"
        )
    print(
        f"  closed={report['trades']}  net=${report['net']:+.2f}  WR={report['wr']}%  PF={report['pf']}"
        f"  hold_median={report['hold_min_med']}min  re-entry inside {report['cooldown']}s: "
        f"{report['reentry_inside_cooldown']}"
    )
    if report.get("clock_skew_rows"):
        print(
            f"  !! {report['clock_skew_rows']} row(s) CLOSE BEFORE THEY OPEN (a broker-time "
            "`opened_at` mixed with a UTC close): excluded from hold stats and from the "
            "instant-stop cohort"
        )
        for ex in report.get("clock_skew_examples") or []:
            print(f"     {ex['file']:38s} {ex['symbol']:>16s} closed {ex['closed_utc']}  hold {ex['hold_min']}m")
    for note in report.get("notes") or []:
        print(f"  !! {note}")
    for title, key in (
        ("EXIT REASON (worst first)", "by_reason"),
        ("SYMBOL (worst first)", "by_symbol"),
        ("HOUR OF DAY, UTC close (worst first)", "by_hour"),
    ):
        print()
        print(f"  {title}")
        print(f"    {'name':30s} {'trades':>6s} {'net$':>10s} {'WR':>6s} {'wins':>5s} {'losses':>6s} {'hold_min':>9s}")
        for b in report[key][:14]:
            print(
                f"    {str(b['key'])[:30]:30s} {b['trades']:>6d} {b['net']:>+10.2f} {b['wr']:>5.1f}% "
                f"{b['wins']:>5d} {b['losses']:>6d} {b['hold_min_med']:>9.1f}"
            )


# --------------------------------------------------------------------------- #
# variants (config-only; engine untouched)
# --------------------------------------------------------------------------- #
def variants() -> list[tuple[str, dict[str, Any], str]]:
    return [
        (
            "SPREAD_SANE_STOP",
            {"min_sl_spread_mult": 1.58},
            "stop floor 3.0x -> 1.58x spread (spread no longer dictates the stop)",
        ),
        (
            "BE_FAST_TRAIL_NEAR",
            {"be_arm_atr": 0.6, "trail_arm_atr": 1.2, "trail_dist_atr": 1.1},
            "break-even at 0.6 ATR, trail from 1.2 ATR with 1.1 ATR distance",
        ),
        (
            "EXIT_STREAK_2",
            {"counter_streak_exit_bars": 2},
            "cut after 2 counter-direction closed M5 bars (was 5)",
        ),
        (
            "EXIT_NO_ST_FLIP",
            {"st_flip_exit": False},
            "control: no Supertrend-flip cut at all",
        ),
        (
            "HOLD_CAP_18",
            {"max_hold_bars": 18},
            "max hold 18 closed bars (90 min) instead of 36",
        ),
        (
            "REENTER_60S",
            {"cooldown_sec": 60.0},
            "re-arm 60s after a close instead of 180s",
        ),
        (
            "GIVEBACK_06",
            {"giveback_exit_atr": 0.6},
            "quote-level cut: hand back 0.6 ATR from the in-trade peak while green",
        ),
        (
            "GIVEBACK_10",
            {"giveback_exit_atr": 1.0},
            "same, looser (1.0 ATR) so it cannot choke a normal pullback",
        ),
        (
            "RESEED_GAP",
            {"reseed_after_gap": True},
            "rebuild M5 candles from the silence instead of waiting 105 min",
        ),
        (
            "REENTER_SETUP",
            {"cooldown_on_loss_sec": 180.0, "require_fresh_bar_after_exit": True},
            "wait only after a LOSS; a winner needs a fresh closed M5 set-up",
        ),
        (
            "COMBINED",
            {
                "min_sl_spread_mult": 1.58,
                "be_arm_atr": 0.6,
                "trail_arm_atr": 1.2,
                "trail_dist_atr": 1.1,
                "counter_streak_exit_bars": 2,
                "cooldown_sec": 60.0,
                "giveback_exit_atr": 1.0,
                "reseed_after_gap": True,
                "cooldown_on_loss_sec": 180.0,
                "require_fresh_bar_after_exit": True,
            },
            "all of the above together (last, most prone to overfitting)",
        ),
    ]


# --------------------------------------------------------------------------- #
# reports
# --------------------------------------------------------------------------- #
def session_table(sessions: list[Session], *, model: str, risk_mult: float, reset_on_gap: bool = True) -> list[dict]:
    out = []
    for s in sessions:
        tr, st = replay(s, model=model, risk_mult=risk_mult, reset_on_gap=reset_on_gap)
        out.append(
            {
                "symbol": s.symbol,
                "day": s.day.isoformat(),
                "quotes": len(s.quotes),
                "segments": s.segments,
                "silent_min": round(s.silent_total / 60.0, 1),
                "longest_silence_min": round(s.longest_silence / 60.0, 1),
                "resets": st["resets"],
                "warm_need_bars": st["warm_need_bars"],
                "warm_blocked_min": st["warm_blocked_min"],
                "summary": summarize(tr),
                "lateness": lateness(tr),
                "trades": tr,
            }
        )
    return out


def compare_reset_modes(rows: list[dict]) -> list[dict]:
    return [
        {
            "symbol": r["symbol"],
            "day": r["day"],
            "resets": r["resets"],
            "warm_blocked_min": r["warm_blocked_min"],
            "with_reset_net": r["summary"].get("net", 0.0),
            "with_reset_trades": r["summary"].get("trades", 0),
        }
        for r in rows
    ]


def print_report(rows: list[dict], *, model: str, risk_mult: float, cooldown: float) -> None:
    print()
    print("=" * 120)
    print(f"PER-SESSION ENGINE BEHAVIOUR  |  model={model}  |  risk={risk_mult:g}x  |  ORDERS=0")
    print("=" * 120)
    print(
        f"{'symbol':16s} {'day':10s} {'quotes':>7s} {'seg':>4s} {'reset':>6s} {'silent':>7s} {'warmblk':>8s} "
        f"{'trades':>6s} {'net$':>9s} {'WR':>6s} {'hold':>6s} {'kept':>6s}"
    )
    print("-" * 120)
    for r in rows:
        sm, lt = r["summary"], r["lateness"]
        print(
            f"{r['symbol']:16s} {r['day']:10s} {r['quotes']:>7d} {r['segments']:>4d} {r['resets']:>6d} "
            f"{r['silent_min']:>7.1f} {r['warm_blocked_min']:>8.1f} {sm.get('trades', 0):>6d} "
            f"{money(sm.get('net', 0.0)):>9s} {sm.get('wr', 0.0):>5.1f}% {sm.get('hold_s_med', 0):>6.0f} "
            f"{(str(lt.get('kept_pct_of_peak', '-')) + '%') if lt else '-':>6s}"
        )
    print("-" * 120)

    total = summarize([t for r in rows for t in r["trades"]])
    all_trades = [t for r in rows for t in r["trades"]]
    lt = lateness(all_trades)
    print(
        f"TOTAL trades={total.get('trades', 0)} net={money(total.get('net', 0.0))} WR={total.get('wr', 0)}% "
        f"PF={total.get('pf')}"
    )
    if lt:
        print()
        print("EXIT LATENESS (finding 1: the engine exits after momentum is already dead)")
        print(
            f"  in-trade peak (sum)            : ${lt['peak_mfe_usd']:.2f}\n"
            f"  kept after costs               : {lt['kept_pct_of_peak']}% of the peak\n"
            f"  give-back (peak - realised)    : ${lt['giveback_usd']:.2f}\n"
            f"  green-then-loss trades         : {lt['green_then_loss_n']}/{total['trades']} "
            f"(${lt['green_then_loss_usd']:.2f})\n"
            f"  peak -> exit (median, closed M5 bars): {lt['median_bars_peak_to_exit']}\n"
            f"  exits in the first half of an M5 bar : {lt['exits_inside_first_half_of_bar']}% "
            "(bar-level rules can only fire on the boundary)"
        )
        print(f"  closes followed by another entry inside the {cooldown:g}s cooldown: {reentry_lost(all_trades, cooldown)}")

    if any(r["resets"] for r in rows):
        warm = rows[0]["warm_need_bars"]
        blocked = sum(r["warm_blocked_min"] for r in rows)
        silent = sum(r["silent_min"] for r in rows)
        print()
        print("ENTRY LATENESS (finding 2: the engine is asleep when the set-up appears)")
        print(
            f"  recorder silence               : {silent:.1f} min over {len(rows)} session(s)\n"
            f"  engine warm-up after a reset   : {blocked:.1f} min ({warm} closed M5 bars = {warm * 5} min per reset)\n"
            "  M1->M5 repair on a flat engine: reseed_after_gap (gap/reopen) + "
            "maybe_reseed_m5() in the live workers"
        )
    if not all_trades:
        print()
        print("  no trades: the tape is too short/quiet for an entry (or no set-up fired)")


def variant_table(rows: list[dict], *, model: str, risk_mult: float, verbose: bool = True) -> list[dict]:
    """Replay every variant on the same sessions. ``verbose=False`` only returns rows."""
    sessions = rows  # the sessions are carried in the report dicts
    base_net = summarize([t for r in rows for t in r["trades"]]).get("net", 0.0)
    out = []

    def emit(*a) -> None:
        if verbose:
            print(*a)

    emit()
    emit("=" * 120)
    emit(f"ENTRY / EXIT VARIANTS on the same tapes  |  model={model}  |  risk={risk_mult:g}x  |  config patches only")
    emit("=" * 120)
    emit(
        f"{'variant':18s} {'net$':>9s} {'delta$':>9s} {'trades':>6s} {'WR':>6s} {'PF':>5s} "
        f"{'kept':>7s} {'giveback$':>10s}  description"
    )
    emit("-" * 120)
    for name, patch, desc in [("CURRENT", {}, "deployed defaults")] + variants():
        trades: list[Trade] = []
        for r in sessions:
            s = r["_session"]
            tr, _ = replay(s, model=model, risk_mult=risk_mult, overrides=patch)
            trades.extend(tr)
        sm = summarize(trades)
        lt = lateness(trades)
        row = {
            "variant": name,
            "patch": patch,
            "net": sm.get("net", 0.0),
            "delta": round(sm.get("net", 0.0) - base_net, 2),
            "trades": sm.get("trades", 0),
            "wr": sm.get("wr", 0.0),
            "pf": sm.get("pf"),
            "kept_pct_of_peak": lt.get("kept_pct_of_peak"),
            "giveback": lt.get("giveback_usd"),
            "reasons": sm.get("reasons", {}),
        }
        out.append(row)
        pf = "-" if row["pf"] is None else f"{row['pf']:.2f}"
        kept = "-" if row["kept_pct_of_peak"] is None else f"{row['kept_pct_of_peak']}%"
        gb = "-" if row["giveback"] is None else f"{row['giveback']:.2f}"
        emit(
            f"{name:18s} {money(row['net']):>9s} {money(row['delta']):>9s} {row['trades']:>6d} "
            f"{row['wr']:>5.1f}% {pf:>5s} {kept:>7s} {gb:>10s}  {desc}"
        )
    emit("-" * 120)
    emit("A variant is evidence about THIS tape only. Nothing here is wired into the engine.")
    return out


def print_variants(rows: list[dict], *, model: str, risk_mult: float) -> list[dict]:
    return variant_table(rows, model=model, risk_mult=risk_mult, verbose=True)


# --------------------------------------------------------------------------- #
# pinned A/B against a pristine tree
# --------------------------------------------------------------------------- #
def pinned_run(pristine: Path, args: list[str]) -> dict[str, Any]:
    """Re-run this script against an unrelated checkout with the same tapes."""
    script = Path(__file__).resolve()
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(pristine / "src"), str(pristine / "scripts")])
    env["TRADE_MCP_AUDIT_PIN_PATH"] = "1"
    env.pop("PYTHONHOME", None)
    # -I would ignore PYTHONPATH, and this script deliberately does not touch sys.path
    # when a pin is requested, so the pin is injected here.
    preamble = (
        "import runpy,sys;"
        f"sys.path[:0]=[{str(pristine / 'src')!r},{str(pristine / 'scripts')!r}];"
        "sys.argv=[sys.argv[1],*sys.argv[2:]];"
        "runpy.run_path(sys.argv[0], run_name='__main__')"
    )
    cmd = [sys.executable, "-B", "-c", preamble, str(script), *args]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=1800)
    if res.returncode != 0:
        raise SystemExit(f"pristine run failed ({res.returncode}):\n{res.stderr[-4000:]}")
    return json.loads(res.stdout)


def print_pinned_ab(current: dict[str, Any], pinned: dict[str, Any], pristine: Path) -> None:
    print()
    print("=" * 120)
    print(f"PINNED A/B  |  working tree  vs  pristine {pristine}")
    print("=" * 120)
    print(f"{'metric':22s} {'working tree':>16s} {'pristine':>16s} {'delta':>12s}")
    print("-" * 120)

    def row(label: str, a: float, b: float, fmt: str = "{:+.2f}") -> None:
        delta = a - b
        print(f"{label:22s} {fmt.format(a):>16s} {fmt.format(b):>16s} {fmt.format(delta):>12s}")

    ca, cb = current["total"], pinned["total"]
    for key, fmt in (("trades", "{:.0f}"), ("net", "{:+.2f}"), ("wr", "{:.1f}"), ("hold_s_med", "{:.0f}")):
        if ca.get(key) is not None and cb.get(key) is not None:
            row(key, float(ca[key]), float(cb[key]), fmt)
    la, lb = current.get("lateness") or {}, pinned.get("lateness") or {}
    for key in ("giveback_usd", "green_then_loss_usd", "kept_pct_of_peak"):
        if key in la and key in lb:
            row(key, float(la[key]), float(lb[key]))
    ra = sum(r["warm_blocked_min"] for r in current["sessions"])
    rb = sum(r["warm_blocked_min"] for r in pinned["sessions"])
    row("warm_blocked_min", ra, rb)
    print("-" * 120)
    print("A pinned run is only comparable when both trees consumed the same tapes.")


# --------------------------------------------------------------------------- #
# Studio manual-close latency
# --------------------------------------------------------------------------- #
def close_latency(logs: Path) -> int:
    req = logs / "paper_close_requests.jsonl"
    res = logs / "paper_close_results.jsonl"
    if not req.is_file() or not res.is_file():
        print(f"\n[close-journal] missing {req.name} / {res.name} in {logs}")
        return 2
    stamp: dict[str, dict[str, dict]] = defaultdict(dict)
    for path in (req, res):
        with path.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rid = row.get("id")
                if not isinstance(rid, str):
                    continue
                stamp[rid]["request" if "status" not in row else "result"] = row
    lat: list[float] = []
    statuses: Counter = Counter()
    for rows in stamp.values():
        asked, done = rows.get("request"), rows.get("result")
        if not done:
            continue
        statuses[done.get("status", "?")] += 1
        if not asked:
            continue
        try:
            t0 = datetime.fromisoformat(str(asked["requested_utc"]).replace("Z", "+00:00")).timestamp()
            t1 = datetime.fromisoformat(str(done["processed_utc"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        lat.append(max(0.0, t1 - t0))
    print()
    print("=" * 120)
    print("STUDIO MANUAL PAPER CLOSE LATENCY (request line -> result line)")
    print("=" * 120)
    print(f"statuses={statuses.most_common()}")
    # The real finding is not the latency: it is WHY they died. A request whose result
    # says `request_predates_worker` was stamped before engine_started_unix, i.e. the
    # Studio wrote it without a worker_session_id and the worker that read it was a
    # *different* process. Those requests can never succeed, no matter how long you wait.
    reasons = Counter()
    for rows in stamp.values():
        done = rows.get("result")
        if done and done.get("status") in {"stale", "rejected", "unconfirmed"}:
            reasons[str(done.get("reason") or done.get("status"))] += 1
    if reasons:
        print("  why they failed (result.reason):")
        for reason, n in reasons.most_common():
            print(f"    {n:>3d}  {reason}")
        if reasons.get("request_predates_worker"):
            print("  -> those requests never named the worker that should run them. The")
            print("     Studio must stamp worker_session_id on the FIRST click, otherwise a")
            print("     restart turns the request into a permanent no-op and the position")
            print("     rides to its hard stop while the user waits.")
    if not lat:
        print("no completed request/result pairs found")
        return 0
    lat.sort()
    print(
        f"pairs={len(lat)}  p50={median(lat):.2f}s  p90={lat[int(0.9 * (len(lat) - 1))]:.2f}s  max={lat[-1]:.2f}s"
    )
    print("The close runs only on the engine quote loop; a missing/stale quote leaves it pending.")
    return 0


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs-dir", type=Path, required=True)
    ap.add_argument("--symbols", nargs="*", default=None)
    ap.add_argument("--days", nargs="*", default=None, help="2026-12-02 | today | yesterday (default: newest)")
    ap.add_argument("--model", choices=sorted(MODELS), default="ema_pullback")
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--variants", action="store_true")
    ap.add_argument("--keep-candles-across-gaps", action="store_true", help="do not reset buffers on >120s silence")
    ap.add_argument("--pristine", type=Path, default=None, help="pinned checkout to A/B against")
    ap.add_argument("--close-journal", action="store_true")
    ap.add_argument(
        "--ledger", nargs="*", type=Path, default=None,
        help="closed-trade JSONL journals (default: every *trades*.jsonl in --logs-dir)",
    )
    ap.add_argument(
        "--ledger-only", action="store_true",
        help="skip the tape replay; audit only the real trade journals",
    )
    ap.add_argument("--no-variants", action="store_true", help="variants from --json-out only (skip the console table)")
    ap.add_argument("--json", action="store_true", help="print the machine-readable report only")
    ap.add_argument("--json-out", type=Path, default=None)
    args = ap.parse_args(argv)

    if not args.logs_dir.is_dir():
        print(f"logs directory missing: {args.logs_dir}", file=sys.stderr)
        return 2
    if args.close_journal:
        return close_latency(args.logs_dir)

    ledger_files = _journal_files(args.logs_dir, args.ledger)
    ledger_rows, ledger_skipped = read_ledger_rows(ledger_files) if ledger_files else ([], {})
    ledger = {
        "verify": ledger_verify(ledger_rows),
        "inputs": [str(f) for f in ledger_files],
        "skipped": ledger_skipped,
        **ledger_report(ledger_rows),
    }
    if args.ledger_only:
        if not ledger_files:
            print(f"no trade journals found in {args.logs_dir}; pass --ledger <file>", file=sys.stderr)
            return 2
        if not args.json and not args.no_variants:
            print_ledger(ledger, ledger_files)
        else:
            print(json.dumps(ledger, indent=2, default=str))
        if args.json_out is not None:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps({"ledger": ledger}, indent=2, default=str), encoding="utf-8")
            print(f"\nreport -> {args.json_out}")
        return 0

    recorded = discover(args.logs_dir)
    if not recorded:
        print("no s1_ticks_<SYM>_<YYYYMMDD>.jsonl files found", file=sys.stderr)
        return 2
    days = [the_day(d) for d in (args.days or [max(max(v) for v in recorded.values())])]
    symbols = args.symbols or sorted(recorded)
    # A day only exists for the symbols that were actually recorded on it, so ask
    # per (symbol, day) instead of replaying every symbol for every requested day
    # (the recorder keeps ~30 MB/symbol/day: a full history is minutes, not hours).
    pairs = [(sym, d) for sym in symbols for d in days if tick_path(args.logs_dir, sym, d).is_file()]
    missing = [(sym, d) for sym in symbols for d in days if (sym, d) not in pairs]
    for sym, d in missing:
        print(
            f"[skip] {sym} {d}: no tape recorded for that day "
            f"(have: {', '.join(str(x) for x in sorted(recorded.get(sym, set()))) or 'none'})",
            file=sys.stderr,
        )
    sessions = [s for sym, d in pairs if (s := load_session(args.logs_dir, sym, d)) is not None]
    if not sessions:
        print("no usable sessions (>=100 quotes) for the requested symbols/days", file=sys.stderr)
        return 2

    report_ledger = ledger  # already built above
    reset_on_gap = not args.keep_candles_across_gaps
    rows = session_table(sessions, model=args.model, risk_mult=args.risk_mult, reset_on_gap=reset_on_gap)
    trades = [t for r in rows for t in r["trades"]]
    report: dict[str, Any] = {
        "schema": "entry_exit_latency_audit/v1",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": sorted({str(tick_path(args.logs_dir, s.symbol, s.day).name) for s in sessions}),
        "model": args.model,
        "risk_mult": args.risk_mult,
        "reset_on_gap": reset_on_gap,
        "sessions": [
            {k: v for k, v in r.items() if k != "trades"}
            | {"trades": [t.__dict__ for t in r["trades"]]}
            for r in rows
        ],
        "total": summarize(trades),
        "lateness": lateness(trades),
        "reentry_inside_cooldown": reentry_lost(trades, build_m5_pullback_config().cooldown_sec),
        "ledger": report_ledger,
    }
    if args.variants:
        for r, s in zip(rows, sessions, strict=False):
            r["_session"] = s
        report["variants"] = variant_table(
            rows, model=args.model, risk_mult=args.risk_mult,
            verbose=not (args.json or args.no_variants),
        )
        for r in rows:
            r.pop("_session", None)

    if args.pristine is not None:
        passthru = ["--logs-dir", str(args.logs_dir), "--model", args.model, "--risk-mult", str(args.risk_mult), "--json"]
        for d in days:
            passthru += ["--days", d.isoformat()]
        if symbols:
            passthru += ["--symbols", *symbols]
        if args.keep_candles_across_gaps:
            passthru.append("--keep-candles-across-gaps")
        pinned = pinned_run(args.pristine, passthru)
        report["pinned"] = pinned
        print_pinned_ab(report, pinned, args.pristine)

    if not args.json:
        print()
        print("=" * 120)
        print(
            f"ENTRY/EXIT LATENCY AUDIT  |  {len(sessions)} session(s)  |  model={args.model}  |  "
            f"risk={args.risk_mult:g}x  |  ORDERS=0"
        )
        print("=" * 120)
        print_report(rows, model=args.model, risk_mult=args.risk_mult, cooldown=build_m5_pullback_config().cooldown_sec)
        if ledger_files:
            print_ledger(ledger, ledger_files)
    else:
        print(json.dumps(report, indent=2, default=str))

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"\nreport -> {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
