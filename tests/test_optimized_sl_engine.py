"""Tests for the pure causal 3-layer OptimizedSLEngine."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import optimized_sl_engine as eng  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def m15_frame(start: datetime, n: int, low: float, high: float, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "time": start + timedelta(minutes=15 * i),
                "open": 100.0,
                "high": high,
                "low": low,
                "close": close,
            }
            for i in range(n)
        ]
    )


def test_causal_mode_excludes_forming_bar():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    df = m15_frame(start, 10, low=99.0, high=101.0, close=100.0)
    # Forming bar (starts 02:15, closes 02:30) has a future spike down to 80.0
    df.loc[len(df)] = {
        "time": start + timedelta(minutes=15 * 10),
        "open": 100.0, "high": 101.0, "low": 80.0, "close": 100.0,
    }
    entry = start + timedelta(minutes=15 * 10 + 5)  # 02:20, inside forming bar
    causal = eng.OptimizedSLEngine(max_risk_pips=1000, causal=True)
    leaky = eng.OptimizedSLEngine(max_risk_pips=1000, causal=False)
    a = causal.calculate_entry_sl(df, entry, 100.0, "BUY", spread_pips=1.5)
    b = leaky.calculate_entry_sl(df, entry, 100.0, "BUY", spread_pips=1.5)
    assert a["sl_price"] == pytest.approx(99.0 - 0.15, abs=1e-6)
    assert b["sl_price"] == pytest.approx(80.0 - 0.15, abs=1e-6)
    assert a["model"] == eng.MODEL_FRACTAL


def test_spread_offset_cap_and_fallback():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    df = m15_frame(start, 10, low=99.0, high=101.0, close=100.0)
    entry = start + timedelta(minutes=15 * 10)  # all 10 bars closed
    e = eng.OptimizedSLEngine(max_risk_pips=65.0)
    buy = e.calculate_entry_sl(df, entry, 100.0, "BUY", spread_pips=1.5)
    sell = e.calculate_entry_sl(df, entry, 100.0, "SELL", spread_pips=1.5)
    assert buy["sl_price"] == pytest.approx(98.85)
    assert sell["sl_price"] == pytest.approx(101.15)
    assert buy["model"] == eng.MODEL_FRACTAL
    # Tight cap clamps to 65 pips = $6.50 for XAUUSD
    tight = eng.OptimizedSLEngine(max_risk_pips=5.0)
    capped = tight.calculate_entry_sl(df, entry, 100.0, "BUY", spread_pips=1.5)
    assert capped["model"] == eng.MODEL_CAPPED
    assert capped["sl_price"] == pytest.approx(99.5)
    assert capped["capped"] is True
    # Insufficient history -> emergency fallback 40 pips
    short = eng.OptimizedSLEngine(max_risk_pips=65.0)
    fb = short.calculate_entry_sl(df.head(3), start + timedelta(minutes=45), 100.0, "BUY")
    assert fb["model"] == eng.MODEL_FALLBACK
    assert fb["sl_price"] == pytest.approx(96.0)


def test_atr_cap_ratio_and_fractal_mode():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    # 4-bar wick cycle creates valid 2-arm fractal lows/highs at i % 4 == 0
    lows = [99.0, 99.6, 99.4, 99.8]
    highs = [101.0, 100.4, 100.6, 100.2]
    df = pd.DataFrame(
        [
            {
                "time": start + timedelta(minutes=15 * i),
                "open": 100.0,
                "high": highs[i % 4],
                "low": lows[i % 4],
                "close": 100.0,
            }
            for i in range(12)
        ]
    )
    entry = start + timedelta(minutes=15 * 12)
    e = eng.OptimizedSLEngine(max_risk_pips=200.0, atr_cap_ratio=0.5, pivot_mode="fractal")
    # ATR14 = 2.0 USD = 20 pips -> 0.5*ATR = 10 pips cap
    out = e.calculate_entry_sl(df, entry, 100.0, "BUY", atr14=2.0)
    assert out["model"] == eng.MODEL_CAPPED
    assert out["sl_distance_pips"] == pytest.approx(10.0)


def test_time_decay_exit():
    e = eng.OptimizedSLEngine(time_limit_minutes=45, min_profit_pips=10.0)
    t0 = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    assert e.evaluate_time_decay_exit(t0, t0 + timedelta(minutes=44), 0.0) is False
    assert e.evaluate_time_decay_exit(t0, t0 + timedelta(minutes=45), 9.9) is True
    assert e.evaluate_time_decay_exit(t0, t0 + timedelta(minutes=45), 10.0) is False
    assert e.evaluate_time_decay_exit(t0, t0 + timedelta(minutes=120), 25.0) is False


def test_calibrate_max_risk_from_real_audit():
    p95 = eng.OptimizedSLEngine.calibrate_max_risk(REPO / "results" / "amir_stop_audit.csv", 95)
    assert p95 == pytest.approx(168.0, abs=0.5)


def test_backtest_causality_and_cap_sensitivity():
    e_causal = eng.OptimizedSLEngine(max_risk_pips=100000, time_limit_minutes=45, causal=True)
    e_leaky = eng.OptimizedSLEngine(max_risk_pips=100000, time_limit_minutes=45, causal=False)
    _, s_c = eng.backtest_engine(e_causal, max_trades=300)
    _, s_l = eng.backtest_engine(e_leaky, max_trades=300)
    assert s_c["profit_factor"] > s_l["profit_factor"]
    e_tight = eng.OptimizedSLEngine(max_risk_pips=65.0, time_limit_minutes=45, causal=True)
    _, s_t = eng.backtest_engine(e_tight, max_trades=300)
    assert s_t["capped_pct"] > s_c["capped_pct"]
    assert s_t["sl_hit_pct"] > s_c["sl_hit_pct"]


def _fractal_m15_frame(start: datetime, n: int = 12) -> pd.DataFrame:
    """4-bar wick cycle producing strict 2-arm Williams fractals at i % 4 == 0."""
    lows = [99.0, 99.6, 99.4, 99.8]
    highs = [101.0, 100.4, 100.6, 100.2]
    return pd.DataFrame(
        [
            {
                "time": start + timedelta(minutes=15 * i),
                "open": 100.0,
                "high": highs[i % 4],
                "low": lows[i % 4],
                "close": 100.0,
            }
            for i in range(n)
        ]
    )


def test_v21_confirmed_close_lag_exact():
    """confirmed_close = center_start + 45min; not available 1 min earlier."""
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    df = _fractal_m15_frame(start, 12)
    e = eng.OptimizedSLEngineV21(soft_cap_pips=1e6, hard_cap_pips=1e6)
    # First strict 2-arm fractal low (99.0) is centred on bar 4 (01:00),
    # confirmed only after bars 5 and 6 close: confirmed_close = 01:45.
    confirmed = start + timedelta(minutes=4 * 15 + 45)
    just_before = e.calculate_entry_sl_v2(df, confirmed - timedelta(minutes=1), 100.0, "BUY")
    just_after = e.calculate_entry_sl_v2(df, confirmed, 100.0, "BUY")
    assert just_before is None  # no confirmed fractal yet -> No-Trade
    assert just_after is not None
    assert just_after["pivot_price"] == pytest.approx(99.0)
    assert just_after["sl_price"] == pytest.approx(99.0 - 0.15, abs=1e-6)
    assert just_after["confirmed_close_ts"] == int(confirmed.timestamp())


def test_v21_correct_side_only_and_no_trade():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    df = _fractal_m15_frame(start, 12)
    e = eng.OptimizedSLEngineV21(soft_cap_pips=1e6, hard_cap_pips=1e6, spread_pips=1.5)
    t_confirm = start + timedelta(minutes=105)
    # BUY below the last confirmed fractal low (99.0) -> no valid support below -> No-Trade
    assert e.calculate_entry_sl_v2(df, t_confirm, 98.0, "BUY") is None
    # SELL above the last confirmed fractal high (101.0) -> no valid resistance above
    assert e.calculate_entry_sl_v2(df, t_confirm, 102.0, "SELL") is None
    # BUY above 99.0 uses support 99.0 - spread
    buy = e.calculate_entry_sl_v2(df, t_confirm, 100.0, "BUY")
    assert buy["sl_price"] == pytest.approx(98.85)
    assert (buy["sl_price"] - 100.0) < 0
    # SELL below 101.0 uses resistance 101.0 + spread
    sell = e.calculate_entry_sl_v2(df, t_confirm, 100.0, "SELL")
    assert sell["sl_price"] == pytest.approx(101.15)
    assert (sell["sl_price"] - 100.0) > 0


def test_v21_dual_cap_hard_and_soft():
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    df = _fractal_m15_frame(start, 12)
    t_confirm = start + timedelta(minutes=105)
    # Distance 100 - 98.85 = 11.5 pips
    soft = eng.OptimizedSLEngineV21(soft_cap_pips=10.0, hard_cap_pips=300.0)
    r_soft = soft.calculate_entry_sl_v2(df, t_confirm, 100.0, "BUY")
    assert r_soft["model"] == eng.MODEL_V2_SOFT
    assert r_soft["sl_distance_pips"] == pytest.approx(10.0)
    # ATR14 = 2.0 USD = 20 pips -> 4*ATR = 80 pips hard ceiling; soft 170 disabled
    hard = eng.OptimizedSLEngineV21(soft_cap_pips=None, hard_cap_pips=300.0, hard_atr_multiple=4.0)
    # Use a far entry so raw distance > 80 pips
    r_hard = hard.calculate_entry_sl_v2(df, t_confirm, 110.0, "BUY", atr14=2.0)
    assert r_hard["model"] == eng.MODEL_V2_HARD
    assert r_hard["sl_distance_pips"] == pytest.approx(80.0)


def test_v21_backtest_metrics_and_honest_outcome():
    e = eng.OptimizedSLEngineV21()
    out, s = eng.backtest_engine_v21(e)
    assert s["n_taken"] + s["no_trade_n"] == s["n_total"] == 3156
    assert s["win_rate_pct"] + s["engine_loss_rate_pct"] == pytest.approx(100.0, abs=0.2)
    assert s["level_touch_rate_pct"] != s["engine_sl_exit_pct"]
    assert set(s["monthly"]) == {"2026.09", "2026.10", "2026.11", "2026.12"}
    # Honest documented outcome: correct-side confirmed fractal has no edge on Amir's entries
    assert s["profit_factor"] < 1.5
    assert out["confirmed_close_ts"].notna().any()
