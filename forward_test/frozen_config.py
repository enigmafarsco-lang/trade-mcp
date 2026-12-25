"""Frozen PREREGISTRATION v1.0 configuration and hash lock.

Any post-start change to FROZEN invalidates the forward test.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

PIP = 0.1
USD_PIP_LOT = 10.0
COST_PIPS = 2.0
COST_USD_PER_LOT = COST_PIPS * USD_PIP_LOT  # $20/lot, same as reference controls
SPREAD_PIPS = 1.5
HALF_SPREAD = SPREAD_PIPS * PIP / 2.0

FROZEN = {
    "entry": {
        "h1_ema": 20,
        "cold_start": "counter_h1_if_flat",
        "addon": "counter_h1_and_n_same>=1",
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
        "kill_pf": 1.30,
        "kill_min_baskets": 50,
        "feed_gap_sec": 300,
    },
    "test": {
        "min_weeks": 4,
        "max_weeks": 8,
        "pass_pf": 1.50,
        "pass_maxdd": 8000.0,
    },
}

HASH = hashlib.sha256(json.dumps(FROZEN, sort_keys=True).encode()).hexdigest()


def verify_lock(hash_file: Path, *, auto_create: bool = True) -> str:
    """Return stored hash or abort on divergence from FROZEN."""
    if not hash_file.exists():
        if not auto_create:
            sys.exit("[ABORT] preregistration.hash missing; cannot start.")
        hash_file.write_text(HASH + "\n", encoding="utf-8")
        return HASH
    stored = hash_file.read_text(encoding="utf-8").strip()
    if stored != HASH:
        sys.exit(
            f"[ABORT] config diverged from pre-registration "
            f"(stored={stored}, computed={HASH}). Restart from zero."
        )
    return stored
