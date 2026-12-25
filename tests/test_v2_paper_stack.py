"""Tests for the fresh FROZEN_V2 MT5 paper stack (no broker required)."""

from __future__ import annotations

import csv
import gzip
import json
import shutil
import threading
import time
from pathlib import Path

import pytest

import scripts.run_v2_paper as paper
from scripts.run_v2_paper import preflight, report
from trade_mcp.v2_live_engine import WARMUP_TICKS, FrozenV2Live
from trade_mcp.v2_mt5_bridge import ARMS, BridgeError, FrozenV2MT5Bridge
from trade_mcp.v2_prereg_engine import HASH_V2, run_frozen_v2_engine

TICKS = Path(__file__).resolve().parents[1] / "history" / "2026-11" / "ticks.csv.gz"


def _real_rows(limit: int = 60000) -> list[tuple[int, float, float]]:
    with gzip.open(TICKS, "rt", encoding="utf-8") as f:
        r = csv.DictReader(f)
        return [(int(float(x["ts"])), float(x["bid"]), float(x["ask"]))
                for x in r][:limit] if limit > 0 else [
                    (int(float(x["ts"])), float(x["bid"]), float(x["ask"])) for x in r]


@pytest.mark.parametrize("arm", ["A", "B"])
def test_live_engine_matches_frozen_batch(arm: str):
    rows = _real_rows(60000)
    assert len(rows) >= WARMUP_TICKS
    batch = run_frozen_v2_engine(rows, arm=arm, lot=0.01)
    live = FrozenV2Live(arm=arm, lot=0.01)
    events: list[dict] = []
    for ts, bid, ask in rows:
        events.extend(live.on_tick(ts, bid, ask))
    events.extend(live.flush(rows[-1][0], rows[-1][1], rows[-1][2]))
    out = live.summary()
    assert out["config_hash"] == HASH_V2
    assert out["ready"] is True
    assert out["legs"] == batch["legs"]
    assert out["baskets"] == batch["baskets"]
    assert out["summary"] == batch["summary"]
    assert out["gate_reasons"] == batch["gate_reasons"]
    assert out["close_reasons"] == batch["close_reasons"]
    assert out["flags"] == batch["flags"]
    assert sum(1 for e in events if e["type"] == "OPEN_LEG") == batch["summary"]["n_legs"]
    assert sum(1 for e in events if e["type"] == "CLOSE_LEG") == batch["summary"]["n_legs"]


def test_warmup_never_emits_orders():
    rows = _real_rows(1000)
    assert 2 * len(rows) < WARMUP_TICKS
    engine = FrozenV2Live("A")
    for ts, bid, ask in rows:
        assert engine.on_tick(ts, bid, ask) == []
    assert engine.ready is False
    for ts, bid, ask in rows:
        engine.warmup_tick(ts, bid, ask)
    assert engine.i == 2 * len(rows)
    assert engine.open_legs == 0
    assert engine.ready is False
    assert engine.gate_reasons == {}


class _FakeEA:
    """Minimal in-process stand-in for FrozenV2EA.mq5 file transport."""

    def __init__(self, root: Path, *, login: int, demo: bool = True,
                 allow_trading: bool = True, magic: int | None = None):
        self.root = root / "frozen_v2"
        self.inbox = self.root / "in"
        self.outbox = self.root / "out"
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)
        self.login = login
        self.demo = demo
        self.allow_trading = allow_trading
        self.magic = magic or ARMS["A"]["magic"]
        self.orders: list[dict] = []
        self.closed: list[int] = []
        self.ticket = 900001
        self.tick_epoch = int(time.time())
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _status(self, alive: bool = True) -> dict:
        return {"alive": alive, "ea": "FrozenV2EA", "version": "1.00",
                "login": self.login, "demo": self.demo, "magic": self.magic,
                "symbol": "XAUUSD_i", "allow_trading": self.allow_trading,
                "server_epoch": int(time.time()), "utc_epoch": int(time.time())}

    def start(self):
        self._write_status()
        self.thread.start()

    def _write_status(self):
        (self.root / "status.json").write_text(json.dumps(self._status()), encoding="utf-8")

    def _loop(self):
        while not self.stop.is_set():
            self._write_status()
            for p in sorted(self.inbox.glob("*.json")):
                try:
                    req = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                cmd = req.get("cmd")
                if cmd == "ping":
                    resp = self._status()
                elif cmd == "account":
                    resp = {"ok": True, "login": self.login, "demo": self.demo,
                            "trade_mode": 0 if self.demo else 1, "balance": 10000.0,
                            "equity": 10000.0, "leverage": 500, "currency": "USD",
                            "server": "Alpari-MT5-Demo"}
                elif cmd == "symbol_info":
                    resp = {"ok": True, "symbol": "XAUUSD_i", "digits": 2,
                            "point": 0.01, "tick_value": 1.0, "bid": 3900.10,
                            "ask": 3900.62, "volume_min": 0.01,
                            "volume_max": 100.0, "volume_step": 0.01}
                elif cmd == "tick":
                    self.tick_epoch += 1
                    resp = {"ok": True, "symbol": "XAUUSD_i", "bid": 3900.10,
                            "ask": 3900.62, "time": self.tick_epoch}
                elif cmd == "positions":
                    resp = {"ok": True, "positions": []}
                elif cmd == "trade_open":
                    self.ticket += 1
                    self.orders.append(req)
                    resp = {"ok": True, "ticket": self.ticket, "retcode": 10009,
                            "volume": req["volume"], "price": 3900.62}
                elif cmd == "trade_close":
                    self.closed.append(req["ticket"])
                    resp = {"ok": True, "retcode": 10009, "ticket": req["ticket"]}
                elif cmd == "flatten":
                    resp = {"ok": True, "closed": []}
                else:
                    resp = {"ok": False, "error": "unknown_cmd"}
                out = self.outbox / f"{req['id']}.json"
                tmp = out.with_name(out.name + ".tmp")
                tmp.write_text(json.dumps({"id": req["id"], "response": resp}),
                               encoding="utf-8")
                tmp.replace(out)
                p.unlink(missing_ok=True)
            time.sleep(0.02)

    def close(self):
        self.stop.set()
        self.thread.join(1.0)
        shutil.rmtree(self.root.parent, ignore_errors=True)


@pytest.fixture
def fake_ea(tmp_path):
    ea = _FakeEA(tmp_path, login=ARMS["A"]["login"])
    ea.start()
    yield ea
    ea.close()


def test_bridge_preflight_and_orders(fake_ea: _FakeEA, tmp_path):
    br = FrozenV2MT5Bridge(tmp_path, arm="A")
    info = br.verify()
    assert info["account"]["login"] == 53362907
    assert info["account"]["demo"] is True
    assert info["status"]["ea"] == "FrozenV2EA"
    assert br.tick()["ask"] > br.tick()["bid"]
    assert br.positions() == []
    assert br.open_leg("BUY", 0.01, dry_run=True)["dry_run"] is True
    assert fake_ea.orders == []
    res = br.open_leg("BUY", 0.01, dry_run=False)
    assert res["ticket"] > 0
    assert len(fake_ea.orders) == 1
    assert fake_ea.orders[0]["magic"] == ARMS["A"]["magic"]
    assert fake_ea.orders[0]["side"] == "buy"
    assert br.close_position(res["ticket"], dry_run=False)["retcode"] == 10009
    assert fake_ea.closed == [res["ticket"]]
    args = type("Args", (), {
        "files_dir_a": str(tmp_path), "files_dir_b": "",
        "login_a": ARMS["A"]["login"], "login_b": ARMS["B"]["login"],
        "magic_a": ARMS["A"]["magic"], "magic_b": ARMS["B"]["magic"],
        "symbol": "XAUUSD_i", "folder": "frozen_v2", "timeout": 3.0,
        "stale_after": 15.0, "selected_arms": ("A",), "state_dir": str(tmp_path / "state"),
    })()
    assert preflight(args) == 0
    assert report(args) == 0


def test_bridge_guards(tmp_path):
    # Wrong login is rejected before any order.
    ea = _FakeEA(tmp_path, login=99999999)
    ea.start()
    try:
        br = FrozenV2MT5Bridge(tmp_path, arm="A")
        with pytest.raises(BridgeError, match="expected 53362907"):
            br.status()
    finally:
        ea.close()

    # Non-demo account is rejected on both heartbeat and account().
    ea = _FakeEA(tmp_path, login=ARMS["A"]["login"], demo=False)
    ea.start()
    try:
        br = FrozenV2MT5Bridge(tmp_path, arm="A")
        with pytest.raises(BridgeError, match="REFUSING non-demo"):
            br.status()
    finally:
        ea.close()

    # Stale heartbeat is rejected.
    ea = _FakeEA(tmp_path, login=ARMS["A"]["login"])
    ea._write_status()
    br = FrozenV2MT5Bridge(tmp_path, arm="A", stale_after=0.01)
    old = time.time() - 5
    import os
    os.utime(br.status_path, (old, old))
    with pytest.raises(BridgeError, match="stale"):
        br.status()


def test_run_arm_dry_run_loop(tmp_path):
    ea = _FakeEA(tmp_path, login=ARMS["A"]["login"])
    ea.start()
    paper.STOP.clear()
    state_dir = tmp_path / "state"
    args = type("Args", (), {
        "files_dir_a": str(tmp_path), "files_dir_b": "",
        "login_a": ARMS["A"]["login"], "login_b": ARMS["B"]["login"],
        "magic_a": ARMS["A"]["magic"], "magic_b": ARMS["B"]["magic"],
        "symbol": "XAUUSD_i", "folder": "frozen_v2", "timeout": 3.0,
        "stale_after": 15.0, "selected_arms": ("A",), "state_dir": str(state_dir),
        "lot": 0.01, "warmup_csv": "", "warmup_ticks": 12000,
        "poll": 0.01, "execute": False, "max_runtime_hours": 0.0,
    })()
    th = threading.Thread(target=paper.run_arm, args=(args, "A"), daemon=True)
    th.start()
    time.sleep(0.5)
    paper.STOP.set()
    th.join(3.0)
    try:
        assert not th.is_alive()
        st = json.loads((state_dir / "arm_A" / "state.json").read_text(encoding="utf-8"))
        assert st["arm"] == "A" and st["mode"] == "DRY_RUN"
        assert st["login"] == 53362907 and st["magic"] == 20261207
        assert st["ticks_1s"] > 0
        assert st["config_hash"] == HASH_V2
        assert ea.orders == []  # ORDERS=0 in dry run
    finally:
        ea.close()
