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
