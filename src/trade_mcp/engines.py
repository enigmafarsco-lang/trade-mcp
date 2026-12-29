"""Four rule-based gold (XAUUSD) engines + an offline bar backtester.

Mirrors the Pine Script v5 "Multi-Model Trading Engine":

1. ``ema_scalp``  - EMA10/EMA20 trend + pullback to EMA10 with close back on the trend side.
2. ``rsi2``       - Connors RSI(2) pullback filtered by SMA200.
3. ``vwap_ema``   - close crossing a session VWAP while on the right side of EMA20.
4. ``momentum``   - ROC(10) breakout with EMA20 side filter.

Optional refinements live in :class:`Options` and are all OFF by default, so the
default behaviour is the original Pine logic.

Execution rules (see AGENTS.md / docs/ENGINES.md):
- A signal on closed bar ``i`` fills at the OPEN of bar ``i+1`` (plus ``delay_bars``),
  or, with ``entry="stop"``, at the signal bar's high/low if price trades through it.
- Stop = ``sl_atr`` x ATR(14); target = ``rr`` x stop distance. One position at a time.
- If stop and target are both touched in one bar, the stop is assumed first.
- Spread is charged per round trip; ``slippage`` is charged per side on top.
- Offline research only. Not financial advice.
"""

from __future__ import annotations

import bisect
import csv
import math
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import indicators as ind

TF_STEPS = {"M1": 60, "M2": 120, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400}
ENGINES = ("ema_scalp", "rsi2", "vwap_ema", "momentum", "asian_sweep", "gradient_engine")
DEFAULT_TF = {"ema_scalp": "M5", "rsi2": "M15", "vwap_ema": "M5", "momentum": "M5", "asian_sweep": "M15", "gradient_engine": "M1"}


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

    Header ``ts,datetime,open,high,low,close,``; the ``datetime`` column is two display
    fields (date, clock), so each data row has seven fields. ``ts`` is the authoritative
    epoch-second UTC timestamp; the display fields are ignored.
    """
    import gzip

    bars: list[Bar] = []
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        next(reader)  # header
        for row in reader:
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


# ------------------------------------------------------------------- options
@dataclass(frozen=True)
class Options:
    """Optional refinements. Defaults reproduce the plain Pine logic."""

    session_utc: tuple[int, int] | None = None  # signal bar hour must be in [start, end)
    max_vwap_stretch_atr: float | None = None  # vwap_ema: block if |close-VWAP| > x*ATR
    ema200_tf: str | None = None  # vwap_ema: long only above EMA200 of this HTF, short below
    min_ema_gap_atr: float | None = None  # ema_scalp: block if |EMA10-EMA20| <= x*ATR
    min_body_spread: float | None = None  # all: trigger-bar body must be >= x*spread
    rsi2_exit: str = "none"  # rsi2: none | level | sma5 | time
    rsi2_exit_level: float = 70.0  # level mode: exit long above, short below 100-level
    time_stop_bars: int = 8  # time mode (any engine): exit at close after N bars
    momentum_norm: float | None = None  # momentum: use (close-close[k])/ATR >= x
    entry: str = "next_open"  # next_open | stop (buy above signal high / sell below low)
    delay_bars: int = 0  # extra bars of latency before the fill
    slippage: float = 0.0  # price units lost per side
    vwap_anchor_hour: int = 0  # vwap_ema: VWAP session resets at this UTC hour (0 or 22)
    momentum_trigger: str = "state"  # momentum: "state" (every bar above) | "cross" (first bar only)
    spread_model: str = "flat"  # "flat" | "session" (ASSUMED review matrix) | "measured" (2026 medians) | "measured25" (2025 medians)
    block_rollover: bool = False  # no new entries in 21:00-22:30 UTC
    grad_thr: float | None = None  # ema_scalp/momentum: require smoothed gradient / ATR beyond +-thr
    grad_n1: int = 20  # SMA length on price
    grad_g: int = 4  # gradient lookback (bars)
    grad_n2: int = 20  # SMA length on the gradient
    asian_end_hour: int = 6  # asian_sweep: range = bars with hour < this (UTC)
    london_hours: tuple[int, int] = (7, 12)  # asian_sweep: sweep may be reclaimed in this window
    grad_q: float = 0.70  # gradient_engine: trailing quantile of |G| used as threshold
    grad_win: int = 500  # gradient_engine: trailing window for that quantile (bars, excludes t)
    grad_exit: bool = False  # any engine: exit at close when the raw smoothed gradient turns against
    breakeven_r: float | None = None  # once MFE >= x*R, stop moves to entry + spread (risk-free after costs)
    trail_atr: float | None = None  # once MFE >= trail_start_r*R, stop trails the best price by x*ATR (never loosens)
    trail_start_r: float = 1.0
    be_cooldown_bars: int = 0  # after a breakeven exit (pnl <= 0), block the same direction for N bars


# Session spread matrix USED ONLY WHEN spread_model="session". These are assumptions taken
# from a review, not observed broker data. The CSV has no spread column.
def session_spread(ts: int) -> float:
    hour = datetime.fromtimestamp(ts, tz=timezone.utc).hour
    if 7 <= hour < 17:
        return 0.25
    if 17 <= hour < 22:
        return 0.30
    return 0.50  # 22:00-07:00 UTC (Asia; rollover 21:00-22:30 is blocked separately)


# Median ask-bid per session from the Dukascopy tick feed (scripts/spread_stats.py), by year.
MEASURED_SPREAD = {
    2026: {"london": 0.57, "ny": 0.61, "rollover": 0.74, "asia": 0.71},
    2025: {"london": 0.567, "ny": 0.567, "rollover": 0.65, "asia": 0.62},
}


def measured_spread(ts: int, year: int = 2026) -> float:
    """Median ask-bid per session measured on the Dukascopy tick feed for ``year``.

    Used when spread_model="measured" (2026 table) or "measured25" (2025 table).
    """
    table = MEASURED_SPREAD[year]
    dt_utc = datetime.fromtimestamp(ts, tz=timezone.utc)
    hour = dt_utc.hour
    if 7 <= hour < 13:
        return table["london"]
    if 13 <= hour < 21:
        return table["ny"]
    if 21 <= hour < 22 or (hour == 22 and dt_utc.minute >= 30):
        return table["rollover"]  # also blocked for entries
    return table["asia"]


def _bar_spread(opts: Options, ts: int, flat: float) -> float:
    """Spread that applies at a bar under the chosen spread model."""
    if opts.spread_model == "session":
        return session_spread(ts)
    if opts.spread_model == "measured":
        return measured_spread(ts, 2026)
    if opts.spread_model == "measured25":
        return measured_spread(ts, 2025)
    return flat


def in_rollover(ts: int) -> bool:
    minute = datetime.fromtimestamp(ts, tz=timezone.utc)
    mins = minute.hour * 60 + minute.minute
    return 21 * 60 <= mins < 22 * 60 + 30


# ---------------------------------------------------------------- indicators
def _daily_vwap(bars: list[Bar], anchor_hour: int = 0) -> list[float | None]:
    """Session VWAP anchored at 00:00 UTC.

    The CSV has no volume, so each bar counts as volume 1 and VWAP is the running mean of
    the typical price (H+L+C)/3 within the UTC day. This is an approximation of real VWAP.
    """
    out: list[float | None] = []
    day = None
    pv = 0.0
    n = 0
    shift = anchor_hour * 3600
    for b in bars:
        d = (b.ts - shift) // 86400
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


def htf_visible_index(tf_bars: list[Bar], htf: str, htf_bars: list[Bar]) -> list[int]:
    """For each bar in ``tf_bars``, the index of the last HTF bar that is COMPLETE at its open.

    An HTF bar starting at S is complete at S + step. A bar at time T may use it only if
    S + step <= T. Returns -1 where no HTF bar is visible yet. Asserts the invariant.
    """
    step = TF_STEPS[htf.upper()]
    ends = [b.ts + step for b in htf_bars]
    out: list[int] = []
    for b in tf_bars:
        k = bisect.bisect_right(ends, b.ts) - 1
        assert k < 0 or htf_bars[k].ts + step <= b.ts, "MTF lookahead"
        out.append(k)
    return out


def smoothed_gradient_norm(
    closes: list[float], highs: list[float], lows: list[float], n1: int, g: int, n2: int
) -> list[float | None]:
    """SMA(n1) -> gradient over g bars -> SMA(n2), divided by ATR(14). Trailing only (causal)."""
    sma1 = ind.sma(closes, n1)
    grad: list[float | None] = [None] * len(closes)
    for i in range(len(closes)):
        if i >= g and sma1[i] is not None and sma1[i - g] is not None:
            grad[i] = (sma1[i] - sma1[i - g]) / g  # type: ignore[operator]
    out: list[float | None] = [None] * len(closes)
    atr = ind.atr(highs, lows, closes, 14)
    for i in range(len(closes)):
        if i < n2 - 1:
            continue
        window = grad[i - n2 + 1 : i + 1]
        if any(w is None for w in window):
            continue
        smooth = sum(window) / n2  # type: ignore[arg-type]
        a = atr[i]
        out[i] = smooth / a if a else None
    return out


def raw_smoothed_gradient(closes: list[float], n1: int, g: int, n2: int) -> list[float | None]:
    """SMA(n1) -> gradient over g bars -> SMA(n2) in price units (no ATR scaling). Causal."""
    sma1 = ind.sma(closes, n1)
    grad: list[float | None] = [None] * len(closes)
    for i in range(g, len(closes)):
        if sma1[i] is not None and sma1[i - g] is not None:
            grad[i] = (sma1[i] - sma1[i - g]) / g  # type: ignore[operator]
    out: list[float | None] = [None] * len(closes)
    for i in range(n2 - 1, len(closes)):
        window = grad[i - n2 + 1 : i + 1]
        if any(w is None for w in window):
            continue
        out[i] = sum(window) / n2  # type: ignore[arg-type]
    return out


def _gradient_engine(bars: list[Bar], opts: Options) -> list[int]:
    """Level cross of the smoothed gradient through a trailing threshold.

    Threshold_t = Q(|G|, previous grad_win bars, q=grad_q), excluding bar t.
    Long on the bar where G crosses from <= +thr to > +thr; short on the mirror cross
    below -thr. (A zero-cross bar has |G| near 0, so testing |G| > thr there never fires.)
    """
    import bisect as _bis

    closes = [b.close for b in bars]
    g = raw_smoothed_gradient(closes, opts.grad_n1, opts.grad_g, opts.grad_n2)
    n = len(bars)
    sig = [0] * n
    window: list[float] = []  # sorted |G| of the previous grad_win bars
    recent: list[float] = []  # same values in arrival order
    for i in range(n):
        gi = g[i]
        if gi is not None:
            if len(window) >= 50 and i:
                thr = window[min(len(window) - 1, int(opts.grad_q * len(window)))]
                prev = g[i - 1]
                if prev is not None:
                    if prev <= thr < gi:
                        sig[i] = 1
                    elif prev >= -thr > gi:
                        sig[i] = -1
            recent.append(abs(gi))
            _bis.insort(window, abs(gi))
            if len(recent) > opts.grad_win:
                old = recent.pop(0)
                window.pop(_bis.bisect_left(window, old))
    return sig


def _asian_sweep(bars: list[Bar], opts: Options) -> list[int]:
    """Asian-range sweep and reclaim, one signal per side per UTC day.

    Asian range = high/low of bars with hour < asian_end_hour (complete before London).
    In the London window: a bar that trades above the Asian high but closes back below it
    gives a short (fade); a bar that trades below the Asian low and closes back above gives
    a long. Only uses bars already closed.
    """
    n = len(bars)
    sig = [0] * n
    hi: dict[int, float] = {}
    lo: dict[int, float] = {}
    for b in bars:
        d = b.ts // 86400
        h = datetime.fromtimestamp(b.ts, tz=timezone.utc).hour
        if h < opts.asian_end_hour:
            hi[d] = max(hi.get(d, b.high), b.high)
            lo[d] = min(lo.get(d, b.low), b.low)
    used: set[tuple[int, int]] = set()
    for i, b in enumerate(bars):
        d = b.ts // 86400
        h = datetime.fromtimestamp(b.ts, tz=timezone.utc).hour
        if not (opts.london_hours[0] <= h < opts.london_hours[1]) or d not in hi:
            continue
        if b.high > hi[d] and b.close < hi[d] and (d, -1) not in used:
            sig[i] = -1
            used.add((d, -1))
        elif b.low < lo[d] and b.close > lo[d] and (d, 1) not in used:
            sig[i] = 1
            used.add((d, 1))
    return sig


def _ema200_bias(m1: list[Bar], tf_bars: list[Bar], htf: str) -> list[int]:
    """+1 if the bar's close is above the EMA200 of the last COMPLETED ``htf`` bar, -1 below.

    0 when the higher-timeframe EMA is not yet defined.
    """
    h = resample(m1, htf)
    e = ind.ema([b.close for b in h], 200)
    idx = htf_visible_index(tf_bars, htf, h)
    out = [0] * len(tf_bars)
    for i, b in enumerate(tf_bars):
        k = idx[i]
        if k < 0 or e[k] is None:
            continue
        out[i] = 1 if b.close > e[k] else -1
    return out


# ------------------------------------------------------------------- signals
def signals(
    bars: list[Bar],
    engine: str,
    roc_len: int = 10,
    roc_threshold: float = 0.15,
    opts: Options | None = None,
    bias: list[int] | None = None,
) -> list[int]:
    """Per-bar signal list: +1 long, -1 short, 0 none. Causal by construction."""
    if engine not in ENGINES:
        raise ValueError(f"unknown engine '{engine}'")
    opts = opts or Options()
    if engine == "asian_sweep":
        return _asian_sweep(bars, opts)
    if engine == "gradient_engine":
        return _gradient_engine(bars, opts)
    closes = [b.close for b in bars]
    highs = [b.high for b in bars]
    lows = [b.low for b in bars]
    n = len(bars)
    sig = [0] * n
    atr = ind.atr(highs, lows, closes, 14)

    if engine == "ema_scalp":
        e10 = ind.ema(closes, 10)
        e20 = ind.ema(closes, 20)
        for i in range(1, n):
            if None in (e10[i], e20[i], e10[i - 1]):
                continue
            if opts.min_ema_gap_atr is not None and (
                atr[i] is None or abs(e10[i] - e20[i]) <= opts.min_ema_gap_atr * atr[i]
            ):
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
        vwap = _daily_vwap(bars, opts.vwap_anchor_hour)
        e20 = ind.ema(closes, 20)
        for i in range(1, n):
            if e20[i] is None:
                continue
            long_ok = _cross_over(closes, vwap, i) and closes[i] > e20[i]
            short_ok = _cross_under(closes, vwap, i) and closes[i] < e20[i]
            if opts.max_vwap_stretch_atr is not None and (
                atr[i] is None or abs(closes[i] - vwap[i]) > opts.max_vwap_stretch_atr * atr[i]
            ):
                long_ok = short_ok = False
            if bias is not None:
                long_ok = long_ok and bias[i] == 1
                short_ok = short_ok and bias[i] == -1
            if long_ok:
                sig[i] = 1
            elif short_ok:
                sig[i] = -1

    elif engine == "momentum":
        e20 = ind.ema(closes, 20)
        raw_long = [False] * n
        raw_short = [False] * n
        if opts.momentum_norm is not None:
            for i in range(roc_len, n):
                if e20[i] is None or atr[i] is None or not atr[i]:
                    continue
                mom = (closes[i] - closes[i - roc_len]) / atr[i]
                raw_long[i] = mom >= opts.momentum_norm and closes[i] > e20[i]
                raw_short[i] = mom <= -opts.momentum_norm and closes[i] < e20[i]
        else:
            roc = _roc_pct(closes, roc_len)
            for i in range(n):
                if roc[i] is None or e20[i] is None:
                    continue
                raw_long[i] = roc[i] > roc_threshold and closes[i] > e20[i]
                raw_short[i] = roc[i] < -roc_threshold and closes[i] < e20[i]
        for i in range(n):
            if opts.momentum_trigger == "cross":
                # fire only on the bar where the condition first becomes true
                prev_l = raw_long[i - 1] if i else False
                prev_s = raw_short[i - 1] if i else False
                if raw_long[i] and not prev_l:
                    sig[i] = 1
                elif raw_short[i] and not prev_s:
                    sig[i] = -1
            else:
                if raw_long[i]:
                    sig[i] = 1
                elif raw_short[i]:
                    sig[i] = -1
    if engine in ("ema_scalp", "momentum") and opts.grad_thr is not None:
        gn = smoothed_gradient_norm(closes, highs, lows, opts.grad_n1, opts.grad_g, opts.grad_n2)
        for i in range(n):
            g = gn[i]
            if sig[i] > 0 and (g is None or g <= opts.grad_thr) or sig[i] < 0 and (g is None or g >= -opts.grad_thr):
                sig[i] = 0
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
    pnl: float  # price units (USD per 1 oz) after spread and slippage
    # diagnostics (defaults keep older callers working)
    sig_ts: int = 0  # signal bar open time
    atr: float = 0.0  # ATR at signal bar
    sl: float = 0.0
    tp: float = 0.0
    gross: float = 0.0  # price move before spread/slippage, in trade direction
    spread_cost: float = 0.0
    mfe: float = 0.0  # max favourable excursion from entry (price units, >= 0)
    mae: float = 0.0  # max adverse excursion from entry (price units, >= 0)
    bars_held: int = 0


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
    opts: Options | None = None,
    sig_override: list[int] | None = None,
) -> Result:
    """Simulate one engine on ``timeframe`` bars. One position at a time, like the Pine script."""
    opts = opts or Options()
    if session_utc is not None:
        opts = replace(opts, session_utc=session_utc)
    tf_bars = resample(bars, timeframe)
    n = len(tf_bars)
    bias = _ema200_bias(bars, tf_bars, opts.ema200_tf) if opts.ema200_tf else None
    if sig_override is not None:
        sig = list(sig_override)
    else:
        sig = signals(tf_bars, engine, roc_len=roc_len, roc_threshold=roc_threshold, opts=opts, bias=bias)
    closes = [b.close for b in tf_bars]
    atr = ind.atr([b.high for b in tf_bars], [b.low for b in tf_bars], closes, atr_period)
    gexit = None
    if opts.grad_exit:
        gexit = raw_smoothed_gradient(closes, opts.grad_n1, opts.grad_g, opts.grad_n2)
    rsi2 = sma5 = None
    if opts.rsi2_exit in ("level", "sma5") and engine == "rsi2":
        rsi2 = ind.rsi(closes, 2)
        sma5 = ind.sma(closes, 5)

    res = Result(engine=engine, timeframe=timeframe.upper())
    i = 0
    cool_side, cool_until = 0, 0
    while i < n - 1:
        s = sig[i]
        a = atr[i]
        if s == 0 or a is None:
            i += 1
            continue
        if cool_side == s and i < cool_until:
            i += 1
            continue
        if opts.session_utc is not None:
            hour = datetime.fromtimestamp(tf_bars[i].ts, tz=timezone.utc).hour
            if not (opts.session_utc[0] <= hour < opts.session_utc[1]):
                i += 1
                continue
        sig_bar = tf_bars[i]
        if (opts.block_rollover or opts.spread_model in ("session", "measured", "measured25")) and in_rollover(sig_bar.ts):
            i += 1
            continue
        if opts.min_body_spread is not None and abs(sig_bar.close - sig_bar.open) < opts.min_body_spread * _bar_spread(opts, sig_bar.ts, spread):
            i += 1
            continue
        j0 = i + 1 + opts.delay_bars
        if j0 >= n:
            break
        if (opts.block_rollover or opts.spread_model in ("session", "measured", "measured25")) and in_rollover(tf_bars[j0].ts):
            i = j0  # the fill itself would land in the rollover window: no entry
            continue
        if opts.entry == "stop":
            level = sig_bar.high if s > 0 else sig_bar.low
            b0 = tf_bars[j0]
            if s > 0:
                if b0.open >= level:
                    entry = b0.open
                elif b0.high >= level:
                    entry = level
                else:
                    i = j0  # not triggered: the stop order expires, keep scanning
                    continue
            else:
                if b0.open <= level:
                    entry = b0.open
                elif b0.low <= level:
                    entry = level
                else:
                    i = j0
                    continue
        else:
            entry = tf_bars[j0].open

        sl_dist = sl_atr * a
        tp_dist = sl_dist * rr
        if s > 0:
            sl, tp = entry - sl_dist, entry + tp_dist
        else:
            sl, tp = entry + sl_dist, entry - tp_dist

        trade_spread = _bar_spread(opts, tf_bars[j0].ts, spread)
        sl0 = sl
        best = entry  # running extreme in the trade direction (bars already processed)
        exit_px, reason, j_exit = tf_bars[-1].close, "end_of_data", n - 1
        for j in range(j0, n):
            b = tf_bars[j]
            if s > 0:
                if b.low <= sl:
                    exit_px, reason, j_exit = sl, ("stop" if sl == sl0 else "stop_managed"), j
                    break
                if b.high >= tp:
                    exit_px, reason, j_exit = tp, "target", j
                    break
                best = max(best, b.high)
                mfe_r = (best - entry) / sl_dist
            else:
                if b.high >= sl:
                    exit_px, reason, j_exit = sl, ("stop" if sl == sl0 else "stop_managed"), j
                    break
                if b.low <= tp:
                    exit_px, reason, j_exit = tp, "target", j
                    break
                best = min(best, b.low)
                mfe_r = (entry - best) / sl_dist
            # management uses this bar's extreme and applies from the NEXT bar (no intrabar lookahead)
            if opts.breakeven_r is not None and mfe_r >= opts.breakeven_r:
                sl = max(sl, entry + trade_spread) if s > 0 else min(sl, entry - trade_spread)
            if opts.trail_atr is not None and mfe_r >= opts.trail_start_r:
                cand = best - opts.trail_atr * a if s > 0 else best + opts.trail_atr * a
                sl = max(sl, cand) if s > 0 else min(sl, cand)
            if gexit is not None and gexit[j] is not None and (
                (s > 0 and gexit[j] < 0) or (s < 0 and gexit[j] > 0)
            ):
                exit_px, reason, j_exit = b.close, "grad_exit", j
                break
            if opts.rsi2_exit == "time" and j - j0 >= opts.time_stop_bars:
                exit_px, reason, j_exit = b.close, "time_stop", j
                break
            if rsi2 is not None and rsi2[j] is not None:
                if opts.rsi2_exit == "level":
                    if (s > 0 and rsi2[j] > opts.rsi2_exit_level) or (s < 0 and rsi2[j] < 100 - opts.rsi2_exit_level):
                        exit_px, reason, j_exit = b.close, "rsi_exit", j
                        break
                elif opts.rsi2_exit == "sma5" and sma5[j] is not None and (
                    (s > 0 and b.close >= sma5[j]) or (s < 0 and b.close <= sma5[j])
                ):
                    exit_px, reason, j_exit = b.close, "sma5_exit", j
                    break

        gross = (exit_px - entry) if s > 0 else (entry - exit_px)
        hi_w = max(tf_bars[k].high for k in range(j0, j_exit + 1))
        lo_w = min(tf_bars[k].low for k in range(j0, j_exit + 1))
        mfe = (hi_w - entry) if s > 0 else (entry - lo_w)
        mae = (entry - lo_w) if s > 0 else (hi_w - entry)
        res.trades.append(
            Trade(
                side="long" if s > 0 else "short",
                entry_ts=tf_bars[j0].ts,
                entry=round(entry, 2),
                exit_ts=tf_bars[j_exit].ts,
                exit=round(exit_px, 2),
                reason=reason,
                pnl=round(gross - trade_spread - 2 * opts.slippage, 4),
                sig_ts=sig_bar.ts,
                atr=round(a, 4),
                sl=round(sl0, 2),
                tp=round(tp, 2),
                gross=round(gross, 4),
                spread_cost=round(trade_spread + 2 * opts.slippage, 4),
                mfe=round(max(mfe, 0.0), 4),
                mae=round(max(mae, 0.0), 4),
                bars_held=j_exit - j0 + 1,
            )
        )
        if opts.be_cooldown_bars and reason == "stop_managed" and res.trades[-1].pnl <= 1e-9:
            cool_side, cool_until = s, j_exit + opts.be_cooldown_bars
        i = j_exit + 1  # next signal only after this trade closes
    return res


def run_all(bars: list[Bar], timeframes: dict[str, str] | None = None, **kwargs: Any) -> list[dict[str, Any]]:
    """Run every engine on its default timeframe and return summaries."""
    tfs = timeframes or DEFAULT_TF
    return [backtest(bars, eng, tfs[eng], **kwargs).summary() for eng in ENGINES]
