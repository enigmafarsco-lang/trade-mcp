"""Offline tests for the user-supplied AmirOptimizedRiskEngine and its M1 harness."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import amir_optimized_engine_backtest as hb
import pytest
from amir_optimized_risk_engine import AmirOptimizedRiskEngine, Position

DATA_DIR = Path(__file__).resolve().parent.parent


def test_supplied_demo_three_leg_sell_basket_tp():
    """Verbatim class reproduces the supplied __main__ example."""
    e = AmirOptimizedRiskEngine(pip_size=0.01, basket_tp_pips=30.0, max_tail_risk_pips=280.0)
    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    for ticket, px, vol in ((101, 2000.0, 1.0), (102, 2010.0, 1.0), (103, 2020.0, 1.5)):
        e.positions[ticket] = Position(ticket, "XAUUSD", "SELL", vol, px, now)
    e.update_market_price(2008.00, 2008.30)
    d = e.evaluate_basket_exits()
    assert d["action"] == "CLOSE_BASKET"
    assert set(d["tickets"]) == {101, 102, 103}
    assert "BASKET_TP_REACHED" in d["reasons"][0]


def test_tail_sl_and_dd_cap_dead_parameter():
    e = AmirOptimizedRiskEngine(pip_size=0.01, basket_tp_pips=1e9, max_tail_risk_pips=10.0)
    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    e.positions[1] = Position(1, "XAUUSD", "BUY", 0.1, 2000.0, now)
    e.update_market_price(1999.5, 1999.6)  # -5 USD = -500 engine pips MAE
    assert e.evaluate_basket_exits()["action"] == "CLOSE_BASKET"
    assert "EMERGENCY_TAIL_SL" in e.evaluate_basket_exits()["reasons"][0]
    # Declared $7,500 basket DD cap is unused unless explicitly enabled
    e2 = AmirOptimizedRiskEngine(pip_size=0.01, basket_tp_pips=1e9, max_tail_risk_pips=1e9,
                                 max_basket_drawdown_usd=1.0)
    e2.positions[1] = Position(1, "XAUUSD", "BUY", 10.0, 2000.0, now)
    e2.update_market_price(1990.0, 1990.1)
    assert e2.evaluate_basket_exits()["action"] == "HOLD"
    e2.enforce_basket_dd_cap = True
    assert e2.evaluate_basket_exits()["action"] == "CLOSE_BASKET"


def test_f1_entry_gates_differ():
    e = AmirOptimizedRiskEngine()
    # Their gate rejects ONLY aligned + solo
    assert e.evaluate_f1_entry_filter("BUY", "BULLISH", 0) is False
    assert e.evaluate_f1_entry_filter("BUY", "BULLISH", 1) is True
    assert e.evaluate_f1_entry_filter("SELL", "BULLISH", 0) is True
    # Validated F1 (intersection) also requires crowded >= 1
    _, _, ctx = hb.load_datasets(DATA_DIR)
    a = ctx["amir"]
    assert int(((~a["aligned"]) & (a["same_dir"] >= 1)).sum()) == 1564
    assert int((a["aligned"] & (a["same_dir"] == 0)).sum()) > 0


@pytest.fixture(scope="module")
def ctx():
    return hb.load_datasets(DATA_DIR)[2]


def test_baselines_reproduced_on_both_datasets(ctx):
    _, s_a = hb.backtest(ctx, "amir", hb.CONFIGS["baseline_no_engine"])
    assert s_a["n"] == 3156
    assert s_a["net_usd"] == pytest.approx(53066.16, abs=0.5)
    assert s_a["pf"] == pytest.approx(1.91, abs=0.01)
    _, s_o = hb.backtest(ctx, "optimized", hb.CONFIGS["baseline_no_engine"])
    assert s_o["n"] == 1329
    assert s_o["net_usd"] == pytest.approx(45245.99, abs=0.5)
    assert s_o["pf"] == pytest.approx(3.99, abs=0.01)


def test_engine_verdict_differs_between_datasets(ctx):
    """Tail SL hurts both; basket TP helps Amir's book but hurts the GS-confirmed book."""
    literal = hb.CONFIGS["literal_001_tp25_tail280"]
    tp_only = hb.CONFIGS["calibrated_01_tp50_no_tail"]
    _, a_lit = hb.backtest(ctx, "amir", literal)
    _, a_tp = hb.backtest(ctx, "amir", tp_only)
    _, o_lit = hb.backtest(ctx, "optimized", literal)
    _, o_tp = hb.backtest(ctx, "optimized", tp_only)
    assert a_lit["net_usd"] < 53066.16
    assert o_lit["net_usd"] < 45245.99
    assert a_tp["net_usd"] > 53066.16 and a_tp["pf"] > 1.91
    assert o_tp["net_usd"] < 45245.99 and o_tp["pf"] < 3.99
    assert a_lit["basket_dd_cap_exits"] == o_lit["basket_dd_cap_exits"] == 0
