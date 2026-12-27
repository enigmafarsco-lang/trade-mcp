"""Regression checks for the independent V3-48H-CAP pre-registration and gate."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "forward_test"))

import frozen_config_v2 as fc2  # noqa: E402
import frozen_config_v3_48h as fc3  # noqa: E402
from v3_48h_engine import PASS_CRITERIA, evaluate_pass  # noqa: E402


def test_v3_hash_is_locked_and_distinct_from_frozen_v2():
    assert fc3.verify_lock_v3_48h(auto_create=False) == fc3.HASH_V3
    assert len(fc3.HASH_V3) == 64
    assert fc3.HASH_V3 != fc2.HASH_V2
    assert fc3.BASE_V2_HASH == fc2.HASH_V2
    assert fc3.V3_48H_CONFIG["caps"]["max_basket_hold_sec"] == 48 * 3600
    assert fc3.V3_48H_CONFIG["gov"]["kill_pf_legs"] is None


def test_preregistered_pass_criteria_are_enforced():
    good = {"n_gt48h": 0, "max_basket_hold_h": 48.0, "verdict": "RUNNING",
            "net": 500.0, "pf_legs": 1.76, "worst_floating_open": -705.07}
    assert evaluate_pass(good)["passed"] is True
    assert PASS_CRITERIA["pf_legs"] == 1.30
    bad_pf = dict(good, pf_legs=1.17)
    assert evaluate_pass(bad_pf)["checks"]["pf_legs"] is False
    bad_hold = dict(good, n_gt48h=1)
    assert evaluate_pass(bad_hold)["checks"]["hard_48h"] is False
    bad_float = dict(good, worst_floating_open=-6706.14)
    assert evaluate_pass(bad_float)["checks"]["floating"] is False
