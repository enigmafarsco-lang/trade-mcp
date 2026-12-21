"""Loss autopsy: blocker mining (user's 1-winner-for-2-losers rule), day counts."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_autopsy():
    spec = importlib.util.spec_from_file_location(
        "shape_loss_autopsy_test", ROOT / "scripts" / "shape_loss_autopsy.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _sample(pnl, x):
    return {"pnl": pnl, "feats": {"x": x, "noise": 0.0}}


def test_mine_blocker_finds_separator():
    sla = _load_autopsy()
    samples = []
    for i in range(40):      # losers all have high x
        samples.append(_sample(-2.0, 10.0 + i * 0.1))
    for i in range(40):      # winners all have low x
        samples.append(_sample(3.0, i * 0.1))
    blk = sla.mine_blocker(samples)
    assert blk is not None
    assert blk["feature"] == "x" and blk["direction"] == ">="
    assert blk["capture"] >= 0.25 and blk["sacrifice"] <= 0.20
    assert blk["ratio"] >= 2.0


def test_mine_blocker_returns_none_when_inseparable():
    sla = _load_autopsy()
    samples = []
    for i in range(60):      # identical distributions -> no blocker can pass
        samples.append(_sample(-2.0 if i % 2 else 3.0, float(i % 7)))
    assert sla.mine_blocker(samples) is None


def test_apply_blocker_and_clean_days():
    sla = _load_autopsy()
    trades = [
        {"pnl": 5.0, "feats": {"x": 0.0}},
        {"pnl": -3.0, "feats": {"x": 9.0}},
        {"pnl": 4.0, "feats": {"x": 1.0}},
    ]
    blk = {"feature": "x", "direction": ">=", "threshold": 5.0}
    kept = sla.apply_blocker(trades, blk)
    assert len(kept) == 2 and all(t["pnl"] > 0 for t in kept)
    assert sla.apply_blocker(trades, None) == trades
    # timestamps: two winners on day1, one loser day2 (epoch seconds, UTC)
    ts = {id(trades[0]): 1790812800.0, id(trades[1]): 1790900000.0, id(trades[2]): 1790812900.0}
    counts = sla.clean_day_counts(trades, lambda t: ts[id(t)])
    assert counts["days"] == 2 and counts["clean_days"] == 1 and counts["days_with_loss"] == 1
