import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("scr", ROOT / "scripts" / "studio_replay_compare.py")
scr = importlib.util.module_from_spec(spec)
sys.modules["scr"] = scr
spec.loader.exec_module(scr)


def test_missing_studio_checkout_fails_with_a_clear_message(tmp_path):
    with pytest.raises(SystemExit) as exc:
        scr.load_studio(str(tmp_path / "nope"))
    assert "studio checkout not found" in str(exc.value)


def test_summary_counts_net_and_win_rate_per_trade():
    trades = [{"net_pnl_usd": 4.0, "hold_seconds": 60.0}, {"net_pnl_usd": -2.0, "hold_seconds": 120.0},
              {"net_pnl_usd": -2.0, "hold_seconds": 90.0}]
    s = scr.summarize(trades)
    assert s["trades"] == 3 and s["net_usd"] == 0.0 and s["win_pct"] == 33.33
    assert s["median_hold_s"] == 90.0
    assert scr.summarize([])["net_per_trade"] is None


@pytest.mark.skipif(not os.environ.get("STUDIO_SRC"), reason="set STUDIO_SRC to a studio checkout to run")
def test_replay_runs_on_a_demo_tape(tmp_path):
    tapes = tmp_path / "tapes"
    tapes.mkdir()
    wr_spec = importlib.util.spec_from_file_location("wr", ROOT / "scripts" / "m1_wave_rider_offline.py")
    wr = importlib.util.module_from_spec(wr_spec)
    sys.modules["wr"] = wr
    wr_spec.loader.exec_module(wr)
    from datetime import date
    wr.build_demo(tapes, date(2026, 12, 1))
    out = tmp_path / "studio.json"
    assert scr.main(["--studio", os.environ["STUDIO_SRC"], "--logs-dir", str(tapes), "--days", "2026-12-01",
                     "--out", str(out)]) == 0
    assert out.exists()


def test_stress_tape_widens_each_round_trip_by_k_spreads(tmp_path):
    src = tmp_path / "in.jsonl"
    src.write_text('{"ts": 100.0, "bid": 2000.0, "ask": 2000.4, "clock": 7}\n'
                   '{"ts": 101.0, "bid": 2000.1}\n', encoding="utf-8")
    dst = tmp_path / "out.jsonl"
    scr.stress_tape(src, dst, 1.0)
    rows = [json.loads(x) for x in dst.read_text(encoding="utf-8").splitlines()]
    assert abs((rows[0]["ask"] - rows[0]["bid"]) - 0.8) < 1e-9  # spread doubled: 0.4 -> 0.8 (one extra spread)
    assert rows[0]["clock"] == 7  # other fields are kept
    assert rows[1] == {"ts": 101.0, "bid": 2000.1}  # a row without an ask passes through unchanged
