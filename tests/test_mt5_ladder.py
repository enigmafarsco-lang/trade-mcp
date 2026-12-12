"""The ladder the operator asked for (2026-12-12):

    find the MetaTrader thread -> kill it -> call it two ways -> say why

and then the app-side bug: a Files directory that exists made the heartbeat
endpoint stop at "EA down" and never call ``ensure_terminal_if_closed``, so a
closed terminal was never reopened by the app. These tests lock the order of
the ladder, that a failed launch names a cause, and that the app now asks
"is the terminal gone" even when the Files dir is there.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import mt5_ladder as L  # noqa: E402


# ------------------------------------------------------------------ find/kill
def test_find_reports_the_exe_its_wine_and_its_prefix(monkeypatch, tmp_path):
    exe = tmp_path / "prefix" / "drive_c" / "MT5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setattr(L, "_pgrep", lambda pat: [])
    found = L.find_terminal()
    assert found["exe"] == str(exe) and found["exe_exists"] is True
    assert found["win_prefix_of_exe"] == str(tmp_path / "prefix")
    assert found["processes"] == []


def test_kill_names_every_pid_and_says_when_nothing_was_running(monkeypatch):
    monkeypatch.setattr(L, "_pgrep", lambda pat: [])
    assert L.kill_terminal()["killed"] == []
    assert "no terminal process" in L.kill_terminal()["note"]

    killed: list[int] = []
    monkeypatch.setattr(L, "_pgrep",
                        lambda pat: [{"pid": 4242, "cmdline": "wine terminal64.exe"}]
                        if "terminal64" in pat and not killed else [])
    monkeypatch.setattr(L.os, "kill", lambda pid, sig: killed.append(pid))
    res = L.kill_terminal()
    assert killed == [4242]
    assert res["killed"][0]["pid"] == 4242 and res["killed"][0]["signal"] == "TERM"


def test_dry_run_kill_touches_nothing(monkeypatch):
    monkeypatch.setattr(L, "_pgrep",
                        lambda pat: [{"pid": 7, "cmdline": "terminal.exe"}])
    called: list[int] = []
    monkeypatch.setattr(L.os, "kill", lambda pid, sig: called.append(pid))
    res = L.kill_terminal(dry_run=True)
    assert called == [] and res["would_kill"][0]["pid"] == 7


# ------------------------------------------------------------------- launch
def test_way1_uses_wine_with_the_prefix_of_the_exe(monkeypatch, tmp_path):
    exe = tmp_path / "p" / "drive_c" / "MT5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    seen: dict = {}

    class P:
        pid = 11

        def poll(self):
            return None

        stdout = None

    monkeypatch.setattr(L.subprocess, "Popen",
                        lambda cmd, **kw: (seen.update(cmd=cmd, env=kw.get("env")),
                                           P())[1])
    monkeypatch.setattr(L, "_wait_for_process", lambda s: [{"pid": 11}])
    monkeypatch.setattr(L.time, "sleep", lambda s: None)
    res = L.launch_way1(str(exe), str(tmp_path / "p"), "/usr/bin/wine", 1.0)
    assert res["ok"] is True and res["started"] is True
    assert seen["cmd"] == ["/usr/bin/wine", str(exe)]
    assert seen["env"]["WINEPREFIX"] == str(tmp_path / "p")


def test_way1_without_wine_fails_with_a_reason_not_a_crash(monkeypatch, tmp_path):
    exe = tmp_path / "p" / "drive_c" / "MT5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    res = L.launch_way1(str(exe), str(tmp_path / "p"), "", 0.1)
    assert res["ok"] is False
    assert any("wine" in w for w in res["why"])


def test_way2_is_a_different_call_and_reports_its_own_failure(monkeypatch, tmp_path):
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")

    class R:
        returncode = 1
        stderr = "wine: cannot find L\"C:\\\\windows\"\nno display"
        stdout = ""

    monkeypatch.setattr(L.subprocess, "run", lambda cmd, **kw: R())
    monkeypatch.setattr(L, "_wait_for_process", lambda s: [])
    monkeypatch.setattr(L.mt5_terminal, "_wine_binary", lambda: "/usr/bin/wine")
    res = L.launch_way2(str(exe), "", 0.1)
    assert res["way"] == "2-wine-start" and res["ok"] is False
    assert res["cmd"] == ["/usr/bin/wine", "start", "/unix", str(exe)]
    text = " ".join(res["why"])
    assert "no X/Wayland display" in text or "wine" in text


def test_launch_failure_explains_a_missing_display():
    why = L._explain_launch_failure("way 1", "/x/terminal64.exe", "/x", "wine",
                                    1, "cannot open display: ")
    assert any("display" in w for w in why)


def test_the_report_says_the_app_gate_when_a_launch_works(capsys, monkeypatch):
    lad = {
        "find": {"exe": "/x/terminal64.exe", "exe_exists": True, "wine": "wine",
                 "wine_prefix": "/x", "files_dir": "/f", "processes": [],
                 "exe_source": "env"},
        "kill": {"note": "not requested"},
        "launches": [{"way": "1-wine-exe", "ok": True, "exit_code": None,
                      "processes": [{"pid": 5}]}],
        "app": {"files_dir": "/f", "ea_connected": False,
                "gate": "files_dir exists, so ... never called"},
    }
    rc = L.report(lad)
    out = capsys.readouterr().out
    assert rc == 0
    assert "1) FIND" in out and "2) KILL" in out and "3) CALL" in out
    assert "the bug is in the app's gate" in out


def test_the_report_returns_1_when_neither_way_starts(capsys):
    lad = {
        "find": {"exe": "", "exe_exists": False, "wine": "", "wine_prefix": "",
                 "files_dir": "", "processes": [], "exe_source": ""},
        "kill": {"note": "not requested"},
        "launches": [{"way": "1-wine-exe", "ok": False, "exit_code": 127,
                      "why": ["way 1: /x missing"]},
                     {"way": "2-wine-start", "ok": False,
                      "why": ["way 2: wine not on PATH"]}],
        "app": {},
    }
    assert L.report(lad) == 1


# -------------------------------------------------------------- the app gate
def test_the_app_asks_to_open_a_closed_terminal_even_with_a_files_dir(tmp_path, monkeypatch):
    """The 2026-12-12 bug: Files dir present -> 'EA down' -> nothing reopened."""
    from trade_mcp import broker_clock as bc
    from trade_mcp import studio_app as sa

    calls: list[int] = []
    monkeypatch.setattr(bc, "resolve_files_dir", lambda root: str(tmp_path))
    monkeypatch.setattr(bc, "probe_ea_cached",
                        lambda fd, **kw: {"ea_connected": False,
                                          "reason": "EA heartbeat is stale (900s old)",
                                          "heartbeat_age_seconds": 900.0})
    monkeypatch.setattr(bc, "ensure_terminal_if_closed",
                        lambda: calls.append(1) or {"ok": True, "started": True,
                                                    "reason": "started MetaTrader"})
    res = sa.champion_broker_clock(tmp_path)
    assert calls == [1], "a closed terminal must be opened even when Files exists"
    assert res["ea"]["terminal"]["started"] is True


def test_the_app_does_not_reopen_while_the_ea_answers(tmp_path, monkeypatch):
    from trade_mcp import broker_clock as bc
    from trade_mcp import studio_app as sa

    calls: list[int] = []
    monkeypatch.setattr(bc, "resolve_files_dir", lambda root: str(tmp_path))
    monkeypatch.setattr(bc, "probe_ea_cached",
                        lambda fd, **kw: {"ea_connected": True, "server_offset_seconds": 7200})
    monkeypatch.setattr(bc, "ensure_terminal_if_closed", lambda: calls.append(1))
    sa.champion_broker_clock(tmp_path)
    assert calls == []


def test_the_ladder_json_is_append_only_and_current(monkeypatch, tmp_path):
    """Each run keeps one line: the answer must survive the shell it ran in."""
    monkeypatch.setattr(L, "ROOT", tmp_path)   # the log goes next to the repo
    monkeypatch.setattr(L, "find_terminal", lambda: {"exe": "", "exe_exists": False,
                                                     "wine": "", "wine_prefix": "",
                                                     "files_dir": "", "processes": [],
                                                     "exe_source": ""})
    monkeypatch.setattr(L, "_wait_for_process", lambda s: [])
    monkeypatch.setattr(L, "app_path", lambda: {})
    rc = L.main(["--dry-run"])
    assert rc == 1
    log = tmp_path / "logs" / "mt5_ladder.jsonl"
    assert log.is_file()
    first = json.loads(log.read_text(encoding="utf-8").strip().splitlines()[0])
    assert "find" in first and "launches" in first and "at_utc" in first
    L.main(["--dry-run"])
    assert len(log.read_text(encoding="utf-8").strip().splitlines()) == 2
