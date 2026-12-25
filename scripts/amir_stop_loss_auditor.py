#!/usr/bin/env python3
"""Diagnostic & Feature Extraction Engine for Amir's stop-loss hypotheses.

The engine keeps the exact semantics of the supplied ``AmirStopLossAuditor``
(Timezone health check, 15m/30m/60m/4h lookback windows, ATR ratios, SL-hit /
stop-hunt detection, 4-model classifier) and extends it with:

* empirical EET/EEST broker-offset detection (Sep-Oct UTC+3, Nov-Dec UTC+2);
* exact M5 / M15 / H1 / H4 fractal pivots and window extremes;
* ATR buffer vs liquidity grab (stop hunt) separation;
* honest handling of the real MT5 report where ``S / L`` is empty for all
  positions (no broker stop): inferred adverse-excursion level, basket-exit
  clustering, concurrent open positions, and an explicit "Model 0" label;
* > 40 extracted features per trade, CSV / JSON export and a Persian report.

Usage::

    python3 scripts/amir_stop_loss_auditor.py                 # real data + report
    python3 scripts/amir_stop_loss_auditor.py --mode mock     # deterministic mock run
    python3 scripts/amir_stop_loss_auditor.py --data-dir . --out-dir docs
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

pd.set_option("display.max_columns", None)
pd.set_option("display.max_rows", None)
pd.set_option("display.width", 1000)

def to_epoch_s(values: Any) -> np.ndarray:
    """UTC epoch seconds from any datetime column (pandas 2.x/3.x safe)."""
    s = pd.Series(values)
    if pd.api.types.is_numeric_dtype(s):
        return s.astype("int64").to_numpy()
    dt = pd.to_datetime(s)
    if dt.dt.tz is not None:
        dt = dt.dt.tz_convert("UTC").dt.tz_localize(None)
    return dt.astype("datetime64[s]").astype("int64").to_numpy()


LOOKBACK_WINDOWS = (("15m", 15), ("30m", 30), ("60m", 60), ("4h", 240))
PIVOT_TFS = (("M5", 5), ("M15", 15), ("H1", 60), ("H4", 240))
PIVOT_ARMS = 2  # fractal: 2 bars lower/higher on each side
OFFSET_CANDIDATES = tuple(range(-5, 6))

MODEL_NONE = "مدل ۰: بدون استاپ MT5 (خروج سبدی/دستی)"
MODEL_TIME = "مدل ۳: استاپ زمانی / خروج سبدی (Time/Basket)"
MODEL_LOCAL = "مدل ۱: اکسترمم محلی ۳۰-۶۰ دقیقه (Local Visual Swing)"
MODEL_H4 = "مدل ۲: سطوح ساختاری ماژور ۴ ساعته (H4 Key-Level)"
MODEL_ROUND = "مدل ۴: استاپ عددی رند / پیپ ثابت (Fixed/Round)"
MODEL_BUFFER = "مدل ۱: سوینگ با بافر غیراستاندارد"
MODEL_UNKNOWN = "نامشخص / دستی"

MODEL_ORDER = [
    MODEL_NONE,
    MODEL_LOCAL,
    MODEL_BUFFER,
    MODEL_H4,
    MODEL_ROUND,
    MODEL_TIME,
    MODEL_UNKNOWN,
]


# --------------------------------------------------------------------------- #
# Data loading: MT5 "Trade History Report" and monthly M1 archives
# --------------------------------------------------------------------------- #


def broker_utc_offset(local_dt: datetime) -> int:
    """Empirically calibrated broker offset: UTC+3 through Oct, UTC+2 from Nov.

    Verified against M1 chart prices: Sep-Oct UTC+3 = 99.65%/99.64% in-candle,
    Nov-Dec UTC+2 = 99.71%/98.74%. The switch occurs over the Oct 31 / Nov 1
    weekend (it is NOT the EU DST last-Sunday-of-October rule: Oct 25-31 is +3).
    """
    return 3 if local_dt < datetime(local_dt.year, 11, 1, 0, 0, 0) else 2


def parse_mt5_report(path: Path) -> pd.DataFrame:
    """Parse the Positions section of MT5 ``ReportHistory-amir.csv``."""
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))

    # Find the Positions header row and stop at the "Orders" section.
    start = next(
        i for i, r in enumerate(rows)
        if len(r) > 6 and r[0] == "Time" and r[1] == "Position" and r[6] == "S / L"
    )
    end = next(
        (i for i in range(start + 1, len(rows)) if rows[i][0].strip() == "Orders"),
        len(rows),
    )

    def num(s: str) -> float:
        return float(s.replace(" ", "").replace(",", ".")) if s.strip() else 0.0

    records = []
    for r in rows[start + 1 : end]:
        if len(r) < 13 or not r[0].startswith("2026."):
            continue
        side = r[3].strip().lower()
        if side not in ("buy", "sell"):
            continue
        t_open_local = datetime.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S")
        t_close_local = datetime.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S")
        off = broker_utc_offset(t_open_local)
        records.append(
            {
                "ticket": int(r[1]),
                "symbol": r[2].strip(),
                "type": side.upper(),
                "lot": num(r[4]),
                "open_time": (t_open_local - timedelta(hours=off)).replace(tzinfo=timezone.utc),
                "open_price": num(r[5]),
                "sl": num(r[6]),
                "tp": num(r[7]),
                "close_time": (t_close_local - off * timedelta(hours=1)).replace(
                    tzinfo=timezone.utc
                ),
                "close_price": num(r[9]),
                "commission": num(r[10]),
                "swap": num(r[11]),
                "pnl": num(r[12]),
                "broker_offset_hours": off,
                "open_local": r[0].strip(),
                "close_local": r[8].strip(),
            }
        )
    return pd.DataFrame(records).sort_values(["open_time", "ticket"]).reset_index(drop=True)


def load_m1_charts(data_dir: Path) -> pd.DataFrame:
    """Load and merge ``history/*/chart_1m.csv.gz`` into a UTC M1 frame."""
    files = sorted(data_dir.glob("history/*/chart_1m.csv.gz"))
    if not files:
        raise FileNotFoundError(f"No history/*/chart_1m.csv.gz under {data_dir}")
    frames = [pd.read_csv(f) for f in files]
    m1 = (
        pd.concat(frames, ignore_index=True)
        .drop_duplicates(subset=["minute_ts"])
        .sort_values("minute_ts")
        .reset_index(drop=True)
    )
    m1["time"] = m1["minute_ts"].astype("int64")
    return m1


def aggregate_mtf(m1: pd.DataFrame, minutes: int) -> pd.DataFrame:
    """Deterministically aggregate M1 candles into an M5/M15/H1/H4 frame."""
    bucket = m1["time"].astype("int64") // (minutes * 60) * (minutes * 60)
    tmp = m1.assign(_bucket=bucket)
    out = tmp.groupby("_bucket", sort=True).agg(
        time=("_bucket", "first"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("ticks", "sum"),
    ).reset_index(drop=True)
    return out


def build_pivots(candles: pd.DataFrame, arms: int = PIVOT_ARMS) -> dict[str, np.ndarray]:
    """Fractal swing highs / lows: ``arms`` bars strictly beyond on each side."""
    high = candles["high"].to_numpy(dtype=float)
    low = candles["low"].to_numpy(dtype=float)
    n = len(high)
    ph = np.full(n, np.nan)
    pl = np.full(n, np.nan)
    if n > 2 * arms:
        for i in range(arms, n - arms):
            left_h, right_h = high[i - arms : i], high[i + 1 : i + arms + 1]
            left_l, right_l = low[i - arms : i], low[i + 1 : i + arms + 1]
            if high[i] > left_h.max() and high[i] >= right_h.max():
                ph[i] = high[i]
            if low[i] < left_l.min() and low[i] <= right_l.min():
                pl[i] = low[i]
    return {
        "time": to_epoch_s(candles["time"]),
        "high": ph,
        "low": pl,
        "high_idx": np.flatnonzero(~np.isnan(ph)),
        "low_idx": np.flatnonzero(~np.isnan(pl)),
    }


def detect_broker_offset(
    trades: pd.DataFrame,
    candles_m5: pd.DataFrame,
    candidates: tuple[int, ...] = OFFSET_CANDIDATES,
    spread_tol_usd: float = 5.0,
) -> dict[str, Any]:
    """Pick the broker UTC offset(s) that maximise price-in-candle alignment.

    ``trades["open_time"]`` must be *naive broker local time* here.
    """
    ts = to_epoch_s(candles_m5["time"])
    lows = candles_m5["low"].to_numpy(dtype=float)
    highs = candles_m5["high"].to_numpy(dtype=float)
    local_dt = pd.to_datetime(trades["open_time"]).to_numpy()
    px = trades["open_price"].to_numpy(dtype=float)
    months = pd.to_datetime(trades["open_time"]).dt.strftime("%Y-%m").to_numpy()

    scores = []
    for off in candidates:
        utc = local_dt - np.timedelta64(off, "h")
        utc_s = utc.astype("datetime64[s]").astype("int64")
        idx = np.searchsorted(ts, utc_s, side="right") - 1
        valid = idx >= 0
        ok = np.zeros(len(utc_s), dtype=bool)
        ok[valid] = (px[valid] >= lows[idx[valid]] - spread_tol_usd) & (
            px[valid] <= highs[idx[valid]] + spread_tol_usd
        )
        scores.append({"offset_hours": off, "ok": int(ok.sum()), "total": len(ok),
                       "pct": round(float(ok.mean() * 100), 2)})
        trades[f"_off_{off}"] = ok

    best = max(scores, key=lambda s: s["pct"])
    per_month = {}
    for m in sorted(set(months)):
        mask = months == m
        bm = max(
            (
                {
                    "offset_hours": s["offset_hours"],
                    "pct": round(float(trades.loc[mask, f"_off_{s['offset_hours']}"].mean() * 100), 2),
                }
                for s in scores
            ),
            key=lambda d: d["pct"],
        )
        per_month[m] = bm
    trades = trades.drop(columns=[f"_off_{o}" for o in candidates])
    return {"best": best, "scores": scores, "per_month": per_month}


# --------------------------------------------------------------------------- #
# Core engine (faithful to the supplied specification + extensions)
# --------------------------------------------------------------------------- #


class AmirStopLossAuditor:
    """Per-trade forensic audit of entry timing, pivots, ATR and stop models."""

    def __init__(
        self,
        trades_df: pd.DataFrame,
        candles_m5_df: pd.DataFrame,
        candles_mtf: dict[str, pd.DataFrame] | None = None,
        spread_tol_usd: float = 5.0,
    ):
        self.trades = trades_df.copy()
        self.candles = candles_m5_df.copy()
        self.spread_tol_usd = spread_tol_usd

        self.trades["open_time"] = pd.to_datetime(self.trades["open_time"])
        self.trades["close_time"] = pd.to_datetime(self.trades["close_time"])
        self.candles["time"] = pd.to_datetime(self.candles["time"])
        self.candles = self.candles.sort_values("time").reset_index(drop=True)
        if "volume" not in self.candles.columns:
            self.candles["volume"] = 0

        self.candles["time_s"] = to_epoch_s(self.candles["time"])
        self._calculate_indicators()

        # Multi-timeframe frames + fractal pivots
        self.mtf: dict[str, pd.DataFrame] = {}
        self.pivots: dict[str, dict[str, np.ndarray]] = {}
        if candles_mtf:
            for key, df in candles_mtf.items():
                d = df.copy()
                if not pd.api.types.is_datetime64_any_dtype(d["time"]):
                    d["time"] = pd.to_datetime(d["time"], utc=True)
                d = d.sort_values("time").reset_index(drop=True)
                d["time_s"] = to_epoch_s(d["time"])
                self.mtf[key] = d
                self.pivots[key] = build_pivots(d)
        else:
            # Derive higher timeframes directly from the M5 frame
            base = self.candles.copy()
            base["bucket"] = base["time_s"] - (base["time_s"] % 300)
            for tf, mins in PIVOT_TFS:
                step = mins * 60
                d = base.assign(_b=base["time_s"] - (base["time_s"] % step)).groupby(
                    "_b", sort=True
                ).agg(
                    time=("time", "first"),
                    time_s=("_b", "first"),
                    open=("open", "first"),
                    high=("high", "max"),
                    low=("low", "min"),
                    close=("close", "last"),
                ).reset_index(drop=True)
                self.mtf[tf] = d
                self.pivots[tf] = build_pivots(d)
        self._build_basket_index()

    @staticmethod
    def _get_pip_size(symbol: str) -> float:
        s = symbol.upper()
        if "JPY" in s:
            return 0.01
        if "XAU" in s or "GOLD" in s:
            return 0.1
        if "BTC" in s:
            return 1.0
        return 0.0001

    def _calculate_indicators(self) -> None:
        high_low = self.candles["high"] - self.candles["low"]
        high_close = (self.candles["high"] - self.candles["close"].shift()).abs()
        low_close = (self.candles["low"] - self.candles["close"].shift()).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        self.candles["atr_14"] = tr.rolling(14).mean()
        self.candles["atr_36"] = tr.rolling(36).mean()  # ~M15 equivalent
        self._ts = self.candles["time_s"].to_numpy(dtype="int64")
        self._low = self.candles["low"].to_numpy(dtype=float)
        self._high = self.candles["high"].to_numpy(dtype=float)
        self._atr14 = self.candles["atr_14"].to_numpy(dtype=float)
        self._atr36 = self.candles["atr_36"].to_numpy(dtype=float)

    def _build_basket_index(self) -> None:
        """Pre-sort close times for basket/parallel-position evidence."""
        self._close_s = np.sort(to_epoch_s(self.trades["close_time"]))
        self._open_s = np.sort(to_epoch_s(self.trades["open_time"]))

    def _window_extreme(self, t_s: int, minutes: int, direction: str) -> tuple[float, float]:
        """Return (high, low) of M5 candles in [t - minutes, t)."""
        lo_t, hi_t = t_s - minutes * 60, t_s
        i0 = int(np.searchsorted(self._ts, lo_t, side="left"))
        i1 = int(np.searchsorted(self._ts, hi_t, side="left"))
        if i1 <= i0:
            return float("nan"), float("nan")
        return float(self._high[i0:i1].max()), float(self._low[i0:i1].min())

    def _nearest_pivot(self, t_s: int, direction: str, tf: str) -> tuple[float, float]:
        """Nearest fractal swing (price, distance_seconds) in the 4h pre-entry window."""
        pv = self.pivots.get(tf)
        if not pv:
            return float("nan"), float("nan")
        col = "low" if direction == "BUY" else "high"
        idx = pv["low_idx"] if direction == "BUY" else pv["high_idx"]
        vals = pv[col]
        ptime = pv["time"]
        i0 = int(np.searchsorted(ptime, t_s - 4 * 3600, side="left"))
        i1 = int(np.searchsorted(ptime, t_s - 300, side="left"))
        if i1 <= i0:
            return float("nan"), float("nan")
        cand = idx[(idx >= i0) & (idx < i1)]
        if len(cand) == 0:
            return float("nan"), float("nan")
        # Closest in time to entry (visual swing the trader would have seen last)
        pick = cand[np.argmin(np.abs(ptime[cand] - t_s))]
        return float(vals[pick]), float(t_s - ptime[pick])

    def analyze_all_trades(self) -> pd.DataFrame:
        return pd.DataFrame([a for _, t in self.trades.iterrows() if (a := self._audit_single_trade(t))])

    # ruff: noqa: PLR0912,PLR0915
    def _audit_single_trade(self, trade: pd.Series) -> dict:
        t_open = pd.Timestamp(trade["open_time"])
        t_close = pd.Timestamp(trade["close_time"])
        t_open_s = int(to_epoch_s(pd.Series([t_open]))[0])
        t_close_s = int(to_epoch_s(pd.Series([t_close]))[0])
        symbol = str(trade.get("symbol", "XAUUSD"))
        direction = str(trade["type"]).upper()
        pip = self._get_pip_size(symbol)
        entry_price = float(trade["open_price"])
        sl_price = float(trade.get("sl", 0.0) or 0.0)
        tp_price = float(trade.get("tp", 0.0) or 0.0)
        pnl = float(trade.get("pnl", 0.0) or 0.0)
        has_real_sl = sl_price > 0

        # 1. Timezone health check (exact user formula + spread-aware M5 check)
        i_entry = int(np.searchsorted(self._ts, t_open_s, side="right")) - 1
        if i_entry < 0:
            return None
        ec = self.candles.iloc[i_entry]
        time_diff_sec = t_open_s - int(ec["time_s"])
        is_price_inside_candle = (
            ec["low"] - (2 * pip) <= entry_price <= ec["high"] + (2 * pip)
        )
        price_in_range_spread = (
            ec["low"] - self.spread_tol_usd <= entry_price <= ec["high"] + self.spread_tol_usd
        )

        # 2. Multi-window pre-entry extremes (exact user windows)
        w: dict[str, tuple[float, float]] = {}
        for name, mins in LOOKBACK_WINDOWS:
            w[name] = self._window_extreme(t_open_s, mins, direction)
        high_15m, low_15m = w["15m"]
        high_30m, low_30m = w["30m"]
        high_60m, low_60m = w["60m"]
        high_4h, low_4h = w["4h"]
        if math.isnan(high_60m):
            return None

        if direction == "BUY":
            delta_low_15m_pips = (low_15m - sl_price) / pip if has_real_sl else np.nan
            delta_low_30m_pips = (low_30m - sl_price) / pip if has_real_sl else np.nan
            delta_low_60m_pips = (low_60m - sl_price) / pip if has_real_sl else np.nan
            delta_low_4h_pips = (low_4h - sl_price) / pip if has_real_sl else np.nan
            relevant_swing_60m = low_60m
        else:
            delta_low_15m_pips = (sl_price - high_15m) / pip if has_real_sl else np.nan
            delta_low_30m_pips = (sl_price - high_30m) / pip if has_real_sl else np.nan
            delta_low_60m_pips = (sl_price - high_60m) / pip if has_real_sl else np.nan
            delta_low_4h_pips = (sl_price - high_4h) / pip if has_real_sl else np.nan
            relevant_swing_60m = high_60m

        anchor_delta_pips = (
            abs(sl_price - relevant_swing_60m) / pip if has_real_sl else -999.0
        )
        current_atr = float(ec["atr_14"])
        atr36 = float(ec["atr_36"])
        actual_sl_pips = abs(entry_price - sl_price) / pip if has_real_sl else np.nan
        sl_to_atr_ratio = (
            (actual_sl_pips * pip) / current_atr
            if has_real_sl and current_atr > 0
            else np.nan
        )
        sl_to_atr36_ratio = (
            (actual_sl_pips * pip) / atr36 if has_real_sl and atr36 > 0 else np.nan
        )

        # 4. Post-trade path: MFE / MAE / SL hit / stop hunt
        i0 = int(np.searchsorted(self._ts, t_open_s, side="left"))
        i1 = int(np.searchsorted(self._ts, t_close_s, side="right"))
        during = self.candles.iloc[i0:i1] if i1 > i0 else ec.to_frame().T
        min_during = float(during["low"].min())
        max_during = float(during["high"].max())
        d = 1 if direction == "BUY" else -1
        mfe_price = max_during if d == 1 else min_during
        mae_price = min_during if d == 1 else max_during
        mfe_pips = (mfe_price - entry_price) * d / pip
        mae_pips = (entry_price - mae_price) * d / pip

        trade_lifetime_min = (t_close - t_open).total_seconds() / 60.0
        was_sl_hit = False
        was_stop_hunted = False
        hunt_excess_pips = np.nan
        if has_real_sl:
            if direction == "BUY":
                if min_during <= sl_price:
                    was_sl_hit = True
                    hunt_excess_pips = (sl_price - min_during) / pip
            else:
                if max_during >= sl_price:
                    was_sl_hit = True
                    hunt_excess_pips = (max_during - sl_price) / pip
            if was_sl_hit and hunt_excess_pips <= 3.0 and pnl <= 0:
                was_stop_hunted = True

        # 5. Model classification (exact user rules when SL exists)
        if not has_real_sl:
            classified_model = MODEL_NONE
        elif (
            trade_lifetime_min > 180
            and not was_sl_hit
            and abs(pnl) < 15
        ):
            classified_model = MODEL_TIME
        elif anchor_delta_pips <= 3.5:
            classified_model = MODEL_LOCAL
        elif abs(delta_low_4h_pips) <= 4.0:
            classified_model = MODEL_H4
        elif abs(actual_sl_pips / 5.0 - round(actual_sl_pips / 5.0)) < 1e-6:
            classified_model = MODEL_ROUND
        else:
            classified_model = MODEL_BUFFER

        # 6. Multi-timeframe pivot alignment (M5 / M15 / H1 / H4)
        ref_price = sl_price if has_real_sl else mae_price
        pivot_dist: dict[str, float] = {}
        pivot_price: dict[str, float] = {}
        pivot_age: dict[str, float] = {}
        for tf, _ in PIVOT_TFS:
            p_px, p_age = self._nearest_pivot(t_open_s, direction, tf)
            pivot_price[tf] = p_px
            pivot_age[tf] = p_age
            pivot_dist[tf] = abs(ref_price - p_px) / pip if not math.isnan(p_px) else np.nan
        valid_tf = {tf: v for tf, v in pivot_dist.items() if not math.isnan(v)}
        aligned_tf = min(valid_tf, key=valid_tf.get) if valid_tf else "NONE"
        aligned_dist = valid_tf[aligned_tf] if valid_tf else np.nan

        # 7. Basket / clustered-exit evidence
        lo_c = int(np.searchsorted(self._close_s, t_close_s - 5, side="left"))
        hi_c = int(np.searchsorted(self._close_s, t_close_s + 5, side="right"))
        basket_close_5s = max(1, hi_c - lo_c)
        started = int(np.searchsorted(self._open_s, t_close_s, side="right"))
        # Positions open immediately before t_close_s, including those closing
        # simultaneously (same-second basket liquidation).
        closed_before = int(np.searchsorted(self._close_s, t_close_s, side="left"))
        concurrent_open = max(1, started - closed_before)

        return {
            "Ticket": trade.get("ticket", trade.name),
            "Symbol": symbol,
            "Type": direction,
            "Lot": float(trade.get("lot", 0.0) or 0.0),
            "Entry_Time": t_open.strftime("%Y-%m-%d %H:%M"),
            "Close_Time": t_close.strftime("%Y-%m-%d %H:%M"),
            "Broker_Offset_Hours": float(trade.get("broker_offset_hours", np.nan)),
            "Time_Sync_Sec": int(time_diff_sec),
            "Price_In_Range": "✅" if is_price_inside_candle else "❌ خطا در همگامی",
            "Price_In_Range_Spread": "✅" if price_in_range_spread else "❌",
            "Entry_Price": entry_price,
            "Close_Price": float(trade["close_price"]),
            "TP_Price": tp_price,
            "Amir_SL": sl_price if has_real_sl else np.nan,
            "SL_Source": "MT5_S/L" if has_real_sl else "NONE",
            "SL_Pips": round(actual_sl_pips, 1) if has_real_sl else np.nan,
            "High_15m": high_15m,
            "Low_15m": low_15m,
            "High_30m": high_30m,
            "Low_30m": low_30m,
            "High_60m": high_60m,
            "Low_60m": low_60m,
            "High_4h": high_4h,
            "Low_4h": low_4h,
            "Delta_15m_Pips": round(delta_low_15m_pips, 1) if has_real_sl else np.nan,
            "Delta_30m_Pips": round(delta_low_30m_pips, 1) if has_real_sl else np.nan,
            "Delta_60m_Pips": round(delta_low_60m_pips, 1) if has_real_sl else np.nan,
            "Delta_4h_Pips": round(delta_low_4h_pips, 1) if has_real_sl else np.nan,
            "Swing_60m": relevant_swing_60m,
            "Dist_to_Swing_Pips": round(anchor_delta_pips, 1) if has_real_sl else -999.0,
            "Dist_to_H4_Pips": round(abs(delta_low_4h_pips), 1) if has_real_sl else np.nan,
            "ATR_14": round(current_atr, 3),
            "ATR_36": round(atr36, 3),
            "ATR_14_Pips": round(current_atr / pip, 1),
            "SL_ATR_Ratio": round(sl_to_atr_ratio, 2) if has_real_sl else np.nan,
            "SL_ATR36_Ratio": round(sl_to_atr36_ratio, 2) if has_real_sl else np.nan,
            "Hold_Duration_Min": int(trade_lifetime_min),
            "MFE_Price": mfe_price,
            "MAE_Price": mae_price,
            "MFE_Pips": round(mfe_pips, 1),
            "MAE_Pips": round(mae_pips, 1),
            "MAE_ATR_Ratio": round((mae_pips * pip) / current_atr, 2) if current_atr > 0 else np.nan,
            "SL_Hit": "بله" if was_sl_hit else ("خیر" if has_real_sl else "N/A (بدون SL)"),
            "Stop_Hunted": (
                "⚠️ بله (شکار شد)" if was_stop_hunted else ("خیر" if has_real_sl else "N/A (بدون SL)")
            ),
            "Hunt_Excess_Pips": round(hunt_excess_pips, 2) if not math.isnan(hunt_excess_pips) else np.nan,
            "Pivot_M5_Price": pivot_price.get("M5", np.nan),
            "Pivot_M15_Price": pivot_price.get("M15", np.nan),
            "Pivot_H1_Price": pivot_price.get("H1", np.nan),
            "Pivot_H4_Price": pivot_price.get("H4", np.nan),
            "Pivot_M5_Dist_Pips": round(pivot_dist.get("M5", np.nan), 1)
            if not math.isnan(pivot_dist.get("M5", np.nan)) else np.nan,
            "Pivot_M15_Dist_Pips": round(pivot_dist.get("M15", np.nan), 1)
            if not math.isnan(pivot_dist.get("M15", np.nan)) else np.nan,
            "Pivot_H1_Dist_Pips": round(pivot_dist.get("H1", np.nan), 1)
            if not math.isnan(pivot_dist.get("H1", np.nan)) else np.nan,
            "Pivot_H4_Dist_Pips": round(pivot_dist.get("H4", np.nan), 1)
            if not math.isnan(pivot_dist.get("H4", np.nan)) else np.nan,
            "Aligned_Pivot_TF": aligned_tf,
            "Aligned_Pivot_Price": pivot_price.get(aligned_tf, np.nan) if aligned_tf != "NONE" else np.nan,
            "Aligned_Pivot_Dist_Pips": round(aligned_dist, 1) if not math.isnan(aligned_dist) else np.nan,
            "Basket_Close_Count_5s": basket_close_5s,
            "Concurrent_Open": concurrent_open,
            "PnL": round(pnl, 2),
            "Classified_Model": classified_model,
        }


# --------------------------------------------------------------------------- #
# Reporting
# --------------------------------------------------------------------------- #


def print_comprehensive_report(
    audit_df: pd.DataFrame,
    title: str = "گزارش جامع کالبدشکافی رفتار استاپ‌های امیر و کیفیت داده‌ها",
) -> None:
    """Textual high-density diagnostic report (Persian, faithful to spec)."""
    print("=" * 110)
    print(f"📊 {title}")
    print("=" * 110)

    print("\n[۱] جدول ارزیابی پارامتریک معاملات (نمونه ۱۲ ردیف اول):")
    cols_to_show = [
        "Ticket",
        "Type",
        "Entry_Time",
        "Price_In_Range",
        "SL_Source",
        "SL_Pips",
        "Dist_to_Swing_Pips",
        "Hold_Duration_Min",
        "Stop_Hunted",
        "Aligned_Pivot_TF",
        "Classified_Model",
    ]
    cols = [c for c in cols_to_show if c in audit_df.columns]
    print(audit_df[cols].head(12).to_string(index=False))

    total = len(audit_df)
    if total == 0:
        print("هیچ معامله‌ای برای ممیزی یافت نشد.")
        return

    time_sync_ok = int((audit_df["Price_In_Range"] == "✅").sum())
    spread_ok = int((audit_df.get("Price_In_Range_Spread", audit_df["Price_In_Range"]) == "✅").sum())
    real_sl = audit_df[audit_df["SL_Source"] == "MT5_S/L"] if "SL_Source" in audit_df else audit_df
    n_real_sl = len(real_sl)
    model_counts = audit_df["Classified_Model"].value_counts()
    stop_hunted_count = int(audit_df["Stop_Hunted"].astype(str).str.contains("بله").sum())
    avg_sl_pips = float(real_sl["SL_Pips"].mean()) if n_real_sl else float("nan")
    median_dist = (
        float(real_sl[real_sl["Dist_to_Swing_Pips"] != -999]["Dist_to_Swing_Pips"].median())
        if n_real_sl
        else float("nan")
    )

    print("\n" + "-" * 110)
    print("[۲] نتایج آماری موتور تشخیصی:")
    print(
        f" • درصد سلامت و همگامی زمانی دیتا (Timezone Sync, M5 ±2pip): "
        f"{round((time_sync_ok / total) * 100, 1)}% ({time_sync_ok}/{total})"
    )
    print(
        f" • درصد همگامی با تحمل اسپرد (M5 ±$5):                      "
        f"{round((spread_ok / total) * 100, 1)}% ({spread_ok}/{total})"
    )
    print(
        f" • معاملات دارای استاپ واقعی در ستون S/L متاتریدر:            "
        f"{n_real_sl}/{total} ({round((n_real_sl / total) * 100, 1)}%)"
    )
    print(f" • میانه فاصله استاپ واقعی تا سقف/کف ۱ ساعت قبل:             {median_dist} پیپ")
    print(f" • میانگین طول استاپ‌های واقعی:                             {round(avg_sl_pips, 1) if n_real_sl else 'N/A'} پیپ")
    print(
        f" • نرخ شکار استاپ دقیقاً روی مقاومت/حمایت (Hunt):            "
        f"{round((stop_hunted_count / total) * 100, 1)}% ({stop_hunted_count} معامله)"
    )

    print("\n[۳] توزیع مدل‌های استاپ امیر در این جامعه آماری:")
    for model_name in MODEL_ORDER:
        count = int(model_counts.get(model_name, 0))
        if count:
            print(f"   ► {model_name}: {count} معامله ({round((count / total) * 100, 1)}%)")
    for model_name, count in model_counts.items():
        if model_name not in MODEL_ORDER:
            print(f"   ► {model_name}: {count} معامله ({round((count / total) * 100, 1)}%)")

    if "Aligned_Pivot_TF" in audit_df.columns:
        ref_label = "استاپ" if n_real_sl else "حداکثر جابه‌جایی مخالف (MAE، پروکسی)"
        print(f"\n[۴] نزدیک‌ترین پیوت فراکتال به {ref_label} (M5/M15/H1/H4):")
        tf_counts = audit_df["Aligned_Pivot_TF"].value_counts()
        for tf in ("M5", "M15", "H1", "H4", "NONE"):
            c = int(tf_counts.get(tf, 0))
            if c:
                print(f"   ► {tf:<4}: {c} معامله ({round((c / total) * 100, 1)}%)")
        d = audit_df["Aligned_Pivot_Dist_Pips"].dropna()
        if len(d):
            print(
                f"   ► فاصلهٔ میانه تا پیوت: {round(float(d.median()), 2)} پیپ | "
                f"≤3.5 پیپ: {int((d <= 3.5).sum())} ({round(float((d <= 3.5).mean() * 100), 1)}%)"
            )

    if "Basket_Close_Count_5s" in audit_df.columns:
        print("\n[۵] شواهد خروج سبدی / زمانی (Basket Exit Evidence):")
        b5 = audit_df["Basket_Close_Count_5s"]
        conc = audit_df["Concurrent_Open"]
        hold = audit_df["Hold_Duration_Min"]
        print(
            f" • بسته‌شده در بازهٔ ±۵ ثانیه با حداقل یک معاملهٔ دیگر: "
            f"{int((b5 >= 2).sum())}/{total} ({round(float((b5 >= 2).mean() * 100), 1)}%)"
        )
        print(
            f" • میانهٔ تعداد پوزیشن باز همزمان هنگام خروج: {float(conc.median()):.0f} "
            f"(P75={float(conc.quantile(.75)):.0f}, P90={float(conc.quantile(.9)):.0f}, Max={int(conc.max())})"
        )
        if "PnL" in audit_df.columns:
            win = audit_df[audit_df["PnL"] > 0]
            loss = audit_df[audit_df["PnL"] <= 0]
            if len(win) and len(loss):
                print(
                    f" • میانهٔ مدت نگهداری: برنده {float(win['Hold_Duration_Min'].median()):.0f} دقیقه "
                    f"در برابر بازنده {float(loss['Hold_Duration_Min'].median()):.0f} دقیقه"
                )
                print(
                    f" • میانهٔ MAE: برنده {float(win['MAE_Pips'].median()):.1f} پیپ | "
                    f"بازنده {float(loss['MAE_Pips'].median()):.1f} پیپ"
                )
        print(f" • میانهٔ مدت نگهداری کل: {float(hold.median()):.0f} دقیقه")
    print("=" * 110)


def counterfactual_pivot_sl_study(
    audit_df: pd.DataFrame, tf: str = "M15", pip: float = 0.1
) -> pd.DataFrame:
    """Test the 'pivot SL + ATR buffer' hypothesis against Amir's actual PnL.

    Candidate SL = nearest pre-entry fractal pivot on ``tf`` shifted by
    ``k * ATR14`` away from the trade. Hit detection uses the exact adverse
    excursion (MAE_Price) of the M5 path. If not hit, the trade keeps Amir's
    real PnL. This is an approximate counterfactual (spread/commission and
    path-dependent re-entry are not modelled).
    """
    p_col = f"Pivot_{tf}_Price"
    if p_col not in audit_df:
        return pd.DataFrame()
    df = audit_df.dropna(subset=[p_col, "ATR_14"]).copy()
    d = np.where(df["Type"] == "BUY", 1.0, -1.0)
    rows = []
    for k in (0.0, 0.5, 1.0, 1.5, 2.0, 3.0):
        sl = df[p_col].to_numpy() - d * k * df["ATR_14"].to_numpy()
        adverse = df["MAE_Price"].to_numpy()
        hit = np.where(d > 0, adverse <= sl, adverse >= sl)
        excess_pips = np.where(d > 0, (sl - adverse) / pip, (adverse - sl) / pip)
        # Liquidity-grab proxy: pivot pierced <=3 pips, yet Amir's trade ended profitable
        hunted = hit & (excess_pips <= 3.0) & (df["PnL"].to_numpy() > 0)
        pnl_cf = np.where(
            hit, d * (sl - df["Entry_Price"].to_numpy()) * df["Lot"].to_numpy() * 100.0,
            df["PnL"].to_numpy(),
        )
        gross_win = pnl_cf[pnl_cf > 0].sum()
        gross_loss = -pnl_cf[pnl_cf <= 0].sum()
        rows.append(
            {
                "Buffer_ATR14": k,
                "N": len(df),
                "SL_Hit_Pct": round(float(hit.mean() * 100), 1),
                "Hunt_Proxy_Pct": round(float(hunted.mean() * 100), 1),
                "Win_Rate_Pct": round(float((pnl_cf > 0).mean() * 100), 1),
                "Net_USD": round(float(pnl_cf.sum()), 2),
                "PF": round(float(gross_win / gross_loss), 2) if gross_loss > 0 else np.inf,
            }
        )
    return pd.DataFrame(rows)


def print_counterfactual_report(audit_df: pd.DataFrame, tf: str = "M15") -> None:
    study = counterfactual_pivot_sl_study(audit_df, tf=tf)
    if study.empty:
        return
    actual_net = float(audit_df["PnL"].sum())
    gross_win = float(audit_df.loc[audit_df["PnL"] > 0, "PnL"].sum())
    gross_loss = float(-audit_df.loc[audit_df["PnL"] <= 0, "PnL"].sum())
    print(f"\n[۶] آزمون خنثی فرضیه «استاپ روی پیوت {tf} + بافر ATR» (Counterfactual):")
    print(
        f" • واقعیت امیر (بدون SL): Net=${actual_net:,.2f} | WR="
        f"{(audit_df['PnL'] > 0).mean() * 100:.1f}% | PF={gross_win / gross_loss:.2f}"
    )
    print(study.to_string(index=False))
    print(" • توضیح: فرض می‌کند معامله تا خروج واقعی امیر ادامه می‌یابد مگر اینکه SL فرضی خورده شود؛")
    print("   اسپرد/کمیسیون و ورود مجدد مدل‌سازی نشده‌اند (صرفاً راستی‌آزمایی جهت بافر، نه استراتژی).")


# --------------------------------------------------------------------------- #
# Mock run (user's specification) and real-data run
# --------------------------------------------------------------------------- #


def run_mock_audit() -> pd.DataFrame:
    """Deterministic reproduction of the supplied mock test."""
    now = datetime(2024, 1, 15, 10, 0)
    rng = np.random.default_rng(42)
    candle_records = []
    base_price = 1.1000
    for i in range(120):
        t = now - timedelta(minutes=(120 - i) * 5)
        candle_records.append(
            {
                "time": t,
                "open": base_price,
                "high": base_price + rng.uniform(0.0005, 0.0015),
                "low": base_price - rng.uniform(0.0005, 0.0015),
                "close": base_price + rng.uniform(-0.0004, 0.0004),
                "volume": 1000,
            }
        )
        base_price = candle_records[-1]["close"]
    candles_df = pd.DataFrame(candle_records)
    trades_sample = pd.DataFrame(
        [
            {"ticket": 101, "symbol": "EURUSD", "type": "SELL",
             "open_time": now - timedelta(minutes=150), "open_price": 1.1020,
             "sl": 1.1042, "tp": 1.0980, "close_time": now - timedelta(minutes=90),
             "close_price": 1.1043, "pnl": -23.0},
            {"ticket": 102, "symbol": "EURUSD", "type": "BUY",
             "open_time": now - timedelta(minutes=240), "open_price": 1.0990,
             "sl": 1.0950, "tp": 1.1070, "close_time": now - timedelta(minutes=20),
             "close_price": 1.0998, "pnl": 8.0},
            {"ticket": 103, "symbol": "EURUSD", "type": "BUY",
             "open_time": now - timedelta(minutes=60), "open_price": 1.1010,
             "sl": 1.0980, "tp": 1.1060, "close_time": now - timedelta(minutes=10),
             "close_price": 1.1050, "pnl": 40.0},
        ]
    )
    auditor = AmirStopLossAuditor(trades_sample, candles_df)
    return auditor.analyze_all_trades()


def load_real_data(data_dir: Path) -> tuple[pd.DataFrame, dict[str, pd.DataFrame]]:
    """Load real Amir trades (UTC-normalised) plus M5/M15/H1/H4 candles."""
    trades = parse_mt5_report(data_dir / "ReportHistory-amir.csv")
    m1 = load_m1_charts(data_dir)
    mtf = {tf: aggregate_mtf(m1, mins) for tf, mins in PIVOT_TFS}
    m5 = mtf["M5"].copy()
    m5["time"] = pd.to_datetime(m5["time"], unit="s", utc=True)
    for tf in mtf:
        mtf[tf]["time"] = pd.to_datetime(mtf[tf]["time"], unit="s", utc=True)
    return trades, {"M5": m5, **{k: v for k, v in mtf.items() if k != "M5"}}


def timezone_health_check(trades: pd.DataFrame, candles_m5: pd.DataFrame) -> dict[str, Any]:
    """Empirical offset sweep using naive broker-local entry times."""
    local = trades[["open_time", "open_price"]].copy()
    local["open_time"] = trades["open_local"]
    return detect_broker_offset(local, candles_m5)


def run_real_audit(data_dir: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    trades, mtf = load_real_data(data_dir)
    tz = timezone_health_check(trades, mtf["M5"])
    auditor = AmirStopLossAuditor(trades, mtf["M5"], candles_mtf=mtf)
    audit = auditor.analyze_all_trades()
    # Sanity check against history/*/amir_trades.csv
    archive = pd.concat(
        [pd.read_csv(p) for p in sorted(data_dir.glob("history/*/amir_trades.csv"))],
        ignore_index=True,
    )
    meta = {
        "n_trades": len(trades),
        "n_archive_trades": len(archive),
        "archive_pnl_diff": round(
            float(trades["pnl"].sum() - archive["pnl_usd"].sum()), 4
        ),
        "date_from": trades["open_local"].min(),
        "date_to": trades["open_local"].max(),
        "sl_nonzero": int((trades["sl"] > 0).sum()),
        "tp_nonzero": int((trades["tp"] > 0).sum()),
        "timezone": tz,
    }
    return audit, meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Amir stop-loss forensic auditor")
    ap.add_argument("--mode", choices=["auto", "real", "mock"], default="auto")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=None, help="Write CSV/JSON report here")
    ap.add_argument("--top", type=int, default=12, help="Rows in the sample table")
    args = ap.parse_args(argv)

    if args.mode == "mock" or (args.mode == "auto" and not (args.data_dir / "ReportHistory-amir.csv").exists()):
        audit = run_mock_audit()
        print_comprehensive_report(audit, "تست مۆد (Mock Run) — موتور طبقه‌بندی استاپ")
        meta = {"mode": "mock", "n_trades": len(audit)}
    else:
        audit, meta = run_real_audit(args.data_dir)
        tz = meta["timezone"]
        print("=" * 110)
        print("🔎 راستی‌آزمایی همگامی ساعت (Empirical Timezone Sweep)")
        print("=" * 110)
        print(f"  بازهٔ معاملات: {meta['date_from']} تا {meta['date_to']}")
        print(f"  تعداد معاملات: {meta['n_trades']} | آرشیو amir_trades: {meta['n_archive_trades']} "
              f"| اختلاف جمع PnL: ${meta['archive_pnl_diff']:.4f}")
        print(f"  S/L ≠ 0: {meta['sl_nonzero']} | T/P ≠ 0: {meta['tp_nonzero']}")
        print("  امتیاز آفست‌های کاندید (درصد تطابق price-in-candle):")
        for s in tz["scores"]:
            bar = "█" * int(s["pct"] / 4)
            print(f"    UTC{s['offset_hours']:+d}: {s['pct']:6.2f}% ({s['ok']}/{s['total']}) {bar}")
        print("  بهترین آفست به‌تفکیک ماه (تشخیص DST):")
        for m, v in tz["per_month"].items():
            print(f"    {m}: UTC{v['offset_hours']:+d} → {v['pct']:.2f}%")
        print()
        print_comprehensive_report(audit)
        print_counterfactual_report(audit, tf="M15")
        meta = {k: v for k, v in meta.items() if k != "timezone"} | {"timezone": tz}

    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        audit.to_csv(args.out_dir / "amir_stop_audit.csv", index=False)
        summary = {
            "meta": meta,
            "n_features": len(audit.columns),
            "models": audit["Classified_Model"].value_counts().to_dict(),
            "report": {
                "time_sync_ok_pct": round(float((audit["Price_In_Range"] == "✅").mean() * 100), 2),
                "spread_sync_ok_pct": round(
                    float((audit["Price_In_Range_Spread"] == "✅").mean() * 100), 2
                ),
                "basket_5s_pct": round(float((audit["Basket_Close_Count_5s"] >= 2).mean() * 100), 2),
                "concurrent_median": float(audit["Concurrent_Open"].median()),
                "mae_pips_median": float(audit["MAE_Pips"].median()),
                "mae_atr_median": float(audit["MAE_ATR_Ratio"].median()),
                "pnl_sum": round(float(audit["PnL"].sum()), 2),
                "win_rate_pct": round(float((audit["PnL"] > 0).mean() * 100), 2),
            },
            "pivot_tf_distribution": audit["Aligned_Pivot_TF"].value_counts().to_dict(),
        }
        if "TP_Price" in audit.columns:
            study = counterfactual_pivot_sl_study(audit, tf="M15")
            if not study.empty:
                summary["counterfactual_M15"] = study.to_dict(orient="records")
        (args.out_dir / "amir_stop_audit.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        print(f"\n💾 ذخیره شد: {args.out_dir / 'amir_stop_audit.csv'} , amir_stop_audit.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
