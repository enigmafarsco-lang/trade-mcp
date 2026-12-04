"""Auditing real trades: pair the deals, count independent bets, refuse to convict.

The user's point is fair -- nine days of fills existed the whole time and there
was no way to get them out. `trade-mcp export` writes them; this audits them.

The traps are the same six as before, but now the data is his:
  - a deal is half a trade, so deals must pair into round trips;
  - trades open at the same time are one opinion, not three;
  - nine days cannot certify a large per-day edge either way.
"""

from __future__ import annotations

import csv
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def load_mod(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def write_csv(path: Path, rows):
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return path


def deal(ticket, pos, entry, typ, price, vol, ts, profit=0.0):
    return {"ticket": ticket, "position_id": pos, "order_id": ticket,
            "symbol": "XAUUSD_i", "type": typ, "entry": entry,
            "volume": vol, "price": price, "profit": profit, "swap": 0,
            "commission": 0, "magic": 0, "time": ts, "comment": ""}


# ------------------------------------------------------- deals pair properly

def test_a_round_trip_is_two_deals_and_one_trade(tmp_path):
    ta = load_mod("ta1", "trade_audit.py")
    rows = [deal(1, 100, "in", "buy", 3600.0, 0.10, 1000),
            deal(2, 100, "out", "sell", 3604.0, 0.10, 1300, profit=40.0)]
    out = ta.pair_deals(rows)
    assert len(out) == 1
    t = out[0]
    assert t["side"] == "buy"
    assert t["open_price"] == 3600.0 and t["close_price"] == 3604.0
    assert t["net"] == 40.0
    assert t["close_time"] - t["open_time"] == 300


def test_partial_closes_are_averaged_not_double_counted(tmp_path):
    ta = load_mod("ta2", "trade_audit.py")
    rows = [deal(1, 200, "in", "sell", 3600.0, 0.10, 1000),
            deal(2, 200, "out", "buy", 3598.0, 0.05, 1100, profit=10.0),
            deal(3, 200, "out", "buy", 3596.0, 0.05, 1200, profit=10.0)]
    out = ta.pair_deals(rows)
    assert len(out) == 1
    assert abs(out[0]["close_price"] - 3597.0) < 1e-9
    assert out[0]["net"] == 20.0

def test_an_open_position_is_not_a_trade(tmp_path):
    ta = load_mod("ta3", "trade_audit.py")
    rows = [deal(1, 300, "in", "buy", 3600.0, 0.10, 1000)]
    assert ta.pair_deals(rows) == []


# ------------------------------------------------------ simultaneous opinion

def test_overlapping_positions_are_one_bet(tmp_path):
    ta = load_mod("ta4", "trade_audit.py")
    base = 1796000000
    rows = [{"position_id": i, "symbol": "X", "side": "buy", "volume": 0.1,
             "open_time": base, "open_price": 3600, "close_time": base + 600,
             "close_price": 3601, "profit": 1, "swap": 0, "commission": 0,
             "net": 1} for i in range(10)]
    ind = ta.independent(rows)
    assert len(ind) == 1, "ten positions open at once are one opinion"


def test_sequential_positions_are_all_counted(tmp_path):
    ta = load_mod("ta5", "trade_audit.py")
    base = 1796000000
    rows = [{"position_id": i, "symbol": "X", "side": "buy", "volume": 0.1,
             "open_time": base + i * 1000, "open_price": 3600,
             "close_time": base + i * 1000 + 500, "close_price": 3601,
             "profit": 1, "swap": 0, "commission": 0, "net": 1}
            for i in range(5)]
    assert len(ta.independent(rows)) == 5


# ------------------------------------------------------------- the report

def test_audit_runs_end_to_end_and_refuses_to_convict(tmp_path):
    base = 1796000000
    rows = []
    for d in range(9):
        for k in range(4):
            t0 = base + d * 86400 + k * 3600
            rows.append({"position_id": d * 10 + k, "symbol": "X", "side": "buy",
                         "volume": 0.1, "open_time": t0, "open_price": 3600,
                         "close_time": t0 + 600, "close_price": 3601.5,
                         "points": 1.5, "profit": 1.5, "swap": 0,
                         "commission": 0, "net": 1.5, "magic": 0,
                         "comment": "", "duration_min": 10})
    path = write_csv(tmp_path / "trades.csv", rows)
    out = subprocess.run([sys.executable, str(SCRIPTS / "trade_audit.py"),
                          "--csv", str(path)],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "پروندهٔ معاملات واقعی" in out.stdout
    assert "کف تشخیص" in out.stdout
    assert "از این‌ها شرط مستقل است" in out.stdout


def test_deals_csv_is_paired_automatically(tmp_path):
    base = 1796000000
    rows = []
    for i in range(12):
        rows.append(deal(i * 2, i, "in", "buy", 3600.0, 0.1, base + i * 3600))
        rows.append(deal(i * 2 + 1, i, "out", "sell", 3603.0, 0.1,
                         base + i * 3600 + 900, profit=30.0))
    path = write_csv(tmp_path / "deals.csv", rows)
    out = subprocess.run([sys.executable, str(SCRIPTS / "trade_audit.py"),
                          "--csv", str(path)],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert "معامله          12" in out.stdout, "24 deals must become 12 trades"


def test_gate5_says_unmeasured_when_there_are_no_ticks(tmp_path, capsys):
    """Gate 5 must not claim a result it never measured.

    The branch used to be `if "mfe_points" in rows[0] or True:`, which is always
    true -- so the exit-shape section printed regardless of whether any excursion
    had been measured, and a reader could not tell "no stop effect found" from
    "nothing was checked".
    """
    import csv

    from scripts.trade_audit import main

    p = tmp_path / "trades.csv"
    fields = ["position_id", "symbol", "side", "volume", "open_time", "open_price",
              "close_time", "close_price", "points", "profit", "swap", "commission",
              "net", "magic", "comment", "duration_min", "mfe_points", "mae_points"]
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerow({"position_id": 1, "symbol": "XAUUSD_i", "side": "buy",
                    "volume": 0.01, "open_time": 1796000000, "open_price": 3600.0,
                    "close_time": 1796003600, "close_price": 3610.0, "points": 1000.0,
                    "profit": 10.0, "swap": 0, "commission": -0.14, "net": 9.86,
                    "magic": 0, "comment": "", "duration_min": 60.0,
                    "mfe_points": "", "mae_points": ""})

    try:
        main(["--csv", str(p)])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert "اندازه‌گیری نشده" in out
    assert "trade-mcp export" in out


def test_gate5_reports_numbers_when_they_exist(tmp_path, capsys):
    import csv

    from scripts.trade_audit import main

    p = tmp_path / "trades.csv"
    fields = ["position_id", "symbol", "side", "volume", "open_time", "open_price",
              "close_time", "close_price", "points", "profit", "swap", "commission",
              "net", "magic", "comment", "duration_min", "mfe_points", "mae_points"]
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        for i, (mfe, mae, net) in enumerate([(900, -40, 20.0), (850, -35, 15.0),
                                            (700, -60, 12.0), (600, -30, 8.0),
                                            (950, -45, 25.0)], start=1):
            w.writerow({"position_id": i, "symbol": "XAUUSD_i", "side": "buy",
                        "volume": 0.01, "open_time": 1796000000 + i * 86400,
                        "open_price": 3600.0, "close_time": 1796003600 + i * 86400,
                        "close_price": 3610.0, "points": 1000.0, "profit": net,
                        "swap": 0, "commission": -0.14, "net": net, "magic": 0,
                        "comment": "", "duration_min": 60.0,
                        "mfe_points": mfe, "mae_points": mae})

    try:
        main(["--csv", str(p)])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert "اندازه‌گیری‌شده" in out
    assert "بدترین MAE" in out
    assert "اندازه‌گیری نشده" not in out


def test_detection_floor_does_not_certify_itself(tmp_path, capsys):
    """The "N days needed" line must not be satisfied by the data at hand.

    With mean +44.58/day and sd 68.1 over 9 days, 2*sd/sqrt(n) is 45.4, so the
    sample is below its own floor -- correct. But the old code then printed
    "10 روز لازم است", and the 10th day would clear a floor recomputed from
    those same 10 days. The test was grading its own homework. Whenever the
    required count is <= the sample size, the report has to say so instead of
    quietly implying independence.
    """
    import csv
    import random

    from scripts.trade_audit import main

    random.seed(3)
    fields = ["position_id", "symbol", "side", "volume", "open_time", "open_price",
              "close_time", "close_price", "points", "profit", "swap", "commission",
              "net", "magic", "comment", "duration_min", "mfe_points", "mae_points"]
    p = tmp_path / "trades.csv"
    with open(p, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        i = 0
        for day in range(9):
            for _ in range(46):
                i += 1
                net = random.gauss(44.6 / 46, 68.1 / 46)
                t = 1796000000 + day * 86400 + i * 60
                w.writerow({"position_id": i, "symbol": "XAUUSD_i", "side": "buy",
                            "volume": 0.01, "open_time": t, "open_price": 3600.0,
                            "close_time": t + 600, "close_price": 3601.0,
                            "points": 100.0, "profit": net, "swap": 0,
                            "commission": 0, "net": net, "magic": 0, "comment": "",
                            "duration_min": 10.0, "mfe_points": "", "mae_points": ""})

    try:
        main(["--csv", str(p)])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    if "لازم است تا میانگین" in out:
        # if it names a number, it must also say those days are new data
        assert "دادهٔ جدیدند" in out
