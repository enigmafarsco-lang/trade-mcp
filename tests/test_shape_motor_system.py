"""Motor system v2: slicing/concat, acceptance, confirm/end votes, sine, days, clusters."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_system():
    spec = importlib.util.spec_from_file_location(
        "shape_motor_system_test", ROOT / "scripts" / "shape_motor_system.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_slice_month_offsets_all_series():
    sms = _load_system()
    M = {"mid_s": [1.0, 2.0, 3.0, 4.0], "ts_s": [10, 20, 30, 40],
         "sine": [True, False, True, False], "regimes": ["A"] * 4,
         "samp": [0, 10, 20, 30],
         "feats": {"slope100": [0.1, None, -0.2, 0.3]},
         "ma": {"ma100": [1.0, 2.0, 3.0, 4.0]}, "thresholds": {}, "events": {}}
    out = sms.slice_month(M, 2, 4)
    assert out["mid_s"] == [3.0, 4.0] and out["sine"] == [True, False]
    assert out["feats"]["slope100"] == [-0.2, 0.3] and out["ma"]["ma100"] == [3.0, 4.0]


def test_acceptance_requires_both_months():
    sms = _load_system()
    payload = {"months": ["oct", "nov"], "motors": [
        {"name": "GOOD", "direction": 1,
         "tuned": {"oct": {"net": 10.0, "pf": 1.5}, "nov": {"net": 5.0, "pf": 1.2}}},
        {"name": "NOV_FAIL", "direction": 1,
         "tuned": {"oct": {"net": 10.0, "pf": 1.5}, "nov": {"net": -5.0, "pf": 0.6}}},
        {"name": "DET_ONLY", "direction": None, "tuned": {}},
    ]}
    acc, rej = sms.accepted_motors(payload)
    assert acc == {"GOOD"}
    assert {n for n, _ in rej} == {"NOV_FAIL", "DET_ONLY"}


def test_conf_score_follow_vs_fade():
    sms = _load_system()
    follow_vals = {"slope100": 1.0, "slope1000": 1.0, "ma100_1000": -1.0, "gavg1000_ma100": 0.5}
    assert sms.conf_score(follow_vals, 1, "follow") == 3
    assert sms.conf_score(follow_vals, -1, "follow") == 1
    fade_vals = {"slope100": -1.0, "curv100": -0.5, "slope10": 0.2}
    assert sms.conf_score(fade_vals, -1, "fade") == 2       # fast charts already turned down
    assert sms.conf_score(fade_vals, -1, "follow") == 1    # only slope100 (shared) votes; slow charts absent


def test_end_vote_counts_slow_indicators():
    sms = _load_system()
    vals = {"slope1000": -1.0, "curv1000": -0.1, "ma100_1000": 0.5,
            "dev900_avg100": 2.0, "eff1000": 0.5}
    assert sms.end_vote(vals, 1) == 2          # slope+curvature flipped against a long
    assert sms.end_vote(vals, -1) == 2         # spread<=0-flip... spread>0 for short is healthy? see below
    vals2 = {"slope1000": 1.0, "curv1000": 1.0, "ma100_1000": 1.0,
             "dev900_avg100": 1.0, "eff1000": 0.02}
    assert sms.end_vote(vals2, 1) == 1         # only efficiency death


def test_classify_day():
    sms = _load_system()
    assert sms.classify_day(40, 0.40, 60, 0.3) == "UP_DAY"
    assert sms.classify_day(-40, 0.40, 60, 0.3) == "DOWN_DAY"
    assert sms.classify_day(3, 0.05, 45, 0.8) == "SINE_DAY"
    assert sms.classify_day(1, 0.10, 9, 0.2) == "NOISE_DAY"
    assert sms.classify_day(8, 0.18, 30, 0.4) == "MIXED"


def test_sine_xfade_only_in_gated_chop():
    sms = _load_system()
    # spread crosses up at k=2 (fade -> short), price then falls back
    mid = [100.0, 100.0, 101.0, 100.0, 99.0, 99.0, 99.0]
    spread = [-1.0, -1.0, 1.0, 1.0, -1.0, -1.0, -1.0]
    eff = [0.05] * 7
    osc = [12.0] * 7
    z100 = [0.0, 0.0, 2.0, 1.5, 1.0, 1.0, 1.0]
    gate = ["SINE_DAY"] * 7
    tr = sms.sine_xfade_trades(mid, spread, eff, osc, z100, gate, cost=0.0)
    assert len(tr) == 1 and tr[0]["entry_j"] == 2 and tr[0]["exit_j"] == 4
    assert tr[0]["pnl"] == 2.0
    # day gate blocks it entirely
    tr2 = sms.sine_xfade_trades(mid, spread, eff, osc, z100, ["UP_DAY"] * 7, cost=0.0)
    assert tr2 == []


def test_kmeans_groups_separated_points():
    sms = _load_system()
    vecs = [[0.0, 0.0], [0.1, 0.0], [10.0, 10.0], [10.1, 10.0]]
    assign = sms.kmeans(vecs, 2)
    assert assign[0] == assign[1] and assign[2] == assign[3] and assign[0] != assign[2]
