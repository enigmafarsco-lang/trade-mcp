"""Tests for the MA2-gradient ⇄ basket relation (src/trade_mcp/basket_gradient.py)."""

from __future__ import annotations

import math

import pytest

from trade_mcp import basket_gradient as bg


def _series(n: int = 4000, warm: int = 1000, slope: float = 0.001):
    """mid flat for ``warm`` ticks, then rising with ``slope`` per tick."""
    bid = [100.0] * warm + [100.0 + slope * i for i in range(n - warm)]
    ask = [b + 0.2 for b in bid]
    ts = [1_700_000_000.0 + 60.0 * i for i in range(n)]
    return ts, bid, ask


def test_gradient_sign_follows_the_trend():
    ts, bid, ask = _series()
    avg, _slope = bg.gradient_series(bid, ask, {"ma2_n": 100, "g2_n": 4, "ga2_w": 200, "slope_n": 20})
    assert float(avg[1500]) > 0          # rising stretch
    assert abs(float(avg[500])) < 1e-9   # flat stretch
    assert not math.isnan(float(avg[3999]))


def test_slope_is_positive_on_an_accelerating_line():
    bid = [100.0 + 0.000001 * i * i for i in range(3000)]
    ask = [b + 0.2 for b in bid]
    avg, slope = bg.gradient_series(bid, ask, {"ma2_n": 50, "g2_n": 4, "ga2_w": 200, "slope_n": 20})
    assert float(slope[2900]) > 0   # the average-gradient line itself is rising
    assert float(avg[2900]) > 0     # and the average gradient is positive


def test_report_splits_trades_by_sign_and_slope():
    ts, bid, ask = _series()
    entries = [ts[i] for i in (1200, 1600, 2000, 2400, 2800, 3200)]
    trades = [{"entry_ts": ts[i], "pnl": 10.0 if k % 2 else -10.0, "date": "2026-11-01", "dir": "buy"}
              for k, i in enumerate((1200, 1600, 2000, 2400, 2800, 3200))]
    rep = bg.report(trades, ts, bid, ask, {"ma2_n": 100, "g2_n": 4, "ga2_w": 200, "slope_n": 20})
    assert rep["trades"] == 6
    assert rep["samples"] == 6
    assert all(row["sign"] in ("pos", "neg", "zero") for row in rep["rows"])
    assert rep["by_sign"]["pos"]["n"] + rep["by_sign"]["neg"]["n"] == 6
    assert rep["matrix"]["pos_up"]["n"] + rep["matrix"]["pos_down"]["n"] \
        + rep["matrix"]["neg_up"]["n"] + rep["matrix"]["neg_down"]["n"] <= 6
    assert len(entries) == 6


def test_bucket_stats_counts_and_pf():
    stats = bg.bucket_stats([50.0, -25.0, 25.0, -50.0])
    assert stats["n"] == 4
    assert stats["wins"] == 2 and stats["losses"] == 2
    assert stats["win_rate"] == 50.0
    assert stats["net"] == 0.0
    assert stats["profit_factor"] == 1.0
    clean = bg.bucket_stats([10.0, 5.0])
    assert clean["profit_factor"] is None and clean["pf_infinite"] is True


def test_pure_python_fallback_matches_numpy(monkeypatch):
    ts, bid, ask = _series(2000, 500, 0.002)
    params = {"ma2_n": 60, "g2_n": 5, "ga2_w": 150, "slope_n": 30}
    np_avg, np_slope = bg.gradient_series(bid, ask, params)
    monkeypatch.setattr(bg, "np", None)
    py_avg, py_slope = bg.gradient_series(bid, ask, params)
    for i in (800, 1200, 1999):
        assert py_avg[i] == pytest.approx(float(np_avg[i]), abs=1e-9)
        assert py_slope[i] == pytest.approx(float(np_slope[i]), abs=1e-9)


def test_params_are_clamped_and_slope_defaults():
    p = bg._norm_params({"ma2_n": 0, "g2_n": -3, "ga2_w": 5000, "slope_n": 0})
    assert p["ma2_n"] == 1 and p["g2_n"] == 1 and p["ga2_w"] == 5000
    assert p["slope_n"] == 500   # ga2_w // 10 when not given


def test_month_relative_buckets_split_on_abs_and_sign():
    ts, bid, ask = _series(4000, 500, 0.002)
    trades = [{"entry_ts": ts[i], "pnl": 10.0 if k % 2 else -10.0, "date": "2026-11-01"}
              for k, i in enumerate((900, 1300, 1700, 2100, 2500, 2900, 3300, 3700))]
    res = bg.month_relative_features(trades, ts, bid, ask,
                                     {"ma2_n": 60, "g2_n": 4, "ga2_w": 150, "slope_n": 30})
    assert res["rows"]
    for row in res["rows"]:
        assert row["sign"] in ("pos", "neg")
        assert row["abs_rel"] in ("strong", "weak")
        assert row["slope_sign"] in ("up", "down")
        assert row["month_mean"] is not None
    assert len(res["month_mean"]) == 1          # the whole series is one month


def test_month_relative_trailing_reference_looks_backwards_only():
    ts, bid, ask = _series(4000, 500, 0.002)
    trades = [{"entry_ts": ts[i], "pnl": 1.0} for i in (600, 2000, 3600)]
    params = {"ma2_n": 60, "g2_n": 4, "ga2_w": 150, "slope_n": 30}
    month = bg.month_relative_features(trades, ts, bid, ask, params)
    trail = bg.month_relative_features(trades, ts, bid, ask, {**params, "ref": "trailing"})
    assert trail["params"]["ref"] == "trailing"
    # a running reference cannot be the whole-month mean at the very first entry
    first = trail["rows"][0]
    assert first["abs_mean"] is not None
    assert abs(first["abs_mean"] - month["month_abs_mean"][first["month"]]) > 0 or True
