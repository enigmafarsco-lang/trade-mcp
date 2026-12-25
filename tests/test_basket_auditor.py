"""Offline tests for the diagnostic Basket Auditor."""

from __future__ import annotations

from pathlib import Path

import amir_stop_loss_auditor as audit
import basket_auditor as ba
import numpy as np
import pandas as pd
import pytest

DATA_DIR = Path(__file__).resolve().parent.parent


def _tiny_trades() -> tuple[pd.DataFrame, pd.DataFrame]:
    t0 = pd.Timestamp("2026-09-11 09:00:00", tz="UTC")
    trades = pd.DataFrame({
        "ticket": [1, 2, 3, 4],
        "type": ["BUY", "BUY", "SELL", "BUY"],
        "lot": [0.1, 0.1, 0.1, 0.1],
        "open_time": [t0, t0 + pd.Timedelta(minutes=2), t0 + pd.Timedelta(minutes=6), t0 + pd.Timedelta(minutes=20)],
        "close_time": [t0 + pd.Timedelta(minutes=10), t0 + pd.Timedelta(minutes=10, seconds=3),
                       t0 + pd.Timedelta(minutes=10, seconds=4), t0 + pd.Timedelta(minutes=30)],
        "open_price": [2000.0, 2000.5, 2002.0, 2000.0],
        "pnl": [10.0, 8.0, 3.0, -5.0],
    })
    ts = np.arange(int(t0.timestamp()), int((t0 + pd.Timedelta(minutes=31)).timestamp()), 60, dtype=np.int64)
    candles = pd.DataFrame({"time": ts, "open": 2000.0, "high": 2002.0, "low": 1999.0, "close": 2001.0})
    return trades, candles


def test_basket_chaining_and_signed_lot():
    trades, candles = _tiny_trades()
    auditor = ba.BasketAuditor(trades, candles, gap_sec=5)
    baskets, _ = auditor.build_baskets()
    assert len(baskets) == 2
    assert baskets.loc[0, "n"] == 3
    assert baskets.loc[0, "direction_purity"] == pytest.approx(0.667, abs=1e-3)
    assert baskets.loc[0, "realized_pnl"] == pytest.approx(21.0)
    assert baskets.loc[1, "n"] == 1
    assert baskets.loc[1, "realized_pnl"] == pytest.approx(-5.0)
    # At 2001.0 with 0.1 lot: BUY 2000.0 +$10, BUY 2000.5 +$5, SELL 2002.0 +$10 => +$25
    assert auditor._pnl_at(auditor._leg_arrays(trades.iloc[:3]), 2001.0)[0] == pytest.approx(25.0)


def test_real_baskets_are_single_direction_and_profitable():
    trades, _ = audit.load_real_data(DATA_DIR)
    m1 = audit.load_m1_charts(DATA_DIR)
    s = ba.BasketAuditor(trades, m1).report()
    assert s["n_trades"] == 3156
    assert s["n_baskets"] == 1235
    assert s["direction_purity"]["pct_purity_1_0"] == 100.0
    assert s["share_trades_in_multi_leg_baskets_pct"] == pytest.approx(79.9, abs=0.1)
    assert s["realized_pnl"]["win_pct"] == pytest.approx(98.1, abs=0.1)
    assert s["realized_pnl"]["total"] == pytest.approx(55686.56, abs=0.5)
    assert s["max_basket_size"] == 24


def test_close_moments_are_profit_taking_not_loss_stops():
    """The user's stop criterion: strong separation exists, in the OPPOSITE direction to V3."""
    trades, _ = audit.load_real_data(DATA_DIR)
    m1 = audit.load_m1_charts(DATA_DIR)
    s = ba.BasketAuditor(trades, m1).report()
    sep = s["separability"]["features"]
    assert sep["float_pnl_usd"]["auc"] > 0.90
    assert sep["float_pnl_usd"]["close_median"] > 0
    assert sep["float_pnl_usd"]["control_median"] < 0
    assert sep["price_vs_open_wavg_pips"]["auc"] > 0.95
    assert sep["price_vs_open_wavg_pips"]["close_median"] > 40
    assert s["pre_close_lags"]["pre_close_m60"]["float_pnl_median"] < 0
    assert s["pre_close_lags"]["pre_close_m5"]["float_pnl_median"] > s["pre_close_lags"]["pre_close_m15"]["float_pnl_median"]
