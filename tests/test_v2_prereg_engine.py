"""Offline tests for the FROZEN_V2 engine integrated into the Candle Replay Studio tab."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "forward_test"))

import frozen_config_v2 as fc2  # noqa: E402

from trade_mcp import v2_prereg_engine as eng  # noqa: E402


def test_frozen_v2_hash_matches_preregistration() -> None:
    assert eng.HASH_V2 == fc2.HASH_V2 == eng.EXPECTED_HASH_V2
    digest = hashlib.sha256(json.dumps(eng.FROZEN_V2, sort_keys=True).encode()).hexdigest()
    assert digest == eng.HASH_V2
    assert eng.FROZEN_V2 == fc2.FROZEN_V2
    assert eng.PIP == 0.1 and eng.USD_PIP_LOT == 10.0
    assert eng.COST_USD_PER_LOT == 20.0
    assert eng.FROZEN_V2["arm_B"]["delta_pips"] == 50.0  # 50 pips = $5.00 move


def test_gate_and_gs_generator_causal() -> None:
    assert eng._admit("BUY", [], "BEAR") is True
    assert eng._admit("SELL", [], "BULL") is True
    assert eng._admit("BUY", [], "BULL") is False  # aligned always reject
    assert eng._admit("BUY", [], "FLAT") is False  # FLAT reject
    assert eng._admit("SELL", ["BUY"], "BULL") is False  # no new dir while open
    assert eng._admit("BUY", ["BUY"], "BEAR") is True  # add-on counter H1 & n_same>=1
    assert eng._admit("SELL", ["SELL"], "BULL") is True


def test_engine_on_synthetic_warmup_and_trend() -> None:
    n = 2100
    mid = [4000.0 + 0.01 * i for i in range(n)]
    rows = [(1793574000.0 + i, p - 0.075, p + 0.075) for i, p in enumerate(mid)]
    res = eng.run_frozen_v2_engine(rows, arm="A", lot=0.01)
    assert res["config_hash"] == eng.HASH_V2
    assert res["verdict"] == "RUNNING"
    assert res["summary"]["net_usd"] >= 0.0
    assert res["summary"]["n_legs"] >= 0


def test_studio_html_tab_and_endpoint() -> None:
    html = (ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html").read_text(encoding="utf-8")
    assert 'data-tab="paneV2"' in html and 'id="paneV2"' in html
    assert 'id="v2Title"' in html  # visible engine name inside the tab
    assert "id:'frozen_v2_gold'" in html  # motor card / sub-tab name in Motors tab
    defs = html[html.index("const MOTOR_DEFS=["):html.index("const DAY_GATE_FIELDS=")]
    assert defs.count("enabled:true") == 1  # only our frozen v2 motor is enabled
    assert defs.count("enabled:false") == 9
    assert "تنها موتور فعال" in html  # stats scoped to our motor only
    assert "خلاصهٔ آمار موتور قفل‌شدهٔ v2.0" in html
    assert "'/api/v2-engine'" in html
    from trade_mcp.motors import _RUNNERS
    assert "frozen_v2_gold" in _RUNNERS
    from trade_mcp.motors import _norm_ticks, _resample_1s
    mid = [4000.0 + 0.01 * i for i in range(2100)]
    rows = _resample_1s(_norm_ticks([(1793574000.0 + i, p - 0.075, p + 0.075)
                                     for i, p in enumerate(mid)]))
    trades, funnel = _RUNNERS["frozen_v2_gold"](rows, {"arm": "B", "lot": 0.01}, 100.0)
    assert funnel["baskets"] >= 0
    for t in trades:
        assert t["reason"] in ("v2_limit_arm", "data_end", "v2_kill")
        assert t["_motor"] == "FROZEN_V2/B"
    assert "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa" in html


def test_picker_ma1_gradient_params_are_draw_only() -> None:
    """Three MA1/gradient controls sit under the arm field of frozen_v2_gold, drawing only."""
    html = (ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html").read_text(encoding="utf-8")
    defs = html[html.index("const MOTOR_DEFS=["):html.index("const DAY_GATE_FIELDS=")]
    v2 = defs[defs.index("id:'frozen_v2_gold'"):defs.index("id:'phase10_amir_gs'")]
    # placed right after the arm (بازو) field, before lot
    arm_at = v2.index("'بازو (A=ICDF δ / B=۵۰ پیپ)'")
    lot_at = v2.index("'لات'")
    for label, key, default in (
        ("پنجرهٔ MA1 (میانگیرگیری)", "maNSpk", 20),
        ("تعداد نقاط برای گرادیان‌گیری MA1 (G)", "ctDirNSpk", 5),
        ("تعداد نقاط میانگیری (متوسط گرادیان MA1)", "gradAvgNSpk", 50),
    ):
        assert label in v2
        assert f"['{key}'," in v2
        assert f",{default},'disp']" in v2
        assert arm_at < v2.index(f"['{key}',") < lot_at
        # chart reads the motor-card input (mtr_frozen_v2_gold_<key>)
        assert f"mtr_frozen_v2_gold_{key}" in html[
            html.index("function drawTickChart"):html.index("function drawSpeedChart")
        ]
    # display-only: collectMotors skips 'disp' fields, so they never reach the engine
    assert "if(kind==='disp')return;" in html
    # and they are not part of the core trading settings payload either
    core = html[html.index("const core={"):html.index("core.speed_settings=")]
    for key in ("maNSpk", "ctDirNSpk", "gradAvgNSpk"):
        assert key not in core
    assert "نمایش متوسط گرادیان MA1" in html
    studio = (ROOT / "scripts" / "candle_replay_studio.py").read_text(encoding="utf-8")
    assert 'path.path == "/api/v2-engine"' in studio
    assert "run_frozen_v2_segments" in studio


def test_v2_prereg_engine_rejects_bad_arm() -> None:
    with pytest.raises(ValueError):
        eng.run_frozen_v2_engine([], arm="C")
