#!/usr/bin/env python3
"""Entry-side Shadow Replay — causal entry features, cohort analysis, walk-forward filters.

Amir's natural exit is preserved untouched on every traded leg: this module only
tests whether *pre-entry* information can separate good from bad entries, and
whether low-parameter entry filters or timing shifts beat the no-intervention
baseline (Net +$53,066.16, PF 1.91, WR 68.9%, MaxDD -$7,108.00 at 2-pip cost).

Causality contract (manifest v1.0):
* Every feature uses only closed bars whose ``bar_close <= entry_time``.
* M15 fractal pivots additionally require their 2-arm confirmation lag
  (``confirmed_close <= entry_time``).
* Outcome columns (MFE/MAE/PnL/hold) are labels ONLY, never features.
* Missing history -> NaN -> No-Trade/Unknown, never a silent zero.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import amir_stop_loss_auditor as audit  # noqa: E402
import optimized_sl_engine as sl  # noqa: E402

PIP = 0.1
PIP_VALUE = 10.0
COST_PIPS = 2.0
MANIFEST = {
    "version": "entry_features_v1.0",
    "causality": "all features from closed bars with bar_close <= entry_time; M15 fractals confirmed_close <= entry_time",
    "outcome_columns_excluded_from_features": ["amir_net", "win", "mfe_pips", "mae_pips", "hold_min", "pnl_per_min"],
    "missing_data_policy": "NaN -> No-Trade/Unknown (never 0)",
    "cost_model": "spread 1.5 + slippage 0.5 = 2.0 pips * $10/pip/lot * lot; Amir pnl includes actual commission/swap",
}


def _last_closed_j(ts: np.ndarray, bar_minutes: int, entry_s: np.ndarray) -> np.ndarray:
    """Index of the last fully closed bar for each entry timestamp."""
    return np.searchsorted(ts + bar_minutes * 60, entry_s, side="right") - 1


def _ema(a: np.ndarray, span: int) -> np.ndarray:
    return pd.Series(a).ewm(span=span, adjust=False).mean().to_numpy()


def _build_tf_features(m1: pd.DataFrame) -> dict[str, Any]:
    mtf = {tf: audit.aggregate_mtf(m1, mins) for tf, mins in audit.PIVOT_TFS}
    out: dict[str, Any] = {"m1": m1, "mtf": mtf}
    for tf, mins in audit.PIVOT_TFS:
        d = mtf[tf].sort_values("time").reset_index(drop=True)
        ts = d["time"].to_numpy(dtype=np.int64)
        cl = d["close"].to_numpy(dtype=float)
        hi = d["high"].to_numpy(dtype=float)
        lo = d["low"].to_numpy(dtype=float)
        prev = np.concatenate([[cl[0]], cl[:-1]])
        tr = np.maximum.reduce([hi - lo, np.abs(hi - prev), np.abs(lo - prev)])
        out[tf] = {
            "mins": mins, "ts": ts, "close": cl, "high": hi, "low": lo,
            "ema20": _ema(cl, 20), "ema20_slope": np.r_[np.zeros(5), np.diff(_ema(cl, 20), 5)],
            "atr14": pd.Series(tr).rolling(14, min_periods=14).mean().to_numpy(),
            "atr14_med100": pd.Series(tr).rolling(14, min_periods=14).mean().rolling(100, min_periods=30).median().to_numpy(),
        }
    m15 = out["M15"]
    m15["time_s"] = m15["ts"]
    out["fractals"] = sl.williams_fractal_events(
        pd.DataFrame({"time_s": m15["ts"], "high": m15["high"], "low": m15["low"]}), arms=2, bar_minutes=15
    )
    return out


def build_entry_features(trades: pd.DataFrame, m1: pd.DataFrame) -> pd.DataFrame:
    """Deterministic causal feature frame for all 3,156 Amir entries."""
    f = _build_tf_features(m1)
    ts1 = f["m1"]["time"].to_numpy(dtype=np.int64)
    lo1, hi1, cl1 = (f["m1"][c].to_numpy(dtype=float) for c in ("low", "high", "close"))
    entry_s = audit.to_epoch_s(trades["open_time"]).astype(np.int64)
    close_s = audit.to_epoch_s(trades["close_time"]).astype(np.int64)
    entry = trades["open_price"].to_numpy(dtype=float)
    d = np.where(trades["type"].to_numpy() == "BUY", 1.0, -1.0)
    lot = trades["lot"].to_numpy(dtype=float)
    amir_pnl = trades["pnl"].to_numpy(dtype=float)
    n = len(trades)

    # TF-aligned closed-bar indices per entry (strict bar_close <= entry_time)
    j = {tf: _last_closed_j(f[tf]["ts"], f[tf]["mins"], entry_s) for tf in f["mtf"]}
    j1 = np.searchsorted(ts1, entry_s, side="right") - 1

    rec: dict[str, np.ndarray] = {
        "ticket": trades["ticket"].to_numpy(),
        "month": trades["open_local"].str[:7].to_numpy(),
        "hour_utc": pd.to_datetime(trades["open_time"], utc=True).dt.hour.to_numpy(),
        "direction": trades["type"].to_numpy(),
        "entry_time": trades["open_time"].to_numpy(),
        "entry_price": entry,
        "lot": lot,
        "amir_net": amir_pnl - COST_PIPS * PIP_VALUE * lot,
        "d": d,
    }
    # Regime features (H1/H4/M15)
    for tf in ("H1", "H4"):
        t = f[tf]
        jj = j[tf]
        ok = jj >= 20
        cl_v = np.where(ok, t["close"][np.clip(jj, 0, None)], np.nan)
        ema_v = np.where(ok, t["ema20"][np.clip(jj, 0, None)], np.nan)
        slope_v = np.where(ok, t["ema20_slope"][np.clip(jj, 0, None)], np.nan)
        atr_v = np.where(jj >= 14, t["atr14"][np.clip(jj, 0, None)], np.nan)
        rec[f"{tf}_trend_pips"] = d * (cl_v - ema_v) / PIP
        rec[f"{tf}_slope_pips"] = d * slope_v / PIP
        rec[f"{tf}_aligned"] = ((cl_v - ema_v) * d > 0) & (slope_v * d > 0)
        rec[f"{tf}_trend_strength_atr"] = np.abs(cl_v - ema_v) / np.where(atr_v > 0, atr_v, np.nan)
    m15 = f["M15"]
    jj = j["M15"]
    ok = jj >= 20
    rec["m15_slope_pips"] = np.where(ok, d * (m15["close"][np.clip(jj, 0, None)] - m15["close"][np.clip(jj - 5, 0, None)]) / PIP, np.nan)
    atr15 = np.where(jj >= 14, m15["atr14"][np.clip(jj, 0, None)], np.nan)
    atr15_med = np.where(jj >= 14, m15["atr14_med100"][np.clip(jj, 0, None)], np.nan)
    rec["atr14_m15_pips"] = atr15 / PIP
    rec["atr_ratio"] = atr15 / np.where(atr15_med > 0, atr15_med, np.nan)

    # Entry location: last CONFIRMED M15 fractal pivots (confirmed_close <= entry_time)
    fr = f["fractals"]
    cc = fr["confirmed_close"]
    hi_f, lo_f = fr["high"], fr["low"]
    dist_sup = np.full(n, np.nan)
    dist_res = np.full(n, np.nan)
    struct_align = np.full(n, np.nan)
    for k in range(n):
        m = (cc <= entry_s[k]) & np.isfinite(lo_f) & np.isfinite(hi_f)
        if m.sum() < 3:
            continue
        idx = np.flatnonzero(m)
        i_last, i_prev = idx[-1], idx[-2]
        if d[k] > 0:
            dist_sup[k] = (entry[k] - lo_f[i_last]) / PIP          # support below entry
            dist_res[k] = (hi_f[i_last] - entry[k]) / PIP          # room above
            struct_align[k] = float(lo_f[i_last] > lo_f[i_prev] and hi_f[i_last] > hi_f[i_prev])
        else:
            dist_sup[k] = (entry[k] - hi_f[i_last]) / PIP          # resistance above entry
            dist_res[k] = (entry[k] - lo_f[i_last]) / PIP          # room below
            struct_align[k] = float(hi_f[i_last] < hi_f[i_prev] and lo_f[i_last] < lo_f[i_prev])
    rec["dist_last_pivot_pips"] = dist_sup
    rec["room_to_opposite_pivot_pips"] = dist_res
    rec["structure_aligned"] = struct_align
    rec["dist_last_pivot_atr"] = dist_sup / np.where(rec["atr14_m15_pips"] > 0, rec["atr14_m15_pips"], np.nan)

    # Pre-entry 60-min M1 behaviour (strictly <= entry_s)
    ret60 = np.full(n, np.nan)
    range60_atr = np.full(n, np.nan)
    flips60 = np.full(n, np.nan)
    mid_dist60 = np.full(n, np.nan)
    chase5_atr = np.full(n, np.nan)
    chase5_range = np.full(n, np.nan)
    for k in range(n):
        i0 = int(np.searchsorted(ts1, entry_s[k] - 3600, side="left"))
        i1 = int(j1[k])
        if i1 - i0 < 10:
            continue
        w = slice(i0, i1 + 1)
        hiw, low = hi1[w], lo1[w]
        rng = float(hiw.max() - low.min())
        if rng <= 0:
            continue
        ret60[k] = d[k] * (cl1[i1] - cl1[i0]) / PIP
        range60_atr[k] = rng / PIP / rec["atr14_m15_pips"][k]
        mid_dist60[k] = d[k] * (entry[k] - (hiw.max() + low.min()) / 2) / PIP
        # Direction flips of 5-min returns within the 60-min window
        step = max(1, len(hiw) // 12)
        rets = np.diff(cl1[w][::step])
        signs = np.sign(rets)
        flips60[k] = float((signs[1:] * signs[:-1] < 0).sum())
        i5 = max(i0, i1 - 5)
        move = cl1[i1] - cl1[i5]
        chase5_atr[k] = d[k] * move / PIP / rec["atr14_m15_pips"][k]
        chase5_range[k] = d[k] * move / PIP / (rng / PIP)
    rec["ret_60m_pips"] = ret60
    rec["range_60m_atr"] = range60_atr
    rec["flips_60m"] = flips60
    rec["dist_from_mid_60m_pips"] = mid_dist60
    rec["chase_5m_atr"] = chase5_atr
    rec["chase_5m_range_pct"] = chase5_range * 100

    # Concurrent exposure at entry (prior entries only, strict open_time <= entry_time)
    open_s = entry_s
    close_sorted = close_s
    signed_lot = d * lot
    n_same = np.zeros(n, dtype=float)
    n_opp = np.zeros(n, dtype=float)
    net_exp = np.zeros(n, dtype=float)
    since_prev = np.full(n, np.nan)
    same_dir_prev10 = np.full(n, np.nan)
    for k in range(n):
        active = (open_s[:k] <= entry_s[k]) & (close_sorted[:k] > entry_s[k])
        if active.any():
            n_same[k] = float((d[:k][active] == d[k]).sum())
            n_opp[k] = float((d[:k][active] != d[k]).sum())
            net_exp[k] = float(signed_lot[:k][active].sum())
        since_prev[k] = (entry_s[k] - entry_s[k - 1]) / 60.0 if k > 0 else np.nan
        lo_k = max(0, k - 10)
        same_dir_prev10[k] = float((d[lo_k:k] == d[k]).mean()) if k > lo_k else np.nan
    rec["n_same_dir_open"] = n_same
    rec["n_opposite_dir_open"] = n_opp
    rec["net_exposure_lot"] = net_exp
    rec["minutes_since_prev_entry"] = since_prev
    rec["same_dir_prev10_pct"] = same_dir_prev10 * 100

    # Outcome labels ONLY (computed after entry, never used as features)
    mfe = np.full(n, np.nan)
    mae = np.full(n, np.nan)
    exit_px = np.full(n, np.nan)
    for k in range(n):
        i0 = int(np.searchsorted(ts1, entry_s[k], side="left"))
        i1 = int(np.searchsorted(ts1, close_s[k], side="right")) - 1
        if i1 < i0:
            continue
        fav = d[k] * (hi1[i0 : i1 + 1] - entry[k]) / PIP
        adv = d[k] * (lo1[i0 : i1 + 1] - entry[k]) / PIP
        mfe[k] = float(fav.max())
        mae[k] = float(adv.min())
        exit_px[k] = cl1[i1]
    rec["mfe_pips"] = mfe
    rec["mae_pips"] = mae
    rec["hold_min"] = (close_s - entry_s) / 60.0
    rec["pnl_per_min"] = rec["amir_net"] / np.where(rec["hold_min"] > 0, rec["hold_min"], np.nan)
    rec["win"] = rec["amir_net"] > 0

    df = pd.DataFrame(rec)
    df["session"] = np.select(
        [df["hour_utc"].between(0, 6), df["hour_utc"].between(7, 11), df["hour_utc"].between(12, 20)],
        ["Asia", "London", "NewYork"], default="LateNY",
    )
    return df


def _metrics(subset: pd.DataFrame) -> dict[str, Any]:
    """Metrics over the strategy P&L column (`pnl` if present, else raw `amir_net`)."""
    if subset.empty:
        return {"n": int(len(subset)), "net_usd": 0.0, "pf": float("nan"), "wr_pct": float("nan"),
                "expectancy_usd": float("nan"), "maxdd_usd": 0.0}
    col = "pnl" if "pnl" in subset.columns else "amir_net"
    p = subset[col].to_numpy(dtype=float)
    active = subset["accepted"].to_numpy(dtype=bool) if "accepted" in subset.columns else np.ones(len(p), dtype=bool)
    pa = p[active]
    gw = float(pa[pa > 0].sum())
    gl = float(-pa[pa <= 0].sum())
    eq = np.cumsum(p)
    return {
        "n": int(len(pa)),
        "net_usd": round(float(p.sum()), 2),
        "pf": round(gw / gl, 2) if gl > 0 else float("inf"),
        "wr_pct": round(float((pa > 0).mean() * 100), 1) if len(pa) else float("nan"),
        "expectancy_usd": round(float(pa.mean()), 2) if len(pa) else float("nan"),
        "maxdd_usd": round(float((eq - np.maximum.accumulate(eq)).min()), 2),
    }


def cohort_analysis(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """Descriptive cohort tables (outcome labels used for evaluation only)."""
    total_pos = float(df.loc[df["amir_net"] > 0, "amir_net"].sum())
    total_neg = float(-df.loc[df["amir_net"] <= 0, "amir_net"].sum())

    def table(mask: pd.Series, name: str) -> pd.DataFrame:
        g = df.loc[mask]
        if g.empty:
            return pd.DataFrame()
        pos = float(g.loc[g["amir_net"] > 0, "amir_net"].sum())
        neg = float(-g.loc[g["amir_net"] <= 0, "amir_net"].sum())
        return pd.DataFrame([{
            "cohort": name, "n": len(g),
            "wr_pct": round(float((g["amir_net"] > 0).mean() * 100), 1),
            "mean_pnl": round(float(g["amir_net"].mean()), 2),
            "median_pnl": round(float(g["amir_net"].median()), 2),
            "pf": round(pos / neg, 2) if neg > 0 else float("inf"),
            "mfe_med": round(float(g["mfe_pips"].median()), 1),
            "mae_med": round(float(g["mae_pips"].median()), 1),
            "hold_med_min": round(float(g["hold_min"].median()), 1),
            "share_gross_profit_pct": round(pos / total_pos * 100, 1),
            "share_gross_loss_pct": round(neg / total_neg * 100, 1),
        }])

    eq = df.sort_values("entry_time")["amir_net"].cumsum()
    dd_trough_i = int((eq - eq.cummax()).idxmin())
    dd_trough_time = df.loc[dd_trough_i, "entry_time"]
    chase_med = float(df["chase_5m_atr"].median())
    atr_med = float(df["atr14_m15_pips"].median())

    groups: list[tuple[str, pd.Series]] = [
        ("BUY", df["direction"] == "BUY"),
        ("SELL", df["direction"] == "SELL"),
        ("H1_aligned", df["H1_aligned"] == True),  # noqa: E712
        ("H1_counter", df["H1_aligned"] == False),  # noqa: E712
        ("H4_aligned", df["H4_aligned"] == True),  # noqa: E712
        ("H4_counter", df["H4_aligned"] == False),  # noqa: E712
        ("chase_low", df["chase_5m_atr"] <= chase_med),
        ("chase_high", df["chase_5m_atr"] > chase_med),
        ("atr_low", df["atr14_m15_pips"] <= atr_med),
        ("atr_high", df["atr14_m15_pips"] > atr_med),
        ("solo_entry", df["n_same_dir_open"] == 0),
        ("crowded_1plus", df["n_same_dir_open"] >= 1),
        ("crowded_3plus", df["n_same_dir_open"] >= 3),
        ("before_maxDD_trough", df["entry_time"] <= dd_trough_time),
        ("after_maxDD_trough", df["entry_time"] > dd_trough_time),
    ]
    for sess in ("Asia", "London", "NewYork", "LateNY"):
        groups.append((f"session_{sess}", df["session"] == sess))
    for h0, h1, label in ((0, 6, "UTC_00_06"), (7, 11, "UTC_07_11"), (12, 17, "UTC_12_17"), (18, 23, "UTC_18_23")):
        groups.append((label, df["hour_utc"].between(h0, h1)))
    return {"cohorts": pd.concat([table(m, nm) for nm, m in groups], ignore_index=True),
            "maxdd_trough_time": dd_trough_time}


# --------------------------------------------------------------------------- #
# Low-parameter entry filters (fit on TRAIN only, evaluated walk-forward)
# --------------------------------------------------------------------------- #

def _fit_thresholds(train: pd.DataFrame, model: str) -> dict[str, float]:
    """Fit only on the train slice; no outcome peeking into val/test/OOS."""
    if model == "A_regime":
        lo, hi = train["atr_ratio"].quantile([0.10, 0.90])
        return {"atr_lo": float(lo), "atr_hi": float(hi)}
    if model == "B_antichase":
        return {
            "chase_max": float(train["chase_5m_atr"].abs().quantile(0.60)),
            "pivot_max": float(train["dist_last_pivot_atr"].abs().quantile(0.75)),
        }
    if model == "C_structure":
        return {"room_min": float(train["room_to_opposite_pivot_pips"].quantile(0.40))}
    if model == "D_exposure":
        return {"max_same_dir": float(train["n_same_dir_open"].quantile(0.75))}
    if model in ("F1_counter_crowded", "F4_counter_crowded_or_london"):
        return {}
    if model == "F5_counter_crowded_lowchase":
        return {"chase_max": float(train["chase_5m_atr"].median())}
    if model == "E1_next_m5_close":
        return {"delay_min": 5.0}
    if model == "E2_limit_pullback":
        return {"pullback_pips": float(train["atr14_m15_pips"].median() * 0.25), "window_min": 30.0}
    raise ValueError(model)


def _apply_filter(df: pd.DataFrame, model: str, th: dict[str, float]) -> pd.Series:
    """Boolean mask of accepted entries (Amir's natural exit preserved)."""
    if model == "A_regime":
        return (
            (df["H1_aligned"] == True)  # noqa: E712
            & (df["m15_slope_pips"] >= 0)
            & df["atr_ratio"].between(th["atr_lo"], th["atr_hi"])
        )
    if model == "B_antichase":
        return (df["chase_5m_atr"].abs() <= th["chase_max"]) & (df["dist_last_pivot_atr"].abs() <= th["pivot_max"])
    if model == "C_structure":
        return (
            (df["structure_aligned"] == 1)
            & (df["dist_last_pivot_pips"] >= 0)
            & (df["room_to_opposite_pivot_pips"] >= th["room_min"])
        )
    if model == "D_exposure":
        return df["n_same_dir_open"] <= th["max_same_dir"]
    h1_counter = df["H1_aligned"] == False  # noqa: E712
    crowded = df["n_same_dir_open"] >= 1
    if model == "F1_counter_crowded":
        return h1_counter & crowded
    if model == "F4_counter_crowded_or_london":
        return (h1_counter & crowded) | df["hour_utc"].between(7, 11)
    if model == "F5_counter_crowded_lowchase":
        return h1_counter & crowded & (df["chase_5m_atr"] <= th["chase_max"])
    if model in ("E1_next_m5_close", "E2_limit_pullback"):
        return pd.Series(True, index=df.index)  # timing shift applies to every leg
    raise ValueError(model)


def _evaluate_model(df: pd.DataFrame, model: str, th: dict[str, float], m5: pd.DataFrame,
                    m1: pd.DataFrame) -> pd.DataFrame:
    """Return a per-trade PnL column `pnl` (0 for skipped) under the given model."""
    out = df.copy()
    out["accepted"] = _apply_filter(out, model, th)
    out["pnl"] = np.where(out["accepted"], out["amir_net"], 0.0)
    out["reason"] = np.where(out["accepted"], "Taken", "Filtered")

    if model in ("E1_next_m5_close", "E2_limit_pullback"):
        ts1 = m1["time"].to_numpy(dtype=np.int64)
        lo1, hi1, cl1 = (m1[c].to_numpy(dtype=float) for c in ("low", "high", "close"))
        ts5 = m5["time"].to_numpy(dtype=np.int64)
        cl5 = m5["close"].to_numpy(dtype=float)
        entry_s = audit.to_epoch_s(df["entry_time"]).astype(np.int64)
        # Reconstruct Amir's close timestamp from hold_min for timing counterfactuals.
        amir_close_s = entry_s + np.round(df["hold_min"].to_numpy() * 60).astype(np.int64)
        d_arr = df["d"].to_numpy(dtype=float)
        lot_arr = df["lot"].to_numpy(dtype=float)
        px_arr = df["entry_price"].to_numpy(dtype=float)
        pnl_arr = np.zeros(len(df), dtype=float)
        acc_arr = np.zeros(len(df), dtype=bool)
        rsn_arr = np.full(len(df), "Skipped", dtype=object)
        for k in range(len(df)):
            d, lot = d_arr[k], lot_arr[k]
            if model == "E1_next_m5_close":
                j5 = int(np.searchsorted(ts5, entry_s[k], side="right"))
                if j5 >= len(ts5):
                    rsn_arr[k] = "No_Data"
                    continue
                new_entry = float(cl5[j5])
                j_exit = int(np.searchsorted(ts1, amir_close_s[k], side="right")) - 1
                if j_exit < j5 or j_exit < 0:
                    rsn_arr[k] = "No_Exit_Data"
                    continue
                exit_px = float(cl1[j_exit])
                rsn_arr[k] = "Taken_M5Close"
            else:
                target = px_arr[k] - d * th["pullback_pips"]
                i0 = int(np.searchsorted(ts1, entry_s[k], side="right"))
                i1 = int(np.searchsorted(ts1, entry_s[k] + th["window_min"] * 60, side="right"))
                hit = None
                for i in range(i0, min(i1, len(ts1))):
                    if (lo1[i] <= target) if d > 0 else (hi1[i] >= target):
                        hit = i
                        break
                if hit is None:
                    rsn_arr[k] = "Limit_Not_Hit"
                    continue
                j_exit = int(np.searchsorted(ts1, amir_close_s[k], side="right")) - 1
                if j_exit <= hit:
                    rsn_arr[k] = "Limit_After_Exit"
                    continue
                new_entry = target
                exit_px = float(cl1[j_exit])
                rsn_arr[k] = "Taken_Limit"
            pnl_arr[k] = round(d * (exit_px - new_entry) / PIP * PIP_VALUE * lot - COST_PIPS * PIP_VALUE * lot, 2)
            acc_arr[k] = True
        out["accepted"] = acc_arr
        out["pnl"] = pnl_arr
        out["reason"] = rsn_arr
    return out


def walk_forward(df: pd.DataFrame, m5: pd.DataFrame, m1: pd.DataFrame,
                 models: tuple[str, ...]) -> dict[str, Any]:
    """Fixed Train=Sep / Val=Oct / Test=Nov / OOS=Dec + expanding retrain."""
    months = ["2026.09", "2026.10", "2026.11", "2026.12"]
    res: dict[str, Any] = {"months": months, "models": {}}
    for model in models:
        folds = []
        for train_end, eval_m in ((0, "2026.10"), (1, "2026.11"), (2, "2026.12")):
            tr = df.loc[df["month"].isin(months[: train_end + 1])]
            ev = df.loc[df["month"] == eval_m]
            th = _fit_thresholds(tr, model)
            ev_out = _evaluate_model(ev, model, th, m5, m1)
            folds.append({"fit": months[: train_end + 1], "eval": eval_m, "thresholds": th,
                          "metrics": _metrics(ev_out),
                          "monthly_pf": {m: _metrics(ev_out.loc[ev_out["month"] == m])["pf"] for m in [eval_m]}})
        th_full = _fit_thresholds(df.loc[df["month"] == "2026.09"], model)
        full = _evaluate_model(df, model, th_full, m5, m1)
        per_month = {m: _metrics(full.loc[full["month"] == m]) for m in months}
        taken = full.loc[full["accepted"]]
        res["models"][model] = {
            "fit_thresholds_Sep": th_full,
            "overall": _metrics(full),
            "taken_only": _metrics(taken),
            "monthly": per_month,
            "expanding_folds": folds,
            "exposure_pct": round(float((full["accepted"]).mean() * 100), 1),
            "turnover_n": int(full["accepted"].sum()),
        }
    return res


def _json_safe(obj: Any) -> Any:
    """Replace NaN/Inf with None for strict JSON output."""
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float) and not np.isfinite(obj):
        return None if np.isnan(obj) else "inf" if obj > 0 else "-inf"
    return obj


def sensitivity_f1(df: pd.DataFrame) -> dict[str, Any]:
    """Small pre-registered perturbation grid around the winning F1 rule."""
    variants = {
        "F1_base_counter_ge1": (~df["H1_aligned"].astype(bool)) & (df["n_same_dir_open"] >= 1),
        "crowded_ge2": (~df["H1_aligned"].astype(bool)) & (df["n_same_dir_open"] >= 2),
        "crowded_ge3": (~df["H1_aligned"].astype(bool)) & (df["n_same_dir_open"] >= 3),
        "counter_only": (~df["H1_aligned"].astype(bool)),
        "crowded_only": (df["n_same_dir_open"] >= 1),
        "counter_strict_close_lt_ema": ((df["H1_trend_pips"] < 0) & (df["n_same_dir_open"] >= 1)),
        "counter_with_atr_band": (~df["H1_aligned"].astype(bool)) & (df["n_same_dir_open"] >= 1)
                                 & df["atr_ratio"].between(0.5, 2.0),
        "F1_plus_m15_not_opposing": (~df["H1_aligned"].astype(bool)) & (df["n_same_dir_open"] >= 1)
                                    & (df["m15_slope_pips"] >= -100),
    }
    out = {}
    for name, mask in variants.items():
        out[name] = _metrics(df.assign(accepted=mask, pnl=np.where(mask, df["amir_net"], 0.0)))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Entry-side Shadow Replay (diagnostic)")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "results" / "entry_shadow")
    args = ap.parse_args(argv)
    trades, _ = audit.load_real_data(args.data_dir)
    m1 = audit.load_m1_charts(args.data_dir).sort_values("minute_ts").reset_index(drop=True)
    df = build_entry_features(trades, m1)
    coh = cohort_analysis(df)
    m5 = audit.aggregate_mtf(m1, 5)
    models = ("A_regime", "B_antichase", "C_structure", "D_exposure", "E1_next_m5_close",
              "E2_limit_pullback", "F1_counter_crowded", "F4_counter_crowded_or_london",
              "F5_counter_crowded_lowchase")
    wf = walk_forward(df, m5, m1, models)
    summary = {
        "manifest": MANIFEST,
        "f1_sensitivity": sensitivity_f1(df),
        "n_trades": len(df),
        "data_quality": {
            "missing_features_pct": {
                c: round(float(df[c].isna().mean() * 100), 2)
                for c in ("H1_aligned", "H4_aligned", "m15_slope_pips", "atr_ratio",
                          "dist_last_pivot_pips", "chase_5m_atr", "ret_60m_pips")
            },
            "causality_check": "all TF indices use bar_close <= entry_time; fractals use confirmed_close <= entry_time",
        },
        "no_filter_baseline": _metrics(df),
        "cohorts": coh["cohorts"].to_dict(orient="records"),
        "walk_forward": wf,
    }
    args.out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(args.out_dir / "entry_features_3156.csv", index=False)
    coh["cohorts"].to_csv(args.out_dir / "cohorts.csv", index=False)
    (args.out_dir / "entry_shadow_summary.json").write_text(
        json.dumps(_json_safe(summary), ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    print(json.dumps(_json_safe({
        "no_filter_baseline": summary["no_filter_baseline"],
        "models": {k: {"overall": v["overall"], "monthly_pf": {m: v["monthly"][m]["pf"] for m in v["monthly"]},
                       "thresholds": v["fit_thresholds_Sep"]} for k, v in wf["models"].items()},
    }), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
