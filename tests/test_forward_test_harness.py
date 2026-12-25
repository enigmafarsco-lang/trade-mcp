"""Tests for PREREGISTRATION v1.0 forward-test machinery (shadow only, no live)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "forward_test"))
import forward_test_harness as h  # noqa: E402

T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def test_frozen_config_hash_lock():
    assert h.PREREG_HASH_FILE.exists()
    assert h.PREREG_HASH_FILE.read_text().strip() == h.HASH
    assert h.fc.verify_lock(h.PREREG_HASH_FILE) == h.HASH
    assert h.COST_USD_PER_LOT == 20.0
    assert h.FROZEN["arm_A"]["seed"] == 20250911
    assert h.FROZEN["arm_B"]["delta_pips"] == 50.0


def test_arm_a_icdf_determinism_and_bounds():
    a1, a2 = h.ArmA(), h.ArmA()
    d1 = [a1.sample_delta() for _ in range(200)]
    d2 = [a2.sample_delta() for _ in range(200)]
    assert d1 == d2
    assert min(d1) >= 5.0 and max(d1) <= 100.0
    assert 40.0 < float(np.median(d1)) < 60.0


def test_gate_cold_start_and_addon_rules():
    gate = h.ValidatedF1Gate()
    assert gate.admit("SELL", [], "BULL") is True      # counter-H1, flat
    assert gate.admit("BUY", [], "BULL") is False      # aligned, flat
    assert gate.admit("BUY", [], "BEAR") is True       # counter-H1, flat
    same = [h.Leg(1, "SELL", 0.01, 4300.0, T0)]
    assert gate.admit("SELL", same, "BULL") is True    # counter-H1, same>=1
    assert gate.admit("BUY", same, "BEAR") is False    # counter-H1, opposite book
    assert gate.admit("SELL", same, "BEAR") is False   # aligned while book open


def test_basket_vwap_target_and_pnl():
    b = h.Basket(1, "BUY", "B", 50.0,
                 [h.Leg(1, "BUY", 0.02, 4000.0, T0),
                  h.Leg(2, "BUY", 0.01, 4010.0, T0)])
    assert b.vwap() == pytest.approx((4000 * 0.02 + 4010 * 0.01) / 0.03)
    assert b.target() == pytest.approx(b.vwap() + 5.0)
    px = b.target()
    pnl = sum(b.leg_pnl(leg, px) for leg in b.legs)
    assert pnl == pytest.approx((50.0 * h.USD_PIP_LOT - h.COST_USD_PER_LOT) * 0.03,
                                abs=1e-6)
    assert b.floating_usd(px, px) == pytest.approx(pnl)


def test_governance_kill_and_block_thresholds():
    gov = h.Governance()
    t = h.Tick(T0, 0, 4000.0, 4000.1, "BULL")
    s, why = gov.check([], [], t, 0, 0.0, 0.0, T0, -15001.0)
    assert s is h.Gov.FLATTEN_FAIL and "DD_KILL" in why
    s, why = gov.check([], [], t, 0, 0.0, 0.0, T0, -10001.0)
    assert s is h.Gov.CONTINUE and any(f.startswith("DD_ALERT") for f in gov.flags)
    legs = [h.Leg(i, "BUY", 0.01, 4000.0, T0) for i in range(16)]
    s, why = gov.check(legs, [], t, 0, 0.0, 0.0, T0, 0.0)
    assert s is h.Gov.HALT_NEW and why == "LEGS_BLOCK"
    s, why = gov.check([], [], t, 50, 100.0, 100.0, T0, 0.0)
    assert s is h.Gov.FLATTEN_FAIL and "PF_KILL" in why
    s, why = gov.check([h.Leg(1, "BUY", 0.01, 4000.0, T0)], [], t, 0, 0.0, 0.0,
                       datetime.fromtimestamp(-600, tz=timezone.utc), 0.0)
    assert s is h.Gov.CONTINUE and any(f.startswith("FEED_GAP") for f in gov.flags)


def test_h1_trend_uses_closed_bars_only():
    ts = np.arange(0, 240 * 60, 60, dtype=np.int64)
    cl = 4000.0 + np.sin(np.arange(len(ts)) / 40.0)
    end1, diff1 = h.h1_trend_at_closed_bars(ts, cl)
    cl2 = cl.copy()
    cl2[120 * 60:] += 500.0  # perturb from bar 120 (2 hours in)
    end2, diff2 = h.h1_trend_at_closed_bars(ts, cl2)
    assert np.array_equal(diff1[:20], diff2[:20], equal_nan=True)
    assert not np.array_equal(diff1[3:], diff2[3:])


def test_shadow_validation_report_and_no_live():
    rep = json.loads((ROOT / "forward_test" / "shadow_validation.json").read_text())
    assert rep["config_hash"] == h.HASH
    assert rep["mode"] == "SHADOW_VALIDATION_ONLY_NOT_FORWARD_TEST"
    assert rep["assertions"]["determinism"]["pass"] is True
    assert rep["assertions"]["crash_recovery"]["pass"] is True
    assert rep["assertions"]["no_future_leak"]["pass"] is True
    assert rep["assertions"]["reproduce_ArmB_GS_unfiltered"]["pass"] is True
    # Honest outcome: Amir reproduction fails by 0.35 ppts on Net -> no paper
    assert rep["all_passed"] is False
    assert rep["verdict"] == "STOP_SHADOW_FAILED_NO_PAPER"
    with pytest.raises(SystemExit):
        h.paper_entrypoint()


def test_envelope_hash_locked():
    env_text = (ROOT / "forward_test" / "envelope.json").read_text(encoding="utf-8")
    import hashlib
    stored = (ROOT / "forward_test" / "envelope.sha256").read_text().strip()
    assert hashlib.sha256(env_text.encode()).hexdigest() == stored
    env = json.loads(env_text)
    assert env["config_hash"] == h.HASH
    assert env["n_boot"] == 10_000 and env["n_baskets_per_seq"] == 100
