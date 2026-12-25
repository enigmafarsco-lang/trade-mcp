"""Shape motor trading: direction mapping, simulator exits, tuning, stats."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_trading():
    spec = importlib.util.spec_from_file_location(
        "shape_motor_trading_test", ROOT / "scripts" / "shape_motor_trading.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_motor_direction_mapping():
    smt = _load_trading()
    assert smt.motor_direction("RANGE", "BREAK_UP") == 1
    assert smt.motor_direction("RANGE", "BREAK_DOWN") == -1
    assert smt.motor_direction("UP_TREND+UP_JUMP", "CONT") == 1
    assert smt.motor_direction("DOWN_TREND+DOWN_JUMP", "CONT") == -1
    assert smt.motor_direction("UP_TREND+UP_JUMP", "FAIL") == -1
    assert smt.motor_direction("DOWN_TREND+DOWN_JUMP", "FAIL") == 1
    assert smt.motor_direction("SINE", "PERSIST") is None


def test_simulate_time_tp_sl_and_one_position():
    smt = _load_trading()
    mid = [100.0, 101.0, 102.0, 103.0, 99.0, 100.0, 100.0, 100.0]
    fires = [{"j": 0, "rng": 2.0}, {"j": 1, "rng": 2.0}]  # second overlaps first
    tr = smt.simulate(fires, mid, 1, hold_mult=4.0, tp_mult=None,
                      sl_mult=None, scale=10, cost=0.30)
    assert len(tr) == 1 and tr[0]["reason"] == "TIME"
    assert abs(tr[0]["pnl"] - ((99.0 - 100.0) - 0.30)) < 1e-9
    # take-profit at entry + 1.0 * rng = 102 hit at sample 2
    tr = smt.simulate(fires[:1], mid, 1, hold_mult=4.0, tp_mult=1.0,
                      sl_mult=None, scale=10, cost=0.0)
    assert tr[0]["reason"] == "TP" and tr[0]["exit"] == 102.0
    # stop-loss at entry - 0.5 * rng = 99 hit at sample 4
    tr = smt.simulate(fires[:1], mid, 1, hold_mult=8.0, tp_mult=5.0,
                      sl_mult=0.5, scale=10, cost=0.0)
    assert tr[0]["reason"] == "SL" and tr[0]["exit"] == 99.0


def test_stats_of_pf_and_drawdown():
    smt = _load_trading()
    trades = [{"pnl": 10.0}, {"pnl": -5.0}, {"pnl": 20.0}, {"pnl": -30.0}]
    st = smt.stats_of(trades)
    assert st["n"] == 4 and st["win_pct"] == 50.0
    assert abs(st["pf"] - 30.0 / 35.0) < 1e-3
    assert st["net"] == -5.0
    assert st["drawdown"] == 30.0  # peak +25 -> trough -5 after final -30


def test_tune_motor_prefers_profitable_exit():
    smt = _load_trading()
    # price spikes two samples after entry then retraces to entry: a
    # take-profit at 1x rng banks the spike; a 1x time exit nets ~0.
    block = [100.0, 100.0, 105.0, 100.0] * 20
    mid = block * 4
    fires = [{"j": 4 * i + 80 * k, "rng": 5.0} for k in range(4) for i in range(20)]
    params, fit_stats = smt.tune_motor(fires, mid, 1, scale=10, cost=0.0)
    assert fit_stats["net"] > 0
    assert params["hold_mult"] == 2.0  # exits exactly on the spike sample
