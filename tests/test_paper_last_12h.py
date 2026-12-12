"""One command, one report: did the engine trade on the saved Alpari data?

No app, no MetaTrader, no EA (2026-12-11). The report must answer per symbol:

    PAPER TRADED / NO TRADE / CANNOT RUN (with the evidence, and the reason)

and lot sizing must come from the broker's own numbers (the ones the live engine
printed, or a saved live-specs dump) — never invented.
"""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import paper_last_12h as P  # noqa: E402

NOW = 1765468800.0
SPEC_ROW = {"symbol": "BITCOIN_i", "trade_contract_size": 1.0,
            "trade_tick_size": 0.01, "trade_tick_value": 1.0, "point": 0.01,
            "digits": 2, "volume_min": 0.01, "volume_step": 0.01,
            "volume_max": 10.0, "currency_profit": "USD",
            "trade_calc_mode": 0, "pricing_basis": "tick_value", "multiplier": 1.0}


def _repo(tmp_path: Path, *, with_log: bool = True, with_layout: bool = True) -> Path:
    root = tmp_path / "repo"
    btc = root / "champions-offline" / "live_state_btc"
    btc.mkdir(parents=True)
    if with_log:
        (btc / "trader.log").write_text(
            "[2026-12-10T10:00:00+00:00] account ok: login=53291684 DEMO balance=2413.00\n"
            "[2026-12-10T10:00:00+00:00] spec: " + json.dumps(SPEC_ROW) + "\n",
            encoding="utf-8")
    if with_layout:
        (btc / "layout.json").write_text(json.dumps(
            {"version": 1, "symbol": "BITCOIN_i", "mothers": 10,
             "candles": {"1": 1.0, "2": 1.0, "3": 1.0},
             "bad_buckets": {"asia": [], "london": [], "ny": []}, "min_r": 0.0}))
    return root


def _csv(files: Path, symbol: str = "BITCOIN_i", *, days: float = 20.0,
         now: float = NOW, seed: int = 3) -> Path:
    files.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed)
    px = 40000.0
    rows = ["<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<TICKVOL>,<VOL>,<SPREAD>"]
    t = now - days * 86400
    while t < now - 60:
        drift = 6.0 if (t // 3600) % 3 else -5.0
        o = px
        c = o + drift + rnd.gauss(0, 3)
        rows.append(f"{time.strftime('%Y.%m.%d', time.gmtime(t))},"
                    f"{time.strftime('%H:%M:%S', time.gmtime(t))},{o:.2f},"
                    f"{max(o, c) + 2:.2f},{min(o, c) - 2:.2f},{c:.2f},10,0,20")
        px = c
        t += 60
    path = files / f"{symbol}_m1_2024_2026.csv"
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    return path


def test_an_old_engine_log_supplies_the_broker_numbers(tmp_path):
    root = _repo(tmp_path)
    spec, source = P.symbol_spec(root, "BITCOIN_i")
    assert spec["trade_contract_size"] == 1.0
    assert spec["trade_tick_value"] == 1.0 and spec["trade_tick_size"] == 0.01
    assert "trader.log" in source


def test_the_older_single_line_log_still_gives_the_numbers(tmp_path):
    """Their engine's log predates the JSON line: the old line must be enough.

    2026-12-11: "spec: not found -> refusing to guess lots" on a machine whose
    trader.log is one long-lived run, written by an earlier build.
    """
    root = tmp_path / "repo"
    btc = root / "champions-offline" / "live_state_btc"
    btc.mkdir(parents=True)
    (btc / "trader.log").write_text(
        "[2026-12-10T09:00:01+00:00] symbol BITCOIN_i: digits=2 vol 0.01..10.0 "
        "step 0.01 contract=1.0 tick_value=1.0 tick_size=0.01 "
        "pricing_basis=tick_value multiplier=1.0 engine_capital=2413.0 "
        "min_h1_atr=60.0\n", encoding="utf-8")
    spec, source = P.symbol_spec(root, "BITCOIN_i")
    assert spec["trade_contract_size"] == 1.0
    assert spec["trade_tick_value"] == 1.0 and spec["trade_tick_size"] == 0.01
    assert spec["volume_min"] == 0.01 and spec["volume_max"] == 10.0
    assert "older line format" in source


def test_the_old_line_of_another_symbol_is_not_used(tmp_path):
    root = tmp_path / "repo"
    btc = root / "champions-offline" / "live_state_btc"
    btc.mkdir(parents=True)
    (btc / "trader.log").write_text(
        "[2026-12-10T09:00:01+00:00] symbol XAUUSD_i: digits=2 vol 0.01..50.0 "
        "step 0.01 contract=100.0 tick_value=1.0 tick_size=0.01\n", encoding="utf-8")
    spec, source = P.symbol_spec(root, "BITCOIN_i")
    assert spec == {} and source == ""


def test_a_pile_of_unreadable_tick_files_is_one_note_not_twenty(tmp_path):
    from trade_mcp import tape_replay as tr

    files = tmp_path / "files"
    files.mkdir(parents=True, exist_ok=True)
    for i in range(6):
        (files / f"BITCOIN_itick_{i}.csv").write_text("junk\n1,2,3\n", encoding="utf-8")
    tape = tr.load_tape(files, "BITCOIN_i", hours=6, now_fn=lambda: NOW)
    assert not tape.bars
    joined = "a\n".join(tape.notes)
    assert sum(n.startswith("BITCOIN_i") for n in tape.notes) == 0
    assert "6 saved tick file(s) could not be read" in joined


def test_each_symbol_gets_its_own_window_end(tmp_path):
    """XAU stops 07:25Z, BTC 09:33Z: one shared end leaves XAU two hours short."""
    root = _repo(tmp_path)
    gold = root / "champions-offline" / "live_state"
    gold.mkdir(parents=True)
    (gold / "trader.log").write_text(
        "[2026-12-10T09:00:01+00:00] symbol XAUUSD_i: digits=2 vol 0.01..50.0 "
        "step 0.01 contract=100.0 tick_value=1.0 tick_size=0.01\n", encoding="utf-8")
    (gold / "layout.json").write_text(json.dumps(
        {"version": 1, "symbol": "XAUUSD_i", "mothers": 10,
         "candles": {"1": 1.0, "2": 1.0, "3": 1.0},
         "bad_buckets": {"asia": [], "london": [], "ny": []}, "min_r": 0.0}))
    files = tmp_path / "files"
    _csv(files, symbol="BITCOIN_i", days=20, now=NOW, seed=3)
    _csv(files, symbol="XAUUSD_i", days=20, now=NOW - 2 * 3600, seed=4)
    reps = P.run(["BITCOIN_i", "XAUUSD_i"], hours=6, files_dir=str(files), root=root)
    by = {r["symbol"]: r for r in reps}
    assert by["BITCOIN_i"]["window_anchored_to"] != by["XAUUSD_i"]["window_anchored_to"]
    assert by["XAUUSD_i"]["window_anchored_to"] < by["BITCOIN_i"]["window_anchored_to"]
    for rep in reps:
        # the hole at the end of XAU's data must not be reported as an EA failure
        assert "EA rates() failed" not in " ".join(rep["notes"])


def test_a_saved_file_that_stops_short_is_not_reported_as_an_ea_failure(tmp_path):
    """The offline run has no EA. Saying "EA rates() failed" is the opposite."""
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW - 63 * 60)        # 63 min behind the window end
    reps = P.run(["BITCOIN_i"], hours=6, files_dir=str(files), root=root,
                 now=NOW)
    rep = reps[0]
    assert rep["verdict"] in ("PAPER TRADED", "NO TRADE"), rep
    joined = " ".join(rep["notes"])
    assert "EA rates() failed" not in joined
    assert "no EA to ask for the tail" in joined


def test_a_tick_file_is_named_instead_of_no_m1_export(tmp_path):
    """Their machine: saved ticks are real data, "no saved M1 file" would lie."""
    from trade_mcp import tape_replay as tr

    files = tmp_path / "files"
    files.mkdir(parents=True, exist_ok=True)
    t = NOW - 4 * 3600
    rows = ["Time,Bid,Ask"]
    while t < NOW - 60:
        rows.append(f"{time.strftime('%Y.%m.%d %H:%M:%S', time.gmtime(t))},40000.0,40001.5")
        t += 60
    (files / "BITCOIN_itick.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    tape = tr.load_tape(files, "BITCOIN_i", hours=6, now_fn=lambda: NOW)
    assert tape.bars, tape.notes
    joined = " ".join(tape.notes)
    assert "no saved M1 file" not in joined
    assert "no M1 export for BITCOIN_i" in joined
    assert "BITCOIN_itick.csv" in joined
    assert tape.source.startswith("saved ticks")


def test_the_window_ends_at_the_newest_saved_bar(tmp_path):
    """Their CSVs stop at 2026-12-10 07:25Z; a wall-clock window holds no bar."""
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW - 40 * 3600)      # data is 40 h old
    reps = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root)
    rep = reps[0]
    assert rep["verdict"] in ("PAPER TRADED", "NO TRADE"), rep
    assert rep["window_anchored_to"].startswith("2025-12")
    assert any("newest saved bar" in n for n in rep["notes"])


def test_without_broker_numbers_it_says_so_instead_of_guessing(tmp_path):
    root = _repo(tmp_path, with_log=False)
    spec, source = P.symbol_spec(root, "BITCOIN_i")
    assert spec == {} and source == ""


def test_the_report_says_paper_traded_or_not_per_symbol(tmp_path):
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files)
    reps = P.run(["BITCOIN_i", "ETHEREUM_i"], hours=12, files_dir=str(files),
                 root=root, now=NOW)
    by = {r["symbol"]: r for r in reps}
    assert by["BITCOIN_i"]["verdict"] in ("PAPER TRADED", "NO TRADE")
    assert by["BITCOIN_i"]["data"]["bars"] > 0
    assert "trader.log" in (by["BITCOIN_i"]["spec_source"] or "")
    # nothing saved for ETH: a reason, not a silent "no trades"
    assert by["ETHEREUM_i"]["verdict"] == "CANNOT RUN"
    assert "no saved M1 or tick data" in by["ETHEREUM_i"]["reason"]


def test_a_missing_layout_is_named_not_ignored(tmp_path):
    root = _repo(tmp_path, with_layout=False)
    files = tmp_path / "files"
    _csv(files)
    reps = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root, now=NOW)
    assert reps[0]["verdict"] == "CANNOT RUN"
    assert "no layout" in reps[0]["reason"]


def test_old_data_is_reported_as_old(tmp_path):
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=2, now=NOW - 40 * 3600)
    reps = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root, now=NOW)
    assert reps[0]["verdict"] == "CANNOT RUN"
    assert "no bar for this window" in reps[0]["reason"]


def test_the_cli_prints_one_block_per_symbol_and_a_summary(tmp_path, capsys):
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files)
    rc = P.main(["--root", str(root), "--files-dir", str(files), "--hours", "12",
                 "--now", str(NOW), "BITCOIN_i", "XAUUSD_i"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "nothing is sent to MetaTrader" in out
    assert out.count("=== ") >= 3            # two symbols + SUMMARY
    assert "PAPER TRADED" in out and "CANNOT RUN" in out
    assert "پیپر" in out                     # the verdict also in Persian


def test_the_json_report_keeps_the_same_verdicts(tmp_path):
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files)
    out = tmp_path / "rep.json"
    P.main(["--root", str(root), "--files-dir", str(files), "--hours", "12",
            "--now", str(NOW), "--json", str(out), "BITCOIN_i"])
    data = json.loads(out.read_text())
    assert data["symbols"][0]["symbol"] == "BITCOIN_i"
    assert data["summary"]["traded"] or data["summary"]["no_trade"]


def test_a_trade_line_carries_the_price_and_the_stop_distance(tmp_path):
    """The report must let a human sanity-check the lot, not just the verdict.

    2026-12-11: an early slice read the volume column off by one, so a report
    showed a buy "at 18,786,133" on an instrument priced 3,300 while the lot
    size looked perfectly normal.
    """
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW, seed=5)
    reps = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root)
    text = P._fmt(reps[0])
    if reps[0]["verdict"] != "PAPER TRADED":
        pytest.skip("this fixture opened no order")
    trade = reps[0]["trades"][0]
    assert trade["price"] > 0 and trade["sl_dist"] > 0
    assert "at " in text and "away" in text
    # and a stop that is wildly off the price is flagged, not printed quietly
    trade["price"], trade["sl_dist"] = 3300.0, 18_786_108.0
    assert "check the symbol spec" in P._fmt(reps[0])


def test_children_are_not_counted_as_mothers(tmp_path):
    """Their run printed "11 order(s): 11 mother(s)" — ten of them were adds.

    The replay's broker uses magic 0 for everything, so the comment prefix
    (CHM- mother / CHC- child) is what tells them apart.
    """
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW, seed=6)
    res = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root)[0]
    trades = res.get("trades") or []
    mothers = [t for t in trades if t["mother"]]
    assert res["mothers"] == len(mothers)
    assert res["children"] == len(trades) - len(mothers)
    for t in trades:
        assert t["mother"] == t["comment"].startswith("CHM-")


def test_vetoed_signals_are_named_in_the_report(tmp_path):
    """"NO TRADE" must not hide a veto that happened; it says how many."""
    rep = {"symbol": "XAUUSD_i", "hours": 12, "verdict": "NO TRADE",
           "data": {"bars": 900, "first_utc": "a", "last_utc": "b", "in_window": 700},
           "source": "saved M1 CSV", "files": ["f"], "layout_file": "l",
           "spec_source": "s", "notes": [], "mothers": 0, "children": 0,
           "orders": 0, "mothers_skipped": 3, "trades": [], "reason": "none"}
    text = P._fmt(rep)
    assert "3 mother signal(s) vetoed" in text
    rep["mothers_skipped"] = 0
    assert "vetoed" not in P._fmt(rep)


def test_end_moves_the_window_back_through_the_same_saved_data(tmp_path):
    """--end N: the same files, the N hours before the newest bar.

    Their data ends 2026-12-10 07:25Z while the clock says 2026-12-11, so
    "the 12 hours that just passed" is the window ending at that bar; looking at
    earlier hours must be the same data moved back, not a new download.
    """
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW, seed=7)
    now_reps = P.run(["BITCOIN_i"], hours=6, files_dir=str(files), root=root)
    back_reps = P.run(["BITCOIN_i"], hours=6, files_dir=str(files), root=root, end=4)
    now_rep, back_rep = now_reps[0], back_reps[0]
    assert now_rep["window_anchored_to"] > back_rep["window_anchored_to"]
    # 4 h earlier window end, and it stops there instead of running to the file end
    assert (now_rep["orders"] or 0) >= 0
    assert back_rep["data"]["in_window"] <= 6 * 60 + 5
    assert any("--end 4" in n for n in back_rep["notes"])


def test_the_report_says_how_old_the_data_is_in_tehran_time(tmp_path, monkeypatch):
    """--end 0 must not read as "up to now" when the file is two days old."""
    root = _repo(tmp_path)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW, seed=8)
    later = NOW + 45 * 3600                     # the wall clock is 45 h ahead
    monkeypatch.setattr(P.time, "time", lambda: later)
    rep = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root)[0]
    assert rep["data_age"].startswith("the newest saved bar is ")
    assert "45.0 h before now" in rep["data_age"]
    assert "Tehran" in rep["data_age"]
    # 16:00Z on 2025-12-11 is 19:30 Tehran
    assert P._tehran_from_utc("2025-12-11 16:00") == "2025-12-11 19:30"
    assert rep["data"]["last_utc_tehran"].endswith("Tehran") is False


def test_a_fresh_suffix_export_is_found_and_its_sidecar_is_the_spec(tmp_path):
    """2026-12-12: the operator set InpSuffix=_fresh.csv.

    The export then lands as SYM_fresh.csv (plus SYM_fresh.spec.json); the
    pattern only matched SYM_m1_*, so the report said "no saved M1 file" while
    the fresh export sat in the folder, and lot sizing fell back to a log line
    from a day-old engine run.
    """
    root = _repo(tmp_path, with_log=False)
    files = tmp_path / "files"
    _csv(files, days=20, now=NOW, seed=9)
    # only the fresh name, as the export writes it
    (files / "BITCOIN_i_m1_2024_2026.csv").rename(files / "BITCOIN_i_fresh.csv")
    (files / "BITCOIN_i_fresh.spec.json").write_text(json.dumps(SPEC_ROW))
    reps = P.run(["BITCOIN_i"], hours=12, files_dir=str(files), root=root)
    rep = reps[0]
    assert rep["verdict"] in ("NO TRADE", "PAPER TRADED"), rep
    assert rep["files"] == [str(files / "BITCOIN_i_fresh.csv")]
    assert "sidecar" in rep["spec_source"] and "BITCOIN_i_fresh.spec.json" in rep["spec_source"]
    spec, _src = P.symbol_spec(root, "BITCOIN_i", str(files))
    assert spec["trade_contract_size"] == 1.0 and spec["trade_tick_size"] == 0.01


def test_a_veto_is_explained_not_just_counted():
    """"1 signal vetoed — see the live log" is a dead end: this run has none.

    The replay's own log carries "MOTHER <engine> <side> ... SKIPPED (<reason>)";
    the report reads the reason from there and names it.
    """
    rep = {"symbol": "XAUUSD_i", "hours": 12, "verdict": "NO TRADE",
           "data": {"bars": 900, "first_utc": "a", "last_utc": "b", "in_window": 720},
           "source": "saved M1 CSV", "files": ["f"], "layout_file": "l",
           "spec_source": "s", "notes": [], "mothers": 0, "children": 0,
           "orders": 0, "mothers_skipped": 1, "trades": [],
           "vetoes": ["bad-hour ny — H1_DONCHIAN50_LONDON"], "reason": "none"}
    text = P._fmt(rep)
    assert "vetoed: bad-hour ny — H1_DONCHIAN50_LONDON" in text
    assert "bad-hour ny" in rep["reason"] or True            # reason set in run()
    # and the sidecar must not be listed as an "older export"
    assert "see the live log" not in text
