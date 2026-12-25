"""Frozen PREREGISTRATION v2.0 configuration and hash lock (verbatim FROZEN_V2)."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

PIP = 0.1
USD_PIP_LOT = 10.0
COST_PIPS = 2.0
COST_USD_PER_LOT = COST_PIPS * USD_PIP_LOT
SPREAD_PIPS = 1.5
HALF_SPREAD = SPREAD_PIPS * PIP / 2.0

FROZEN_V2 = {
    "version": "2.0",
    "entry": {
        "h1_ema": 20,
        "cold_start": "counter_h1_if_flat",
        "addon": "counter_h1_and_n_same>=1",
        "aligned": "always_reject",
    },
    "arm_A": {
        "knots_u": [0.0, 0.10, 0.50, 0.90, 1.00],
        "knots_d": [5.0, 15.8, 50.8, 82.0, 100.0],
        "seed": 20250911,
    },
    "arm_B": {"delta_pips": 50.0},
    "gov": {
        "dd_alert": -10000.0,
        "dd_kill": -15000.0,
        "legs_alert": 12,
        "legs_block": 16,
        "kill_pf_legs": 1.00,
        "kill_min_baskets": 50,
        "feed_gap_sec": 300,
        "pf_metric": "legs",
    },
    "shadow": {
        "tolerance": 0.03,
        "targets": {
            "ArmB_GS": {"pf": 2.44, "net": 22849.17},
            "ArmB_Amir": {"pf": 2.56, "net": 81765.00},
        },
    },
    "mc_envelope": {"quantile": 0.99, "mtm_multiplier": 1.5},
    "test": {
        "min_weeks": 4,
        "max_weeks": 8,
        "pass_pf_legs": 1.50,
        "pass_maxdd_closed": 8000.0,
    },
}

HASH_V2 = hashlib.sha256(
    json.dumps(FROZEN_V2, sort_keys=True).encode()
).hexdigest()
PREREG_HASH_FILE = Path(__file__).resolve().parent / "preregistration_v2.hash"


def verify_lock_v2(*, auto_create: bool = True) -> str:
    if not PREREG_HASH_FILE.exists():
        if not auto_create:
            sys.exit("[ABORT v2] preregistration_v2.hash missing.")
        PREREG_HASH_FILE.write_text(HASH_V2 + "\n", encoding="utf-8")
        return HASH_V2
    stored = PREREG_HASH_FILE.read_text(encoding="utf-8").strip()
    if stored != HASH_V2:
        sys.exit(
            f"[ABORT v2] config hash mismatch.\n"
            f"  stored:  {stored}\n"
            f"  current: {HASH_V2}\n"
            f"  Any post-start change invalidates the test."
        )
    return stored
