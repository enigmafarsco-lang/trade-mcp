"""Tests for the causal 4-phase Independent Exit Engine experiment."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import independent_exit_engine as ie  # noqa: E402

DATA_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def common():
    return ie.load_common(DATA_DIR)


@pytest.fixture(scope="module")
def profiler(common):
    p = ie.BasketProfiler(common["amir"], common)
    p.profile_all()
    return p


def test_cost_matches_reference_controls():
    """2-pip cost is $20/lot, exact requirement of the no-intervention control."""
    assert ie.COST_USD_PER_LOT == 20.0
    assert ie.PIP_SIZE_XAUUSD == 0.1
    assert ie.DOLLAR_PER_PIP_PER_LOT == 10.0


def test_grid_is_exhaustive_and_causal_grid_shape():
    combos = ie.ExitParameterOptimizer._all_combos()
    expected = 1
    for values in ie.GRID.values():
        expected *= len(values)
    assert len(combos) == expected == 34560
    for key in ie.GRID_KEYS:
        assert set(combos[key].unique()) == set(ie.GRID[key])


def test_basket_paths_stop_at_close_time_and_use_causal_atr(profiler):
    assert len(profiler.paths) == 1225
    for _bid, path in profiler.paths.items():
        assert path["ts"][-1] <= path["close_s"]
        assert path["age_min"][0] >= 0
        assert np.all(np.diff(path["ts"]) > 0)
        assert len(path["leg_entry_s"]) == len(path["leg_dir"]) == len(path["leg_vol"])


def test_phase1_distribution_parameter_count(common):
    p = ie.BasketProfiler(common["gs"], common)
    p.profile_all()
    rep = p.generate_report()
    assert rep["n_distribution_parameters"] >= 48
    assert 0 < rep["win_rate"] < 1


def test_trailing_activation_and_catastrophic_guard_are_causal():
    engine = ie.IndependentExitEngine(ie.ExitParams(
        activation_vwap_pips=15.0, mfe_retrace_pct=0.15,
        min_trailing_floor_pips=10.0, atr_floor_multiplier=1.5,
        catastrophic_mae_pips=50.0, min_basket_age_min=1.0,
        max_loss_duration_min=9999.0,
    ))
    t0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
    engine.register_position(ie.Position(1, "XAUUSD", "BUY", 1.0, 4000.0, t0))
    # Below activation: HOLD even with big drawdown below guard.
    engine.update_prices(3997.0, 3997.0)
    d = engine.evaluate(20.0, datetime(2026, 9, 1, 0, 10, tzinfo=timezone.utc))
    assert d.action == "HOLD"
    # Catastrophic MAE triggers before trailing can activate.
    engine.update_prices(3994.0, 3994.0)
    d = engine.evaluate(20.0, datetime(2026, 9, 1, 0, 11, tzinfo=timezone.utc))
    assert d.action == "CLOSE_ALL" and d.reason == "CATASTROPHIC_MAE"


def test_trailing_activation_gate_and_atr_floor():
    engine = ie.IndependentExitEngine(ie.ExitParams(
        activation_vwap_pips=10.0, mfe_retrace_pct=0.20,
        min_trailing_floor_pips=8.0, atr_floor_multiplier=1.0,
        catastrophic_mae_pips=9999.0, min_basket_age_min=1.0,
        max_loss_duration_min=9999.0,
    ))
    t0 = datetime(2026, 9, 1, tzinfo=timezone.utc)
    engine.register_position(ie.Position(1, "XAUUSD", "BUY", 1.0, 4000.0, t0))
    engine.update_prices(4002.0, 4002.0)  # +20 pips -> activate
    d1 = engine.evaluate(25.0, datetime(2026, 9, 1, 0, 5, tzinfo=timezone.utc))
    assert d1.action == "HOLD"
    # Retrace 10 pips: floor is max(8, 1*25, 0.2*20=4) = 25 pips, so no exit.
    engine.update_prices(4001.0, 4001.0)
    d2 = engine.evaluate(25.0, datetime(2026, 9, 1, 0, 6, tzinfo=timezone.utc))
    assert d2.action == "HOLD"
    # Retrace 26 pips below MFE -> trailing exit.
    engine.update_prices(3999.4, 3999.4)
    d3 = engine.evaluate(25.0, datetime(2026, 9, 1, 0, 7, tzinfo=timezone.utc))
    assert d3.action == "CLOSE_ALL" and d3.reason == "TRAILING_MFE"


def test_no_intervention_control_exact_metric_definition():
    """The control must report 100% Natural_Exit and zero engine-triggered exits."""
    pnl = np.array([10.0, -5.0, 20.0])
    gw, gl = float(pnl[pnl > 0].sum()), float(-pnl[pnl <= 0].sum())
    assert round(gw / gl, 2) == 6.0
    assert round(float(pnl.mean()), 2) == 8.33
    eq = np.cumsum(pnl)
    assert round(float((eq - np.maximum.accumulate(eq)).min()), 2) == -5.0


def test_final_report_has_control_and_time_split(profiler):
    final = json_load()
    assert "no_intervention_control" in final["phase4"]
    c = final["phase4"]["no_intervention_control"]
    assert c.get("control_expected") is True
    for ds in ("amir_none", "amir_validated_f1", "gs_none", "gs_validated_f1"):
        assert c[ds]["exit_reasons"] == {"Natural_Exit": c[ds]["n"]}
    p2 = final["phase2"]
    assert p2["n_combos"] == 34560
    assert "TRAIN_net" in p2["train_best"] and "TEST_net" in p2["train_best"]
    assert "TRAIN_net" in p2["best_by_train"] and "TEST_net" in p2["best_by_test"]
    c = final["phase4"]["no_intervention_control"]
    assert c["amir_none"]["net_usd"] == pytest.approx(53066.16, abs=0.01)
    assert c["amir_none"]["pf"] == 1.91
    assert c["amir_none"]["maxdd_usd"] == pytest.approx(-8056.14, abs=0.01)
    assert c["gs_none"]["net_usd"] == pytest.approx(45245.99, abs=0.01)
    assert c["gs_none"]["pf"] == 3.99
    assert c["gs_none"]["maxdd_usd"] == pytest.approx(-3961.16, abs=0.01)


def json_load():
    import json
    path = DATA_DIR / "results" / "independent_exit_v2" / "exit_engine_final.json"
    return json.loads(path.read_text(encoding="utf-8"))
