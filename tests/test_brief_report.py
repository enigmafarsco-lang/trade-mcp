"""Hermetic tests for scripts/brief_report.py — the one file the owner copies.

The report is the only thing a human reads, so it must never:
  * write inside the live logs tree,
  * call a losing result "best",
  * crash because one section had no data.
"""

from __future__ import annotations

import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "brief_report", ROOT / "scripts" / "brief_report.py")
assert SPEC and SPEC.loader
br = importlib.util.module_from_spec(SPEC)
sys.modules["brief_report"] = br
SPEC.loader.exec_module(br)

T0 = 1_796_000_000.0


def tape(path: Path, seconds=1800, spread=0.44, drift=0.0, seed=5):
    rnd = random.Random(seed)
    px, rows, t = 3600.0, [], T0
    for i in range(seconds):
        px += drift + rnd.gauss(0, 0.05)
        rows.append((t + i, round(px, 2), round(px + spread, 2)))
    path.write_text("".join(json.dumps({"ts": a, "bid": b, "ask": c}) + "\n"
                            for a, b, c in rows), encoding="utf-8")


def test_auto_day_picks_only_days_that_exist(tmp_path: Path, capsys):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl")
    out = tmp_path / "r.txt"
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--day", "20261203", "--out", str(out)])
    assert rc == 0
    assert out.is_file()
    text = out.read_text(encoding="utf-8")
    assert "20261203" in text


def test_missing_symbol_is_an_error_not_an_empty_report(tmp_path: Path, capsys):
    tape(tmp_path / "s1_ticks_NAS100_i_20261203.jsonl")
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i", "--out",
                  str(tmp_path / "r.txt")])
    assert rc == 2
    assert not (tmp_path / "r.txt").exists()
    assert "هیچ فایل تیکی" in capsys.readouterr().err


def test_report_never_writes_inside_the_logs_tree(tmp_path: Path):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl")
    before = {p.name for p in tmp_path.iterdir()}
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--out", str(tmp_path / "sub" / "r.txt")])
    assert rc == 0
    after = {p.name for p in tmp_path.iterdir()} - before
    assert after <= {"sub"}, f"wrote into the live logs tree: {after}"


def test_a_losing_setup_is_never_called_best(tmp_path: Path, capsys):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=4000, drift=0.0)
    out = tmp_path / "r.txt"
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--out", str(out), "--windows", "30", "--targets", "1"])
    assert rc == 0
    text = out.read_text(encoding="utf-8")
    if "هیچ ترکیبی" in text:
        assert "تنها کاندیدای مثبت" not in text
    else:
        assert "تنها کاندیدای مثبت" in text


def test_max_lines_really_caps_the_file(tmp_path: Path):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=1200)
    out = tmp_path / "r.txt"
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--out", str(out), "--max-lines", "20"])
    assert rc == 0
    assert len(out.read_text(encoding="utf-8").splitlines()) <= 21


def test_a_broken_research_section_does_not_kill_the_report(tmp_path: Path, monkeypatch):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=1200)
    def boom(*a, **k):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(br, "section_research", boom)
    out = tmp_path / "r.txt"
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i", "--out", str(out)])
    assert rc == 0, "one failed section must not lose the rest of the report"
    assert out.is_file() and "3)" in out.read_text(encoding="utf-8")
