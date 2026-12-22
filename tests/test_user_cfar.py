"""User CFAR replay: exact vc-jooon4 settings mapping + synthetic day run."""
from __future__ import annotations

import importlib.util
import json
import math
import pickle
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_user_cfar_test", ROOT / "scripts" / "shape_user_cfar.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_vcjooon4_settings_are_exact():
    suc = _load()
    cf = suc.load_cfar_settings(ROOT / "presets" / "cfar-user" / "settings-cfar-vcjooon4-only.json")
    kw = suc.engine_kwargs(cf)
    assert kw["ma_period"] == 850 and kw["ma_exit_period"] == 5000
    assert kw["direction_lookback_ticks"] == 4 and kw["ma_exit_grad_lookback"] == 200
    assert kw["grad_avg_n"] == 4 and kw["grad_sum_points"] == 1000
    assert kw["grad_sum_threshold"] == 1300.0 and kw["grad_sum_acc_on"] is True
    assert kw["grad4_threshold"] == 250.0 and kw["grad4_sum_points"] == 1000
    assert kw["cross_mode"] is True and kw["lot"] == 0.1
    # CFAR1/CFAR2 are settings-display in this engine snapshot, never passed in
    assert "cfar1_window" not in kw and "cfar2_alpha" not in kw
    assert "cfar1_window" in suc.DISPLAY_ONLY_KEYS


def test_synthetic_day_replay_produces_trades(tmp_path):
    suc = _load()
    cf = suc.load_cfar_settings(ROOT / "presets" / "cfar-user" / "settings-cfar-vcjooon4-only.json")
    cf.update(ma_period=20, ma_exit_period=100, ma_exit_grad_lookback=20,
              grad_sum_points=50, grad_sum_threshold=5.0,
              grad4_sum_points=50, grad4_threshold=2.0)
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps({"settings": {"cfar_settings": cf}}), encoding="utf-8")

    ticks, ts, price = [], 1790000000.0, 0.0
    for start, step, n in ((120.0, -0.08, 400), (88.0, 0.09, 600), (142.0, -0.09, 600)):
        for i in range(n):
            price = start + step * i + 0.05 * math.sin(i * 0.9)
            ticks.append((ts, price - 0.05, price + 0.05))
            ts += 1
    tp = tmp_path / "t.pkl"
    tp.write_bytes(pickle.dumps(ticks))

    out = suc.run(str(sp), [str(tp)], [])
    assert out["summary"]["n"] >= 1
    assert out["trades"][0]["side"] in ("buy", "sell")
    assert "cfar1_window" in out["display_only_keys_in_settings"]


def test_engine_kwargs_match_studio_mapping():
    """shape_user_cfar must feed replay_tick_stream exactly what the studio
    feeds it for the same cfar_settings (minus cfar_thresholds, which is
    None and unused in cross_mode)."""
    suc = _load()
    spec = importlib.util.spec_from_file_location(
        "studio_for_mapping", ROOT / "scripts" / "candle_replay_studio.py"
    )
    studio = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(studio)
    from trade_mcp.candle_replay import _tick_stream_kwargs

    for rel in ("vc-jooon4-userday-sep18_nov06.json", "vc-jooon35.json"):
        cf = suc.load_cfar_settings(ROOT / "presets" / "cfar-user" / rel)
        studio_kw = _tick_stream_kwargs(studio._parse_settings(cf))
        mine = suc.engine_kwargs(cf)
        for key, val in mine.items():
            assert studio_kw.get(key) == val, f"{rel}: {key} {studio_kw.get(key)!r} != {val!r}"
