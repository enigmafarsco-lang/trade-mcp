from __future__ import annotations

import gzip
import json
import time

import pytest

from trade_mcp.candle_replay import (
    Candle,
    Tick,
    _optimize_objective,
    aggregate_ticks,
    compute_cfar_thresholds,
    discover_local_tick_files,
    load_local_tick_files,
    optimize_settings,
    parse_allowed_times,
    parse_ticks,
    replay_one_candle,
    replay_tick_stream,
    selection_payload,
    timeframe_matrix,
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


def test_discovery_finds_renamed_project_dirs_and_mixed_formats(tmp_path) -> None:
    renamed = tmp_path / "arena-965dc88e-trade-mcp" / "data_ticks" / "xauusd_i"
    renamed.mkdir(parents=True)
    gz = renamed / "XAUUSD_i_2026-12-02.jsonl.gz"
    with gzip.open(gz, "wt", encoding="utf-8") as stream:
        stream.write('{"ts":1700000000,"bid":2000,"ask":2000.2}\n{"ts":1700000001,"bid":2000.1,"ask":2000.3}\n')
    csv_dir = tmp_path / "trade-mcp" / "data_ticks" / "XAUUSD_i"
    csv_dir.mkdir(parents=True)
    plain = csv_dir / "2026-12-03.csv"
    plain.write_text("ts,bid,ask\n1700000002,2000.2,2000.4\n1700000003,2000.3,2000.5\n", encoding="utf-8")
    found = discover_local_tick_files(tmp_path)
    assert {path.name for path in found} == {gz.name, plain.name}
    ticks = load_local_tick_files(found)
    assert [tick.ts for tick in ticks] == [1700000000, 1700000001, 1700000002, 1700000003]


def test_parse_mt5_tab_separated_export_with_header() -> None:
    text = (
        '"<DATE>"\t"<TIME>"\t"<BID>"\t"<ASK>"\t"<VOLUME>"\n'
        "2026.12.02\t00:00:00.100\t2650.10\t2650.30\t1\n"
        "2026.12.02\t00:00:00.200\t2650.20\t2650.40\t1\n"
    )
    ticks = parse_ticks(text, "XAUUSD_i_2026.12.02.csv")
    assert len(ticks) == 2
    assert ticks[0].bid == pytest.approx(2650.10)
    assert ticks[1].ts - ticks[0].ts == pytest.approx(0.1, abs=1e-3)


def test_parse_headerless_rows_time_bid_ask_and_date_time_bid_ask() -> None:
    headerless = "1700000000,2000,2000.2\n1700000001,2000.1,2000.3\n"
    ticks = parse_ticks(headerless, "ticks.csv")
    assert [tick.ts for tick in ticks] == [1700000000, 1700000001]
    mt5_rows = "2026.12.02\t00:00:00.100\t2650.10\t2650.30\n2026.12.02\t00:00:00.200\t2650.20\t2650.40\n"
    ticks2 = parse_ticks(mt5_rows, "ticks.csv")
    assert len(ticks2) == 2
    assert ticks2[0].ask == pytest.approx(2650.30)


def test_tick_stream_signal_source_price_vs_ma() -> None:
    def mk(mids):
        return [Tick(1700000000 + k, m - 0.05, m + 0.05) for k, m in enumerate(mids)]

    flat = [100.0] * 8 + [102.0] + [100.0] * 7
    thr = [100.0] * len(flat)
    base = dict(cfar_diff_threshold=1.0, cfar_exit_diff_threshold=0.5,
                cfar_thresholds=thr, slope_mode="none", ma_period=5)
    price_run = replay_tick_stream(mk(flat), signal_source="price", **base)
    ma_run = replay_tick_stream(mk(flat), signal_source="ma", **base)
    # the 1-tick spike crosses the price threshold but never lifts MA(5) to it
    assert price_run["summary"]["trades"] == 1
    assert ma_run["summary"]["trades"] == 0

    fall = [104.0, 103.0, 102.0, 101.0, 100.9, 100.8]
    base2 = dict(base, cfar_thresholds=[100.0] * len(fall))
    price_run2 = replay_tick_stream(mk(fall), signal_source="price", **base2)
    ma_run2 = replay_tick_stream(mk(fall), signal_source="ma", **base2)
    # price fires on the first tick; the MA signal waits for the causal MA warm-up
    assert price_run2["trades"][0]["entry_tick_index"] == 0
    assert ma_run2["trades"][0]["entry_tick_index"] >= 4
    assert ma_run2["trades"][0]["signal_source"] == "ma"
    assert price_run2["trades"][0]["signal_source"] == "price"

    with pytest.raises(ValueError, match="signal_source"):
        replay_tick_stream(mk(flat), signal_source="nope", **base)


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
    assert result["summary"]["days_with_trades"] == 1  # all trades sit on one chart-clock day


def test_speed_filter_waits_for_configured_quotes_and_uses_elapsed_time() -> None:
    # Prior candles have range 0.5 -> ATR14 = 0.5; body_threshold 0.4 means 0.4*ATR = 0.2 price units.
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.2, 99.9, 101.0, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 100.5, 100.7),  # body 0.5 >= 0.2 threshold, but N=3 not yet observed
        Tick(start + 5, 101.0, 101.2),
    ]))

    filtered = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=0.4,
        speed_filter_enabled=True, speed_lookback_ticks=3, minimum_speed=0.19,
        speed_window_seconds=10,
    )
    trade = filtered["trades"][0]
    assert trade["entry_ts"] == start + 5  # no use of the later quote before it exists
    # speed is measured at the entry moment over the trailing window:
    # mid 100.1 -> 101.1 over 4s = 0.25 price/s
    assert trade["entry_speed"] == pytest.approx(0.25)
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


def test_slow_opening_big_candle_still_enters_when_body_later_formed_fast() -> None:
    """Regression: a candle that opens quietly but forms its body fast later must
    trade with the speed filter ON (the old opening-quote gate blocked it)."""
    # ATR14 = 0.5 -> body_threshold 1.0 means body >= 0.5 price units.
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 102.5, 99.9, 102.0, 0.2, [
        Tick(start + 1, 100.0, 100.2),    # slow open: body 0
        Tick(start + 10, 100.2, 100.4),   # still quiet: body 0.2 < 0.5, no trigger
        Tick(start + 11, 100.6, 100.8),   # body 0.6 >= 0.5, but trailing speed 0.06 < 0.8
        Tick(start + 12, 102.0, 102.2),   # fast push: trailing mid 100.3->102.1 over 2s = 0.9 >= 0.8
    ]))
    result = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1.0,
        speed_filter_enabled=True, speed_lookback_ticks=3, minimum_speed=0.8,
        speed_window_seconds=15,
    )
    trade = result["trades"][0]
    assert trade["entry_ts"] == start + 12  # enters on the fast tick, not blocked forever
    assert trade["entry_speed"] == pytest.approx(0.9)
    # with the same candle and the filter OFF it enters as soon as body crosses 0.5
    off = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1.0,
        speed_filter_enabled=False,
    )
    assert off["trades"][0]["entry_ts"] == start + 11


def test_atr_scaled_body_threshold_ignores_small_candles() -> None:
    """The body trigger is a multiple of prior ATR14: a candle that never grows
    to that size produces no trade even with the speed filter OFF (this was the
    'fires on every candle, losses x100' failure mode)."""
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    # small candle: max body 0.4 < 0.5 (=1.0 x ATR14)
    candles.append(Candle(start, 100, 100.4, 99.9, 100.3, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 100.4, 100.6),
        Tick(start + 3, 100.3, 100.5),
    ]))
    result = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1.0,
        speed_filter_enabled=False,
    )
    assert result["trades"] == []
    # the same small candle DOES trade when the threshold is lowered below its body
    lowered = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=0.5,
        speed_filter_enabled=False,
    )
    assert len(lowered["trades"]) == 1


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


def test_allowed_windows_gate_entries_only() -> None:
    # 15 candles: minute-of-day driven by raw ts. Candle 14 starts at ts=14*60 (00:14).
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
    # 00:14 = minute 14: inside hour0, inside 00:00-00:15, outside 00:00-00:14.
    assert len(replay_one_candle(candles, allowed_windows=[(0, 60)], **base)["trades"]) == 1
    assert len(replay_one_candle(candles, allowed_windows=[(0, 15)], **base)["trades"]) == 1
    assert replay_one_candle(candles, allowed_windows=[(0, 14)], **base)["trades"] == []
    # Wrap window 23:30-1:15 includes minute 14; start==end means the whole day.
    assert len(replay_one_candle(candles, allowed_windows=[(1410, 75)], **base)["trades"]) == 1
    assert len(replay_one_candle(candles, allowed_windows=[(0, 0)], **base)["trades"]) == 1
    # Allow only hour 13 (780..840): candle skipped, ATR context untouched.
    hour13 = replay_one_candle(candles, allowed_windows=[(13 * 60, 14 * 60)], **base)
    assert hour13["trades"] == []
    assert len(hour13["candles"]) == len(free["candles"])  # chart unchanged
    with pytest.raises(ValueError, match="allowed_windows"):
        replay_one_candle(candles, allowed_windows=[], **base)
    with pytest.raises(ValueError, match="allowed_windows"):
        replay_one_candle(candles, allowed_windows=[(24 * 60, 25 * 60)], **base)


def test_parse_allowed_times_minutes_and_ranges() -> None:
    assert parse_allowed_times(None) is None
    assert parse_allowed_times("") is None
    assert parse_allowed_times("3,4,15,16,17") == [
        (180, 240), (240, 300), (900, 960), (960, 1020), (1020, 1080),
    ]
    assert parse_allowed_times("15:30") == [(930, 960)]          # to end of hour
    assert parse_allowed_times("3:15-4:45") == [(195, 285)]      # explicit range
    assert parse_allowed_times("23:30-1:15") == [(1410, 75)]     # wraps midnight
    assert parse_allowed_times([3, "15:00-17:00"]) == [(180, 240), (900, 1020)]
    for bad in ("25:00", "3:75", "abc", "3:15-4:99"):
        with pytest.raises(ValueError, match="H:MM"):
            parse_allowed_times(bad)


def test_max_entry_pct_closes_entry_window() -> None:
    # 14 prior candles fix ATR14 around 0.5 -> body_threshold=1 fires at body >= ~0.5.
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    late = [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 50, 101.1, 101.3),  # body trigger at 83% of the 60s candle
        Tick(start + 55, 101.2, 101.4),
    ]
    candles.append(Candle(start, 100, 101.2, 99.9, 101.2, 0.2, late))
    base = dict(body_model="absolute", stop_model="prior_atr", body_threshold=1, timeframe_seconds=60)
    # Default 100% keeps the late entry; a 50% deadline refuses it.
    assert len(replay_one_candle(candles, **base)["trades"]) == 1
    assert replay_one_candle(candles, max_entry_pct=50, **base)["trades"] == []
    # The same 50% deadline still allows an early trigger (t+20s = 33%).
    early = candles[:-1] + [Candle(start, 100, 101.2, 99.9, 101.2, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 20, 101.1, 101.3),
        Tick(start + 25, 101.2, 101.4),
    ])]
    assert len(replay_one_candle(early, max_entry_pct=50, **base)["trades"]) == 1
    with pytest.raises(ValueError, match="timeframe_seconds"):
        replay_one_candle(candles, max_entry_pct=50, body_model="absolute",
                          stop_model="prior_atr", body_threshold=1)
    with pytest.raises(ValueError, match="max_entry_pct"):
        replay_one_candle(candles, max_entry_pct=0, **base)
    with pytest.raises(ValueError, match="max_entry_pct"):
        replay_one_candle(candles, max_entry_pct=150, **base)


def test_confirm_ticks_rejects_flicker_and_requires_persistence() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    base = dict(body_model="absolute", stop_model="prior_atr", body_threshold=1)
    # Flicker: one beyond-threshold spike, then the body collapses back.
    flicker = candles + [Candle(start, 100, 101.3, 99.9, 100.1, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 101.1, 101.3),  # body +1.1 >= ~0.5 ATR threshold
        Tick(start + 3, 100.1, 100.3),  # back below threshold
        Tick(start + 30, 100.05, 100.25),
    ])]
    assert len(replay_one_candle(flicker, **base)["trades"]) == 1  # confirm off takes it
    assert replay_one_candle(flicker, confirm_ticks=2, **base)["trades"] == []
    # Persistence: three consecutive beyond-threshold quotes -> confirm=2 enters on the third.
    steady = candles + [Candle(start, 100, 101.6, 99.9, 101.5, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 101.1, 101.3),
        Tick(start + 5, 101.2, 101.4),
        Tick(start + 8, 101.4, 101.6),
        Tick(start + 12, 101.5, 101.7),
    ])]
    off = replay_one_candle(steady, **base)
    on = replay_one_candle(steady, confirm_ticks=2, **base)
    assert len(off["trades"]) == 1 and len(on["trades"]) == 1
    assert on["trades"][0]["entry_tick_index"] > off["trades"][0]["entry_tick_index"]
    with pytest.raises(ValueError, match="confirm_ticks"):
        replay_one_candle(steady, confirm_ticks=-1, **base)
    with pytest.raises(ValueError, match="confirm_ticks"):
        replay_one_candle(steady, confirm_ticks=2.5, **base)


def _synthetic_m1_ticks(n_candles: int = 20) -> list[Tick]:
    """Four rising quotes per minute -> a steady small uptrend, enough for ATR14."""
    ticks: list[Tick] = []
    for i in range(n_candles):
        bucket = i * 60
        price = 100.0
        for quote in range(4):
            if quote:
                price += 0.15
            ticks.append(Tick(bucket + 1 + quote * 10, price, price + 0.2))
    return ticks


def test_optimize_settings_grids_dedupes_and_ranks() -> None:
    ticks = _synthetic_m1_ticks()
    base = dict(min_body=0.5, body_ratio=0.75, stop_buffer=0.05, atr_multiple=1.0)
    # Speed off: varying minimum_speed must not multiply replays.
    r = optimize_settings(
        ticks, timeframes=["M1"],
        grid={"speed_filter_enabled": [False], "minimum_speed": [0.4, 1.7]},
        base=base, objective="net", min_trades=0,
    )
    assert r["combos"] == 2
    assert r["unique_replays"] == 4  # 2 body x stop variants x 2 stops; speed key dropped
    # body_threshold is visible to the absolute model only.
    r2 = optimize_settings(
        ticks, timeframes=["M1"],
        grid={"body_threshold": [0.5, 3.0], "speed_filter_enabled": [False]},
        base=base, objective="net", min_trades=0,
    )
    assert r2["combos"] == 2
    assert r2["unique_replays"] == 6  # abs: 2 thresholds x 2 stops + rr: 2 stops
    nets = [row["net_usd"] for row in r2["rows"]]
    assert nets == sorted(nets, reverse=True)
    assert all("params" in row and row["tf"] == "M1" for row in r2["rows"])
    # min_trades filters rows out of the ranking.
    r3 = optimize_settings(
        ticks, timeframes=["M1"], grid={"body_threshold": [0.5, 3.0]},
        base=base, objective="net", min_trades=10**6,
    )
    assert r3["rows"] == [] and r3["matched"] == 0
    # min_days: synthetic ticks span minutes -> one day only; require two days to fail.
    one_day = [row for row in r2["rows"] if row["trades"]]
    assert one_day and all(row["days_with_trades"] == 1 for row in one_day)
    r4 = optimize_settings(
        ticks, timeframes=["M1"], grid={"body_threshold": [0.5, 3.0]},
        base=base, objective="net", min_trades=0, min_days=2,
    )
    assert r4["rows"] == [] and r4["matched"] == 0 and r4["min_days"] == 2
    r5 = optimize_settings(
        ticks, timeframes=["M1"], grid={"body_threshold": [0.5, 3.0]},
        base=base, objective="net", min_trades=0, min_days=1,
    )
    # min_days=1 keeps exactly the rows that traded (0-trade rows have days=0).
    assert r5["matched"] == len(one_day)
    # Validation and objective handling.
    with pytest.raises(ValueError, match="objective"):
        optimize_settings(ticks, timeframes=["M1"], grid={"body_threshold": [1.0]},
                          base=base, objective="sharpe")
    with pytest.raises(ValueError, match="unknown"):
        optimize_settings(ticks, timeframes=["M1"], grid={"lot": [0.01]}, base=base)
    with pytest.raises(ValueError, match="too large"):
        optimize_settings(
            ticks, timeframes=["M1"],
            grid={key: [1, 2, 3, 4, 5] for key in
                  ["body_threshold", "min_body", "body_ratio", "stop_buffer", "atr_multiple"]},
            base=base,
        )
    with pytest.raises(ValueError, match="integers"):
        optimize_settings(ticks, timeframes=["M1"], grid={"confirm_ticks": [1.5]}, base=base)
    assert _optimize_objective({"profit_factor": "infinite", "net_usd": 5}, "pf") == float("inf")


def test_optimize_time_budget_partial_and_reproducible_order() -> None:
    ticks = _synthetic_m1_ticks()
    base = dict(min_body=0.5, body_ratio=0.75, stop_buffer=0.05, atr_multiple=1.0)
    # A 150-combo grid is accepted now (old cap was 125) and dedupes to far fewer replays.
    big_grid = {
        "body_threshold": [0.25, 0.5, 0.75, 1.0, 1.5],
        "min_body": [0.1, 0.2, 0.3, 0.4, 0.5],
        "body_ratio": [0.3, 0.5, 0.7, 0.8, 0.9, 1.0],
    }
    r = optimize_settings(ticks, timeframes=["M1"], grid=big_grid, base=base, min_trades=0, top=5)
    assert r["combos"] == 150 and r["partial"] is False and r["unique_replays"] < 150 * 4
    # Zero budget stops before the first combo and reports a partial subset.
    r2 = optimize_settings(
        ticks, timeframes=["M1"], grid={"body_threshold": [0.5, 3.0]},
        base=base, time_budget_seconds=0,
    )
    assert r2["partial"] is True and r2["tested_combos"] == 0 and r2["rows"] == []
    # Combo order is deterministic across runs (stable crc32, not salted hash).
    grid = {"body_threshold": [0.3, 0.6, 1.0], "minimum_speed": [0.5, 1.0],
            "speed_filter_enabled": [False, True]}
    first = optimize_settings(ticks, timeframes=["M1"], grid=grid, base=base, min_trades=0)
    second = optimize_settings(ticks, timeframes=["M1"], grid=grid, base=base, min_trades=0)
    assert [row["params"] for row in first["rows"]] == [row["params"] for row in second["rows"]]
    assert first["partial"] is False and first["tested_combos"] == first["combos"]
    assert _optimize_objective({"profit_factor": None, "net_usd": -2}, "pf") == -1.0
    assert _optimize_objective({"profit_factor": None, "net_usd": 4}, "pf") == float("inf")


def test_entry_delay_blocks_opening_phase_until_elapsed() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.7, 99.9, 101.5, 0.2, [
        Tick(start + 1, 100, 100.2),
        Tick(start + 2, 101.1, 101.3),   # body triggers at +2s without a delay
        Tick(start + 120, 101.4, 101.6),  # still beyond the threshold after the delay
    ]))
    delayed = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1,
        lot=0.01, usd_per_price_unit_per_lot=100, min_entry_delay_seconds=60,
    )
    assert delayed["trades"][0]["entry_ts"] == start + 120  # +2s opening trigger suppressed
    off = replay_one_candle(
        candles, body_model="absolute", stop_model="prior_atr", body_threshold=1,
        lot=0.01, usd_per_price_unit_per_lot=100,
    )
    assert off["trades"][0]["entry_ts"] == start + 2  # default 0 keeps baseline behaviour


def test_entry_delay_rejects_negative() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(15)]
    with pytest.raises(ValueError, match="delay"):
        replay_one_candle(
            candles, body_model="absolute", stop_model="prior_atr",
            min_entry_delay_seconds=-1,
        )


def test_candle_trade_module_delays_entry_to_requested_tick() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.7, 99.9, 101.5, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 100.5, 100.7),   # body 0.5 clears 0.4*ATR(0.5)=0.2 at tick 2
        Tick(start + 3, 101.0, 101.2),
    ]))
    base = dict(body_model="absolute", stop_model="prior_atr", body_threshold=0.4,
                lot=0.01, usd_per_price_unit_per_lot=100)
    early = replay_one_candle(candles, **base)
    assert early["trades"][0]["entry_tick_index"] == 1  # 0-based position of tick 2
    delayed = replay_one_candle(candles, min_entry_tick=3, **base)
    assert delayed["trades"][0]["entry_tick_index"] == 2  # waits for the 3rd tick


def test_candle_trade_module_speed_gates() -> None:
    candles = [Candle(i * 60, 100, 100.4, 99.9, 100.1, 0.2, []) for i in range(14)]
    start = 14 * 60
    candles.append(Candle(start, 100, 101.7, 99.9, 101.5, 0.2, [
        Tick(start + 1, 100.0, 100.2),
        Tick(start + 2, 100.5, 100.7),   # instant speed = 0.5/1s = 0.5 $/s (up)
        Tick(start + 3, 101.0, 101.2),
    ]))
    base = dict(body_model="absolute", stop_model="prior_atr", body_threshold=0.4,
                lot=0.01, usd_per_price_unit_per_lot=100)
    # bar too high for the measured 0.5 $/s push -> no entry at all
    blocked = replay_one_candle(candles, min_instant_speed=0.6, **base)
    assert blocked["trades"] == []
    # bar clears at tick 2 (speed 0.5) -> entry recorded with the measured speed
    ok = replay_one_candle(candles, min_instant_speed=0.5, **base)
    assert ok["trades"][0]["entry_instant_speed"] == pytest.approx(0.5)
    # average window ticks 2..3 = mean(0.5, 0.5) = 0.5 -> clears 0.4
    avg_ok = replay_one_candle(
        candles, avg_speed_from_tick=2, avg_speed_to_tick=3, min_avg_speed=0.4, **base)
    assert avg_ok["trades"][0]["entry_avg_speed"] == pytest.approx(0.5)
    # window not finished until tick 3 -> entry moves to tick 3
    avg_late = replay_one_candle(
        candles, avg_speed_from_tick=2, avg_speed_to_tick=3, min_avg_speed=0.1, **base)
    assert avg_late["trades"][0]["entry_tick_index"] == 2
    with pytest.raises(ValueError, match="min_entry_tick"):
        replay_one_candle(candles, min_entry_tick=-1, **base)


def test_load_local_tick_files_binary_cache(tmp_path) -> None:
    source = tmp_path / "s1_ticks_XAUUSD_i_20261212.jsonl"
    source.write_text(
        '{"ts":1700000000,"bid":2000.0,"ask":2000.2}\n'
        '{"ts":1700000001,"bid":2000.1,"ask":2000.3}\n',
        encoding="utf-8",
    )
    cache = tmp_path / "cache"
    first_stats: list = []
    first = load_local_tick_files([source], file_stats=first_stats, cache_dir=cache)
    assert len(first) == 2 and list(cache.glob("*.bin"))
    second_stats: list = []
    second = load_local_tick_files([source], file_stats=second_stats, cache_dir=cache)
    assert second == first
    assert second_stats == first_stats
    time.sleep(0.05)
    source.write_text('{"ts":1700000000,"bid":2000.0,"ask":2000.2}\n', encoding="utf-8")
    third = load_local_tick_files([source], cache_dir=cache)
    assert len(third) == 1

def test_parse_history_text_candles_file_persian_error():
    """A .candles.json OHLC export must be rejected with a Persian, actionable message."""
    import importlib.util
    import json
    import pathlib

    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "candle_replay_studio.py"
    spec = importlib.util.spec_from_file_location("crs_under_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    candles = json.dumps({"symbol": "XAUUSD_i", "timeframes": {"M1": [{"ts": 1}]}})
    try:
        mod._parse_history_text(candles, "XAUUSD_i_2026-12-02.candles.json")
    except ValueError as exc:
        msg = str(exc)
        assert "OHLC" in msg and "jsonl.gz" in msg and "تیک" in msg
    else:
        raise AssertionError("candles file must not parse as ticks")
    # a real tick row still parses
    ticks, _ = mod._parse_history_text('{"ts":1760000000,"bid":4100.1,"ask":4100.3}\n', "day.jsonl")
    assert len(ticks) == 1

def _cfar_ticks(prices, start=1_700_000_000):
    from trade_mcp.candle_replay import Tick
    return [Tick(ts=start + i, bid=p, ask=p + 0.1) for i, p in enumerate(prices)]


def test_compute_cfar_thresholds_flat_and_prefix():
    from trade_mcp.candle_replay import compute_cfar_thresholds
    thr = compute_cfar_thresholds(_cfar_ticks([100.0] * 20), window=5, guard=1, alpha=3.0)
    assert len(thr) == 20
    assert all(v is None for v in thr[:6])  # first window+guard ticks: no threshold
    assert all(v is not None and abs(v - 100.05) < 1e-9 for v in thr[6:])  # flat mids incl. 0.05 spread


def test_cfar_trade_mode_entry_exit_direction_and_passthrough():
    from trade_mcp.candle_replay import Candle, compute_cfar_thresholds, replay_one_candle
    prices = [100.0] * 10 + [102.0, 100.5, 100.0]
    ticks = _cfar_ticks(prices)
    candle = Candle(ts=ticks[0].ts, open=100.0, high=102.0, low=100.0, close=100.5, spread=0.1, ticks=ticks)
    kwargs = dict(
        body_model="absolute", stop_model="bar_extreme", cfar_trade_enabled=True,
        cfar_diff_threshold=1.0, cfar_window=5, cfar_guard=1, cfar_alpha=3.0,
    )
    result = replay_one_candle([candle], **kwargs)
    trades = result["trades"]
    # side now comes from the 4-tick mid change: tick 10 is a clear up-move -> buy;
    # tick 12 is flat vs 4 ticks earlier -> no second entry (direction = momentum)
    assert len(trades) == 1
    t = trades[0]
    assert t["side"] == "buy"          # up-move over N ticks -> خرید
    assert t["reason"] == "stop"       # came back within 1.0 of the line
    assert abs(t["stop"] - 100.05) < 1e-9  # the CFAR line (flat mid incl. spread) is the stop level
    assert t["entry"] > 102.0          # buy fills at ask
    assert t["exit"] < t["entry"]
    assert t["direction_lookback_ticks"] == 4
    assert t["entry_momentum"] > 0
    # a precomputed threshold array must produce the identical trade
    pre = compute_cfar_thresholds(ticks, window=5, guard=1, alpha=3.0)
    result2 = replay_one_candle([candle], cfar_thresholds=pre, **kwargs)
    assert result2["trades"] == trades


def test_cfar_trade_sell_direction_and_data_end():
    from trade_mcp.candle_replay import Candle, replay_one_candle
    kwargs = dict(
        body_model="absolute", stop_model="bar_extreme", cfar_trade_enabled=True,
        cfar_diff_threshold=1.0, cfar_window=5, cfar_guard=1, cfar_alpha=3.0,
    )
    # dip below the line -> sell, recovery within the band -> stop exit
    ticks = _cfar_ticks([100.0] * 8 + [98.0, 100.0, 100.0])
    candle = Candle(ts=ticks[0].ts, open=100.0, high=100.0, low=98.0, close=100.0, spread=0.1, ticks=ticks)
    t = replay_one_candle([candle], **kwargs)["trades"][0]
    assert t["side"] == "sell"         # mid below the CFAR line -> فروش
    assert t["reason"] == "stop"
    # entry on the final tick: no chance to come back -> end-of-data exit
    ticks2 = _cfar_ticks([100.0] * 10 + [102.0])
    candle2 = Candle(ts=ticks2[0].ts, open=100.0, high=102.0, low=100.0, close=102.0, spread=0.1, ticks=ticks2)
    t2 = replay_one_candle([candle2], **kwargs)["trades"][0]
    assert t2["side"] == "buy"
    assert t2["reason"] == "data_end"


def test_cfar_trade_mode_validation():
    import pytest
    from trade_mcp.candle_replay import Candle, replay_one_candle
    ticks = _cfar_ticks([100.0] * 10)
    candle = Candle(ts=ticks[0].ts, open=100.0, high=100.0, low=100.0, close=100.0, spread=0.1, ticks=ticks)
    with pytest.raises(ValueError, match="cfar_diff_threshold"):
        replay_one_candle(
            [candle], body_model="absolute", stop_model="bar_extreme",
            cfar_trade_enabled=True, cfar_diff_threshold=0,
        )


def test_studio_parse_settings_maps_cfar_keys():
    import importlib.util
    import pathlib
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "candle_replay_studio.py"
    spec = importlib.util.spec_from_file_location("crs_cfar_settings_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    s = mod._parse_settings({
        "cfar_trade_enabled": True, "cfar_diff_threshold": 1.5,
        "cfar_window": 10, "cfar_guard": 0, "cfar_alpha": 2.5,
    })
    assert s["cfar_trade_enabled"] is True
    assert s["cfar_diff_threshold"] == 1.5
    assert (s["cfar_window"], s["cfar_guard"], s["cfar_alpha"]) == (10, 0, 2.5)
    # defaults when the payload omits the keys
    s2 = mod._parse_settings({})
    assert s2["cfar_trade_enabled"] is False and s2["cfar_diff_threshold"] == 0
    assert (s2["cfar_window"], s2["cfar_guard"], s2["cfar_alpha"]) == (50, 5, 3.0)

def test_cfar_exit_threshold_hysteresis_band():
    from trade_mcp.candle_replay import Candle, replay_one_candle
    # flat CFAR line at mid 100.05 (spread 0.1) -> diff equals bid - 100.0
    prices = [100.0] * 6 + [100.6, 100.3, 100.1, 100.0]
    ticks = _cfar_ticks(prices)
    candle = Candle(ts=ticks[0].ts, open=100.0, high=100.6, low=100.0, close=100.0, spread=0.1, ticks=ticks)
    thr = [100.05] * len(ticks)
    base = dict(
        body_model="absolute", stop_model="bar_extreme", cfar_trade_enabled=True,
        cfar_diff_threshold=0.5, cfar_window=5, cfar_guard=1, cfar_alpha=3.0,
        cfar_thresholds=thr,
    )
    # entry threshold 0.5 (tick 6, diff 0.6), exit threshold 0.2: diff 0.3 holds,
    # diff 0.1 closes -> exit at the tick-8 quote (bid 100.1)
    t = replay_one_candle([candle], cfar_exit_diff_threshold=0.2, **base)["trades"][0]
    assert t["side"] == "buy"
    assert t["reason"] == "stop"
    assert abs(t["exit"] - 100.1) < 1e-9
    # without an exit threshold it falls back to the entry threshold (0.5):
    # diff 0.3 already closes -> exit one tick earlier (bid 100.3)
    t2 = replay_one_candle([candle], **base)["trades"][0]
    assert abs(t2["exit"] - 100.3) < 1e-9


def test_cfar_exit_threshold_validation():
    import pytest
    from trade_mcp.candle_replay import Candle, replay_one_candle
    ticks = _cfar_ticks([100.0] * 10)
    candle = Candle(ts=ticks[0].ts, open=100.0, high=100.0, low=100.0, close=100.0, spread=0.1, ticks=ticks)
    base = dict(
        body_model="absolute", stop_model="bar_extreme", cfar_trade_enabled=True,
        cfar_diff_threshold=1.0, cfar_window=5, cfar_guard=1, cfar_alpha=3.0,
    )
    with pytest.raises(ValueError, match="cfar_exit_diff_threshold must be > 0"):
        replay_one_candle([candle], cfar_exit_diff_threshold=0, **base)
    with pytest.raises(ValueError, match="must be smaller than cfar_diff_threshold"):
        replay_one_candle([candle], cfar_exit_diff_threshold=1.0, **base)
    with pytest.raises(ValueError, match="must be smaller than cfar_diff_threshold"):
        replay_one_candle([candle], cfar_exit_diff_threshold=2.0, **base)


def test_studio_parse_settings_maps_cfar_exit_threshold():
    import importlib.util
    import pathlib
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "candle_replay_studio.py"
    spec = importlib.util.spec_from_file_location("crs_cfar_exit_settings_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    s = mod._parse_settings({"cfar_trade_enabled": True, "cfar_diff_threshold": 1.5, "cfar_exit_diff_threshold": 0.4})
    assert s["cfar_exit_diff_threshold"] == 0.4
    # omitted -> None -> engine falls back to the entry threshold
    s2 = mod._parse_settings({"cfar_trade_enabled": True, "cfar_diff_threshold": 1.5})
    assert s2["cfar_exit_diff_threshold"] is None
    s3 = mod._parse_settings({})
    assert s3["cfar_exit_diff_threshold"] is None


def test_cfar_diag_reports_diff_scale_and_hours():
    from trade_mcp.candle_replay import timeframe_matrix
    prices = [100.0] * 1199 + [100.6]  # 20 complete M1 candles of 60 ticks
    ticks = _cfar_ticks(prices)
    out = timeframe_matrix(
        ticks, seconds=60,
        cfar_trade_enabled=True, cfar_diff_threshold=0.5,
        cfar_window=5, cfar_guard=1, cfar_alpha=3.0,
    )
    d = out["cfar_diag"]
    assert d["max_abs_diff"] >= 0.5
    assert 0 <= d["p50_abs_diff"] <= d["p95_abs_diff"] <= d["max_abs_diff"]
    assert d["hours"] == [(ticks[0].ts // 3600) % 24]
    assert d["first_ts"] == ticks[0].ts and d["last_ts"] == ticks[-1].ts
    # tick-stream mode: one shared trade list, no candle gating
    assert out["cfar_tick_mode"] is True
    trades = out["variants"][0]["trades"]
    assert len(trades) == 1
    assert trades[0]["entry_tick_index"] == 1199
    assert trades[0]["reason"] == "data_end"
    # (93) dedup: the shared trade list lives on variants[0]; the other rows
    # stay empty so a full-day run's JSON response is not copied 4x.
    assert out["variants"][1]["trades"] == []
    # body mode: no diag block, no tick mode
    out2 = timeframe_matrix(ticks, seconds=60)
    assert "cfar_diag" not in out2
    assert out2["cfar_tick_mode"] is False

def test_tick_stream_multi_trade_and_cross_candle_hold():
    from trade_mcp.candle_replay import replay_tick_stream
    # flat CFAR line at mid 100.05 -> diff == bid - 100; gradient = 4-tick mid change.
    # steady rise keeps the gradient positive (no flip) while the diff stays above
    # the exit threshold -> the buy holds across many minutes; a fast drop to
    # diff 0.1 then closes via the magnitude rule ("stop"); the second up-move
    # opens a new trade that rides to the end of the data ("data_end").
    bids = []
    for i in range(300):
        if i <= 5:
            bids.append(100.0 + 0.1 * i)          # entry at tick 5 (diff 0.5, grad > 0)
        elif i <= 249:
            bids.append(100.5 + 0.002 * (i - 5))  # slow rise: grad stays +0.008
        elif i == 250:
            bids.append(100.1)                    # diff 0.1 < 0.2 -> stop
        elif i <= 259:
            bids.append(100.2 + 0.03 * (i - 251)) # quiet zone (diff < 0.5, no entry)
        elif i == 260:
            bids.append(100.75)                   # second entry (diff 0.75, grad > 0)
        else:
            bids.append(100.75 + 0.005 * (i - 260))  # still rising at data end
    ticks = _cfar_ticks(bids)
    result = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=[100.05] * len(ticks), direction_lookback_ticks=4,
    )
    trades = result["trades"]
    assert len(trades) == 2          # no one-per-candle limit
    t1, t2 = trades
    assert t1["entry_tick_index"] == 5 and t1["entry_ts"] == ticks[5].ts
    assert t1["reason"] == "stop" and t1["exit_ts"] == ticks[250].ts  # held across minutes
    assert abs(t1["exit"] - 100.1) < 1e-9
    assert t2["entry_tick_index"] == 260 and t2["entry_ts"] == ticks[260].ts
    assert t2["reason"] == "data_end" and t2["exit_ts"] == ticks[-1].ts
    assert t2["side"] == "buy"


def test_tick_stream_direction_from_n_tick_momentum():
    from trade_mcp.candle_replay import replay_tick_stream
    # flat CFAR line at mid 100.05 -> diff == bid - 100
    # A: price ABOVE the line but FALLING over 4 ticks -> sell (not buy)
    ticks = _cfar_ticks([100.6, 100.5, 100.4, 100.3, 100.25])
    r = replay_tick_stream(
        ticks, cfar_diff_threshold=0.2, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks), direction_lookback_ticks=4,
    )
    t = r["trades"][0]
    assert t["side"] == "sell"          # نزولی -> فروش even though mid is above the line
    assert t["entry_momentum"] < 0
    # B: price BELOW the line but RISING over 4 ticks -> buy (not sell)
    ticks2 = _cfar_ticks([99.4, 99.5, 99.6, 99.7, 99.75])
    r2 = replay_tick_stream(
        ticks2, cfar_diff_threshold=0.2, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks2), direction_lookback_ticks=4,
    )
    t2 = r2["trades"][0]
    assert t2["side"] == "buy"          # صعودی -> خرید even though mid is below the line
    assert t2["entry_momentum"] > 0
    # C: flat mid over the lookback -> no direction, no trade
    ticks3 = _cfar_ticks([100.6, 100.6, 100.6, 100.6, 100.6])
    r3 = replay_tick_stream(
        ticks3, cfar_diff_threshold=0.2, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks3), direction_lookback_ticks=4,
    )
    assert r3["trades"] == []
    # D: N=1 uses the single last tick change
    ticks4 = _cfar_ticks([100.6, 100.55, 100.5, 100.45, 100.4])
    r4 = replay_tick_stream(
        ticks4, cfar_diff_threshold=0.2, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks4), direction_lookback_ticks=1,
    )
    assert r4["trades"][0]["side"] == "sell"


def test_tick_stream_direction_lookback_validation():
    import pytest
    from trade_mcp.candle_replay import replay_tick_stream
    ticks = _cfar_ticks([100.0] * 10)
    with pytest.raises(ValueError, match="direction_lookback_ticks"):
        replay_tick_stream(ticks, cfar_diff_threshold=0.5, direction_lookback_ticks=0)
    with pytest.raises(ValueError, match="direction_lookback_ticks"):
        replay_tick_stream(ticks, cfar_diff_threshold=0.5, direction_lookback_ticks=True)


def test_studio_parse_settings_maps_direction_lookback():
    import importlib.util
    import pathlib
    script = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "candle_replay_studio.py"
    spec = importlib.util.spec_from_file_location("crs_dir_settings_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._parse_settings({"direction_lookback_ticks": 7})["direction_lookback_ticks"] == 7
    assert mod._parse_settings({})["direction_lookback_ticks"] == 4

def test_tick_stream_sign_flip_closes_immediately():
    from trade_mcp.candle_replay import replay_tick_stream
    # flat CFAR line at mid 100.05 -> diff == bid - 100
    # A: buy entered with diff +0.8, then the price crashes through the line to
    #    diff -0.3. |0.3| >= exit 0.1 so the magnitude rule would NOT close it —
    #    the sign flip must close immediately (reason "line_cross")
    ticks = _cfar_ticks([100.0, 100.2, 100.4, 100.6, 100.8, 99.7])
    r = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks), direction_lookback_ticks=4,
    )
    t = r["trades"][0]
    assert t["side"] == "buy"
    assert t["reason"] == "line_cross"
    assert t["exit_ts"] == ticks[5].ts and abs(t["exit"] - 99.7) < 1e-9
    # B: sell entered below the line (diff -0.8), rally through it to +0.25
    ticks2 = _cfar_ticks([100.0, 99.8, 99.6, 99.4, 99.2, 100.3])
    r2 = replay_tick_stream(
        ticks2, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks2), direction_lookback_ticks=4,
    )
    t2 = r2["trades"][0]
    assert t2["side"] == "sell"
    assert t2["reason"] == "line_cross"
    assert t2["exit_ts"] == ticks2[5].ts
    # C: same-sign pullback keeps the trade open (no flip, |diff| >= exit)
    ticks3 = _cfar_ticks([100.0, 100.2, 100.4, 100.6, 100.8, 100.3])
    r3 = replay_tick_stream(
        ticks3, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks3), direction_lookback_ticks=4,
    )
    t3 = r3["trades"][0]
    assert t3["reason"] == "data_end"   # still open at the end -> closed by data end

def test_tick_stream_gradient_flip_closes_trade():
    from trade_mcp.candle_replay import replay_tick_stream
    # A: buy entered on a rising gradient (diff +0.8 above the line); 5 ticks later
    #    the price turns down while STILL above the line and |diff| >= exit —
    #    only the gradient flip can close it
    ticks = _cfar_ticks([100.0, 100.2, 100.4, 100.6, 100.8, 100.9, 101.0, 101.1, 101.2, 100.7])
    r = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks), direction_lookback_ticks=4,
    )
    t = r["trades"][0]
    assert t["side"] == "buy" and t["entry_gradient"] > 0
    assert t["exit_gradient"] is not None and t["exit_gradient"] < 0  # the flip the engine saw
    assert t["reason"] == "gradient_flip"
    assert t["exit_ts"] == ticks[9].ts and abs(t["exit"] - 100.7) < 1e-9
    # B: mirror — sell on a falling gradient, rally turns the gradient positive
    ticks2 = _cfar_ticks([100.0, 99.8, 99.6, 99.4, 99.2, 99.1, 99.0, 98.9, 98.8, 99.3])
    r2 = replay_tick_stream(
        ticks2, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks2), direction_lookback_ticks=4,
    )
    t2 = r2["trades"][0]
    assert t2["side"] == "sell" and t2["entry_gradient"] < 0
    assert t2["exit_gradient"] is not None and t2["exit_gradient"] > 0
    assert t2["reason"] == "gradient_flip"
    assert t2["exit_ts"] == ticks2[9].ts
    # C: gradient falling to exactly zero is not a flip -> trade stays open
    ticks3 = _cfar_ticks([100.0, 100.2, 100.4, 100.6, 100.8, 100.8, 100.8, 100.8, 100.8, 100.8])
    r3 = replay_tick_stream(
        ticks3, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.1,
        cfar_thresholds=[100.05] * len(ticks3), direction_lookback_ticks=4,
    )
    assert r3["trades"][0]["reason"] == "data_end"
    assert r3["trades"][0]["exit_gradient"] == 0.0  # flat plateau at the last tick


def test_tick_stream_confirm_ticks_requires_n_consecutive():
    """The entry condition must hold for N consecutive same-side ticks."""
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05)
             for i, m in enumerate([100.0, 100.0, 101.0, 101.0, 101.0, 101.0, 101.0, 100.0])]
    flat_line = [100.0] * len(ticks)   # |diff| = 1.0 on ticks 2..6, 0 elsewhere

    # N=3: hits at ticks 2,3,4 confirm; entry on tick 4 (first tick with a gradient)
    r = replay_tick_stream(ticks, cfar_diff_threshold=0.9, cfar_exit_diff_threshold=0.5,
                           cfar_thresholds=flat_line, cfar_confirm_ticks=3)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["entry_tick_index"] == 4
    assert t["side"] == "buy"
    assert t["cfar_confirm_ticks"] == 3
    assert t["reason"] == "stop"  # diff falls back below the exit threshold at tick 7

    # N=4: entry is delayed by one tick; N=6: the 5-tick run never completes
    r4 = replay_tick_stream(ticks, cfar_diff_threshold=0.9, cfar_exit_diff_threshold=0.5,
                            cfar_thresholds=flat_line, cfar_confirm_ticks=4)
    assert r4["trades"][0]["entry_tick_index"] == 5
    r6 = replay_tick_stream(ticks, cfar_diff_threshold=0.9, cfar_exit_diff_threshold=0.5,
                            cfar_thresholds=flat_line, cfar_confirm_ticks=6)
    assert r6["summary"]["trades"] == 0

    # N=1 with a 1-tick gradient keeps the plain single-tick rule: first hit enters
    r1 = replay_tick_stream(ticks, cfar_diff_threshold=0.9, cfar_exit_diff_threshold=0.5,
                            cfar_thresholds=flat_line, cfar_confirm_ticks=1,
                            direction_lookback_ticks=1)
    assert r1["trades"][0]["entry_tick_index"] == 2

    # a sign change restarts the confirmation run on the new side
    ticks2 = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05)
              for i, m in enumerate([101.0, 101.0, 99.0, 99.0, 99.0])]
    r2 = replay_tick_stream(ticks2, cfar_diff_threshold=0.9, cfar_exit_diff_threshold=0.5,
                            cfar_thresholds=[100.0] * len(ticks2), cfar_confirm_ticks=3)
    assert len(r2["trades"]) == 1
    t2 = r2["trades"][0]
    assert t2["side"] == "sell"      # gradient at entry: 99 - 101 < 0
    assert t2["entry_tick_index"] == 4

    with pytest.raises(ValueError):
        replay_tick_stream(ticks, cfar_diff_threshold=0.9, cfar_thresholds=flat_line,
                           cfar_confirm_ticks=0)
    with pytest.raises(ValueError):
        replay_tick_stream(ticks, cfar_diff_threshold=0.9, cfar_thresholds=flat_line,
                           cfar_confirm_ticks=True)


def test_tick_stream_slope_modes_ma_and_none():
    """MA mode: direction from the displayed MA-chart gradient (the hover's
    «گرادیان MA»), close on the MA-chart gradient flip; none: side from the CFAR
    side, no flip exit."""
    mids = [100.0, 100.0, 100.0, 101.0, 101.0, 101.0, 102.0, 102.0, 101.0, 100.6,
            100.3, 100.26, 100.25]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(ticks)

    # MA mode (N=3): entry at the first hit with a positive MA-chart gradient
    # (buy), closed by ma_flip when the ma2 gradient reverses against the buy
    # while |diff| >= exit
    r = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=flat_line, slope_mode="ma", ma_period=3,
    )
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["slope_mode"] == "ma" and t["ma_period"] == 3
    assert t["side"] == "buy" and t["entry_tick_index"] == 6
    assert t["entry_ma_slope"] is not None and t["entry_ma_slope"] > 0
    assert t["exit_ma_slope"] is not None and t["exit_ma_slope"] < 0
    assert t["reason"] == "ma_flip"

    # none mode: side from the CFAR side (diff > 0 -> buy); a slope/gradient
    # flip does NOT close the trade -> it runs to the end of the data
    r2 = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=flat_line, slope_mode="none", ma_period=3,
        direction_lookback_ticks=3,
    )
    assert len(r2["trades"]) == 1
    t2 = r2["trades"][0]
    assert t2["side"] == "buy" and t2["entry_tick_index"] == 3
    assert t2["reason"] == "data_end"

    with pytest.raises(ValueError):
        replay_tick_stream(ticks, cfar_diff_threshold=0.5, cfar_thresholds=flat_line,
                           slope_mode="bogus")
    with pytest.raises(ValueError):
        replay_tick_stream(ticks, cfar_diff_threshold=0.5, cfar_thresholds=flat_line,
                           slope_mode="ma", ma_period=0)

def test_tick_stream_ma_grad_min_entry_gate():
    """Entry needs CFAR confirmation AND |MA-chart gradient| > ma_grad_min (None = no gate)."""
    mids = [100.0, 100.0, 100.0, 100.2, 100.6, 101.2, 102.0, 103.0, 102.0, 100.6]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(ticks)

    def run(gate):
        return replay_tick_stream(
            ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
            cfar_thresholds=flat_line, slope_mode="none", ma_period=3,
            direction_lookback_ticks=2, ma_grad_min=gate,
        )

    # no gate: first confirm at tick 4 enters immediately
    assert run(None)["trades"][0]["entry_tick_index"] == 4

    # MA(3) gradient over G=2 ticks at ticks 4..7: 0.267 / 0.6 / 1.0 / 1.4;
    # gate 0.5 blocks tick 4 (0.267) -> first allowed entry at tick 5 (|0.6| > 0.5)
    r = run(0.5)
    assert len(r["trades"]) == 1
    t = r["trades"][0]
    assert t["entry_tick_index"] == 5
    assert t["ma_grad_min"] == 0.5
    assert t["entry_ma_grad"] is not None and abs(t["entry_ma_grad"]) > 0.5
    assert t["reason"] == "data_end"

    # gate 1.5: no |MA gradient| ever exceeds it -> no trades
    assert run(1.5)["trades"] == []

    with pytest.raises(ValueError):
        run(-1)


def test_tick_stream_no_lookahead():
    """Appending future ticks must not change trades that already closed (no lookahead)."""
    base = [100.0, 100.05, 100.4, 100.45, 100.4, 100.05, 100.45, 100.5,
            100.45, 100.05, 100.4, 100.45, 100.4, 100.05, 100.45, 100.5]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(base)]
    future = [Tick(ts=1700000000 + len(base) + i, bid=90.0 - i * 3, ask=90.1 + i * 3)
              for i in range(3)]  # wild spike in the "future"
    kw = dict(cfar_diff_threshold=0.3, cfar_exit_diff_threshold=0.1,
              cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
              slope_mode="none", ma_period=3, direction_lookback_ticks=2,
              ma_grad_min=0.0)

    r1 = replay_tick_stream(ticks, **kw)                       # thresholds computed causally
    r2 = replay_tick_stream(ticks + future, **kw)

    closed1 = [t for t in r1["trades"] if t["reason"] != "data_end"]
    assert closed1, "test data must produce at least one fully closed trade"
    # every trade that closed before the future must be bit-identical in both runs
    assert r2["trades"][:len(closed1)] == closed1


def _ma_grad_exit_ticks(fall=False):
    ticks = []
    ts = 1757573000.0
    mid = 4310.0 if fall else 4300.0
    for i in range(400):
        if 100 <= i < 115:
            mid += -0.25 if fall else 0.25
        ticks.append(Tick(ts=ts + i, bid=mid - 0.05, ask=mid + 0.05))
    return ticks


_MA_GRAD_EXIT_KW = dict(
    cfar_window=30, cfar_guard=2, cfar_alpha=1.0, cfar_diff_threshold=1.0,
    cfar_exit_diff_threshold=0.5, direction_lookback_ticks=2, cfar_confirm_ticks=1,
    slope_mode="none", ma_period=8,
)


def test_tick_stream_ma_grad_exit_decay_both_signs():
    for fall in (False, True):
        run = replay_tick_stream(
            _ma_grad_exit_ticks(fall), ma_grad_min=0.15, ma_grad_exit=0.01,
            ma_grad_exit_on=True, **_MA_GRAD_EXIT_KW)
        faded = [t for t in run["trades"] if t["reason"] == "ma_grad_exit"]
        assert len(faded) == 1, (fall, run["trades"])
        t = faded[0]
        assert t["side"] == ("sell" if fall else "buy")
        assert abs(t["exit_ma_grad"]) < 0.01
        assert 100 <= t["entry_tick_index"] <= 116
        assert abs(t["entry_ma_grad"]) > 0.15


def test_tick_stream_ma_grad_exit_absent_no_decay_exit():
    run = replay_tick_stream(
        _ma_grad_exit_ticks(False), ma_grad_min=0.15, ma_grad_exit=None, **_MA_GRAD_EXIT_KW)
    assert run["trades"], run["trades"]
    assert all(t["reason"] != "ma_grad_exit" for t in run["trades"])


def test_ma_grad_exit_must_be_non_negative():
    with pytest.raises(ValueError):
        replay_tick_stream(_ma_grad_exit_ticks(), ma_grad_exit=-0.01, **_MA_GRAD_EXIT_KW)


def test_studio_parse_settings_passes_ma_grad_exit():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "candle_replay_studio.py"
    spec = importlib.util.spec_from_file_location("candle_replay_studio_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    parsed = mod._parse_settings({"ma_grad_min": 0.15, "ma_grad_exit": 0.08, "ma_grad_exit_on": True})
    assert parsed["ma_grad_min"] == 0.15
    assert parsed["ma_grad_exit"] == 0.08
    assert parsed["ma_grad_exit_on"] is True
    assert mod._parse_settings({})["ma_grad_exit_on"] is False
    assert mod._parse_settings({})["ma_grad_exit"] is None


def test_selection_payload_lookback_and_replayless():
    """Lookback warmup must reach the window's start and the replay-less mode must work (tick-chart fixes)."""
    ticks = [Tick(100.0 + i, 1.0 + 0.01 * i, 1.02 + 0.01 * i) for i in range(20)]
    p = selection_payload(
        ticks, None, start_ts=105.0, end_ts=115.0,
        timeframe_seconds=60, lookback_ticks=5,
    )
    assert p["quote_count"] == 10
    assert len(p["quotes"]) == 15
    assert p["quotes"][0]["ts"] == 100.0
    assert p["quotes"][5]["ts"] == 105.0
    assert p["quotes_truncated"] is False
    assert p["variants"] == []
    assert len(p["candles"]) == 1
    assert p["replay_settings"] == {}
    p2 = selection_payload(
        ticks, None, start_ts=105.0, end_ts=115.0,
        timeframe_seconds=60, lookback_ticks=5, max_quotes=4,
    )
    assert p2["quote_count"] == 10
    assert len(p2["quotes"]) == 5 + 4
    assert p2["quotes_truncated"] is True


def test_cfar_thresholds_fast_matches_naive_formula():
    """The Fenwick-based CFAR must equal the naive window scan on random data."""
    import random as _random

    rng = _random.Random(1234)
    mids = [3600.0 + 3.0 * ((k * 37) % 11) + (rng.random() - 0.5) * 2.0 for k in range(400)]
    ticks = [Tick(1000.0 + k, m - 0.05, m + 0.05) for k, m in enumerate(mids)]
    for window, guard, alpha in [(7, 2, 2.5), (50, 5, 3.0), (3, 0, 1.5), (2, 1, 0.1)]:
        fast = compute_cfar_thresholds(ticks, window=window, guard=guard, alpha=alpha)
        for i in range(window + guard, len(mids)):
            ref = mids[i - guard - window:i - guard]
            mean = sum(ref) / window
            expected = mean + alpha * (sum(abs(v - mean) for v in ref) / window)
            assert fast[i] == pytest.approx(expected, abs=1e-9)
        assert all(v is None for v in fast[:window + guard])


def test_two_mas_exit_period_independent_of_entry_period():
    """The decay close must follow the exit MA's own period (ma_exit_period)."""
    fast = replay_tick_stream(
        _ma_grad_exit_ticks(False), ma_grad_min=0.15, ma_grad_exit=0.01,
        ma_grad_exit_on=True, ma_exit_period=2, **_MA_GRAD_EXIT_KW)
    slow = replay_tick_stream(
        _ma_grad_exit_ticks(False), ma_grad_min=0.15, ma_grad_exit=0.01,
        ma_grad_exit_on=True, ma_exit_period=8, **_MA_GRAD_EXIT_KW)
    f_faded = [t for t in fast["trades"] if t["reason"] == "ma_grad_exit"]
    s_faded = [t for t in slow["trades"] if t["reason"] == "ma_grad_exit"]
    assert len(f_faded) >= 1 and len(s_faded) == 1
    assert f_faded[0]["exit_ts"] < s_faded[0]["exit_ts"]
    assert abs(f_faded[0]["exit_ma_grad"]) < 0.01
    assert abs(s_faded[0]["exit_ma_grad"]) < 0.01
    assert all(abs(t["exit_ma_grad"]) < 0.01 for t in f_faded)
    assert f_faded[0]["ma_exit_period"] == 2
    assert s_faded[0]["ma_exit_period"] == 8
    # the entry gate still uses the entry MA (ma_period=8 here)
    assert f_faded[0]["ma_period"] == 8
    assert abs(f_faded[0]["entry_ma_grad"]) > 0.15


def test_two_mas_exit_checkbox_disables_decay_close():
    run = replay_tick_stream(
        _ma_grad_exit_ticks(False), ma_grad_min=0.15, ma_grad_exit=0.01,
        ma_exit_on=False, **_MA_GRAD_EXIT_KW)
    assert run["trades"], run["trades"]
    assert all(t["reason"] != "ma_grad_exit" for t in run["trades"])
    assert all(t["ma_exit_on"] is False for t in run["trades"])


def test_ma_exit_period_validation():
    with pytest.raises(ValueError):
        replay_tick_stream(_ma_grad_exit_ticks(), ma_exit_period=0, **_MA_GRAD_EXIT_KW)
    with pytest.raises(ValueError):
        replay_tick_stream(_ma_grad_exit_ticks(), ma_exit_on="yes", **_MA_GRAD_EXIT_KW)


def test_studio_parse_settings_passes_ma_exit_keys():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio", "scripts/candle_replay_studio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod._parse_settings({"ma_exit_period": 5, "ma_exit_on": False})
    assert out["ma_exit_period"] == 5
    assert out["ma_exit_on"] is False
    out2 = mod._parse_settings({})
    assert out2["ma_exit_period"] is None
    assert out2["ma_exit_on"] is True


def test_two_mas_direction_close_follows_exit_ma():
    """The MA direction close follows the exit-MA chart gradient: it survives
    ma1's own slope flips while ma2's gradient keeps the entry sign, and closes
    when that gradient reverses against the trade."""
    mids = [100.0, 100.3, 100.2, 100.4, 101.5, 102.5, 103.2, 103.4, 103.5, 103.45,
            103.35, 103.0, 102.2, 101.6, 101.2, 101.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(ticks)
    run = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=flat_line, slope_mode="ma", ma_period=2,
        ma_exit_period=3, direction_lookback_ticks=2)
    assert len(run["trades"]) == 2
    t = run["trades"][0]
    assert t["side"] == "buy" and t["entry_tick_index"] == 4
    # ma1's slope turns negative at tick 9 but ma2's gradient is still positive
    # there: the trade survives that and closes only when the ma2 gradient
    # reverses against the buy (tick 11)
    assert t["reason"] == "ma_flip"
    assert t["exit_ts"] == 1700000000 + 11
    assert t["exit_ma_grad"] is not None and t["exit_ma_grad"] < 0
    assert t["ma_exit_period"] == 3
    # with the close checkbox off there is no MA direction close at all
    run2 = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=flat_line, slope_mode="ma", ma_period=2,
        ma_exit_period=3, direction_lookback_ticks=2, ma_exit_on=False)
    assert len(run2["trades"]) == 1
    assert run2["trades"][0]["reason"] == "data_end"


def test_two_ma_alignment_entry_gate():
    """The alignment checkbox: entry only forms when both MA gradients point the same way."""
    mids = [100.0, 101.0, 102.0, 103.0, 102.5, 102.4, 102.6, 103.5, 102.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(ticks)
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
              cfar_thresholds=flat_line, slope_mode="ma", ma_period=1,
              ma_exit_period=4, direction_lookback_ticks=1)
    # checkbox off (default): the old behaviour - entry at tick 1
    off = replay_tick_stream(ticks, **kw)
    assert len(off["trades"]) == 1 and off["trades"][0]["entry_tick_index"] == 1
    # checkbox on: ticks 1-3 have no exit-MA gradient yet and ticks 4-5 have
    # opposite gradients (ma1 falling, ma2 rising) -> the first entry must wait
    # until tick 6 where both gradients point up together
    on = replay_tick_stream(ticks, ma_dir_align_entry=True, **kw)
    assert len(on["trades"]) == 1
    t = on["trades"][0]
    assert t["entry_tick_index"] == 6 and t["side"] == "buy"
    assert t["ma_dir_align_entry"] is True
    assert t["entry_ma_grad"] is not None and t["entry_ma_grad"] > 0
    assert t["reason"] == "ma_flip" and t["exit_ts"] == 1700000000 + 8
    # agreeing gradients on a monotonic rise with a short warm-up also form a trade
    mids2 = [100.0, 101.0, 102.0, 103.0, 104.0]
    ticks2 = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids2)]
    on2 = replay_tick_stream(
        ticks2, ma_dir_align_entry=True, cfar_diff_threshold=0.5,
        cfar_exit_diff_threshold=0.2, cfar_thresholds=[100.0] * len(ticks2),
        slope_mode="ma", ma_period=2, ma_exit_period=3, direction_lookback_ticks=1)
    assert len(on2["trades"]) == 1
    assert on2["trades"][0]["entry_tick_index"] == 3


def test_studio_parse_settings_passes_ma_dir_align_entry():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio", "scripts/candle_replay_studio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._parse_settings({"ma_dir_align_entry": True})["ma_dir_align_entry"] is True
    assert mod._parse_settings({})["ma_dir_align_entry"] is False


def test_two_ma_exit_gradient_entry_gate():
    """The ma2 gradient entry gate: checkbox + value must both be set to take effect."""
    mids = [100.0, 101.0, 102.0, 103.0, 102.5, 102.4, 102.6, 103.5, 102.0, 105.0, 110.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(ticks)
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
              cfar_thresholds=flat_line, slope_mode="ma", ma_period=1,
              ma_exit_period=4, direction_lookback_ticks=1)
    # no gate: entry at tick 1 (old behaviour)
    base = replay_tick_stream(ticks, **kw)
    assert base["trades"][0]["entry_tick_index"] == 1
    # checkbox + value 1.0: |ma2 gradient| must exceed 1.0 -> waits for the
    # strong rise at tick 10 (|gradient| 1.85); ticks 1-3 have no ma2 gradient
    # yet and ticks 4-9 stay at or below 0.625
    gated = replay_tick_stream(
        ticks, ma_exit_gate_on=True, ma_exit_grad_min=1.0, **kw)
    assert len(gated["trades"]) == 1
    t = gated["trades"][0]
    assert t["entry_tick_index"] == 10 and t["ma_exit_gate_on"] is True
    assert t["ma_exit_grad_min"] == 1.0
    # value without the checkbox is inert
    off = replay_tick_stream(ticks, ma_exit_grad_min=1.0, **kw)
    assert off["trades"][0]["entry_tick_index"] == 1
    # checkbox without a value is inert
    empty = replay_tick_stream(ticks, ma_exit_gate_on=True, **kw)
    assert empty["trades"][0]["entry_tick_index"] == 1


def test_ma_exit_grad_min_validation():
    with pytest.raises(ValueError):
        replay_tick_stream(_ma_grad_exit_ticks(), ma_exit_grad_min=-0.5, **_MA_GRAD_EXIT_KW)


def test_studio_parse_settings_passes_ma_exit_gate_keys():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio", "scripts/candle_replay_studio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod._parse_settings({"ma_exit_grad_min": 1.25, "ma_exit_gate_on": True})
    assert out["ma_exit_grad_min"] == 1.25 and out["ma_exit_gate_on"] is True
    out2 = mod._parse_settings({})
    assert out2["ma_exit_grad_min"] is None and out2["ma_exit_gate_on"] is False


def test_ma_exit_grad_lookback_smooths_flip():
    """The exit-flip gradient can be taken over more points so brief sign
    flickers of the ma2 direction no longer close the trade."""
    mids = [100.0, 99.0, 98.0, 97.0, 96.0, 96.8, 97.4, 95.0, 94.0, 93.0, 92.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(ticks)
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
              cfar_thresholds=flat_line, slope_mode="ma", ma_period=2,
              ma_exit_period=2, ma_exit_on=True, direction_lookback_ticks=1)
    # default (empty box): the 2-point price slope turns positive at the
    # brief blip (ticks 5-6) and the sell trade closes there
    base = replay_tick_stream(ticks, **kw)
    assert len(base["trades"]) == 2
    t = base["trades"][0]
    assert t["reason"] == "ma_flip" and t["exit_ts"] == 1700000006
    assert t["ma_exit_grad_lookback"] is None
    # N=1: the 1-point ma2-chart gradient still flips at the blip
    one = replay_tick_stream(ticks, ma_exit_grad_lookback=1, **kw)
    assert one["trades"][0]["reason"] == "ma_flip" and one["trades"][0]["exit_ts"] == 1700000006
    # N=4: the 4-point ma2-chart gradient stays negative through the blip
    smooth = replay_tick_stream(ticks, ma_exit_grad_lookback=4, **kw)
    assert len(smooth["trades"]) == 1
    t2 = smooth["trades"][0]
    assert t2["reason"] == "data_end" and t2["exit_ts"] == 1700000010
    assert t2["ma_exit_grad_lookback"] == 4


def test_ma_exit_grad_lookback_validation():
    with pytest.raises(ValueError):
        replay_tick_stream(_ma_grad_exit_ticks(), ma_exit_grad_lookback=0, **_MA_GRAD_EXIT_KW)


def test_studio_parse_settings_passes_ma_exit_grad_lookback():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "candle_replay_studio", "scripts/candle_replay_studio.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = mod._parse_settings({"ma_exit_grad_lookback": 5})
    assert out["ma_exit_grad_lookback"] == 5
    assert mod._parse_settings({})["ma_exit_grad_lookback"] is None


def test_ma_flip_requires_gradient_reversal():
    """ma_flip closes only when the exit-MA gradient reverses its sign against
    the trade: a sell entered while that gradient is already positive must not
    close on the first tick, and a reversal toward the trade is not a close."""
    mids = [100.0, 101.0, 102.0, 103.0, 102.9, 102.7, 102.6, 102.4, 102.1, 101.8]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    # the reference line hugs the price until tick 6 so the sell forms there
    flat_line = list(mids[:6]) + [100.0] * (len(mids) - 6)
    run = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=flat_line, slope_mode="ma", ma_period=2,
        ma_exit_period=3, direction_lookback_ticks=2)
    assert len(run["trades"]) == 1
    t = run["trades"][0]
    assert t["side"] == "sell" and t["entry_tick_index"] == 6
    assert t["reason"] == "data_end"


def test_ma_grad_exit_checkbox_gates_decay():
    off = replay_tick_stream(
        _ma_grad_exit_ticks(False), ma_grad_min=0.15, ma_grad_exit=0.01, **_MA_GRAD_EXIT_KW)
    assert off["trades"]
    assert all(t["reason"] != "ma_grad_exit" for t in off["trades"])
    on = replay_tick_stream(
        _ma_grad_exit_ticks(False), ma_grad_min=0.15, ma_grad_exit=0.01,
        ma_grad_exit_on=True, **_MA_GRAD_EXIT_KW)
    assert any(t["reason"] == "ma_grad_exit" for t in on["trades"])
    with pytest.raises(ValueError):
        replay_tick_stream(_ma_grad_exit_ticks(), ma_grad_exit_on="yes", **_MA_GRAD_EXIT_KW)


def test_ma_grad_max_caps_entry_gradient():
    """ma_grad_max is the entry ceiling: an entry needs its |gradient| inside
    the band (above ma_grad_min, at most ma_grad_max); a gradient-less tick is
    outside the band too, so any cap also blocks pre-warmup entries."""
    mids = [100, 101, 102, 103, 102.9, 102.7, 102.6, 102.4, 102.1, 101.8]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.25,
              cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
              direction_lookback_ticks=2, cfar_confirm_ticks=1,
              slope_mode="gradient", ma_period=3, signal_source="price")
    open_run = replay_tick_stream(ticks, **kw)
    assert len(open_run["trades"]) == 2
    assert replay_tick_stream(ticks, ma_grad_max=0.05, **kw)["trades"] == []
    roomy = replay_tick_stream(ticks, ma_grad_max=5.0, **kw)
    assert len(roomy["trades"]) == 1
    assert roomy["trades"][0]["entry_ma_grad"] is not None
    assert abs(roomy["trades"][0]["entry_ma_grad"]) <= 5.0
    with pytest.raises(ValueError):
        replay_tick_stream(ticks, ma_grad_max=-1, **kw)


def test_timeframe_matrix_runs_tick_and_speed_streams():
    """The speed trades section is a second independent run with its own MA/CFAR
    numbers; its trades are tagged stream='speed' and merged time-ordered with
    the tick trades, and tick_enabled=False leaves only the speed stream."""
    mids = [100, 101, 102, 103, 102.9, 102.7, 102.6, 102.4, 102.1, 101.8,
            101.6, 101.5, 101.6, 101.9, 102.3, 102.8, 103.2, 103.4, 103.3, 103.0]
    ticks = [Tick(ts=1700000000 + i * 61, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    base = dict(cfar_trade_enabled=True, cfar_diff_threshold=0.5,
                cfar_exit_diff_threshold=0.25, cfar_window=3, cfar_guard=0,
                cfar_alpha=1.5, direction_lookback_ticks=2, cfar_confirm_ticks=1,
                slope_mode="gradient", ma_period=3, signal_source="price")
    speed = dict(base, ma_period=2)
    out = timeframe_matrix(ticks, seconds=60, tick_enabled=True, speed_settings=speed, **base)
    trades = out["variants"][0]["trades"]
    assert out["streams"]["tick"] is not None and out["streams"]["speed"] is not None
    assert {t["stream"] for t in trades} == {"tick", "speed"}
    assert [float(t["entry_ts"]) for t in trades] == sorted(float(t["entry_ts"]) for t in trades)
    assert out["replay_settings"]["speed_settings"] is not None
    only_speed = timeframe_matrix(ticks, seconds=60, tick_enabled=False, speed_settings=speed, **base)
    assert only_speed["streams"]["tick"] is None
    assert {t["stream"] for t in only_speed["variants"][0]["trades"]} == {"speed"}


def test_ma_cfar_max_diff_caps_entry():
    """ma_cfar_max_diff is the entry ceiling on |MA - CFAR line|: a bigger
    distance blocks the entry, and an undefined MA during warm-up counts as
    outside the allowed range too."""
    mids = [100, 101, 102, 103, 104]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    flat_line = [100.0] * len(mids)
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.25,
              cfar_thresholds=flat_line, slope_mode="none", ma_period=3)
    open_run = replay_tick_stream(ticks, **kw)
    assert [t["entry_tick_index"] for t in open_run["trades"]] == [1]
    assert replay_tick_stream(ticks, ma_cfar_max_diff=0.5, **kw)["trades"] == []
    roomy = replay_tick_stream(ticks, ma_cfar_max_diff=5.0, **kw)
    assert [t["entry_tick_index"] for t in roomy["trades"]] == [2]
    with pytest.raises(ValueError):
        replay_tick_stream(ticks, ma_cfar_max_diff=-1, **kw)


def test_ma_mode_direction_follows_displayed_gradient():
    """slope_mode='ma' takes the side from the displayed «گرادیان MA» (the G-tick
    MA-chart gradient shown in the hover), never from the hidden one-tick slope:
    when the two disagree in sign the trade must follow the gradient."""
    mids = [100.0, 101.0, 102.0, 102.0, 102.0, 101.5]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    hug = list(mids[:5]) + [100.0]  # no entry before tick 5
    run = replay_tick_stream(
        ticks, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=hug, slope_mode="ma", ma_period=3,
        direction_lookback_ticks=2)
    assert len(run["trades"]) == 1
    t = run["trades"][0]
    assert t["entry_tick_index"] == 5
    assert t["entry_ma_grad"] is not None and t["entry_ma_grad"] > 0
    assert t["entry_ma_slope"] is not None and t["entry_ma_slope"] < 0
    assert t["side"] == "buy"
    mids2 = [102.0, 101.0, 100.0, 100.0, 100.0, 100.5]
    ticks2 = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids2)]
    hug2 = list(mids2[:5]) + [103.0]
    run2 = replay_tick_stream(
        ticks2, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=hug2, slope_mode="ma", ma_period=3,
        direction_lookback_ticks=2)
    assert len(run2["trades"]) == 1
    t2 = run2["trades"][0]
    assert t2["entry_ma_grad"] is not None and t2["entry_ma_grad"] < 0
    assert t2["entry_ma_slope"] is not None and t2["entry_ma_slope"] > 0
    assert t2["side"] == "sell"


def test_invert_direction_trades_the_opposite_side():
    """«معامله عکس روند»: whatever direction the engine detects, the trade takes
    the opposite side; the record flags it and the exit-flip still closes at the
    detected trend's reversal (where the counter-trend bet takes its profit)."""
    mids = [100.0, 101.0, 102.0, 102.0, 102.0, 101.5]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    hug = list(mids[:5]) + [100.0]
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
              cfar_thresholds=hug, slope_mode="ma", ma_period=3,
              direction_lookback_ticks=2)
    base = replay_tick_stream(ticks, **kw)
    assert base["trades"][0]["side"] == "buy" and base["trades"][0]["invert_direction"] is False
    inv = replay_tick_stream(ticks, invert_direction=True, **kw)
    assert len(inv["trades"]) == 1
    t = inv["trades"][0]
    assert t["side"] == "sell" and t["invert_direction"] is True
    assert t["entry_ma_grad"] is not None and t["entry_ma_grad"] > 0
    mids2 = [100.0, 100.0, 100.0, 101.0, 101.0, 101.0, 102.0, 102.0, 101.0, 100.6,
             100.3, 100.26, 100.25]
    ticks2 = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids2)]
    flat = [100.0] * len(ticks2)
    r2 = replay_tick_stream(
        ticks2, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
        cfar_thresholds=flat, slope_mode="ma", ma_period=3, invert_direction=True)
    assert len(r2["trades"]) == 1
    t2 = r2["trades"][0]
    assert t2["side"] == "sell" and t2["reason"] == "ma_flip"


def test_invert_direction_survives_the_settings_mapping():
    """The studio path maps settings through _tick_stream_kwargs before the
    streams run: the invert flag must survive that mapping (it was silently
    dropped there, so the checkbox did nothing)."""
    mids = ([100.0 + 0.3 * i for i in range(8)] +
            [102.4 - 0.3 * i for i in range(12)])
    ticks = [Tick(ts=1700000000 + i * 61.0, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    kw = dict(seconds=60, cfar_trade_enabled=True, cfar_diff_threshold=0.5,
              cfar_exit_diff_threshold=0.2, cfar_window=3, cfar_guard=0,
              cfar_alpha=1.5, slope_mode="gradient", ma_period=3,
              direction_lookback_ticks=2, cfar_confirm_ticks=1)
    base = timeframe_matrix(ticks, **kw)
    inv = timeframe_matrix(ticks, invert_direction=True, **kw)
    tb, ti = base["variants"][0]["trades"], inv["variants"][0]["trades"]
    assert len(ti) == len(tb) >= 1
    for a, b in zip(tb, ti):
        assert a["side"] != b["side"] and b["invert_direction"] is True
        assert a["invert_direction"] is False


def test_ma_dir_oppose_entry_gate():
    """«فقط ورود وقتی گرادیان MA شروع و MA اتمام خلاف هم‌اند»: with the box on,
    entries require the two MA gradients to carry opposite signs; off stays
    exactly the previous behavior."""
    mids = [100.0, 101.0, 102.0, 103.0, 102.9, 102.7, 102.6, 102.4, 102.1, 101.8]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    hug = list(mids[:5]) + [100.0] * 5
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2, cfar_thresholds=hug,
              slope_mode="ma", ma_period=2, ma_exit_period=3, direction_lookback_ticks=2)
    plain = replay_tick_stream(ticks, **kw)
    assert [(t["entry_tick_index"], t["side"]) for t in plain["trades"]] == [(5, "buy"), (8, "sell")]
    gated = replay_tick_stream(ticks, ma_dir_oppose_entry=True, **kw)
    assert [(t["entry_tick_index"], t["side"]) for t in gated["trades"]] == [(6, "sell")]
    mids2 = [100.0, 101.0, 102.0, 102.0, 102.0, 101.5]
    ticks2 = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids2)]
    hug2 = list(mids2[:5]) + [100.0]
    kw2 = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2, cfar_thresholds=hug2,
               slope_mode="ma", ma_period=3, direction_lookback_ticks=2)
    assert len(replay_tick_stream(ticks2, **kw2)["trades"]) == 1
    assert replay_tick_stream(ticks2, ma_dir_oppose_entry=True, **kw2)["trades"] == []


def test_ma2_cfar_diff_gate_bounds_entry():
    """(82): the |CFAR - MA2| gate blocks entries outside [min, max] (strict > / <)."""
    mids = [100.0, 101.0, 102.0, 103.0, 102.9, 102.7, 102.6, 102.4, 102.1, 101.8]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    hug = list(mids[:5]) + [100.0] * 5
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2, cfar_thresholds=hug,
              slope_mode="ma", ma_period=2, ma_exit_period=3, direction_lookback_ticks=2)
    plain = replay_tick_stream(ticks, **kw)["trades"]
    assert [(t["entry_tick_index"], t["side"]) for t in plain] == [(5, "buy"), (8, "sell")]
    # |CFAR - MA2| exceeds 2.0 at both entries, so a min of 2.0 keeps them ...
    keep = replay_tick_stream(ticks, ma2_cfar_diff_min=2.0, **kw)["trades"]
    assert [(t["entry_tick_index"], t["side"]) for t in keep] == [(5, "buy"), (8, "sell")]
    # ... while a max of 2.0 (strict <) blocks both, as does a windowed [0.1, 2.0]
    assert replay_tick_stream(ticks, ma2_cfar_diff_max=2.0, **kw)["trades"] == []
    assert replay_tick_stream(ticks, ma2_cfar_diff_min=0.1, ma2_cfar_diff_max=2.0, **kw)["trades"] == []


def test_usd_stop_loss_closes_trade_early():
    """(88): «استاپ مقدار ثابت» — when the open trade's loss reaches its dollar
    stop (>=), the trade closes at that tick with reason "usd_stop"; the stop
    limits the loss and leaves the other trades untouched."""
    mids = [100, 101, 102, 103, 104, 105, 105, 103, 100, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    hug = list(mids[:5]) + [100.0] * 5
    kw = dict(cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2, cfar_thresholds=hug,
              slope_mode="ma", ma_period=3, ma_exit_period=3, direction_lookback_ticks=2)
    plain = replay_tick_stream(ticks, **kw)["trades"]
    assert [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], t["net_usd"]) for t in plain] == [
        (5, "buy", 1700000008, "stop", -5.1), (9, "sell", 1700000009, "data_end", -0.1)]
    stopped = replay_tick_stream(ticks, stop_loss_usd=0.5, **kw)["trades"]
    # the buy now closes one tick earlier at the stop (loss -2.1 >= 0.5) ...
    assert [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], t["net_usd"]) for t in stopped] == [
        (5, "buy", 1700000007, "usd_stop", -2.1), (9, "sell", 1700000009, "data_end", -0.1)]
    # a stop beyond every loss keeps the previous behavior
    same = replay_tick_stream(ticks, stop_loss_usd=9.0, **kw)["trades"]
    assert [(t["entry_tick_index"], t["reason"]) for t in same] == [(5, "stop"), (9, "data_end")]


def test_usd_stop_loss_is_per_stream():
    """(88): each stream (tick/speed/هم‌جهت) uses its own dollar stop."""
    mids = [100, 101, 102, 103, 104, 105, 105, 103, 100, 97] + [97.0] * 10
    ticks = [Tick(ts=1700000000 + i * 61, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    hug = list(mids[:5]) + [100.0] * 15
    base = dict(cfar_trade_enabled=True, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.2,
                cfar_thresholds=hug, slope_mode="ma", ma_period=3, ma_exit_period=3,
                direction_lookback_ticks=2)
    out = timeframe_matrix(ticks, seconds=60, tick_enabled=True,
                           speed_settings=dict(base, stop_loss_usd=0.5),
                           same_settings=dict(base, stop_loss_usd=0.5),
                           stop_loss_usd=2.1, **base)
    trades = out["variants"][0]["trades"]
    by = {(t["stream"], t["entry_tick_index"]): t for t in trades}
    # tick stream (stop 2.1): the stop takes the exit label but keeps the last tick
    assert by[("tick", 5)]["reason"] == "usd_stop" and by[("tick", 5)]["net_usd"] == -5.1
    # speed/same (stop 0.5): closed early at the stop, loss limited to -2.1
    for stream in ("speed", "same"):
        assert by[(stream, 5)]["reason"] == "usd_stop"
        assert by[(stream, 5)]["net_usd"] == -2.1
        assert by[(stream, 5)]["exit_ts"] == 1700000427
    # the later sell is untouched everywhere
    for stream in ("tick", "speed", "same"):
        assert by[(stream, 9)]["reason"] == "data_end"


def test_cross_mode_trades_on_ma_crossovers():
    """(89): «معاملات کراس» — entry and exit happen exactly at MA1/MA2
    crossovers (reason "ma_cross", close-and-reverse), the direction comes from
    the MA1 gradient, and CFAR thresholds are ignored (display-only)."""
    mids = [100, 100.5, 101, 101.5, 102, 101.4, 100.8, 100.2, 99.8,
            100.4, 101.0, 101.6, 102.2, 101.6, 101.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    kw = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
              slope_mode="ma", ma_period=2, ma_exit_period=3,
              direction_lookback_ticks=2, cross_mode=True)
    trades = replay_tick_stream(ticks, **kw)["trades"]
    assert [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in trades] == [
        (6, "sell", 10, "ma_cross"), (10, "buy", 14, "ma_cross"), (14, "sell", 14, "data_end")]
    # the gradient gates (the checkbox filters on the cross tab) are live
    assert replay_tick_stream(ticks, ma_grad_min=0.1, **kw)["trades"]
    assert replay_tick_stream(ticks, ma_grad_min=0.8, **kw)["trades"] == []
    assert replay_tick_stream(ticks, ma_grad_max=0.2, **kw)["trades"] == []
    assert replay_tick_stream(ticks, ma_exit_gate_on=True, ma_exit_grad_min=0.8, **kw)["trades"] == []
    # cross_mode off keeps the cfar model (and its threshold requirement)
    with pytest.raises(ValueError):
        replay_tick_stream(ticks, **{k: v for k, v in kw.items() if k != "cross_mode"})


def test_cross_mode_dir_gates():
    """(90): the «هم‌جهت» / «خلاف هم» gradient gates also gate cross entries."""
    mids = [100, 100.5, 101, 101.5, 102, 101.4, 100.8, 100.2, 99.8,
            100.4, 101.0, 101.6, 102.2, 101.6, 101.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    kw = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
              slope_mode="ma", ma_period=2, ma_exit_period=3,
              direction_lookback_ticks=2, cross_mode=True)
    align = replay_tick_stream(ticks, ma_dir_align_entry=True, **kw)["trades"]
    assert [(t["entry_tick_index"], t["side"]) for t in align] == [(6, "sell"), (10, "buy")]
    assert replay_tick_stream(ticks, ma_dir_oppose_entry=True, **kw)["trades"] == []
    # both on: still gated (the flags are alternatives, never additive)
    both = replay_tick_stream(ticks, ma_dir_align_entry=True, ma_dir_oppose_entry=True, **kw)["trades"]
    assert len(both) <= len(align)


def test_cross_settings_stream_runs_in_the_matrix():
    """(89): cross_settings is its own stream ('cross') with its own numbers."""
    mids = [100, 100.5, 101, 101.5, 102, 101.4, 100.8, 100.2, 99.8,
            100.4, 101.0, 101.6, 102.2, 101.6, 101.0] + [101.0] * 5
    ticks = [Tick(ts=1700000000 + i * 61, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_trade_enabled=True, cfar_diff_threshold=0.5, cfar_exit_diff_threshold=0.25,
                cfar_window=3, cfar_guard=0, cfar_alpha=1.5, direction_lookback_ticks=2,
                cfar_confirm_ticks=1, slope_mode="gradient", ma_period=3, signal_source="price")
    cross = dict(base, cross_mode=True, ma_period=2, ma_exit_period=3, cfar_diff_threshold=0.0)
    out = timeframe_matrix(ticks, seconds=60, tick_enabled=True, cross_settings=cross, **base)
    trades = out["variants"][0]["trades"]
    assert out["streams"]["cross"] is not None
    assert {t["stream"] for t in trades} == {"tick", "cross"}
    cross_trades = [t for t in trades if t["stream"] == "cross"]
    assert [t["reason"] for t in cross_trades[:2]] == ["ma_cross", "ma_cross"]
    assert out["replay_settings"]["cross_settings"]["cross_mode"] is True


def test_cross_mode_ma_diff_entry_and_exit():
    """«حداقل میزان اختلاف |ma2-ma1|»: entry waits for the diff to pass its
    minimum after the cross; the exit closes when the diff drops below its own
    minimum (or at the next crossover, as before)."""
    mids = [100, 100.4, 100.8, 101.0, 101.0, 100.6, 100.0, 99.2, 98.2, 97.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
                slope_mode="ma", ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=2, cross_mode=True)
    # the cross happens at tick 5 (|MA2-MA1| = 0.067): entry waits until the
    # diff passes 0.3, which happens at tick 7
    r = replay_tick_stream(ticks, **base, ma_diff_min=0.3)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"]) for t in r["trades"]]
    assert got == [(7, "sell", 1700000009, "data_end")]
    # without the wait the entry is at the cross tick; the exit fires when the
    # diff drops below 0.25 (tick 6: 0.233)
    r = replay_tick_stream(ticks, **base, ma_diff_exit_min=0.25)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"]) for t in r["trades"]]
    assert got == [(5, "sell", 1700000006, "ma_diff_exit")]


def test_cross_mode_direction_read_at_trade_start():
    """«جهت ورود به معامله» comes from the MA1 gradient at trade start (the
    moment the entry executes), not from the crossover moment."""
    mids = [100.5, 100.8, 100.7, 101.0, 101.4, 100.2, 101.6, 101.2, 100.9, 100.6]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
                slope_mode="ma", ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, cross_mode=True)
    r = replay_tick_stream(ticks, **base, ma_diff_min=0.1)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], round(t["entry_ma_grad"], 3))
           for t in r["trades"]]
    # the down-cross at tick 5 has an MA1 gradient of -0.4, but the entry waits
    # for |MA2-MA1| > 0.1 — first true at tick 6 where the gradient is +0.1:
    # the trade must start BUY (direction at trade start), not sell
    assert got == [(6, "buy", 1700000007, "ma_cross", 0.1),
                   (7, "buy", 1700000008, "ma_cross", 0.5),
                   (8, "sell", 1700000009, "data_end", -0.35)]


def test_cross_mode_usd_stop():
    """«حد ضرر دلاری» also applies to cross trades: when the dollar loss of the
    open cross trade reaches the stop it closes with reason 'usd_stop'."""
    mids = [100, 99.8, 99.6, 99.5, 99.5, 99.7, 100.0, 99.5, 98.5, 97.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
                slope_mode="ma", ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=2, cross_mode=True)
    r = replay_tick_stream(ticks, **base, stop_loss_usd=0.2)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], t["net_usd"]) for t in r["trades"]]
    # trade 1: buy at tick 5 (entry 99.72); tick 7's bid is 99.48 -> -0.24 loss
    # reaches the 0.2 stop before the down-cross of tick 8
    assert got == [(5, "buy", 1700000007, "usd_stop", -0.24),
                   (8, "sell", 1700000009, "data_end", 1.46)]
    # without the stop the same trade exits at the down-cross on tick 8
    r = replay_tick_stream(ticks, **base)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"]) for t in r["trades"]]
    assert got == [(5, "buy", 1700000008, "ma_cross"), (8, "sell", 1700000009, "data_end")]


def test_ma3_nocross_entry_gate():
    """«شرط ورود — عدم تقاطع MA3» with two pairs: pair 1 («جفت ۱») is checked at
    the moment the entry conditions are satisfied (the signal) and rejects the
    signal entirely when MA3 crossed MA2 (or MA1) within P ticks; pair 2 («جفت ۲»)
    is checked at every trade-start point — the P/Q ticks before the actual open
    must be crossing-free. Each pair has its own on-checkbox; off = not applied."""
    mids = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma_flip_entry=True, ma3_period=2, ma3_var_period=2)
    r = replay_tick_stream(ticks, **base)
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]

    # جفت ۱: the MA3/MA2 (and MA3/MA1) cross sits inside a 10-tick window at the
    # signal -> the signal is rejected and no trade forms; a 1-tick window misses
    # the cross -> the trade forms
    r = replay_tick_stream(ticks, **dict(base, nocross_entry_on=True,
                                        nocross_entry_ma3_ma2_ticks=10, nocross_entry_ma3_ma1_ticks=10))
    assert r["trades"] == []
    r = replay_tick_stream(ticks, **dict(base, nocross_entry_on=True,
                                        nocross_entry_ma3_ma2_ticks=1, nocross_entry_ma3_ma1_ticks=1))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]

    # جفت ۲: the same windows applied at the trade-start point
    r = replay_tick_stream(ticks, **dict(base, nocross_start_on=True,
                                        nocross_start_ma3_ma2_ticks=10, nocross_start_ma3_ma1_ticks=10))
    assert r["trades"] == []
    r = replay_tick_stream(ticks, **dict(base, nocross_start_on=True,
                                        nocross_start_ma3_ma2_ticks=1, nocross_start_ma3_ma1_ticks=1))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]

    # off = not applied; on with an empty box is invalid
    r = replay_tick_stream(ticks, **dict(base, nocross_entry_on=False,
                                        nocross_entry_ma3_ma2_ticks=10, nocross_entry_ma3_ma1_ticks=10))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]
    try:
        replay_tick_stream(ticks, **dict(base, nocross_entry_on=True))
    except ValueError:
        pass
    else:
        raise AssertionError("on with no P/Q box must raise")


def test_grad4_lookback_overrides_direction_lookback():
    """«تعداد نقاط گرادیان‌گیری»ِ MA4: وقتی پر نشود همان G است؛ با مقدارِ جدا
    شیب با همان تعداد نقطه سنجیده می‌شود (موتور + نمودار هر دو)."""
    mids = [104, 103, 102, 101, 100, 99, 98, 99, 100, 101, 102, 103, 104]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2, grad_avg_n=1)

    def trades(**extra):
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    g4 = dict(ma4_period=3, grad4_avg_n=1, grad4_sum_points=1)
    # G=1: بیشینهٔ |شیب| برابر ۱ است -> آستانهٔ 1.5 هرگز برقرار نمی‌شود
    assert trades(**g4, grad4_threshold=1.5) == []
    # نقاطِ گرادیان‌گیری = 2: |شیب| به ۲ می‌رسد و گیت باز می‌شود (تیکِ ۱۰)
    assert trades(**g4, grad4_threshold=1.5, grad4_lookback=2) == [
        (10, "buy", 12, "data_end")]
    try:
        replay_tick_stream(ticks, **dict(base, **g4, grad4_lookback=0))
    except ValueError:
        pass
    else:
        raise AssertionError("grad4_lookback=0 must be rejected")


def test_replay_settings_keep_cfar_settings():
    """«ستاپِ اجرا» باید cfar_settings را نگه دارد (یادداشتِ stale در UI به آن وابسته است)."""
    from trade_mcp.candle_replay import timeframe_matrix
    mids = [104, 103, 102, 101, 100, 99, 98, 99, 100, 101, 102, 103, 104] * 40
    ticks = [Tick(ts=1700000000 + 2 * i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    cfar = dict(cfar_trade_enabled=True, cross_mode=True, cfar_diff_threshold=0.1, ma_period=2,
                ma_exit_period=3, direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2,
                grad_avg_n=1, grad4_avg_n=1, grad4_sum_points=1, grad4_threshold=1.5,
                grad4_lookback=2, ma3_grad_lookback=3, cfar2_grad_lookback=5)
    out = timeframe_matrix(ticks, seconds=60, cfar_trade_enabled=True, tick_enabled=False,
                           cfar_diff_threshold=0.5, cfar_settings=cfar)
    rs = out["replay_settings"]["cfar_settings"]
    assert rs["grad4_lookback"] == 2 and rs["ma3_grad_lookback"] == 3 and rs["cfar2_grad_lookback"] == 5
    assert rs.get("cfar1_grad_lookback") is None


def test_grad_sum_entry_gate():
    """«جمع متوسط گرادیان روی r نقطه»: the average MA1 gradient (window
    grad_avg_n) is summed over the last r points; with the threshold box set, a
    trade starts only when |that sum| reaches the threshold AND the entry
    condition holds. Checked at every trade-start point (flip + classic CFAR)."""
    mids = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma_flip_entry=True, ma3_period=2, ma3_var_period=2)
    r = replay_tick_stream(ticks, **base)
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]

    # threshold 0 with a tiny averaging window -> the same trade as without the gate
    r = replay_tick_stream(ticks, **dict(base, grad_avg_n=1, grad_sum_points=1, grad_sum_threshold=0))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]
    # a threshold above any possible |sum| -> no trade starts at all
    r = replay_tick_stream(ticks, **dict(base, grad_avg_n=1, grad_sum_points=1, grad_sum_threshold=1e9))
    assert r["trades"] == []

    # the classic (non-flip) CFAR start honours the same gate
    base2 = dict(base, ma_flip_entry=False)
    r = replay_tick_stream(ticks, **dict(base2, grad_avg_n=1, grad_sum_points=3, grad_sum_threshold=0))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]
    r = replay_tick_stream(ticks, **dict(base2, grad_avg_n=1, grad_sum_points=3, grad_sum_threshold=1e9))
    assert r["trades"] == []

    # the two boxes go together; r must be >= 1
    for bad in (dict(grad_sum_points=1), dict(grad_sum_threshold=0.5),
                dict(grad_sum_points=0, grad_sum_threshold=0.5)):
        try:
            replay_tick_stream(ticks, **dict(base, **bad))
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad} must raise")


def test_grad_sum_confirm_delay():
    """«شرط دوم» (باکس‌های t نقطه و y درصد رشد): لحظهٔ سیگنالِ ورود (شرط ورود +
    |جمع| ≥ آستانه) فقط نامزد می‌سازد؛ معامله t نقطه بعد و فقط اگر |جمع| به
    آستانه × (۱ + y/۱۰۰) رسیده باشد شروع می‌شود، وگرنه نامزد رد می‌شود."""
    mids = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma_flip_entry=True, ma3_period=2, ma3_var_period=2,
                grad_avg_n=1, grad_sum_points=1, grad_sum_threshold=0.5)
    # without the t/y boxes the signal tick opens immediately (|S[6]| = 1 >= 0.5)
    r = replay_tick_stream(ticks, **base)
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(6, "sell")]
    # t=2, y=50: the signal at 6 becomes a candidate; at tick 8 |S| = 1 has
    # reached 0.5*1.5 = 0.75 («رشد ۵۰٪») -> the trade starts at tick 8
    r = replay_tick_stream(ticks, **dict(base, grad_sum_delay_points=2, grad_sum_delay_pct=50))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(8, "sell")]
    # t=2, y=150: at tick 8 |S| = 1 must reach 0.5*2.5 = 1.25 -> it does not:
    # the candidate is dropped and no trade starts (the old «y% of the
    # threshold» formula would have wrongly started one here)
    r = replay_tick_stream(ticks, **dict(base, grad_sum_delay_points=2, grad_sum_delay_pct=150))
    assert r["trades"] == []
    # the classic (non-flip) cross start defers the same way
    r = replay_tick_stream(ticks, **dict(base, ma_flip_entry=False,
                                         grad_sum_delay_points=2, grad_sum_delay_pct=50))
    assert [(t["entry_tick_index"], t["side"]) for t in r["trades"]] == [(8, "sell")]


def test_grad_sum_confirm_delay_validation():
    mids = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma_flip_entry=True, ma3_period=2, ma3_var_period=2)
    pairs = [
        (dict(grad_sum_delay_points=2), "grad_sum_delay_points and grad_sum_delay_pct must be set together"),
        (dict(grad_sum_delay_pct=50), "grad_sum_delay_points and grad_sum_delay_pct must be set together"),
        (dict(grad_sum_delay_points=2, grad_sum_delay_pct=50), "require grad_sum_threshold"),
        (dict(grad_sum_delay_points=0, grad_sum_delay_pct=50,
              grad_sum_points=1, grad_sum_threshold=0.5), "grad_sum_delay_points"),
        (dict(grad_sum_delay_points=2, grad_sum_delay_pct=-1,
              grad_sum_points=1, grad_sum_threshold=0.5), "grad_sum_delay_pct"),
    ]
    for bad, msg in pairs:
        try:
            replay_tick_stream(ticks, **dict(base, **bad))
        except ValueError as e:
            assert msg in str(e), (bad, e)
        else:
            raise AssertionError(f"{bad} must raise")


def test_grad_flip_reentry_after_m_points():
    """«شروع دوباره بعد از m نقطه»: وقتی خروجِ «تغییر جهت گرادیان MA1 بعد از N
    نقطه» معامله را بست، دقیقاً m نقطه بعد اگر گرادیان‌های MA1 و MA2 دوباره
    هم‌جهت شده باشند و خط‌هایشان در این m نقطه تقاطع نکرده باشند، معامله دوباره
    شروع می‌شود."""
    def build(dip_n, dip_s):
        mids = [150.0]
        for _ in range(8):
            mids.append(mids[-1] - 1.0)
        for _ in range(14):
            mids.append(mids[-1] + 1.0)
        for _ in range(dip_n):
            mids.append(mids[-1] - dip_s)
        for _ in range(8):
            mids.append(mids[-1] + 1.2)
        return mids

    def trades(mids, spread=0.02, **extra):
        ticks = [Tick(ts=1700000000 + i, bid=m - spread, ask=m + spread) for i, m in enumerate(mids)]
        base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=3, ma_exit_period=12,
                    direction_lookback_ticks=1, ma_flip_entry=False, ma3_period=2, ma3_var_period=2,
                    ma_grad_flip_ticks=3)
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    mids = build(4, 0.8)  # shallow pullback: opposing gradients, no MA1/MA2 cross
    # off: the buy of tick 13 closes at tick 26 with the N-point exit and stays closed
    assert trades(mids) == [(13, "buy", 26, "ma_grad_flip")]
    # the check runs exactly m points after the close: at tick 27 the MA1 gradient
    # has not turned positive yet -> no restart; at 28 it has -> the trade restarts
    assert trades(mids, ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=1) == [(13, "buy", 26, "ma_grad_flip")]
    assert trades(mids, ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2) == [
        (13, "buy", 26, "ma_grad_flip"), (28, "buy", 34, "data_end")]
    assert trades(mids, ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=4) == [
        (13, "buy", 26, "ma_grad_flip"), (30, "buy", 34, "data_end")]
    # the rule chains: when the restarted trade is itself closed by the N-point
    # exit, the same m-point check starts the next one — each new trade in the
    # direction of the aligned MA1/MA2 slopes at its check tick
    mids3 = [150.0]
    for _ in range(8):
        mids3.append(mids3[-1] - 1.0)
    for _ in range(14):
        mids3.append(mids3[-1] + 1.0)
    for _ in range(4):
        mids3.append(mids3[-1] - 0.8)
    for _ in range(7):
        mids3.append(mids3[-1] + 1.2)
    for _ in range(4):
        mids3.append(mids3[-1] - 0.8)
    for _ in range(8):
        mids3.append(mids3[-1] + 1.2)
    assert trades(mids3, ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2) == [
        (13, "buy", 26, "ma_grad_flip"), (28, "buy", 37, "ma_grad_flip"), (39, "buy", 45, "data_end")]

    # the t-point second condition does not apply to the restart: with the
    # two-stage gate active (t=5, y=200) the regular entry waits for its
    # confirmation (13 -> 18), but the restart still opens exactly m points
    # after the close (its |جمع متوسط گرادیان| check passes and needs no t point)
    assert trades(mids, grad_avg_n=1, grad_sum_points=1, grad_sum_threshold=0,
                  grad_sum_delay_points=5, grad_sum_delay_pct=200,
                  ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2) == [
        (18, "buy", 26, "ma_grad_flip"), (28, "buy", 34, "data_end")]

    # the |جمع متوسط گرادیان| threshold does apply to the restart: at threshold 1
    # the entry gradient sum (1.0) passes and the buy opens at 13, but the sum at
    # the restart tick (~0.53) is below the threshold -> no second trade
    assert trades(mids, grad_avg_n=1, grad_sum_points=1, grad_sum_threshold=1.0,
                  ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2) == [
        (13, "buy", 26, "ma_grad_flip")]
    # ... while a lower threshold lets it through again
    assert trades(mids, grad_avg_n=1, grad_sum_points=1, grad_sum_threshold=0.5,
                  ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2) == [
        (13, "buy", 26, "ma_grad_flip"), (28, "buy", 34, "data_end")]

    # «اگر معامله قبلش ضرر ده بوده معامله دوم باز نشه»: the same fixture with a wide
    # spread closes the buy at a loss (-4.2) and the restart never starts
    assert trades(mids, spread=5.0, ma_grad_flip_reentry_on=True,
                  ma_grad_flip_reentry_points=2) == [(13, "buy", 26, "ma_grad_flip")]

    # the flip-mode «تغییر جهت» close arms the restart too: the flip chain is
    # blocked at the close tick by the grad-sum gate, yet the trade restarts m
    # points after the close (its own threshold check passes) in the direction
    # of the aligned slopes
    mids4 = [150.0]
    for _ in range(8):
        mids4.append(mids4[-1] - 1.0)
    for _ in range(12):
        mids4.append(mids4[-1] + 1.0)
    for _ in range(3):
        mids4.append(mids4[-1] - 0.15)
    for _ in range(8):
        mids4.append(mids4[-1] + 1.0)
    assert trades(mids4, ma_flip_entry=True, grad_avg_n=1, grad_sum_points=1,
                  grad_sum_threshold=0.5, ma_grad_flip_reentry_on=True,
                  ma_grad_flip_reentry_points=2) == [
        (11, "buy", 23, "ma_grad_flip"), (25, "buy", 31, "data_end")]

    # a deeper pullback crosses the MA1/MA2 lines inside the window («قطع شد»):
    # the restart candidate is dropped and nothing new starts at the due tick
    mids2 = build(5, 0.8)
    assert trades(mids2, ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2) == trades(mids2)


def test_grad4_sum_gate():
    """«جمع متوسط گرادیان MA4 (r نقطه)»: گیتِ ورودِ مستقل روی خطِ MA4 —
    |جمع| باید به آستانه برسد وگرنه معامله باز نمی‌شود."""
    mids = [104, 103, 102, 101, 100, 99, 98, 99, 100, 101, 102, 103, 104]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2, grad_avg_n=1)

    def trades(**extra):
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    g4 = dict(grad4_avg_n=1, grad4_sum_points=1)
    # |جمعِ MA4| never reaches 2 -> blocked, no trade
    assert trades(ma4_period=2, **g4, grad4_threshold=2.0) == []
    # same series reaches 0.5 exactly at the entry tick
    assert trades(ma4_period=2, **g4, grad4_threshold=0.5) == [
        (8, "buy", 12, "data_end")]
    # a longer MA4 window delays the entry until its own |جمع| passes
    assert trades(ma4_period=3, **g4, grad4_threshold=0.5) == [
        (9, "buy", 12, "data_end")]
    # validation: the points box needs the threshold box
    try:
        replay_tick_stream(ticks, **dict(base, grad4_avg_n=1, grad4_sum_points=1))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_grad4_sum_acc_on():
    """"جمع شونده»ِ گیتِ «جمع متوسط گرادیان MA4»: مثلِ نسخهٔ کراس، جابه‌جاییِ
    جمع از «نقطه شروع گرادیان» (آخرین نقطهٔ بازگشت) سنجیده می‌شود، نه سطحِ مطلق."""
    mids = [104, 103, 102, 101, 100, 99, 98, 99, 100, 101, 102, 103, 104]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2, grad_avg_n=1)

    def trades(**extra):
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    g4 = dict(ma4_period=3, grad4_avg_n=1, grad4_sum_points=1)
    # level: آستانهٔ 1.01 هرگز برقرار نمی‌شود
    assert trades(**g4, grad4_threshold=1.01) == []
    # جمع شونده: همان آستانه از «نقطه شروع» در تیکِ ۸ جبران می‌شود
    assert trades(**g4, grad4_threshold=1.01, grad4_sum_acc_on=True) == [
        (8, "buy", 12, "data_end")]
    # حرکتِ جمعِ شونده تا تیکِ ۹ به 2.0 می‌رسد (سطح هرگز به 2 نمی‌رسد)
    assert trades(**g4, grad4_threshold=2.0, grad4_sum_acc_on=True) == [
        (9, "buy", 12, "data_end")]
    assert trades(**g4, grad4_threshold=2.1, grad4_sum_acc_on=True) == []
    # OR با «جمع شونده»: هر کدام زودتر -> تیکِ ۸؛ اگر S1 رد شود -> فقط S4 در تیکِ ۹
    both = dict(grad_sum_points=1, grad_sum_threshold=1.0, **g4,
                grad4_threshold=2.0, grad4_sum_acc_on=True)
    assert trades(**both) == [(8, "buy", 12, "data_end")]
    assert trades(**dict(both, grad_sum_threshold=1.01)) == [(9, "buy", 12, "data_end")]
    # اعتبارسنجی: «جمع شونده» بدون آستانه بی‌معناست
    try:
        replay_tick_stream(ticks, **dict(base, ma4_period=3, grad4_avg_n=1,
                                         grad4_sum_acc_on=True))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_grad_sum_or_gates():
    """"جمع متوسط گرادیان MA1 (r نقطه)" یا "جمع متوسط گرادیان MA4 (r نقطه)" —
    با تیکِ هر دو، هر کدام زودتر برقرار شود معامله همان‌جا شروع می‌شود (یا/یا)."""
    mids = [104, 103, 102, 101, 100, 99, 98, 99, 100, 101, 102, 103, 104]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2, grad_avg_n=1)

    def trades(**extra):
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    g1 = dict(grad_sum_points=1)          # S1 مثبت می‌شود در تیکِ ۸ (1.0)
    g4 = dict(ma4_period=3, grad4_avg_n=1, grad4_sum_points=1)   # S4 در تیکِ ۹ (1.0)
    # تکی: هر گیتی با آستانهٔ خودش
    assert trades(**g1, grad_sum_threshold=1.0) == [(8, "buy", 12, "data_end")]
    assert trades(**g4, grad4_threshold=1.0) == [(9, "buy", 12, "data_end")]
    # هر دو تیک: هر کدام زودتر -> تیکِ ۸ (S1 جلوتر است)
    assert trades(**g1, grad_sum_threshold=1.0, **g4, grad4_threshold=1.0) == [
        (8, "buy", 12, "data_end")]
    # S1 آستانه‌اش رد نمی‌شود -> فقط S4 (تیکِ ۹)
    assert trades(**g1, grad_sum_threshold=1.01, **g4, grad4_threshold=1.0) == [
        (9, "buy", 12, "data_end")]
    # S4 آستانه‌اش رد نمی‌شود -> فقط S1 (تیکِ ۸)
    assert trades(**g1, grad_sum_threshold=1.0, **g4, grad4_threshold=1.01) == [
        (8, "buy", 12, "data_end")]
    # هیچ‌کدام -> بدون معامله
    assert trades(**g1, grad_sum_threshold=1.01, **g4, grad4_threshold=1.01) == []


def test_grad_sum_accumulative():
    """«جمع شونده» (چک‌باکسِ کنارِ آستانهٔ |جمع متوسط گرادیان|): با تیکِ آن،
    به‌جای سطحِ مطلق، جابه‌جاییِ جمع از «نقطه شروع گرادیان» (آخرین نقطهٔ
    بازگشتِ جمع) سنجیده می‌شود — مثلاً از −۵۰۰ با آستانهٔ ۱۰۰۰ وقتی جمع به ۵۰۰ رسید."""
    mids = [104, 103, 102, 101, 100, 99, 98, 99, 100, 101, 102, 103, 104]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2, grad_avg_n=1,
                grad_sum_points=1)

    def trades(**extra):
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    # |جمع| falls to −1 (نقطهٔ شروع) and rises to 1 — a move of exactly 2
    # absolute: |جمع| never reaches 2 -> no trade at all
    assert trades(grad_sum_threshold=2.0) == []
    # accumulative: the move of 2 from −1 completes when the sum is 1 -> buy
    assert trades(grad_sum_threshold=2.0, grad_sum_acc_on=True) == [
        (8, "buy", 12, "data_end")]
    # validation: the checkbox needs the threshold box
    try:
        replay_tick_stream(ticks, **dict(base, grad_sum_acc_on=True))
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")


def test_ma3_ma1_cross_exit():
    """«تقاطع MA3 با MA1 = نقطهٔ خروج»: با فعال بودن چک‌باکس، تقاطع نمودار MA3
    با MA1 — اگر هیچ خروجِ دیگری رخ نداده باشد — معامله را می‌بندد؛ این شرط بعد
    از k تیک از شروع معامله بررسی می‌شود."""
    mids = [150.0]
    for _ in range(8):
        mids.append(mids[-1] - 1.0)
    for _ in range(14):
        mids.append(mids[-1] + 1.0)
    for _ in range(6):
        mids.append(mids[-1] - 1.0)
    for _ in range(8):
        mids.append(mids[-1] + 1.2)
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=3, ma_exit_period=12,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2)

    def trades(**extra):
        r = replay_tick_stream(ticks, **dict(base, **extra))
        return [(t["entry_tick_index"], t["side"], t["exit_ts"] - 1700000000, t["reason"]) for t in r["trades"]]

    # off: the buy of tick 13 survives the pullback until the MA1/MA2 cross at 27
    assert trades() == [(13, "buy", 27, "ma_cross"), (27, "sell", 32, "ma_cross"),
                        (32, "buy", 36, "data_end")]
    # on: the MA3/MA1 cross of tick 24 closes the trade (no other exit had fired)
    assert trades(ma3_ma1_exit_on=True, ma3_ma1_exit_k=2) == [
        (13, "buy", 24, "ma3_ma1_cross"), (27, "sell", 30, "ma3_ma1_cross"),
        (32, "buy", 36, "data_end")]
    # k delays the check: with k=50 the cross of tick 24 (11 ticks after the start)
    # falls outside the checked window and the trade closes as if the box were off
    assert trades(ma3_ma1_exit_on=True, ma3_ma1_exit_k=50) == trades()
    # the other exit conditions win: at tick 24 the N-point gradient exit is also
    # satisfied, so the trade closes with its reason and not with the new one
    assert trades(ma_grad_flip_ticks=1, ma3_ma1_exit_on=True, ma3_ma1_exit_k=2) == [
        (13, "buy", 24, "ma_grad_flip"), (27, "sell", 30, "ma_grad_flip"),
        (32, "buy", 36, "data_end")]
    # validation: the checkbox needs its k count
    for bad in (dict(ma3_ma1_exit_on=True), dict(ma3_ma1_exit_on=True, ma3_ma1_exit_k=0)):
        try:
            replay_tick_stream(ticks, **dict(base, **bad))
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")


def test_grad_flip_reentry_validation():
    mids = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma3_period=2, ma3_var_period=2)
    for bad in (dict(ma_grad_flip_reentry_on=True),
                dict(ma_grad_flip_reentry_on=True, ma_grad_flip_reentry_points=2),
                dict(ma_grad_flip_reentry_on=True, ma_grad_flip_ticks=3),
                dict(ma_grad_flip_reentry_points=0, ma_grad_flip_ticks=3)):
        try:
            replay_tick_stream(ticks, **dict(base, **bad))
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad} must raise")


def test_cross_mode_ma_grad_flip_exit():
    """«تغییر جهت گرادیان MA1 بعد از N نقطه»: the trade closes once the MA1
    gradient has opposed the trade-start direction for N consecutive ticks."""
    mids = [100.0, 99.5, 99.0, 98.5, 98.0, 97.5, 97.0, 96.5, 99.5, 102.5,
            102.4, 102.3, 102.2, 102.1, 102.0, 101.9, 101.8, 101.7, 101.6, 101.5, 101.4]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
                slope_mode="ma", ma_period=2, ma_exit_period=8,
                direction_lookback_ticks=2, cross_mode=True)
    r = replay_tick_stream(ticks, **base, ma_grad_flip_ticks=3)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"]) for t in r["trades"]]
    # the buy at tick 9 sees three consecutive opposite-gradient ticks (12-14):
    # it closes at tick 14 with 'ma_grad_flip', before the MA1/MA2 cross of 16
    assert got == [(9, "buy", 1700000014, "ma_grad_flip"), (16, "sell", 1700000020, "data_end")]
    # without the box the same trade stays open until the crossover of tick 16
    r = replay_tick_stream(ticks, **base)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"]) for t in r["trades"]]
    assert got == [(9, "buy", 1700000016, "ma_cross"), (16, "sell", 1700000020, "data_end")]


def test_cross_mode_child_trade():
    """«معامله فرزند»: after N points since trade start, once the trade's
    profit exceeds the box a child trade opens inside it and closes together
    with the parent (same exit tick, price and reason)."""
    mids = [100, 99.8, 99.6, 99.5, 99.5, 99.7, 100.0, 99.5, 98.5, 97.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
                slope_mode="ma", ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=2, cross_mode=True)
    r = replay_tick_stream(ticks, **base, child_trade_on=True,
                           child_profit_ticks=1, child_profit_usd=0.1)
    got = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], t["net_usd"]) for t in r["trades"]]
    assert got == [(5, "buy", 1700000008, "ma_cross", -1.24), (8, "sell", 1700000009, "data_end", 1.46)]
    kids = [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], t["net_usd"], t["parent_id"])
            for t in r["child_trades"]]
    # child 1 opens at tick 6 (after 1 point the parent's profit passed 0.1)
    # and closes at tick 8 together with its parent ('ma_cross')
    assert kids == [(6, "buy", 1700000008, "ma_cross", -1.54, 1),
                    (9, "sell", 1700000009, "data_end", -0.04, 2)]
    assert r["child_summary"]["trades"] == 2
    # disabled: no children and the parents are unchanged
    r = replay_tick_stream(ticks, **base)
    assert r["child_trades"] == []
    assert [(t["entry_tick_index"], t["side"], t["exit_ts"], t["reason"], t["net_usd"]) for t in r["trades"]] == got
    # the trades are never N=2 points old with enough profit -> no children
    r = replay_tick_stream(ticks, **base, child_trade_on=True,
                           child_profit_ticks=2, child_profit_usd=0.1)
    assert r["child_trades"] == []
    # threshold never exceeded -> no children
    r = replay_tick_stream(ticks, **base, child_trade_on=True,
                           child_profit_ticks=1, child_profit_usd=5.0)
    assert r["child_trades"] == []


def test_trade_entry_ma3_stats():
    """«واریانس و انحراف معیار MA3 در نقطهٔ ورود» are stamped on every trade row
    (engine-side, over the full tick stream) using the two MA3 windows."""
    mids = [100, 99.8, 99.6, 99.5, 99.5, 99.7, 100.0, 99.5, 98.5, 97.0]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.0, cfar_window=3, cfar_guard=0, cfar_alpha=1.5,
                slope_mode="ma", ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=2, cross_mode=True)
    r = replay_tick_stream(ticks, **base, child_trade_on=True,
                           child_profit_ticks=1, child_profit_usd=0.1,
                           ma3_period=2, ma3_var_period=2)
    p0, p1 = r["trades"]
    # parent enters at tick 5: MA3 = (ma3(4)+ma3(5))/2 series -> var 0.0025, sd 0.05
    assert p0["entry_ma3"] == 99.55
    assert p0["entry_ma3_var"] == 0.0025
    assert p0["entry_ma3_sd"] == 0.05
    assert p1["entry_ma3_var"] == 0.140625 and p1["entry_ma3_sd"] == 0.375
    c0, c1 = r["child_trades"]
    # the child stamp is taken at the child's own entry tick, not the parent's
    assert c0["entry_ma3"] == 99.725
    assert c0["entry_ma3_var"] == 0.015625 and c0["entry_ma3_sd"] == 0.125
    assert c1["entry_ma3_var"] == 0.390625 and c1["entry_ma3_sd"] == 0.625
    for row in r["trades"] + r["child_trades"]:
        assert abs(row["entry_ma3_sd"] ** 2 - row["entry_ma3_var"]) < 1e-9
    # with the default 20/20 windows this short series has no MA3 values yet
    r = replay_tick_stream(ticks, **base)
    assert all(t["entry_ma3_var"] is None and t["entry_ma3_sd"] is None for t in r["trades"])


def test_same_direction_stream_runs_with_its_own_settings():
    """«معاملات هم‌جهت»: a third independent stream (same_settings) — its trades are
    labelled stream 'same' and follow their own MA/CFAR numbers."""
    mids = ([100.0 + 0.3 * i for i in range(8)] +
            [102.4 - 0.3 * i for i in range(12)])
    ticks = [Tick(ts=1700000000 + i * 61.0, bid=m - 0.05, ask=m + 0.05) for i, m in enumerate(mids)]
    kw = dict(seconds=60, cfar_trade_enabled=True, cfar_diff_threshold=0.5,
              cfar_exit_diff_threshold=0.2, cfar_window=3, cfar_guard=0,
              cfar_alpha=1.5, slope_mode="gradient", ma_period=3,
              direction_lookback_ticks=2, cfar_confirm_ticks=1)
    same_kw = dict(cfar_trade_enabled=True, cfar_diff_threshold=0.5,
                   cfar_exit_diff_threshold=0.2, cfar_window=3, cfar_guard=0,
                   cfar_alpha=1.5, slope_mode="gradient", ma_period=3,
                   direction_lookback_ticks=2, cfar_confirm_ticks=1)
    out = timeframe_matrix(ticks, tick_enabled=False, same_settings=same_kw, **kw)
    tr = out["variants"][0]["trades"]
    assert tr and all(t["stream"] == "same" for t in tr)
    assert out["streams"]["same"] is not None and out["streams"]["tick"] is None
    out2 = timeframe_matrix(ticks, speed_settings=dict(same_kw, ma_period=2),
                            same_settings=same_kw, **kw)
    kinds = {t["stream"] for t in out2["variants"][0]["trades"]}
    assert "same" in kinds and kinds <= {"tick", "speed", "same"}


def test_ma_flip_entry_start():
    """«شروع معامله با تغییر جهت MA1»: a change point is where the MA1 gradient
    turns opposite, or reaches zero after a run («بعد از صفر شدن») and then goes
    to the opposite sign («۲ ۱ ۰ و بعد از صفر شدن شده -۱ -۲ -۳» = SELL). The trade
    starts right at the change in the new direction; if after a zero the gradient
    only resumes the old direction («تغییر جهت رخ نداده») there is no trade. The
    start waits for an open position to close and for the stop line to exist,
    and opens only on a tick whose own gradient sign points the trade's way."""
    # gradient signs: + + + 0(t0) - - ...  -> fresh change -> SELL at the first '-' tick
    mids = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97]
    ticks = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids)]
    base = dict(cfar_diff_threshold=0.1, cross_mode=True, ma_period=2, ma_exit_period=3,
                direction_lookback_ticks=1, ma_flip_entry=True)
    r = replay_tick_stream(ticks, **base)
    assert [(t["entry_tick_index"], t["side"], t["entry"]) for t in r["trades"]] == [(6, "sell", 101.98)]
    for t in r["trades"]:
        assert (t["entry_ma_grad"] > 0) == (t["side"] == "buy")

    # a zero inside an uptrend that resumes the same direction -> «تغییر جهت رخ
    # نداده» -> no trade
    mids2 = [100, 101, 102, 102, 102, 103, 104, 105]
    ticks2 = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids2)]
    assert replay_tick_stream(ticks2, **base)["trades"] == []

    # regression: a long MA2 window leaves the stop reference undefined at the
    # change -> the start waits for the stop line (or never opens); it must
    # never open with stop=None
    r = replay_tick_stream(ticks, **dict(base, ma_exit_period=10))
    assert [(t["entry_tick_index"], t["side"], t["stop"]) for t in r["trades"]] == [(9, "sell", 101.5)]
    r = replay_tick_stream(ticks, **dict(base, ma_exit_period=20))
    assert r["trades"] == []

    # exit is «تغییر جهت گرادیان MA1 بعد از N نقطه», never «ma_cross»; the child
    # trade («معاملهٔ دوم») still starts on its own parameters
    mids4 = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 98, 97, 96, 97, 98, 99, 100]
    ticks4 = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids4)]
    r = replay_tick_stream(ticks4, **base, child_trade_on=True, child_profit_ticks=1,
                           child_profit_usd=0.1, ma_grad_flip_ticks=2)
    assert [(t["entry_tick_index"], t["side"], t["reason"], t["exit"]) for t in r["trades"]] == [
        (6, "sell", "ma_grad_flip", 98.02), (14, "buy", "data_end", 99.98)]
    assert [(k["entry_tick_index"], k["side"]) for k in r["child_trades"]] == [(7, "sell"), (15, "buy")]

    # «معاملات روی تغییر جهت MA1»: even with no «N» box filled the chain must
    # flip — the open trade closes right at the reversal and the next one starts
    # in the new direction (never one long trade to data_end)
    r = replay_tick_stream(ticks4, **base)
    assert [(t["entry_tick_index"], t["side"], t["reason"], t["exit"]) for t in r["trades"]] == [
        (6, "sell", "ma_grad_flip", 98.02), (14, "buy", "data_end", 99.98)]
    assert r["child_trades"] == []

    # the change point itself flips the trade: the open one closes there and
    # the next starts in the new direction right at that tick
    mids5 = [100, 101, 102, 103, 104, 103, 102, 101, 100, 99, 100, 101, 102, 103]
    ticks5 = [Tick(ts=1700000000 + i, bid=m - 0.02, ask=m + 0.02) for i, m in enumerate(mids5)]
    r = replay_tick_stream(ticks5, **base, ma_grad_flip_ticks=1)
    assert [(t["entry_tick_index"], t["side"], t["reason"]) for t in r["trades"]] == [
        (6, "sell", "ma_grad_flip"), (11, "buy", "data_end")]
