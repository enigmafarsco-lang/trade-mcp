"""Loss models v2: cluster assignment, demote/block, early exit, pair blocker."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_models():
    spec = importlib.util.spec_from_file_location(
        "shape_loss_models_test", ROOT / "scripts" / "shape_loss_models.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_assign_cluster_nearest_centroid():
    slm = _load_models()
    cents = [[0.0, 0.0], [10.0, 10.0]]
    assert slm.assign_cluster([1.0, 1.0], cents) == 0
    assert slm.assign_cluster([9.0, 9.0], cents) == 1


def test_cluster_block_and_demote():
    slm = _load_models()
    trades = [
        {"pnl": -4.0, "feats": {"x": 9.0}, "loss_cluster": 1},
        {"pnl": 6.0, "feats": {"x": 0.0}, "loss_cluster": 1},
        {"pnl": -2.0, "feats": {"x": 9.0}, "loss_cluster": 0},
    ]
    blk = {"feature": "x", "direction": ">=", "threshold": 5.0}
    blocked = slm.apply_cluster_method(trades, "block", {1: blk})
    assert [t["pnl"] for t in blocked] == [6.0, -2.0]     # only cluster-1 hit removed
    demoted = slm.apply_cluster_method(trades, "demote", {1: blk})
    assert demoted[0]["pnl"] == -1.0 and demoted[1]["pnl"] == 6.0


def test_early_exit_adverse_only():
    slm = _load_models()
    mid = [100.0] * 60
    mid[15] = 96.0                      # adverse dip at entry+15 for a long
    trades = [{"entry_j": 0, "exit_j": 50, "entry": 100.0, "exit": 105.0,
               "pnl": 4.7, "rng": 4.0, "reason": "TRAIL"}]
    out = slm.apply_early_exit(trades, mid, 1, delta_samp=15, thr_mult=0.5)
    assert out[0]["reason"] == "EARLY" and out[0]["exit_j"] == 15
    assert out[0]["pnl"] == -4.3        # (96-100) - 0.30 cost
    mid2 = [100.0] * 60
    mid2[15] = 103.0                    # favorable -> untouched
    out2 = slm.apply_early_exit(trades, mid2, 1, delta_samp=15, thr_mult=0.5)
    assert out2[0]["reason"] == "TRAIL" and out2[0]["pnl"] == 4.7


def test_mine_pair_blocker_needs_both_charts():
    slm = _load_models()
    losers = [{"pnl": -2.0, "feats": {"x": 8.0, "y": 8.0}} for _ in range(30)]
    winners = ([{"pnl": 3.0, "feats": {"x": 8.0, "y": 1.0}} for _ in range(20)]
               + [{"pnl": 3.0, "feats": {"x": 1.0, "y": 8.0}} for _ in range(20)]
               + [{"pnl": 3.0, "feats": {"x": 1.0, "y": 1.0}} for _ in range(60)])
    pb = slm.mine_pair_blocker(losers, winners)
    assert pb is not None
    feats_used = {b["feature"] for b in pb["pair"]}
    assert feats_used == {"x", "y"}
    assert slm.pair_blocked({"x": 9.0, "y": 9.0}, pb)
    assert not slm.pair_blocked({"x": 9.0, "y": 0.0}, pb)
