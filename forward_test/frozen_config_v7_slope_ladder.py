"""Frozen research lock V7-SLOPE-LADDER: tight ladder gated by causal slope / no-brake.

Hypothesis (from user): on a steep trend before it brakes, price keeps moving far enough
to support many tightly spaced add-on legs; V3's single-leg structure cannot exploit that
window. All V3-48H-CAP core rules remain immutable. Research replay only, ORDERS=0,
No-Go for paper/live; the active application motor is NOT changed.
"""
from __future__ import annotations

import hashlib
import json

V7_CONFIG = {
    "lock_id": "V7-SLOPE-LADDER",
    "data": "data/dukascopy_2026/cache_1s_7m.npz",
    "months": [f"2026-{m:02d}" for m in range(6, 13)],
    "is_months": ["2026-06", "2026-07", "2026-08", "2026-09"],
    "oos_months": ["2026-10", "2026-11", "2026-12"],
    "arms": ["A", "B"],
    "lot": 0.01,
    "step_grid_pips": [2, 3, 5, 10],
    "gates": ["ALL", "STEEP", "STEEP_NO_BRAKE"],
    "fixed": {
        "max_legs": 19,          # from user's 19-leg observation, not fitted on our OOS
        "lot_mult": 1.0,
        "max_lot": 0.01,
        "delta_mult": 1.0,
        "f1_addon": False,
    },
    "features": {
        "vel300_win": 300,       # 5-min slope, pips/s, causal
        "vel60_win": 60,         # 1-min slope, pips/s, causal
        "steep_pips_per_s": 0.0892,   # IS months 06-09 60th pct of |vel300|
        "no_brake_ratio": 0.50,       # recent slope >= 50% of prior slope, trade direction
    },
    "pass_criteria": {
        "oos_min_pf_both_arms": 1.30,
        "oos_max_gt48h": 0,
        "oos_every_month_net_positive_both_arms": True,
        "oos_min_worst_floating_open": -1500.0,
        "min_depth_gain_vs_v3_pct": 20.0,
        "selection": "highest mean score_of(A,B) over IS months 06-09 (score caps depth at 3)",
        "evaluation": "single OOS evaluation on months 10-12 after IS selection",
    },
    "unchanged": [
        "V3-48H-CAP d3739833...", "FROZEN_V2 a4b312c6...",
        "TIME_CAP_48H", "WEEKEND_FLATTEN", "DDalert/kill", "legs_block=16",
        "PF_KILL disabled", "ORDERS=0", "No-Go for paper/live",
    ],
}


def config_hash() -> str:
    return hashlib.sha256(json.dumps(V7_CONFIG, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


HASH_V7 = config_hash()


def verify_lock_v7() -> None:
    assert config_hash() == HASH_V7
