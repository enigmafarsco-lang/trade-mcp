"""Multi-engine research harness: classifier, engine registry, combo preset.

Pins the contracts the Persian multi-engine work relies on:
- the causal regime classifier labels flat series RANGE and bursts JUMP,
- every registered engine builds valid replay kwargs and runs on synthetic
  ticks without raising,
- the committed combo preset enables tick+cross+cfar streams only.
"""
from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "presets"


def _load_research():
    spec = importlib.util.spec_from_file_location(
        "multi_engine_research_test", ROOT / "scripts" / "multi_engine_research.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_classify_labels():
    me = _load_research()
    flat = dict(r60=0.1, r300=0.2, r900=0.3, r1800=0.5, r3600=0.4, stack=0.2, eff900=0.01)
    assert me.classify(flat) == "RANGE"
    jump = dict(r60=2.5, r300=4.0, r900=6.0, r1800=8.0, r3600=10.0, stack=3.0, eff900=0.05)
    assert me.classify(jump) == "UP_JUMP"
    fast = dict(r60=0.8, r300=2.5, r900=6.0, r1800=5.0, r3600=7.0, stack=2.0, eff900=0.05)
    assert me.classify(fast) == "UP_FAST"
    slow = dict(r60=0.2, r300=0.6, r900=1.5, r1800=3.0, r3600=8.0, stack=1.0, eff900=0.06)
    assert me.classify(slow) == "UP_SLOW"
    down_jump = dict(r60=-2.5, r300=-4.0, r900=-6.0, r1800=-8.0, r3600=-10.0, stack=-3.0, eff900=0.05)
    assert me.classify(down_jump) == "DOWN_JUMP"


def test_regime_series_on_synthetic():
    from trade_mcp.candle_replay import Tick

    me = _load_research()
    # steady up-drift with tiny wiggle -> trend labels; flat -> RANGE
    up_mids = [4000.0 + 0.01 * i + 0.05 * math.sin(i / 7.0) for i in range(20000)]
    pre, apre = me._prefix(up_mids)
    idxs, labels = me.regime_series(up_mids, pre, apre)
    assert idxs and labels
    assert any(lab.startswith("UP_") for lab in labels)

    flat_mids = [4000.0 + 0.02 * math.sin(i / 3.0) for i in range(20000)]
    pre, apre = me._prefix(flat_mids)
    _idxs, labels = me.regime_series(flat_mids, pre, apre)
    assert labels.count("RANGE") >= len(labels) // 2


def test_engine_registry_and_kwargs():
    me = _load_research()
    names = [e["name"] for e in me.ENGINES]
    assert len(names) == len(set(names)) == 11
    for required in ("slow_balanced", "grad1000_slow", "grad1000_burst60",
                     "gradsum260", "fast_trend", "jump_momentum",
                     "cfar600_trend", "cfar300_fast", "cfar120_jump"):
        assert required in names
    for e in me.ENGINES:
        kw = me.engine_kwargs(e)
        # cross engines never need thresholds; band engines must carry entry>exit
        if e["kind"] == "cfar_band":
            assert kw["cfar_diff_threshold"] > kw["cfar_exit_diff_threshold"] > 0
        else:
            assert kw["cross_mode"] is True
            assert kw["ma_exit_period"] != kw["ma_period"]


def test_engines_run_on_synthetic_ticks():
    from trade_mcp.candle_replay import Tick

    me = _load_research()
    ticks = []
    px = 4000.0
    for i in range(6000):
        px += 0.004 * math.sin(i / 500.0) + (0.01 if 2000 < i < 4000 else -0.002)
        ticks.append(Tick(ts=float(i), bid=px - 0.3, ask=px + 0.3))
    for e in me.ENGINES:
        trades = me.run_engine_on_ticks(e, ticks)
        assert isinstance(trades, list)
        for t in trades:
            assert "net_usd" in t and "entry_ts" in t


def test_combo_preset_enables_three_streams():
    doc = json.loads((PRESETS / "settings-multi-engine-combo.json").read_text(encoding="utf-8"))
    s = doc["settings"]
    assert s["tick_enabled"] is True
    assert s["cross_enabled"] is True
    assert s["cfar_enabled"] is True
    assert s["speed_enabled"] is False
    assert s["same_enabled"] is False
    assert s["speed_settings"] is None
    assert s["same_settings"] is None
    # tick stream = cfar600_trend (Setting-A style band engine)
    assert s["cfar_window"] == 600 and s["cfar_guard"] == 30 and s["cfar_alpha"] == 0.2
    assert s["cfar_diff_threshold"] == 3.0 and s["cfar_exit_diff_threshold"] == 1.0
    assert s["slope_mode"] == "ma" and s["signal_source"] == "ma"
    assert s["ma_period"] == 180 and s["ma_exit_period"] == 600
    assert s["ma_grad_min"] == 2.5
    # cross stream = slow_balanced, cfar stream = gradsum260
    assert s["cross_settings"]["ma_period"] == 180
    assert s["cross_settings"]["ma_exit_period"] == 1200
    assert s["cfar_settings"]["grad_sum_threshold"] == 260
