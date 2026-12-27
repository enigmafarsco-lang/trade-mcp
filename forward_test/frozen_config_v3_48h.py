"""Independent pre-registered V3-48H-CAP configuration and hash lock.

Distinct engine from FROZEN_V2 (a4b312c6...): inherits the frozen causal F1
entry gate, GS_phase10 candidate stream, VWAP/TP and basket sizing, and ADDS
two hard causal time bounds plus removes the PF_KILL governance rule that was
calibrated for unbounded holding.  FROZEN_V2 files are NOT modified.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

BASE_V2_HASH = "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"

V3_48H_CONFIG = {
    "version": "3.0-48H-CAP",
    "based_on_v2_hash": BASE_V2_HASH,
    "entry": {
        "h1_ema": 20,
        "cold_start": "counter_h1_if_flat",
        "addon": "counter_h1_and_n_same>=1",
        "aligned": "always_reject",
    },
    "arm_A": {"knots_u": [0.0, 0.10, 0.50, 0.90, 1.00],
              "knots_d": [5.0, 15.8, 50.8, 82.0, 100.0], "seed": 20250911},
    "arm_B": {"delta_pips": 50.0},
    "basket": {"pip": 0.1, "usd_pip_lot": 10.0, "cost_pips": 2.0},
    "caps": {
        "max_basket_hold_sec": 172800,        # 48h hard basket time cap
        "weekend_flatten_weekday": 4,         # Friday (Mon=0)
        "weekend_flatten_hour_utc": 16,       # before earliest Fri 16:58 UTC close
        "tp_priority_on_tie": True,
    },
    "gov": {
        "dd_alert": -10000.0,
        "dd_kill": -15000.0,
        "legs_alert": 12,
        "legs_block": 16,
        "feed_gap_sec": 300,
        "pf_metric": "legs",
        "kill_pf_legs": None,                 # REMOVED (unbounded-hold rule)
        "kill_min_baskets": None,
    },
}

HASH_V3 = hashlib.sha256(
    json.dumps(V3_48H_CONFIG, sort_keys=True).encode()
).hexdigest()
PREREG_HASH_FILE = Path(__file__).resolve().parent / "preregistration_v3_48h.hash"


def verify_lock_v3_48h(*, auto_create: bool = False) -> str:
    if not PREREG_HASH_FILE.exists():
        if not auto_create:
            raise FileNotFoundError(f"V3-48H pre-registration hash missing: {PREREG_HASH_FILE}")
        PREREG_HASH_FILE.write_text(HASH_V3 + "\n", encoding="utf-8")
        return HASH_V3
    stored = PREREG_HASH_FILE.read_text(encoding="utf-8").strip()
    if stored != HASH_V3:
        raise ValueError(f"V3-48H config hash mismatch: stored {stored}, current {HASH_V3}")
    return stored


if __name__ == "__main__":
    print(verify_lock_v3_48h(auto_create=True))
