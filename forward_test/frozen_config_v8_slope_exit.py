"""Frozen research lock V8-SLOPE-EXIT: V7 steep-slope gate + causal basket exit redesign.

V3-48H-CAP core, 48h cap, weekend flatten, DDalert/kill and all 9 disabled motors are
untouched. Research replay only, ORDERS=0, No-Go for paper/live.
"""
from __future__ import annotations

import hashlib
import json

V8_CONFIG = {
    "lock_id": "V8-SLOPE-EXIT",
    "data": "data/dukascopy_2026/cache_1s_7m.npz",
    "months": [f"2026-{m:02d}" for m in range(6, 13)],
    "is_months": ["2026-06", "2026-07", "2026-08", "2026-09"],
    "oos_months": ["2026-10", "2026-11", "2026-12"],
    "arms": ["A", "B"],
    "lot": 0.01,
    "fixed": {
        "step_pips": 2,
        "max_legs": 19,
        "lot_mult": 1.0,
        "max_lot": 0.01,
        "delta_mult": 1.0,
        "f1_addon": False,
    },
    "gates": {
        "STEEP": {"steep_pips_per_s": 0.0892},      # V7 IS 60th pct of |vel300|
        "STEEP_STRICT": {"steep_pips_per_s": 0.1267},  # V7 IS 75th pct (sensitivity only)
    },
    "exit_grid": [
        {"key": "BASE_TP", "policy": None},
        {"key": "FSTOP_100", "policy": {"kind": "FSTOP", "limit_usd": -100.0}},
        {"key": "FSTOP_200", "policy": {"kind": "FSTOP", "limit_usd": -200.0}},
        {"key": "FSTOP_300", "policy": {"kind": "FSTOP", "limit_usd": -300.0}},
        {"key": "BRAKE_EXIT", "policy": {"kind": "BRAKE", "reverse_sec": 60}},
    ],
    "sensitivity_steps": [2, 3],
    "selection": "highest mean score_of(A,B) over IS months 06-09 among the 5 primary exit variants",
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
    return hashlib.sha256(json.dumps(V8_CONFIG, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


HASH_V8 = config_hash()
