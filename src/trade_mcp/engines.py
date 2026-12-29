"""Four rule-based gold (XAUUSD) engines + an offline bar backtester.

Mirrors the Pine Script v5 "Multi-Model Trading Engine" discussed in chat:

1. ``ema_scalp``  - EMA10/EMA20 trend + pullback to EMA10 with close back above/below.
2. ``rsi2``       - Connors RSI(2) pullback filtered by SMA200.
3. ``vwap_ema``   - close crossing VWAP while on the right side of EMA20.
4. ``momentum``   - ROC(10) breakout in % with EMA20 side filter.

Design rules (see AGENTS.md):
- Indicators come from ``indicators.py``; nothing here is a new formula for the server.
- No lookahead: a signal computed on bar ``i`` (closed) fills at the OPEN of bar ``i+1``.
- Stop and target are ATR based, same as the Pine script (SL = 1.5 ATR, TP = 2 x SL).
- If stop and target are both touched inside one bar, the stop is assumed first
  (pessimistic).
- A flat spread cost is charged per round trip. The CSV has no spread column.
- Offline only. Output is research, not a trading recommendation.
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import indicators as ind

TF_STEPS = {"M1": 60, "M2": 120, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}
ENGINES = ("ema_scalp", "rsi2", "vwap_ema", "momentum")


# --------------------------------------------------------------------- data
@dataclass(frozen=True)
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float


def load_m1_csv(path: str | Path) -> list[Bar]:
    """Load the ``split_datetime_export`` M1 CSV used in ``datasets/``.

    Header: ``ts,datetime,open,high,low,close,`` where the ``datetime`` column is really
    two display fields (date, clock) so each row has seven fields. ``ts`` is the
    authoritative epoch-second UTC timestamp; the display date/time fields are ignored.
    """
    bars: list[Bar] = []
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        next(reader)  # header
        for row in reader:
            # ts,date,time,open,high,low,close  (date and time are display-only)
            if len(row) < 7 or not row[0].strip():
                continue
            bars.append(
                Bar(
                    ts=int(float(row[0])),
                    open=float(row[3]),
                    high=float(row[4]),
                    low=float(row[5]),
                    close=float(row[6]),
                )
            )
    bars.sort(key=lambda b: b.ts)
    return bars


def resample(m1: list[Bar], timeframe: str) -> list[Bar]:
    """Aggregate M1 bars into ``timeframe`` bars aligned to epoch multiples."""
    step = TF_STEPS.get(timeframe.upper())
    if step is None:
        raise ValueError(f"unknown timeframe '{timeframe}'")
    if step == 60:
        return list(m1)
    out: list[Bar] = []
    cur_key: int | None = None
    o = h = lo = c = 0.0
    start_ts = 0
    for b in m1:
        key = b.ts // step
        if key != cur_key:
            if cur_key is not None:
                out.append(Bar(start_ts, o, h, lo, c))
            cur_key = key
            start_ts = key * step
            o, h, lo, c = b.open, b.high, b.low, b.close
        else:
            h = max(h, b.high)
            lo = min(lo, b.low)
            c = b.close
    if cur_key is not None:
        out.append(Bar(start_ts, o, h, lo, c))
    return out


# ---------------------------------------------------------------- indicators
def _daily_vwap(bars: list[Bar]) -> list[float | None]:
    """Session VWAP anchored at 00:00 UTC.

    The CSV has no volume, so each bar counts as volume 1 and VWAP is the running mean
    of the typical price (H+L+C)/3 within the UTC day. Pine's ``ta.vwap`` uses real
    volume when present, so treat this as an approximation.
    """
    out: list[float | None] = []
    day = None
    pv = 0.0
    n = 0
    for b in bars:
        d = b.ts // 86400
        if d != day:
            day, pv, n = d, 0.0, 0
        n += 1
        pv += (b.high + b.low + b.close) / 3.0
        out.append(pv / n)
    return out


def _roc_pct(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    for i in range(period, len(values)):
        base = values[i - period]
        out[i] = (values[i] - base) / base * 100.0 if base else None
    return out


def _cross_over(a: list[float | None], b: list[float | None], i: int) -> bool:
    return (
        i >= 1
        and None not in (a[i], b[i], a[i - 1], b[i - 1])
        and a[i - 1] <= b[i - 1]
        and a[i] > b[i]
    )


def _cross_under(a: list[float | None], b: list[float | None], i: int) -> bool:
    return (
        i >= 1
        and None not in (a[i], b[i], a[i - 1], b[i - 1])
        and a[i - 1] >= b[i - 1]
        and a[i] < b[i]
    )


# ------------------------------------------------------------------- signals
def signals(bars: list[Bar], engine: str, roc_len: int = 10, roc_threshold: float = 0.15) -> list[int]:
    """Return a per-bar signal list: +1 long, -1 short, 0 none. Causal by construction."""
    if engine not in ENGINES:
        raise ValueError(f"unknown engine '{engine}'")
    closes = [b.close for b in bars]
    highs = [b.high for b in bars]
    lows = [b.low for b in bars]
    n = len(bars)
    sig = [0] * n

    if engine == "ema_scalp":
        e10 = ind.ema(closes, 10)
        e20 = ind.ema(closes, 20)
        for i in range(1, n):
            if None in (e10[i], e20[i], e10[i - 1]):
                continue
            if e10[i] > e20[i] and (lows[i - 1] <= e10[i - 1] or lows[i] <= e10[i]) and closes[i] > e10[i]:
                sig[i] = 1
            elif e10[i] < e20[i] and (highs[i - 1] >= e10[i - 1] or highs[i] >= e10[i]) and closes[i] < e10[i]:
                sig[i] = -1

    elif engine == "rsi2":
        rsi2 = ind.rsi(closes, 2)
        sma200 = ind.sma(closes, 200)
        for i in range(n):
            if sma200[i] is None or rsi2[i] is None:
                continue
            if closes[i] > sma200[i] and rsi2[i] < 10:
                sig[i] = 1
            elif closes[i] < sma200[i] and rsi2[i] > 90:
                sig[i] = -1

    elif engine == "vwap_ema":
        vwap = _daily_vwap(bars)
        e20 = ind.ema(closes, 20)
        for i in range(1, n):
            if e20[i] is None:
                continue
            if _cross_over(closes, vwap, i) and closes[i] > e20[i]:
                sig[i] = 1
            elif _cross_under(closes, vwap, i) and closes[i] < e20[i]:
                sig[i] = -1

    elif engine == "momentum":
        roc = _roc_pct(closes, roc_len)
        e20 = ind.ema(closes, 20)
        for i in range(n):
            if roc[i] is None or e20[i] is None:
                continue
            if roc[i] > roc_threshold and closes[i] > e20[i]:
                sig[i] = 1
            elif roc[i] < -roc_threshold and closes[i] < e20[i]:
                sig[i] = -1
    return sig


# ------------------------------------------------------------------ backtest
@dataclass
class Trade:
    side: str
    entry_ts: int
    entry: float
    exit_ts: int
    exit: float
    reason: str
    pnl: float  # price units (USD per 1 oz), spread already deducted


@dataclass
class Result:
    engine: str
    timeframe: str
    trades: list[Trade] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        pnls = [t.pnl for t in self.trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        gross_win = sum(wins)
        gross_loss = -sum(losses)
        equity = peak = max_dd = 0.0
        for p in pnls:
            equity += p
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
        n = len(pnls)
        return {
            "engine": self.engine,
            "timeframe": self.timeframe,
            "trades": n,
            "win_rate": round(len(wins) / n * 100, 2) if n else 0.0,
            "net_points": round(sum(pnls), 2),
            "avg_points": round(sum(pnls) / n, 3) if n else 0.0,
            "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else (math.inf if gross_win else 0.0),
            "max_drawdown_points": round(max_dd, 2),
            "usd_per_0.01lot_net": round(sum(pnls), 2),  # 0.01 lot = 1 oz on XAUUSD
        }

    def by_month(self) -> dict[str, dict[str, Any]]:
        groups: dict[str, list[float]] = defaultdict(list)
        for t in self.trades:
            key = datetime.fromtimestamp(t.entry_ts, tz=timezone.utc).strftime("%Y-%m")
            groups[key].append(t.pnl)
        out: dict[str, dict[str, Any]] = {}
        for key in sorted(groups):
            ps = groups[key]
            wins = sum(1 for p in ps if p > 0)
            out[key] = {"trades": len(ps), "win_rate": round(wins / len(ps) * 100, 1), "net_points": round(sum(ps), 2)}
        return out


def backtest(
    bars: list[Bar],
    engine: str,
    timeframe: str = "M5",
    *,
    sl_atr: float = 1.5,
    rr: float = 2.0,
    atr_period: int = 14,
    spread: float = 0.25,
    session_utc: tuple[int, int] | None = None,
    roc_len: int = 10,
    roc_threshold: float = 0.15,
) -> Result:
    """Simulate one engine on ``timeframe`` bars. One position at a time, like the Pine script."""
    tf_bars = resample(bars, timeframe)
    sig = signals(tf_bars, engine, roc_len=roc_len, roc_threshold=roc_threshold)
    atr = ind.atr([b.high for b in tf_bars], [b.low for b in tf_bars], [b.close for b in tf_bars], atr_period)
    res = Result(engine=engine, timeframe=timeframe.upper())
    n = len(tf_bars)
    i = 0
    while i < n - 1:
        s = sig[i]
        a = atr[i]
        if s == 0 or a is None:
            i += 1
            continue
        if session_utc is not None:
            hour = datetime.fromtimestamp(tf_bars[i].ts, tz=timezone.utc).hour
            if not (session_utc[0] <= hour < session_utc[1]):
                i += 1
                continue
        j0 = i + 1
        entry = tf_bars[j0].open
        sl_dist = sl_atr * a
        tp_dist = sl_dist * rr
        if s > 0:
            sl, tp = entry - sl_dist, entry + tp_dist
        else:
            sl, tp = entry + sl_dist, entry - tp_dist
        exit_px, reason, j_exit = tf_bars[-1].close, "end_of_data", n - 1
        for j in range(j0, n):
            b = tf_bars[j]
            if s > 0:
                if b.low <= sl:
                    exit_px, reason, j_exit = sl, "stop", j
                    break
                if b.high >= tp:
                    exit_px, reason, j_exit = tp, "target", j
                    break
            else:
                if b.high >= sl:
                    exit_px, reason, j_exit = sl, "stop", j
                    break
                if b.low <= tp:
                    exit_px, reason, j_exit = tp, "target", j
                    break
        gross = (exit_px - entry) if s > 0 else (entry - exit_px)
        res.trades.append(
            Trade(
                side="long" if s > 0 else "short",
                entry_ts=tf_bars[j0].ts,
                entry=round(entry, 2),
                exit_ts=tf_bars[j_exit].ts,
                exit=round(exit_px, 2),
                reason=reason,
                pnl=round(gross - spread, 4),
            )
        )
        i = j_exit + 1  # next signal only after this trade closes
    return res


def run_all(
    bars: list[Bar],
    timeframes: dict[str, str] | None = None,
    **kwargs: Any,
) -> list[dict[str, Any]]:
    """Run every engine on its default timeframe (see ``DEFAULT_TF``) and return summaries."""
    tfs = timeframes or DEFAULT_TF
    out = []
    for eng in ENGINES:
        out.append(backtest(bars, eng, tfs[eng], **kwargs).summary())
    return out


DEFAULT_TF = {"ema_scalp": "M5", "rsi2": "M15", "vwap_ema": "M5", "momentum": "M5"}
