"""Per-chart-lookback CFAR-tab simulator + acc-move semantics."""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_user_cfar_months_test", ROOT / "scripts" / "shape_user_cfar_months.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_acc_move_measures_from_turning_point():
    m = _load()
    gs = [None, 0.0, 10.0, 20.0, 15.0, 5.0, -10.0]   # peak 20, then falling
    mv = m.acc_move_series(gs)
    assert mv[3] == 20.0        # rose 0 -> 20 from start ref 0
    assert mv[4] == 5.0         # after turn at 20, ref becomes 20
    assert mv[6] == 30.0        # fell 20 -> -10


def test_perchart_simulator_trades_synthetic_trend():
    m = _load()
    ticks = []
    ts = 1790000000.0
    for start, step, count in ((120.0, -0.08, 400), (88.0, 0.09, 600), (142.0, -0.09, 600)):
        for i in range(count):
            p = start + step * i + 0.05 * math.sin(i * 0.9)
            ticks.append((ts, p - 0.05, p + 0.05))
            ts += 1
    cfar = {
        "ma_period": 20, "ma_exit_period": 100, "direction_lookback_ticks": 4,
        "ma_exit_grad_lookback": 20, "ma4_period": 20,
        "grad4_lookback": 20, "grad4_avg_n": 4, "grad4_sum_points": 50,
        "grad4_threshold": 1.0, "lot": 0.1,
        "usd_per_price_unit_per_lot": 100.0, "commission_round_turn_per_lot": 0.0,
    }
    trades, funnel = m.simulate_perchart(ticks, cfar)
    assert trades and funnel["entered"] >= 1
    assert all(t["reason"] in ("ma_cross", "data_end") for t in trades)
    assert "entry_pos" in trades[0]
