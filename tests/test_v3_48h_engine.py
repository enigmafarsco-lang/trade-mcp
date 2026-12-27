"""Tests for the independent V3-48H-CAP Studio engine (hash lock + config)."""

from __future__ import annotations

import numpy as np

from trade_mcp.v2_prereg_engine import HASH_V2
from trade_mcp.v3_48h_engine import (
    EXPECTED_HASH_V3,
    HASH_V3,
    V3_48H_CONFIG,
    run_v3_48h_engine,
)


def test_v3_hash_lock_distinct_from_frozen_v2():
    assert HASH_V3 == EXPECTED_HASH_V3
    assert len(HASH_V3) == 64
    assert HASH_V3 != HASH_V2
    assert V3_48H_CONFIG["caps"]["max_basket_hold_sec"] == 48 * 3600
    assert V3_48H_CONFIG["caps"]["weekend_flatten_hour_utc"] == 16
    assert V3_48H_CONFIG["gov"]["kill_pf_legs"] is None
    assert V3_48H_CONFIG["gov"]["dd_kill"] == -15000.0


def test_v3_engine_synthetic_short_stream():
    ts = np.arange(1780000000, 1780000000 + 500, dtype=np.int64)
    px = np.full(len(ts), 3000.0)
    rows = list(zip(ts.tolist(), (px - 0.3).tolist(), (px + 0.3).tolist(), strict=True))
    res = run_v3_48h_engine(rows, arm="A", lot=0.01)
    assert res["config_hash"] == HASH_V3
    assert res["engine"] == "V3-48H-CAP"
    assert res["verdict"] == "INSUFFICIENT_DATA"
