"""Offline unit tests for the v3.0 research engine and its real-tick evaluation."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "forward_test"))

import advanced_risk_engine_v3 as v3  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402


def _snap(*, bid: float = 4000.0, ask: float = 4000.15,
          h1: list[float] | None = None, h4: list[float] | None = None) -> v3.MarketDataSnapshot:
    return v3.MarketDataSnapshot(
        datetime(2026, 11, 15, tzinfo=timezone.utc), bid, ask, 0.0,
        h1 if h1 is not None else [4000.0] * 30,
        h4 if h4 is not None else [4000.0] * 30,
    )


def test_v3_gradient_and_time_decay_target() -> None:
    eng = v3.AdvancedRiskEngineV3()
    assert eng._calculate_ema_gradient([4000.0] * 24) == 0.0
    rising = [4000.0 + 2.0 * i for i in range(30)]
    assert eng._calculate_ema_gradient(rising) > 0.0
    assert eng._calculate_ema_gradient(list(reversed(rising))) < 0.0
    assert eng.get_dynamic_basket_tp_pips(0.0) == 50.0
    assert eng.get_dynamic_basket_tp_pips(4.0) == 50.0
    assert eng.get_dynamic_basket_tp_pips(14.0) == pytest.approx(30.0)
    assert eng.get_dynamic_basket_tp_pips(24.0) == 10.0
    assert eng.get_dynamic_basket_tp_pips(100.0) == 10.0


def test_v3_entry_gatekeeper_rules() -> None:
    eng = v3.AdvancedRiskEngineV3()
    ok, why = eng.evaluate_entry_filters("BUY", _snap())
    assert (ok, why) == (True, "ADMITTED")

    ok, why = eng.evaluate_entry_filters("BUY", _snap(bid=4000.0, ask=4000.30))
    assert not ok and why.startswith("WIDE_SPREAD")

    # Runaway macro bull: normalized gradient = (ema[-1]-ema[-6])/(last*0.001)
    # A +6 USD move per bar over 30 bars gives slope >> 2.5 on both H1 and H4.
    runaway = [4000.0 + 6.0 * i for i in range(30)]
    ok, why = eng.evaluate_entry_filters("SELL", _snap(h1=runaway, h4=runaway))
    assert (ok, why) == (False, "BLOCKED_BY_H4_MACRO_BULL_RUNAWAY")

    # Mild H1 bull (grad_h1 > 0.8) blocks trend-chasing BUY.
    mild = [4000.0 + 1.0 * i for i in range(30)]
    assert eng._calculate_ema_gradient(mild) > 0.8
    ok, why = eng.evaluate_entry_filters("BUY", _snap(h1=mild))
    assert (ok, why) == (False, "BLOCKED_F1_CHASING_H1_BULL")

    # With a BUY leg open, a SELL candidate is blocked (no hedging / new direction).
    eng.open_legs[1] = v3.TradeLeg(1, "BUY", 0.01, 4000.0,
                                   datetime(2026, 11, 15, tzinfo=timezone.utc))
    ok, why = eng.evaluate_entry_filters("SELL", _snap())
    assert (ok, why) == (False, "BLOCKED_HEDGING_OR_NEW_DIR_WHILE_OPEN")
    ok, why = eng.evaluate_entry_filters("BUY", _snap())
    assert (ok, why) == (True, "ADMITTED")


def test_v3_pnl_formula_fix_and_emergency_kill() -> None:
    t0 = datetime(2026, 11, 15, tzinfo=timezone.utc)
    for legacy, expected in ((True, -0.1), (False, -1.0)):
        eng = v3.AdvancedRiskEngineV3(legacy_pnl_formula=legacy)
        eng.open_legs[1] = v3.TradeLeg(1, "BUY", 0.01, 4000.0, t0)
        # BUY ref 3999.0 = -10 pips; 0.01 lot => -$1.00 correct, -$0.10 legacy (10x).
        res = eng.evaluate_basket_exit(_snap(bid=3999.0, ask=3999.15))
        assert res["action"] == "HOLD"
        assert res["floating_usd"] == pytest.approx(expected)
    eng = v3.AdvancedRiskEngineV3(emergency_dd_kill_usd=-5000.0)
    eng.open_legs[1] = v3.TradeLeg(1, "BUY", 1.0, 4000.0, t0)
    res = eng.evaluate_basket_exit(_snap(bid=3950.0, ask=3950.15))
    assert res["action"] == "CLOSE_ALL"
    assert "EMERGENCY_DD_KILL" in res["reason"]


def test_v3_real_tick_evaluation_reconciles_and_lock_untouched() -> None:
    assert fc2.HASH_V2 == "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"
    d = json.loads((ROOT / "forward_test" / "runs_v3_ticks" / "reports_v3_ticks.json").read_text())
    assert d["ticks"]["raw"] == 46_297_334
    assert d["ticks"]["pct_seconds_spread_le_2_5"] < 1.0
    assert len(d["results"]) == 9
    for key, r in d["results"].items():
        assert r["admitted"] <= r["candidates"]
        assert sum(r["gate_reasons"].values()) == r["candidates"]
        assert sum(r["close_reasons"].values()) == r["n_baskets"]
        assert r["n_baskets"] > 0 if key.endswith("V3_NO_SPREAD_CAP") else True
        assert r["pf_legs"] > 0 and r["maxdd_closed"] >= 0
