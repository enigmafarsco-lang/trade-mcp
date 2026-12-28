"""Frozen research lock V10-PRO-LADDER: trend-following add-on ladder in steep trends.

V4-V9 ladders added legs when price moved AGAINST the basket (Amir-style averaging down,
see docs/V4-BASKET-PREREG-FA.md). User's current hypothesis is different: when the trend
has a steep slope and has not yet braked, enlarge the basket *with* the trend. V10 tests
that causal mechanism (ladder_direction=PRO) with direction-aligned slope gate.
Research replay only, ORDERS=0, No-Go for paper/live; active motor untouched.
"""
from __future__ import annotations

import hashlib
import json

V10_CONFIG = {
    "lock_id": "V10-PRO-LADDER",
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
    "step_grid_pips": [2, 5, 10],
    "gates": {
        "ALIGNED_60": {"steep_pips_per_s": 0.0892, "no_brake_ratio": None},
        "ALIGNED_NO_BRAKE": {"steep_pips_per_s": 0.0892, "no_brake_ratio": 0.50},
        "NONE": None,
    },
    "ladder_directions": ["PRO", "COUNTER"],
    "controls": [("COUNTER", "ALIGNED_60", 2), ("COUNTER", "NONE", 2)],
    "exit_policy": None,  # BASE_TP from V8 IS winner
    "selection": "highest mean score_of(A,B) over IS months 06-09 among all 11 configs",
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
    return hashlib.sha256(json.dumps(V10_CONFIG, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


HASH_V10 = config_hash()
