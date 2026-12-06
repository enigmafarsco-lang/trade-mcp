"""Tick-driven causal paper replay: true bid/ask fills, no intra-bar guessing.

Companion to :mod:`trade_mcp.ai_trader`.  The M1 engine replays OHLC bars and
must resolve stop/target ambiguity inside a bar with a worst-case rule.  This
module instead consumes second-level (or finer) ticks and knows the *actual
order in which prices moved*, so:

* a buy is entered at the ASK and closed at the BID, a sell vice versa;
* the daily break/session/news gates are evaluated on the tick clock;
* bar-based indicators (EMA/ADX/ER/ATR) are still computed only on *closed*
  M1 bars built from the tick stream (mid prices), exactly as before;
* a decision at the close of minute k is executable only at the first tick
  of minute k+1 — never before it.

Input contract (strict, auto-detected):

JSONL, one tick per line, JSON object with:

* a timestamp field, one of: ``ts``, ``time``, ``timestamp``, ``datetime``,
  ``t`` — numeric epoch (seconds/ms/us, auto-scaled) or an ISO/parseable
  string.  Naive strings are interpreted as UTC unless ``naive_tz`` is given;
* prices: either ``bid`` & ``ask``, or a single ``price``/``last`` field
  (then spread is 0 and the report flags ``synthetic_spread: true``);
* optional ``volume`` (ignored for decisions; recorded in stats).

Timestamps must be non-decreasing.  Any line that violates these rules raises
``DataError`` with its line number.  The loader streams — a 113 MB file never
enters memory.

Exit model (per tick, in order):

1. stop:  buy closes at ``bid`` if ``bid <= sl`` (may be worse than the
   stop: slippage is recorded, never clamped);
2. target: buy closes at ``tp`` if ``bid >= tp`` (a resting limit);
   short side mirrored with ``ask``;
3. flatten flag from the daily-break/max-hold/efficiency rules is executed at
   the *next* tick at its executable price;
4. breakeven + ATR trail are applied only at M1 bar closes.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .ai_trader import (
    CONTRACT_SIZE,
    UTC,
    Bar,
    DataError,
    Position,
    decide,
    in_daily_break,
    in_session,
    lots_for_risk,
    normalize_params,
)


@dataclass
class Tick:
    ts: float          # epoch seconds, fractional allowed
    bid: float
    ask: float
    synthetic: bool = False   # True when loaded from a single price field (spread == 0)

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2.0


_TS_KEYS = ("ts", "time", "timestamp", "datetime", "t")
_BID_KEYS = ("bid", "bid_price", "bidprice", "b")
_ASK_KEYS = ("ask", "ask_price", "askprice", "a")
_PRICE_KEYS = ("price", "last", "trade", "close")
_STRING_FORMATS = (
    "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    "%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
    "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
)


def _first(obj: dict, keys) -> tuple[str | None, Any]:
    for k in keys:
        if k in obj and obj[k] is not None:
            return k, obj[k]
    return None, None


def _parse_time_value(value: Any, naive_tz: str, lineno: int) -> float:
    if isinstance(value, bool):
        raise DataError(f"line {lineno}: timestamp must be a number or string, not bool")
    if isinstance(value, (int, float)):
        n = float(value)
        if not math.isfinite(n):
            raise DataError(f"line {lineno}: non-finite timestamp")
        if n >= 1e15:          # microseconds
            return n / 1e6
        if n >= 1e12:          # milliseconds
            return n / 1e3
        return n               # seconds
    text = str(value).strip()
    if not text:
        raise DataError(f"line {lineno}: empty timestamp")
    if text.endswith(("Z", "z")):
        text_iso = text[:-1] + "+00:00"
    else:
        text_iso = text
    try:
        dt = datetime.fromisoformat(text_iso)
    except ValueError:
        dt = None
        for fmt in _STRING_FORMATS:
            try:
                dt = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            raise DataError(f"line {lineno}: unparseable timestamp {value!r}") from None
    if dt.tzinfo is None:
        if not naive_tz:
            raise DataError(
                f"line {lineno}: naive timestamp {value!r} requires --naive-timezone (e.g. UTC)"
            )
        if naive_tz.upper() in {"UTC", "Z", "+00:00"}:
            dt = dt.replace(tzinfo=UTC)
        else:
            from datetime import timedelta
            from datetime import timezone as _tz

            sign = 1 if naive_tz[0] != "-" else -1
            hh, mm = naive_tz.lstrip("+-").split(":")
            dt = dt.replace(tzinfo=_tz(sign * timedelta(hours=int(hh), minutes=int(mm))))
    return dt.astimezone(UTC).timestamp()


def _parse_price(value: Any, lineno: int, field: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        raise DataError(f"line {lineno}: price {field!r} is not a number: {value!r}") from exc
    if not math.isfinite(v) or v <= 0:
        raise DataError(f"line {lineno}: price {field!r} must be a positive finite number")
    return v


def iter_ticks(
    path: str | Path,
    *,
    naive_tz: str = "UTC",
    max_ticks: int | None = None,
    start_ts: float | None = None,
    end_ts: float | None = None,
) -> Iterator[tuple[int, float, Tick]]:
    """Yield (line_no, epoch_seconds, Tick).  Streams; never loads the file."""
    last_ts: float | None = None
    emitted = 0
    with open(path, encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            if max_ticks is not None and emitted >= max_ticks:
                return
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DataError(f"line {lineno}: invalid JSON: {exc}") from exc
            if not isinstance(obj, dict):
                raise DataError(f"line {lineno}: expected a JSON object, got {type(obj).__name__}")

            _, ts_raw = _first(obj, _TS_KEYS)
            if ts_raw is None:
                raise DataError(
                    f"line {lineno}: no timestamp field (looked for {', '.join(_TS_KEYS)}); "
                    f"found keys: {', '.join(sorted(obj)[:12])}"
                )
            ts = _parse_time_value(ts_raw, naive_tz, lineno)

            _, bid_raw = _first(obj, _BID_KEYS)
            _, ask_raw = _first(obj, _ASK_KEYS)
            if bid_raw is not None and ask_raw is not None:
                bid = _parse_price(bid_raw, lineno, "bid")
                ask = _parse_price(ask_raw, lineno, "ask")
                synthetic = False
                if bid > ask * (1.0 + 1e-9):
                    raise DataError(f"line {lineno}: bid {bid} > ask {ask}")
            else:
                _, px_raw = _first(obj, _PRICE_KEYS)
                if px_raw is None:
                    raise DataError(
                        f"line {lineno}: no bid/ask pair and no single price field "
                        f"(looked for {', '.join(_PRICE_KEYS)}); found keys: {', '.join(sorted(obj)[:12])}"
                    )
                bid = ask = _parse_price(px_raw, lineno, "price")
                synthetic = True

            if last_ts is not None and ts < last_ts - 1e-9:
                raise DataError(
                    f"line {lineno}: ticks out of order ({datetime.fromtimestamp(ts, tz=UTC).isoformat()} "
                    f"< previous)"
                )
            last_ts = ts
            if start_ts is not None and ts < start_ts:
                continue
            if end_ts is not None and ts >= end_ts:
                continue
            emitted += 1
            yield lineno, ts, Tick(ts=ts, bid=bid, ask=ask, synthetic=synthetic)


def probe_tick_file(path: str | Path, *, naive_tz: str = "UTC") -> dict[str, Any]:
    """Read the first parseable tick + basic stats without loading the file."""
    for lineno, ts, tick in iter_ticks(path, naive_tz=naive_tz, max_ticks=1):
        return {
            "ok": True,
            "first_line": lineno,
            "first_ts_utc": datetime.fromtimestamp(ts, tz=UTC).isoformat(),
            "bid": tick.bid,
            "ask": tick.ask,
            "synthetic_spread": tick.synthetic,
        }
    raise DataError("file contains no ticks")


# --------------------------------------------------------------------------- #
# Incremental indicators (must match trade_mcp.ai_trader batch math exactly)
# --------------------------------------------------------------------------- #

class LiveFeatures:
    """Streaming EMA/ATR/RSI/ADX over closed M1 bars, numerically identical
    to the batch implementations in ai_trader.py (verified by tests)."""

    def __init__(self, ema_fast: int, ema_slow: int, atr_period: int, adx_period: int, rsi_period: int = 14):
        self.ema_fast_p = ema_fast
        self.ema_slow_p = ema_slow
        self.atr_p = atr_period
        self.adx_p = adx_period
        self.rsi_p = rsi_period
        self.i = -1
        self.prev_close: float | None = None
        # EMA state
        self._ema_f: float | None = None
        self._ema_s: float | None = None
        # ATR (Wilder)
        self._atr_sum = 0.0
        self._atr: float | None = None
        # RSI (Wilder)
        self._rsi_gain = 0.0
        self._rsi_loss = 0.0
        self._rsi_avg_gain: float | None = None
        self._rsi_avg_loss: float | None = None
        # ADX (Wilder) — independent accumulators, keyed on adx_period
        self._tr_sum = 0.0
        self._plus_dm_sum = 0.0
        self._minus_dm_sum = 0.0
        self._str: float | None = None
        self._spdm: float | None = None
        self._smdm: float | None = None
        self._dx_list: list[float] = []
        self._adx: float | None = None
        # public series (index-aligned with bars)
        self.bars: list[Bar] = []
        self.ema_f: list[float] = []
        self.ema_s: list[float] = []
        self.atr: list[float | None] = []
        self.adx: list[float | None] = []
        self.rsi: list[float | None] = []

    def add(self, bar: Bar) -> None:
        self.i += 1
        i = self.i
        self.bars.append(bar)

        # ---- EMA (incremental, same seeding as the batch version)
        if self._ema_f is None:
            self._ema_f = self._ema_s = bar.close
        else:
            kf = 2.0 / (self.ema_fast_p + 1.0)
            ks = 2.0 / (self.ema_slow_p + 1.0)
            self._ema_f = bar.close * kf + self._ema_f * (1.0 - kf)
            self._ema_s = bar.close * ks + self._ema_s * (1.0 - ks)
        self.ema_f.append(self._ema_f)
        self.ema_s.append(self._ema_s)

        # ---- True range (used by both ATR and ADX)
        if i == 0:
            tr = bar.high - bar.low
        else:
            pc = self.prev_close
            tr = max(bar.high - bar.low, abs(bar.high - pc), abs(bar.low - pc))

        # ---- ATR (Wilder)
        if i < self.atr_p:
            self._atr_sum += tr
            if i == self.atr_p - 1:
                self._atr = self._atr_sum / self.atr_p
                self.atr.append(self._atr)
            else:
                self.atr.append(None)
        else:
            self._atr = (self._atr * (self.atr_p - 1) + tr) / self.atr_p
            self.atr.append(self._atr)

        # ---- RSI (Wilder)
        if i == 0:
            self.rsi.append(None)
        else:
            d = bar.close - self.prev_close
            gain, loss = max(d, 0.0), max(-d, 0.0)
            if i <= self.rsi_p:
                self._rsi_gain += gain
                self._rsi_loss += loss
                if i == self.rsi_p:
                    self._rsi_avg_gain = self._rsi_gain / self.rsi_p
                    self._rsi_avg_loss = self._rsi_loss / self.rsi_p
                    self.rsi.append(self._rsi_value())
                else:
                    self.rsi.append(None)
            else:
                self._rsi_avg_gain = (self._rsi_avg_gain * (self.rsi_p - 1) + gain) / self.rsi_p
                self._rsi_avg_loss = (self._rsi_avg_loss * (self.rsi_p - 1) + loss) / self.rsi_p
                self.rsi.append(self._rsi_value())

        # ---- ADX (Wilder), mirroring adx_wilder exactly
        if i == 0:
            plus_dm = minus_dm = tr_i = 0.0
        else:
            up = bar.high - self.bars[i - 1].high
            down = self.bars[i - 1].low - bar.low
            plus_dm = up if up > down and up > 0 else 0.0
            minus_dm = down if down > up and down > 0 else 0.0
            pc = self.prev_close
            tr_i = max(bar.high - bar.low, abs(bar.high - pc), abs(bar.low - pc))
        if 1 <= i <= self.adx_p:
            self._tr_sum += tr_i
            self._plus_dm_sum += plus_dm
            self._minus_dm_sum += minus_dm
            self.adx.append(None)
        elif i == self.adx_p + 1:
            self._str = self._tr_sum - self._tr_sum / self.adx_p + tr_i
            self._spdm = self._plus_dm_sum - self._plus_dm_sum / self.adx_p + plus_dm
            self._smdm = self._minus_dm_sum - self._minus_dm_sum / self.adx_p + minus_dm
            self._adx_step(i)
        elif i > self.adx_p + 1:
            self._str = self._str - self._str / self.adx_p + tr_i
            self._spdm = self._spdm - self._spdm / self.adx_p + plus_dm
            self._smdm = self._smdm - self._smdm / self.adx_p + minus_dm
            self._adx_step(i)
        else:
            self.adx.append(None)

        self.prev_close = bar.close

    def _rsi_value(self) -> float:
        if self._rsi_avg_loss == 0:
            return 100.0
        return 100.0 - 100.0 / (1.0 + self._rsi_avg_gain / self._rsi_avg_loss)

    def _adx_step(self, i: int) -> None:
        dx = None
        if self._str is not None and self._str > 0:
            pdi = 100.0 * self._spdm / self._str
            mdi = 100.0 * self._smdm / self._str
            denom = pdi + mdi
            if denom > 0:
                dx = 100.0 * abs(pdi - mdi) / denom
        if dx is None:
            self.adx.append(None)
            return
        self._dx_list.append(dx)
        period = self.adx_p
        if len(self._dx_list) < period:
            self.adx.append(None)
            return
        if len(self._dx_list) == period:
            self._adx = sum(self._dx_list) / period
            self.adx.append(self._adx)
            return
        self._adx = (self._adx * (period - 1) + dx) / period
        self.adx.append(self._adx)


# --------------------------------------------------------------------------- #
# Bar construction + main loop
# --------------------------------------------------------------------------- #

def _bucket_key(ts: float) -> int:
    return int(ts) // 60


def _close_bar(key: int, o: float, h: float, lo: float, c: float) -> Bar:
    return Bar(ts=key * 60, open=o, high=h, low=lo, close=c)


def _executable(pos: Position, tick: Tick) -> float:
    """Price at which the open position closes on this tick."""
    return tick.bid if pos.side == "buy" else tick.ask


def _entry_price(side: str, tick: Tick) -> float:
    return tick.ask if side == "buy" else tick.bid


def run_tick_backtest(
    ticks: Iterable[tuple[int, float, Tick]],
    params: dict[str, Any],
    news_events: list[dict[str, Any]] | None = None,
    journal_path: str | Path | None = None,
) -> dict[str, Any]:
    """Replay a tick stream through the multi-layer agent.

    ``ticks`` is the iterable produced by :func:`iter_ticks`.  Decision bars
    are M1 bars built from the tick stream itself (mid prices).  Returns the
    same report shape as :func:`trade_mcp.ai_trader.run_backtest` plus tick
    statistics.
    """
    p = normalize_params(params)
    news_events = news_events or []

    feats = LiveFeatures(
        int(p["ema_fast"]), int(p["ema_slow"]), int(p["atr_period"]), int(p["adx_period"]), 14,
    )
    warmup = max(int(p["ema_slow"]), 2 * int(p["adx_period"]) + 2, int(p["breakout_lookback"])) + 1

    equity = float(p["start_equity"])
    peak_equity = equity
    max_dd = 0.0
    trades: list[dict[str, Any]] = []
    journal_fh = open(journal_path, "a", encoding="utf-8") if journal_path else None  # noqa: SIM115

    # live bucket state
    cur_key: int | None = None
    o = h = lo = c = 0.0

    # decision state
    pending: dict[str, Any] | None = None     # signal waiting for next minute's first tick
    open_pos: Position | None = None
    pos_risk_dist = 0.0
    pos_sl_initial = 0.0
    pos_tp_initial = 0.0
    pos_entry_spread = 0.0

    # day accounting
    day_key: str | None = None
    day_pnl = 0.0
    day_trades = 0
    consec_losses = 0
    halted_today = False

    # stats
    tick_count = 0
    spread_sum = 0.0
    spread_max = 0.0
    spread_synthetic = False
    first_ts: float | None = None
    last_ts: float | None = None

    def _new_day(ts: float) -> None:
        nonlocal day_key, day_pnl, day_trades, consec_losses, halted_today
        key = datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")
        if key != day_key:
            day_key, day_pnl, day_trades, consec_losses, halted_today = key, 0.0, 0, 0, False

    def _close_trade(pos: Position, exit_price: float, reason: str, tick: Tick) -> None:
        nonlocal equity, day_pnl, consec_losses, halted_today, max_dd, open_pos
        gross = (exit_price - pos.entry) if pos.side == "buy" else (pos.entry - exit_price)
        pnl = gross * CONTRACT_SIZE * pos.lots          # bid/ask already embedded: no extra cost
        equity += pnl
        day_pnl += pnl
        r_mult = pnl / pos.risk_amount if pos.risk_amount > 0 else 0.0
        if pnl > 0:
            consec_losses = 0
        else:
            consec_losses += 1
        if consec_losses >= int(p["cooldown_consecutive_losses"]):
            halted_today = True
        if day_pnl <= -(float(p["max_daily_loss_pct"]) / 100.0) * float(p["start_equity"]):
            halted_today = True
        slippage = None
        if reason in {"stop", "gap_stop"}:
            slippage = (pos.sl - exit_price) if pos.side == "buy" else (exit_price - pos.sl)
        trade = {
            "side": pos.side,
            "entry_ts": pos.entry_ts,
            "exit_ts": round(tick.ts, 3),
            "entry": round(pos.entry, 2),
            "exit": round(exit_price, 2),
            "lots": round(pos.lots, 2),
            "sl_initial": round(pos_sl_initial, 2),
            "tp_initial": round(pos_tp_initial, 2),
            "exit_reason": reason,
            "pnl": round(pnl, 2),
            "r_multiple": round(r_mult, 3),
            "bars_held": pos.bars_held,
            "setup": pos.setup,
            "regime": pos.regime,
            "score": round(pos.score, 1),
            "entry_hour_utc": datetime.fromtimestamp(pos.entry_ts, tz=UTC).hour,
            "entry_spread": round(pos_entry_spread, 3),
            "stop_slippage_price": round(slippage, 3) if slippage is not None else None,
        }
        trades.append(trade)
        if journal_fh:
            journal_fh.write(json.dumps(trade, ensure_ascii=False) + "\n")
        open_pos = None
        peak_equity_local = max(peak_equity, equity)
        if peak_equity_local > 0:
            max_dd = max(max_dd, (peak_equity_local - equity) / peak_equity_local * 100.0)

    def _finish_bar(bar: Bar) -> None:
        """Close the current M1 bucket: update indicators, manage BE/trail, decide."""
        nonlocal open_pos, pending
        feats.add(bar)   # populates feats.bars + ema_f/ema_s/atr/adx/rsi, index-aligned
        bars = feats.bars
        i = len(bars) - 1
        bar = bars[i]
        closes = [b.close for b in bars]
        atr = feats.atr
        adx = feats.adx
        rsi = feats.rsi
        ema_f = feats.ema_f
        ema_s = feats.ema_s

        if open_pos is not None:
            open_pos.bars_held += 1
            be_r = float(p["be_trigger_r"])
            if be_r > 0 and not open_pos.be_moved:
                if open_pos.side == "buy" and bar.high >= open_pos.entry + be_r * pos_risk_dist:
                    open_pos.sl = max(open_pos.sl, open_pos.entry)
                    open_pos.be_moved = True
                elif open_pos.side == "sell" and bar.low <= open_pos.entry - be_r * pos_risk_dist:
                    open_pos.sl = min(open_pos.sl, open_pos.entry)
                    open_pos.be_moved = True
            trail = float(p["trail_atr_mult"])
            atr_now = atr[-1]
            if trail > 0 and atr_now:
                if open_pos.side == "buy" and open_pos.peak_price > open_pos.entry:
                    open_pos.sl = max(open_pos.sl, open_pos.peak_price - trail * atr_now)
                elif open_pos.side == "sell" and open_pos.peak_price < open_pos.entry:
                    open_pos.sl = min(open_pos.sl, open_pos.peak_price + trail * atr_now)
            reason = None
            if open_pos.bars_held >= int(p["max_hold_bars"]):
                reason = "time"
            elif bool(p["flat_before_break"]) and in_daily_break(bar.ts, p):
                reason = "daily_break"
            if reason:
                pending_flatten[0] = reason     # executed at next tick
        elif pending is None and i >= warmup - 1:
            ts = bar.ts
            if (
                not in_daily_break(ts, p)
                and in_session(ts, p)
                and not halted_today
                and day_trades < int(p["max_trades_per_day"])
            ):
                    sig = decide(i, bars, closes, ema_f, ema_s, adx, rsi, atr, p, news_events)
                    if sig is not None:
                        sig["exec_minute"] = _bucket_key(ts) + 1
                        pending = sig

    pending_flatten: list[str | None] = [None]

    try:
        for _lineno, ts, tick in ticks:
            tick_count += 1
            if first_ts is None:
                first_ts = ts
            last_ts = ts
            spread = tick.ask - tick.bid
            spread_sum += spread
            if spread > spread_max:
                spread_max = spread
            if tick.synthetic:
                spread_synthetic = True
            _new_day(ts)
            peak_equity = max(peak_equity, equity)
            minute = _bucket_key(ts)

            # 1) minute boundary: close the previous bar first
            if cur_key is not None and minute != cur_key:
                _finish_bar(_close_bar(cur_key, o, h, lo, c))
                cur_key = None
            if cur_key is None:
                cur_key, o, h, lo, c = minute, tick.mid, tick.mid, tick.mid, tick.mid

            # 2) flatten pending from bar-close rules (time/daily break)
            if pending_flatten[0] is not None and open_pos is not None:
                _close_trade(open_pos, _executable(open_pos, tick), pending_flatten[0], tick)
                pending_flatten[0] = None
                open_pos = None

            # 3) manage open position at this tick (stops/targets are per-tick)
            if open_pos is not None:
                if open_pos.side == "buy":
                    open_pos.peak_price = max(open_pos.peak_price, tick.bid)
                    if tick.bid <= open_pos.sl:
                        reason = "gap_stop" if tick.bid < open_pos.sl else "stop"
                        _close_trade(open_pos, tick.bid, reason, tick)
                        open_pos = None
                    elif tick.bid >= open_pos.tp:
                        _close_trade(open_pos, open_pos.tp, "target", tick)
                        open_pos = None
                else:
                    open_pos.peak_price = min(open_pos.peak_price, tick.ask)
                    if tick.ask >= open_pos.sl:
                        reason = "gap_stop" if tick.ask > open_pos.sl else "stop"
                        _close_trade(open_pos, tick.ask, reason, tick)
                        open_pos = None
                    elif tick.ask <= open_pos.tp:
                        _close_trade(open_pos, open_pos.tp, "target", tick)
                        open_pos = None

            # 4) fill a pending entry at this tick (it is the first tick of the target minute)
            if pending is not None and open_pos is None and minute >= pending["exec_minute"]:
                if not halted_today:
                    sl_distance = pending["sl_distance"]
                    lots = lots_for_risk(equity=equity, risk_pct=float(p["risk_pct"]), sl_distance=sl_distance)
                    if lots is not None:
                        side = pending["side"]
                        entry = _entry_price(side, tick)
                        if side == "buy":
                            sl = entry - sl_distance
                            tp = entry + sl_distance * float(p["target_r"])
                        else:
                            sl = entry + sl_distance
                            tp = entry - sl_distance * float(p["target_r"])
                        risk_amount = lots * CONTRACT_SIZE * sl_distance
                        pos_sl_initial, pos_tp_initial, pos_risk_dist = sl, tp, sl_distance
                        pos_entry_spread = spread
                        open_pos = Position(
                            side=side, entry_ts=int(ts), entry_i=len(feats.bars) - 1, entry=entry,
                            lots=lots, sl=sl, tp=tp, risk_amount=risk_amount,
                            setup=pending["setup"], regime=pending["regime"],
                            score=pending["score"], atr=pending["atr"],
                            ema_fast=pending["ema_fast"], ema_slow=pending["ema_slow"],
                            adx=pending["adx"], peak_price=entry,
                        )
                        day_trades += 1
                pending = None

            # 5) update the live bucket
            h = max(h, tick.mid)
            lo = min(lo, tick.mid)
            c = tick.mid

        # flush the last bar
        if cur_key is not None:
            _finish_bar(_close_bar(cur_key, o, h, lo, c))
    finally:
        if journal_fh:
            journal_fh.close()

    open_tail = None
    if open_pos is not None:
        # mark the leftover position as still open; no exit quote exists yet
        open_tail = {
            "side": open_pos.side,
            "entry_ts": open_pos.entry_ts,
            "entry": open_pos.entry,
            "unrealized_note": "position still open at end of tick stream; not marked (no exit quote)",
            "bars_held": open_pos.bars_held,
        }

    return _summarize_ticks(trades, equity, max_dd, p, open_tail, feats.bars, tick_count,
                            spread_sum, spread_max, spread_synthetic, first_ts, last_ts)


def _summarize_ticks(trades, equity, max_dd, p, open_tail, bars, tick_count,
                     spread_sum, spread_max, spread_synthetic, first_ts, last_ts) -> dict[str, Any]:
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gross_profit = sum(t["pnl"] for t in wins)
    gross_loss = -sum(t["pnl"] for t in losses)
    net = sum(t["pnl"] for t in trades)
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (math.inf if gross_profit > 0 else 0.0)
    avg_spread = spread_sum / tick_count if tick_count else 0.0
    span_days = ((last_ts - first_ts) / 86400.0) if (first_ts and last_ts) else 0.0
    by_reason: dict[str, dict[str, Any]] = {}
    for t in trades:
        b = by_reason.setdefault(t["exit_reason"], {"n": 0, "pnl": 0.0, "wins": 0})
        b["n"] += 1
        b["pnl"] += t["pnl"]
        b["wins"] += 1 if t["pnl"] > 0 else 0
    by_reason_fmt = {k: {"n": v["n"], "pnl": round(v["pnl"], 2),
                         "win_rate_pct": round(100 * v["wins"] / v["n"], 1)} for k, v in sorted(by_reason.items())}
    return {
        "mode": "ticks",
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
        "span_days": round(span_days, 2),
        "tick_count": tick_count,
        "bars_built": len(bars),
        "avg_spread_price": round(avg_spread, 5),
        "max_spread_price": round(spread_max, 5),
        "synthetic_spread": spread_synthetic,
        "by_exit_reason": by_reason_fmt,
        "open_position_at_end": open_tail,
        "trades": trades,
    }
