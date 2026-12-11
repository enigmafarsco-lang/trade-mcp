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


def test_each_of_the_four_symbols_says_live_paper_or_blocked(tmp_path, monkeypatch):
    """"The app must trade all four in MetaTrader, not paper" needs four facts.

    _start_champion starts one worker per symbol; the result of each must say
    whether it is live (dry_run=False), paper (dry_run=True), or blocked because
    it has neither a CSV to learn a layout from nor a layout on disk.
    """
    from trade_mcp import studio_app as sa

    root = tmp_path
    (root / "champions-offline" / "scripts").mkdir(parents=True)
    (root / "champions-offline" / "scripts" / "champions_live_trader.py").write_text("# stub\n")
    fd = tmp_path / "Files"
    fd.mkdir()
    # only Bitcoin has an export
    (fd / "BITCOIN_i_m1_2024_2026.csv").write_text("time_utc,open\n")

    sup = sa.ProcessSupervisor(root)
    seen = []

    def fake_start(worker, cmd, *, cmd_label, extra=None):
        seen.append((worker, extra))
        return {"ok": True, "worker": worker, "pid": 1}

    monkeypatch.setattr(sup, "start_worker", fake_start)
    monkeypatch.setenv("TRADE_MCP_FILES_DIR", str(fd))
    res = sup._start_champion(dry_run=False)

    workers = res.get("workers") or {}
    assert set(workers) == {"gold_demo", "brent_demo", "btc_demo", "eth_demo"}
    assert workers["btc_demo"].get("needs", []) == []
    for w in ("gold_demo", "brent_demo", "eth_demo"):
        assert workers[w]["ok"] is False
        assert "ExportSymbolsM1" in workers[w]["needs"][0]
    assert all(v["dry_run"] is False for v in workers.values())


def test_the_logs_tab_lists_the_four_symbols_with_their_mode():
    """The user asked for a report, not a promise: four rows, live/paper/off."""
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "src" / "trade_mcp"
            / "web" / "studio.html").read_text()
    assert 'id="autostartTable"' in html
    assert "زنده در متاتریدر" in html
    assert "کاغذی (dry_run=True)" in html
    assert "چه چیزی کم است" in html
    assert "counts" in html


def test_an_empty_row_says_why_instead_of_nothing(tmp_path):
    """Their screen said "0/4, not started" with an empty "what is missing".

    After a Studio reboot the start metadata is gone; the engines are started by
    the autostart thread. An empty cell is not an answer.
    """
    from trade_mcp import studio_app as sa

    sup = sa.ProcessSupervisor(tmp_path)
    sup._meta["eth_demo"] = {"started_utc": "x", "exit_code": None,
                             "cmd_label": "ETH", "dry_run": False,
                             "symbol": "ETHEREUM_i", "needs": []}
    # the engine is not running in this test
    for proc_name in list(sup._procs):
        sup._procs.pop(proc_name)

    rows = sa.autostart_rows(sup)
    assert rows["eth_demo"]["mode"] == "not started"
    assert rows["eth_demo"]["needs"]
    assert "autostart" in rows["eth_demo"]["needs"][0]
    # a running-but-warming-up engine says what is happening, not just "no"
    sup2 = sa.ProcessSupervisor(tmp_path)
    proc = sa.subprocess.Popen([sa.sys.executable, "-c", "import time;time.sleep(30)"])

    class _P:
        def poll(self):
            return None
        pid = 1
    sup2._procs["btc_demo"] = _P()
    rows2 = sa.autostart_rows(sup2)
    assert "warm-up" in rows2["btc_demo"]["needs"][0] or "warming up" in rows2["btc_demo"]["needs"][0]
    proc.kill()


def test_the_boot_wait_reopens_a_closed_terminal(tmp_path, monkeypatch):
    """Waiting for an EA whose terminal nobody opened is not a recovery.

    2026-12-11: MT5 was closed, all four engines warned, and the app sat there
    until a human reopened it 128 s later.
    """
    from trade_mcp import broker_clock

    opened: list[int] = []
    monkeypatch.setattr(broker_clock, "ensure_terminal_if_closed",
                        lambda: opened.append(1) or {"ok": True, "started": True})
    answers = {"n": 0}

    def status_fn():
        answers["n"] += 1
        return {"ea_connected": answers["n"] > 2}   # the terminal comes back

    sup = FakeSupervisor()
    res = studio_app.autostart_engines(
        sup, tmp_path, wait_seconds=5, poll_seconds=0, status_fn=status_fn,
        sleep_fn=lambda s: None, monotonic_fn=_clock(), log=lambda m: None)
    assert res["ok"] is True
    assert len(opened) >= 1, "the boot wait must try to open a closed terminal"
    assert len(opened) == 2, "one attempt per failed poll, and none once it answers"
