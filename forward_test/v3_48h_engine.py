#!/usr/bin/env python3
"""Isolated V3-48H-CAP engine wrapper (independent from FROZEN_V2).

Verifies its own pre-registered hash lock, then calls the shared tick-loop
harness with the three pre-registered V3-48H-CAP differences:
  1) hard 48h basket cap (TIME_CAP_48H)
  2) Friday >= 16:00 UTC weekend flatten (WEEKEND_FLATTEN)
  3) PF_KILL disabled (DD_KILL/legs/governance otherwise unchanged)
"""

from __future__ import annotations

from typing import Any

import backtest_6m_ticks as b6
import frozen_config_v3_48h as fc3
import numpy as np

PASS_CRITERIA = {
    "max_basket_hold_h": 48.01,
    "pf_legs": 1.30,
    "worst_floating_open_floor": -2500.0,
}


def run_v3(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray, trend: np.ndarray,
           cands: np.ndarray, arm: str, *, mode: str) -> dict[str, Any]:
    """Run one pre-registered V3-48H-CAP validation; returns report + rows."""
    fc3.verify_lock_v3_48h(auto_create=False)
    res = b6.run_tick_engine(
        ts, bid, ask, trend, cands, arm, mode=mode,
        max_basket_hold_sec=fc3.V3_48H_CONFIG["caps"]["max_basket_hold_sec"],
        weekend_flatten=True,
        disable_pf_kill=True,
    )
    rep = res["report"]
    bs = res["baskets"]
    rep["engine"] = "V3-48H-CAP"
    rep["config_hash"] = fc3.HASH_V3
    rep["base_v2_hash"] = fc3.BASE_V2_HASH
    rep["max_basket_hold_h"] = round(max((b["hold_min"] / 60.0 for b in bs), default=0.0), 2)
    rep["n_gt48h"] = sum(1 for b in bs if b["hold_min"] / 60.0 > 48.0)
    rep["n_gt24h"] = sum(1 for b in bs if b["hold_min"] / 60.0 > 24.0)
    rep["n_time_cap_closed"] = sum(1 for b in bs if b["close_reason"] == "TIME_CAP_48H")
    rep["time_cap_pnl_usd"] = round(
        sum(b["net_pnl_usd"] for b in bs if b["close_reason"] == "TIME_CAP_48H"), 2)
    rep["n_weekend_flatten"] = sum(1 for b in bs if b["close_reason"] == "WEEKEND_FLATTEN")
    return res


def evaluate_pass(rep: dict[str, Any]) -> dict[str, Any]:
    """Pre-registered 5-condition pass/fail check (both arms must pass)."""
    checks = {
        "hard_48h": rep["n_gt48h"] == 0 and rep["max_basket_hold_h"] <= PASS_CRITERIA["max_basket_hold_h"],
        "running": rep["verdict"] == "RUNNING",
        "net_positive": rep["net"] > 0,
        "pf_legs": rep["pf_legs"] >= PASS_CRITERIA["pf_legs"],
        "floating": rep["worst_floating_open"] >= PASS_CRITERIA["worst_floating_open_floor"],
    }
    return {"passed": all(checks.values()), "checks": checks}
