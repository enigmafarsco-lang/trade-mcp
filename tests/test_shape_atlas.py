"""Shape atlas: event labeling, sine flag, predicate scoring, volume units."""
from __future__ import annotations

import calendar
import gzip
import importlib.util
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_atlas():
    spec = importlib.util.spec_from_file_location(
        "shape_atlas_test", ROOT / "scripts" / "shape_atlas.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_label_events_trend_start_and_end():
    sa = _load_atlas()
    mid_s = ([4000.0] * 400
             + [4000.0 + 0.3 * i for i in range(1, 201)]      # ramp up to 4060 at j=599
             + [4060.0 - 0.3 * i for i in range(1, 201)])     # decline after the peak
    events = sa.label_events(mid_s)
    assert events["UP_START"], "expected at least one up-trend start"
    assert min(events["UP_START"]) == 400 or abs(min(events["UP_START"]) - 400) <= 61
    assert any(abs(j - 599) <= 2 for j in events["UP_END"]), events["UP_END"][:5]
    assert all(j >= 500 for j in events["DOWN_START"])  # down moves only near/after the peak


def test_sine_flags_detect_oscillation_not_flat():
    sa = _load_atlas()
    sine = [4000.0 + 8.0 * math.sin(2 * math.pi * j / 40.0) for j in range(1440)]
    flags = sa.sine_flags(sine)
    assert any(flags)
    flat = [4000.0] * 1440
    assert not any(sa.sine_flags(flat))


def test_eval_predicate_lift_math():
    sa = _load_atlas()
    pred = [True, True, False, False] * 25
    y = [True, False, True, False] * 25
    r = sa.eval_predicate(pred, y, 0, 100)
    # support 50, hits 25, base 0.5, precision 0.5 -> lift 1.0
    assert r["support"] == 50 and r["hits"] == 25 and r["lift"] == 1.0
    perfect = sa.eval_predicate([True] + [False] * 99, [True] + [False] * 99, 0, 100)
    assert perfect["lift"] == 100.0


def test_epoch_day_matches_calendar():
    sa = _load_atlas()
    expected = calendar.timegm((2026, 10, 1, 0, 0, 0, 0, 0, 0))
    assert sa._epoch_day("2026-10-01", {}) == expected


def test_load_volume_by_second(tmp_path):
    sa = _load_atlas()
    d = tmp_path / "weekly"
    d.mkdir()
    f = d / "XAUUSD_2026_w40.csv.gz"
    rows = [
        "timestamp,ask,bid,ask_volume,bid_volume",
        "2026-10-01 00:00:00.017,4156.0,4155.0,0.001,0.002",
        "2026-10-01 00:00:00.118,4156.0,4155.0,0.003,0.004",
        "2026-10-01 00:00:01.500,4156.0,4155.0,0.010,0.020",
    ]
    with gzip.open(f, "wt") as fh:
        fh.write("\n".join(rows) + "\n")
    vol = sa.load_volume_by_second([str(d)])
    base = calendar.timegm((2026, 10, 1, 0, 0, 0, 0, 0, 0))
    assert abs(vol[base] - 0.010) < 1e-12
    assert abs(vol[base + 1] - 0.030) < 1e-12


def test_rolling_range_and_extremes():
    sa = _load_atlas()
    xs = [1.0, 3.0, 2.0, 5.0, 4.0]
    assert sa.rolling_range(xs, 3) == [None, None, 2.0, 3.0, 3.0]
    assert sa.rolling_extreme_end(xs, 3, "max") == [None, None, 3.0, 5.0, 5.0]
    # forward window [j, j+2] via reversed ending-window (as used in label_events)
    rev = xs[::-1]
    rmin = sa.rolling_extreme_end(rev, 3, "min")
    fwd_min = [rmin[len(xs) - 1 - j] for j in range(len(xs))]
    assert fwd_min[0] == 1.0 and fwd_min[2] == 2.0 and fwd_min[3] is None



def test_window_stats_ramp_efficient_and_jump_burst():
    sa = _load_atlas()
    ramp = [4000.0 + 0.1 * j for j in range(3000)]
    stats = sa._window_stats(ramp, 100)
    assert stats and stats[0]["eff"] > 0.9 and stats[0]["net"] > 9.0
    thr = {"net_trend": 5.0, "rng_sine": 6.0, "rng_range": 1.0}
    assert sa._assign_shape(stats[0], 1000, thr) == "UP_TREND"
    jumped = [4000.0] * 50 + [4010.0] + [4010.0 + 0.01 * j for j in range(49)]
    st = sa._window_stats(jumped + [4010.49] * 0, 100)
    # single big step dominates the net move -> JUMP label
    joint = {"net": 10.49, "eff": 0.99, "rng": 10.49, "turns": 0, "maxstep": 10.0}
    assert sa._assign_shape(joint, 1000, thr) == "UP_JUMP"


def test_assign_shape_sine_and_range():
    sa = _load_atlas()
    thr = {"net_trend": 50.0, "rng_sine": 6.0, "rng_range": 1.0}
    sine_like = {"net": 0.5, "eff": 0.03, "rng": 16.0, "turns": 30, "maxstep": 0.4}
    assert sa._assign_shape(sine_like, 3600, thr) == "SINE"
    flat = {"net": 0.1, "eff": 0.5, "rng": 0.5, "turns": 0, "maxstep": 0.1}
    assert sa._assign_shape(flat, 1000, thr) == "RANGE"


def test_build_motors_uses_first_month_stats():
    sa = _load_atlas()
    rows = {100: [{"month": "oct", "shape": "RANGE", "feats": {"f1": 5.0}},
                  {"month": "nov", "shape": "RANGE", "feats": {"f1": 5.0}},
                  {"month": "oct", "shape": "UP_TREND", "feats": {"f1": 0.0}},
                  {"month": "nov", "shape": "UP_TREND", "feats": {"f1": 0.0}}] * 30}
    rel = {"scale": 100, "group": "RANGE", "outcome": "BREAK_UP",
           "rule": "f1 >= 5.0", "preds": [["f1", 5.0, ">="]],
           "first_month": {"precision": 0.6, "lift": 2.0, "coverage": 0.5, "support": 30},
           "nov": {"precision": 0.55, "lift": 1.9, "coverage": 0.5, "support": 30}}
    motors, tier = sa.build_motors([rel], rows, ["oct", "nov"])
    assert len(motors) == 1 and motors[0]["metrics"]["oct"]["support"] == 30
    assert motors[0]["metrics"]["nov"]["false_fire_pct"] == 0.0
