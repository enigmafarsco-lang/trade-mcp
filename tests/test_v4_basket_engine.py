"""V4-BASKET pre-registration lock and P0 parity with V3-48H-CAP."""

from __future__ import annotations

import numpy as np

from forward_test.frozen_config_v4_basket import V4_CONFIG, verify_lock_v4
from forward_test.v4_basket_engine import run_v4_basket_engine
from trade_mcp.v3_48h_engine import run_v3_48h_engine


def test_v4_pre_registration_lock():
    assert len(verify_lock_v4()) == 64
    assert len(V4_CONFIG["grid"]) == 9
    assert V4_CONFIG["pass_criteria"]["n_gt48h_max"] == 0
    assert V4_CONFIG["unchanged_v3"]["caps"]["max_basket_hold_sec"] == 172800


def test_v4_p0_matches_v3_on_synthetic_stream():
    n = 2200
    ts = np.arange(1790000000, 1790000000 + n, dtype=np.int64)
    px = 3000.0 + 0.001 * np.sin(np.linspace(0, 40, n))
    rows = list(zip(ts.tolist(), (px - 0.075).tolist(), (px + 0.075).tolist(), strict=False))
    a = run_v3_48h_engine(rows, arm="A", lot=0.01)
    b = run_v4_basket_engine(rows, arm="A", lot=0.01, cfg=V4_CONFIG["grid"][0])
    assert b["engine"] == "V4-BASKET/P0_V3_BASE"
    assert b["summary"]["n_baskets"] == a["summary"]["n_baskets"]
    assert b["summary"]["n_legs"] == a["summary"]["n_legs"]
    assert b["summary"]["net_usd"] == a["summary"]["net_usd"]


def test_v6_v8_v9_optional_hooks_default_to_v4_parity():
    n = 2200
    ts = np.arange(1790000000, 1790000000 + n, dtype=np.int64)
    px = 3000.0 + 0.001 * np.sin(np.linspace(0, 40, n))
    rows = list(zip(ts.tolist(), (px - 0.075).tolist(), (px + 0.075).tolist(), strict=False))
    cfg = {"id": "LADDER", "step_pips": 15, "max_legs": 6, "lot_mult": 1.0,
           "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False}
    base = run_v4_basket_engine(rows, arm="A", lot=0.01, cfg=cfg)
    same = run_v4_basket_engine(rows, arm="A", lot=0.01, cfg=cfg,
                                pattern_gate=lambda i, side: False,
                                exit_policy={"kind": "FSTOP", "limit_usd": -10000.0},
                                )
    assert same["summary"] == base["summary"]
    assert base["gate_reasons"].get("PYRAMID_ADDON", 0) == 0
    pro = run_v4_basket_engine(rows, arm="A", lot=0.01,
                               cfg={**cfg, "ladder_direction": "PRO"})
    assert pro["summary"]["n_baskets"] == base["summary"]["n_baskets"]
