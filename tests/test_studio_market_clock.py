"""Chart coordinates match the engine; UTC reports use independently observed time."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from trade_mcp.bridge.native import NativeBridge
from trade_mcp.market_time import ChartClock, to_epoch
from trade_mcp.studio_app import StudioDataReader, _compute_time_buckets

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import daytrade_all_weather_live as aw
import daytrade_gold_demo_live as gold
import daytrade_mt5_readonly_check as probe
import record_multi_ticks_live as rec
import record_ticks_live as single

UTC = "2026-12-01T23:10:00Z"
LABEL = "2026-12-02T01:10:00"


@pytest.mark.parametrize("clock_value", [LABEL, LABEL + "+02:00"])
def test_live_clock_m1_window_recorder_and_native_chart_share_one_coordinate(
    clock_value, monkeypatch
):
    # Both clock representations were historically supported: don't shift already-aware epochs.
    clock_info = {"trade_server_time": clock_value, "utc_time": UTC}
    feed = SimpleNamespace(_call=lambda *a: clock_info)
    engine_ts, label = rec._server_now(feed)
    assert engine_ts == to_epoch(clock_value)
    assert label.tzinfo is None and label.isoformat() == LABEL
    assert gold._server_now(SimpleNamespace(call=feed._call)) == (engine_ts, label)
    assert single._server_now(feed) == aw._server_now(feed) == (engine_ts, label)
    for raw_time in (LABEL, UTC, LABEL + "+02:00"):
        next_time = raw_time.replace(":10:00", ":11:00")
        body = {
            "bars": [
                {"time": t, "open": 100, "high": 102, "low": 99, "close": 101, "tick_volume": 3}
                for t in (raw_time, next_time)
            ]
        }
        bars, _ = probe.compact_bars(body, clock=feed.chart_clock)
        assert [b[0] for b in bars] == [engine_ts, engine_ts + 60]
        bridge = NativeBridge("http://unused", "mock")
        monkeypatch.setattr(
            bridge,
            "call",
            lambda tool, *args, body=body: clock_info if tool == "get_time_information" else body,
        )
        rate = bridge._cmd_rates(symbol="NAS100_i", timeframe="M1", count=2)["rates"][0]
        assert rate["time"] == to_epoch(raw_time)  # legacy wire field unchanged
        assert rate["time_chart"] == engine_ts and rate["time_utc"] == to_epoch(UTC)
    monkeypatch.setattr("time.time", lambda: to_epoch(UTC))
    for recorder in (rec, single):
        line = json.loads(
            recorder._format_tick_line(engine_ts, 100, 101, {"bias": 0, "label": "flat"})
        )
        assert line["ts_basis"] == "mt5_chart" and line["ts"] == engine_ts
        assert line["received_ts_utc"] == to_epoch(UTC)


def test_missing_clock_is_not_replaced_by_host_time_or_an_unverified_conversion():
    with pytest.raises(probe.Blocked, match="timestamp_unverified"):
        gold._server_now(SimpleNamespace(call=lambda *a: {"utc_time": UTC}))
    clock = ChartClock.from_wire(LABEL, None)
    assert clock.history_times(LABEL) == (to_epoch(LABEL), None)
    assert clock.history_times(UTC) == (None, to_epoch(UTC))
    with pytest.raises(probe.Blocked, match="timestamp_unverified"):
        probe.compact_bars({"bars": [{"time": UTC}]}, clock=clock)


def test_utc_midnight_ledger_is_separate_from_chart_markers_and_history(tmp_path, monkeypatch):
    # Actual UTC is still Dec 1 at close. MT5 charts/ticks show Dec 2 01:10.
    logs = tmp_path / "logs"
    logs.mkdir()
    symbol = "NAS100_i"
    chart, utc = to_epoch(LABEL), to_epoch(UTC)
    row = {
        "symbol": symbol,
        "side": "buy",
        "net_pnl_usd": 4.0,
        "exit_price": 106,
        "avg_entry": 102,
        "opened_at": chart - 120,
        "closed_utc": LABEL + "Z",
        "recorded_utc": UTC,
    }
    (logs / "multi_symbol_aw_v5_trades.jsonl").write_text(json.dumps(row) + "\n")
    tick = {"ts": chart, "received_ts_utc": utc, "bid": 106, "ask": 106.2}
    (logs / "s1_ticks_NAS100_i_20261201.jsonl").write_text(json.dumps(tick) + "\n")
    reader = StudioDataReader(tmp_path, enable_mt5_history=True)
    # Exercise the MT5 source, not just a precomputed chart map: joining history on UTC would create a second bar.
    monkeypatch.setattr(
        "trade_mcp.bridge.client.MT5.candles",
        lambda *a, **k: [
            {
                "time": utc,
                "time_chart": chart,
                "time_utc": utc,
                "open": 100,
                "high": 105,
                "low": 99,
                "close": 100,
            },
            {"time": utc - 300, "time_chart": None, "time_utc": utc - 300, "open": 90, "close": 91},
        ],
    )
    monkeypatch.setattr("time.time", lambda: utc + 3)
    bars = reader.build_candles(symbol, tf="M1")
    assert bars["source"] == "MT5 + LIVE TICKS" and bars["time_basis"] == "mt5_chart"
    assert bars["count"] == 1 and bars["candles"][0]["t"] == chart
    assert bars["candles"][0]["o"] == 100 and bars["candles"][0]["c"] == 106.1
    assert bars["markers"][0]["ts"] == chart and bars["pairs"][0]["close_ts"] == chart
    assert bars["chart_now_ts"] == chart + 3
    state = reader.build_state()
    assert state["multi"]["trades"] == 1 and state["multi"]["all_pnl_usd"] == 4
    assert state["activity_feed"][0]["ts_utc"].startswith("2026-12-01T23:10")
    buckets = {b["label"]: b["trades"] for b in state["time_buckets"]}
    assert buckets["Last 5 Hours"] == buckets["Afternoon (2026-12-01)"] == 1
    curve = reader.build_pnl_curve(symbol)
    assert curve["trades_list"][0]["ts"] == utc and curve["by_day"][0]["day"] == "2026-12-01"
    # Unknown real UTC stays visible, but never gets a guessed date or a future 'last five hours' win.
    del row["recorded_utc"]
    unknown = {b["label"]: b["trades"] for b in _compute_time_buckets([row], ref_ts=utc)}
    assert unknown["UTC unverified"] == 1 and unknown["Last 5 Hours"] == 0
    # UTC-only demo orders belong in the audit feed, not at the wrong spot on the Gold chart.
    orders = [
        {"action": "DEMO_OPEN_OK", "ts_utc": UTC, "open_price": 102},
        {"action": "DEMO_OPEN_OK", "ts_utc": UTC, "opened_ts": chart, "open_price": 103},
    ]
    (logs / "gold_demo_v5_orders.jsonl").write_text("".join(json.dumps(o) + "\n" for o in orders))
    assert [m["ts"] for m in reader._collect_markers("XAUUSD_i", utc - 60, chart + 60)] == [chart]


def test_console_profit_includes_floating_once_and_names_both_components():
    assert aw._profit_line(
        {"realized_pnl_usd": 5.0, "floating_pnl_usd": -2, "net_profit_usd": 3}
    ) == ("NET PROFIT: +$3.00  |  Realized: +$5.00  |  Floating: -$2.00")
