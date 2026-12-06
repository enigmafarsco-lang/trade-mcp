"""Causal paper replay tests; all market rows here are synthetic test fixtures."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from trade_mcp.causal_replay import (
    CausalPaperSession,
    DecisionError,
    ReplayConfig,
    ReplayDataError,
    build_context,
    load_records,
    market_gap_audit,
    parse_decision,
    parse_records,
    run_causal_replay,
)

UTC = timezone.utc


def tick_rows(count: int = 700):
    start = datetime(2026, 1, 2, tzinfo=UTC)
    return [
        {
            "time_ms": int((start + timedelta(seconds=index)).timestamp() * 1000),
            "bid": 100.0,
            "ask": 100.1,
        }
        for index in range(count)
    ]


def m1_rows(count: int = 20):
    start = datetime(2026, 1, 2, tzinfo=UTC)
    return [
        {
            "time": int((start + timedelta(minutes=index)).timestamp()),
            "open": 100.0,
            "high": 100.2,
            "low": 99.8,
            "close": 100.0,
        }
        for index in range(count)
    ]


def test_loader_requires_ordered_real_fields_and_does_not_sort():
    with pytest.raises(ReplayDataError, match="strictly increasing"):
        parse_records([
            {"time": "2026-01-01T00:00:01+00:00", "bid": 100, "ask": 100.1},
            {"time": "2026-01-01T00:00:00+00:00", "bid": 100, "ask": 100.1},
        ])

    with pytest.raises(ReplayDataError, match="timezone"):
        parse_records([{"time": "2026-01-01T00:00:00", "bid": 100, "ask": 100.1}])


def test_mt5_csv_shape_keeps_broker_wall_clock_unresolved_until_timezone_is_supplied(tmp_path):
    path = tmp_path / "xauusd_m1_year.csv"
    path.write_text(
        "\ufeff<DATE>,<TIME>,<OPEN>,<HIGH>,<LOW>,<CLOSE>,<TICKVOL>\n"
        "2026.01.02,07:00,100,101,99,100.5,2\n"
        "2026.01.02,07:01,100.5,102,100,101,3\n",
        encoding="utf-8",
    )
    with pytest.raises(ReplayDataError, match="explicit UTC basis"):
        load_records(path, mode="m1")

    records = load_records(path, mode="m1", naive_time_basis="+02:00")
    assert records[0].timestamp.isoformat() == "2026-01-02T05:00:00+00:00"
    assert records[0].bar_open == pytest.approx(100.0)
    assert records[1].close == pytest.approx(101.0)


def test_split_datetime_export_uses_numeric_ts_and_correct_ohlc_columns(tmp_path):
    path = tmp_path / "3month.csv"
    path.write_text(
        "ts,datetime,open,high,low,close,\n"
        "1786964400,2026-08-17,11:00:00 AM,4395.63,4396.01,4394.54,4395.34\n"
        "1786964460,2026-08-17,11:01:00 AM,4395.34,4395.71,4394.84,4395.09\n",
        encoding="utf-8",
    )
    records = load_records(path, mode="m1")
    assert records[0].timestamp.isoformat() == "2026-08-17T11:00:00+00:00"
    assert records[0].bar_open == pytest.approx(4395.63)
    assert records[0].high == pytest.approx(4396.01)
    assert records[0].low == pytest.approx(4394.54)
    assert records[0].close == pytest.approx(4395.34)


def test_time_utc_header_is_not_a_timezone_assertion(tmp_path):
    path = tmp_path / "bars.csv"
    path.write_text(
        "time_utc,open,high,low,close\n"
        "2026-01-02 07:00,100,101,99,100\n"
        "2026-01-02 07:01,100,101,99,100\n",
        encoding="utf-8",
    )
    with pytest.raises(ReplayDataError, match="explicit UTC basis"):
        load_records(path, mode="m1")
    records = load_records(path, mode="m1", naive_time_basis="utc")
    assert records[0].timestamp.isoformat() == "2026-01-02T07:00:00+00:00"


def test_headerless_gold_export_and_tick_directory_are_explicitly_supported(tmp_path):
    bars = tmp_path / "bars.csv"
    bars.write_text(
        "1767337200,2026-01-02T07:00:00Z,100,101,99,100.5,2\n"
        "1767337260,2026-01-02T07:01:00Z,100.5,102,100,101,3\n",
        encoding="utf-8",
    )
    records = load_records(bars, mode="m1")
    assert [record.source_index for record in records] == [0, 1]
    assert records[0].bar_open == pytest.approx(100.0)

    ticks = tmp_path / "ticks"
    ticks.mkdir()
    (ticks / "late.jsonl").write_text(
        '{"time_ms": 1767337261000, "bid": 100.2, "ask": 100.3}\n',
        encoding="utf-8",
    )
    (ticks / "early.jsonl").write_text(
        '{"time_ms": 1767337200000, "bid": 100.0, "ask": 100.1}\n',
        encoding="utf-8",
    )
    merged = load_records(ticks, mode="tick")
    assert [record.timestamp for record in merged] == sorted(record.timestamp for record in merged)
    assert [record.source_index for record in merged] == [0, 1]

    (ticks / "overlap.jsonl").write_text(
        '{"time_ms": 1767337261000, "bid": 100.2, "ask": 100.3}\n',
        encoding="utf-8",
    )
    with pytest.raises(ReplayDataError, match="overlapping"):
        load_records(ticks, mode="tick")


def test_context_uses_only_prefix_and_excludes_forming_m1_bucket():
    records = parse_records(m1_rows())
    cutoff = records[5].end_timestamp
    context = build_context(
        records,
        cutoff,
        config=ReplayConfig(warmup_minutes=5, context_lookback_minutes=5),
    )
    assert context.latest_available["timestamp"] == records[5].timestamp.isoformat()
    for window in context.windows.values():
        assert all(bar["end"] <= cutoff.isoformat() for bar in window["bars"])
    assert all(
        record.timestamp + timedelta(minutes=1) <= cutoff
        for record in records[:6]
    )


def test_tick_cycle_records_decision_before_next_quote_and_uses_actual_ask_bid():
    rows = tick_rows()
    rows[302]["bid"], rows[302]["ask"] = 101.0, 101.1
    records = parse_records(rows)
    seen = []

    def decide(context):
        seen.append(context.public())
        assert context.latest_available["timestamp"] <= context.as_of.isoformat()
        return {
            "action": "buy",
            "stop_loss": 99.0,
            "take_profit": 100.8,
            "horizon_seconds": 120,
            "volume": 1,
            "skill_version": "test-v1",
        }

    report = run_causal_replay(
        records,
        decide,
        config=ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    cycle = report["cycles"][0]
    assert len(seen) == 1
    assert cycle["decision_cutoff"] == records[300].timestamp.isoformat()
    assert cycle["entry_timestamp"] == records[301].timestamp.isoformat()
    assert cycle["entry_price"] == pytest.approx(100.1)
    assert cycle["exit_timestamp"] == records[302].timestamp.isoformat()
    assert cycle["exit_price"] == pytest.approx(101.0)
    assert cycle["outcome"] == "win"
    assert cycle["price_pnl"] == pytest.approx(0.9)
    assert cycle["cash_pnl"] is None
    assert report["protocol"]["future_hidden_during_decision"] is True
    assert report["execution_authorized"] is False


def test_entry_price_gap_rejects_old_levels_instead_of_repricing_them():
    rows = tick_rows()
    rows[301]["bid"], rows[301]["ask"] = 102.0, 102.2
    records = parse_records(rows)

    report = run_causal_replay(
        records,
        lambda _context: {
            "action": "buy", "stop_loss": 99, "take_profit": 101, "horizon_seconds": 60,
        },
        config=ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    cycle = report["cycles"][0]
    assert cycle["status"] == "rejected"
    assert cycle["outcome"] == "levels_invalid_at_observed_entry"
    assert cycle["entry_price"] == pytest.approx(102.2)


def test_m1_ohlc_outcome_is_explicitly_bar_bound():
    rows = m1_rows()
    rows[6]["high"] = 102.0
    records = parse_records(rows)
    report = run_causal_replay(
        records,
        lambda _context: {
            "action": "buy", "stop_loss": 99, "take_profit": 101, "horizon_seconds": 300,
        },
        config=ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    cycle = report["cycles"][0]
    assert cycle["entry_basis"] == "next_m1_bar_open_no_bid_ask"
    assert cycle["exit_basis"] == "decision_level_confirmed_by_m1_ohlc"
    assert cycle["price_quality"] == "bar_bound_not_intrabar_quote"
    assert cycle["outcome"] == "win"


def test_market_gap_audit_labels_weekend_without_filling_bars():
    start = datetime(2026, 1, 2, 21, 53, tzinfo=UTC)  # Friday
    rows = [
        {
            "time": int((start + timedelta(minutes=index)).timestamp()),
            "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
        }
        for index in range(2)
    ]
    sunday = datetime(2026, 1, 4, 23, 5, tzinfo=UTC)
    rows.append({
        "time": int(sunday.timestamp()),
        "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
    })
    records = parse_records(rows, mode="m1")
    audit = market_gap_audit(records)
    assert audit["observed_gap_count"] == 1
    assert audit["weekend_pattern_count"] == 1
    assert audit["gaps"][0]["kind"] == "observed_weekend_closure_pattern"
    assert audit["gaps"][0]["gap_seconds"] > 24 * 3600


def test_m1_gap_through_level_is_unresolved_not_filled_at_level():
    friday = datetime(2026, 1, 2, 21, 50, tzinfo=UTC)
    rows = [
        {
            "time": int((friday + timedelta(minutes=index)).timestamp()),
            "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
        }
        for index in range(3)
    ]
    sunday = datetime(2026, 1, 4, 23, 5, tzinfo=UTC)
    rows.extend([
        {"time": int(sunday.timestamp()), "open": 102.0, "high": 103.0, "low": 101.5, "close": 102.5},
        {"time": int((sunday + timedelta(minutes=1)).timestamp()), "open": 102.5, "high": 102.7, "low": 102.3, "close": 102.4},
    ])
    records = parse_records(rows, mode="m1")
    report = run_causal_replay(
        records,
        lambda _context: {
            "action": "buy", "stop_loss": 99, "take_profit": 101,
            "horizon_seconds": 200000,
        },
        config=ReplayConfig(
            warmup_minutes=1, context_lookback_minutes=1, max_cycles=1,
            max_horizon_seconds=300000,
        ),
    )
    cycle = report["cycles"][0]
    assert cycle["status"] == "unresolved"
    assert cycle["outcome"] == "gap_through_protective_level"
    assert cycle["price_pnl"] is None
    assert cycle["market_gap_before_observation"]["kind"] == "observed_weekend_closure_pattern"
    assert report["source"]["market_gap_audit"]["weekend_pattern_count"] == 1


def test_m1_both_levels_in_one_bar_are_not_ordered_by_guess():
    rows = m1_rows()
    rows[6]["high"], rows[6]["low"] = 102.0, 98.0
    records = parse_records(rows)
    report = run_causal_replay(
        records,
        lambda _context: {
            "action": "buy", "stop_loss": 99, "take_profit": 101, "horizon_seconds": 300,
        },
        config=ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    cycle = report["cycles"][0]
    assert cycle["status"] == "unresolved"
    assert cycle["outcome"] == "ambiguous_intrabar_path"
    assert cycle["price_pnl"] is None


def test_next_decision_receives_only_prior_cycle_summary():
    rows = tick_rows(1_000)
    records = parse_records(rows)
    contexts = []

    def decide(context):
        contexts.append(context)
        if context.cycle_index == 1:
            return {"action": "wait", "skill_version": "a"}
        return {"action": "wait", "skill_version": "b"}

    report = run_causal_replay(
        records,
        decide,
        config=ReplayConfig(
            warmup_minutes=5, context_lookback_minutes=5, decision_interval_seconds=60, max_cycles=2,
        ),
    )
    assert [context.cycle_index for context in contexts] == [1, 2]
    assert contexts[0].prior_cycles == ()
    assert len(contexts[1].prior_cycles) == 1
    assert contexts[1].prior_cycles[0]["outcome"] == "not_traded"
    assert report["summary"]["decisions_wait"] == 2


def test_decision_cannot_supply_entry_or_openecode_source():
    config = ReplayConfig()
    with pytest.raises(DecisionError, match="entry price"):
        parse_decision({"action": "buy", "entry": 100, "stop_loss": 99, "take_profit": 101}, config=config)
    with pytest.raises(DecisionError, match="OpenCode"):
        parse_decision({"action": "wait", "source": "opencode"}, config=config)


def test_stepwise_session_exposes_one_context_then_records_outcome():
    rows = tick_rows()
    rows[302]["bid"], rows[302]["ask"] = 101.0, 101.1
    records = parse_records(rows)
    session = CausalPaperSession(
        records,
        ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    context = session.next_context()
    assert context is not None
    assert session.pending["decision_cutoff"] == context.as_of.isoformat()
    result = session.record_decision({
        "action": "buy", "stop_loss": 99, "take_profit": 100.8, "horizon_seconds": 120,
    })
    assert result["outcome"] == "win"
    assert session.finished is True
    assert session.next_context() is None
    restored = CausalPaperSession.from_state(records, session.state())
    assert restored.finished is True
    assert restored.results == session.results


def test_stepwise_session_rejects_changed_input():
    records = parse_records(tick_rows())
    session = CausalPaperSession(
        records,
        ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    session.next_context()
    changed = list(tick_rows())
    changed[0]["bid"] = 99.9
    with pytest.raises(ReplayDataError, match="input changed"):
        CausalPaperSession.from_state(parse_records(changed), session.state())


def test_cash_pnl_requires_explicit_multiplier():
    rows = tick_rows()
    rows[302]["bid"], rows[302]["ask"] = 101.0, 101.1
    records = parse_records(rows)
    report = run_causal_replay(
        records,
        lambda _context: {
            "action": "buy", "stop_loss": 99, "take_profit": 100.8,
            "horizon_seconds": 120, "volume": 2, "multiplier": 10,
        },
        config=ReplayConfig(warmup_minutes=5, context_lookback_minutes=5, max_cycles=1),
    )
    assert report["cycles"][0]["cash_pnl"] == pytest.approx(18.0)
    assert report["summary"]["cash_pnl_available"] == pytest.approx(18.0)
