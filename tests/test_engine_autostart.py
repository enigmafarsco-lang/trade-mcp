"""Opening the Studio must leave the engines running — no manual click.

The user's rule (2026-12-11): "when the app is up the engine has to be on".
A STOP file is still a deliberate stop and must never be overridden.
"""
from pathlib import Path

import pytest

from trade_mcp import studio_app


class FakeSupervisor:
    """Records what would have been started; no real process is launched."""

    _CHAMPION_ENGINES = studio_app.ProcessSupervisor._CHAMPION_ENGINES

    def __init__(self, running=(), start_ok=True):
        self.start_calls = []
        self.autostart = {"state": "idle", "engines": {}, "message": "", "updated_utc": None}
        self._running = set(running)
        self._start_ok = start_ok

    def status(self):
        return {"workers": {w: {"running": w in self._running}
                            for w in ("gold_demo", "brent_demo", "btc_demo", "eth_demo")}}

    def _note_autostart(self, *, state, message="", engines=None):
        self.autostart = {"state": state, "message": message,
                          "engines": engines or {}, "updated_utc": "now"}

    def _start_champion(self, *, dry_run, only=None):
        self.start_calls.append(list(only or []))
        workers = {}
        for w in only or []:
            ok = self._start_ok
            if ok:
                self._running.add(w)
            workers[w] = {"ok": ok, "pid": 111 if ok else None,
                          "error": "" if ok else "boom"}
        return {"ok": bool(only) and self._start_ok, "workers": workers}


def _clock():
    t = {"v": 0.0}

    def mono():
        t["v"] += 0.01
        return t["v"]
    return mono


def test_all_four_engines_start_when_the_ea_answers(tmp_path):
    sup = FakeSupervisor()
    res = studio_app.autostart_engines(
        sup, tmp_path, wait_seconds=5, poll_seconds=0,
        status_fn=lambda: {"ea_connected": True},
        sleep_fn=lambda s: None, monotonic_fn=_clock(), log=lambda m: None)
    assert res["ok"] is True
    assert sorted(res["running"]) == ["brent_demo", "btc_demo", "eth_demo", "gold_demo"]
    # one call, all four engines — start does not depend on the Gold one alone
    assert sorted(sup.start_calls[0]) == ["brent_demo", "btc_demo", "eth_demo", "gold_demo"]
    assert sup.autostart["state"] == "done"


def test_a_stop_file_keeps_that_symbol_stopped(tmp_path):
    stop = tmp_path / "champions-offline" / "live_state_btc" / "STOP"
    stop.parent.mkdir(parents=True)
    stop.write_text("")
    sup = FakeSupervisor()
    res = studio_app.autostart_engines(
        sup, tmp_path, wait_seconds=5, poll_seconds=0,
        status_fn=lambda: {"ea_connected": True},
        sleep_fn=lambda s: None, monotonic_fn=_clock(), log=lambda m: None)
    assert res["ok"] is True
    assert "btc_demo" in res["blocked"] and "btc_demo" not in res["running"]
    assert sorted(res["running"]) == ["brent_demo", "eth_demo", "gold_demo"]
    assert sup.autostart["state"] == "partial"
    assert "STOP" in sup.autostart["message"]


def test_no_ea_means_no_engines_and_a_visible_reason(tmp_path):
    sup = FakeSupervisor()
    res = studio_app.autostart_engines(
        sup, tmp_path, wait_seconds=0.05, poll_seconds=0,
        status_fn=lambda: {"ea_connected": False},
        sleep_fn=lambda s: None, monotonic_fn=_clock(), log=lambda m: None)
    assert res["ok"] is False
    assert sup.start_calls == []
    assert sup.autostart["state"] == "waiting"
    assert sup.autostart["message"]          # never a silent failure


def test_engines_already_running_are_not_started_twice(tmp_path):
    sup = FakeSupervisor(running={"gold_demo", "brent_demo", "btc_demo", "eth_demo"})
    res = studio_app.autostart_engines(
        sup, tmp_path, wait_seconds=1, poll_seconds=0,
        status_fn=lambda: {"ea_connected": True},
        sleep_fn=lambda s: None, monotonic_fn=_clock(), log=lambda m: None)
    assert res["ok"] is True and len(res["already"]) == 4
    assert sup.start_calls == []


def test_studio_starts_engines_without_a_flag(tmp_path):
    """Default ON: --start-champion is no longer required (and still accepted)."""
    text = (Path(__file__).resolve().parents[1] / "scripts"
            / "run_trading_studio.py").read_text()
    assert "want_engines = not args.no_autostart" in text
    assert "autostart_engines," in text
    assert "autostart_watchdog" in text
