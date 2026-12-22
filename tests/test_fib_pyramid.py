"""Fibonacci detectors, daily pivots, pyramiding children, monthly PF stats."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_fib_pyramid_test", ROOT / "scripts" / "shape_fib_pyramid.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_fib_leg_retracement_levels():
    sfp = _load()
    # up-leg 0 -> 100, then pullback to the golden pocket 61.8
    mid = [i * 0.1 for i in range(1001)] + [100 - (i + 1) * 0.0764 for i in range(500)]
    f = sfp.fib_leg_features(mid, 1500, 2000, "fib")
    assert abs(f["fib_pos"] - 0.618) < 0.01
    assert abs(f["fib_depth"] - 0.382) < 0.01
    assert f["fib_dist"] < 0.01 and f["fib_dir"] == 1.0
    # fresh high at j: trailing-leg pos saturates at 1.0, depth 0
    mid2 = [i * 0.1 for i in range(1001)] + [100 + (i + 1) * 0.1 for i in range(300)]
    f2 = sfp.fib_leg_features(mid2, 1200, 2000, "fib")
    assert abs(f2["fib_pos"] - 1.0) < 1e-9 and f2["fib_depth"] == 0.0
    assert abs(f2["fib_gold"] - (1.0 - 0.618)) < 1e-9


def test_donchian_breakout_vs_previous_window():
    sfp = _load()
    mid = [99.0 + (i % 3) for i in range(200)] + [110.0]
    d = sfp.donchian_features(mid, 200, 180)
    assert d["don_break"] > 1.0 and d["don_pos"] > 1.0     # clean breakout above


def test_daily_pivot_levels_and_features():
    sfp = _load()
    lv = sfp.pivot_levels(110, 90, 100)
    assert lv["P"] == 100.0 and lv["R1"] == 110.0 and lv["S1"] == 90.0
    pf = sfp.pivot_features(105, lv)
    assert abs(pf["piv_dist"] - 0.25) < 1e-9               # 5 / range20
    assert abs(pf["piv_pos"] - 0.625) < 1e-9
    assert sfp.pivot_features(105, None)["piv_pos"] == 0.5


def _mother(entry=100.0, exit_px=130.0, exit_j=50):
    return {"entry_j": 0, "exit_j": exit_j, "entry": entry, "exit": exit_px,
            "pnl": 29.7, "reason": "TRAIL", "rng": 2.0}


def test_pyramid_children_spacing_lots_and_shared_exit():
    sfp = _load()
    mid = [100 + 0.6 * i for i in range(60)]
    ch = sfp.spawn_children(_mother(), mid, 1, gap_samp=10, gap_mult=0.5,
                            max_children=3, cost=0.30)
    assert [c["entry_j"] for c in ch] == [10, 20, 30]        # spacing honoured
    assert [c["lot"] for c in ch] == [1.0, 1.5, 2.0]         # escalating lots
    assert all(c["exit_j"] == 50 and c["exit"] == 130.0 for c in ch)  # close WITH mother
    assert [c["pnl"] for c in ch] == [23.7, 26.55, 23.4]
    # medium-slope confirmation fails (price falling) -> no children
    mid_dn = [100 - 0.6 * i for i in range(60)]
    assert sfp.spawn_children(_mother(exit_px=70.0), mid_dn, 1, 1, 0.1, 3, 0.30) == []
    # spacing blocks: gap 30 samples -> at most one child before exit_j=50
    ch1 = sfp.spawn_children(_mother(), mid, 1, gap_samp=30, gap_mult=0.1,
                             max_children=5, cost=0.30)
    assert len(ch1) == 1 and ch1[0]["entry_j"] == 30


def test_expand_pyramid_keeps_mother():
    sfp = _load()
    mid = [100 + 0.6 * i for i in range(60)]
    out, nch = sfp.expand_pyramid([_mother()], mid, 1,
                                  {"gap_samp": 10, "gap_mult": 0.5, "max_children": 2}, 0.30)
    assert nch == 2 and len(out) == 3 and out[0]["pnl"] == 29.7


def test_monthly_pf_stats():
    sfp = _load()
    conv = {"months": ["sep", "oct"], "per_motor": [
        {"name": "A", "stats": {"sep": {"pf": 1.0}, "oct": {"pf": 3.0}}},
        {"name": "B", "stats": {"sep": {"pf": 2.0}, "oct": {"pf": 4.0}}},
    ]}
    st = sfp.monthly_pf_stats(conv, ["A", "B"])
    assert st["per_month"]["sep"] == {"mean": 1.5, "median": 1.5, "min": 1.0, "max": 2.0}
    assert st["per_motor"]["A"]["min"] == 1.0 and st["per_motor"]["A"]["max"] == 3.0
    assert st["per_motor"]["B"]["mean"] == 3.0
