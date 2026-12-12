from __future__ import annotations

import json

import pytest

from trade_mcp.candle_replay import (
    Candle,
    Tick,
    aggregate_ticks,
    discover_local_tick_files,
    load_local_tick_files,
    parse_ticks,
    replay_one_candle,
)


def test_auto_discovery_and_loading_only_real_bid_ask_quotes(tmp_path) -> None:
    logs = tmp_path / "trade-mcp-live" / "logs"
    logs.mkdir(parents=True)
    path = logs / "s1_ticks_XAUUSD_i_20261212.jsonl"
    path.write_text(
        '{"ts":1700000000,"bid":2000.0,"ask":2000.2,"ts_basis":"mt5_chart"}\n'
        '{"ts":1700000001,"bid":2000.1,"ask":2000.3,"ts_basis":"mt5_chart"}\n',
        encoding="utf-8",
    )
    found = discover_local_tick_files(tmp_path)
    assert found == [path.resolve()]
    loaded = load_local_tick_files(found)
    assert len(loaded) == 2
    assert loaded[0].ask - loaded[0].bid == pytest.approx(0.2)


def test_parse_csv_epoch_milliseconds_and_ordering() -> None:
    text = "ts,bid,ask\n1700000001000,2000.1,2000.3\n1700000000000,2000.0,2000.2\n"
    ticks = parse_ticks(text, "sample.csv")
    assert [t.ts for t in ticks] == [1700000000, 1700000001]
    assert ticks[0].ask - ticks[0].bid == pytest.approx(0.2)


def test_parse_mql_style_date_time_json_lines() -> None:
    text = "\n".join([
        json.dumps({"date": "2026.12.12", "time": "12:00:00", "bid": 2000, "ask": 2000.2}),
        json.dumps({"date": "2026.12.12", "time": "12:00:01", "bid": 2000.1, "ask": 2000.3}),
    ])
    ticks = parse_ticks(text, "ticks.jsonl")
    assert ticks[1].ts - ticks[0].ts == pytest.approx(1)


def test_naive_broker_timestamp_uses_declared_utc_offset() -> None:
    text = "timestamp,bid,ask\n2026-12-12 12:00:00,2000,2000.2\n2026-12-12 12:00:01,2000.1,2000.3\n"
    ticks = parse_ticks(text, "ticks.csv", naive_utc_offset_hours=2)
    assert ticks[0].ts == pytest.approx(1797069600)


def test_ohlc_only_is_rejected_for_intrabar_replay() -> None:
    with pytest.raises(ValueError, match="bid and ask"):
        parse_ticks("time,open,high,low,close\n2026-12-12 12:00,2000,2002,1999,2001\n", "bars.csv")


def test_aggregation_drops_unclosed_last_bucket() -> None:
    ticks = [Tick(120, 2000, 2000.2), Tick(179, 2001, 2001.2), Tick(180, 2002, 2002.2), Tick(241, 2003, 2003.2)]
    candles = aggregate_ticks(ticks, 60)
    assert [c.ts for c in candles] == [120, 180]
    assert candles[0].open == 2000
    assert candles[0].close == 2001
    assert candles[0].high == 2001
    assert candles[0].low == 2000


def test_body_entry_then_one_candle_close_with_bid_ask_pnl() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    candle_ts = 14 * 60
    candle = Candle(candle_ts, 100, 101.7, 99.9, 101.5, 0.2, [
        Tick(candle_ts + 1, 100, 100.2),
        Tick(candle_ts + 2, 101.1, 101.3),  # body reaches $1.10; buy at ask
        Tick(candle_ts + 3, 101.6, 101.8),
    ])
    candles.append(candle)
    result = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1,
        atr_multiple=1, lot=0.01, usd_per_price_unit_per_lot=100,
    )
    trade = result["trades"][0]
    assert trade["side"] == "buy"
    assert trade["entry"] == pytest.approx(101.3)
    assert trade["exit"] == pytest.approx(101.6)
    assert trade["reason"] == "bar_close"
    assert trade["net_usd"] == pytest.approx(0.3)
    assert result["summary"]["at_least_2r_count"] == 0


def test_intrabar_stop_exits_at_observed_quote() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.2, 99.8, 99.5, 0.2, [
        Tick(start + 1, 100, 100.2),
        Tick(start + 2, 101.1, 101.3),  # enter long, stop below prior ATR
        Tick(start + 3, 98.9, 99.1),     # through stop: fill at observed bid
    ]))
    result = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1,
        atr_multiple=1, lot=0.01, usd_per_price_unit_per_lot=100,
    )
    trade = result["trades"][0]
    assert trade["reason"] == "stop"
    assert trade["exit"] == pytest.approx(98.9)
    assert trade["net_usd"] < 0
