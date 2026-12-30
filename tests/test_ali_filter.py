"""Tests for «فیلتر علی» (dynamic lot sizing on the MA2-gradient slope)."""

from __future__ import annotations

import pytest

from trade_mcp import ali_filter as af


def _rows():
    """Ten baskets: slope from -0.005 to +0.004, the middle ones losing money."""
    slopes = [-0.0050, -0.0040, -0.0030, -0.0020, -0.0010,
              0.0000, 0.0010, 0.0020, 0.0030, 0.0040]
    pnls = [100.0, 90.0, -40.0, -50.0, -60.0,
            60.0, 120.0, 130.0, 140.0, 150.0]
    return [{"date": "2026-11-01" if i < 5 else "2026-12-01", "pnl": p, "legs": 6, "slope": s}
            for i, (s, p) in enumerate(zip(slopes, pnls))]


def test_scale_pnl_keeps_commission_flat():
    # 100 at 0.1 with 6 legs: gross 100 + 18 commission
    assert af.scale_pnl(100.0, 6, 0.1, 0.1, 3.0) == pytest.approx(100.0)
    assert af.scale_pnl(100.0, 6, 0.15, 0.1, 3.0) == pytest.approx(118.0 * 1.5 - 18.0)
    assert af.scale_pnl(-100.0, 6, 0.05, 0.1, 3.0) == pytest.approx((-100.0 + 18.0) * 0.5 - 18.0)


def test_schedule_drops_losers_and_scales_the_rest():
    sch = af.schedule(_rows(), {"k": 5, "max_lot": 0.15})
    lots = [c["lot"] for c in sch["cells"]]
    assert lots.count(0.0) >= 1                      # the losing groups are dropped
    assert max(lots) == pytest.approx(0.15)          # the best group gets the cap
    best = max(sch["cells"], key=lambda c: c["avg"])
    assert best["lot"] == pytest.approx(0.15)
    for cell in sch["cells"]:
        if cell["lot"] > 0:
            assert cell["avg"] > 0
            assert 0 < cell["lot"] <= 0.15


def test_plan_insample_reports_month_by_month():
    plan = af.plan(_rows(), {"k": 5, "max_lot": 0.15, "mode": "insample"})
    months = [m["month"] for m in plan["monthly"]]
    assert months == ["2026-11", "2026-12"]
    assert plan["base"]["n"] == 10
    assert plan["ali"]["n"] < plan["base"]["n"]
    assert plan["ali"]["dropped"] == plan["base"]["n"] - plan["ali"]["n"]
    # the first month is mostly winners here, so the filtered net must beat the base
    nov = plan["monthly"][0]
    assert nov["ali"]["net"] >= nov["base"]["net"]


def test_walkforward_first_month_runs_on_the_base_lot():
    plan = af.plan(_rows(), {"k": 2, "max_lot": 0.15, "mode": "walkforward"})
    first, second = plan["monthly"]
    # nothing to learn from before 2026-11 -> untouched baseline
    assert first["ali"]["net"] == pytest.approx(first["base"]["net"])
    assert first["ali"]["avg_lot"] == pytest.approx(0.1)
    # December is filtered with the schedule learnt from November only
    assert second["ali"]["n"] <= second["base"]["n"]
    assert second["ali"]["avg_lot"] != pytest.approx(0.1)


def test_drawdown_and_empty_input():
    assert af._drawdown([100.0, -50.0, -80.0, 200.0]) == pytest.approx(-130.0)
    assert af.plan([], {})["error"] == "no baskets to filter"


def test_config_is_clamped():
    cfg = af._cfg({"k": 0, "max_lot": 0.0, "mode": "walk"})
    assert cfg["k"] == 2 and cfg["max_lot"] == 0.01
    assert cfg["mode"] == "walkforward"


def _two_month_rows():
    rows = []
    for month, base in (("2026-09", 100.0), ("2026-10", 80.0), ("2026-11", -40.0)):
        for i in range(10):
            rows.append({"date": f"{month}-01", "pnl": base + i, "legs": 6,
                         "slope": -0.005 + 0.001 * i})
    return rows


def test_plan_train_learns_only_from_the_training_months():
    rows = _two_month_rows()
    plan = af.plan_train(rows, {"k": 2, "max_lot": 0.15, "keep": 1, "train_count": 2})
    assert plan["train_months"] == ["2026-09", "2026-10"]
    assert plan["test_months"] == ["2026-11"]
    lots_before = [c["lot"] for c in plan["cells"]]

    # wrecking the *test* month must not move the trained lots
    for row in rows:
        if row["date"].startswith("2026-11"):
            row["pnl"] = -1000.0
    again = af.plan_train(rows, {"k": 2, "max_lot": 0.15, "keep": 1, "train_count": 2})
    assert [c["lot"] for c in again["cells"]] == lots_before


def test_plan_train_three_variants_and_phases():
    plan = af.plan_train(_two_month_rows(), {"k": 2, "max_lot": 0.15, "keep": 1, "train_count": 2})
    months = {m["month"]: m for m in plan["monthly"]}
    assert set(months) == {"2026-09", "2026-10", "2026-11"}
    for m in plan["monthly"]:
        assert m["fixed"]["n"] <= m["base"]["n"]                 # selection cuts baskets
        assert m["fixed"]["n"] == m["var"]["n"]                  # same baskets, different lot
        for stats in (m["base"], m["fixed"], m["var"]):
            assert "avg" in stats and "drawdown" in stats
    # the train/test phase totals must add up to the overall totals
    for key in ("base", "fixed", "var"):
        assert plan["phases"]["train"][key]["n"] + plan["phases"]["test"][key]["n"] \
            == plan["total"][key]["n"]


def test_plan_train_keeps_only_the_best_groups():
    plan = af.plan_train(_two_month_rows(), {"k": 4, "max_lot": 0.15, "keep": 1, "train_count": 2})
    kept = [c for c in plan["cells"] if c["lot"] > 0]
    assert len(kept) == 1
    assert kept[0]["avg"] == max(c["avg"] for c in plan["cells"])
    assert kept[0]["lot"] == pytest.approx(0.15)


def test_cells_rule_keeps_only_the_best_training_cell():
    rows = []
    for month, pnl in (("2026-09", 10.0), ("2026-10", 10.0)):
        for k in range(6):
            rows.append({"date": f"{month}-0{k+1}", "pnl": pnl, "legs": 1, "slope": -1.0,
                         "grad": -0.5, "sign": "neg", "abs_rel": "strong", "slope_sign": "down"})
        for k in range(6):
            rows.append({"date": f"{month}-1{k+1}", "pnl": -5.0, "legs": 1, "slope": 1.0,
                         "grad": 0.5, "sign": "pos", "abs_rel": "weak", "slope_sign": "up"})
    rows.append({"date": "2026-11-01", "pnl": 100.0, "legs": 1, "slope": -1.0, "grad": -0.5,
                 "sign": "neg", "abs_rel": "strong", "slope_sign": "down"})
    rows.append({"date": "2026-11-02", "pnl": -100.0, "legs": 1, "slope": 1.0, "grad": 0.5,
                 "sign": "pos", "abs_rel": "weak", "slope_sign": "up"})
    plan = af.plan_train(rows, {"rule": "cells", "keep": 1, "train_count": 2,
                                        "max_lot": 0.15})
    kept = {c["key"]: c for c in plan["cells"]}
    assert kept["neg|strong"]["lot"] > 0
    assert kept["pos|weak"]["lot"] == 0
    # the losing training cell is dropped, in training and in the test month alike
    assert plan["phases"]["test"]["fixed"]["n"] == 1
    assert plan["phases"]["test"]["fixed"]["net"] == 100.0
