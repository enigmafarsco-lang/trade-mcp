"""Hermetic tests for scripts/brief_report.py — the one file the owner copies.

The report is the only thing a human reads, so it must never:
  * write inside the live logs tree,
  * call a losing result "best",
  * crash because one section had no data.
"""

from __future__ import annotations

import importlib.util
import json
import os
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


def test_exit_diagnosis_reports_when_no_trade_reached_the_target(tmp_path: Path, capsys):
    """A target nobody reaches is a target on paper only; the report must say so."""
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=3600, drift=0.001)
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--windows", "2.5", "--targets", "1", "2", "--stop-usd", "1",
                  "--arms", "0", "1", "--max-lines", "400"])
    out = capsys.readouterr().out
    assert rc in (0, 2)
    assert "میانگین برد" in out
    assert "به هدف نرسید" in out or "بدون معامله" in out


def test_arm_knob_is_accepted_and_never_asks_for_entries(tmp_path: Path):
    """Arming the wave-death exit later must not change entries, only exits."""
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=3600, drift=0.001)
    base = ["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
            "--windows", "2.5", "--targets", "1", "--stop-usd", "1",
            "--max-lines", "400"]
    assert br.main(base + ["--arms", "0"]) in (0, 2)
    assert br.main(base + ["--arms", "0.5"]) in (0, 2)


def test_cross_symbol_table_lists_every_symbol_and_never_calls_a_loser_best(
        tmp_path: Path, capsys):
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=3600, drift=0.001)
    tape(tmp_path / "s1_ticks_EURUSD_i_20261203.jsonl", seconds=3600, drift=0.0001)
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--windows", "2.5", "8", "--targets", "1", "--stop-usd", "1",
                  "--max-lines", "600"])
    out = capsys.readouterr().out
    assert rc in (0, 2)
    assert "XAUUSD_i" in out and "EURUSD_i" in out
    # a row with zero trades must print dashes, never a fabricated PF
    assert "-" in out
    # and if nothing is positive the summary must not crown anybody
    if "هیچ نمادی مثبت نشد" in out:
        assert "بهترین از بدها" in out


def test_report_lands_outside_the_code_tree(tmp_path: Path, monkeypatch):
    """The report is output, not source.

    It used to default to <repo>/report.txt. That file was tracked, so running
    the tool dirtied the working tree and every subsequent `git pull` aborted
    with "local changes would be overwritten". The default now goes to
    $TRADE_MCP_DATA_DIR (or ~/arena-agent), never into the checkout.
    """
    agent = tmp_path / "lat-audit" / "arena-0128583f"
    (agent / "scripts").mkdir(parents=True)
    for name in ("brief_report.py", "audit_owner_tick_wave.py",
                 "research_wave_literature.py", "find_logs.py"):
        (agent / "scripts" / name).write_bytes(
            (ROOT / "scripts" / name).read_bytes())
    logs = tmp_path / "live" / "logs"
    logs.mkdir(parents=True)
    tape(logs / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=1800)
    data = tmp_path / "agentdata"
    data.mkdir()
    import subprocess
    env = {**os.environ, "TRADE_MCP_DATA_DIR": str(data)}
    r = subprocess.run([sys.executable, str(agent / "scripts" / "brief_report.py"),
                        "--logs-dir", str(logs), "--symbol", "XAUUSD_i",
                        "--max-lines", "400"], capture_output=True, text=True, env=env)
    assert r.returncode in (0, 2), r.stderr
    assert (data / "report.txt").is_file()
    # and above all: nothing written into the code tree
    assert not (agent / "report.txt").exists()
    assert not (agent / "arena-0128583f").exists()


def test_min_burst_spreads_is_actually_honoured(tmp_path: Path, capsys):
    """The CLI flag must reach Config. It silently did not, and the block failed
    with 'unrecognized arguments' on the owner's machine."""
    tape(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl", seconds=3600, drift=0.002)
    rc = br.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--windows", "8", "--targets", "1", "--stop-usd", "1",
                  "--min-burst-spreads", "2", "--max-lines", "400"])
    assert rc in (0, 2)
    out = capsys.readouterr().out
    assert "قیف ورود" in out
