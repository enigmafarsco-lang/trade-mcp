#!/usr/bin/env python3
"""Pure Systematic SL Engine — causal, 3-layer stop-loss & time-exit module.

Layers
------
1. Causal M15 structural stop: last closed M15 pivot low (BUY) / high (SELL)
   before entry, offset only by real spread (0x ATR buffer).
2. Hard MAE invalidation cap: if pivot distance > ``max_risk_pips`` (and,
   optionally, > ``atr_cap_ratio * ATR14``), clamp to that ceiling.
3. Early time-expiry stop: exit at market if the trade has not reached
   ``min_profit_pips`` within ``time_limit_minutes``.

The public API matches the supplied ``OptimizedSLEngine`` specification. Two
safety corrections are applied and switch-controlled:

* ``causal=True`` (default): only **fully closed** M15 bars (``bar_close <=
  entry_time``) are used. The original ``df_m15["time"] < entry_time``
  includes the still-forming bar whose high/low contain post-entry prices,
  which is a look-ahead leak (see docs/OPTIMIZED-SL-ENGINE-FA.md).
* ``max_risk_pips`` is calibrated from the P95 of winning trades' MAE on the
  real dataset (~170 pips for XAUUSD), not a guessed 60-65 pips. The default
  stays 65.0 to honour the supplied signature; use ``calibrate_max_risk()``
  or pass ``max_risk_pips=170`` for the empirically calibrated config.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import amir_stop_loss_auditor as audit  # noqa: E402

MODEL_FRACTAL = "M15_Fractal_Zero_Buffer"
MODEL_CAPPED = "Capped_By_MAE_Limit"
MODEL_FALLBACK = "Emergency_Fallback"


def to_epoch_s(values: Any) -> np.ndarray:
    """UTC epoch seconds from a datetime or numeric-epoch column."""
    return audit.to_epoch_s(values)


def _to_utc_datetime(value: Any) -> datetime:
    ts = int(to_epoch_s(pd.Series([value]))[0])
    return datetime.fromtimestamp(ts, tz=timezone.utc)


class OptimizedSLEngine:
    """Causal M15 pivot stop + hard MAE cap + anti-stagnation time stop."""

    def __init__(
        self,
        max_risk_pips: float = 65.0,
        time_limit_minutes: int = 45,
        min_profit_pips: float = 10.0,
        atr_cap_ratio: float | None = None,
        pivot_mode: str = "tail8",
        causal: bool = True,
        timeframe_minutes: int = 15,
    ):
        self.max_risk_pips = float(max_risk_pips)
        self.time_limit = int(time_limit_minutes)
        self.min_profit_pips = float(min_profit_pips)
        self.atr_cap_ratio = atr_cap_ratio
        self.pivot_mode = pivot_mode
        self.causal = causal
        self.timeframe_minutes = int(timeframe_minutes)
        if pivot_mode not in ("tail8", "fractal", "fractal_v2"):
            raise ValueError("pivot_mode must be 'tail8', 'fractal' or 'fractal_v2'")

    @staticmethod
    def _get_pip_size(symbol: str = "XAUUSD") -> float:
        return audit.AmirStopLossAuditor._get_pip_size(symbol)

    def calculate_entry_sl(
        self,
        df_m15: pd.DataFrame,
        entry_time: datetime,
        entry_price: float,
        direction: str,
        spread_pips: float = 1.5,
        pip_size: float = 0.1,
        atr14: float | None = None,
        pivot_cache: dict | None = None,
    ) -> dict:
        """Structural stop from the last pivot strictly before entry (no leakage)."""
        d = 1 if direction.upper() == "BUY" else -1
        entry_s = int(_to_utc_datetime(entry_time).timestamp())
        df = df_m15.copy()

        if "time_s" in df.columns:
            df["_ts"] = df["time_s"].astype("int64")
        else:
            df["_ts"] = to_epoch_s(df["time"])
        # A bar is known only after its close; in causal mode require close <= entry.
        bar_open_ok = df["_ts"] < entry_s
        if self.causal:
            bar_closed_ok = df["_ts"] + self.timeframe_minutes * 60 <= entry_s
            hist = df.loc[bar_open_ok & bar_closed_ok].sort_values("_ts")
        else:
            # Reproduces the original `df_m15["time"] < entry_time` (includes
            # the forming bar -> look-ahead leakage; kept only for A/B audits).
            hist = df.loc[bar_open_ok].sort_values("_ts")

        if len(hist) < 5:
            sl = entry_price - d * (40.0 * pip_size)
            return {
                "sl_price": round(sl, 2),
                "sl_distance_pips": round(abs(entry_price - sl) / pip_size, 1),
                "model": MODEL_FALLBACK,
                "pivot_price": None,
                "raw_distance_pips": None,
                "capped": False,
            }

        if self.pivot_mode == "tail8":
            window = hist.tail(8)
            pivot_low = float(window["low"].min())
            pivot_high = float(window["high"].max())
        else:
            # True fractal pivot (2 bars beyond on each side), latest by time.
            if pivot_cache is not None:
                # Precomputed on the full sorted frame; restrict to closed bars.
                end = max(0, int(np.searchsorted(pivot_cache["time"], hist["_ts"].iloc[-1], side="right")) - audit.PIVOT_ARMS)
                piv = {
                    "low": pivot_cache["low"][:end],
                    "high": pivot_cache["high"][:end],
                    "low_idx": pivot_cache["low_idx"][pivot_cache["low_idx"] < end],
                    "high_idx": pivot_cache["high_idx"][pivot_cache["high_idx"] < end],
                }
            else:
                piv = audit.build_pivots(hist.reset_index(drop=True), arms=2)
            idx = piv["low_idx"] if d == 1 else piv["high_idx"]
            if len(idx) == 0:
                sl = entry_price - d * (40.0 * pip_size)
                return {
                    "sl_price": round(sl, 2),
                    "sl_distance_pips": round(abs(entry_price - sl) / pip_size, 1),
                    "model": MODEL_FALLBACK,
                    "pivot_price": None,
                    "raw_distance_pips": None,
                    "capped": False,
                }
            pick = int(idx[-1])
            pivot_low = float(piv["low"][pick]) if d == 1 else float("nan")
            pivot_high = float(piv["high"][pick]) if d == -1 else float("nan")

        spread_offset = spread_pips * pip_size
        pivot_price = pivot_low if d == 1 else pivot_high
        raw_sl = pivot_low - spread_offset if d == 1 else pivot_high + spread_offset
        raw_distance_pips = abs(entry_price - raw_sl) / pip_size

        ceiling = self.max_risk_pips
        if self.atr_cap_ratio is not None and atr14 is not None and atr14 > 0:
            ceiling = min(ceiling, self.atr_cap_ratio * atr14 / pip_size)

        capped = raw_distance_pips > ceiling
        if capped:
            sl = entry_price - d * (ceiling * pip_size)
            model = MODEL_CAPPED
        else:
            sl = raw_sl
            model = MODEL_FRACTAL

        return {
            "sl_price": round(sl, 2),
            "sl_distance_pips": round(abs(entry_price - sl) / pip_size, 1),
            "model": model,
            "pivot_price": round(pivot_price, 3),
            "raw_distance_pips": round(raw_distance_pips, 1),
            "capped": capped,
        }

    def evaluate_time_decay_exit(
        self,
        entry_time: datetime,
        current_time: datetime,
        current_pnl_pips: float,
    ) -> bool:
        """Anti-stagnation exit: >= time_limit without meaningful profit."""
        elapsed = (_to_utc_datetime(current_time) - _to_utc_datetime(entry_time)).total_seconds() / 60.0
        return elapsed >= self.time_limit and current_pnl_pips < self.min_profit_pips

    @staticmethod
    def calibrate_max_risk(
        audit_csv: Path | pd.DataFrame,
        percentile: float = 95.0,
    ) -> float:
        """Data-driven Layer-2 ceiling = P-percentile of winners' adverse excursion."""
        df = pd.read_csv(audit_csv) if isinstance(audit_csv, Path) else audit_csv
        winners = df.loc[df["PnL"] > 0, "MAE_Pips"].dropna()
        if winners.empty:
            raise ValueError("No winning trades with MAE_Pips available")
        return round(float(np.percentile(winners, percentile)), 1)


# --------------------------------------------------------------------------- #
# Causal historical validation (M1 path, spread-aware)
# --------------------------------------------------------------------------- #


def backtest_engine(
    engine: OptimizedSLEngine,
    data_dir: Path | None = None,
    spread_pips: float = 3.0,
    roundtrip_spread_pips: float = 3.0,
    max_trades: int | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Replay real Amir entries with the engine's SL + time stop on M1 candles.

    Assumptions: chart M1 is bid; entry price is the broker's actual fill;
    if neither SL nor time stop fires, the trade keeps Amir's real PnL minus
    the modelled round-trip spread cost. No re-entry or compounding.
    """
    data_dir = data_dir or Path(__file__).resolve().parent.parent
    trades, mtf = audit.load_real_data(data_dir)
    if max_trades:
        trades = trades.head(max_trades).copy()
    m1 = audit.load_m1_charts(data_dir).sort_values("minute_ts").reset_index(drop=True)
    m15 = mtf["M15"].copy()
    m15["time_s"] = to_epoch_s(m15["time"])
    pivot_cache = (
        audit.build_pivots(m15.sort_values("time_s").reset_index(drop=True), arms=2)
        if engine.pivot_mode == "fractal" else None
    )
    m5 = mtf["M5"].copy()
    m5["time_s"] = to_epoch_s(m5["time"])
    tr = pd.concat(
        [
            m5["high"] - m5["low"],
            (m5["high"] - m5["close"].shift()).abs(),
            (m5["low"] - m5["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.rolling(14).mean()
    atr_ts = m5["time_s"].to_numpy(dtype="int64")
    atr_val = atr.to_numpy(dtype=float)

    ts1 = m1["time"].to_numpy(dtype="int64")
    lo1 = m1["low"].to_numpy(dtype=float)
    hi1 = m1["high"].to_numpy(dtype=float)
    cl1 = m1["close"].to_numpy(dtype=float)
    pip = 0.1
    cost_usd = roundtrip_spread_pips * pip

    rows = []
    for t in trades.itertuples():
        ts = int(t.open_time.timestamp())
        te = int(t.close_time.timestamp())
        entry = float(t.open_price)
        d = 1 if t.type == "BUY" else -1
        j = int(np.searchsorted(atr_ts, ts, side="right")) - 1
        atr14 = float(atr_val[j]) if j >= 0 else None
        calc = engine.calculate_entry_sl(
            m15, t.open_time, entry, t.type,
            spread_pips=spread_pips, pip_size=pip, atr14=atr14,
            pivot_cache=pivot_cache,
        )
        sl = float(calc["sl_price"])
        i0 = int(np.searchsorted(ts1, ts, side="right")) - 1
        last = min(te, ts + engine.time_limit * 60) if engine.time_limit else te
        i1 = int(np.searchsorted(ts1, last, side="right"))

        hit = False
        reason = "Amir_Exit"
        exit_px = float(t.close_price)
        for i in range(max(0, i0), min(len(ts1), i1 + 1)):
            if (lo1[i] <= sl) if d == 1 else (hi1[i] >= sl):
                hit = True
                reason = "SL"
                exit_px = sl
                break
            if engine.time_limit and ts1[i] + 60 >= ts + engine.time_limit * 60:
                pips = d * (cl1[i] - entry) / pip - cost_usd / pip
                if engine.evaluate_time_decay_exit(
                    t.open_time, datetime.fromtimestamp(ts1[i] + 60, timezone.utc), pips
                ):
                    reason = "Time_Expiry"
                    exit_px = cl1[i] - d * cost_usd
                break

        if reason == "Amir_Exit":
            pnl = float(t.pnl) - cost_usd * float(t.lot) * 100.0
        else:
            pnl = d * (exit_px - entry) * float(t.lot) * 100.0 - cost_usd * float(t.lot) * 100.0
        rows.append(
            {
                "ticket": t.ticket,
                "model": calc["model"],
                "sl_price": sl,
                "sl_distance_pips": calc["sl_distance_pips"],
                "raw_distance_pips": calc["raw_distance_pips"],
                "hit_sl": hit,
                "exit_reason": reason,
                "pnl": round(pnl, 2),
                "amir_pnl": float(t.pnl),
            }
        )

    out = pd.DataFrame(rows)
    gw = float(out.loc[out["pnl"] > 0, "pnl"].sum())
    gl = float(-out.loc[out["pnl"] <= 0, "pnl"].sum())
    summary = {
        "engine": {
            "max_risk_pips": engine.max_risk_pips,
            "time_limit_minutes": engine.time_limit,
            "min_profit_pips": engine.min_profit_pips,
            "atr_cap_ratio": engine.atr_cap_ratio,
            "pivot_mode": engine.pivot_mode,
            "causal": engine.causal,
            "spread_pips": spread_pips,
            "roundtrip_spread_pips": roundtrip_spread_pips,
        },
        "n": len(out),
        "net_usd": round(float(out["pnl"].sum()), 2),
        "profit_factor": round(gw / gl, 2) if gl > 0 else float("inf"),
        "win_rate_pct": round(float((out["pnl"] > 0).mean() * 100), 1),
        "sl_hit_pct": round(float(out["hit_sl"].mean() * 100), 1),
        "time_exit_pct": round(float((out["exit_reason"] == "Time_Expiry").mean() * 100), 1),
        "capped_pct": round(float((out["model"] == MODEL_CAPPED).mean() * 100), 1),
        "fallback_n": int((out["model"] == MODEL_FALLBACK).sum()),
    }
    return out, summary


# --------------------------------------------------------------------------- #
# V2.1 — confirmed Williams fractal, correct-side only, dual risk cap
# --------------------------------------------------------------------------- #

MODEL_V2_FRACTAL = "V21_Confirmed_Fractal_Zero_Buffer"
MODEL_V2_SOFT = "V21_Soft_MAE_Cap_170"
MODEL_V2_HARD = "V21_Hard_Catastrophic_Cap"
MODEL_V2_NOTRADE = "No_Trade"


def williams_fractal_events(df_m15: pd.DataFrame, arms: int = 2, bar_minutes: int = 15) -> dict:
    """Strict 2-arm Williams fractals with explicit confirmation timestamps.

    A fractal centred on bar ``i`` is only *known* once bars ``i+1`` and
    ``i+2`` have closed: ``confirmed_close = bar_start_i + (arms + 1) * bar_minutes``
    (= +45 min for M15 with 2 arms).
    """
    d = df_m15.sort_values("time_s" if "time_s" in df_m15.columns else "time").reset_index(drop=True)
    ts = d["time_s"].to_numpy(dtype="int64") if "time_s" in d.columns else to_epoch_s(d["time"])
    high = d["high"].to_numpy(dtype=float)
    low = d["low"].to_numpy(dtype=float)
    n = len(ts)
    ph = np.full(n, np.nan)
    pl = np.full(n, np.nan)
    for i in range(arms, n - arms):
        if high[i] > high[i - arms : i].max() and high[i] > high[i + 1 : i + arms + 1].max():
            ph[i] = high[i]
        if low[i] < low[i - arms : i].min() and low[i] < low[i + 1 : i + arms + 1].min():
            pl[i] = low[i]
    return {
        "time": ts,
        "confirmed_close": ts + (arms + 1) * bar_minutes * 60,
        "high": ph,
        "low": pl,
        "high_idx": np.flatnonzero(~np.isnan(ph)),
        "low_idx": np.flatnonzero(~np.isnan(pl)),
    }


class OptimizedSLEngineV21(OptimizedSLEngine):
    """Production V2.1 spec: confirmed fractal + correct-side + dual cap.

    Layer 1: latest Williams fractal (2 arms, strict) whose ``confirmed_close``
              <= entry_time, on the **correct side** of entry (support below
              entry for BUY, resistance above for SELL). Otherwise No-Trade.
    Layer 2: soft cap 170 pips (P95 winners' MAE), hard catastrophic cap
              min(300 pips, 4×ATR14); the rejected 1.2×ATR rule is removed.
    Layer 3: 45-minute time stop with ``pnl < 10`` pips.
    """

    def __init__(
        self,
        soft_cap_pips: float = 170.0,
        hard_cap_pips: float = 300.0,
        hard_atr_multiple: float = 4.0,
        time_limit_minutes: int = 45,
        min_profit_pips: float = 10.0,
        spread_pips: float = 1.5,
        slippage_pips: float = 0.5,
        commission_usd_per_lot: float = 0.0,
        lookback_bars: int = 32,
        bar_minutes: int = 15,
        arms: int = 2,
    ):
        super().__init__(
            max_risk_pips=soft_cap_pips if soft_cap_pips is not None else 0.0,
            time_limit_minutes=time_limit_minutes,
            min_profit_pips=min_profit_pips,
            pivot_mode="fractal_v2",
            causal=True,
            timeframe_minutes=bar_minutes,
        )
        self.soft_cap_pips = float(soft_cap_pips) if soft_cap_pips is not None else None
        self.hard_cap_pips = float(hard_cap_pips) if hard_cap_pips is not None else float("inf")
        self.hard_atr_multiple = float(hard_atr_multiple)
        self.spread_pips = float(spread_pips)
        self.slippage_pips = float(slippage_pips)
        self.commission_usd_per_lot = float(commission_usd_per_lot)
        self.lookback_bars = int(lookback_bars)
        self.arms = int(arms)

    def calculate_entry_sl_v2(
        self,
        df_m15_confirm: pd.DataFrame,
        entry_time: datetime,
        entry_price: float,
        direction: str,
        pip_size: float = 0.1,
        atr14: float | None = None,
        fractal_cache: dict | None = None,
    ) -> dict | None:
        """Reference V2.1 Layer-1+2 function. Returns ``None`` on No-Trade."""
        d = 1 if direction.upper() == "BUY" else -1
        entry_s = int(_to_utc_datetime(entry_time).timestamp())
        if fractal_cache is None:
            df = df_m15_confirm.copy()
            df["time_s"] = to_epoch_s(df["time_s"] if "time_s" in df.columns else df["time"])
            fractal_cache = williams_fractal_events(
                df.sort_values("time_s").reset_index(drop=True),
                arms=self.arms, bar_minutes=self.timeframe_minutes,
            )
        piv = fractal_cache
        # Only fractals whose 2 confirming bars have closed before entry
        end = int(np.searchsorted(piv["confirmed_close"], entry_s, side="right"))
        if end < 5:
            return None
        idx = piv["low_idx"] if d == 1 else piv["high_idx"]
        idx = idx[idx < end]
        vals = piv["low"] if d == 1 else piv["high"]
        # Nearest confirmed fractal on the correct side of entry
        off = self.spread_pips * pip_size
        for i in idx[::-1][: self.lookback_bars]:
            p = float(vals[i])
            raw_sl = p - off if d == 1 else p + off
            if (entry_price - raw_sl) * d > 0.5 * pip_size:
                dist_pips = (entry_price - raw_sl) * d / pip_size
                hard = self.hard_cap_pips
                if atr14 is not None and atr14 > 0:
                    hard = min(hard, self.hard_atr_multiple * atr14 / pip_size)
                soft = min(self.soft_cap_pips, hard) if self.soft_cap_pips else hard
                if dist_pips > hard:
                    sl = entry_price - d * hard * pip_size
                    model = MODEL_V2_HARD
                elif dist_pips > soft:
                    sl = entry_price - d * soft * pip_size
                    model = MODEL_V2_SOFT
                else:
                    sl = raw_sl
                    model = MODEL_V2_FRACTAL
                return {
                    "sl_price": round(sl, 2),
                    "sl_distance_pips": round(abs(entry_price - sl) / pip_size, 1),
                    "raw_distance_pips": round(dist_pips, 1),
                    "pivot_price": round(p, 3),
                    "confirmed_close_ts": int(piv["confirmed_close"][i]),
                    "model": model,
                    "capped": model != MODEL_V2_FRACTAL,
                    "no_trade": False,
                }
        return None

    def calculate_entry_sl(self, *args, **kwargs) -> dict:
        out = self.calculate_entry_sl_v2(*args, **kwargs)
        return out if out is not None else {"model": MODEL_V2_NOTRADE, "no_trade": True, "sl_price": None}


def backtest_engine_v21(
    engine: OptimizedSLEngineV21,
    data_dir: Path | None = None,
    max_trades: int | None = None,
) -> tuple[pd.DataFrame, dict]:
    """Causal M1 replay with spread, slippage, commission, MaxDD and monthly split.

    Separates *Engine Loss Rate* ( realised PnL <= 0 ) from *Level Touch Rate*
    ( adverse excursion touched the SL level in Amir's original path ).
    """
    data_dir = data_dir or Path(__file__).resolve().parent.parent
    trades, mtf = audit.load_real_data(data_dir)
    if max_trades:
        trades = trades.head(max_trades).copy()
    m1 = audit.load_m1_charts(data_dir).sort_values("minute_ts").reset_index(drop=True)
    m15 = mtf["M15"].copy()
    m15["time_s"] = to_epoch_s(m15["time"])
    fractal_cache = williams_fractal_events(
        m15.sort_values("time_s").reset_index(drop=True),
        arms=engine.arms, bar_minutes=engine.timeframe_minutes,
    )
    m5 = mtf["M5"].copy()
    m5["time_s"] = to_epoch_s(m5["time"])
    tr = pd.concat([
        m5["high"] - m5["low"],
        (m5["high"] - m5["close"].shift()).abs(),
        (m5["low"] - m5["close"].shift()).abs(),
    ], axis=1).max(axis=1)
    atr = tr.rolling(14).mean()
    atr_ts = m5["time_s"].to_numpy(dtype="int64")
    atr_val = atr.to_numpy(dtype=float)
    ts1 = m1["time"].to_numpy(dtype="int64")
    lo1, hi1, cl1 = (m1[c].to_numpy(dtype=float) for c in ("low", "high", "close"))
    pip = 0.1
    spread_usd = engine.spread_pips * pip
    slip_usd = engine.slippage_pips * pip

    rows = []
    for t in trades.itertuples():
        ts = int(t.open_time.timestamp())
        te = int(t.close_time.timestamp())
        entry = float(t.open_price)
        d = 1 if t.type == "BUY" else -1
        lot = float(t.lot)
        comm = engine.commission_usd_per_lot * lot
        j = int(np.searchsorted(atr_ts, ts, side="right")) - 1
        atr14 = float(atr_val[j]) if j >= 0 else None
        calc = engine.calculate_entry_sl_v2(
            m15, t.open_time, entry, t.type, pip, atr14, fractal_cache=fractal_cache
        )
        if calc is None:
            rows.append({"ticket": t.ticket, "month": t.open_local[:7], "model": MODEL_V2_NOTRADE,
                         "no_trade": True, "pnl": 0.0, "amir_pnl": float(t.pnl), "exit_reason": "No_Trade",
                         "level_touch": False, "sl_distance_pips": np.nan})
            continue
        sl = float(calc["sl_price"])
        i0 = int(np.searchsorted(ts1, ts, side="right")) - 1
        last = min(te, ts + engine.time_limit * 60) if engine.time_limit else te
        i1 = int(np.searchsorted(ts1, last, side="right"))
        reason = "Amir_Exit"
        exit_px = None
        for i in range(max(0, i0), min(len(ts1), i1 + 1)):
            if (lo1[i] <= sl + slip_usd) if d == 1 else (hi1[i] >= sl - slip_usd):
                reason = "SL"
                exit_px = sl - d * slip_usd
                break
            if engine.time_limit and ts1[i] + 60 >= ts + engine.time_limit * 60:
                pips = d * (cl1[i] - entry) / pip
                if engine.evaluate_time_decay_exit(
                    t.open_time, datetime.fromtimestamp(ts1[i] + 60, timezone.utc), pips
                ):
                    reason = "Time_Expiry"
                    exit_px = cl1[i] - d * (spread_usd + slip_usd)
                break
        if reason == "Amir_Exit":
            pnl = float(t.pnl) - (spread_usd + slip_usd) * lot * 100.0 - comm
        else:
            pnl = d * (exit_px - entry) * lot * 100.0 - spread_usd * lot * 100.0 - comm
        # Descriptive level-touch over Amir's full original path (not engine PnL)
        during = m1.loc[(m1["time"] >= ts) & (m1["time"] <= te)]
        touch = bool((during["low"].min() <= sl) if d == 1 else (during["high"].max() >= sl)) if not during.empty else False
        rows.append({
            "ticket": t.ticket, "month": t.open_local[:7], "model": calc["model"],
            "no_trade": False, "pnl": round(pnl, 2), "amir_pnl": float(t.pnl),
            "exit_reason": reason, "level_touch": touch,
            "sl_price": sl, "sl_distance_pips": calc["sl_distance_pips"],
            "raw_distance_pips": calc["raw_distance_pips"],
            "confirmed_close_ts": calc["confirmed_close_ts"],
        })

    out = pd.DataFrame(rows).sort_values(["ticket"]).reset_index(drop=True)
    taken = out.loc[~out["no_trade"]].copy()
    gw = float(taken.loc[taken["pnl"] > 0, "pnl"].sum())
    gl = float(-taken.loc[taken["pnl"] <= 0, "pnl"].sum())
    eq = taken["pnl"].cumsum()
    maxdd = float((eq - eq.cummax()).min()) if len(eq) else 0.0
    monthly = {}
    for m, g in taken.groupby("month"):
        gross_w = float(g.loc[g["pnl"] > 0, "pnl"].sum())
        gross_l = float(-g.loc[g["pnl"] <= 0, "pnl"].sum())
        monthly[m] = {
            "n": len(g), "net_usd": round(float(g["pnl"].sum()), 2),
            "profit_factor": round(gross_w / gross_l, 2) if gross_l > 0 else float("inf"),
            "win_rate_pct": round(float((g["pnl"] > 0).mean() * 100), 1),
        }
    summary = {
        "version": "V2.1",
        "engine": {
            "soft_cap_pips": engine.soft_cap_pips,
            "hard_cap_pips": engine.hard_cap_pips,
            "hard_atr_multiple": engine.hard_atr_multiple,
            "time_limit_minutes": engine.time_limit,
            "min_profit_pips": engine.min_profit_pips,
            "spread_pips": engine.spread_pips,
            "slippage_pips": engine.slippage_pips,
            "commission_usd_per_lot": engine.commission_usd_per_lot,
            "confirmed_lag_bars": engine.arms,
        },
        "n_total": len(out),
        "n_taken": len(taken),
        "no_trade_n": int(out["no_trade"].sum()),
        "net_usd": round(float(taken["pnl"].sum()), 2),
        "profit_factor": round(gw / gl, 2) if gl > 0 else float("inf"),
        "win_rate_pct": round(float((taken["pnl"] > 0).mean() * 100), 1),
        "engine_loss_rate_pct": round(float((taken["pnl"] <= 0).mean() * 100), 1),
        "level_touch_rate_pct": round(float(taken["level_touch"].mean() * 100), 1),
        "engine_sl_exit_pct": round(float((taken["exit_reason"] == "SL").mean() * 100), 1),
        "time_exit_pct": round(float((taken["exit_reason"] == "Time_Expiry").mean() * 100), 1),
        "soft_cap_pct": round(float((taken["model"] == MODEL_V2_SOFT).mean() * 100), 1),
        "hard_cap_pct": round(float((taken["model"] == MODEL_V2_HARD).mean() * 100), 1),
        "max_drawdown_usd": round(maxdd, 2),
        "monthly": monthly,
    }
    return out, summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pure Systematic SL Engine validator")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--version", choices=["v21", "v1"], default="v21")
    ap.add_argument("--max-risk", type=float, default=65.0, help="V1 only")
    ap.add_argument("--atr-cap", type=float, default=None, help="V1 only")
    ap.add_argument("--soft-cap", type=float, default=170.0, help="V2.1 soft cap pips")
    ap.add_argument("--hard-cap", type=float, default=300.0, help="V2.1 hard cap pips")
    ap.add_argument("--time-limit", type=int, default=45)
    ap.add_argument("--spread-pips", type=float, default=1.5)
    ap.add_argument("--slippage-pips", type=float, default=0.5)
    ap.add_argument("--commission", type=float, default=0.0, help="USD per 1.0 lot round trip")
    ap.add_argument("--pivot-mode", choices=["tail8", "fractal", "fractal_v2"], default="fractal_v2")
    ap.add_argument("--no-causal", action="store_true", help="V1 only: reproduce leaky behaviour")
    ap.add_argument("--calibrate", action="store_true", help="Print P95 winners-MAE ceiling")
    args = ap.parse_args(argv)

    if args.calibrate:
        p95 = OptimizedSLEngine.calibrate_max_risk(args.data_dir / "results" / "amir_stop_audit.csv", 95)
        p99 = OptimizedSLEngine.calibrate_max_risk(args.data_dir / "results" / "amir_stop_audit.csv", 99)
        print(f"Data-driven Layer-2 cap: P95 winners' MAE = {p95} pips | P99 = {p99} pips")
        return 0

    if args.version == "v21":
        engine = OptimizedSLEngineV21(
            soft_cap_pips=args.soft_cap,
            hard_cap_pips=args.hard_cap,
            time_limit_minutes=args.time_limit,
            spread_pips=args.spread_pips,
            slippage_pips=args.slippage_pips,
            commission_usd_per_lot=args.commission,
        )
        out, summary = backtest_engine_v21(engine, data_dir=args.data_dir)
    else:
        engine = OptimizedSLEngine(
            max_risk_pips=args.max_risk,
            time_limit_minutes=args.time_limit,
            atr_cap_ratio=args.atr_cap,
            pivot_mode=args.pivot_mode if args.pivot_mode != "fractal_v2" else "tail8",
            causal=not args.no_causal,
        )
        out, summary = backtest_engine(
            engine, data_dir=args.data_dir,
            spread_pips=args.spread_pips, roundtrip_spread_pips=args.spread_pips,
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        out.to_csv(args.out_dir / "optimized_sl_backtest.csv", index=False)
        (args.out_dir / "optimized_sl_backtest.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"💾 ذخیره شد: {args.out_dir / 'optimized_sl_backtest.csv'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
