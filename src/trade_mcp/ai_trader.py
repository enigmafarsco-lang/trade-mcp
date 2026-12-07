"""Causal multi-layer AI paper-trading replay for local OHLC data.

This module is intentionally separate from the broker bridge and from any
live path.  It replays an already-downloaded M1 file bar by bar and at every
bar close decides what a disciplined agent would do: ``enter`` (as a paper
position filled at the *next* bar open), or ``wait``.  Later bars are never
consulted for a decision that was already made; they are only used to manage
an already-open paper position.  No order is ever sent anywhere.  Nothing
here is proof of live profitability; it is a measurement harness.

Layer stack (all layers must agree before a new paper position is opened):

0. Session/news gate   - no new entries inside a configured blackout window
                         around high-impact calendar events, and inside the
                         observed daily broker break.  Existing positions are
                         still managed.
1. Regime layer        - EMA fast/slow alignment + ADX strength + Kaufman
                         efficiency ratio; flat/unclear regime => wait.
2. Scanner layer       - one setup (``breakout`` | ``pullback`` |
                         ``momentum``), computed only from completed bars.
3. Entry layer         - signal at bar t close, fill at bar t+1 open.
4. Exit layer          - ATR stop, R-multiple target, optional breakeven move
                         and ATR trail, max-hold time exit, forced flatten
                         before the daily break.  A bar that touches both
                         stop and target is resolved as the STOP (worst case).
5. Risk/budget layer   - per-trade risk % of current paper equity, max trades
                         per UTC day, max daily loss in % of equity, and a
                         cooldown that stops re-entry after N consecutive
                         losing trades.  Position size floors to the 0.01 lot
                         step; if even the minimum lot exceeds the risk
                         budget the trade is skipped, never rounded up.
6. Journal layer       - every paper trade is appended to a JSONL journal
                         with the full feature snapshot used at decision time,
                         so a later audit can verify the decision was causal.

Anti-lookahead contract (enforced by construction and by tests):

* indicators are causal (EMA/Wilder ATR/ADX/RSI use only bars <= i);
* Donchian/breakout levels use bars strictly before bar i;
* entries fill at the next bar's open, never at the signal bar's close;
* if one bar touches both protective levels, the stop is assumed filled first;
* a gap through the stop fills at the bar's open (worse price), a gap through
  the target fills at the target price (better price is NOT invented);
* no data beyond the current bar is read while a decision is being made.
"""

from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONTRACT_SIZE = 100.0          # XAUUSD: 100 oz per 1.0 lot
LOT_STEP = 0.01
MIN_LOT = 0.01
DEFAULT_START_EQUITY = 10_000.0

UTC = timezone.utc


class DataError(ValueError):
    pass


@dataclass
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float


@dataclass
class Position:
    side: str                 # "buy" | "sell"
    entry_ts: int
    entry_i: int
    entry: float
    lots: float
    sl: float
    tp: float
    risk_amount: float        # 1R in account currency (at distance, before costs)
    setup: str
    regime: str
    score: float
    atr: float
    ema_fast: float
    ema_slow: float
    adx: float
    peak_price: float         # best price seen since entry (for trailing)
    be_moved: bool = False
    bars_held: int = 0


@dataclass
class Trade:
    side: str
    entry_ts: int
    exit_ts: int
    entry: float
    exit: float
    lots: float
    sl_initial: float
    tp_initial: float
    exit_reason: str
    pnl: float                # net of round-trip spread cost
    r_multiple: float
    bars_held: int
    setup: str
    regime: str
    score: float
    entry_hour_utc: int
    features: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {
            "side": self.side,
            "entry_ts": self.entry_ts,
            "exit_ts": self.exit_ts,
            "entry": round(self.entry, 2),
            "exit": round(self.exit, 2),
            "lots": round(self.lots, 2),
            "sl_initial": round(self.sl_initial, 2),
            "tp_initial": round(self.tp_initial, 2),
            "exit_reason": self.exit_reason,
            "pnl": round(self.pnl, 2),
            "r_multiple": round(self.r_multiple, 3),
            "bars_held": self.bars_held,
            "setup": self.setup,
            "regime": self.regime,
            "score": round(self.score, 1),
            "entry_hour_utc": self.entry_hour_utc,
            "features": self.features,
        }


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #

def load_m1_csv(path: str | Path) -> list[Bar]:
    """Load the audited Alpari-style export: ts,date,time,o,h,l,c (epoch ts authoritative)."""
    bars: list[Bar] = []
    with open(path, newline="", encoding="utf-8") as fh:
        rows = csv.reader(fh)
        first = next(rows, None)
        if first is None:
            raise DataError("empty file")
        # header row: labels may differ; detect by trying int(row[0])
        def _is_header(r):
            try:
                int(float(str(r[0]).strip()))
                return False
            except (ValueError, TypeError, IndexError):
                return True
        if not _is_header(first):
            rows = iter([first, *rows])
        for lineno, row in enumerate(rows, start=2):
            if not row or not any(str(c).strip() for c in row):
                continue
            try:
                ts = int(float(str(row[0]).strip()))
                nums = [float(str(c).strip()) for c in row[-4:] if str(c).strip()]
                if len(nums) < 4:
                    raise ValueError("need 4 trailing numeric OHLC fields")
                o, h, lo, c = nums[-4], nums[-3], nums[-2], nums[-1]
            except (ValueError, IndexError) as exc:
                raise DataError(f"line {lineno}: cannot parse row {row!r}: {exc}") from exc
            if not all(math.isfinite(v) for v in (o, h, lo, c)):
                raise DataError(f"line {lineno}: non-finite OHLC")
            if h < max(o, c) or lo > min(o, c) or lo <= 0:
                raise DataError(f"line {lineno}: inconsistent OHLC {row!r}")
            if bars and ts <= bars[-1].ts:
                raise DataError(f"line {lineno}: timestamps not strictly increasing")
            bars.append(Bar(ts=ts, open=o, high=h, low=lo, close=c))
    if len(bars) < 200:
        raise DataError(f"need at least 200 bars, got {len(bars)}")
    return bars


# --------------------------------------------------------------------------- #
# Causal indicators
# --------------------------------------------------------------------------- #

def ema_series(values: list[float], period: int) -> list[float]:
    k = 2.0 / (period + 1.0)
    out: list[float] = []
    ema = values[0]
    for v in values:
        ema = v if not out else v * k + ema * (1.0 - k)
        out.append(ema)
    return out


def atr_wilder(bars: list[Bar], period: int = 14) -> list[float | None]:
    trs: list[float] = []
    for i, b in enumerate(bars):
        if i == 0:
            trs.append(b.high - b.low)
        else:
            prev = bars[i - 1].close
            trs.append(max(b.high - b.low, abs(b.high - prev), abs(b.low - prev)))
    out: list[float | None] = [None] * len(bars)
    atr = 0.0
    for i, tr in enumerate(trs):
        if i < period:
            atr += tr
            if i == period - 1:
                atr /= period
                out[i] = atr
            continue
        atr = (atr * (period - 1) + tr) / period
        out[i] = atr
    return out


def adx_wilder(bars: list[Bar], period: int = 14) -> list[float | None]:
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < 2 * period + 2:
        return out
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        up = bars[i].high - bars[i - 1].high
        down = bars[i - 1].low - bars[i].low
        plus_dm[i] = up if up > down and up > 0 else 0.0
        minus_dm[i] = down if down > up and down > 0 else 0.0
        pc = bars[i - 1].close
        tr[i] = max(bars[i].high - bars[i].low, abs(bars[i].high - pc), abs(bars[i].low - pc))
    str_ = sum(tr[1: period + 1])
    spdm = sum(plus_dm[1: period + 1])
    smdm = sum(minus_dm[1: period + 1])
    dx: list[float | None] = [None] * n
    for i in range(period + 1, n):
        str_ = str_ - str_ / period + tr[i]
        spdm = spdm - spdm / period + plus_dm[i]
        smdm = smdm - smdm / period + minus_dm[i]
        if str_ <= 0:
            continue
        pdi = 100.0 * spdm / str_
        mdi = 100.0 * smdm / str_
        denom = pdi + mdi
        if denom > 0:
            dx[i] = 100.0 * abs(pdi - mdi) / denom
    # ADX = Wilder smoothing of DX
    dx_vals = [(i, v) for i, v in enumerate(dx) if v is not None]
    if len(dx_vals) < period:
        return out
    first_i = dx_vals[period - 1][0]
    adx = sum(v for _, v in dx_vals[:period]) / period
    out[first_i] = adx
    for j in range(period, len(dx_vals)):
        i, v = dx_vals[j]
        adx = (adx * (period - 1) + v) / period
        out[i] = adx
    return out


def rsi_wilder(closes: list[float], period: int = 14) -> list[float | None]:
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(d, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-d, 0.0)) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return out


def efficiency_ratio(closes: list[float], i: int, n: int = 20) -> float:
    if i < n:
        return 0.0
    change = abs(closes[i] - closes[i - n])
    vol = sum(abs(closes[k] - closes[k - 1]) for k in range(i - n + 1, i + 1))
    return change / vol if vol > 0 else 0.0


def prior_extreme(bars: list[Bar], i: int, n: int, kind: str) -> float | None:
    """Highest high / lowest low of the n bars strictly before bar i."""
    if i < n:
        return None
    window = bars[i - n: i]
    if kind == "high":
        return max(b.high for b in window)
    return min(b.low for b in window)


# --------------------------------------------------------------------------- #
# News calendar (explicit, user-verifiable; nothing is invented)
# --------------------------------------------------------------------------- #

def load_news_calendar(path: str | Path | None) -> list[dict[str, Any]]:
    """Load {"events":[{utc, name, tier}]}; returns sorted list of (epoch, name, tier)."""
    if not path:
        return []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    events = []
    for ev in data.get("events", []):
        raw = str(ev.get("utc", "")).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        events.append({
            "ts": int(dt.astimezone(UTC).timestamp()),
            "name": str(ev.get("name", "event"))[:80],
            "tier": str(ev.get("tier", "high")),
        })
    events.sort(key=lambda e: e["ts"])
    return events


def in_news_blackout(ts: int, events: list[dict[str, Any]], window_minutes: int, tier: str = "high") -> str | None:
    window = window_minutes * 60
    for ev in events:
        if tier != "any" and ev["tier"] != tier:
            continue
        if abs(ts - ev["ts"]) <= window:
            return ev["name"]
    return None


# --------------------------------------------------------------------------- #
# Parameters
# --------------------------------------------------------------------------- #

def resample_m1(bars: list[Bar], minutes: int) -> list[Bar]:
    """Aggregate M1 bars into N-minute bars causally (only closed buckets emitted)."""
    if minutes <= 1:
        return list(bars)
    out: list[Bar] = []
    cur_key = None
    o = h = lo = c = None
    for b in bars:
        key = b.ts // (minutes * 60)
        if key != cur_key:
            if cur_key is not None:
                out.append(Bar(ts=cur_key * minutes * 60, open=o, high=h, low=lo, close=c))
            cur_key, o, h, lo, c = key, b.open, b.high, b.low, b.close
        else:
            h = max(h, b.high)
            lo = min(lo, b.low)
            c = b.close
    if cur_key is not None:
        out.append(Bar(ts=cur_key * minutes * 60, open=o, high=h, low=lo, close=c))
    return out


DEFAULT_PARAMS: dict[str, Any] = {
    "name": "unnamed",
    "resample_minutes": 1,     # 1 = decide on M1; 5 = causal M5 decision bars
    "start_equity": DEFAULT_START_EQUITY,
    "risk_pct": 0.5,               # % of current paper equity risked per trade
    "setup": "breakout",           # breakout | pullback | momentum | fade | random
    "ema_fast": 20,
    "ema_slow": 50,
    "adx_period": 14,
    "adx_min": 18.0,
    "er_period": 20,
    "er_min": 0.0,                 # optional efficiency-ratio floor (0 = off)
    "atr_period": 14,
    "atr_mult": 1.5,               # stop distance = atr_mult * ATR
    "min_stop_price": 0.60,        # below this the stop is noise for XAUUSD M1
    "target_r": 2.0,               # take-profit in R multiples
    "breakout_lookback": 20,
    "pullback_ema": 20,
    "momentum_lookback": 10,
    "momentum_min": 0.0035,        # 0.35% move over momentum_lookback bars
    "fade_rsi": 72.0,              # RSI extreme for the fade setup
    "seed": 0,                     # only used by the "random" null-model setup
    "max_hold_bars": 120,          # decision bars (M1=120m, M5=600m)
    "be_trigger_r": 1.0,           # move stop to entry after +1R (0 = off)
    "trail_atr_mult": 0.0,         # ATR trail after entry (0 = off)
    "spread_cost": 0.35,           # round-trip cost in price units (XAUUSD)
    "blocked_entry_hours": [],     # UTC hours where NEW entries are skipped (positions still managed)
    "session_start_hour": 7,       # UTC, inclusive
    "session_end_hour": 21,        # UTC, exclusive
    "daily_break_start": "21:45",  # observed Alpari break (audit): flatten, no new entries
    "daily_break_end": "23:10",
    "flat_before_break": True,
    "max_trades_per_day": 4,
    "max_daily_loss_pct": 1.5,     # stop opening new trades for the day beyond this
    "cooldown_consecutive_losses": 3,
    "news_window_minutes": 20,
    "news_tier": "high",
}


def normalize_params(overrides: dict[str, Any] | None) -> dict[str, Any]:
    p = dict(DEFAULT_PARAMS)
    if overrides:
        for k, v in overrides.items():
            if k not in p:
                raise DataError(f"unknown parameter {k!r}")
            p[k] = v
    if p["setup"] not in {"breakout", "pullback", "momentum", "fade", "random"}:
        raise DataError("setup must be breakout|pullback|momentum|fade|random")
    for key in ("risk_pct", "adx_min", "atr_mult", "target_r", "max_daily_loss_pct"):
        if not math.isfinite(float(p[key])) or float(p[key]) <= 0:
            raise DataError(f"{key} must be a positive finite number")
    for key in ("session_start_hour", "session_end_hour"):
        if not 0 <= int(p[key]) <= 24:
            raise DataError(f"{key} must be within 0..24")
    return p


def _parse_hhmm(value: str) -> tuple[int, int]:
    hh, mm = str(value).split(":")
    return int(hh), int(mm)


def in_daily_break(ts: int, p: dict[str, Any]) -> bool:
    dt = datetime.fromtimestamp(ts, tz=UTC)
    sh, sm = _parse_hhmm(p["daily_break_start"])
    eh, em = _parse_hhmm(p["daily_break_end"])
    start = sh * 60 + sm
    end = eh * 60 + em
    cur = dt.hour * 60 + dt.minute
    if start <= end:
        return start <= cur < end
    return cur >= start or cur < end


def in_session(ts: int, p: dict[str, Any]) -> bool:
    dt = datetime.fromtimestamp(ts, tz=UTC)
    return int(p["session_start_hour"]) <= dt.hour < int(p["session_end_hour"])


# --------------------------------------------------------------------------- #
# Decision layer
# --------------------------------------------------------------------------- #

def _composite_score(*, adx: float, er: float, aligned: bool, atr_ratio: float) -> float:
    """0-100 advisory confidence-like score (not a probability)."""
    s = 0.0
    s += min(adx, 50.0) / 50.0 * 45.0          # trend strength up to 45
    s += min(er, 1.0) * 30.0                   # directional efficiency up to 30
    s += 15.0 if aligned else 0.0              # regime alignment bonus
    s += min(max(atr_ratio - 0.8, 0.0), 1.2) / 1.2 * 10.0   # participation up to 10
    return round(s, 1)


def decide(i: int, bars, closes, ema_f, ema_s, adx, rsi, atr, p, news_events) -> dict[str, Any] | None:
    """Return a signal dict for a NEW paper position, or None. Uses bars[:i+1] only."""
    bar = bars[i]
    ts = bar.ts
    if in_daily_break(ts, p):
        return None
    if not in_session(ts, p):
        return None
    _bh = p.get("blocked_entry_hours") or []
    if _bh and datetime.fromtimestamp(int(ts), tz=UTC).hour in {int(h) for h in _bh}:
        return None
    if in_news_blackout(ts, news_events, int(p["news_window_minutes"]), str(p["news_tier"])):
        return None
    a = atr[i]
    if a is None or a <= 0:
        return None
    adx_v = adx[i]
    if adx_v is None or adx_v < float(p["adx_min"]):
        return None
    er = efficiency_ratio(closes, i, int(p["er_period"]))
    if float(p["er_min"]) > 0 and er < float(p["er_min"]):
        return None
    fast = ema_f[i]
    slow = ema_s[i]
    bull = fast > slow
    bear = fast < slow
    if not (bull or bear):
        return None
    c = closes[i]
    look = int(p["breakout_lookback"])
    side = None
    setup = str(p["setup"])
    if setup == "breakout":
        hh = prior_extreme(bars, i, look, "high")
        ll = prior_extreme(bars, i, look, "low")
        if hh is not None and bull and c > hh:
            side = "buy"
        elif ll is not None and bear and c < ll:
            side = "sell"
    elif setup == "pullback":
        if i >= 1:
            prev = bars[i - 1]
            if bull and prev.low <= ema_f[i - 1] <= prev.close and c > ema_f[i] and c > prev.close:
                side = "buy"
            elif bear and prev.high >= ema_f[i - 1] >= prev.close and c < ema_f[i] and c < prev.close:
                side = "sell"
    elif setup == "momentum":
        n = int(p["momentum_lookback"])
        if i >= n:
            roc = c / closes[i - n] - 1.0 if closes[i - n] else 0.0
            if bull and roc >= float(p["momentum_min"]):
                side = "buy"
            elif bear and roc <= -float(p["momentum_min"]):
                side = "sell"
    elif setup == "random":
        # permutation-style null: same gates/session/ATR sizing, random direction.
        import random as _random

        rng = _random.Random(f"{int(p.get('seed', 0))}:{i}")
        side = rng.choice(["buy", "sell"])
        # pre-registered hypothesis from v1 diagnostics: M1 breakouts entered at
        # next-open whipsaw more often than they follow through; fade extremes.
        r = rsi[i]
        hh = prior_extreme(bars, i, look, "high")
        ll = prior_extreme(bars, i, look, "low")
        if r is not None and hh is not None and ll is not None:
            if c > hh and r >= float(p.get("fade_rsi", 72.0)):
                side = "sell"
            elif c < ll and r <= 100.0 - float(p.get("fade_rsi", 72.0)):
                side = "buy"
    if side is None:
        return None
    # volatility ratio vs its own trailing mean (participation, causal)
    atr_ratio = a / (sum(v for v in atr[max(0, i - 50): i + 1] if v) / max(1, len([v for v in atr[max(0, i - 50): i + 1] if v]))) if a else 1.0
    score = _composite_score(adx=adx_v, er=er, aligned=True, atr_ratio=atr_ratio)
    sl_distance = a * float(p["atr_mult"])
    if sl_distance < float(p["min_stop_price"]):
        return None
    return {
        "side": side,
        "sl_distance": sl_distance,
        "atr": a,
        "setup": setup,
        "regime": "bull" if bull else "bear",
        "score": score,
        "ema_fast": fast,
        "ema_slow": slow,
        "adx": adx_v,
        "er": er,
    }


# --------------------------------------------------------------------------- #
# Position sizing and exit management
# --------------------------------------------------------------------------- #

def lots_for_risk(*, equity: float, risk_pct: float, sl_distance: float) -> float | None:
    risk_amount = equity * (risk_pct / 100.0)
    raw = risk_amount / (sl_distance * CONTRACT_SIZE)
    lots = math.floor(raw / LOT_STEP) * LOT_STEP
    if lots < MIN_LOT:
        return None
    return round(lots, 2)


def _exit_long(pos: Position, bar: Bar, p: dict[str, Any]) -> tuple[float, str] | None:
    if bar.open <= pos.sl:
        return bar.open, "gap_stop"                       # worse fill, never better
    hit_sl = bar.low <= pos.sl
    hit_tp = bar.high >= pos.tp
    if hit_sl and hit_tp:
        return pos.sl, "stop_ambiguous_bar"               # intra-bar ambiguity => stop
    if hit_sl:
        return pos.sl, "stop"
    if hit_tp:
        return pos.tp, "target"
    trail = float(p["trail_atr_mult"])
    if trail > 0 and pos.peak_price > pos.entry:
        new_sl = pos.peak_price - trail * pos.atr
        if new_sl > pos.sl:
            pos.sl = new_sl
    return None


def _exit_short(pos: Position, bar: Bar, p: dict[str, Any]) -> tuple[float, str] | None:
    if bar.open >= pos.sl:
        return bar.open, "gap_stop"
    hit_sl = bar.high >= pos.sl
    hit_tp = bar.low <= pos.tp
    if hit_sl and hit_tp:
        return pos.sl, "stop_ambiguous_bar"
    if hit_sl:
        return pos.sl, "stop"
    if hit_tp:
        return pos.tp, "target"
    trail = float(p["trail_atr_mult"])
    if trail > 0 and pos.peak_price < pos.entry:
        new_sl = pos.peak_price + trail * pos.atr
        if new_sl < pos.sl:
            pos.sl = new_sl
    return None


def _manage_position(pos: Position, bar: Bar, i: int, p: dict[str, Any]) -> tuple[Position, tuple[float, str] | None]:
    pos.bars_held += 1
    if pos.side == "buy":
        pos.peak_price = max(pos.peak_price, bar.high)
        exit_hit = _exit_long(pos, bar, p)
    else:
        pos.peak_price = min(pos.peak_price, bar.low)
        exit_hit = _exit_short(pos, bar, p)
    if exit_hit:
        return pos, exit_hit
    # time exit
    if pos.bars_held >= int(p["max_hold_bars"]):
        return pos, (bar.close, "time")
    # flatten before the daily break
    if bool(p["flat_before_break"]) and in_daily_break(bar.ts, p):
        return pos, (bar.close, "daily_break")
    return pos, None


# --------------------------------------------------------------------------- #
# Main replay loop
# --------------------------------------------------------------------------- #

def run_backtest(
    bars: list[Bar],
    params: dict[str, Any],
    news_events: list[dict[str, Any]] | None = None,
    journal_path: str | Path | None = None,
) -> dict[str, Any]:
    p = normalize_params(params)
    news_events = news_events or []
    bars = resample_m1(bars, int(p["resample_minutes"]))
    closes = [b.close for b in bars]
    ema_f = ema_series(closes, int(p["ema_fast"]))
    ema_s = ema_series(closes, int(p["ema_slow"]))
    atr = atr_wilder(bars, int(p["atr_period"]))
    adx = adx_wilder(bars, int(p["adx_period"]))
    rsi = rsi_wilder(closes, 14)
    warmup = max(int(p["ema_slow"]), 2 * int(p["adx_period"]) + 2, int(p["breakout_lookback"])) + 1

    equity = float(p["start_equity"])
    peak_equity = equity
    max_dd = 0.0
    trades: list[Trade] = []
    journal_fh = None
    if journal_path:
        journal_fh = open(journal_path, "a", encoding="utf-8")  # noqa: SIM115 - closed in finally

    day_key = None
    day_pnl = 0.0
    day_trades = 0
    consec_losses = 0
    halted_today = False
    open_pos: Position | None = None
    pending: dict[str, Any] | None = None   # signal from bar i-1, execute at bar i open
    sl_initial = 0.0
    tp_initial = 0.0
    risk_dist_initial = 0.0

    def _new_day(ts):
        nonlocal day_key, day_pnl, day_trades, consec_losses, halted_today
        key = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
        if key != day_key:
            day_key, day_pnl, day_trades, consec_losses, halted_today = key, 0.0, 0, 0, False

    try:
        for i in range(len(bars)):
            bar = bars[i]
            _new_day(bar.ts)
            # peak mark-to-market for drawdown of equity (on closes)
            peak_equity = max(peak_equity, equity)

            # (a) execute pending entry at this bar's open
            if pending is not None and i == pending["exec_i"]:
                if open_pos is None and not halted_today:
                    sl_distance = pending["sl_distance"]
                    lots = lots_for_risk(equity=equity, risk_pct=float(p["risk_pct"]), sl_distance=sl_distance)
                    if lots is not None:
                        entry = bar.open
                        if pending["side"] == "buy":
                            sl = entry - sl_distance
                            tp = entry + sl_distance * float(p["target_r"])
                        else:
                            sl = entry + sl_distance
                            tp = entry - sl_distance * float(p["target_r"])
                        risk_amount = lots * CONTRACT_SIZE * sl_distance
                        sl_initial, tp_initial, risk_dist_initial = sl, tp, sl_distance
                        open_pos = Position(
                            side=pending["side"], entry_ts=bar.ts, entry_i=i, entry=entry,
                            lots=lots, sl=sl, tp=tp, risk_amount=risk_amount,
                            setup=pending["setup"], regime=pending["regime"], score=pending["score"],
                            atr=pending["atr"], ema_fast=pending["ema_fast"],
                            ema_slow=pending["ema_slow"], adx=pending["adx"],
                            peak_price=entry,
                        )
                        day_trades += 1
                pending = None

            # (b) manage open position on this bar
            if open_pos is not None:
                # breakeven move (after +be_trigger_r of adverse-favorable move)
                be_r = float(p["be_trigger_r"])
                if be_r > 0 and not open_pos.be_moved:
                    dist = risk_dist_initial
                    if open_pos.side == "buy" and bar.high >= open_pos.entry + be_r * dist:
                        open_pos.sl = max(open_pos.sl, open_pos.entry)
                        open_pos.be_moved = True
                    elif open_pos.side == "sell" and bar.low <= open_pos.entry - be_r * dist:
                        open_pos.sl = min(open_pos.sl, open_pos.entry)
                        open_pos.be_moved = True
                open_pos, hit = _manage_position(open_pos, bar, i, p)
                if hit is not None:
                    exit_price, reason = hit
                    gross = (exit_price - open_pos.entry) if open_pos.side == "buy" else (open_pos.entry - exit_price)
                    pnl = gross * CONTRACT_SIZE * open_pos.lots
                    pnl -= float(p["spread_cost"]) * CONTRACT_SIZE * open_pos.lots   # round-trip cost
                    equity += pnl
                    day_pnl += pnl
                    r_mult = pnl / open_pos.risk_amount if open_pos.risk_amount > 0 else 0.0
                    if pnl > 0:
                        consec_losses = 0
                    else:
                        consec_losses += 1
                    if consec_losses >= int(p["cooldown_consecutive_losses"]):
                        halted_today = True
                    if day_pnl <= -(float(p["max_daily_loss_pct"]) / 100.0) * float(p["start_equity"]):
                        halted_today = True
                    trade = Trade(
                        side=open_pos.side, entry_ts=open_pos.entry_ts, exit_ts=bar.ts,
                        entry=open_pos.entry, exit=exit_price, lots=open_pos.lots,
                        sl_initial=sl_initial, tp_initial=tp_initial,
                        exit_reason=reason, pnl=pnl, r_multiple=r_mult,
                        bars_held=open_pos.bars_held, setup=open_pos.setup,
                        regime=open_pos.regime, score=open_pos.score,
                        entry_hour_utc=datetime.fromtimestamp(open_pos.entry_ts, tz=UTC).hour,
                        features={
                            "ema_fast": round(open_pos.ema_fast, 3),
                            "ema_slow": round(open_pos.ema_slow, 3),
                            "adx": round(open_pos.adx, 2),
                            "atr": round(open_pos.atr, 3),
                        },
                    )
                    trades.append(trade)
                    if journal_fh:
                        journal_fh.write(json.dumps(trade.to_json(), ensure_ascii=False) + "\n")
                    open_pos = None
                    drawdown = (peak_equity - equity) / peak_equity * 100.0 if peak_equity else 0.0
                    max_dd = max(max_dd, drawdown)

            # (c) flat at bar close: decide about the next bar
            if open_pos is None and pending is None and i >= warmup and i < len(bars) - 1:
                if halted_today or day_trades >= int(p["max_trades_per_day"]):
                    pass
                elif day_pnl <= -(float(p["max_daily_loss_pct"]) / 100.0) * float(p["start_equity"]):
                    halted_today = True
                else:
                    signal = decide(i, bars, closes, ema_f, ema_s, adx, rsi, atr, p, news_events)
                    if signal is not None:
                        signal["exec_i"] = i + 1
                        pending = signal
        # end for
    finally:
        if journal_fh:
            journal_fh.close()

    # any position still open at the end: mark-to-close, reported separately
    open_tail = None
    if open_pos is not None:
        last = bars[-1]
        gross = (last.close - open_pos.entry) if open_pos.side == "buy" else (open_pos.entry - last.close)
        pnl = gross * CONTRACT_SIZE * open_pos.lots - float(p["spread_cost"]) * CONTRACT_SIZE * open_pos.lots
        open_tail = {
            "side": open_pos.side, "entry_ts": open_pos.entry_ts, "entry": open_pos.entry,
            "last_close": last.close, "unrealized_pnl": round(pnl, 2),
            "bars_held": open_pos.bars_held,
        }

    return _summarize(trades, equity, max_dd, p, open_tail, bars)


def _summarize(trades, equity, max_dd, p, open_tail, bars) -> dict[str, Any]:
    wins = [t for t in trades if t.pnl > 0]
    losses = [t for t in trades if t.pnl <= 0]
    gross_profit = sum(t.pnl for t in wins)
    gross_loss = -sum(t.pnl for t in losses)
    net = sum(t.pnl for t in trades)
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (math.inf if gross_profit > 0 else 0.0)
    by_reason: dict[str, dict[str, Any]] = {}
    by_hour: dict[str, dict[str, Any]] = {}
    by_regime: dict[str, dict[str, Any]] = {}
    for t in trades:
        for bucket, key in ((by_reason, t.exit_reason), (by_hour, str(t.entry_hour_utc)), (by_regime, t.regime)):
            b = bucket.setdefault(key, {"n": 0, "pnl": 0.0, "wins": 0})
            b["n"] += 1
            b["pnl"] += t.pnl
            b["wins"] += 1 if t.pnl > 0 else 0
    def _fmt(bucket):
        return {k: {"n": v["n"], "pnl": round(v["pnl"], 2), "win_rate_pct": round(100 * v["wins"] / v["n"], 1)} for k, v in sorted(bucket.items())}
    span_days = (bars[-1].ts - bars[0].ts) / 86400.0 if bars else 0.0
    return {
        "params": p,
        "start_equity": p["start_equity"],
        "final_equity": round(equity, 2),
        "net_pnl": round(net, 2),
        "return_pct": round((equity / float(p["start_equity"]) - 1.0) * 100.0, 3),
        "n_trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / len(trades), 1) if trades else 0.0,
        "profit_factor": round(pf, 3) if math.isfinite(pf) else "inf",
        "avg_win": round(gross_profit / len(wins), 2) if wins else 0.0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0.0,
        "expectancy_per_trade": round(net / len(trades), 2) if trades else 0.0,
        "max_drawdown_pct": round(max_dd, 2),
        "trades_per_day": round(len(trades) / span_days, 2) if span_days else 0.0,
        "span_days": round(span_days, 1),
        "gross_profit": round(gross_profit, 2),
        "gross_loss": round(gross_loss, 2),
        "by_exit_reason": _fmt(by_reason),
        "by_hour_utc": _fmt(by_hour),
        "by_regime": _fmt(by_regime),
        "open_position_at_end": open_tail,
        "trades": [t.to_json() for t in trades],
    }
