"""Regression checks for the causal 7-month H4 entry-filter research harness."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "forward_test"))

import backtest_6m_ticks as b6  # noqa: E402

from scripts.v2_entry_filter_7m import h4_bars, make_filters, per_second_h4  # noqa: E402


def test_h4_bars_are_strictly_closed():
    ts = np.arange(0, 20 * 14400, dtype=np.int64)
    mid = 3000.0 + 0.001 * ts
    bars = h4_bars(ts, mid)
    assert bars["bar_close"][0] == 14400
    assert np.all(np.diff(bars["bar_close"]) == 14400)
    h4_diff, h4_atr = per_second_h4(ts, bars)
    # Both series are exposed only after 20 closed H4 bars (causal warm-up)
    assert np.all(np.isnan(h4_diff[: 20 * 14400]))
    assert np.all(np.isfinite(h4_diff[20 * 14400 :]))
    assert np.all(np.isnan(h4_atr[: 20 * 14400]))
    assert np.all(np.isfinite(h4_atr[20 * 14400 :]))


def test_primary_filter_rejects_warmup_and_with_h4():
    diff = np.array([np.nan, 2.0, -2.0, -0.5])
    atr = np.full(4, 30.0)
    gap = np.array([np.nan, 0.1, -0.1, -0.1])
    f = make_filters(diff, atr, gap)["H4_COUNTER_1USD"]
    assert f is not None
    assert f("BUY", 0) is False   # warm-up
    assert f("BUY", 1) is False   # BUY WITH H4 (diff > 0)
    assert f("BUY", 2) is True    # BUY counter-H4 by $2
    assert f("BUY", 3) is False   # within ±$1 FLAT band
    assert f("SELL", 1) is True   # SELL counter-H4 by $2


def test_entry_filter_is_external_and_blocks_all_candidates():
    n = 300
    ts = np.arange(n, dtype=np.int64) * 60 + 1780000000
    px = 3000.0 + 0.01 * np.arange(n)
    bid, ask = px - 0.3, px + 0.3
    trend = np.full(n, "BEAR", dtype=object)
    cands = np.array([[int(ts[100]), "BUY", float(ask[100]), 0.01]], dtype=object)
    baseline = b6.run_tick_engine(ts, bid, ask, trend, cands, "A", mode="AUTONOMOUS_GS")
    blocked = b6.run_tick_engine(ts, bid, ask, trend, cands, "A", mode="AUTONOMOUS_GS",
                                 entry_filter=lambda _side, _i: False)
    assert baseline["report"]["n_legs"] == 1
    assert blocked["report"]["n_legs"] == 0
    assert blocked["report"]["n_filter_blocked"] == 1
    assert blocked["report"]["config_hash"] == baseline["report"]["config_hash"]
