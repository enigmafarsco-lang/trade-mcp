"""A closed MetaTrader must be reopened by the app, not by the operator.

2026-12-11: MT5 was closed at 17:12:03Z, all four engines warned "no answer for
'tick'", and the app waited until a human reopened the terminal 128 s later. The
engines recovered by themselves — the missing piece was only "open the terminal".

These tests lock the three properties that make the helper safe to call from a
5-second poll: it finds the terminal, it never starts a second one, and it uses
wine *with* WINEPREFIX for an install inside a prefix (the path alone compiles
and starts in ~/.wine, where the terminal never looks).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trade_mcp import mt5_terminal  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("MT5_EXE", "MT5_TERMINAL", "MT5_WINE", "MT5_WINEPREFIX"):
        monkeypatch.delenv(name, raising=False)
    yield


def test_env_override_wins_over_everything(monkeypatch, tmp_path):
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    assert mt5_terminal.terminal_path() == str(exe)


def test_prefix_is_the_directory_above_drive_c():
    path = "/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/terminal64.exe"
    assert mt5_terminal._prefix_of(path) == "/media/joshua/Linux/Trade/MT5/prefix"
    # A native binary has no prefix: it must be started directly, not through wine.
    assert mt5_terminal._prefix_of("/usr/bin/terminal64.exe") == ""


def test_no_terminal_anywhere_says_what_to_do(monkeypatch, tmp_path):
    monkeypatch.setattr(mt5_terminal, "DEFAULT_TERMINAL", str(tmp_path / "missing.exe"))
    monkeypatch.setattr(mt5_terminal.shutil, "which", lambda name: None)
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    res = mt5_terminal.open_terminal()
    assert res["ok"] is False and res["started"] is False
    assert "MT5_EXE" in res["reason"]


def test_a_running_terminal_is_never_started_twice(monkeypatch, tmp_path):
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setattr(mt5_terminal, "running", lambda: True)

    def _boom(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("a second terminal was started")

    monkeypatch.setattr(mt5_terminal.subprocess, "Popen", _boom)
    res = mt5_terminal.open_terminal()
    assert res == {**res, "ok": True, "started": False, "already_running": True}


def test_wine_gets_the_prefix_of_the_exe(monkeypatch, tmp_path):
    """The exe inside drive_c must be started under *its* WINEPREFIX."""
    prefix = tmp_path / "prefix"
    exe = prefix / "drive_c" / "Program Files" / "MetaTrader 5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    monkeypatch.setenv("MT5_WINE", "/usr/bin/wine")

    seen: dict = {}

    class FakeProc:
        pid = 4242

    def _fake_popen(cmd, **kw):
        seen["cmd"] = cmd
        seen["env"] = kw.get("env") or {}
        seen["new_session"] = kw.get("start_new_session")
        return FakeProc()

    monkeypatch.setattr(mt5_terminal.subprocess, "Popen", _fake_popen)
    res = mt5_terminal.open_terminal()
    assert res["ok"] and res["started"] and res["pid"] == 4242
    assert seen["cmd"] == ["/usr/bin/wine", str(exe)]
    assert seen["env"]["WINEPREFIX"] == str(prefix)
    # Detached: the Studio must not take the terminal down with it.
    assert seen["new_session"] is True


def test_mt5_winprefix_override_is_respected(monkeypatch, tmp_path):
    exe = tmp_path / "p" / "drive_c" / "MT5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setenv("MT5_WINE", "/usr/bin/wine")
    monkeypatch.setenv("MT5_WINEPREFIX", "/somewhere/else")
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    seen: dict = {}
    monkeypatch.setattr(mt5_terminal.subprocess, "Popen",
                        lambda cmd, **kw: (seen.update(kw), type("P", (), {"pid": 1})())[1])
    mt5_terminal.open_terminal()
    assert seen["env"]["WINEPREFIX"] == "/somewhere/else"


def test_native_binary_starts_without_wine(monkeypatch, tmp_path):
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    monkeypatch.setenv("MT5_WINE", "/usr/bin/wine")
    seen: dict = {}
    monkeypatch.setattr(mt5_terminal.subprocess, "Popen",
                        lambda cmd, **kw: (seen.update(cmd=cmd), type("P", (), {"pid": 1})())[1])
    mt5_terminal.open_terminal()
    assert seen["cmd"] == [str(exe)]


def test_wine_missing_is_reported_not_silently_skipped(monkeypatch, tmp_path):
    exe = tmp_path / "p" / "drive_c" / "MT5" / "terminal64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    monkeypatch.setattr(mt5_terminal.shutil, "which", lambda name: None)
    res = mt5_terminal.open_terminal()
    assert res["ok"] is False and res["started"] is False
    assert "wine" in res["reason"] and "MT5_WINE" in res["reason"]


# --------------------------------------------------------------------------
# The two callers: the case is not "no terminal", it is "the EA is gone".
# --------------------------------------------------------------------------
def test_probe_ea_opens_the_terminal_when_the_heartbeat_is_stale(tmp_path, monkeypatch):
    from trade_mcp import broker_clock

    files = tmp_path / "Files"
    (files / "trade-mcp").mkdir(parents=True)
    # status.json two minutes old: the terminal is gone, not busy.
    stamp = broker_clock.__dict__["_stamp"]  # noqa: F841  (imported helper exists)
    import json
    import time

    (files / "trade-mcp" / "status.json").write_text(
        json.dumps({"version": "1.02", "alive": True,
                    "epoch": time.time() - 120}), encoding="utf-8")
    os.utime(files / "trade-mcp" / "status.json", (time.time() - 120,) * 2)
    calls: list[dict] = []
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    monkeypatch.setattr(mt5_terminal, "open_terminal",
                        lambda **kw: calls.append(kw) or {
                            "ok": True, "started": True, "reason": "started"})
    # -inf, not 0.0: monotonic() counts from boot, so on a fresh machine
    # "0.0" is inside the 60 s cooldown and the first attempt looks skipped.
    monkeypatch.setattr(broker_clock, "_OPEN_ATTEMPT_AT", float("-inf"), raising=False)
    res = broker_clock.probe_ea(files, ping_timeout=0.2)
    assert calls, "a stale heartbeat must trigger one attempt to open the terminal"
    assert res["terminal"]["started"] is True
    assert "stale" in res["reason"]


def test_probe_ea_does_not_open_on_every_call(tmp_path, monkeypatch):
    """A 5-second poll must not spawn a terminal every 5 seconds."""
    from trade_mcp import broker_clock

    files = tmp_path / "Files"
    (files / "trade-mcp").mkdir(parents=True)
    calls: list[int] = []
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    monkeypatch.setattr(mt5_terminal, "open_terminal",
                        lambda **kw: calls.append(1) or {"ok": True, "started": True})
    # -inf, not 0.0: monotonic() counts from boot, so on a fresh machine
    # "0.0" is inside the 60 s cooldown and the first attempt looks skipped.
    monkeypatch.setattr(broker_clock, "_OPEN_ATTEMPT_AT", float("-inf"), raising=False)
    broker_clock.probe_ea(files, ping_timeout=0.2)
    broker_clock.probe_ea(files, ping_timeout=0.2)
    broker_clock.probe_ea(files, ping_timeout=0.2)
    assert len(calls) == 1


def test_probe_ea_never_opens_while_the_terminal_runs(tmp_path, monkeypatch):
    """Terminal open + EA stale = EA removed / algo trading off; do NOT start it."""
    from trade_mcp import broker_clock

    files = tmp_path / "Files"
    (files / "trade-mcp").mkdir(parents=True)
    calls: list[int] = []
    monkeypatch.setattr(mt5_terminal, "running", lambda: True)
    monkeypatch.setattr(mt5_terminal, "open_terminal",
                        lambda **kw: calls.append(1) or {"ok": True, "started": True})
    # -inf, not 0.0: monotonic() counts from boot, so on a fresh machine
    # "0.0" is inside the 60 s cooldown and the first attempt looks skipped.
    monkeypatch.setattr(broker_clock, "_OPEN_ATTEMPT_AT", float("-inf"), raising=False)
    broker_clock.probe_ea(files, ping_timeout=0.2)
    assert calls == []


# --------------------------------------------------------------------------
# The two buttons that carry this: "restart this engine" and "shutdown".
# --------------------------------------------------------------------------
def test_restart_reports_why_it_could_not_stop(tmp_path, monkeypatch):
    """A failed restart must name the step and the reason, never a bare failure.

    2026-12-11 the panel printed only «ری‌استارت انجام نشد» — no cause, no hint —
    because the error was the whole message.
    """
    from trade_mcp import studio_app

    sup = studio_app.ProcessSupervisor(tmp_path)
    monkeypatch.setattr(studio_app, "open_mt5_if_closed",
                        lambda ea=None: {"ok": True, "started": False})
    monkeypatch.setattr(sup, "stop_worker",
                        lambda worker, wait=0.0: {"ok": False, "worker": worker,
                                                  "error": "an engine from an earlier session"})
    res = sup.handle_action({"action": "restart_engine", "worker": "btc_demo"})
    assert res["ok"] is False
    assert "could not be stopped" in res["error"]
    assert "an engine from an earlier session" in res["error"]
    assert res["hint"]


def test_restart_opens_a_closed_terminal_before_starting(tmp_path, monkeypatch):
    from trade_mcp import studio_app

    sup = studio_app.ProcessSupervisor(tmp_path)
    order: list[str] = []
    monkeypatch.setattr(studio_app, "open_mt5_if_closed",
                        lambda ea=None: order.append("open") or {"ok": True, "started": True})
    monkeypatch.setattr(sup, "stop_worker",
                        lambda worker, wait=0.0: order.append("stop") or {"ok": True, "stopped": True})
    monkeypatch.setattr(sup, "_start_champion",
                        lambda **kw: order.append("start") or {"ok": True, "status": "starting"})
    res = sup.handle_action({"action": "restart_engine", "worker": "btc_demo"})
    assert order == ["open", "stop", "start"]
    assert res["ok"] is True and res["terminal"]["started"] is True
    assert "MetaTrader was closed" in res["note"]


def test_a_start_blocked_by_a_leftover_lock_says_it_is_retryable(tmp_path, monkeypatch):
    from trade_mcp import studio_app

    sup = studio_app.ProcessSupervisor(tmp_path)
    monkeypatch.setattr(studio_app, "worker_running", lambda root, name: True)
    monkeypatch.setattr(studio_app, "worker_session", lambda root, name: "abc123")
    res = sup.start_worker("btc_demo", ["true"], cmd_label="x")
    assert res["ok"] is False
    assert res.get("retryable") is True
    assert res.get("holder") == "abc123"
    assert "few seconds" in res.get("hint", "")


def test_open_mt5_action_answers_with_the_reason(tmp_path, monkeypatch):
    from trade_mcp import studio_app

    sup = studio_app.ProcessSupervisor(tmp_path)
    monkeypatch.setattr(studio_app, "open_mt5_if_closed",
                        lambda ea=None: {"ok": False, "started": False,
                                         "reason": "no MetaTrader terminal found"})
    res = sup.handle_action({"action": "open_mt5"})
    assert res["ok"] is False and res["reason"] == "no MetaTrader terminal found"


def test_shutdown_keeps_metatrader_by_default(tmp_path, monkeypatch):
    """Stopping the app must not take the EA (and an open trade) down with it."""
    import threading
    import urllib.request

    from trade_mcp import studio_app

    opened: list[int] = []
    monkeypatch.setattr(mt5_terminal, "running", lambda: False)
    monkeypatch.setattr(mt5_terminal, "terminal_path", lambda: "/tmp/terminal64.exe")
    monkeypatch.setattr(mt5_terminal.subprocess, "Popen",
                        lambda cmd, **kw: opened.append(1) or type("P", (), {"pid": 9})())
    server, _reader, _sup = studio_app.create_studio_server(
        root=tmp_path, host="127.0.0.1", port=0, read_only=True)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown",
                                 data=b'{"keep_mt5": true}', method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        payload = json.loads(r.read())
    t.join(5)
    assert payload["reopens_mt5"] is True
    assert "MetaTrader" in payload["message"]
    assert opened, "a closed terminal must be reopened when the Studio goes away"


def test_restarting_bitcoin_answers_about_bitcoin(tmp_path, monkeypatch):
    """`only=[btc_demo]` used to answer with gold's verdict, not bitcoin's.

    On 2026-12-11 the panel showed a restart that did not happen; one of the
    reasons a restart can look failed is an answer about a different engine.
    """
    from trade_mcp import studio_app

    sup = studio_app.ProcessSupervisor(tmp_path)
    monkeypatch.setattr(studio_app, "open_mt5_if_closed",
                        lambda ea=None: {"ok": True, "started": False})
    monkeypatch.setattr(sup, "stop_worker", lambda worker, wait=0.0: {"ok": True, "stopped": True})
    monkeypatch.setattr(sup, "_start_champion", lambda **kw: {
        "ok": False, "worker": "gold_demo", "pid": None, "workers": {
            "btc_demo": {"ok": True, "pid": 77, "worker": "btc_demo"}},
        "error": None, "needs": []})
    res = sup.handle_action({"action": "restart_engine", "worker": "btc_demo"})
    assert res["ok"] is True, res
    assert res["pid"] == 77
    assert res["worker"] == "btc_demo"
    assert res["status"] == "starting"


def test_restart_of_a_missing_layout_names_the_reason(tmp_path, monkeypatch):
    from trade_mcp import studio_app

    sup = studio_app.ProcessSupervisor(tmp_path)
    monkeypatch.setattr(studio_app, "open_mt5_if_closed",
                        lambda ea=None: {"ok": True, "started": False})
    monkeypatch.setattr(sup, "stop_worker", lambda worker, wait=0.0: {"ok": True, "stopped": True})
    monkeypatch.setattr(sup, "_start_champion", lambda **kw: {
        "ok": False, "worker": "eth_demo",
        "workers": {"eth_demo": {"ok": False, "error": None,
                                 "needs": ["no ETHEREUM_i_m1_*.csv export"]}},
        "error": None, "needs": ["no ETHEREUM_i_m1_*.csv export"]})
    res = sup.handle_action({"action": "restart_engine", "worker": "eth_demo"})
    assert res["ok"] is False
    assert res["needs"] == ["no ETHEREUM_i_m1_*.csv export"]
    assert res["error"] and "log" in res["error"]


def test_restart_terminal_kills_by_pid_and_reopens(monkeypatch, tmp_path):
    """A running-but-disconnected terminal is the one failure the engines cannot
    survive: the EA keeps answering ``tick`` with the last quote, so nothing
    errors and nothing trades. The restart must kill the exact pid and reopen."""
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    procs = [{"pid": 4242, "cmdline": "wine terminal64.exe", "pattern": "terminal64.exe"}]
    calls = {"procs": 0, "kill": [], "open": 0}

    def _procs():
        calls["procs"] += 1
        return procs if calls["procs"] == 1 else []

    def _kill(pid, sig):
        calls["kill"].append((pid, sig))

    def _open(**_kw):
        calls["open"] += 1
        return {"ok": True, "started": True, "pid": 9999, "reason": "started"}

    monkeypatch.setattr(mt5_terminal, "processes", _procs)
    monkeypatch.setattr(mt5_terminal.os, "kill", _kill)
    monkeypatch.setattr(mt5_terminal, "open_terminal", _open)
    res = mt5_terminal.restart_terminal()
    assert res["ok"] is True
    assert (4242, 15) in calls["kill"]          # SIGTERM to the exact pid, never pkill
    assert calls["open"] == 1
    assert res["start"]["started"] is True


def test_restart_terminal_reports_a_failed_restart_with_a_reason(monkeypatch, tmp_path):
    """A restart that does not come back must say why, not just "failed"."""
    exe = tmp_path / "terminal64.exe"
    exe.write_text("")
    monkeypatch.setenv("MT5_EXE", str(exe))
    monkeypatch.setattr(mt5_terminal, "processes", lambda: [])
    monkeypatch.setattr(mt5_terminal, "open_terminal",
                        lambda **_kw: {"ok": False, "started": False,
                                       "reason": "no MetaTrader terminal found"})
    res = mt5_terminal.restart_terminal()
    assert res["ok"] is False
    assert "no MetaTrader terminal found" in res["reason"]
