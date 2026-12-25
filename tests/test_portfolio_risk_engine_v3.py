"""Offline unit tests for the V3 Portfolio Risk Engine (no hard SL)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import portfolio_risk_engine_v3 as v3
import pytest

DATA_DIR = Path(__file__).resolve().parent.parent


def _pos(direction: str = "BUY", entry: float = 2000.0, lot: float = 1.0,
         minutes_ago: int = 60, ticket: int = 1) -> v3.Position:
    now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    return v3.Position(
        ticket=ticket, symbol="XAUUSD", direction=direction,
        entry_time=now - timedelta(minutes=minutes_ago),
        entry_price=entry, lot_size=lot,
    )


def test_pip_value_and_cost_model():
    e = v3.PortfolioRiskEngineV3(v3.V3Config())
    p = _pos(entry=2000.0)
    # +10.0 USD price move = +100 pips; 2.0 pip round-trip cost -> 98 net pips = $980/lot
    assert e.calculate_position_pnl(p, 2010.0) == pytest.approx(98.0)
    assert e.position_pnl_usd(p, 2010.0) == pytest.approx(980.0)
    assert v3.XAUUSD_PIP_VALUE_PER_LOT == 10.0


def test_conditional_time_stop_only_closes_aged_deep_losers():
    e = v3.PortfolioRiskEngineV3(v3.V3Config(time_stop_minutes=45, time_stop_loss_threshold_pips=40))
    p = _pos(minutes_ago=50)
    now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    assert e.check_conditional_time_stop(p, now, 1996.3) is False   # -37 pips raw, -39 net
    assert e.check_conditional_time_stop(p, now, 1996.0) is True    # -40 pips raw, -42 net
    assert e.check_conditional_time_stop(p, now, 2005.0) is False   # winner never closed
    young = _pos(minutes_ago=10)
    assert e.check_conditional_time_stop(young, now, 1990.0) is False


def test_portfolio_drawdown_cap_and_concurrent_cap():
    e = v3.PortfolioRiskEngineV3(v3.V3Config(max_portfolio_loss_usd=3000, max_concurrent_positions=2))
    e.open_positions = [_pos(entry=2000.0, lot=1.0)]
    assert e.can_open_new_position() is True
    e.open_positions.append(_pos(entry=2000.0, lot=1.0))
    assert e.can_open_new_position() is False
    # At 1979.8 each loses -204 net pips = -$2,040; basket -$4,080 < -$3,000
    assert e.check_portfolio_drawdown_cap({"XAUUSD": 1979.8}) is True
    assert e.check_portfolio_drawdown_cap({"XAUUSD": 1999.0}) is False


def test_evaluate_all_positions_reports_individual_and_basket():
    e = v3.PortfolioRiskEngineV3(v3.V3Config(time_stop_minutes=45, time_stop_loss_threshold_pips=40,
                                             max_portfolio_loss_usd=3000))
    e.open_positions = [_pos(entry=2000.0, lot=1.0, minutes_ago=60),
                        _pos(ticket=2, entry=2000.0, lot=1.0, minutes_ago=60)]
    now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
    acts = e.evaluate_all_positions(now, {"XAUUSD": 1995.0})
    assert acts["close_individual"] == [1, 2]
    assert acts["close_all"] is False
    assert acts["portfolio_pnl_usd"] == pytest.approx(-1040.0)
    deep = e.evaluate_all_positions(now, {"XAUUSD": 1979.8})
    assert deep["close_all"] is True
    assert deep["portfolio_pnl_usd"] == pytest.approx(-4080.0)


def test_replay_no_intervention_matches_amir_no_sl_baseline():
    _, s = v3.backtest_v3(v3.V3Config(999999, 999999, 1e9, 999), data_dir=DATA_DIR)
    assert s["n_total"] == s["n_taken"] == 3156
    assert s["n_skipped"] == s["time_stops"] == s["basket_flattens"] == 0
    assert s["net_usd"] == pytest.approx(53066.16, abs=0.5)
    assert s["profit_factor"] == pytest.approx(1.91, abs=0.01)
    assert s["win_rate_pct"] == pytest.approx(68.9, abs=0.1)
    assert s["max_drawdown_usd"] == pytest.approx(-7108.0, abs=0.5)
    assert set(s["monthly"]) == {"2026.09", "2026.10", "2026.11", "2026.12"}


def test_replay_v3_is_causal_and_honest():
    out, s = v3.backtest_v3(v3.V3Config(45, 40, 3000, 10), data_dir=DATA_DIR)
    assert s["n_total"] == 3156
    assert s["n_taken"] + s["n_skipped"] == 3156
    assert s["exit_reasons"]["Amir_Exit"] > 0
    assert s["time_stops"] > 0
    assert set(out["reason"]) <= {"Amir_Exit", "Time_Stop", "Basket_DD", "Skipped"}
    # Honest V3 outcome documented in docs/PORTFOLIO-RISK-ENGINE-V3-FA.md
    assert s["profit_factor"] < 1.91


def test_matrix_is_54_combinations(monkeypatch):
    calls = []

    def fake(cfg, data_dir=None):
        calls.append(cfg)
        return None, {
            "n_taken": 0, "n_skipped": 0, "time_stops": 0, "basket_flattens": 0,
            "net_usd": 0.0, "profit_factor": 1.0, "win_rate_pct": 0.0,
            "max_drawdown_usd": 0.0, "monthly": {},
        }

    monkeypatch.setattr(v3, "backtest_v3", fake)
    df = v3.run_matrix()
    assert len(df) == 54
    assert len(calls) == 54
    assert set(df["T_min"]) == {30, 45, 60}
    assert set(df["X_pips"]) == {20.0, 40.0, 60.0}
    assert set(df["Cap_USD"]) == {2000.0, 3000.0, 5000.0}
    assert set(df["MaxConc"]) == {8, 12}
