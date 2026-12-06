"""Tests for the causal multi-layer AI paper trader (offline, synthetic)."""

import json
from pathlib import Path

import pytest

from trade_mcp.ai_trader import (
    Bar,
    DataError,
    load_m1_csv,
    load_news_calendar,
    lots_for_risk,
    normalize_params,
    prior_extreme,
    run_backtest,
)


def _bars(specs):
    """specs: list of (ts, o, h, l, c)"""
    return [Bar(ts=t, open=o, high=h, low=lo, close=c) for t, o, h, lo, c in specs]


def _flat_bars(n=300, price=2700.0, step_ts=60, start_ts=1_700_000_000):
    bars = []
    p = price
    for k in range(n):
        bars.append(Bar(ts=start_ts + k * step_ts, open=p, high=p + 0.5, low=p - 0.5, close=p))
    return bars


def test_loader_parses_alpari_split_datetime(tmp_path: Path):
    csv_path = tmp_path / "sample.csv"
    lines = ["ts,datetime,open,high,low,close,"]
    base = 1_700_000_000
    for k in range(250):
        lines.append(f"{base + k * 60},2023-11-14,10:{k % 60:02d}:00 AM,2700.0,2701.0,2699.0,2700.5")
    csv_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    bars = load_m1_csv(csv_path)
    assert len(bars) == 250
    assert bars[0].ts == base
    assert bars[0].high == 2701.0


def test_loader_rejects_bad_ohlc(tmp_path: Path):
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text("ts,datetime,open,high,low,close,\n1700000000,d,t,2700,2699,2698,2701\n", encoding="utf-8")
    with pytest.raises(DataError):
        load_m1_csv(csv_path)


def test_lots_for_risk_floors_to_step():
    lots = lots_for_risk(equity=10_000.0, risk_pct=0.5, sl_distance=2.0)
    assert lots == 0.25
    assert lots_for_risk(equity=10_000.0, risk_pct=0.5, sl_distance=400.0) is None  # cannot afford min lot


def test_prior_extreme_excludes_current_bar():
    bars = _flat_bars(5)
    bars[3] = Bar(ts=bars[3].ts, open=2700, high=9999.0, low=2699.0, close=2700.0)
    assert prior_extreme(bars, 4, 4, "high") == 9999.0
    # at i=3 the current bar's extreme must NOT be visible
    assert prior_extreme(bars, 3, 3, "high") == 2700.5


def _mk_position(side="buy", entry=100.0, sl=99.0, tp=101.0):
    from trade_mcp.ai_trader import Position

    return Position(
        side=side, entry_ts=0, entry_i=0, entry=entry, lots=0.1,
        sl=sl, tp=tp, risk_amount=10.0, setup="test", regime="bull",
        score=50.0, atr=1.0, ema_fast=1.0, ema_slow=1.0, adx=20.0,
        peak_price=entry,
    )


def test_ambiguous_bar_resolves_as_stop_not_target():
    from trade_mcp import ai_trader

    pos = _mk_position("buy")
    bar = Bar(ts=120, open=100.2, high=101.6, low=98.4, close=100.0)  # spans sl 99 and tp 101
    params = {"trail_atr_mult": 0.0, "max_hold_bars": 999, "flat_before_break": False,
              "be_trigger_r": 0.0, "daily_break_start": "23:59", "daily_break_end": "23:59"}
    _, hit = ai_trader._manage_position(pos, bar, 1, params)
    assert hit == (99.0, "stop_ambiguous_bar")


def test_gap_through_stop_fills_at_open_not_at_stop():
    from trade_mcp import ai_trader

    pos = _mk_position("buy")
    bar = Bar(ts=120, open=97.0, high=97.6, low=96.5, close=97.2)  # opens through sl=99
    params = {"trail_atr_mult": 0.0, "max_hold_bars": 999, "flat_before_break": False,
              "be_trigger_r": 0.0, "daily_break_start": "23:59", "daily_break_end": "23:59"}
    _, hit = ai_trader._manage_position(pos, bar, 1, params)
    assert hit == (97.0, "gap_stop")


def _flat_params():
    return {
        "setup": "breakout", "adx_min": 1.0, "er_min": 0.0, "atr_mult": 1.0,
        "target_r": 1.0, "breakout_lookback": 5, "max_hold_bars": 30,
        "be_trigger_r": 0.0, "spread_cost": 0.0, "session_start_hour": 0,
        "session_end_hour": 24, "flat_before_break": False, "max_trades_per_day": 50,
        "max_daily_loss_pct": 99.0, "cooldown_consecutive_losses": 99,
        "news_window_minutes": 0, "min_stop_price": 0.0,
        "daily_break_start": "23:59", "daily_break_end": "23:59",
    }


def test_no_lookahead_prefix_invariance():
    """Decisions on a prefix must be identical when the future is removed."""
    bars = _flat_bars(0)
    price = 100.0
    ts = 1_700_000_000
    import random
    rng = random.Random(42)
    for k in range(400):
        o = price
        drift = rng.choice([-0.4, -0.2, 0.0, 0.2, 0.4])
        c = o + drift
        h = max(o, c) + rng.uniform(0.1, 0.6)
        lo = min(o, c) - rng.uniform(0.1, 0.6)
        bars.append(Bar(ts=ts + k * 60, open=o, high=h, low=lo, close=c))
        price = c
    params = _flat_params()
    full = run_backtest(bars, params)
    cutoff = len(bars) // 2
    part = run_backtest(bars[:cutoff], params)
    full_entries = [(t["entry_ts"], t["side"]) for t in full["trades"] if t["entry_ts"] < bars[cutoff].ts]
    part_entries = [(t["entry_ts"], t["side"]) for t in part["trades"]]
    assert full_entries == part_entries


def test_news_blackout_blocks_entries(tmp_path: Path):
    news_path = tmp_path / "news.json"
    news_path.write_text(json.dumps({"events": [{"utc": "2023-11-14T10:30:00+00:00", "name": "Test CPI", "tier": "high"}]}), encoding="utf-8")
    events = load_news_calendar(news_path)
    assert events[0]["name"] == "Test CPI"
    bars = _flat_bars(0)
    price, ts = 100.0, 1_700_000_000
    # place an event exactly at a bar near the end of a rising streak
    for k in range(120):
        o = price
        c = o + 0.1
        bars.append(Bar(ts=ts + k * 60, open=o, high=c + 0.05, low=o - 0.05, close=c))
        price = c
    # sanity: with blackout covering all bars, no trades may open
    blackout_all = [{"ts": 0, "name": "everything", "tier": "high"}] * 0 + [{"ts": bars[0].ts, "name": "x", "tier": "high"}, {"ts": bars[-1].ts, "name": "y", "tier": "high"}]
    report = run_backtest(bars, {**_flat_params(), "news_window_minutes": 10000}, news_events=blackout_all)
    assert report["n_trades"] == 0


def test_unknown_param_rejected():
    with pytest.raises(DataError):
        normalize_params({"setup": "breakout", "not_a_param": 1})
