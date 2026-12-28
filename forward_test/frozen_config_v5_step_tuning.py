#!/usr/bin/env python3
"""Pre-registered V5-STEP-TUNING: calibrate pyramid step spacing on our own 1s data.

One-factor-at-a-time scientific calibration: ONLY `step_pips` varies.
All V3-48H-CAP entry/exit/governance/caps are held fixed; lot flat 0.01,
cooldown 300s, max_legs 6, f1_addon=False (pure price-step gate).
Expanding-window walk-forward with median-across-folds (plateau) selection to
avoid single-peak overfitting. Pre-registered BEFORE any sweep is run.
Research replay only: ORDERS=0, No-Go for paper/live.
"""

from __future__ import annotations

import hashlib
import json

V5_CONFIG = {
    "version": "5.0-step-tuning",
    "based_on_v3_hash": "d3739833ebcab9e732f4ebc362988831102c058124b94fed83aee22b75d55341",
    "data": "data/dukascopy_2026/cache_1s_7m.npz (10,274,587 1s rows, months 06-12 / 2026)",
    "objective": "experimentally tune ladder step spacing (pips) on our own data, not copy Amir's ~50 pips",
    "controlled_fixed": {
        "engine_core": "V3-48H-CAP (GS_phase10 thr=1075 + ValidatedF1GateV2 first leg + VWAP/TP)",
        "caps": {"max_basket_hold_sec": 172800, "weekend_flatten_weekday": 4,
                 "weekend_flatten_hour_utc": 16},
        "gov": {"dd_alert": -10000.0, "dd_kill": -15000.0, "legs_alert": 12,
                "legs_block": 16, "feed_gap_sec": 300, "kill_pf_legs": None},
        "lot": 0.01, "lot_mult": 1.0, "delta_mult": 1.0,
        "cooldown_sec": 300, "max_legs": 6, "f1_addon": False,
        "no_stop_no_rescue": True,
    },
    "step_grid_pips": [15, 25, 35, 50, 70, 90, 120, 150, 200, 300],
    "baseline_step_pips": None,
    "arms": ["A", "B"],
    "folds": [
        {"name": "F1", "train": ["2026-06", "2026-07"], "test": ["2026-08", "2026-09"]},
        {"name": "F2", "train": ["2026-06", "2026-07", "2026-08"], "test": ["2026-09", "2026-10"]},
        {"name": "F3", "train": ["2026-06", "2026-07", "2026-08", "2026-09"],
         "test": ["2026-10", "2026-11", "2026-12"]},
    ],
    "score_formula": ("score = min(legs_per_basket, 3.0) + 0.5*min(pf_legs, 2.0) "
                      "+ 0.002*clamp(net_usd, -3000, 3000) "
                      "- 0.002*max(0, -worst_floating_open), averaged over arms"),
    "selection": ("safety gate on EVERY test fold and both arms (n_gt48h==0, "
                  "max_basket_hold_h<=48.01, verdict=='RUNNING'); among passing steps, "
                  "pick highest MEDIAN test-fold score (plateau across folds, not single peak); "
                  "tie-break by smaller step_pips"),
    "confirmation": ("report full step grid on final OOS months 10-12 plus baseline; "
                     "s* is selected using only pre-registered fold scores"),
    "pass_criteria": {
        "legs_per_basket_mean_min": 2.0,
        "n_gt48h_max": 0,
        "max_basket_hold_h_max": 48.01,
        "verdict": "RUNNING",
        "net_usd_min_gt": 0.0,
        "pf_legs_min": 1.30,
        "worst_floating_open_min": -2500.0,
        "evaluated_on": "months 10-12, both arms",
    },
}

HASH_V5 = hashlib.sha256(json.dumps(V5_CONFIG, sort_keys=True).encode()).hexdigest()
EXPECTED_HASH_V5 = "25d0c95b760e917e4823e862d258acb3bd4d37c3d1305a337bc11d2cca0b8089"


def verify_lock_v5() -> str:
    if HASH_V5 != EXPECTED_HASH_V5:
        raise RuntimeError(f"[ABORT v5] pre-registration hash drift: {HASH_V5}")
    return HASH_V5


if __name__ == "__main__":
    print(HASH_V5)
