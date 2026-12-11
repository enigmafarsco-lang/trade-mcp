"""The live trader must remove the broker offset before any session math.

Before 2026-12-11 the trader fed ``tick.time`` / ``rate.time`` — broker *server*
epochs — straight into UTC session rules, so every bucket was shifted by the
broker offset (UTC+2 on this account). The visible symptom was a mother being
refused as "bad-hour London" at a UTC hour the layout had never marked bad.
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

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
