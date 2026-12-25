#!/usr/bin/env python3
"""Causal M1 backtest harness for the user-supplied AmirOptimizedRiskEngine.

Tests the engine on BOTH real datasets:
* ``amir``      : 3,156 real Amir positions (ReportHistory-amir.csv) — no SL, natural group exits.
* ``optimized`` : 1,329 GS-confirmed optimized entries (history/*/optimized_trades.csv)
                  with no SL and exits inherited from Amir's history (arena/fa14e785).

The harness never alters the supplied engine logic: it calls ``update_market_price``
and ``evaluate_basket_exits`` on every M1 bar close, and closes positions either at
the engine's instruction or at their natural recorded exit. All entry gates use
only data available strictly at/before entry_time.
"""

from __future__ import annotations

import argparse
import glob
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
import entry_shadow_replay as esr  # noqa: E402
from amir_optimized_risk_engine import AmirOptimizedRiskEngine, Position  # noqa: E402

PIP = 0.1
PIP_VALUE = 10.0
COST_PIPS = 2.0
SPREAD_PIPS = 1.5


def load_datasets(data_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Return (amir_trades, optimized_trades, causal_context)."""
    amir, _ = audit.load_real_data(data_dir)
    m1 = audit.load_m1_charts(data_dir).sort_values("minute_ts").reset_index(drop=True)
    tf = esr._build_tf_features(m1)
    h1 = tf["H1"]
    h1_ts = h1["ts"]
    h1_close = h1["close"]
    h1_ema = h1["ema20"]
    h1_slope = h1["ema20_slope"]

    files = sorted(glob.glob(str(data_dir / "history" / "2026-*" / "optimized_trades.csv")))
    if files:
        opt = pd.concat([pd.read_csv(p) for p in files], ignore_index=True)
    else:
        opt = pd.DataFrame()

    def context_for(entry_s: np.ndarray, direction: np.ndarray,
                    book_open_s: np.ndarray, book_close_s: np.ndarray,
                    book_dir: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Causal H1 alignment + prior same-direction open count (excludes self)."""
        j = esr._last_closed_j(h1_ts, 60, entry_s)
        ok = j >= 20
        jc = np.clip(j, 0, None)
        diff = h1_close[jc] - h1_ema[jc]
        slope = h1_slope[jc]
        bull = ok & (diff > 0) & (slope > 0)
        bear = ok & (diff < 0) & (slope < 0)
        is_aligned = np.where(direction > 0, bull, bear)
        h1_trend = np.where(bull, "BULLISH", np.where(bear, "BEARISH", "NEUTRAL"))
        same = np.zeros(len(entry_s), dtype=np.int64)
        for k, es in enumerate(entry_s):
            active = (book_open_s < es) & (book_close_s > es)
            same[k] = int((book_dir[active] == direction[k]).sum())
        return is_aligned, same, h1_trend

    amir_entry_s = audit.to_epoch_s(amir["open_time"]).astype(np.int64)
    amir_close_s = audit.to_epoch_s(amir["close_time"]).astype(np.int64)
    amir_dir_arr = np.where(amir["type"].to_numpy() == "BUY", 1, -1)
    amir_aligned, amir_same, _ = context_for(
        amir_entry_s, amir_dir_arr, amir_entry_s, amir_close_s, amir_dir_arr
    )
    ctx = {
        "m1": m1,
        "h1_ts": h1_ts, "h1_close": h1_close, "h1_ema": h1_ema, "h1_slope": h1_slope,
        "amir": {
            "entry_s": amir_entry_s,
            "close_s": audit.to_epoch_s(amir["close_time"]).astype(np.int64),
            "open_price": amir["open_price"].to_numpy(dtype=float),
            "close_price": amir["close_price"].to_numpy(dtype=float),
            "d": amir_dir_arr,
            "lot": amir["lot"].to_numpy(dtype=float),
            "pnl": amir["pnl"].to_numpy(dtype=float),
            "ticket": amir["ticket"].to_numpy(dtype=np.int64),
            "month": amir["open_local"].str[:7].to_numpy(),
            "aligned": amir_aligned, "same_dir": amir_same,
        },
    }
    if not opt.empty:
        opt_entry_s = np.round(opt["entry_ts"].to_numpy(dtype=float)).astype(np.int64)
        opt_close_s = np.round(opt["exit_ts"].to_numpy(dtype=float)).astype(np.int64)
        opt_d = np.where(opt["side"].str.upper().to_numpy() == "BUY", 1, -1)
        opt_aligned, opt_same, _ = context_for(
            opt_entry_s, opt_d, opt_entry_s, opt_close_s, opt_d
        )
        ctx["optimized"] = {
            "entry_s": opt_entry_s,
            "close_s": opt_close_s,
            "open_price": opt["entry"].to_numpy(dtype=float),
            "close_price": opt["exit"].to_numpy(dtype=float),
            "d": opt_d,
            "lot": opt["lot"].to_numpy(dtype=float),
            "pnl": opt["net_usd"].to_numpy(dtype=float),   # native tick bid/ask P&L
            "ticket": np.arange(1, len(opt) + 1, dtype=np.int64),
            "month": pd.to_datetime(opt["entry_ts"], unit="s", utc=True).dt.strftime("%Y.%m").to_numpy(),
            "aligned": opt_aligned, "same_dir": opt_same,
        }
    return amir, opt, ctx


def _metrics(df: pd.DataFrame) -> dict[str, Any]:
    if df.empty:
        return {"n": 0, "net_usd": 0.0, "pf": None, "wr_pct": None, "expectancy_usd": None, "maxdd_usd": 0.0}
    taken_df = df.loc[df["taken"]]
    if "exit_s" in taken_df.columns:
        taken_df = taken_df.sort_values(["exit_s", "ticket"], kind="stable")
    elif "exit_ts" in taken_df.columns:
        taken_df = taken_df.sort_values(["exit_ts", "ticket"], kind="stable")
    p = taken_df["pnl"].to_numpy(dtype=float)
    gw = float(p[p > 0].sum())
    gl = float(-p[p <= 0].sum())
    eq = np.cumsum(p)
    worst_i = int(np.argmin(p)) if len(p) else None
    monthly = {}
    for m, g in df.loc[df["taken"]].groupby("month"):
        w = float(g.loc[g["pnl"] > 0, "pnl"].sum())
        loss = float(-g.loc[g["pnl"] <= 0, "pnl"].sum())
        monthly[m] = {"n": len(g), "net_usd": round(float(g["pnl"].sum()), 2),
                      "pf": round(w / loss, 2) if loss > 0 else None,
                      "wr_pct": round(float((g["pnl"] > 0).mean() * 100), 1)}
    return {
        "n": int(len(p)),
        "net_usd": round(float(p.sum()), 2),
        "pf": round(gw / gl, 2) if gl > 0 else None,
        "wr_pct": round(float((p > 0).mean() * 100), 1),
        "expectancy_usd": round(float(p.mean()), 2),
        "maxdd_usd": round(float((eq - np.maximum.accumulate(eq)).min()), 2),
        "worst_trade_usd": round(float(p[worst_i]), 2) if worst_i is not None else None,
        "worst_trade_ticket": int(taken_df["ticket"].iloc[worst_i]) if worst_i is not None else None,
        "best_trade_usd": round(float(p.max()), 2) if len(p) else None,
        "monthly": monthly,
    }


def backtest(
    ctx: dict[str, Any],
    dataset: str,
    cfg: dict[str, Any],
    gate: str = "none",
    cost_usd_per_lot: float = COST_PIPS * PIP_VALUE,
    apply_cost: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Replay one dataset with the supplied engine and the chosen causal entry gate."""
    d = ctx[dataset]
    m1 = ctx["m1"]
    ts1 = m1["time"].to_numpy(dtype=np.int64)
    cl1 = m1["close"].to_numpy(dtype=float)
    entry_s, close_s = d["entry_s"], d["close_s"]
    open_px, d_arr, lot = d["open_price"], d["d"], d["lot"]
    tickets, months = d["ticket"], d["month"]
    n = len(tickets)

    order = np.argsort(entry_s, kind="stable")
    half_spread = SPREAD_PIPS * PIP / 2.0
    cost = cost_usd_per_lot if apply_cost else 0.0
    engine = AmirOptimizedRiskEngine(
        pip_size=cfg["pip_size"],
        basket_tp_pips=cfg["basket_tp_pips"],
        max_tail_risk_pips=cfg["max_tail_risk_pips"],
        max_basket_drawdown_usd=cfg.get("max_basket_drawdown_usd", 7500.0),
        enforce_basket_dd_cap=cfg.get("enforce_basket_dd_cap", False),
    )

    engine_on = cfg.get("engine_on", True)
    pnl = np.zeros(n, dtype=float)
    taken = np.zeros(n, dtype=bool)
    reason = np.full(n, "Skipped", dtype=object)
    exit_ts = np.zeros(n, dtype=np.int64)
    exit_s = np.zeros(n, dtype=float)
    hold_min = np.zeros(n, dtype=float)
    skipped = 0
    tp_exits = 0
    tail_exits = 0
    dd_exits = 0
    realised = 0.0
    min_open_pnl = 0.0
    peak_float_eq = 0.0
    max_float_dd = 0.0
    max_concurrent = 0

    # Cached causal H1 trend lookup, vectorised by entry_s
    h1_ts, h1_cl, h1_ema, h1_slope = ctx["h1_ts"], ctx["h1_close"], ctx["h1_ema"], ctx["h1_slope"]
    aligned = d["aligned"]
    same_dir = d["same_dir"]

    def decide(k: int) -> bool:
        if gate == "none":
            return True
        if gate == "their_f1":
            j = int(esr._last_closed_j(h1_ts, 60, np.array([entry_s[k]]))[0])
            bull = j >= 20 and h1_cl[j] > h1_ema[j] and h1_slope[j] > 0
            bear = j >= 20 and h1_cl[j] < h1_ema[j] and h1_slope[j] < 0
            trend = "BULLISH" if bull else "BEARISH" if bear else "NEUTRAL"
            return engine.evaluate_f1_entry_filter(
                "BUY" if d_arr[k] > 0 else "SELL", trend, int(same_dir[k])
            )
        if gate == "validated_f1":
            return bool((not aligned[k]) and same_dir[k] >= 1)
        raise ValueError(gate)

    def close_trade(k: int, px: float, at_s: int, rsn: str) -> None:
        nonlocal tp_exits, tail_exits, dd_exits, realised
        taken[k] = True
        pnl[k] = d_arr[k] * (px - open_px[k]) / PIP * PIP_VALUE * lot[k] - cost * lot[k]
        realised += float(pnl[k])
        reason[k] = rsn
        exit_ts[k] = at_s
        exit_s[k] = float(at_s)
        hold_min[k] = (at_s - entry_s[k]) / 60.0
        if rsn == "Basket_TP":
            tp_exits += 1
        elif rsn == "Basket_Tail_SL":
            tail_exits += 1
        elif rsn == "Basket_DD_Cap":
            dd_exits += 1

    def close_natural(k: int) -> None:
        nonlocal realised
        taken[k] = True
        pnl[k] = float(d["pnl"][k]) - cost * lot[k]
        realised += float(pnl[k])
        reason[k] = "Natural_Exit"
        exit_ts[k] = int(close_s[k])
        exit_s[k] = float(close_s[k])
        hold_min[k] = (close_s[k] - entry_s[k]) / 60.0

    i_start = int(np.searchsorted(ts1, int(entry_s.min()), side="left"))
    i_end = int(np.searchsorted(ts1, int(close_s.max()), side="right"))
    active: dict[int, int] = {}  # ticket -> index k
    next_ord = 0
    # Natural close buckets by bar_end
    close_events: dict[int, list[int]] = {}
    for k in range(n):
        b = int(np.searchsorted(ts1, int(close_s[k]), side="right") - 1)
        close_events.setdefault(b, []).append(k)

    for bar_i in range(i_start, i_end):
        bar_end = int(ts1[bar_i]) + 60
        px = float(cl1[bar_i])
        bid, ask = px - half_spread, px + half_spread

        # 1) Admit new entries at this bar close
        while next_ord < n and entry_s[order[next_ord]] <= bar_end:
            k = int(order[next_ord])
            if decide(k):
                t = int(tickets[k])
                active[t] = k
                engine.positions[t] = Position(
                    ticket=t, symbol="XAUUSD",
                    order_type="BUY" if d_arr[k] > 0 else "SELL",
                    volume=float(lot[k]), open_price=float(open_px[k]),
                    open_time=datetime.fromtimestamp(int(entry_s[k]), tz=timezone.utc),
                )
            else:
                skipped += 1
            next_ord += 1

        # 2) Engine market update + basket exit evaluation (M1 bar close, causal)
        if engine_on and active:
            engine.update_market_price(bid, ask)
            decision = engine.evaluate_basket_exits()
            if decision["action"] == "CLOSE_BASKET":
                reasons = " ".join(decision.get("reasons", []))
                for t in list(decision["tickets"]):
                    t = int(t)
                    k = active.pop(t, None)
                    if k is None:
                        continue
                    engine.positions.pop(t, None)
                    rsn = (
                        "Basket_DD_Cap" if "BASKET_DD_CAP" in reasons
                        else "Basket_Tail_SL" if "EMERGENCY_TAIL_SL" in reasons
                        else "Basket_TP"
                    )
                    close_trade(k, px, bar_end, rsn)

        # 3) Natural recorded exits (Amir / optimized engine's inherited exits)
        for k in close_events.get(bar_i, []):
            t = int(tickets[k])
            if t in active:
                active.pop(t)
                engine.positions.pop(t, None)
                close_natural(k)

        # 4) Mark-to-market of the open book at this M1 bar close (floating risk)
        max_concurrent = max(max_concurrent, len(active))
        if active:
            open_pnl = sum(
                d_arr[k] * (px - open_px[k]) / PIP * PIP_VALUE * lot[k] - cost * lot[k]
                for k in active.values()
            )
            min_open_pnl = min(min_open_pnl, open_pnl)
            float_eq = realised + open_pnl
            peak_float_eq = max(peak_float_eq, float_eq)
            max_float_dd = min(max_float_dd, float_eq - peak_float_eq)

    # Survivors: close at their recorded natural exit
    for t, k in list(active.items()):
        close_natural(k)
        engine.positions.pop(t, None)

    out = pd.DataFrame({
        "ticket": tickets, "month": months, "taken": taken, "pnl": np.round(pnl, 2),
        "native_pnl": d["pnl"], "reason": reason, "exit_ts": exit_ts,
        "exit_s": np.round(exit_s, 3), "hold_min": np.round(hold_min, 1),
    }).sort_values("ticket").reset_index(drop=True)
    s = _metrics(out)
    s.update({
        "dataset": dataset, "gate": gate, "config": cfg,
        "skipped": int(skipped), "basket_tp_exits": tp_exits,
        "basket_tail_sl_exits": tail_exits, "basket_dd_cap_exits": dd_exits,
        "natural_exits": int((out["reason"] == "Natural_Exit").sum()),
        "worst_floating_open_pnl_usd": round(min_open_pnl, 2),
        "max_floating_drawdown_usd": round(max_float_dd, 2),
        "max_concurrent_open": int(max_concurrent),
        "cost_applied": bool(apply_cost),
    })
    return out, s


CONFIGS = {
    "baseline_no_engine": {"engine_on": False, "pip_size": 0.1, "basket_tp_pips": 1e9,
                           "max_tail_risk_pips": 1e9, "max_basket_drawdown_usd": 7500.0},
    "literal_001_tp25_tail280": {"engine_on": True, "pip_size": 0.01, "basket_tp_pips": 25.0,
                                 "max_tail_risk_pips": 280.0, "max_basket_drawdown_usd": 7500.0},
    "unit_corrected_01_tp25": {"engine_on": True, "pip_size": 0.1, "basket_tp_pips": 25.0,
                               "max_tail_risk_pips": 280.0, "max_basket_drawdown_usd": 7500.0},
    "calibrated_01_tp50": {"engine_on": True, "pip_size": 0.1, "basket_tp_pips": 50.0,
                           "max_tail_risk_pips": 280.0, "max_basket_drawdown_usd": 7500.0},
    "calibrated_01_tp50_no_tail": {"engine_on": True, "pip_size": 0.1, "basket_tp_pips": 50.0,
                                   "max_tail_risk_pips": 1e9, "max_basket_drawdown_usd": 7500.0},
    "literal_plus_dd_cap": {"engine_on": True, "pip_size": 0.01, "basket_tp_pips": 25.0,
                            "max_tail_risk_pips": 280.0, "max_basket_drawdown_usd": 7500.0,
                            "enforce_basket_dd_cap": True},
}


def run_all(data_dir: Path, out_dir: Path) -> None:
    _, _, ctx = load_datasets(data_dir)
    rows = []
    for dataset in ("amir", "optimized"):
        if dataset not in ctx:
            continue
        for gate in ("none", "their_f1", "validated_f1"):
            for cname, cfg in CONFIGS.items():
                _, s = backtest(ctx, dataset, cfg, gate=gate)
                rows.append({"dataset": dataset, "gate": gate, "config": cname,
                             "n": s["n"], "skipped": s["skipped"],
                             "TP": s["basket_tp_exits"], "TailSL": s["basket_tail_sl_exits"],
                             "DDcap": s["basket_dd_cap_exits"], "Natural": s["natural_exits"],
                             "Net": s["net_usd"], "PF": s["pf"], "WR": s["wr_pct"],
                             "Exp": s["expectancy_usd"], "MaxDD": s["maxdd_usd"],
                             "WorstTrade": s["worst_trade_usd"], "WorstFloat": s["worst_floating_open_pnl_usd"],
                             "MaxFloatDD": s["max_floating_drawdown_usd"], "MaxOpen": s["max_concurrent_open"],
                             "PF_Sep": s["monthly"].get("2026.09", {}).get("pf"),
                             "PF_Oct": s["monthly"].get("2026.10", {}).get("pf"),
                             "PF_Nov": s["monthly"].get("2026.11", {}).get("pf"),
                             "PF_Dec": s["monthly"].get("2026.12", {}).get("pf")})
    df = pd.DataFrame(rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_dir / "optimized_engine_matrix.csv", index=False)
    (out_dir / "optimized_engine_matrix.json").write_text(
        json.dumps(_safe(df.to_dict(orient="records")), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.set_option("display.width", 260)
    print(df.to_string(index=False))


def _safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _safe(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_safe(v) for v in obj]
    if isinstance(obj, float) and not np.isfinite(obj):
        return None if np.isnan(obj) else "inf" if obj > 0 else "-inf"
    return obj


def run_sensitivity(ctx: dict[str, Any], out_dir: Path) -> None:
    """TP sensitivity (no tail SL) + train(Sep-Oct)-fitted TP tested on Nov-Dec."""
    rows = []
    for dataset in ("amir", "optimized"):
        if dataset not in ctx:
            continue
        for gate in ("none", "validated_f1"):
            for tp in (15.0, 25.0, 35.0, 50.0, 65.0, 80.0, 120.0, 1e9):
                cfg = {"engine_on": True, "pip_size": 0.1, "basket_tp_pips": tp,
                       "max_tail_risk_pips": 1e9, "max_basket_drawdown_usd": 7500.0}
                _, s = backtest(ctx, dataset, cfg, gate=gate)
                rows.append({"dataset": dataset, "gate": gate, "TP_pips": tp, "n": s["n"],
                             "basket_tp_exits": s["basket_tp_exits"], "Net_USD": s["net_usd"],
                             "PF": s["pf"], "MaxDD_USD": s["maxdd_usd"],
                             **{f"PF_{m[-2:]}": v["pf"] for m, v in s["monthly"].items()}})
    out_dir.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(rows)
    df.to_csv(out_dir / "sensitivity_tp.csv", index=False)
    # Walk-forward: TP fitted on Sep-Oct close baskets from Basket Auditor, tested on Nov-Dec
    wf = {}
    bdir = out_dir.parent / "basket_audit"
    baskets = pd.read_csv(bdir / "baskets.csv", parse_dates=["close_time"])
    snaps = pd.read_csv(bdir / "basket_snapshots.csv")
    close = snaps.loc[snaps["tag"] == "close"].merge(baskets[["basket_id", "close_time"]], on="basket_id")
    close["month"] = close["close_time"].dt.strftime("%Y.%m")
    train_tp = float(close.loc[close["month"].isin(["2026.09", "2026.10"]), "price_vs_open_wavg_pips"].median())
    cfg = {"engine_on": True, "pip_size": 0.1, "basket_tp_pips": train_tp,
           "max_tail_risk_pips": 1e9, "max_basket_drawdown_usd": 7500.0}
    for gate in ("none", "validated_f1"):
        out, _ = backtest(ctx, "amir", cfg, gate=gate)
        oos = out.loc[out["month"].isin(["2026.11", "2026.12"])]
        wf[f"amir_{gate}"] = {"train_tp_pips": round(train_tp, 1), "train_months": ["2026.09", "2026.10"],
                              "test_months": ["2026.11", "2026.12"], "OOS": _safe(_metrics(oos))}
    (out_dir / "walkforward_tp.json").write_text(json.dumps(wf, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Backtest AmirOptimizedRiskEngine on both datasets")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent.parent / "results" / "optimized_engine")
    ap.add_argument("--sensitivity", action="store_true", help="Also run TP sensitivity + walk-forward")
    args = ap.parse_args(argv)
    _, _, ctx = load_datasets(args.data_dir)
    if args.sensitivity:
        run_sensitivity(ctx, args.out_dir)
    else:
        run_all(args.data_dir, args.out_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
