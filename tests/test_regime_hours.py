"""Regime+hours layer: macro features, sessions, cells, hour weighting."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_regime_hours_test", ROOT / "scripts" / "shape_regime_hours.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_macro_features_on_ramp():
    srh = _load()
    mid = [i * 0.01 for i in range(5000)]            # +0.01/sample = +3.6 $/h
    f = srh.new_entry_features(mid, 4000, srh.abs_prefix(mid), srh.run_signed(mid))
    assert abs(f["mac_slope6h"] - 3.6) < 1e-9
    assert abs(f["mac_slope12h"] - 3.6) < 1e-9
    assert abs(f["mac_eff6h"] - 1.0) < 1e-9
    assert abs(f["mac_pos6h"] - 1.0) < 1e-9            # at top of its 6h range
    assert f["run_len"] == 4000.0


def test_macro_features_causal_window():
    srh = _load()
    mid = [100.0] * 3000 + [100.0 + (i - 2999) * 0.02 for i in range(3000, 5000)]
    f = srh.new_entry_features(mid, 4500, srh.abs_prefix(mid), srh.run_signed(mid))
    # only the last 1500 samples rose; slope6h must reflect the mixed window,
    # never future samples:
    assert 0.0 < f["mac_slope6h"] < 7.2
    assert f["mac_pos6h"] == 1.0


def test_sessions_and_regime_classify():
    srh = _load()
    assert srh.session_of(2) == "asia"
    assert srh.session_of(9) == "london_open"
    assert srh.session_of(14) == "overlap"
    assert srh.session_of(19) == "newyork"
    assert srh.session_of(23) == "late"
    assert srh.classify_slope(5.0, -1.0, 2.0) == "UP"
    assert srh.classify_slope(-5.0, -1.0, 2.0) == "DOWN"
    assert srh.classify_slope(0.0, -1.0, 2.0) == "FLAT"


def _trades(hour, pnls):
    return [{"pnl": p, "hour": hour, "feats": {}} for p in pnls]


def test_meaningful_cells_flags_bad_and_good_hours():
    srh = _load()
    trades = (_trades(16, [-2.0] * 40)                       # hour 16: all losers
              + _trades(8, [3.0] * 90 + [-2.0] * 30))        # hour 8: mostly winners
    info = srh.meaningful_cells(trades, lambda t: t["hour"], 30)
    assert 16 in info["bad"]
    assert 8 in info["good"]
    assert info["cells"]["16"]["z_win"] <= -2.0


def test_relative_bad_uses_pf_drop():
    srh = _load()
    trades = (_trades(0, [3.0] * 80 + [-2.0] * 20)           # strong cell
              + _trades(1, [1.5] * 60 + [-2.0] * 40))        # weak-but-profitable cell
    info = srh.meaningful_cells(trades, lambda t: t["hour"], 30)
    bad = srh.relative_bad(info, 1.0)      # cell keys are strings
    assert "1" in bad and "0" not in bad


def test_apply_weighted_hour_methods():
    srh = _load()
    ctx = {"bad_hours": {16}, "good_hours": {8}, "bad_sessions": set(),
           "bad_regimes": set(), "bad_dayregimes": set(),
           "macro_blk": None, "r1_blk": None, "c3_blockers": {}}
    trades = [{"pnl": -4.0, "hour": 16, "feats": {}},
              {"pnl": 6.0, "hour": 8, "feats": {}},
              {"pnl": 2.0, "hour": 10, "feats": {}}]
    blocked = srh.apply_weighted(trades, "hour_block", ctx)
    assert [t["pnl"] for t in blocked] == [6.0, 2.0]
    demoted = srh.apply_weighted(trades, "hour_demote", ctx)
    assert demoted[0]["pnl"] == -1.0 and demoted[1]["pnl"] == 6.0
    boosted = srh.apply_weighted(trades, "hour_boost2", ctx)
    assert boosted[1]["pnl"] == 12.0 and boosted[0]["pnl"] == -4.0
    via_regime = srh.apply_weighted(
        [{**t, "regime": "UP"} for t in trades], "regime_block",
        {**ctx, "bad_regimes": {"UP"}})
    assert via_regime == []
