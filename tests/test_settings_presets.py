"""Committed settings presets must load through the UI schema and parse cleanly.

The presets in ``presets/`` are meant to be loaded with the «بارگذاری ستینگ»
button (``applySettings`` in candle_replay.html). Each file enables exactly one
trading stream. These tests pin that contract without running a full replay.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRESETS = ROOT / "presets"
HTML = ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html"


def _load_studio():
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio_preset_test", ROOT / "scripts" / "candle_replay_studio.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _preset(name: str) -> dict:
    doc = json.loads((PRESETS / name).read_text(encoding="utf-8"))
    assert isinstance(doc.get("settings"), dict)
    return doc["settings"]


def test_cross_preset_enables_only_cross_stream():
    s = _preset("settings-cross-180-1200-balanced.json")
    assert s["tick_enabled"] is False
    assert s["speed_enabled"] is False
    assert s["same_enabled"] is False
    assert s["cfar_enabled"] is False
    assert s["cross_enabled"] is True
    assert s["speed_settings"] is None
    assert s["same_settings"] is None
    assert s["cfar_settings"] is None
    cr = s["cross_settings"]
    assert cr["cross_mode"] is True
    assert cr["ma_period"] == 180
    assert cr["ma_exit_period"] == 1200
    assert cr["direction_lookback_ticks"] == 180
    assert cr["ma_exit_grad_lookback"] == 900
    assert cr["ma_grad_min"] == 1.5
    assert cr["ma_grad_max"] == 5.0
    assert cr["ma_diff_min"] == 1.5
    assert cr["ma_dir_align_entry"] is True
    assert cr["stop_loss_usd"] == 15


def test_cfar_presets_enable_only_cfar_stream():
    for name, thr in (
        ("settings-cfar-gradsum-200.json", 200),
        ("settings-cfar-gradsum-320.json", 320),
    ):
        s = _preset(name)
        assert s["tick_enabled"] is False
        assert s["cross_enabled"] is False
        assert s["speed_enabled"] is False
        assert s["same_enabled"] is False
        assert s["cfar_enabled"] is True
        assert s["cross_settings"] is None
        cf = s["cfar_settings"]
        assert cf["cross_mode"] is True
        assert cf["ma_period"] == 120
        assert cf["ma_exit_period"] == 1800
        assert cf["direction_lookback_ticks"] == 180
        assert cf["ma_exit_grad_lookback"] == 900
        assert cf["grad_avg_n"] == 60
        assert cf["grad_sum_points"] == 60
        assert cf["grad_sum_threshold"] == thr
        assert cf["ma_dir_align_entry"] is True
        assert cf["stop_loss_usd"] == 8


def test_cross_preset_parses_through_studio_pipeline():
    from trade_mcp.candle_replay import _tick_stream_kwargs

    studio = _load_studio()
    cr = _preset("settings-cross-180-1200-balanced.json")["cross_settings"]
    kw = _tick_stream_kwargs(studio._parse_settings(cr))
    assert kw["cross_mode"] is True
    assert kw["ma_period"] == 180
    assert kw["ma_exit_period"] == 1200
    assert kw["ma_grad_min"] == 1.5
    assert kw["ma_grad_max"] == 5.0
    assert kw["ma_diff_min"] == 1.5
    assert kw["ma_dir_align_entry"] is True
    assert kw["stop_loss_usd"] == 15.0


def test_html_stats_summary_and_settings_load_fixes_present():
    html = HTML.read_text(encoding="utf-8")
    # آمار pane summary box + combined-stream win%/PF in the summary strip
    assert 'id="statsSummary"' in html
    assert "خلاصهٔ آمار همهٔ معامله‌ها" in html
    assert "درصد برد" in html
    assert "سود خالص" in html
    assert "سود کلی" in html
    # applySettings honours tick_enabled and the cross/CFAR blocks are not
    # accidentally nested inside the same-direction (Sm) block
    assert "s.tick_enabled!=null" in html
    assert "}const cr=s.cross_settings||null;" in html
    assert "if(sm){$('maExitOnSm')" in html
    assert ">بارگذاری ستینگ از فایل</button>" in html
