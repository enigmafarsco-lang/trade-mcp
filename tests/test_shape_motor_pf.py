"""PF system: lot tiers, equal-risk sizing, Chandelier trail exit, priority arbitration."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_pf():
    spec = importlib.util.spec_from_file_location(
        "shape_motor_pf_test", ROOT / "scripts" / "shape_motor_pf.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_lot_mult_pf_tiers():
    smp = _load_pf()
    assert smp.lot_mult_pf(14.0) == 4.0
    assert smp.lot_mult_pf(2.6) == 3.0
    assert smp.lot_mult_pf(1.9) == 2.0
    assert smp.lot_mult_pf(1.4) == 1.0
    assert smp.lot_mult_pf(1.05) == 0.5


def test_risk_mults_inverse_and_clipped():
    smp = _load_pf()
    out = smp.risk_mults({"tight": 1.0, "wide": 4.0, "mid": 2.0})
    assert out["tight"] == 2.0       # median 2.0 / 1.0
    assert out["mid"] == 1.0
    assert out["wide"] == 0.5        # clipped at lower bound


def test_simulate_pf_trail_ratchet_exit():
    smp = _load_pf()
    # long: 100 -> 110 (extreme) -> 104 : trail 1.0*5=5 locks level 105
    mid = [100.0, 103.0, 110.0, 104.0, 100.0]
    fires = [{"j": 0, "rng": 5.0}]
    tr = smp.simulate_pf(fires, mid, 1, scale=10, hold_mult=8.0,
                         sl_mult=None, trail_mult=1.0, cost=0.0)
    assert len(tr) == 1 and tr[0]["reason"] == "TRAIL"
    assert tr[0]["exit"] == 105.0 and tr[0]["pnl"] == 5.0


def test_arbitrate_blocks_lower_priority_overlap():
    smp = _load_pf()
    hi = {"entry_j": 10, "exit_j": 50, "pnl": 5.0}
    lo_same_dir = {"entry_j": 20, "exit_j": 40, "pnl": 3.0}
    lo_opp_dir = {"entry_j": 20, "exit_j": 40, "pnl": 3.0}
    by_motor = {"HI": [hi], "LO": [dict(lo_same_dir)]}
    rank = {"HI": 0, "LO": 1}
    # plain priority: lower blocked inside higher's trade
    out = smp.arbitrate(by_motor, rank)
    assert [t["motor"] for t in out] == ["HI"]
    # direction-aware: same direction overlap is allowed
    out2 = smp.arbitrate(by_motor, rank, dir_of={"HI": 1, "LO": 1}, opposite_only=True)
    assert len(out2) == 2
    # direction-aware: opposite direction overlap is blocked
    by_motor2 = {"HI": [hi], "LO": [dict(lo_opp_dir)]}
    out3 = smp.arbitrate(by_motor2, rank, dir_of={"HI": 1, "LO": -1}, opposite_only=True)
    assert [t["motor"] for t in out3] == ["HI"]
    # same tier: never blocks
    out4 = smp.arbitrate(by_motor, {"HI": 0, "LO": 0})
    assert len(out4) == 2


def test_pf_tune_finds_trail_on_spike_and_retrace():
    smp = _load_pf()
    block = [100.0, 104.0, 110.0, 100.0] * 20
    mid = block * 2
    fires = [{"j": 4 * i + 80 * k, "rng": 5.0} for k in range(2) for i in range(15)]
    params, fit = smp.pf_tune(fires, mid, 1, scale=10, cost=0.0)
    assert fit["pf"] > 1.0 and fit["net"] > 0
    assert params["hold_mult"] == 2.0  # time exit exactly on the spike beats trail here
