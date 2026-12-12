"""When the header says "EA: connected 1.02" and the clock says "نامعلوم".

The Studio prints two facts next to each other (2026-12-12):

    EA: connected 1.02
    clocks: UTC … | تهران … | بروکر نامعلوم UTC?

They come from different tests: ``ea_connected`` is the fresh heartbeat, the
broker clock needs ``server_epoch`` — from status.json, or from a ping answer.
A build older than v1.02 writes neither, so the honest output is "نامعلوم",
and the operator must be able to see WHICH of the four causes it is:

  1 no status.json at all        -> the EA is not on a chart
  2 status.json but stale        -> terminal closed
  3 fresh, no server_epoch       -> old build (no v1.02 field)
  4 ping written but unanswered  -> the EA is not draining in/

``scripts/ea_dump`` prints the file and one real ping for the operator;
these tests lock the branch each cause takes.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import ea_dump as E  # noqa: E402


def _status(files: Path, **fields) -> Path:
    f = files / "trade-mcp"
    f.mkdir(parents=True, exist_ok=True)
    (f / "status.json").write_text(json.dumps(fields), encoding="utf-8")
    return f


def test_missing_status_says_the_ea_is_not_on_a_chart(tmp_path):
    d = E.dump(tmp_path)
    assert d["status"] is None
    assert any("not attached" in line for line in E.verdict(d, None))


def test_fresh_status_is_not_reported_as_stale(tmp_path):
    """age 0 is fresh: the first version of this line said the opposite."""
    _status(tmp_path, alive=True, version="1.02", server_epoch=time.time() + 7200)
    d = E.dump(tmp_path)
    assert d["status_age_seconds"] < 8
    text = " ".join(E.verdict(d, None))
    assert "fresh" in text and "stopped writing" not in text


def test_a_stale_heartbeat_names_the_closed_terminal(tmp_path):
    _status(tmp_path, alive=True, version="1.02")
    old = time.time() - 900
    import os
    os.utime(tmp_path / "trade-mcp" / "status.json", (old, old))
    d = E.dump(tmp_path)
    text = " ".join(E.verdict(d, None))
    assert "stopped writing" in text


def test_a_build_without_server_epoch_is_named_as_the_build(tmp_path):
    _status(tmp_path, alive=True, version="1.01", updated_at=int(time.time()))
    d = E.dump(tmp_path)
    text = " ".join(E.verdict(d, None))
    assert "NO server_epoch" in text and "نامعلوم" in text


def test_the_server_epoch_is_printed_as_utc_with_its_offset(tmp_path):
    now = time.time()
    _status(tmp_path, alive=True, server_epoch=now + 7200)
    d = E.dump(tmp_path)
    assert d["server_epoch_utc"].endswith("+00:00")
    assert 1.9 < d["server_offset_measured_hours"] < 2.1


def test_an_unanswered_ping_names_the_inbox(tmp_path):
    p = E.ping(tmp_path) if False else {"answer_missing": True}
    lines = E.verdict({"status": {"alive": True}, "status_age_seconds": 1.0}, p)
    assert any("not reading in/" in line for line in lines)


def test_an_ok_ping_but_no_epoch_is_a_build_problem(tmp_path):
    lines = E.verdict({"status": {"alive": True}, "status_age_seconds": 1.0},
                      {"answer": {"pong": True}})
    text = " ".join(lines)
    assert "healthy" in text and "old" in text


def test_a_half_written_status_file_is_reported_not_hidden(tmp_path):
    f = tmp_path / "trade-mcp"
    f.mkdir(parents=True)
    (f / "status.json").write_text('{"alive": true, "vers', encoding="utf-8")
    d = E.dump(tmp_path)
    assert d["status"] is None
    assert "not valid JSON" in d["status_raw_tail"] or "empty" in d["status_raw_tail"]


def test_dotless_wrapper_exists_for_the_same_reason_as_the_others():
    assert (ROOT / "scripts" / "ea_dump").is_file()
    assert "ea_dump.py" in (ROOT / "scripts" / "ea_dump").read_text(encoding="utf-8")


def test_a_ping_that_answered_is_never_called_unanswered():
    """The contradiction in one screen: {'pong': True} next to "NO answer file".

    FileBridge.request sweeps out/ when it starts, so the file it just read can
    be gone by the time the dump looks for it. The flag must come from the
    round-trip, not from a later stat (2026-12-12).
    """
    p = {"ok": True, "answered": True, "answer": {"pong": True, "epoch": 1},
         "answer_path": "/x/out/gone.json"}
    lines = E.verdict({"status": {"alive": True}, "status_age_seconds": 1.0}, p)
    text = " ".join(lines)
    assert "not reading in/" not in text
    assert "healthy" in text


def test_the_ping_offset_is_printed_in_the_verdict():
    p = {"answered": True, "answer": {"pong": True, "epoch": 1,
                                      "server_offset_seconds": 7200,
                                      "server_time": "2026.12.12 14:53:21",
                                      "utc_time": "2026.12.12 12:53:22"}}
    text = " ".join(E.verdict({"status": {"alive": True}, "status_age_seconds": 1}, p))
    assert "+2.00h" in text


def test_the_install_dir_is_read_from_the_running_terminal(monkeypatch, tmp_path):
    """The operator pasted `ls` of .../MetaTrader 5 and asked if that is enough.

    It is: /proc/<pid>/exe names the running terminal's directory, so its
    MQL5/Files is the one in use — no search, no guess.
    """
    exe = tmp_path / "MetaTrader 5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    (exe.parent / "MQL5" / "Files").mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(E.subprocess, "run",
                        lambda *a, **k: type("R", (), {"stdout": "4242\n"})())
    monkeypatch.setattr(E.os, "readlink",
                        lambda p: str(exe) if str(p).endswith("/exe") else str(exe.parent))
    inst = E.terminal_install()
    assert inst["pid"] == 4242
    assert inst["install"] == str(exe.parent)
    assert inst["data_dir"] == str(exe.parent / "MQL5" / "Files")
