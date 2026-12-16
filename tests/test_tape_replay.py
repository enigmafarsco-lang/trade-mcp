"""Replaying the live engine on SAVED data — and never claiming more than that.

The operator's question (2026-12-11): "the engine could have traded the last 12
hours on the saved M1 and tick data" — i.e. judge the 12 hours on the bars that
are actually on disk, read-only, without waiting for the terminal.

The rules these tests lock:
  * nothing is sent to MetaTrader (the replay's "broker" only records);
  * the window is warm-started exactly like a live start, then only bars inside
    the window may produce orders;
  * "no data" and "old data" are reported as such — never as "0 trades today";
  * lots are sized from the broker's own symbol spec, or the replay refuses.
"""
from __future__ import annotations

import json
import os
import random
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trade_mcp import tape_replay as tr  # noqa: E402

NOW = 1765468800.0          # 2025-12-11 16:00Z, a fixed clock for the fixtures
SPEC = {"trade_contract_size": 1.0, "trade_tick_size": 0.01,
        "trade_tick_value": 1.0, "point": 0.01, "digits": 2,
        "volume_min": 0.01, "volume_step": 0.01, "volume_max": 10.0,
        "currency_profit": "USD"}
LAYOUT = {"version": 1, "symbol": "BITCOIN_i", "mothers": 10,
          "candles": {"1": 1.0, "2": 1.0, "3": 1.0},
          "bad_buckets": {"asia": [], "london": [], "ny": []}, "min_r": 0.0}


def _write_csv(path: Path, *, days: float = 20.0, seed: int = 3,
               now: float = NOW) -> int:
    rnd = random.Random(seed)
    px = 40000.0
    rows = ["<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<TICKVOL>,<VOL>,<SPREAD>"]
    t = now - days * 86400
    while t < now - 60:
        drift = 6.0 if (t // 3600) % 3 else -5.0
        o = px
        c = o + drift + rnd.gauss(0, 3)
        hi = max(o, c) + abs(rnd.gauss(0, 2))
        lo = min(o, c) - abs(rnd.gauss(0, 2))
        px = c
        rows.append(f"{time.strftime('%Y.%m.%d', time.gmtime(t))},"
                    f"{time.strftime('%H:%M:%S', time.gmtime(t))},"
                    f"{o:.2f},{hi:.2f},{lo:.2f},{c:.2f},{rnd.randint(5, 80)},0,20")
        t += 60
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return len(rows) - 1


def test_the_replay_reads_the_exporter_csv(tmp_path):
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    n = _write_csv(files / "BITCOIN_i_m1_2024_2026.csv", days=2)
    tape = tr.load_tape(files, "BITCOIN_i", hours=12, warmup_days=1,
                        now_fn=lambda: NOW)
    assert tape.source == "saved M1 CSV"
    assert len(tape.bars) == n                    # every row parsed
    assert tape.bars[0][0] < tape.bars[-1][0]     # sorted
    assert tape.last_utc.endswith("15:58")        # last closed M1 bar


def test_the_csv_loader_accepts_the_ea_style_and_the_exness_style(tmp_path):
    """Two writers, one loader: a comma header and a semicolon time_utc file."""
    a = tmp_path / "BITCOIN_i_m1_a.csv"
    a.write_text("Date,Time,Open,High,Low,Close,TickVolume\n"
                 "2025.12.10,10:00,40000,40010,39990,40005,12\n")
    b = tmp_path / "BITCOIN_i_m1_b.csv"
    b.write_text("time_utc,open,high,low,close,spread_points\n"
                 "2025-12-10 10:01:00,40005,40015,39995,40010,20\n")
    bars_a = tr.read_m1_csv(a)
    bars_b = tr.read_m1_csv(b)
    assert bars_a and bars_a[0][4] == 40005.0
    assert bars_b and bars_b[0][1] == 40005.0


def test_a_gap_in_the_export_is_filled_from_the_ea(tmp_path):
    """Saved data that stops early is completed by the EA's own M1 history."""
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv", days=3, now=NOW - 6 * 3600)
    asked: list[int] = []

    def rates(count):
        asked.append(count)
        out = []
        t = NOW - 6 * 3600
        px = 40200.0
        while t < NOW - 60:
            out.append({"time": t, "open": px, "high": px + 5, "low": px - 5,
                        "close": px + 1, "tick_volume": 10})
            px += 1
            t += 60
        return out

    tape = tr.load_tape(files, "BITCOIN_i", hours=12, warmup_days=1,
                        rates_fn=rates, now_fn=lambda: NOW)
    assert asked, "the EA must be asked to fill the hole"
    assert tape.bars[-1][0] >= NOW - 120, "the missing hours must be filled"


def test_saved_ticks_are_aggregated_when_there_is_no_csv(tmp_path):
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    path = files / "BITCOIN_i_ticks.csv"
    rows = ["time,bid,ask"]
    t = NOW - 3600
    while t < NOW - 60:
        for k in range(3):
            rows.append(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(t + k))},"
                        f"{40000 + k}, {40001 + k}")
        t += 60
    path.write_text("\n".join(rows) + "\n")
    tape = tr.load_tape(files, "BITCOIN_i", hours=12, warmup_days=1,
                        now_fn=lambda: NOW)
    assert tape.source.startswith("saved ticks")
    assert tape.bars and len(tape.bars) >= 55


def test_the_replay_trades_inside_the_window_only(tmp_path):
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv")
    res = tr.replay_window(files, "BITCOIN_i", hours=12, layout=LAYOUT,
                           symbol_spec=SPEC, now_fn=lambda: NOW)
    assert res["ok"] is True, res
    assert res["source"] == "saved M1 CSV"
    window_from = res["data"]["window_from_utc"]
    for trade in res["trades"]:
        assert trade["opened_utc"] >= window_from
    assert res["orders"] == len(res["trades"])
    # a warm-up ran first: the engine is not judged on its opening bars
    assert res["data"]["bars"] > res["data"]["in_window"]


def test_the_replay_never_touches_the_broker(tmp_path, monkeypatch):
    """No bridge client may be constructed while replaying."""
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv")
    import trade_mcp.bridge.file as bridge_file

    def _boom(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("the replay opened a bridge connection")

    monkeypatch.setattr(bridge_file, "FileBridge", _boom)
    res = tr.replay_window(files, "BITCOIN_i", hours=12, layout=LAYOUT,
                           symbol_spec=SPEC, now_fn=lambda: NOW)
    assert res["ok"] is True


def test_no_saved_data_is_reported_as_no_data_not_as_no_trades(tmp_path):
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    res = tr.replay_window(files, "ETHEREUM_i", hours=12, layout=LAYOUT,
                           symbol_spec=SPEC, now_fn=lambda: NOW)
    assert res["ok"] is False
    assert "no saved M1 or tick data" in res["error"]
    assert res["data"]["bars"] == 0


def test_an_old_csv_is_reported_as_old(tmp_path):
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv", days=2, now=NOW - 40 * 3600)
    res = tr.replay_window(files, "BITCOIN_i", hours=12, layout=LAYOUT,
                           symbol_spec=SPEC, now_fn=lambda: NOW)
    assert res["ok"] is False
    assert "no bar for this window" in res["error"]
    assert res["data"]["last_utc"]


def test_a_missing_layout_is_named(tmp_path):
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv")
    res = tr.replay_window(files, "BITCOIN_i", hours=12, layout=None,
                           symbol_spec=SPEC, now_fn=lambda: NOW)
    assert res["ok"] is False and "no layout" in res["error"]


def test_without_the_broker_spec_the_replay_refuses_instead_of_guessing(tmp_path):
    """Invented contract_size/tick_value would size every lot wrong."""
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv")
    res = tr.replay_window(files, "BITCOIN_i", hours=12, layout=LAYOUT,
                           symbol_spec={}, now_fn=lambda: NOW)
    assert res["ok"] is False
    assert "spec unavailable" in res["error"]
    assert res["needs"]


def test_the_studio_worker_path_reports_what_it_could_not_do(tmp_path, monkeypatch):
    fd = tmp_path / "MQL5" / "Files"
    fd.mkdir(parents=True)
    res = tr.replay_for_worker(tmp_path, "eth_demo", hours=12, files_dir=str(fd),
                               now_fn=lambda: NOW)
    assert res["worker"] == "eth_demo"
    assert res["symbol"] == "ETHEREUM_i"
    assert res["ok"] is False and res["error"]
    assert tr.replay_for_worker(tmp_path, "nope")["ok"] is False


def test_a_huge_export_is_read_from_its_end_and_agrees_with_a_full_read(tmp_path):
    """Their XAU export is 2 M rows: the window needs the tail, not the decade.

    A sliced read must produce exactly the bars the full read produces for the
    same span — a faster answer that quietly differs would be a wrong answer.
    """
    path = tmp_path / "XAUUSD_i_m1_2024_2026.csv"
    rows = ["<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<TICKVOL>,<VOL>,<SPREAD>"]
    t = NOW - 70 * 86400
    i = 0
    while t < NOW - 60:
        stamp = time.strftime("%Y.%m.%d,%H:%M:%S", time.gmtime(t))
        rows.append(f"{stamp},2000.10,2000.60,2000.00,2000.30,{10 + i % 7},0,20")
        t += 60
        i += 1
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    full = tr.read_m1_csv(path)
    tail = tr.read_m1_csv(path, tail_minutes=12 * 60 + 21 * 24 * 60 + 60,
                          tail_bytes=4 << 20)      # a first chunk smaller than the file
    assert len(full) == len(rows) - 1
    assert len(tail) < len(full)                       # it really did slice
    # ...and every field agrees, bar for bar (volume included: a slice that
    # reads the columns off by one still returns "bars", just wrong ones).
    assert tail == full[-len(tail):]
    assert tr.tail_stats(tail).get("rows_read") == len(tail)


def test_a_short_window_is_not_cut_short_by_a_small_first_chunk(tmp_path):
    """The first chunk may be too small; growing it must never truncate."""
    path = tmp_path / "BITCOIN_i_m1_2024_2026.csv"
    rows = ["Date,Time,Open,High,Low,Close,Volume"]
    t = NOW - 30 * 86400
    while t < NOW - 60:
        stamp = time.strftime("%Y.%m.%d,%H:%M:%S", time.gmtime(t))
        rows.append(f"{stamp},40000.0,40010.0,39990.0,40005.0,{1 + (t // 60) % 5}")
        t += 60
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    tape = tr.load_tape(tmp_path, "BITCOIN_i", hours=12,
                        now_fn=lambda: NOW, rates_fn=None)
    assert tape.bars
    # 12 h + 21 d of warm-up must all be there, not whatever one chunk held
    assert tape.bars[0][0] <= NOW - (12 + 21 * 24) * 3600 + 3600


def test_a_stale_export_beside_the_new_one_is_named_not_mixed_in(tmp_path):
    """Their folder: BITCOIN_i_m1_2024_2026.csv (2024, junk) + _fresh.csv.

    Reading both would put a 2024 row into a report about the last 12 hours and
    then claim "the tape starts at 2024".
    """
    fresh = tmp_path / "BITCOIN_i_m1_2024_2026_fresh.csv"
    rows = ["<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<TICKVOL>,<VOL>,<SPREAD>"]
    t = NOW - 30 * 86400
    while t < NOW - 60:
        rows.append(f"{time.strftime('%Y.%m.%d,%H:%M:%S', time.gmtime(t))},"
                    f"40000,40010,39990,40005,5,0,20")
        t += 60
    fresh.write_text("\n".join(rows) + "\n", encoding="utf-8")
    old = tmp_path / "BITCOIN_i_m1_2024_2026.csv"
    old.write_text("<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>\n"
                   "2024.01.01,00:00,1,2,0.5,1\n", encoding="utf-8")
    # the fresh one is the newest mtime, as on their disk after the export
    os.utime(old, (NOW - 90 * 86400, NOW - 90 * 86400))

    tape = tr.load_tape(tmp_path, "BITCOIN_i", hours=12,
                        now_fn=lambda: NOW, rates_fn=None)
    assert tape.bars
    assert tape.bars[0][0] > NOW - 40 * 86400           # no 2024 row on the tape
    assert tape.files == [str(fresh)]
    joined = " ".join(tape.notes)
    assert "not read" in joined and old.name in joined


def test_the_report_says_which_minutes_of_the_window_have_no_bar():
    """650 bars in a 12 h window is a hole, not a judgement on a full window."""
    full = [1750000000.0 + 60 * i for i in range(720)]
    assert "all 720 minutes" in tr.coverage_note(full, full[0], full[-1], 12)
    holed = [t for i, t in enumerate(full) if not (200 <= i < 270)]
    note = tr.coverage_note(holed, full[0], full[-1], 12)
    assert "650 of 720 minutes" in note and "missing 70 min" in note
    assert "2025-" in note            # the hole is named, not just counted
    assert "empty" in tr.coverage_note([], full[0], full[-1], 12)


def test_ea_tail_is_put_on_the_csv_s_clock_not_the_broker_clock(tmp_path, monkeypatch):
    """The exporter writes UTC; ``MqlRates.time`` is broker server time.

    On this account the offset is +7200 s, so a raw EA tail sits two hours ahead
    of the saved export: the window lost its last two hours and every session
    bucket was two hours off. The replay must shift the tail by the offset the EA
    wrote into status.json.
    """
    import trade_mcp.bridge.file as bfile

    stale = tmp_path / "stale"
    stale.mkdir()
    _write_csv(stale / "BITCOIN_i_m1_old.csv", days=0.1, now=NOW - 5 * 3600)
    (stale / "trade-mcp").mkdir()
    (stale / "trade-mcp" / "status.json").write_text(
        json.dumps({"server_offset_seconds": 7200}), encoding="utf-8")

    class _EA:
        def __init__(self, *a, **k):
            pass

        def request(self, cmd, **params):
            if cmd == "symbol_info":
                return dict(SPEC)
            if cmd == "rates":
                # server-time bars: 2 h ahead of UTC
                rows = []
                t = NOW - 2 * 3600 + 7200
                while t < NOW - 60 + 7200:
                    rows.append({"time": t, "open": 40000, "high": 40010,
                                 "low": 39990, "close": 40005, "tick_volume": 12})
                    t += 60
                return {"rates": rows}
            return {}

    monkeypatch.setattr(bfile, "FileBridge", _EA)
    lay = tmp_path / "champions-offline" / "live_state_btc"
    lay.mkdir(parents=True)
    (lay / "layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
    res = tr.replay_for_worker(tmp_path, "btc_demo", hours=2, files_dir=str(stale),
                               now_fn=lambda: NOW, ea_tail=True)
    assert res["ok"] is True, res.get("error")
    assert res["data"]["last_utc"].startswith("2025-12-11 15:5")   # NOW-60, not +2 h
    assert any("server time" in n for n in res["notes"])


def test_ea_tail_without_a_known_offset_says_so(tmp_path, monkeypatch):
    """No status.json -> the tail may be hours off, and the replay must say it."""
    import trade_mcp.bridge.file as bfile

    stale = tmp_path / "stale"
    stale.mkdir()
    _write_csv(stale / "BITCOIN_i_m1_old.csv", days=0.1, now=NOW - 5 * 3600)

    class _EA:
        def __init__(self, *a, **k):
            pass

        def request(self, cmd, **params):
            if cmd == "symbol_info":
                return dict(SPEC)
            if cmd == "rates":
                return {"rates": [{"time": NOW - 3600, "open": 40000, "high": 40010,
                                   "low": 39990, "close": 40005, "tick_volume": 12}]}
            return {}

    monkeypatch.setattr(bfile, "FileBridge", _EA)
    lay = tmp_path / "champions-offline" / "live_state_btc"
    lay.mkdir(parents=True)
    (lay / "layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
    res = tr.replay_for_worker(tmp_path, "btc_demo", hours=2, files_dir=str(stale),
                               now_fn=lambda: NOW, ea_tail=True)
    assert res["ok"] is True, res.get("error")
    assert any("no broker offset was found" in n for n in res["notes"])


def test_the_replay_carries_the_live_chain_cooldown(tmp_path):
    """A 3-loss chain forbids EVERY mother for 3000 candles.

    The live engine keeps that trigger in state.json. A replay that ignored it
    would report "the engine missed a signal" for a signal the live engine was
    forbidden to take — so the trigger must travel into the replay, and a
    blocked mother must be named as blocked rather than as traded.
    """
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv")
    kw = dict(hours=12, layout=LAYOUT, symbol_spec=SPEC, now_fn=lambda: NOW)
    free = tr.replay_window(files, "BITCOIN_i", **kw)
    assert free["ok"] is True and free["mothers"] >= 1
    assert free["chain"]["cooldown_applied"] is False

    window_start_bar = int((NOW - 12 * 3600) // 60)
    blocked = tr.replay_window(files, "BITCOIN_i", chain_cooldown=True,
                               live_triggers=[window_start_bar], **kw)
    assert blocked["mothers"] == 0
    assert blocked["mothers_skipped"] == free["mothers"]
    assert any("3-loss chain cooldown" in v for v in blocked["vetoes"])
    assert blocked["chain"]["active_at_window_end"] is True
    assert blocked["chain"]["blocks_until_bar"] == window_start_bar + \
        blocked["chain"]["cooldown_candles"]

    # a trigger older than the cooldown no longer forbids anything
    expired = tr.replay_window(files, "BITCOIN_i", chain_cooldown=True,
                               live_triggers=[window_start_bar - 99999], **kw)
    assert expired["mothers"] == free["mothers"]
    assert expired["chain"]["active_at_window_end"] is False


def test_the_worker_replay_reads_the_live_chain_state(tmp_path, monkeypatch):
    """``--worker`` must load the live state.json, not just the layout."""
    import trade_mcp.bridge.file as bfile

    stale = tmp_path / "stale"
    stale.mkdir()
    _write_csv(stale / "BITCOIN_i_m1_old.csv", days=0.1, now=NOW - 5 * 3600)

    class _EA:
        def __init__(self, *a, **k):
            pass

        def request(self, cmd, **params):
            if cmd == "symbol_info":
                return dict(SPEC)
            if cmd == "rates":
                return {"rates": [{"time": NOW - 3600, "open": 40000, "high": 40010,
                                   "low": 39990, "close": 40005, "tick_volume": 12}]}
            return {}

    monkeypatch.setattr(bfile, "FileBridge", _EA)
    lay = tmp_path / "champions-offline" / "live_state_btc"
    lay.mkdir(parents=True)
    (lay / "layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
    (lay / "state.json").write_text(
        json.dumps({"triggers": [12345, 67890]}), encoding="utf-8")
    (lay / "trader.log").write_text(
        "[2026-12-16T14:38:51Z] LIVE on BITCOIN_i (demo). poll=1.0s "
        "dry_run=False chain=ON. STOP file: x\n", encoding="utf-8")
    res = tr.replay_for_worker(tmp_path, "btc_demo", hours=2, files_dir=str(stale),
                               now_fn=lambda: NOW, ea_tail=True)
    assert res["ok"] is True, res.get("error")
    assert res["chain"]["cooldown_applied"] is True
    assert res["chain"]["triggers"] == [12345, 67890]
    assert res["live_state_file"].endswith("live_state_btc/state.json")
    assert "chain=ON" in res["chain_source"]


def test_the_worker_replay_matches_a_live_no_chain_engine(tmp_path, monkeypatch):
    """The champion algorithm runs with --no-chain; the replay must not add it."""
    import trade_mcp.bridge.file as bfile

    stale = tmp_path / "stale"
    stale.mkdir()
    _write_csv(stale / "BITCOIN_i_m1_old.csv", days=0.1, now=NOW - 5 * 3600)

    class _EA:
        def __init__(self, *a, **k):
            pass

        def request(self, cmd, **params):
            if cmd == "symbol_info":
                return dict(SPEC)
            if cmd == "rates":
                return {"rates": [{"time": NOW - 3600, "open": 40000, "high": 40010,
                                   "low": 39990, "close": 40005, "tick_volume": 12}]}
            return {}

    monkeypatch.setattr(bfile, "FileBridge", _EA)
    lay = tmp_path / "champions-offline" / "live_state_btc"
    lay.mkdir(parents=True)
    (lay / "layout.json").write_text(json.dumps(LAYOUT), encoding="utf-8")
    (lay / "state.json").write_text(json.dumps({"triggers": []}), encoding="utf-8")
    (lay / "trader.log").write_text(
        "[2026-12-16T14:38:51Z] LIVE on BITCOIN_i (demo). poll=1.0s "
        "dry_run=False chain=OFF. STOP file: x\n", encoding="utf-8")
    res = tr.replay_for_worker(tmp_path, "btc_demo", hours=2, files_dir=str(stale),
                               now_fn=lambda: NOW, ea_tail=True)
    assert res["ok"] is True, res.get("error")
    assert res["chain"]["cooldown_applied"] is False
    assert "chain=OFF" in res["chain_source"]


def test_a_hole_in_the_tape_is_named_because_it_shortens_the_h1_lookback(tmp_path):
    """A gap in the warm-up is invisible to the window coverage note.

    The engine takes the last 51 H1 bars; a hole leaves it 24, and a 24-bar
    Donchian channel is not the channel the live engine (continuous data) sees.
    The 2026-12-16 BTC replay invented a breakout this way.
    """
    files = tmp_path / "MQL5" / "Files"
    files.mkdir(parents=True)
    _write_csv(files / "BITCOIN_i_m1_2024_2026.csv", days=2)
    res = tr.replay_window(files, "BITCOIN_i", hours=12, layout=LAYOUT,
                           symbol_spec=SPEC, now_fn=lambda: NOW)
    assert res["ok"] is True, res
    # no hole in this fixture
    assert res["gaps"] == []
    assert not any("hole" in n for n in res["notes"])

    # now punch a 3-day hole in the middle of the warm-up
    import gzip
    rows = (files / "BITCOIN_i_m1_2024_2026.csv").read_text(encoding="utf-8")
    lines = rows.splitlines()
    # punch 04:00-08:00 out of every day the export holds
    body = [ln for ln in lines[1:]
            if not ("04:00:00" <= ln.split(",")[1] < "08:00:00")]
    (files / "BITCOIN_i_m1_2024_2026.csv").write_text(
        "\n".join([lines[0]] + body) + "\n", encoding="utf-8")
    punched = tr.replay_window(files, "BITCOIN_i", hours=12, layout=LAYOUT,
                               symbol_spec=SPEC, now_fn=lambda: NOW)
    assert punched["ok"] is True, punched
    assert punched["gaps"], punched["notes"]
    assert sum(g["minutes"] for g in punched["gaps"]) >= 4 * 60
    assert any("H1 look-back is short" in n for n in punched["notes"])
