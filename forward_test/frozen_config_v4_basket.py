#!/usr/bin/env python3
"""Pre-registered V4-BASKET research grid: Amir-style pyramid add-ons under <=48h cap.

Scientific method: hypotheses and pass criteria are locked BEFORE any run.
No stop-loss / time-stop / rescue / 24h cap / PF_KILL is introduced.
The frozen locks FROZEN_V2 (a4b312c6...) and V3-48H-CAP (d3739833...) are untouched.
Research replay only: ORDERS=0, No-Go for paper/live unless two independent
forward passes are later completed.
"""

from __future__ import annotations

import hashlib
import json

V4_CONFIG = {
    "version": "4.0-basket-research",
    "based_on_v3_hash": "d3739833ebcab9e732f4ebc362988831102c058124b94fed83aee22b75d55341",
    "data": "data/dukascopy_2026/cache_1s_7m.npz (10,274,587 1s rows, months 06-12 / 2026)",
    "split": {"in_sample_months": ["2026-06", "2026-07", "2026-08", "2026-09"],
              "out_of_sample_months": ["2026-10", "2026-11", "2026-12"]},
    "unchanged_v3": {
        "entry_signal": "GS_phase10 causal (thr=1075) + ValidatedF1GateV2 for initial leg",
        "caps": {"max_basket_hold_sec": 172800, "weekend_flatten_weekday": 4,
                 "weekend_flatten_hour_utc": 16, "tp_priority_on_tie": True},
        "gov": {"dd_alert": -10000.0, "dd_kill": -15000.0, "legs_alert": 12,
                "legs_block": 16, "feed_gap_sec": 300, "kill_pf_legs": None},
        "cost_usd_per_lot": 20.0, "pip": 0.1, "usd_pip_lot": 10.0,
    },
    "empirical_motivation": {
        "amir_files": "history/2026-09..12/amir_trades.csv",
        "amir_legs_per_basket_mean": 2.62, "amir_max_legs_per_basket": 24,
        "amir_consecutive_leg_spacing_usd_median": 4.92,
        "amir_lot_progression": [0.01, 0.02, 0.04, 0.06],
        "v3_legs_per_basket_mean": 1.52, "v3_single_leg_basket_pct": 72.7,
    },
    "pyramid_mechanism": {
        "trigger": "price moves AGAINST the open basket by >= step_pips * PIP from last leg entry",
        "cooldown_sec": 300,
        "addon_price": "ask for BUY, bid for SELL (same_execution_as_initial)",
        "max_legs_per_basket": "grid parameter (global legs_block=16 still enforced)",
        "f1_addon": "if True, add-on also requires counter-H1 (ValidatedF1GateV2)",
    },
    "grid": [
        {"id": "P0_V3_BASE", "step_pips": None, "max_legs": 1, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": True},
        {"id": "P1_STEP50_L6_F1", "step_pips": 50.0, "max_legs": 6, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": True},
        {"id": "P2_STEP50_L10_F1", "step_pips": 50.0, "max_legs": 10, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": True},
        {"id": "P3_STEP50_L6_ANY", "step_pips": 50.0, "max_legs": 6, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False},
        {"id": "P4_STEP30_L6_F1", "step_pips": 30.0, "max_legs": 6, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": True},
        {"id": "P5_STEP75_L6_F1", "step_pips": 75.0, "max_legs": 6, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": True},
        {"id": "P6_STEP50_L6_LOT15", "step_pips": 50.0, "max_legs": 6, "lot_mult": 1.5,
         "max_lot": 0.05, "delta_mult": 1.0, "f1_addon": True},
        {"id": "P7_STEP50_L6_D15", "step_pips": 50.0, "max_legs": 6, "lot_mult": 1.0,
         "max_lot": 0.01, "delta_mult": 1.5, "f1_addon": True},
        {"id": "P8_STEP50_L8_LOT15_D15", "step_pips": 50.0, "max_legs": 8, "lot_mult": 1.5,
         "max_lot": 0.05, "delta_mult": 1.5, "f1_addon": True},
    ],
    "arms": ["A", "B"],
    "selection": ("among in-sample configs passing safety guard (n_gt48h==0, max_basket_hold_h<=48.01, "
                  "verdict=='RUNNING' for both arms), pick highest mean legs_per_basket across arms; "
                  "tie-break by higher mean pf_legs, then lower abs(worst_floating_open)"),
    "pass_criteria": {
        "legs_per_basket_mean_min": 2.0,
        "n_gt48h_max": 0,
        "max_basket_hold_h_max": 48.01,
        "verdict": "RUNNING",
        "net_usd_min_gt": 0.0,
        "pf_legs_min": 1.30,
        "worst_floating_open_min": -2500.0,
        "evaluated_on": "out_of_sample_months, both arms",
    },
}

HASH_V4 = hashlib.sha256(json.dumps(V4_CONFIG, sort_keys=True).encode()).hexdigest()
EXPECTED_HASH_V4 = "74a92d881aafb084ab4f0e719708be2a543f0d2232f7b740bbe4e4ff12196920"


def verify_lock_v4() -> str:
    if HASH_V4 != EXPECTED_HASH_V4:
        raise RuntimeError(f"[ABORT v4] pre-registration hash drift: {HASH_V4}")
    return HASH_V4


if __name__ == "__main__":
    print(HASH_V4)
