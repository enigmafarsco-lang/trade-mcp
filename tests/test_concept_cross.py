"""Concept-faithful cross machine: separation wait, pressure since cross,
nocross ages, concept exits, children closing with the mother."""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_concept_cross_test", ROOT / "scripts" / "shape_concept_cross.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _synthetic():
    raw = ([100.0 - i * 0.05 for i in range(300)]
           + [85.0 + (i - 299) * 0.25 for i in range(300, 1200)]
           + [310.0 - (i - 1199) * 0.25 for i in range(1200, 2000)])
    return [v + 0.35 * math.sin(i * 0.7) + 0.15 * math.sin(i * 2.3 + 1.0)
            for i, v in enumerate(raw)]


def test_entry_waits_for_separation_not_at_cross():
    scc = _load()
    md = scc.month_series(_synthetic(), (10, 50, 200))
    cfg = {"alpha_sep": 1.5, "acc_thr": 1.5, "nocross_W": 200, "use_grad": True}
    trs = scc.simulate(md, cfg)
    assert trs, "concept machine must enter the synthetic trend"
    mother = trs[0]
    assert mother["dir"] == 1 and mother["entry_j"] > 400      # long after cross (~308)
    assert mother["reason"] in ("SEP_COLLAPSE", "ORDER_BREAK", "CAP")
    plain = scc.simulate(md, {"alpha_sep": 0.0, "use_sep": False, "nocross_W": None,
                              "use_gs": False, "use_grad": False, "exit_mode": "cross"})
    assert plain and plain[0]["entry_j"] < mother["entry_j"]   # separation wait delays entry


def test_pressure_gate_blocks_when_unreachable():
    scc = _load()
    md = scc.month_series(_synthetic(), (10, 50, 200))
    cfg = {"alpha_sep": 1.5, "acc_thr": 1e9, "nocross_W": 200, "use_grad": True}
    assert scc.simulate(md, cfg) == []


def test_children_spawn_and_close_with_mother():
    scc = _load()
    md = scc.month_series(_synthetic(), (10, 50, 200))
    cfg = {"alpha_sep": 1.5, "acc_thr": 1.5, "nocross_W": 200, "use_grad": True}
    trs = scc.simulate(md, cfg, with_children=True)
    mothers = [t for t in trs if not t.get("child")]
    children = [t for t in trs if t.get("child")]
    assert len(mothers) >= 1 and len(children) >= 1
    m0 = mothers[0]
    assert all(c["exit_j"] == m0["exit_j"] for c in children[:1])
    assert children[0]["lot"] == 1.0
    if len(children) > 1:
        assert children[1]["lot"] > children[0]["lot"]          # escalating lots


def test_nocross_ages_grow_between_crosses():
    scc = _load()
    md = scc.month_series(_synthetic(), (10, 50, 200))
    # age resets at a flip of MA3xMA1 and grows between flips
    ages = md["age31"]
    flip = next(j for j in range(201, len(ages)) if ages[j] < ages[j - 1])
    assert ages[flip] < 5 and ages[flip + 50] == ages[flip] + 50
    assert md["sigma"][500] > 0                                   # noise floor sane
