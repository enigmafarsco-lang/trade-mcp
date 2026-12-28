import importlib.util
from pathlib import Path

import numpy as np

_SPEC = importlib.util.spec_from_file_location(
    "bos_replay", Path(__file__).parent.parent / "scripts" / "trend_pullback_bos_replay.py"
)
M = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(M)


def test_minute_bars_high_low_and_gap():
    ts = np.array([0, 10, 50, 180, 200], dtype=np.int64)  # minutes 0 and 3; gap at 1-2
    mid = np.array([100.0, 110.0, 105.0, 90.0, 95.0])
    m0, op, H, L, C = M.minute_bars(ts, mid)
    assert m0 == 0
    assert op[0] == 100.0 and C[0] == 105.0
    assert H[0] == 110.0 and L[0] == 100.0
    assert np.isnan(H[1]) and np.isnan(L[1]) and np.isnan(C[1])  # empty minute stays NaN
    assert H[3] == 95.0 and L[3] == 90.0


def test_swing_availability_delay():
    H = np.array([1.0, 2.0, 5.0, 3.0, 2.0, 2.0, 2.0, 2.0, 2.0, 2.0])
    L = np.full_like(H, 0.5)
    L[2] = 0.4
    avH, avL = M.swing_availability(H, L, look=2)
    assert avH[4] == 5.0        # peak at index 2 known only at bar 4
    assert np.isnan(avH[3])     # not yet known one bar earlier


def test_compute_ga_sign_on_trends():
    up = 100.0 + np.arange(20000, dtype=np.float64) * 0.01
    ga_up = M.compute_ga(up, 2500, 4, 1000)
    assert ga_up[-1] > 0
    ga_down = M.compute_ga(up[::-1].copy(), 2500, 4, 1000)
    assert ga_down[-1] < 0


def test_run_combo_short_episode_triggers():
    # Downtrend on oriented (-price) bars must produce short episodes:
    # guards the abs() denominator fix for oriented negative prices.
    rng = np.random.default_rng(7)
    n_min = 3000
    price = 4000.0 - np.cumsum(np.abs(rng.normal(0, 0.6, n_min)) + 0.15) \
        + np.cumsum(rng.normal(0, 0.4, n_min))
    ts = []
    mid = []
    for i, p in enumerate(price):
        ts += [i * 60, i * 60 + 30]
        mid += [p, p + 0.3]
    ts = np.array(ts, dtype=np.int64)
    mid = np.array(mid)
    bid = mid - 0.2
    ask = mid + 0.2
    bars = M.minute_bars(ts, mid)
    ga_pt = np.full(n_min, -1.0)  # constant downtrend sign
    eps = M.run_combo(ts, bid, ask, mid, bars, ga_pt, -1, min_leg_bp=5.0)
    assert eps, "short run must find episodes in a downtrend"
    assert all(e["sign"] == -1 for e in eps)


def test_wilder_adx_high_in_trend():
    rng = np.random.default_rng(3)
    n = 2000
    C = 100.0 + np.cumsum(rng.normal(0.05, 0.5, n))
    H = C + np.abs(rng.normal(0, 0.3, n))
    L = C - np.abs(rng.normal(0, 0.3, n))
    adx = M.wilder_adx(H, L, C, period=14)
    assert np.nanmax(adx[-200:]) > 25.0


def _synthetic_downtrend():
    rng = np.random.default_rng(7)
    n_min = 3000
    price = 4000.0 - np.cumsum(np.abs(rng.normal(0, 0.6, n_min)) + 0.15) \
        + np.cumsum(rng.normal(0, 0.4, n_min))
    ts, mid = [], []
    for i, p in enumerate(price):
        ts += [i * 60, i * 60 + 30]
        mid += [p, p + 0.3]
    ts = np.array(ts, dtype=np.int64)
    mid = np.array(mid)
    return ts, mid - 0.2, mid + 0.2, mid


def test_adx_gate_blocks_all_outcomes():
    ts, bid, ask, mid = _synthetic_downtrend()
    bars = M.minute_bars(ts, mid)
    ga_pt = np.full(len(bars[1]), -1.0)
    adx_zero = np.zeros(len(bars[1]))
    eps = M.run_combo(ts, bid, ask, mid, bars, ga_pt, -1, min_leg_bp=5.0,
                      adx_arr=adx_zero, adx_min=25.0)
    assert eps
    assert all(not e["outcomes"] for e in eps)


def test_swing_look_changes_availability_delay():
    H = np.array([1.0, 2.0, 3.0, 4.0, 9.0, 5.0, 3.0, 2.0, 2.0, 2.0, 2.0, 2.0])
    L = np.full_like(H, 0.5)
    avH, _ = M.swing_availability(H, L, look=3)
    assert avH[7] == 9.0        # peak at index 4 known 3 bars later
    assert np.isnan(avH[6])


def test_load_points_csv_aggregation_and_offset(tmp_path):
    import calendar as _cal
    csv_path = tmp_path / "ticks.csv"
    csv_path.write_text(
        "DateTime,Bid,Ask,Volume\n"
        "20231115 00:00:00.050,1.08784,1.08799,1\n"
        "20231115 00:00:01.100,1.08780,1.08795,1\n"
        "20231115 00:00:01.900,1.08781,1.08796,1\n"
        "20231116 00:00:00.050,1.08800,1.08815,1\n",
        encoding="utf-8",
    )
    exp0 = _cal.timegm((2023, 11, 15, 0, 0, 0, 0, 0, 0))
    ts, bid, ask = M.load_points_csv(csv_path, "2023-11-15", "2023-11-15", 0)
    assert ts.tolist() == [exp0, exp0 + 1]
    assert bid[1] == 1.08781  # last tick of the second wins
    # corrected = raw - offset: offset -3600 shifts stamps +1h, still in range
    ts2, _, _ = M.load_points_csv(csv_path, "2023-11-15", "2023-11-15", -3600)
    assert ts2[0] == exp0 + 3600


def test_reverse_methods_modes_and_acc():
    import importlib.util as _iu
    from pathlib import Path as _P
    spec = _iu.spec_from_file_location(
        "rev_methods", _P(__file__).parent.parent / "scripts" / "reverse_methods_test.py")
    rm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rm)
    import numpy as _np
    # acc_sum resets at sign changes
    g = _np.array([1.0, 2.0, 3.0, -1.0, -2.0, 0.0, 5.0])
    acc = rm.acc_sum(g)
    assert _np.allclose(acc[:3], [1.0, 3.0, 6.0])
    assert _np.allclose(acc[3:5], [-1.0, -3.0])
    assert _np.isnan(acc[5])
    assert acc[6] == 5.0
    # mode logic on a synthetic event: cross=buy, gradsum negative -> oppose trade
    ev = {"side_cross": 1, "gradsum": -10.0, "g_fast": 1.0, "g_slow": -1.0,
          "pnl_buy": 5.0, "pnl_sell": -7.0}
    assert rm.mode_pnl(ev, "none") == 5.0
    assert rm.mode_pnl(ev, "align") is None
    assert rm.mode_pnl(ev, "oppose") == 5.0
    assert rm.mode_pnl(ev, "invert_all") == -7.0
    assert rm.mode_pnl(ev, "invert_oppose_subset") == -7.0
    assert rm.mode_pnl(ev, "studio_opp_grads") == 5.0  # g_fast>0, g_slow<0 -> buy
