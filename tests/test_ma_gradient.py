"""Legacy MA-cross review: grad-sum series, pair crosses, entries, children."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_ma_gradient_test", ROOT / "scripts" / "shape_ma_gradient.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_grad_sum_series_matches_brute_force():
    smg = _load()
    mid = [100.0 + (i % 7) * 0.3 + i * 0.002 for i in range(300)]
    gs = smg.grad_sum_series(mid, ma_period=5, lookback=2, avg_n=3, sum_points=4)
    # brute force at j=100
    j = 100

    def ma(k):
        return sum(mid[k - 4:k + 1]) / 5
    d = [ma(t) - ma(t - 2) for t in range(j - 6, j + 1)]   # last 7 deltas
    ga = [sum(d[i:i + 3]) / 3 for i in range(5)]           # avg over 3
    expect = sum(ga[1:])                                   # sum over last 4
    assert abs(gs[j] - expect) < 1e-9


def test_pair_series_cross_and_gradients():
    smg = _load()
    # decline (diff<0 established) then steep rise: fast MA crosses up
    mid = [100.0] * 100 + [100.0 - (i - 99) * 0.2 for i in range(100, 300)] \
        + [60.0 + (i - 299) * 0.5 for i in range(300, 600)]
    ps = smg.pair_series(mid, 5, 20)
    assert len(ps["crosses"]) >= 1
    first = ps["crosses"][0]
    assert ps["diff"][first - 1] <= 0 <= ps["diff"][first]
    assert ps["gf"][first] > 0


def test_build_entries_checkbox_and_gradsum_gate():
    smg = _load()
    mid = [100.0] * 100 + [100.0 - (i - 99) * 0.2 for i in range(100, 300)] \
        + [60.0 + (i - 299) * 0.4 for i in range(300, 500)] \
        + [140.0 - (i - 499) * 0.4 for i in range(500, 800)]
    md = {"mid": mid, "pairs": [smg.pair_series(mid, 5, 20)], "osc": [0] * len(mid)}
    # monkeypatch PAIRS index use: build uses PAIRS[pair_idx]; temporarily set
    smg.PAIRS = ((5, 20),)
    any_e = smg.build_ma_entries(md, 0, None, "any", None)[0] if False else \
        smg.build_ma_entries({"x": md}, 0, None, "any", None)["x"]
    align_e = smg.build_ma_entries({"x": md}, 0, None, "align", None)["x"]
    oppose_e = smg.build_ma_entries({"x": md}, 0, None, "oppose", None)["x"]
    assert len(any_e) >= 2                       # up-cross and down-cross
    assert len(align_e) + len(oppose_e) <= len(any_e)   # checkbox partitions subsets
    # huge grad-sum threshold blocks everything
    none_e = smg.build_ma_entries({"x": md}, 0, 1e18, "any", None)["x"]
    assert none_e == []


def test_simulate_ma_entries_busy_and_cap():
    smg = _load()
    mid = [100.0 + i for i in range(1000)]
    trades = smg.simulate_ma_entries([(10, 1, 5000), (20, 1, 5000), (900, -1, 950)], mid, cap=100)
    assert len(trades) == 2                       # second entry skipped while busy
    assert trades[0]["exit_j"] == 110             # cap enforced
    assert trades[0]["pnl"] == round((mid[110] - mid[10]) - 0.30, 2)


def test_spawn_children_ma_spacing_and_profit():
    smg = _load()
    mid = [100 + 0.5 * i for i in range(400)]
    mother = {"entry_j": 0, "exit_j": 300, "entry": 100.0, "exit": 250.0,
              "pnl": 149.7, "dir": 1}
    ch = smg.spawn_children_ma(mother, mid, 1, gap_samp=60, gap_usd=10.0, max_children=3)
    assert [c["entry_j"] for c in ch] == [60, 120, 180]
    assert [c["lot"] for c in ch] == [1.0, 1.5, 2.0]
    assert all(c["exit"] == 250.0 for c in ch)      # close with mother
    # insufficient favourable move -> no children
    assert smg.spawn_children_ma(mother, mid, 1, 60, 1e9, 3) == []


def test_pf_stats_and_best_day():
    smg = _load()
    st = smg.pf_stats([10.0, -5.0, 3.0, -1.0])
    assert st["n"] == 4 and abs(st["pf"] - 13 / 6) < 0.01
    bd = smg.best_day_pf({1: [5.0] * 6, 2: [5.0, -1.0] * 3, 3: [1.0]})
    assert bd["all_win_days"] == 1 and bd["best_day_pf"] == 5.0
