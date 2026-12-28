"""Frozen research lock V9-ALIGNED-SLOPE: direction-aligned steep slope gate.

Motivation: causal diagnosis of V8 month-11 basket #41 showed |vel300| allowed 16 BUY
add-on legs while price fell steeply. Corrected hypothesis: steep slope *in the basket
direction*. Pre-registration: docs/V9-ALIGNED-SLOPE-PREREG-FA.md.
Research replay only, ORDERS=0, No-Go for paper/live; active motor untouched.
"""
from __future__ import annotations

import hashlib
import json

V9_CONFIG = {
    "lock_id": "V9-ALIGNED-SLOPE",
    "data": "data/dukascopy_2026/cache_1s_7m.npz",
    "months": [f"2026-{m:02d}" for m in range(6, 13)],
    "is_months": ["2026-06", "2026-07", "2026-08", "2026-09"],
    "oos_months": ["2026-10", "2026-11", "2026-12"],
    "arms": ["A", "B"],
    "lot": 0.01,
    "fixed": {
        "max_legs": 19,
        "lot_mult": 1.0,
        "max_lot": 0.01,
        "delta_mult": 1.0,
        "f1_addon": False,
    },
    "step_grid_pips": [2, 3, 5],
    "gates": {
        "ALIGNED_60": {"steep_pips_per_s": 0.0892, "no_brake_ratio": None},
        "ALIGNED_75": {"steep_pips_per_s": 0.1267, "no_brake_ratio": None},
        "ALIGNED_NO_BRAKE": {"steep_pips_per_s": 0.0892, "no_brake_ratio": 0.50},
    },
    "exit_policy": None,  # BASE_TP from V8 IS winner
    "selection": "highest mean score_of(A,B) over IS months 06-09",
    "evaluation": "single OOS evaluation on months 10-12 after IS selection",
    "pass_criteria": {
        "oos_min_pf_both_arms": 1.30,
        "oos_every_month_net_positive_both_arms": True,
        "oos_max_gt48h_every_month": 0,
        "oos_min_worst_floating_open": -1500.0,
        "min_depth_gain_vs_v3_pct": 20.0,
    },
    "unchanged": [
        "V3-48H-CAP d3739833...", "FROZEN_V2 a4b312c6...",
        "TIME_CAP_48H", "WEEKEND_FLATTEN", "DDalert/kill", "legs_block=16",
        "PF_KILL disabled", "ORDERS=0", "No-Go for paper/live",
    ],
}


def config_hash() -> str:
    return hashlib.sha256(json.dumps(V9_CONFIG, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


HASH_V9 = config_hash()
