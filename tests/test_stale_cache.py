"""The exact failure that produced wrong gold numbers on his machine.

His output had two lines that could not both be true:

    stage 2:  XAUUSD_i  58 files  20261125..20261203     (9 days of ticks)
    stage 4:  XAUUSD_i  already exists (5,666 bars)      (3.9 days)

Stage 4 skipped gold because a file already existed, so every gold number
was computed on bars built before the parser fix, from a fraction of the
data. These tests pin the two things that caused it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pipeline", ROOT / "scripts" / "pipeline.py")
assert SPEC and SPEC.loader
pl = importlib.util.module_from_spec(SPEC)
sys.modules["pipeline"] = pl
SPEC.loader.exec_module(pl)


def write_ticks(path: Path, start: float = 1796000000.0, n_sec: int = 400):
    px = 3600.0
    with open(path, "w") as fh:
        for i in range(n_sec * 3):
            px += 0.01
            fh.write(json.dumps({"ts": start + i / 3.0,
                                 "bid": px - 0.21, "ask": px + 0.21}) + "\n")


def test_bars_are_rebuilt_when_the_inputs_change(tmp_path, monkeypatch):
    """Touching an input must invalidate the cached bars.

    This is the whole bug: a file that merely exists was treated as current.
    """
    monkeypatch.setattr(pl, "RAW", tmp_path / "raw")
    monkeypatch.setattr(pl, "M1", tmp_path / "m1")
    monkeypatch.setattr(pl, "OUT", tmp_path / "out")
    (tmp_path / "raw").mkdir()
    (tmp_path / "m1").mkdir()

    f = tmp_path / "raw" / "s1_ticks_XAUUSD_i_20260101.jsonl"
    write_ticks(f)

    bars_out = tmp_path / "m1" / "XAUUSD_i_m1.jsonl"
    assert pl._stale(bars_out, [f]) is True        # nothing built yet

    bars, spread = pl._aggregate([f])
    bars_out.write_text("\n".join('{"ts":0,"open":1,"high":1,"low":1,"close":1}'
                                  for _ in range(3)) + "\n")
    bars_out.with_suffix(".fp").write_text(pl._fingerprint([f]))
    assert pl._stale(bars_out, [f]) is False       # matches the inputs

    # now change an input: the cache must be recognised as stale
    time.sleep(0.01)
    with open(f, "a") as fh:
        fh.write(json.dumps({"ts": 1796009999, "bid": 1.0, "ask": 2.0}) + "\n")
    assert pl._stale(bars_out, [f]) is True


def test_missing_fingerprint_counts_as_stale(tmp_path):
    """Bars from an older version have no fingerprint. They must not be trusted."""
    out = tmp_path / "X" / "XAUUSD_i_m1.jsonl"
    out.parent.mkdir()
    out.write_text("x\n")
    assert pl._stale(out, []) is True


def test_orphans_are_deleted(tmp_path, monkeypatch):
    """A symbol that no longer exists must not survive in data/m1.

    Twenty such files were tested on his machine, each printing
    'spread not found' for an instrument that had already been merged away.
    """
    monkeypatch.setattr(pl, "M1", tmp_path)
    (tmp_path / "XAUUSD_i_m1.jsonl").write_text("keep\n")
    (tmp_path / "XAUUSD_i_spread.txt").write_text("0.42")
    (tmp_path / "XAUUSD_i_20261125T151317Z_m1.jsonl").write_text("dead\n")
    (tmp_path / "XAUUSD_i_20261125T151317Z_spread.txt").write_text("0.44")

    dead = pl._clean_orphans({"XAUUSD_i"})
    names = {d.name for d in dead}
    assert "XAUUSD_i_20261125T151317Z_m1.jsonl" in names
    assert "XAUUSD_i_20261125T151317Z_spread.txt" in names
    assert (tmp_path / "XAUUSD_i_m1.jsonl").exists()
    assert not (tmp_path / "XAUUSD_i_20261125T151317Z_m1.jsonl").exists()
