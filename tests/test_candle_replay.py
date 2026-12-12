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
    selection_payload,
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


def test_local_loader_recovers_bad_jsonl_line_and_removes_overlap(tmp_path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    row1 = '{"ts":1700000000,"bid":2000,"ask":2000.2}'
    row2 = '{"ts":1700000001,"bid":2000.1,"ask":2000.3}'
    first = logs / "s1_ticks_XAUUSD_i_20261212.jsonl"
    second = logs / "s1_ticks_XAUUSD_i_20261213.jsonl"
    row3 = '{"ts":1700000002,"bid":2000.2,"ask":2000.4}'
    first.write_text(chr(10).join([row1, "{broken", row2]) + chr(10), encoding="utf-8")
    second.write_text(chr(10).join([row2, row3]) + chr(10), encoding="utf-8")
    stats = []
    ticks = load_local_tick_files([first, second], file_stats=stats)
    assert [tick.ts for tick in ticks] == [1700000000, 1700000001, 1700000002]
    assert sum(item["bad_lines"] for item in stats) == 1
    assert sum(item["duplicates"] for item in stats) == 1


def test_selection_payload_returns_candles_variant_trades_and_real_quotes() -> None:
    ticks = [Tick(60, 100, 100.2), Tick(61, 100.1, 100.3), Tick(120, 100.2, 100.4)]
    replay = {
        "candles": [[60, 100, 101, 99, 100.5, 0.2], [120, 100.5, 101, 100, 100.8, 0.2]],
        "variants": [{
            "key": "absolute__prior_atr", "body_model": "absolute", "stop_model": "prior_atr",
            "trades": [{"candle_ts": 60, "entry": 100.3}, {"candle_ts": 120, "entry": 100.4}],
        }],
        "replay_settings": {"speed_filter_enabled": True, "speed_lookback_ticks": 3},
    }
    data = selection_payload(ticks, replay, start_ts=60, end_ts=120, timeframe_seconds=60)
    assert len(data["candles"]) == 1
    assert len(data["variants"][0]["trades"]) == 1
    assert data["quote_count"] == 2
    assert data["quotes"][0]["spread"] == pytest.approx(0.2)
    assert data["replay_settings"]["speed_lookback_ticks"] == 3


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


def test_early_speed_filter_waits_for_configured_quotes_and_uses_elapsed_time() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.2, 99.9, 101.0, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 100.5, 100.7),  # threshold would trigger, but N=3 not yet observed
        Tick(start + 5, 101.0, 101.2),
    ]))

    filtered = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=0.4,
        speed_filter_enabled=True, speed_lookback_ticks=3, minimum_speed=0.19,
        speed_window_seconds=10,
    )
    trade = filtered["trades"][0]
    assert trade["entry_ts"] == start + 5  # no use of the later quote before it exists
    assert trade["early_speed"] == pytest.approx(0.25)  # mid changed 1.0 over 4s between first/last quote
    assert trade["speed_lookback_ticks"] == 3

    too_slow = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=0.4,
        speed_filter_enabled=True, speed_lookback_ticks=3, minimum_speed=0.26,
        speed_window_seconds=10,
    )
    assert too_slow["trades"] == []


def test_speed_filter_rejects_quote_window_that_takes_too_long() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.2, 99.9, 101.0, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 10, 100.5, 100.7),
        Tick(start + 20, 101.0, 101.2),
    ]))
    result = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=0.4,
        speed_filter_enabled=True, speed_lookback_ticks=3, minimum_speed=0.01,
        speed_window_seconds=15,
    )
    assert result["trades"] == []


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


def test_allowed_hours_gate_entries_only() -> None:
    # 15 candles: hour-of-day driven by raw ts. Candle 14 starts at ts=14*60 (00:14).
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.2, 99.9, 101.0, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 101.1, 101.3),  # body trigger
        Tick(start + 5, 101.0, 101.2),
    ]))
    base = dict(body_model="absolute", stop_model="prior_atr", body_threshold=1)
    free = replay_one_candle(candles, **base)
    assert len(free["trades"]) == 1
    # ts 14*60 is 00:14 chart-clock -> hour 0. Allow only hour 0: trade kept.
    hour0 = replay_one_candle(candles, allowed_hours={0}, **base)
    assert len(hour0["trades"]) == 1
    # Allow only hour 13: candle skipped, ATR context untouched.
    hour13 = replay_one_candle(candles, allowed_hours={13}, **base)
    assert hour13["trades"] == []
    assert len(hour13["candles"]) == len(free["candles"])  # chart unchanged
    with pytest.raises(ValueError, match="allowed_hours"):
        replay_one_candle(candles, allowed_hours=set(), **base)
    with pytest.raises(ValueError, match="allowed_hours"):
        replay_one_candle(candles, allowed_hours={24}, **base)
