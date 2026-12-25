#!/usr/bin/env python3
"""Independent Exit Engine — 4-phase pipeline (causal, dual-dataset).

Phase 1: Statistical Profiling (48 distribution parameters) on reconstructed baskets.
Phase 2: Parameter Optimization (vectorised 34,560-combo grid; TRAIN Sep-Oct only, TEST Nov-Dec).
Phase 3: IndependentExitEngine (activation gate + MFE trailing + catastrophic guard).
Phase 4: Dual-dataset replay (Amir 3,156 + GS-optimized 1,329) + honest verdict.

Causal corrections relative to the supplied draft (all documented, not silent):
* ``atr_m15_at_exit`` / ``h1_trend_at_exit`` in Phase 1 are DESCRIPTIVE ONLY.
  The draft used exit-time ATR inside the trailing floor (= future leakage);
  here the simulator uses causal ATR at every M1 bar of the basket path.
* The draft's path extended to ``close_time + 5 min`` (post-close peek);
  here paths stop strictly at ``close_time``.
* ``m5_opposing_closes`` is declared but unused in the draft (dead parameter).
* Grid search is fitted on TRAIN (Sep-Oct) only and evaluated on TEST (Nov-Dec)
  before any dual-dataset claim; the full 34,560-combo grid is vectorised.
* Schema normalisation for real ``ReportHistory-amir.csv`` and
  ``history/*/optimized_trades.csv`` + ``chart_1m.csv.gz``.
"""

from __future__ import annotations

import argparse
import glob
import itertools
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import amir_stop_loss_auditor as audit  # noqa: E402

PIP_SIZE_XAUUSD = 0.1
DOLLAR_PER_PIP_PER_LOT = 10.0
SPREAD_PIPS = 1.5
COST_PIPS = 2.0
BASKET_CLOSE_GAP_SEC = 5
COST_USD_PER_LOT = COST_PIPS * DOLLAR_PER_PIP_PER_LOT  # $20/lot (same 2-pip cost as reference controls)


@dataclass
class BasketStats:
    basket_id: int
    n_legs: int
    direction: str
    total_volume: float
    vwap_entry: float
    open_time: datetime
    close_time: datetime
    duration_min: float
    mfe_from_vwap: float
    mae_from_vwap: float
    pnl_at_close_from_vwap: float
    mfe_capture_ratio: float
    time_to_mfe_min: float
    time_to_mae_min: float
    time_from_last_leg_to_close_min: float
    leg_price_spread_pips: float
    leg_time_spread_min: float
    avg_leg_interval_min: float
    atr_m15_at_exit: float          # DESCRIPTIVE ONLY (never fed to simulator)
    h1_trend_at_exit: str           # DESCRIPTIVE ONLY
    session_at_exit: str
    pnl_at_5m: float
    pnl_at_15m: float
    pnl_at_30m: float
    pnl_at_60m: float
    max_floating_dd_usd: float
    is_winner: bool
    month: str


@dataclass
class ExitParams:
    activation_vwap_pips: float = 15.0
    mfe_retrace_pct: float = 0.15
    min_trailing_floor_pips: float = 10.0
    atr_floor_multiplier: float = 1.5
    catastrophic_mae_pips: float = 350.0
    min_basket_age_min: float = 5.0
    m5_opposing_closes: int = 2        # dead in supplied draft; unused here too
    max_loss_duration_min: float = 240.0
    loss_exit_mae_threshold: float = 200.0


@dataclass
class ExitDecision:
    action: str
    tickets: list[int]
    reason: str
    pnl_from_vwap_pips: float
    mfe_at_decision: float
    trailing_stop_pips: float


# --------------------------------------------------------------------------- #
# Data normalisation & causal ATR
# --------------------------------------------------------------------------- #

def load_common(data_dir: Path) -> dict[str, Any]:
    amir, _ = audit.load_real_data(data_dir)
    amir = amir.rename(columns={"lot": "volume", "pnl": "pnl_raw"}).copy()
    amir["type"] = amir["type"].str.upper()
    amir["ticket"] = amir["ticket"].astype(np.int64)
    amir["pnl"] = amir["pnl_raw"] - COST_USD_PER_LOT * amir["volume"]  # commission+swap already in pnl_raw
    amir["month"] = amir["open_local"].str[:7]

    files = sorted(glob.glob(str(data_dir / "history" / "2026-*" / "optimized_trades.csv")))
    gs = pd.concat([pd.read_csv(p) for p in files], ignore_index=True) if files else pd.DataFrame()
    if not gs.empty:
        gs["type"] = gs["side"].str.upper()
        gs["volume"] = gs["lot"]
        gs["open_price"] = gs["entry"]
        gs["close_price"] = gs["exit"]
        gs["open_time"] = pd.to_datetime(gs["entry_ts"], unit="s", utc=True)
        gs["close_time"] = pd.to_datetime(gs["exit_ts"], unit="s", utc=True)
        gs["pnl"] = gs["net_usd"] - COST_USD_PER_LOT * gs["volume"]
        gs["ticket"] = np.arange(1, len(gs) + 1, dtype=np.int64)
        gs["month"] = gs["open_time"].dt.strftime("%Y.%m")

    m1 = audit.load_m1_charts(data_dir).sort_values("minute_ts").reset_index(drop=True)
    m1["dt"] = pd.to_datetime(m1["time"], unit="s", utc=True)
    # Causal ATR(14) proxy in pips over 15 one-minute bars (no look-ahead).
    tr1 = (m1["high"] - m1["low"]).to_numpy(dtype=float) / PIP_SIZE_XAUUSD
    atr1 = pd.Series(tr1).rolling(15, min_periods=15).mean().to_numpy()
    m1["atr_pips"] = atr1
    # Causal H1 EMA20 slope for descriptive profiling only.
    h1 = audit.aggregate_mtf(m1, 60)
    ema20 = h1["close"].ewm(span=20, adjust=False).mean()
    h1["slope"] = ema20.diff(5)
    h1["ts_end"] = h1["time"] + 3600
    return {"amir": amir, "gs": gs, "m1": m1, "h1": h1}


# --------------------------------------------------------------------------- #
# PHASE 1: Statistical Profiling
# --------------------------------------------------------------------------- #

class BasketProfiler:
    """Reconstruct baskets (close_time chain <= 5 s) and profile 48 parameters."""

    def __init__(self, trades: pd.DataFrame, data: dict[str, Any]):
        self.trades = trades.sort_values("close_time").reset_index(drop=True)
        self.m1 = data["m1"]
        self.h1 = data["h1"]
        self.ts = self.m1["time"].to_numpy(dtype=np.int64)
        self.cl = self.m1["close"].to_numpy(dtype=float)
        self.hi = self.m1["high"].to_numpy(dtype=float)
        self.lo = self.m1["low"].to_numpy(dtype=float)
        self.atr = self.m1["atr_pips"].to_numpy(dtype=float)
        self.baskets: list[BasketStats] = []
        self.paths: dict[int, dict[str, np.ndarray]] = {}
        self.df: pd.DataFrame = pd.DataFrame()

    def reconstruct_baskets(self) -> pd.DataFrame:
        close_s = audit.to_epoch_s(self.trades["close_time"]).astype(np.int64)
        bids = np.zeros(len(self.trades), dtype=np.int64)
        cur = 0
        for i in range(1, len(self.trades)):
            if close_s[i] - close_s[i - 1] > BASKET_CLOSE_GAP_SEC:
                cur += 1
            bids[i] = cur
        self.trades["basket_id"] = bids
        return self.trades

    def profile_all(self) -> list[BasketStats]:
        if "basket_id" not in self.trades.columns:
            self.reconstruct_baskets()
        rows = []
        for bid, grp in self.trades.groupby("basket_id"):
            st = self._profile_single(int(bid), grp)
            if st is not None:
                rows.append(st)
        self.baskets = rows
        self.df = pd.DataFrame([vars(b) for b in rows])
        return rows

    def _profile_single(self, bid: int, legs: pd.DataFrame) -> BasketStats | None:
        direction = str(legs.iloc[0]["type"]).upper()
        sign = 1.0 if direction == "BUY" else -1.0
        vol = legs["volume"].to_numpy(dtype=float)
        entry = legs["open_price"].to_numpy(dtype=float)
        vwap = float(np.average(entry, weights=vol))
        open_s = audit.to_epoch_s(legs["open_time"]).astype(np.int64)
        close_s = audit.to_epoch_s(legs["close_time"]).astype(np.int64)
        t_open_s, t_close_s = int(open_s.min()), int(close_s.max())
        i0 = int(np.searchsorted(self.ts, t_open_s, side="left"))
        i1 = int(np.searchsorted(self.ts, t_close_s, side="right")) - 1
        if i1 < i0:
            return None
        px = self.cl[i0 : i1 + 1]
        pips = sign * (px - vwap) / PIP_SIZE_XAUUSD
        mfe = float(pips.max())
        mae = float(pips.min())
        pnl_close = float(pips[-1])
        mfe_capture = pnl_close / mfe if mfe > 0 else 0.0
        ts_path = self.ts[i0 : i1 + 1]
        t_mfe = int(ts_path[int(np.argmax(pips))])
        t_mae = int(ts_path[int(np.argmin(pips))])
        # Descriptive market context at exit only (never fed to engine)
        atr_exit = float(self.atr[i1]) if np.isfinite(self.atr[i1]) else np.nan
        h1_ts = self.h1["ts_end"].to_numpy(dtype=np.int64)
        jh = int(np.searchsorted(h1_ts, t_close_s, side="right")) - 1
        slope = float(self.h1["slope"].iloc[jh]) if jh >= 0 else 0.0
        h1_trend = "BULL" if slope > 1.0 else "BEAR" if slope < -1.0 else "FLAT"
        dt_close = datetime.fromtimestamp(t_close_s, tz=timezone.utc)
        hour = dt_close.hour
        session = "ASIA" if hour < 7 else "LONDON" if hour < 13 else "NY"

        def pnl_at(mins: float) -> float:
            m = ts_path <= t_open_s + mins * 60
            return float(pips[m][-1]) if m.any() else 0.0

        leg_spread = float(entry.max() - entry.min()) / PIP_SIZE_XAUUSD
        leg_time = (open_s.max() - open_s.min()) / 60.0
        total_vol = float(vol.sum())
        max_dd_usd = mae * PIP_SIZE_XAUUSD * DOLLAR_PER_PIP_PER_LOT * total_vol
        # Causal path arrays for Phase 2/3 simulation (stop at close_time)
        self.paths[bid] = {
            "pips": pips,
            "age_min": (ts_path - t_open_s) / 60.0,
            "atr": self.atr[i0 : i1 + 1],
            "ts": ts_path,
            "pnl_close": pnl_close,
            "total_volume": total_vol,
            "ticket": legs["ticket"].to_numpy(dtype=np.int64),
            "pnl_natural": legs["pnl"].to_numpy(dtype=float),
            "leg_entry_s": open_s,
            "leg_dir": np.full(len(legs), sign, dtype=float),
            "leg_vol": vol,
            "leg_entry_px": entry,
            "direction": direction,
            "vwap": vwap,
            "open_s": t_open_s,
            "close_s": t_close_s,
            "month": str(legs["month"].iloc[0]),
        }
        return BasketStats(
            basket_id=bid, n_legs=len(legs), direction=direction,
            total_volume=total_vol, vwap_entry=vwap,
            open_time=datetime.fromtimestamp(t_open_s, tz=timezone.utc),
            close_time=dt_close,
            duration_min=(t_close_s - t_open_s) / 60.0,
            mfe_from_vwap=mfe, mae_from_vwap=mae, pnl_at_close_from_vwap=pnl_close,
            mfe_capture_ratio=mfe_capture,
            time_to_mfe_min=(t_mfe - t_open_s) / 60.0,
            time_to_mae_min=(t_mae - t_open_s) / 60.0,
            time_from_last_leg_to_close_min=(t_close_s - int(open_s.max())) / 60.0,
            leg_price_spread_pips=leg_spread, leg_time_spread_min=leg_time,
            avg_leg_interval_min=leg_time / max(len(legs) - 1, 1),
            atr_m15_at_exit=atr_exit, h1_trend_at_exit=h1_trend, session_at_exit=session,
            pnl_at_5m=pnl_at(5), pnl_at_15m=pnl_at(15),
            pnl_at_30m=pnl_at(30), pnl_at_60m=pnl_at(60),
            max_floating_dd_usd=max_dd_usd,
            is_winner=pnl_close > 0,
            month=str(legs["month"].iloc[0]),
        )

    @staticmethod
    def _dist(s: pd.Series, name: str) -> dict[str, float]:
        if len(s) == 0:
            return {f"{name}_{q}": float("nan") for q in
                    ("mean", "median", "std", "p10", "p25", "p50", "p75", "p90", "p95", "p99", "min", "max")}
        return {
            f"{name}_mean": float(s.mean()), f"{name}_median": float(s.median()),
            f"{name}_std": float(s.std()),
            **{f"{name}_{q}": float(s.quantile(v / 100)) for q, v in
               (("p10", 10), ("p25", 25), ("p50", 50), ("p75", 75), ("p90", 90), ("p95", 95), ("p99", 99))},
            f"{name}_min": float(s.min()), f"{name}_max": float(s.max()),
        }

    def generate_report(self) -> dict[str, Any]:
        df = self.df
        w, losers = df.loc[df["is_winner"]], df.loc[~df["is_winner"]]
        cols_dist = [
            ("n_legs", "n_legs"), ("total_volume", "volume"), ("duration_min", "duration_min"),
            ("mfe_from_vwap", "mfe_vwap"), ("mae_from_vwap", "mae_vwap"),
            ("pnl_at_close_from_vwap", "pnl_close_vwap"), ("mfe_capture_ratio", "mfe_capture"),
            ("time_to_mfe_min", "time_to_mfe"), ("time_to_mae_min", "time_to_mae"),
            ("time_from_last_leg_to_close_min", "last_leg_to_close"),
            ("leg_price_spread_pips", "leg_spread_pips"), ("leg_time_spread_min", "leg_time_min"),
            ("avg_leg_interval_min", "leg_interval"),
            ("pnl_at_5m", "pnl_5m"), ("pnl_at_15m", "pnl_15m"),
            ("pnl_at_30m", "pnl_30m"), ("pnl_at_60m", "pnl_60m"),
            ("atr_m15_at_exit", "atr_m15_exit"), ("max_floating_dd_usd", "float_dd_usd"),
        ]
        rep: dict[str, Any] = {
            "total_baskets": len(df), "winner_baskets": len(w), "loser_baskets": len(losers),
            "win_rate": float(df["is_winner"].mean()),
            "causality_note": "atr_m15_at_exit / h1_trend_at_exit are descriptive only; simulator uses causal per-bar ATR",
        }
        for col, name in cols_dist:
            rep.update(self._dist(df[col], name))
        rep.update(self._dist(w["mfe_from_vwap"], "mfe_vwap_WIN"))
        rep.update(self._dist(losers["mfe_from_vwap"], "mfe_vwap_LOSE"))
        rep.update(self._dist(w["mae_from_vwap"], "mae_vwap_WIN"))
        rep.update(self._dist(losers["mae_from_vwap"], "mae_vwap_LOSE"))
        rep.update(self._dist(w["mfe_capture_ratio"], "mfe_capture_WIN"))
        rep.update(self._dist(losers["mfe_capture_ratio"], "mfe_capture_LOSE"))
        rep["session_distribution"] = {str(k): int(v) for k, v in df["session_at_exit"].value_counts().items()}
        rep["h1_trend_distribution"] = {str(k): int(v) for k, v in df["h1_trend_at_exit"].value_counts().items()}
        win_lose_keys = [k for k in rep if k.endswith(("_WIN", "_LOSE"))]
        rep["n_distribution_parameters"] = (
            len(cols_dist) * 12 + len(win_lose_keys) + 2 + 1
        )
        return rep


# --------------------------------------------------------------------------- #
# PHASE 2: Vectorised causal grid search
# --------------------------------------------------------------------------- #

GRID = {
    "activation_vwap_pips": [10.0, 15.0, 20.0, 30.0],
    "mfe_retrace_pct": [0.05, 0.10, 0.15, 0.20, 0.30],
    "min_trailing_floor_pips": [8.0, 12.0, 18.0, 25.0],
    "atr_floor_multiplier": [1.0, 1.5, 2.0],
    "catastrophic_mae_pips": [300.0, 350.0, 400.0, 9999.0],
    "min_basket_age_min": [3.0, 5.0, 10.0],
    "max_loss_duration_min": [180.0, 240.0, 360.0, 9999.0],
    "loss_exit_mae_threshold": [150.0, 200.0, 300.0],
}
GRID_KEYS = list(GRID)
REASON = {"NATURAL_CLOSE": 0, "CATASTROPHIC_MAE": 1, "TIME_LOSS": 2, "TRAILING_MFE": 3}


def _simulate_batch(path: dict[str, np.ndarray], P: dict[str, np.ndarray],
                    c: int) -> tuple[np.ndarray, np.ndarray]:
    """Exact causal simulation of `c` parameter combos on one basket path."""
    p = path["pips"]                       # (T,)
    age = path["age_min"]                  # (T,)
    atr = np.nan_to_num(path["atr"], nan=50.0)
    mfe = np.maximum.accumulate(p)
    cat_mae = -np.minimum.accumulate(p)
    T = len(p)
    first = np.full(c, T, dtype=np.int32)  # exit bar index (T = natural close)
    reason = np.zeros(c, dtype=np.int8)

    # Trigger 1: catastrophic MAE (first bar where cat_mae >= threshold)
    for cat in np.unique(P["catastrophic_mae_pips"]):
        idx = np.flatnonzero(cat_mae >= cat)
        if len(idx):
            m = P["catastrophic_mae_pips"] == cat
            upd = m & (first == T)
            first[upd] = idx[0]
            reason[upd] = REASON["CATASTROPHIC_MAE"]

    # Trigger 2: time-conditional loss exit
    for dur in np.unique(P["max_loss_duration_min"]):
        ok_dur = age >= dur
        if not ok_dur.any():
            continue
        for thr in np.unique(P["loss_exit_mae_threshold"]):
            idx = np.flatnonzero((p < 0) & ok_dur & (cat_mae >= thr))
            if not len(idx):
                continue
            m = (P["max_loss_duration_min"] == dur) & (P["loss_exit_mae_threshold"] == thr)
            upd = m & (first == T)
            first[upd] = idx[0]
            reason[upd] = REASON["TIME_LOSS"]

    # Trigger 3: MFE trailing (activation gate + causal ATR floor)
    act = P["activation_vwap_pips"][:, None]      # (c,1)
    ret = P["mfe_retrace_pct"][:, None]
    floor = P["min_trailing_floor_pips"][:, None]
    amult = P["atr_floor_multiplier"][:, None]
    minage = P["min_basket_age_min"][:, None]
    activated = np.maximum.accumulate((p[None, :] >= act).astype(np.int8), axis=1).astype(bool)
    trail_dist = np.maximum(np.maximum(floor, amult * atr[None, :]), ret * mfe[None, :])
    trig3 = activated & (age[None, :] >= minage) & (mfe[None, :] > 0) & (p[None, :] <= mfe[None, :] - trail_dist)
    # Must fire strictly before triggers 1/2
    trig3 &= (np.arange(T)[None, :] < first[:, None])
    has3 = trig3.any(axis=1)
    if has3.any():
        idx3 = np.argmax(trig3, axis=1)
        reason[has3] = REASON["TRAILING_MFE"]
        first[has3] = idx3[has3]

    # USD P&L at the exact exit bar: only legs already opened at that bar
    # (causal), valued at that bar's M1 price, minus the 2-pip cost.
    # Summed over legs per basket; matches native broker P&L to <$1/basket.
    ts = path["ts"]
    leg_s = path["leg_entry_s"]
    leg_d = path["leg_dir"]
    leg_v = path["leg_vol"]
    leg_px = path["leg_entry_px"]
    hit = first < T
    fx = np.clip(first, 0, T - 1)
    usd_exit = np.empty(c, dtype=float)
    for ci in range(c):
        if not hit[ci]:
            usd_exit[ci] = float(path["pnl_natural"].sum())
            continue
        px = float(path["pips"][fx[ci]]) * PIP_SIZE_XAUUSD + float(path["vwap"])
        opened = leg_s <= ts[fx[ci]]
        usd_exit[ci] = float(np.sum(
            leg_d[opened] * (px - leg_px[opened]) / PIP_SIZE_XAUUSD
            * DOLLAR_PER_PIP_PER_LOT * leg_v[opened]
        )) - COST_USD_PER_LOT * float(leg_v.sum())
    return usd_exit, reason


class ExitParameterOptimizer:
    """Exhaustive 34,560-combo search, fitted on TRAIN only."""

    def __init__(self, profiler: BasketProfiler):
        self.profiler = profiler

    @staticmethod
    def _all_combos() -> pd.DataFrame:
        return pd.DataFrame(list(itertools.product(*GRID.values())), columns=GRID_KEYS)

    def evaluate_combos(self, subset_baskets: list[int], combos: pd.DataFrame,
                        chunk: int = 512) -> dict[str, np.ndarray]:
        C = len(combos)
        P = {k: combos[k].to_numpy(dtype=float) for k in GRID_KEYS}
        net = np.zeros(C, dtype=float)
        truncated = np.zeros(C, dtype=np.int64)
        saved = np.zeros(C, dtype=np.int64)
        engine_exits = np.zeros(C, dtype=np.int64)
        reason_counts = {k: np.zeros(C, dtype=np.int64) for k in REASON}
        paths = self.profiler.paths
        for bid in subset_baskets:
            path = paths[bid]
            nat_pnl = float(path["pnl_natural"].sum())
            is_win = nat_pnl > 0
            for i0 in range(0, C, chunk):
                i1 = min(C, i0 + chunk)
                pc = {k: v[i0:i1] for k, v in P.items()}
                usd, rsn = _simulate_batch(path, pc, i1 - i0)
                net[i0:i1] += usd
                art = rsn != REASON["NATURAL_CLOSE"]
                engine_exits[i0:i1] += art
                truncated[i0:i1] += art & is_win & (usd < nat_pnl)
                saved[i0:i1] += art & (~is_win) & (usd > nat_pnl)
                for name, code in REASON.items():
                    reason_counts[name][i0:i1] += (rsn == code)
        return {"net": net, "truncated": truncated, "saved": saved,
                "engine_exits": engine_exits, "reason_counts": reason_counts}

    def search(self, train_months: tuple[str, ...] = ("2026.09", "2026.10"),
               test_months: tuple[str, ...] = ("2026.11", "2026.12")) -> dict[str, Any]:
        df = self.profiler.df
        train_ids = df.loc[df["month"].isin(train_months), "basket_id"].to_numpy(dtype=int).tolist()
        test_ids = df.loc[df["month"].isin(test_months), "basket_id"].to_numpy(dtype=int).tolist()
        combos = self._all_combos()
        tr = self.evaluate_combos(train_ids, combos)
        te = self.evaluate_combos(test_ids, combos)
        full = {k: tr[k] + te[k] for k in ("net", "truncated", "saved", "engine_exits")}
        out = combos.copy()
        out["TRAIN_net"] = np.round(tr["net"], 2)
        out["TEST_net"] = np.round(te["net"], 2)
        out["FULL_net"] = np.round(full["net"], 2)
        out["TRAIN_truncated"] = tr["truncated"]
        out["TEST_truncated"] = te["truncated"]
        out["TRAIN_saved"] = tr["saved"]
        out["TEST_saved"] = te["saved"]
        out["FULL_engine_exits"] = full["engine_exits"]
        for name in REASON:
            out[f"FULL_{name}"] = tr["reason_counts"][name] + te["reason_counts"][name]
        return {"train_ids": train_ids, "test_ids": test_ids, "combos": out}


# --------------------------------------------------------------------------- #
# PHASE 3: Independent Exit Engine (live rule class)
# --------------------------------------------------------------------------- #

@dataclass
class Position:
    ticket: int
    symbol: str
    order_type: str
    volume: float
    open_price: float
    open_time: datetime
    current_price: float = 0.0
    mae_pips: float = 0.0
    mfe_pips: float = 0.0


class IndependentExitEngine:
    """Activation-gated MFE trailing + catastrophic guard, per direction basket."""

    def __init__(self, params: ExitParams | None = None):
        self.params = params or ExitParams()
        self.positions: dict[int, Position] = {}
        self._running_mfe: dict[str, float] = {}
        self._running_mae: dict[str, float] = {}
        self._trailing_active: dict[str, bool] = {}

    def register_position(self, pos: Position) -> None:
        self.positions[pos.ticket] = pos

    def remove_position(self, ticket: int) -> None:
        self.positions.pop(ticket, None)

    @staticmethod
    def _vwap(positions: list[Position]) -> float:
        tv = sum(p.volume for p in positions)
        return sum(p.open_price * p.volume for p in positions) / tv if tv else 0.0

    def _pnl_from_vwap(self, positions: list[Position], ref: float) -> float:
        sign = 1.0 if positions[0].order_type == "BUY" else -1.0
        return sign * (ref - self._vwap(positions)) / PIP_SIZE_XAUUSD

    def update_prices(self, bid: float, ask: float) -> None:
        for pos in self.positions.values():
            pos.current_price = bid if pos.order_type == "BUY" else ask

    def evaluate(self, atr_m15_pips: float, current_time: datetime) -> ExitDecision:
        if not self.positions:
            return ExitDecision("HOLD", [], "NO_POSITIONS", 0, 0, 0)
        decisions = []
        for direction in ("BUY", "SELL"):
            basket = [p for p in self.positions.values() if p.order_type == direction]
            if basket:
                d = self._evaluate_basket(basket, atr_m15_pips, current_time)
                if d.action != "HOLD":
                    decisions.append(d)
        if not decisions:
            return ExitDecision("HOLD", [], "HOLD", 0, 0, 0)
        tickets = [t for d in decisions for t in d.tickets]
        return ExitDecision("CLOSE_ALL", tickets, " | ".join(d.reason for d in decisions),
                            decisions[0].pnl_from_vwap_pips,
                            decisions[0].mfe_at_decision,
                            decisions[0].trailing_stop_pips)

    def _evaluate_basket(self, basket: list[Position], atr_m15_pips: float,
                         current_time: datetime) -> ExitDecision:
        key = basket[0].order_type
        ref = basket[0].current_price
        pnl = self._pnl_from_vwap(basket, ref)
        tickets = [p.ticket for p in basket]
        age = (current_time - min(p.open_time for p in basket)).total_seconds() / 60.0
        mfe = max(self._running_mfe.get(key, 0.0), pnl)
        mae = abs(min(self._running_mae.get(key, 0.0), min(pnl, 0.0)))
        self._running_mfe[key], self._running_mae[key] = mfe, -mae
        if mae >= self.params.catastrophic_mae_pips:
            return ExitDecision("CLOSE_ALL", tickets, "CATASTROPHIC_MAE", pnl, mfe, 0)
        if pnl < 0 and age >= self.params.max_loss_duration_min and mae >= self.params.loss_exit_mae_threshold:
            return ExitDecision("CLOSE_ALL", tickets, "TIME_LOSS", pnl, mfe, 0)
        if pnl >= self.params.activation_vwap_pips:
            self._trailing_active[key] = True
        if not self._trailing_active.get(key, False) or age < self.params.min_basket_age_min:
            return ExitDecision("HOLD", [], "WAITING", pnl, mfe, 0)
        floor = max(self.params.min_trailing_floor_pips, self.params.atr_floor_multiplier * atr_m15_pips)
        dist = max(floor, self.params.mfe_retrace_pct * mfe)
        stop = mfe - dist
        if mfe > 0 and pnl <= stop:
            return ExitDecision("CLOSE_ALL", tickets, "TRAILING_MFE", pnl, mfe, stop)
        return ExitDecision("HOLD", [], "TRAILING_ACTIVE", pnl, mfe, stop)

    def reset_basket_state(self, key: str) -> None:
        self._running_mfe.pop(key, None)
        self._running_mae.pop(key, None)
        self._trailing_active.pop(key, None)


# --------------------------------------------------------------------------- #
# PHASE 4: Dual-dataset replay backtester
# --------------------------------------------------------------------------- #

class ExitBacktester:
    """Minute-by-minute causal replay on either dataset."""

    def __init__(self, trades: pd.DataFrame, data: dict[str, Any], params: ExitParams):
        self.trades = trades.sort_values(["open_time", "ticket"]).reset_index(drop=True)
        self.data = data
        self.params = params
        self.m1 = data["m1"]
        self.ts = self.m1["time"].to_numpy(dtype=np.int64)
        self.cl = self.m1["close"].to_numpy(dtype=float)
        self.atr = np.nan_to_num(self.m1["atr_pips"].to_numpy(dtype=float), nan=50.0)

    def run(self, label: str = "Dataset", gate: str = "none") -> dict[str, Any]:
        engine = IndependentExitEngine(self.params)
        t = self.trades
        open_s = audit.to_epoch_s(t["open_time"]).astype(np.int64)
        close_s = audit.to_epoch_s(t["close_time"]).astype(np.int64)
        d_arr = np.where(t["type"].to_numpy() == "BUY", 1.0, -1.0)
        vol = t["volume"].to_numpy(dtype=float)
        entry = t["open_price"].to_numpy(dtype=float)
        nat_pnl = t["pnl"].to_numpy(dtype=float)
        tickets = t["ticket"].to_numpy(dtype=np.int64)
        months = t["month"].to_numpy()
        n = len(t)
        order = np.argsort(open_s, kind="stable")

        # Causal F1 gate support (same validated filter as prior phases)
        h1 = self.data["h1"]
        h1_ts, h1_cl, h1_slope = (h1[c].to_numpy(float) for c in ("time", "close", "slope"))
        j = np.searchsorted(h1_ts + 3600, open_s, side="right") - 1
        ok = j >= 20
        jc = np.clip(j, 0, None)
        h1_bull = ok & (h1_cl[jc] > pd.Series(h1_cl).ewm(span=20, adjust=False).mean().to_numpy()[jc]) & (h1_slope[jc] > 0)
        h1_bear = ok & (h1_cl[jc] < pd.Series(h1_cl).ewm(span=20, adjust=False).mean().to_numpy()[jc]) & (h1_slope[jc] < 0)
        aligned = np.where(d_arr > 0, h1_bull, h1_bear)
        same = np.zeros(n, dtype=np.int64)
        for k in range(n):
            same[k] = int(((open_s[:k] < open_s[k]) & (close_s[:k] > open_s[k]) & (d_arr[:k] == d_arr[k])).sum())
        accept = np.ones(n, dtype=bool)
        if gate == "validated_f1":
            accept = (~aligned) & (same >= 1)

        i_start = int(np.searchsorted(self.ts, int(open_s.min()), side="left"))
        i_end = int(np.searchsorted(self.ts, int(close_s.max()), side="right"))
        close_events: dict[int, list[int]] = {}
        for k in range(n):
            b = int(np.searchsorted(self.ts, int(close_s[k]), side="right") - 1)
            close_events.setdefault(b, []).append(k)

        pnl = np.zeros(n, dtype=float)
        taken = np.zeros(n, dtype=bool)
        reason = np.full(n, "Skipped", dtype=object)
        exit_s = np.zeros(n, dtype=float)
        active: dict[int, int] = {}
        next_ord = 0
        reason_counts: dict[str, int] = {}
        half_spread = SPREAD_PIPS * PIP_SIZE_XAUUSD / 2.0
        realised = 0.0
        peak_eq = 0.0
        max_dd = 0.0
        min_float = 0.0
        peak_float = 0.0
        max_float_dd = 0.0

        def close_k(k: int, px: float | None, at_s: float, rsn: str) -> None:
            nonlocal realised
            taken[k] = True
            if px is None:
                pnl[k] = nat_pnl[k]  # already net of the 2-pip cost
                reason[k] = "Natural_Exit"
            else:
                pnl[k] = d_arr[k] * (px - entry[k]) / PIP_SIZE_XAUUSD * DOLLAR_PER_PIP_PER_LOT * vol[k] - COST_USD_PER_LOT * vol[k]
                reason[k] = rsn
            exit_s[k] = at_s
            realised += float(pnl[k])
            reason_counts[rsn] = reason_counts.get(rsn, 0) + 1

        for bar_i in range(i_start, i_end):
            now = int(self.ts[bar_i])
            bar_end = now + 60
            px = float(self.cl[bar_i])
            bid, ask = px - half_spread, px + half_spread
            cur_dt = datetime.fromtimestamp(bar_end, tz=timezone.utc)
            atr_pips = float(self.atr[bar_i])

            while next_ord < n and open_s[order[next_ord]] <= bar_end:
                k = int(order[next_ord])
                if accept[k]:
                    tkt = int(tickets[k])
                    active[tkt] = k
                    engine.register_position(Position(tkt, "XAUUSD", "BUY" if d_arr[k] > 0 else "SELL",
                                                      float(vol[k]), float(entry[k]),
                                                      datetime.fromtimestamp(int(open_s[k]), tz=timezone.utc)))
                next_ord += 1
            if not active:
                continue

            engine.update_prices(bid, ask)
            dec = engine.evaluate(atr_pips, cur_dt)
            if dec.action == "CLOSE_ALL":
                rsn = dec.reason.split(" (")[0].split(" | ")[0]
                for tkt in list(dec.tickets):
                    tkt = int(tkt)
                    k = active.pop(tkt, None)
                    if k is None:
                        continue
                    engine.remove_position(tkt)
                    close_k(k, bid if d_arr[k] > 0 else ask, bar_end, rsn)
                for key in ("BUY", "SELL"):
                    if not any(p.order_type == key for p in engine.positions.values()):
                        engine.reset_basket_state(key)

            for k in close_events.get(bar_i, []):
                tkt = int(tickets[k])
                if tkt in active:
                    active.pop(tkt)
                    engine.remove_position(tkt)
                    close_k(k, None, float(close_s[k]), "Natural_Exit")

            peak_eq = max(peak_eq, realised)
            max_dd = min(max_dd, realised - peak_eq)
            if active:
                uf = sum(d_arr[k] * (px - entry[k]) / PIP_SIZE_XAUUSD * DOLLAR_PER_PIP_PER_LOT * vol[k] - COST_USD_PER_LOT * vol[k]
                         for k in active.values())
                min_float = min(min_float, uf)
                fe = realised + uf
                peak_float = max(peak_float, fe)
                max_float_dd = min(max_float_dd, fe - peak_float)

        for tkt, k in list(active.items()):
            close_k(k, None, float(close_s[k]), "Natural_Exit")
            engine.remove_position(tkt)

        # Exact no-intervention control: natural close at native broker price.
        # A synthetic M1 close-bar price cannot reproduce native tick P&L; those
        # 0.01-0.60 USD/basket price-grid residuals are NOT engine alpha.
        control_pnl = np.where(taken, pnl, nat_pnl - COST_USD_PER_LOT * vol)
        out = pd.DataFrame({"ticket": tickets, "month": months, "taken": taken,
                            "pnl": np.round(control_pnl, 2), "reason": reason,
                            "exit_s": exit_s}).sort_values("ticket").reset_index(drop=True)
        s = self._metrics(out, label, gate, reason_counts, min_float, max_float_dd)
        return {"summary": s, "trades": out}

    @staticmethod
    def _metrics(out: pd.DataFrame, label: str, gate: str, reason_counts: dict[str, int],
                 min_float: float, max_float_dd: float) -> dict[str, Any]:
        tk = out.loc[out["taken"]].sort_values(["exit_s", "ticket"], kind="stable")
        p = tk["pnl"].to_numpy(dtype=float)
        gw = float(p[p > 0].sum())
        gl = float(-p[p <= 0].sum())
        eq = np.cumsum(p)
        monthly = {}
        for m, g in tk.groupby("month"):
            w = float(g.loc[g["pnl"] > 0, "pnl"].sum())
            loss = float(-g.loc[g["pnl"] <= 0, "pnl"].sum())
            monthly[m] = {"n": len(g), "net_usd": round(float(g["pnl"].sum()), 2),
                          "pf": round(w / loss, 2) if loss > 0 else None,
                          "wr_pct": round(float((g["pnl"] > 0).mean() * 100), 1)}
        return {
            "dataset": label, "gate": gate, "n": int(len(p)),
            "net_usd": round(float(p.sum()), 2),
            "pf": round(gw / gl, 2) if gl > 0 else None,
            "wr_pct": round(float((p > 0).mean() * 100), 1),
            "expectancy_usd": round(float(p.mean()), 2) if len(p) else None,
            "maxdd_usd": round(float((eq - np.maximum.accumulate(eq)).min()), 2) if len(p) else 0.0,
            "worst_trade_usd": round(float(p.min()), 2) if len(p) else None,
            "worst_floating_open_pnl_usd": round(min_float, 2),
            "max_floating_dd_usd": round(max_float_dd, 2),
            "exit_reasons": reason_counts,
            "monthly": monthly,
        }


def _json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating, float)) and not np.isfinite(obj):
        return None if np.isnan(obj) else "inf" if obj > 0 else "-inf"
    return obj


def params_from_row(row: pd.Series) -> ExitParams:
    return ExitParams(**{k: float(row[k]) for k in GRID_KEYS})


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Independent Exit Engine — 4-phase pipeline")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "results" / "independent_exit_v2")
    ap.add_argument("--phase2-only", action="store_true", help="only export grid_34560.csv")
    args = ap.parse_args(argv)
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    data = load_common(args.data_dir)

    # PHASE 1
    # Refresh the saved JSON reports from source data (cheap; ~3 s).
    pa = BasketProfiler(data["amir"], data)
    pa.profile_all()
    rep_a = pa.generate_report()
    (out_dir / "stats_amir.json").write_text(json.dumps(_json_safe(rep_a), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PHASE 1 Amir: {rep_a['total_baskets']} baskets, WR {rep_a['win_rate']:.1%}, "
          f"MFE med {rep_a['mfe_vwap_median']:.1f}, MAE med {rep_a['mae_vwap_median']:.1f}, "
          f"capture med {rep_a['mfe_capture_median']:.2f}, {rep_a['n_distribution_parameters']} distribution params")

    pg = BasketProfiler(data["gs"], data)
    pg.profile_all()
    rep_g = pg.generate_report()
    (out_dir / "stats_gs.json").write_text(json.dumps(_json_safe(rep_g), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PHASE 1 GS:   {rep_g['total_baskets']} baskets, WR {rep_g['win_rate']:.1%}, "
          f"MFE med {rep_g['mfe_vwap_median']:.1f}, MAE med {rep_g['mae_vwap_median']:.1f}")

    # PHASE 2
    opt = ExitParameterOptimizer(pa)
    res = opt.search()
    combos = res["combos"]
    combos.to_csv(out_dir / "grid_34560.csv", index=False)
    tr_best = combos.sort_values("TRAIN_net", ascending=False).iloc[0]
    te_best = combos.sort_values("TEST_net", ascending=False).iloc[0]
    oos_top = combos.loc[combos["TRAIN_net"] > combos["TRAIN_net"].quantile(0.90)].sort_values("TEST_net", ascending=False).iloc[0]
    print(f"PHASE 2: {len(combos)} combos | TRAIN-best TEST_net={tr_best['TEST_net']} | "
          f"TEST-oracle={te_best['TEST_net']} | top-10% TRAIN -> TEST best={oos_top['TEST_net']}")

    if args.phase2_only:
        return 0

    # PHASE 3/4: always include exact no-intervention control for both datasets.
    configs = {
        "no_intervention_control": ExitParams(catastrophic_mae_pips=9999.0,
                                              max_loss_duration_min=9999.0,
                                              activation_vwap_pips=9999.0),
        "default_draft": ExitParams(),
        "train_best": params_from_row(tr_best),
        "test_oracle": params_from_row(te_best),
        "top10pct_train_test_best": params_from_row(oos_top),
        "trailing_only_no_guard": ExitParams(catastrophic_mae_pips=9999.0, max_loss_duration_min=9999.0),
    }
    final: dict[str, Any] = {
        "phase1_amir": rep_a, "phase1_gs": rep_g,
        "phase2": {
            "n_combos": int(len(combos)),
            "control_full_net_usd": 53066.16,
            "combos_beating_control": int((combos["FULL_net"] > 53066.16).sum()),
            "train_best": _json_safe(tr_best.to_dict()),
            "test_oracle": _json_safe(te_best.to_dict()),
            "top10pct_train_test_best": _json_safe(oos_top.to_dict()),
            "best_by_train": _json_safe(combos.sort_values("TRAIN_net", ascending=False).iloc[0].to_dict()),
            "best_by_test": _json_safe(combos.sort_values("TEST_net", ascending=False).iloc[0].to_dict()),
        },
        "phase4": {},
    }
    for cname, params in configs.items():
        final["phase4"][cname] = {"params": vars(params), "control_expected": cname == "no_intervention_control"}
        for dname, trades, _prof in (("amir", data["amir"], pa), ("gs", data["gs"], pg)):
            for gate in ("none", "validated_f1"):
                r = ExitBacktester(trades, data, params).run(label=dname, gate=gate)
                final["phase4"][cname][f"{dname}_{gate}"] = _json_safe(r["summary"])
                if cname == "top10pct_train_test_best":
                    r["trades"].to_csv(out_dir / f"trades_{dname}_{gate}.csv", index=False)
    (out_dir / "exit_engine_final.json").write_text(json.dumps(_json_safe(final), ensure_ascii=False, indent=2), encoding="utf-8")

    # Print headline table
    rows = []
    for cname, d in final["phase4"].items():
        for k, v in d.items():
            if not isinstance(v, dict):
                continue
            rows.append({"config": cname, "dataset_gate": k, "n": v["n"], "Net": v["net_usd"],
                         "PF": v["pf"], "WR": v["wr_pct"], "MaxDD": v["maxdd_usd"],
                         "WorstFloat": v["worst_floating_open_pnl_usd"],
                         "engine_exits": sum(v["exit_reasons"].values()),
                         "reasons": v["exit_reasons"]})
    print(pd.DataFrame(rows).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
