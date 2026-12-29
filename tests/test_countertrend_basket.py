"""Conversion tests for the counter-trend basket engine used by the studio UI.

The app must reproduce the research lab numbers exactly, so the
second -> minute -> bar conversion is pinned here:

* one bucket per UTC minute keyed by ``floor(ts / 60)``;
* mid = (bid + ask) / 2, open = first mid of the minute, close = last mid,
  high/low = extremes of that mid;
* the minute axis is continuous, so minutes without ticks stay empty (gaps);
* session VWAP / sigma at bar *i* use only bars strictly before *i* and reset at
  the UTC date change;
* loading day files named with a ``YYYY-MM-DD`` stamp and letting ``minute_bars``
  filter by ``dfrom``/``dto`` gives the exact same bars as pre-filtering the files.
"""

from __future__ import annotations

import gzip
import json

import numpy as np
import pytest

from trade_mcp.countertrend_basket import (
    DEFAULT_SETTINGS,
    load_points,
    minute_bars,
    monthly_table,
    report,
    simulate,
)


def _ts(text: str) -> int:
    from datetime import datetime, timezone

    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp())


def test_minutes_are_buckets_of_floor_ts_over_60():
    base = _ts("2026-09-01 10:00:00")
    ts = [base + 0, base + 30, base + 59, base + 60, base + 61, base + 200]
    bid = [100.0, 100.5, 100.2, 101.0, 100.8, 99.0]
    ask = [100.2, 100.7, 100.4, 101.2, 101.0, 99.2]
    bars = minute_bars(ts, bid, ask)
    mid = [(b + a) / 2 for b, a in zip(bid, ask, strict=True)]
    # minute 0: mid 100.1, 100.6, 100.3 -> open 100.1, high 100.6, low 100.1, close 100.3
    assert bars["m0"] == base // 60
    assert bars["O"][0] == pytest.approx(mid[0])
    assert bars["H"][0] == pytest.approx(max(mid[:3]))
    assert bars["L"][0] == pytest.approx(min(mid[:3]))
    assert bars["C"][0] == pytest.approx(mid[2])
    # minute 1: mid 101.1 (100.8+101.0)/2 = 100.9 -> open 101.1, close 100.9
    assert bars["O"][1] == pytest.approx(mid[3])
    assert bars["C"][1] == pytest.approx(mid[4])
    assert bars["N"][1] == 2
    # minute 2 is a gap (next tick is at +200s => minute 3)
    assert np.isnan(bars["C"][2])
    assert bars["C"][3] == pytest.approx(mid[5])
    assert len(bars["C"]) == 4


def test_vwap_sigma_use_only_previous_bars_and_reset_per_utc_day():
    day = _ts("2026-09-01 23:50:00")
    next_day = _ts("2026-09-02 00:01:00")
    ts, bid, ask = [], [], []
    for index, offset in enumerate((0, 60, 120, 300)):
        ts.append(day + offset)
        bid.append(2000.0 + index)
        ask.append(2002.0 + index)
    for index, offset in enumerate((0, 60)):
        ts.append(next_day + offset)
        bid.append(3000.0 + index)
        ask.append(3002.0 + index)
    bars = minute_bars(ts, bid, ask)
    # first bar of a day has no history -> no vwap and no sigma yet
    assert np.isnan(bars["vwap"][0])
    assert np.isnan(bars["sigma"][0])
    assert bars["day_open"][0] == pytest.approx(bars["O"][0])
    # second bar sees only the first bar (no self-inclusion, no lookahead)
    typical0 = (bars["H"][0] + bars["L"][0] + bars["C"][0]) / 3.0
    assert bars["vwap"][1] == pytest.approx(typical0)
    assert bars["sigma"][1] == pytest.approx(0.0, abs=1e-9)
    # day change resets the accumulator: the first bar with data on 2026-09-02
    # starts a fresh session, so it has no vwap and the next bar only sees it
    day2 = [i for i, name in enumerate(bars["day"]) if name == "2026-09-02"
            and np.isfinite(bars["C"][i])]
    assert len(day2) == 2
    assert np.isnan(bars["vwap"][day2[0]])
    assert bars["sess_min"][day2[0]] == 0
    first = day2[0]
    typical_next = (bars["H"][first] + bars["L"][first] + bars["C"][first]) / 3.0
    assert bars["vwap"][day2[1]] == pytest.approx(typical_next)
    assert bars["sess_min"][day2[1]] == 1


def test_full_axis_keeps_empty_minutes_as_gaps():
    start = _ts("2026-09-01 09:00:00")
    ts = np.array([start, start + 60 * 9], dtype=np.int64)
    bid = np.array([100.0, 101.0])
    ask = np.array([100.2, 101.2])
    bars = minute_bars(ts, bid, ask)
    assert len(bars["C"]) == 10
    assert np.isnan(bars["C"][1:9]).all()
    assert bars["hours"][0] == 9
    assert bars["sess_min"][9] == 1  # second bar with data in the session


def test_day_file_window_matches_tick_day_filter(tmp_path):
    files = []
    for day, price in (("2026-09-01", 2000.0), ("2026-09-02", 2100.0)):
        path = tmp_path / f"XAUUSD_duka_{day}.jsonl.gz"
        stamp = _ts(f"{day} 10:00:00")
        with gzip.open(path, "wt", encoding="utf-8") as stream:
            for offset, step in ((0, 0.0), (30, 0.4), (60, 0.8)):
                stream.write(json.dumps({"ts": stamp + offset, "bid": price + step,
                                         "ask": price + step + 0.2}) + "\n")
        files.append(path)
    ts, bid, ask = load_points(files, dfrom="2026-09-01", dto="2026-09-01")
    assert ts.size == 3
    pref = minute_bars(ts, bid, ask)
    ts_all, bid_all, ask_all = load_points(files)
    filtered = minute_bars(ts_all, bid_all, ask_all, dfrom="2026-09-01", dto="2026-09-01")
    assert np.allclose(pref["C"], filtered["C"], equal_nan=True)
    assert np.allclose(pref["vwap"], filtered["vwap"], equal_nan=True)
    assert np.array_equal(pref["hours"], filtered["hours"])


def test_default_settings_are_the_optimised_section_29_run():
    assert DEFAULT_SETTINGS["lot"] == 0.1
    assert DEFAULT_SETTINGS["cost_per_leg"] == 3.0
    assert DEFAULT_SETTINGS["k_sigma"] == 2.0
    assert DEFAULT_SETTINGS["step"] == 2.5
    assert DEFAULT_SETTINGS["maxlegs"] == 6
    assert DEFAULT_SETTINGS["stop_steps"] == 6
    assert DEFAULT_SETTINGS["delta"] == 1.0
    assert DEFAULT_SETTINGS["time_stop"] == 300
    assert DEFAULT_SETTINGS["max_entry_z"] == 1.65
    assert DEFAULT_SETTINGS["max_sig0"] == 6.0
    assert DEFAULT_SETTINGS["max_depth_dollars"] == 2.0
    assert DEFAULT_SETTINGS["entry_mode"] == "reclaim"
    assert tuple(DEFAULT_SETTINGS["skip_hours"]) == (0, 1, 2, 3, 4, 5, 12, 13)
    assert DEFAULT_SETTINGS["recover"] is True
    assert DEFAULT_SETTINGS["recover_thr"] == -100.0


def test_simulate_and_report_are_self_consistent_on_synthetic_bars():
    minutes = 6 * 60
    start = _ts("2026-09-01 07:00:00") // 60
    close = np.full(minutes, 2000.0)
    close[30:45] = 1990.0  # a deep sell-off inside the session
    gaps = np.zeros(minutes, dtype=bool)
    gaps[:] = True
    bars = {
        "m0": start,
        "O": close.copy(),
        "H": close + 0.5,
        "L": close - 0.5,
        "C": close,
        "N": np.ones(minutes),
        "vwap": np.full(minutes, 2000.0),
        "sigma": np.full(minutes, 1.0),
        "hours": np.full(minutes, 7, dtype=np.int64),
        "sess_min": np.arange(minutes, dtype=np.int64),
        "day_open": np.full(minutes, 2000.0),
        "day": ["2026-09-01"] * minutes,
    }
    trades = simulate(bars, DEFAULT_SETTINGS)
    report_ = report(trades, DEFAULT_SETTINGS)
    assert report_["summary"]["baskets"] == len(trades)
    assert sum(report_["exits"].values()) == len(trades)
    assert sum(report_["legs"].values()) == len(trades)
    assert len(report_["monthly"]) == len(monthly_table(trades))
    for trade in trades:
        assert trade["reason"] in {"target", "stop", "recover", "timeout"}
        assert trade["legs"] >= 1

def test_csv_ticks_load_the_same_as_jsonl(tmp_path):
    """history/*/ticks.csv.gz (Alpari) must build the same bars as JSONL ticks."""
    day = "2026-11-03"
    stamp = _ts(f"{day} 10:00:00")
    rows = [(stamp, 3880.575, 3885.157), (stamp + 30, 3881.5, 3886.0),
            (stamp + 61, 3882.25, 3886.75)]
    csv_path = tmp_path / "ticks.csv.gz"
    with gzip.open(csv_path, "wt", encoding="utf-8") as stream:
        stream.write("ts,bid,ask\n")
        for ts, bid, ask in rows:
            stream.write(f"{ts}.94,{bid},{ask}\n")
    json_path = tmp_path / f"XAUUSD_duka_{day}.jsonl.gz"
    with gzip.open(json_path, "wt", encoding="utf-8") as stream:
        for ts, bid, ask in rows:
            stream.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")

    csv_ts, csv_bid, csv_ask = load_points([csv_path])
    json_ts, json_bid, json_ask = load_points([json_path])
    assert csv_ts.size == json_ts.size == 3
    assert np.array_equal(csv_ts, json_ts)
    assert np.allclose(csv_bid, json_bid) and np.allclose(csv_ask, json_ask)
    from_csv = minute_bars(csv_ts, csv_bid, csv_ask)
    from_json = minute_bars(json_ts, json_bid, json_ask)
    assert np.allclose(from_csv["C"], from_json["C"], equal_nan=True)
    # the CSV has no date in its name, so the window has to be applied on ticks
    windowed = minute_bars(csv_ts, csv_bid, csv_ask, dfrom=day, dto=day)
    assert np.allclose(windowed["C"], from_csv["C"], equal_nan=True)

def test_studio_day_bookmarks_are_readable(tmp_path):
    """~/candle-replay-days/YYYY-MM-DD.json ({"ticks": [[ts, bid, ask], ...]})."""
    day = "2026-06-08"
    stamp = _ts(f"{day} 10:00:00")
    blob = {
        "date": day,
        "source": "CandleReplayStudio",
        "ticks": [[stamp, 4000.0, 4000.6], [stamp + 30, 4001.0, 4001.6],
                  [stamp + 61, 3999.5, 4000.1]],
        "candles": {"M1": []},
    }
    path = tmp_path / f"{day}.json"
    path.write_text(json.dumps(blob), encoding="utf-8")
    ts, bid, ask = load_points([path])
    assert ts.size == 3
    assert bid[1] == pytest.approx(4001.0)
    bars = minute_bars(ts, bid, ask)
    assert bars["day"][0] == day
    assert len(bars["C"]) == 2

def test_pure_python_path_matches_numpy(monkeypatch):
    """The optional numpy path and the fallback used by a plain python3 agree."""
    np = pytest.importorskip("numpy")
    from trade_mcp import countertrend_basket as mod

    start = _ts("2026-09-01 07:00:00")
    stamps, bids, asks = [], [], []
    for minute in range(180):
        for second in (0, 20, 40):
            stamp = start + minute * 60 + second
            drift = (minute % 37) * 0.35 - 6.0
            stamps.append(stamp)
            bids.append(2000.0 + drift)
            asks.append(2000.0 + drift + 0.4)
    with_np = mod.minute_bars(stamps, bids, asks)
    monkeypatch.setattr(mod, "np", None)
    without_np = mod.minute_bars(stamps, bids, asks)

    for key in ("O", "H", "L", "C", "vwap", "sigma", "day_open"):
        assert np.allclose(np.asarray(with_np[key], dtype=float),
                           np.asarray(without_np[key], dtype=float), equal_nan=True), key
    assert list(with_np["hours"]) == list(without_np["hours"])
    assert list(with_np["sess_min"]) == list(without_np["sess_min"])
    assert list(with_np["N"]) == list(without_np["N"])
    assert with_np["day"] == without_np["day"]
    assert with_np["m0"] == without_np["m0"]

    left = mod.simulate(with_np, mod.DEFAULT_SETTINGS)
    right = mod.simulate(without_np, mod.DEFAULT_SETTINGS)
    assert [round(t["pnl"], 6) for t in left] == [round(t["pnl"], 6) for t in right]
    assert mod.summary(left) == mod.summary(right)
    assert mod.monthly_table(left) == mod.monthly_table(right)

def test_compare_reference_flags_matches_and_foreign_feeds():
    from trade_mcp.countertrend_basket import REFERENCE_MONTHS, compare_reference

    june = next(row for row in REFERENCE_MONTHS if row["month"] == "2026-06")
    perfect = [dict(month=row["month"], baskets=row["baskets"], net=row["net"],
                    pf=row["pf"], win_rate=row["win_rate"]) for row in REFERENCE_MONTHS]
    statuses = {row["month"]: row["status"] for row in compare_reference(perfect)}
    assert set(statuses.values()) == {"match"}

    foreign = [dict(month="2026-06", baskets=31, net=-5402.38, pf=0.243, win_rate=58.1),
               dict(month="2027-01", baskets=5, net=10.0, pf=1.5, win_rate=60.0)]
    rows = {row["month"]: row for row in compare_reference(foreign)}
    assert rows["2026-06"]["status"] == "different"
    assert rows["2026-06"]["reference"]["baskets"] == june["baskets"]
    assert rows["2026-07"]["status"] == "missing"
    assert rows["2027-01"]["status"] == "extra"
