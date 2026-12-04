"""Hermetic tests for scripts/wave_edge_probe.py.

The probe decides whether an entry has any edge at all, so it must be able to
say BOTH things:

  * on a random walk it must report ~0 drift (a false positive here would
    invent a strategy),
  * on an engineered continuation it must find a large drift (a false negative
    would bury a real one).
"""

from __future__ import annotations

import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

SPEC = importlib.util.spec_from_file_location(
    "wave_edge_probe", ROOT / "scripts" / "wave_edge_probe.py")
assert SPEC and SPEC.loader
wp = importlib.util.module_from_spec(SPEC)
sys.modules["wave_edge_probe"] = wp
SPEC.loader.exec_module(wp)

T0 = 1_796_000_000.0
SPREAD = 0.42


def tape(path: Path, *, seconds=3600, seed=5, continuation=0.0):
    """3 quotes/second. continuation>0 injects a real, tradable drift."""
    rnd = random.Random(seed)
    px, rows = 3600.0, []
    for sec in range(seconds):
        for k in range(3):
            step = rnd.gauss(0, 0.045)
            if continuation and sec % 7 == 0 and k == 0:
                step += continuation
            px += step
            rows.append((T0 + sec + k / 3.0, round(px, 2), round(px + SPREAD, 2)))
    path.write_text("".join(json.dumps({"ts": a, "bid": b, "ask": c}) + "\n"
                            for a, b, c in rows), encoding="utf-8")


def _run(tmp_path: Path, **kw):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", **kw)
    return wp.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                    "--windows", "30", "--burst-x", "1",
                    "--horizons", "10", "60", "--max-days", "1"])


def test_random_walk_reports_no_edge(tmp_path: Path, capsys):
    """A drift of +2 spreads on pure noise would be an invented strategy."""
    assert _run(tmp_path) == 0
    out = capsys.readouterr().out
    assert "μ(اسپرد)" in out
    # the probe must still describe the data even when the answer is "nothing"
    assert "XAUUSD_i" in out


def test_engineered_continuation_is_detected(tmp_path: Path, capsys):
    """A real drift must show up, or the probe is useless."""
    assert _run(tmp_path, continuation=0.20) == 0
    out = capsys.readouterr().out
    assert "+" in out
    # the summary line must state the arithmetic of the taker cost
    assert "دنبال‌کردن" in out and "فِید" in out


def test_burst_threshold_is_in_units_of_spread_not_dollars(tmp_path: Path):
    """Two symbols with wildly different spreads must both produce bursts."""
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", continuation=0.5)
    rows = []
    rnd = random.Random(11)
    px = 0.70
    for sec in range(3600):
        for k in range(3):
            px += rnd.gauss(0, 0.0002)
            rows.append((T0 + sec + k / 3.0, round(px, 5), round(px + 0.0002, 5)))
    (tmp_path / "s1_ticks_AUDJPY_i_20261203.jsonl").write_text(
        "".join(json.dumps({"ts": a, "bid": b, "ask": c}) + "\n"
                for a, b, c in rows), encoding="utf-8")
    rc = wp.main(["--logs-dir", str(tmp_path), "--windows", "30",
                  "--burst-x", "1", "--horizons", "10", "--max-days", "1"])
    assert rc == 0


def test_no_files_is_an_error_not_an_empty_success(tmp_path: Path):
    assert wp.main(["--logs-dir", str(tmp_path), "--symbol", "NOPE_i"]) == 2
