"""The file transport, exercised by a fake EA that reads the same protocol.

Why this matters: the socket bridge is blocked by MT5's encrypted allow-list
(error 4014) and cannot be fixed from outside the terminal. File I/O has no
such gate -- an EA may always read and write inside its own MQL5/Files
sandbox. That is the transport that actually works on his machine.

The fake EA below speaks the same wire format as TradeMCPFile.mq5: Python
writes in/<id>.json, the EA answers out/<id>.json, a heartbeat sits in
status.json. If Python and the fake disagree, the real EA would disagree too.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from trade_mcp.bridge.file import FileBridge


class FakeEA(threading.Thread):
    """Answers requests the way TradeMCPFile.mq5 does, in a background thread."""

    def __init__(self, root: Path, answers: dict[str, object]):
        super().__init__(daemon=True)
        self.root = root / "trade-mcp"   # EA's InpDir folder, under MQL5/Files
        self.inbox = self.root / "in"
        self.outbox = self.root / "out"
        self.answers = answers
        self.requests: list[dict] = []
        self.stop = threading.Event()

    def run(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.outbox.mkdir(parents=True, exist_ok=True)
        while not self.stop.is_set():
            # identical keys to WriteStatus() in TradeMCPFile.mq5
            (self.root / "status.json").write_text(json.dumps(
                {"alive": True, "ea": "TradeMCPFile", "version": "1.00",
                 "transport": "file", "updated_at": int(time.time()),
                 "requests": len(self.requests)}))
            for f in sorted(self.inbox.glob("*.json")):
                try:
                    req = json.loads(f.read_text())
                except Exception:
                    continue
                self.requests.append(req)
                cmd = req.get("cmd")
                payload = self.answers.get(cmd, {})
                # same envelope as HandleRequest() in TradeMCPFile.mq5
                (self.outbox / f.name).write_text(json.dumps(
                    {"id": req.get("id", ""), "ok": cmd in self.answers,
                     "data": payload}))
                f.unlink(missing_ok=True)
            time.sleep(0.01)

    def shutdown(self) -> None:
        self.stop.set()
        self.join(timeout=2)


@pytest.fixture
def bridge(tmp_path):
    answers = {
        "ping": {"ok": True, "ea": "TradeMCPFile"},
        "history_deals": [
            {"ticket": 1, "position_id": 10, "symbol": "XAUUSD_i", "type": "buy",
             "entry": "in", "volume": 0.1, "price": 3600.0, "profit": 0.0,
             "swap": 0.0, "commission": -2.0, "magic": 0, "time": 1796000000,
             "comment": ""},
            {"ticket": 2, "position_id": 10, "symbol": "XAUUSD_i", "type": "sell",
             "entry": "out", "volume": 0.1, "price": 3604.0, "profit": 40.0,
             "swap": 0.0, "commission": -2.0, "magic": 0, "time": 1796001200,
             "comment": ""},
        ],
        "ticks_history": {
            "symbol": "XAUUSD_i", "count": 3, "truncated": False,
            "ticks": [{"time": 1796000000, "bid": 3599.8, "ask": 3600.2},
                      {"time": 1796000060, "bid": 3599.9, "ask": 3600.3},
                      {"time": 1796000120, "bid": 3600.1, "ask": 3600.5}],
        },
    }
    ea = FakeEA(tmp_path, answers)
    ea.start()
    for _ in range(200):
        if (tmp_path / "trade-mcp" / "status.json").exists():
            break
        time.sleep(0.01)
    b = FileBridge(files_dir=str(tmp_path))
    b.ensure_dirs()
    yield b, ea
    b.close()
    ea.shutdown()


# ------------------------------------------------------------- the transport

def test_status_reports_the_ea_alive(bridge):
    b, _ = bridge
    st = b.status()
    assert st.get("ea_connected") is True, st


def test_a_request_round_trips_through_the_folder(bridge):
    b, ea = bridge
    assert b.request("ping")["ea"] == "TradeMCPFile"
    assert any(r.get("cmd") == "ping" for r in ea.requests)


def test_deals_come_back_as_the_two_halves_of_one_trade(bridge):
    b, _ = bridge
    deals = b.request("history_deals", date_from=0, date_to=0)
    assert len(deals) == 2
    assert {d["entry"] for d in deals} == {"in", "out"}
    assert deals[0]["position_id"] == deals[1]["position_id"]


def test_ticks_history_returns_the_range_not_one_tick(bridge):
    """DataTick gives the current tick only; this must return the whole range."""
    b, ea = bridge
    r = b.request("ticks_history", symbol="XAUUSD_i",
                  from_ts=1796000000, to_ts=1796003600, limit=1000)
    assert len(r["ticks"]) == 3
    assert r["ticks"][0]["bid"] == 3599.8
    sent = [q for q in ea.requests if q.get("cmd") == "ticks_history"][0]
    assert sent["params"]["from_ts"] == 1796000000
    assert sent["params"]["to_ts"] == 1796003600


def test_the_bridge_does_not_block_forever_when_the_ea_is_gone(tmp_path):
    b = FileBridge(files_dir=str(tmp_path), timeout=1.0)
    b.ensure_dirs()
    t0 = time.time()
    with pytest.raises(Exception):
        b.request("ping")
    assert time.time() - t0 < 5.0
    b.close()


# ------------------------------------------------- excursion measurement (gate 5)

def test_excursion_is_measured_from_ticks_not_guessed():
    """A buy opened at 3600 that touched 3603.5 and 3598.2 has MFE +350, MAE -180.

    In points, gold at 2 digits: one point is 0.01, so 3.5 dollars is 350 points.
    """
    from trade_mcp.export import enrich_excursions, pair_positions

    deals = [
        {"position_id": 7, "symbol": "XAUUSD_i", "type": "buy", "entry": "in",
         "volume": 0.1, "price": 3600.0, "profit": 0.0, "swap": 0.0,
         "commission": 0.0, "magic": 0, "time": 1796000000, "comment": ""},
        {"position_id": 7, "symbol": "XAUUSD_i", "type": "buy", "entry": "out",
         "volume": 0.1, "price": 3602.0, "profit": 20.0, "swap": 0.0,
         "commission": 0.0, "magic": 0, "time": 1796003600, "comment": ""},
    ]
    trades = pair_positions(deals)

    class FakeMT5:
        def ticks_history(self, symbol, f, t, limit=100000):
            return {"ticks": [
                {"time": f, "bid": 3599.9, "ask": 3600.1},
                {"time": f + 10, "bid": 3598.2, "ask": 3598.4},   # worst
                {"time": f + 20, "bid": 3603.5, "ask": 3603.7},   # best
                {"time": f + 30, "bid": 3602.0, "ask": 3602.2},
            ]}

    assert enrich_excursions(FakeMT5(), trades) == 1
    # buy: we exit at bid, so the bid is what counts
    assert trades[0]["mfe_points"] == 350.0
    assert trades[0]["mae_points"] == -180.0


def test_a_trade_with_no_ticks_stays_blank_rather_than_zero():
    from trade_mcp.export import enrich_excursions

    class NoTicks:
        def ticks_history(self, *a, **k):
            return {"ticks": []}

    t = [{"symbol": "XAUUSD_i", "side": "buy", "open_price": 3600.0,
          "open_time": 1, "close_time": 2}]
    assert enrich_excursions(NoTicks(), t) == 0
    assert "mfe_points" not in t[0]


def test_zero_measured_trades_reports_why():
    """"measured 0 of 412" with no reason is a dead end.

    The three causes -- EA too old, no ticks stored, bad symbol -- need three
    different fixes, so the first real failure has to survive to the caller.
    `except Exception: continue` guaranteed it never would.
    """
    from trade_mcp.export import enrich_excursions

    t = [{"symbol": "XAUUSD_i", "side": "buy", "open_price": 3600.0,
          "open_time": 1, "close_time": 2}]

    class Boom:
        def ticks_history(self, *a, **k):
            raise RuntimeError("unknown_command: ticks_history")

    why: list = []
    assert enrich_excursions(Boom(), t, why=why) == 0
    assert why and "unknown_command" in why[0]


def test_empty_ticks_says_it_was_the_data_not_the_command():
    from trade_mcp.export import enrich_excursions

    t = [{"symbol": "XAUUSD_i", "side": "buy", "open_price": 3600.0,
          "open_time": 1, "close_time": 2}]

    class Empty:
        def ticks_history(self, *a, **k):
            return {"ticks": []}

    why: list = []
    assert enrich_excursions(Empty(), t, why=why) == 0
    assert why and "scroll back" in why[0]
