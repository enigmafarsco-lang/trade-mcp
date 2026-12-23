"""The live trader must remove the broker offset before any session math.

Before 2026-12-11 the trader fed ``tick.time`` / ``rate.time`` — broker *server*
epochs — straight into UTC session rules, so every bucket was shifted by the
broker offset (UTC+2 on this account). The visible symptom was a mother being
refused as "bad-hour London" at a UTC hour the layout had never marked bad.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "champions-offline" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import champions_live_trader as clt  # noqa: E402

OFFSET = 7200          # broker server = UTC+2, as measured on 2026-12-11


class _FakeMT5:
    def __init__(self, offset=OFFSET, announce_offset=True):
        self.offset = offset
        self.announce_offset = announce_offset
        self.tick_calls = 0

    def status(self):
        hello = {"updated_at": 1}
        if self.announce_offset:
            hello["server_offset_seconds"] = self.offset
        return {"ea_connected": True, "ea_hello": hello}

    def tick(self, _symbol):
        self.tick_calls += 1
        return {"time": datetime.now(timezone.utc).timestamp() + self.offset,
                "bid": 1.0, "ask": 1.1}

    def candles(self, _symbol, _tf, count=10):
        base = 1_800_000_000 + self.offset         # server time, as MT5 serves it
        return [{"time": base + 60 * i, "open": 1, "high": 1, "low": 1,
                 "close": 1, "tick_volume": 1} for i in range(count)]


def _trader(tmp_path, mt5):
    a = argparse.Namespace(symbol="BITCOIN_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False)
    return clt.LiveTrader(mt5, a)


def test_offset_is_measured_from_the_ea_and_logged(tmp_path):
    t = _trader(tmp_path, _FakeMT5())
    assert t.measure_server_offset() == OFFSET
    log = (tmp_path / "trader.log").read_text()
    assert "+7200s" in log and "+2.00h" in log


def test_rates_are_shifted_to_utc_before_they_are_fed(tmp_path):
    t = _trader(tmp_path, _FakeMT5())
    t.measure_server_offset()
    bars = t.rates_to_bars(_FakeMT5().candles("BITCOIN_i", "M1", 3))
    # server 1_800_000_000+7200 -> UTC 1_800_000_000
    assert bars[0][0] == 1_800_000_000
    assert (bars[-1][0] - bars[0][0]) == 120


def test_the_session_bucket_of_a_skipped_mother_uses_utc(tmp_path):
    """06:20 UTC is bucket -2 in London; read as server time it looked like -0.8."""
    t = _trader(tmp_path, _FakeMT5())
    t.measure_server_offset()
    server_ts = datetime(2026, 12, 11, 6, 20, tzinfo=timezone.utc).timestamp() + OFFSET
    utc_ts = t.to_utc(server_ts)
    assert clt.rel_bucket(utc_ts, "Europe/London", clt.dtime(8, 0)) == -2
    # the bug: using the raw server epoch shifted the bucket by two hours
    assert clt.rel_bucket(server_ts, "Europe/London", clt.dtime(8, 0)) == 0


def test_tick_clock_is_utc_and_no_longer_two_hours_ahead(tmp_path):
    t = _trader(tmp_path, _FakeMT5())
    t.measure_server_offset()
    now = datetime.now(timezone.utc).timestamp()
    assert abs(t.tick_utc(_FakeMT5().tick("X")) - now) < 5


def test_unmeasurable_offset_warns_instead_of_guessing_silently(tmp_path):
    mt5 = _FakeMT5(announce_offset=False)
    t = _trader(tmp_path, mt5)
    # the fallback reads the tick and rounds to 15 min -> still +7200
    assert t.measure_server_offset() == OFFSET
    assert "tick time" in t.server_offset_source

    dead = _FakeMT5(announce_offset=False)
    dead.tick = lambda _s: {}
    t2 = _trader(tmp_path / "b", dead)
    assert t2.measure_server_offset() == 0.0
    assert "UNKNOWN" in t2.server_offset_source
    assert "could not be measured" in (tmp_path / "b" / "trader.log").read_text()


def test_the_offset_comes_from_server_epoch_not_the_ea_gmt_hint(tmp_path):
    """The EA's own server_offset_seconds hint said +1h while the broker was +2h.

    Inside the terminal TimeGMT() is derived from the terminal's local clock, and
    under Wine it was an hour off. server_epoch is a broker wall-clock instant,
    so the offset is server_epoch - now — the hint is only a fallback.
    """
    class _HintedMT5(_FakeMT5):
        def status(self):
            return {"ea_connected": True, "ea_hello": {
                "updated_at": 1,
                "server_epoch": datetime.now(timezone.utc).timestamp() + 7200,
                "server_offset_seconds": 3600,        # the wrong hint
            }}

    t = _trader(tmp_path, _HintedMT5())
    assert t.measure_server_offset() == 7200
    assert "server_epoch" in t.server_offset_source


def test_positions_opened_before_a_restart_are_adopted_not_orphaned(tmp_path):
    """"Trades that opened and never closed": a restart used to orphan them.

    The in-memory map starts empty after every restart, so positions this engine
    opened were only reported as SAFETY ALERT and then left unmanaged forever.
    The magic says they are ours, so they must be adopted and managed.
    """
    class _WithPositions(_FakeMT5):
        def positions(self):
            return [
                {"ticket": 5001, "symbol": "BITCOIN_i", "type": "sell", "volume": 0.01,
                 "magic": 1, "price_open": 46000.0, "sl": 46310.0, "tp": 0.0,
                 "time": datetime.now(timezone.utc).timestamp() + OFFSET - 3600},
                {"ticket": 5002, "symbol": "BITCOIN_i", "type": "sell", "volume": 0.02,
                 "magic": 2, "price_open": 46000.0, "sl": 46310.0, "tp": 0.0,
                 "time": datetime.now(timezone.utc).timestamp() + OFFSET - 1800},
                {"ticket": 5003, "symbol": "BITCOIN_i", "type": "buy", "volume": 0.5,
                 "magic": 0, "price_open": 1.0, "sl": 0.0, "tp": 0.0,
                 "time": datetime.now(timezone.utc).timestamp() + OFFSET},
            ]

    t = _trader(tmp_path, _WithPositions())
    t.measure_server_offset()
    assert t.adopt_unknown_own_positions() == 2            # magic 0 is not ours
    ctxs = list(t.mothers.values())
    assert any(c.get("ticket") == 5001 for c in ctxs)      # mother
    assert any(5002 in (c.get("children") or {}).values() for c in ctxs)  # child
    assert all(c.get("adopted") for c in ctxs)
    log = (tmp_path / "trader.log").read_text()
    assert "ADOPTED own position ticket=5001" in log
    assert "not closed" in log
    # running it again adopts nothing (no duplicate contexts)
    assert t.adopt_unknown_own_positions() == 0


def test_the_sizing_capital_is_printed_next_to_the_live_balance(tmp_path):
    """0.02 lot x 1437 stop = $28.74 is 1.19% of 2410, not the 1.5% asked for.

    The engine sizes from --capital, not from the account balance, so the two
    numbers have to be printed side by side or the size looks wrong forever.
    """
    class _Acct(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "bid": 46000.0, "ask": 46010.0,
                    "trade_contract_size": 1.0, "trade_tick_size": 0.01,
                    "trade_tick_value": 0.01, "trade_tick_value_loss": 0.01,
                    "trade_tick_value_profit": 0.01, "point": 0.01}

    a = argparse.Namespace(symbol="BITCOIN_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, capital=1916.0, risk=1.5,
                           min_h1_atr=0.0, dry_run=False)
    t = clt.LiveTrader(_Acct(), a)
    t.setup_symbol_and_engine(2410.43)
    log = (tmp_path / "trader.log").read_text()
    assert "capital for sizing: engine=1916.00" in log
    assert "live balance=2410.43" in log
    assert "set --capital 0" in log


def test_a_layout_learnt_for_another_balance_is_rebuilt(tmp_path):
    """A layout is a file: it survives restarts and updates.

    The 2026-12-11 layout was learnt for 1916 USD; with a 2413 balance the lot is
    sized from the old number (28.74 risk instead of 36.16). A layout with no
    clock marker is older than the server-clock fix and keeps refusing the
    shifted hours. Both must make the trader recompute instead of obey.
    """
    import json

    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)

    def _trader_with_layout(layout):
        (base / "layout.json").write_text(json.dumps(layout))
        a = argparse.Namespace(symbol="BITCOIN_i", state_dir=str(base),
                               magic_mother=1, magic_child=2, max_spread=0.0,
                               no_chain=False, history_csv="", layout_file="",
                               refresh_layout=False, capital=0, risk=1.5,
                               min_h1_atr=0.0, dry_run=False, commission=0.0)
        t = clt.LiveTrader(_FakeMT5(), a)
        t.last_account = {"balance": 2413.48}
        return t

    # Another capital alone is NOT a stale layout: the multipliers and the bad
    # hours are scale-free and the lot is sized from the live capital. It must
    # only be a note, or every restart replays minutes of history.
    old = {"candles": {"2": 7.0}, "bad_buckets": {"London": [0, 7], "NewYork": []},
           "engine_capital_usd": 1916.0}
    t = _trader_with_layout(old)
    t.layout = json.loads((base / "layout.json").read_text())
    assert t._layout_is_stale() is True          # only because the clock marker is absent
    assert "clock marker" in "; ".join(t._stale_reasons)
    assert "layout note: it was learnt for 1916.00" in (base / "trader.log").read_text()

    fresh = dict(old, engine_capital_usd=2413.48, clock_fix="server-offset measured")
    t2 = _trader_with_layout(fresh)
    t2.layout = json.loads((base / "layout.json").read_text())
    assert t2._layout_is_stale() is False

    # a layout learnt before the clock fix is rebuilt even if the capital matches
    no_marker = {"candles": {"2": 7.0}, "bad_buckets": {"London": [0, 7], "NewYork": []},
                 "engine_capital_usd": 2413.48}
    t3 = _trader_with_layout(no_marker)
    t3.layout = json.loads((base / "layout.json").read_text())
    assert t3._layout_is_stale() is True
    assert "clock marker" in "; ".join(t3._stale_reasons)


def test_the_engine_says_whether_it_is_live_or_paper(tmp_path):
    """"The app must trade in MetaTrader, not on paper" needs a fact per symbol."""
    from trade_mcp import shadow_audit as sa

    base = tmp_path / "champions-offline" / "live_state_btc"
    base.mkdir(parents=True)
    # The window is "last 24 h", so the log line must be NOW, not a fixed date:
    # written with 2026-12-11 it silently failed four days later.
    _now = datetime.now(timezone.utc)
    _t0 = _now.strftime("%Y-%m-%dT%H:%M:%SZ")
    _t1 = (_now.replace(second=0, microsecond=0)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (base / "trader.log").write_text(
        f"[{_t0}] ===== new process pid=1 code=abc =====\n"
        f"[{_t1}] LIVE on BITCOIN_i (demo). poll=1.0s dry_run=False "
        "chain=OFF. STOP file: /x/STOP\n")
    (tmp_path / "MQL5" / "Files").mkdir(parents=True)
    eng = sa.shadow_audit(tmp_path, hours=24,
                          files_dir=str(tmp_path / "MQL5" / "Files"))["engines"]["BITCOIN_i"]
    st = eng["status"]
    assert st["live"] is True and st["dry_run"] is False
    assert st["layout_exists"] is False
    assert st["stop_file"] is False


def test_stopping_the_app_never_closes_an_open_trade(tmp_path):
    """ETHEREUM_i 414139519 was closed at 15:28 by the stop itself.

    "stop requested -> flatten & exit" turned every restart into a forced market
    close. A stop must leave the position (the broker SL/TP still protect it) and
    the next start adopts it — closing is a human decision, not an operator one.
    """
    import json

    class _Live(_FakeMT5):
        def __init__(self):
            super().__init__()
            self.closed = []

        def positions(self):
            return [{"ticket": 414139519, "symbol": "ETHEREUM_i", "type": "buy",
                     "volume": 0.11, "magic": 1, "price_open": 4260.0, "sl": 4220.0,
                     "tp": 0.0, "time": datetime.now(timezone.utc).timestamp() + OFFSET}]

        def close_position(self, ticket):
            self.closed.append(ticket)
            return {"retcode": 10009}

        def account_info(self):
            return {"login": 1, "trade_mode": "demo", "balance": 2413.0,
                    "equity": 2413.0, "currency": "USD"}

        def symbol_info(self, _symbol):
            return {"digits": 0, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "bid": 4260.0, "ask": 4261.0,
                    "trade_contract_size": 1.0, "trade_tick_size": 0.01,
                    "trade_tick_value": 0.01, "trade_tick_value_loss": 0.01,
                    "trade_tick_value_profit": 0.01, "point": 0.01}

        def candles(self, *a, **k):
            return []

    mt5 = _Live()
    a = argparse.Namespace(symbol="ETHEREUM_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, capital=0, risk=1.5,
                           min_h1_atr=0.0, dry_run=False, commission=0.0,
                           max_loops=0, poll=1.0, layout_only=False,
                           warmup_bars=200)
    (tmp_path / "STOP").write_text("stop")
    (tmp_path / "layout.json").write_text(json.dumps(
        {"candles": {"2": 7.0}, "bad_buckets": {"London": [0], "NewYork": []},
         "engine_capital_usd": 2413.0, "clock_fix": "x"}))
    t = clt.LiveTrader(mt5, a)
    t.run(max_loops=1)
    log = (tmp_path / "trader.log").read_text()
    assert "STOP file found at startup -> exit WITHOUT closing" in log
    assert "ticket=414139519" in log
    assert mt5.closed == []                     # nothing was closed
    assert t.our_positions()[0]["ticket"] == 414139519


def test_the_signal_message_does_not_claim_a_close_that_does_not_happen():
    """A log line saying "flattening my own positions" is a lie with consequences.

    The code stopped flattening on a stop long ago, but the SIGTERM/SIGINT
    message still promised it — so an operator reading the log would believe the
    trade was closed while it sat open on the broker (2026-12-11).
    """
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1]
           / "champions-offline" / "scripts" / "champions_live_trader.py").read_text()
    # only executed strings count: the docstring explains the old promise
    import ast
    tree = ast.parse(src)
    fn = next(n for n in ast.walk(tree)
              if isinstance(n, ast.FunctionDef) and n.name == "_install_signal_handlers")
    strings = [n.value for n in ast.walk(fn)
               if isinstance(n, ast.Constant) and isinstance(n.value, str)
               and n.lineno != fn.body[0].lineno]
    assert not any("flattening my own positions" in t for t in strings)
    assert any("exiting WITHOUT closing" in t for t in strings)


def test_a_real_sigterm_leaves_the_position_open_and_the_next_start_adopts_it(tmp_path):
    """The actual guarantee, exercised through a real signal, not a flag.

    The Studio stops a worker with SIGINT, stop_engines.sh writes STOP, and the
    launcher sends SIGTERM. All three must leave a position alone. This runs a
    LiveTrader on a fake bridge, raises SIGTERM at its own process, and then
    starts a second trader on the same state dir to prove it adopts the ticket.
    """
    import json, os, signal, threading, time

    class _Bridge(_FakeMT5):
        def __init__(self):
            super().__init__()
            self.closed = []
            self.positions_calls = 0

        def positions(self):
            self.positions_calls += 1
            return [{"ticket": 414139519, "symbol": "ETHEREUM_i", "type": "sell",
                     "volume": 0.10, "magic": 1, "price_open": 4260.0, "sl": 4300.0,
                     "tp": 4100.0, "time": datetime.now(timezone.utc).timestamp() + OFFSET}]

        def close_position(self, ticket):
            self.closed.append(ticket)
            return {"retcode": 10009}

        def account_info(self):
            return {"login": 1, "trade_mode": "demo", "balance": 2413.0,
                    "equity": 2413.0, "currency": "USD"}

        def symbol_info(self, _s):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "bid": 4260.0, "ask": 4261.0,
                    "trade_contract_size": 1.0, "trade_tick_size": 0.01,
                    "trade_tick_value": 0.01, "trade_tick_value_loss": 0.01,
                    "trade_tick_value_profit": 0.01, "point": 0.01}

        def candles(self, *a, **k):
            return []

    def ns():
        return argparse.Namespace(symbol="ETHEREUM_i", state_dir=str(tmp_path),
                                  magic_mother=1, magic_child=2, max_spread=0.0,
                                  no_chain=False, history_csv="", layout_file="",
                                  refresh_layout=False, capital=0, risk=1.5,
                                  min_h1_atr=0.0, dry_run=False, commission=0.0,
                                  max_loops=0, poll=0.05, layout_only=False,
                                  warmup_bars=200)

    (tmp_path / "layout.json").write_text(json.dumps(
        {"candles": {"2": 7.0}, "bad_buckets": {"London": [], "NewYork": []},
         "engine_capital_usd": 2413.0, "clock_fix": "x"}))

    mt5 = _Bridge()
    t = clt.LiveTrader(mt5, ns())
    old_handler = signal.getsignal(signal.SIGTERM)
    try:
        # install the trader's handlers on this thread, then fire SIGTERM
        t._install_signal_handlers()
        threading.Timer(0.3, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
        t.run(max_loops=0)
    finally:
        signal.signal(signal.SIGTERM, old_handler)

    log = (tmp_path / "trader.log").read_text()
    assert "signal SIGTERM received" in log
    assert "exit WITHOUT closing" in log
    assert "ticket=414139519" in log
    assert mt5.closed == [], "the stop closed the position"

    # a fresh start on the same state dir must take the position over, not close it
    mt5_2 = _Bridge()
    t2 = clt.LiveTrader(mt5_2, ns())
    (tmp_path / "STOP").write_text("stop")          # leave on the first loop
    t2.run(max_loops=1)
    log = (tmp_path / "trader.log").read_text()
    assert "ADOPTED own position" in log and "ticket=414139519" in log
    assert mt5_2.closed == []


def test_a_stop_file_present_at_startup_stops_before_the_first_tick(tmp_path):
    """Every restart wrote a STOP file; the engine must obey it at once.

    Before this, the STOP was only checked after the first tick, warm-up and
    LIVE line — so an engine told to stop still went through a startup's worth
    of bars. It must exit before trading anything, and still leave positions
    alone (adopted, not closed).
    """
    import json

    class _Bridge(_FakeMT5):
        def __init__(self):
            super().__init__()
            self.closed, self.ticks = [], 0

        def tick(self, _s):
            self.ticks += 1
            raise AssertionError("no tick may be read after a STOP file was found")

        def positions(self):
            return [{"ticket": 414139519, "symbol": "ETHEREUM_i", "type": "sell",
                     "volume": 0.10, "magic": 1, "price_open": 4260.0, "sl": 4300.0,
                     "tp": 4100.0, "time": datetime.now(timezone.utc).timestamp() + OFFSET}]

        def close_position(self, t):
            self.closed.append(t)
            return {"retcode": 10009}

        def account_info(self):
            return {"login": 1, "trade_mode": "demo", "balance": 2413.0,
                    "equity": 2413.0, "currency": "USD"}

        def symbol_info(self, _s):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "bid": 4260.0, "ask": 4261.0,
                    "trade_contract_size": 1.0, "trade_tick_size": 0.01,
                    "trade_tick_value": 0.01, "trade_tick_value_loss": 0.01,
                    "trade_tick_value_profit": 0.01, "point": 0.01}

        def candles(self, *a, **k):
            return []

    (tmp_path / "layout.json").write_text(json.dumps(
        {"candles": {"2": 7.0}, "bad_buckets": {"London": [], "NewYork": []},
         "engine_capital_usd": 2413.0, "clock_fix": "x"}))
    (tmp_path / "STOP").write_text("stop")
    a = argparse.Namespace(symbol="ETHEREUM_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, capital=0, risk=1.5,
                           min_h1_atr=0.0, dry_run=False, commission=0.0,
                           max_loops=0, poll=0.05, layout_only=False,
                           warmup_bars=200)
    mt5 = _Bridge()
    clt.LiveTrader(mt5, a).run(max_loops=1)
    log = (tmp_path / "trader.log").read_text()
    assert "STOP file found at startup -> exit WITHOUT closing" in log
    assert "ADOPTED own position" in log
    assert mt5.closed == []


def test_an_engine_waits_for_the_ea_instead_of_dying(tmp_path, monkeypatch):
    """Closing MT5 for a few minutes must not kill the engine.

    Their engine exited with SystemExit when the EA missed 180 s, and came back
    only because a human restarted it — with an open position unmanaged in the
    meantime. Now it waits, says so every 5 minutes, sends nothing, and leaves
    at once on a STOP file.
    """
    import json, time

    class _NoEA(_FakeMT5):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def status(self):
            self.calls += 1
            # "connected" on the 3rd status call after the grace expired
            return {"ea_connected": self.calls > 3, "age_seconds": 900}

        def tick(self, _s):
            return {"bid": 4260.0, "ask": 4261.0,
                    "time": datetime.now(timezone.utc).timestamp() + OFFSET}

        def account_info(self):
            return {"login": 1, "trade_mode": "demo", "balance": 2413.0,
                    "equity": 2413.0, "currency": "USD"}

        def symbol_info(self, _s):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "bid": 4260.0, "ask": 4261.0,
                    "trade_contract_size": 1.0, "trade_tick_size": 0.01,
                    "trade_tick_value": 0.01, "trade_tick_value_loss": 0.01,
                    "trade_tick_value_profit": 0.01, "point": 0.01}

        def candles(self, *a, **k):
            return []

        def positions(self):
            return []

    (tmp_path / "layout.json").write_text(json.dumps(
        {"candles": {"2": 7.0}, "bad_buckets": {"London": [], "NewYork": []},
         "engine_capital_usd": 2413.0, "clock_fix": "x"}))
    a = argparse.Namespace(symbol="ETHEREUM_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, capital=0, risk=1.5,
                           min_h1_atr=0.0, dry_run=False, commission=0.0,
                           max_loops=1, poll=0.02, layout_only=False,
                           warmup_bars=50, ea_wait=0.3)
    t = clt.LiveTrader(_NoEA(), a)
    t.run(max_loops=1)          # must return, not raise SystemExit
    log = (tmp_path / "trader.log").read_text()
    assert "WAITING for it" in log
    assert "EA connected again" in log


def _adopt_trader(tmp_path, comment="CHM-H1_DONCHIAN50_LONDON", magic=1):
    """A trader with one broker position that the current process did not open."""

    class _WithComment(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 300.0, "volume_step": 0.01,
                    "trade_contract_size": 1.0, "trade_tick_size": 0.01,
                    "trade_tick_value": 0.01, "point": 0.01, "trade_calc_mode": None,
                    "bid": 44573.2, "ask": 44573.4, "currency_profit": "USD"}

        def positions(self):
            return [{"ticket": 414621883, "symbol": "BITCOIN_i", "type": "sell",
                     "volume": 0.03, "magic": magic, "price_open": 46921.93,
                     "sl": 47878.08, "tp": 0.0, "profit": 65.9,
                     "comment": comment,
                     "time": datetime(2026, 12, 14, 9, 1, tzinfo=timezone.utc).timestamp() + OFFSET}]

    a = argparse.Namespace(symbol="BITCOIN_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, risk=1.5, capital=0, min_h1_atr=0.0,
                           poll=1.0, ea_wait=180.0, commission=0.0, dry_run=False)
    t = clt.LiveTrader(_WithComment(), a)
    t.measure_server_offset()
    t.setup_symbol_and_engine(2398.85)
    return t


def test_an_adopted_mother_is_handed_to_the_champion_engine_and_can_close(tmp_path):
    """BTC 414621883 stayed open 20 h: adoption filled self.mothers but nothing closed it.

    The only close path is a CLOSE event from self.eng, and the engine's state is
    rebuilt from the warmup bars — so an adopted ticket was never trailed and
    never closed. The broker comment names the engine that opened it, so the
    ticket is seeded into that engine and the champion's own rule manages it.
    """
    t = _adopt_trader(tmp_path)
    assert t.adopt_unknown_own_positions() == 1
    ctx = t.mothers["H1_DONCHIAN50_LONDON"]
    # the two keys children_eval reads on every M1 bar (it raised KeyError before)
    assert ctx["entry_bar"] > 0 and ctx["stop_dist"] > 0
    t.layout = {"candles": {"15": 3.0}, "bad_buckets": {}, "min_r": 0.0}
    t.children_eval([ctx["entry_bar"] * 60 + 98 * 60, 1, 1, 1, 1, 1])  # must not raise
    # after the warmup (which clears eng.positions) the ticket is seeded
    t.h1 = [[ctx["opened_at"] + i * 3600, 46000, 47000, 44000, 44573, 1] for i in range(5)]
    assert t.seed_adopted_strategy() == 1
    assert t.eng.positions["H1_DONCHIAN50_LONDON"]["entry"] == 46921.93
    # and the champion's CLOSE event reaches the broker
    closed = []
    t.mt5.close_position = lambda ticket, **kw: closed.append(ticket) or {"ok": True}
    t.handle_events([{"type": "CLOSE", "trade": {
        "engine": "H1_DONCHIAN50_LONDON", "net_pnl_usd": 70.0, "volume": 0.03,
        "closed_at": time.time(), "exit_reason": "donchian20_exit"}}])
    assert closed == [414621883]
    assert "H1_DONCHIAN50_LONDON" not in t.mothers


def test_an_adopted_ticket_with_no_champion_comment_says_it_is_unmanaged(tmp_path):
    """No CHM- comment -> no champion rule to hand it to; say so instead of orphaning it."""
    t = _adopt_trader(tmp_path, comment="")
    assert t.adopt_unknown_own_positions() == 1
    assert "adopted-414621883" in t.mothers
    assert t.seed_adopted_strategy() == 0
    log = (tmp_path / "trader.log").read_text()
    assert "UNMANAGED" in log


def test_a_frozen_tick_is_measured_logged_and_written_to_state(tmp_path):
    """A tick that stops advancing freezes the engine with no error at all.

    The M1 bars are gated on the tick timestamp (``b[0] + 60 <= last_tick_ts``),
    so one stale tick means no new bar, no signal and no log line — the app sits
    "4/4 RUNNING, 0 trades" for hours (2026-12-15: last tick 10:13Z, engine
    started 12:35Z, ``terminal_connected: False``). The freeze must be measured,
    logged and persisted for the Studio.
    """
    fixed = datetime(2026, 12, 15, 10, 13, tzinfo=timezone.utc).timestamp() + OFFSET
    mt5 = _FakeMT5()
    mt5.tick = lambda _s: {"time": fixed, "bid": 45000.0, "ask": 45001.0}
    t = _trader(tmp_path, mt5)
    assert t.measure_server_offset() == OFFSET
    t.last_bid, t.last_ask = 45000.0, 45001.0
    t._track_feed({"time": fixed})
    assert t.feed["last_tick_utc"] == "2026-12-15T10:13:00Z"
    assert t.feed["frozen_seconds"] == 0.0
    # the same tick again, 120 s later: the freeze is measured and said once
    t._feed_frozen_since = time.time() - 120.0
    t._track_feed({"time": fixed})
    assert t.feed["frozen_seconds"] >= 119.0
    assert "market data frozen" in (tmp_path / "trader.log").read_text()
    # the EA's own flag (file bridge: ea_hello IS status.json) reaches the state
    mt5.status = lambda: {"ea_hello": {"terminal_connected": False, "login": 0,
                                        "server_epoch": time.time() + OFFSET}}
    t._last_status_check = 0.0
    t._track_feed({"time": fixed})
    assert t.feed["terminal_connected"] is False
    assert t.feed["ea_login"] == 0
    assert "login=0" in (tmp_path / "trader.log").read_text()
    t.eng = SimpleNamespace(last_snapshot={
        "m5": {"status": "flat_no_signal", "bar_utc": "2026-12-15T10:10:00Z"},
        "h1": {"status": "outside_london_4utc", "bar_utc": "2026-12-15T10:00:00Z"}})
    t._persist_status()
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["feed"]["frozen_seconds"] >= 119.0
    assert state["feed"]["last_tick_utc"] == "2026-12-15T10:13:00Z"
    assert state["feed"]["terminal_connected"] is False
    # and the engine's own last-bar decision travels with it
    assert "m5" in state["engine_snapshot"] and "h1" in state["engine_snapshot"]


def test_the_live_loop_persists_the_feed_state_the_studio_reads(tmp_path):
    """End to end: the running loop must write feed + engine_snapshot to state.json.

    The Studio's champion_feed is only as good as this file, and it is written
    from inside the loop — a method that is never called is the failure mode that
    let 2026-12-15 pass with "4/4 RUNNING, 0 trades" and nothing in the log.
    """
    fixed = datetime(2026, 12, 15, 10, 13, tzinfo=timezone.utc).timestamp() + OFFSET

    class _Frozen(_FakeMT5):
        def tick(self, _symbol):
            return {"time": fixed, "bid": 45000.0, "ask": 45001.0}

        def account_info(self):
            return {"login": 1, "trade_mode": "demo", "balance": 2455.02,
                    "equity": 2455.02, "currency": "USD"}

        def symbol_info(self, _s):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 300.0,
                    "volume_step": 0.01, "trade_contract_size": 1.0,
                    "trade_tick_size": 0.01, "trade_tick_value": 0.01,
                    "point": 0.01, "bid": 45000.0, "ask": 45010.0,
                    "currency_profit": "USD"}

        def positions(self):
            return []

    (tmp_path / "layout.json").write_text(json.dumps(
        {"candles": {"2": 7.0}, "bad_buckets": {"London": [], "NewYork": []},
         "engine_capital_usd": 2455.02, "clock_fix": "x"}), encoding="utf-8")
    a = argparse.Namespace(symbol="BITCOIN_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, capital=0, risk=1.5,
                           min_h1_atr=0.0, dry_run=True, commission=0.0,
                           max_loops=2, poll=0.02, layout_only=False,
                           warmup_bars=5, ea_wait=0.3)
    clt.LiveTrader(_Frozen(), a).run(max_loops=2)
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["feed"]["last_tick_utc"] == "2026-12-15T10:13:00Z"
    assert state["feed"]["terminal_connected"] is None       # EA said nothing
    assert "engine_snapshot" in state


def test_a_mother_and_its_children_are_one_context_not_three(tmp_path):
    """ETH 2026-12-16: a restart collapsed a mother and its two children.

    All three carry the same engine name and self.mothers is keyed by it, so
    adopting them as separate entries made each child overwrite the mother and
    the last child overwrite the others. The mother was lost and reconcile()
    reported the two lost tickets as orphans every 15 s — 210 SAFETY ALERT lines
    by 16:49. A child belongs inside its mother's context.
    """
    class _Family(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 300.0,
                    "volume_step": 0.01, "trade_contract_size": 1.0,
                    "trade_tick_size": 0.01, "trade_tick_value": 0.01,
                    "point": 0.01, "trade_calc_mode": None, "bid": 1310.0,
                    "ask": 1310.2, "currency_profit": "USD"}

        def positions(self):
            now = datetime.now(timezone.utc).timestamp() + OFFSET - 3600
            return [
                {"ticket": 415993298, "symbol": "BITCOIN_i", "type": "sell",
                 "volume": 0.1, "magic": 1, "price_open": 1330.11, "sl": 1373.48,
                 "tp": 0.0, "comment": "CHM-H1_DONCHIAN50_LONDON", "time": now},
                {"ticket": 416058543, "symbol": "BITCOIN_i", "type": "sell",
                 "volume": 0.21, "magic": 2, "price_open": 1312.19, "sl": 1373.48,
                 "tp": 0.0, "comment": "CHC-H1_DONCHIAN50_LONDON-69", "time": now},
                {"ticket": 416060538, "symbol": "BITCOIN_i", "type": "sell",
                 "volume": 0.14, "magic": 2, "price_open": 1314.51, "sl": 1373.48,
                 "tp": 0.0, "comment": "CHC-H1_DONCHIAN50_LONDON-72", "time": now},
            ]

    a = argparse.Namespace(symbol="BITCOIN_i", state_dir=str(tmp_path),
                           magic_mother=1, magic_child=2, max_spread=0.0,
                           no_chain=False, history_csv="", layout_file="",
                           refresh_layout=False, risk=1.5, capital=0,
                           min_h1_atr=0.0, poll=1.0, ea_wait=180.0,
                           commission=0.0, dry_run=False)
    t = clt.LiveTrader(_Family(), a)
    t.measure_server_offset()
    assert t.adopt_unknown_own_positions() == 3
    ctxs = list(t.mothers.values())
    assert len(ctxs) == 1, [c.get("engine") for c in ctxs]
    ctx = ctxs[0]
    assert ctx["ticket"] == 415993298
    assert ctx["champion_engine"] == "H1_DONCHIAN50_LONDON"
    assert set(ctx["children"].values()) == {416058543, 416060538}
    assert ctx["child_ptr"] == 73                     # past candle 72
    # reconcile() must not call a known ticket an orphan
    t.reconcile()
    log = (tmp_path / "trader.log").read_text()
    assert "SAFETY ALERT" not in log
    assert "ADOPTED child ticket=416058543" in log
    # and the mother is handed to the champion engine, so its rule manages it
    t.setup_symbol_and_engine(2455.0)
    t.h1 = [[ctx["opened_at"] + i * 3600, 1300, 1350, 1290, 1310, 1] for i in range(5)]
    assert t.seed_adopted_strategy() == 1
    assert t.eng.positions["H1_DONCHIAN50_LONDON"]["entry"] == 1330.11


def test_a_genuine_orphan_is_reported_once_not_every_reconcile(tmp_path):
    """reconcile() runs every 15 s; an unknown ticket must not flood the log."""
    class _Orphan(_FakeMT5):
        def positions(self):
            return [{"ticket": 777, "symbol": "BITCOIN_i", "type": "sell",
                     "volume": 0.01, "magic": 1, "price_open": 44000.0,
                     "sl": 44100.0, "tp": 0.0, "comment": "manual",
                     "time": datetime.now(timezone.utc).timestamp() + OFFSET}]

    t = _trader(tmp_path, _Orphan())
    t.measure_server_offset()
    t.reconcile()
    t.reconcile()
    t.reconcile()
    log = (tmp_path / "trader.log").read_text()
    assert log.count("SAFETY ALERT: own position ticket=777") == 1


def test_close_that_the_broker_already_made_is_not_an_error(tmp_path):
    """A stop_loss the broker filled is a successful close, not a WARN.

    2026-12-17: ETH's stop_loss closed the mother and both children, so the
    trader's three ``trade_close`` requests all came back "position not found".
    The goal state (flat) was already true, but the log recorded three WARN
    lines and the Studio counted them as close errors.
    """
    class _AlreadyClosed(_FakeMT5):
        def close_position(self, ticket, volume=0.0, deviation=30):
            raise clt.BridgeError(
                f"EA error on 'trade_close': position {ticket} not found")

    t = _trader(tmp_path, _AlreadyClosed())
    t.a.dry_run = False
    t.close_ticket(415993298, "mother H1_DONCHIAN50_LONDON closed (stop_loss)")
    log = (tmp_path / "trader.log").read_text()
    assert "WARN close" not in log
    assert "already closed on the broker" in log
    assert t.state["stats"]["closes_already_closed"] == 1


def test_a_real_close_failure_is_still_a_warning(tmp_path):
    class _Refused(_FakeMT5):
        def close_position(self, ticket, volume=0.0, deviation=30):
            raise clt.BridgeError("EA error on 'trade_close': broker_rejected")

    t = _trader(tmp_path, _Refused())
    t.a.dry_run = False
    t.close_ticket(415993298, "mother closed")
    log = (tmp_path / "trader.log").read_text()
    assert "WARN close ticket=415993298" in log
    assert "closes_already_closed" not in t.state.get("stats", {})


def _brn_trader(tmp_path, mt5, *, warmup_bars=5):
    """A BRN trader with a real champion engine, as the brent worker runs it."""
    a = argparse.Namespace(symbol="BRN_i", state_dir=str(tmp_path),
                           magic_mother=770201, magic_child=770202, max_spread=0.0,
                           no_chain=True, history_csv="", layout_file="",
                           refresh_layout=False, warmup_bars=warmup_bars,
                           poll=1.0, dry_run=True, risk=1.5, capital=2406.08,
                           min_h1_atr=5.0, commission=0.0, ea_wait=1.0)
    t = clt.LiveTrader(mt5, a)
    t.measure_server_offset()
    t.setup_symbol_and_engine(2406.08)
    t.last_tick_ts = datetime.now(timezone.utc).timestamp()
    return t


def test_an_adopted_mother_is_seeded_into_its_engine(tmp_path):
    """BRN 418010145 sat open for two days with nothing managing it.

    Adoption only fills the trader's own map; the one close path is a CLOSE
    event from the engine, so the ticket must also be handed to the engine under
    its own name. Otherwise no stop, no trail and no exit ever applies to it and
    the broker position simply stays open.
    """
    class _BRN(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "trade_contract_size": 1.0,
                    "trade_tick_size": 0.01, "trade_tick_value": 1.0,
                    "point": 0.01, "currency_profit": "USD", "bid": 90.5,
                    "ask": 90.6}

        def positions(self):
            # opened five days before this restart, like a trade left open
            return [{"ticket": 418010145, "symbol": "BRN_i", "type": "buy",
                     "volume": 0.02, "magic": 770201, "price_open": 89.98,
                     "sl": 88.68, "tp": 0.0,
                     "comment": "CHM-H1_DONCHIAN50_LONDON",
                     "time": datetime.now(timezone.utc).timestamp() + OFFSET
                     - 5 * 86400}]

    t = _brn_trader(tmp_path, _BRN())
    assert t.adopt_unknown_own_positions() == 1
    t.do_warmup()
    assert t.eng.positions == {}          # warmup clears what it built
    assert t.seed_adopted_strategy() == 1
    pos = t.eng.positions["H1_DONCHIAN50_LONDON"]
    assert pos["adopted_ticket"] == 418010145
    assert pos["stop"] == 88.68 and pos["entry"] == 89.98
    # five days is 120 H1 bars: the champion's max-hold rule must see the real
    # age, not "0 bars" from a process that only just started
    assert pos["bars_held"] >= 100
    assert "ADOPTED->ENGINE H1_DONCHIAN50_LONDON ticket=418010145" in \
        (tmp_path / "trader.log").read_text()


def test_reconcile_reseeds_an_adopted_mother_the_engine_lost(tmp_path):
    """An adopted ticket the engine no longer holds is unmanaged — hand it back.

    reconcile() runs every 15 s. If the engine's map loses an adopted mother
    while the broker ticket is still open, the trader must put it back rather
    than leave a live position with no manager.
    """
    class _BRN(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "trade_contract_size": 1.0,
                    "trade_tick_size": 0.01, "trade_tick_value": 1.0,
                    "point": 0.01, "currency_profit": "USD", "bid": 90.5,
                    "ask": 90.6}

        def positions(self):
            return [{"ticket": 418010145, "symbol": "BRN_i", "type": "buy",
                     "volume": 0.02, "magic": 770201, "price_open": 89.98,
                     "sl": 88.68, "tp": 0.0,
                     "comment": "CHM-H1_DONCHIAN50_LONDON",
                     "time": datetime.now(timezone.utc).timestamp() + OFFSET - 3600}]

    t = _brn_trader(tmp_path, _BRN())
    t.adopt_unknown_own_positions()
    t.do_warmup()
    t.seed_adopted_strategy()
    assert "H1_DONCHIAN50_LONDON" in t.eng.positions
    # the engine's map is rebuilt from the warmup bars / a fresh engine object
    t.eng.positions.clear()
    t.reconcile()
    assert "H1_DONCHIAN50_LONDON" in t.eng.positions
    log = (tmp_path / "trader.log").read_text()
    assert "RE-SEEDED 1 adopted position(s) the engine had lost" in log
    # a known ticket is never called an orphan
    assert "SAFETY ALERT" not in log


def test_an_adopted_mother_with_no_chm_comment_is_reported_not_seeded(tmp_path):
    """Without the broker comment there is no champion rule to hand it to."""
    class _NoComment(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "trade_contract_size": 1.0,
                    "trade_tick_size": 0.01, "trade_tick_value": 1.0,
                    "point": 0.01, "currency_profit": "USD", "bid": 90.5,
                    "ask": 90.6}

        def positions(self):
            return [{"ticket": 418010145, "symbol": "BRN_i", "type": "buy",
                     "volume": 0.02, "magic": 770201, "price_open": 89.98,
                     "sl": 88.68, "tp": 0.0, "comment": "",
                     "time": datetime.now(timezone.utc).timestamp() + OFFSET - 3600}]

    t = _brn_trader(tmp_path, _NoComment())
    t.adopt_unknown_own_positions()
    t.do_warmup()
    assert t.seed_adopted_strategy() == 0
    log = (tmp_path / "trader.log").read_text()
    assert "ADOPTED but UNMANAGED ticket=418010145" in log
    # and reconcile() repeats it at most once per 5 min, not every 15 s
    t.reconcile()
    t.reconcile()
    assert log.count("ADOPTED but UNMANAGED ticket=418010145") == 1


def test_seeding_can_be_limited_to_positions_the_broker_still_holds(tmp_path):
    """A ticket the broker already closed must not come back as a phantom.

    reconcile() re-seeds what the engine lost, but only for tickets the broker
    still reports open — otherwise a close the engine never saw would be
    resurrected as a virtual position that nothing ever closes.
    """
    class _TwoMothers(_FakeMT5):
        def symbol_info(self, _symbol):
            return {"digits": 2, "volume_min": 0.01, "volume_max": 1.0,
                    "volume_step": 0.01, "trade_contract_size": 1.0,
                    "trade_tick_size": 0.01, "trade_tick_value": 1.0,
                    "point": 0.01, "currency_profit": "USD", "bid": 90.5,
                    "ask": 90.6}

        def positions(self):
            now = datetime.now(timezone.utc).timestamp() + OFFSET - 3600
            return [
                {"ticket": 9001, "symbol": "BRN_i", "type": "buy", "volume": 0.02,
                 "magic": 770201, "price_open": 89.98, "sl": 88.68, "tp": 0.0,
                 "comment": "CHM-H1_DONCHIAN50_LONDON", "time": now},
                {"ticket": 9002, "symbol": "BRN_i", "type": "buy", "volume": 0.02,
                 "magic": 770201, "price_open": 89.98, "sl": 88.68, "tp": 0.0,
                 "comment": "CHM-M5_MOMENTUM_G5_ADX20_35", "time": now},
            ]

    t = _brn_trader(tmp_path, _TwoMothers())
    assert t.adopt_unknown_own_positions() == 2
    t.do_warmup()
    # ticket 9002 was closed on the broker while the engine never knew
    assert t.seed_adopted_strategy(only_live={9001}) == 1
    assert "H1_DONCHIAN50_LONDON" in t.eng.positions
    assert "M5_MOMENTUM_G5_ADX20_35" not in t.eng.positions
