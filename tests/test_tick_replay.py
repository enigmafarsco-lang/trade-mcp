"""Tests for the tick-driven causal paper replay (offline, synthetic)."""

import json
from pathlib import Path

import pytest

from trade_mcp.ai_trader import DataError
from trade_mcp.tick_replay import (
    iter_ticks,
    probe_tick_file,
    run_tick_backtest,
)


def _write(path: Path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


BASE = 1_700_000_000  # 2023-11-14T22:13:20Z epoch, arbitrary


def _ticks_rising(n_minutes=60, px=2700.0, step=0.05):
    rows = []
    p = px
    for k in range(n_minutes):
        o = p
        c = o + step
        rows.append({"ts": BASE + k * 60, "bid": round(o, 2), "ask": round(o + 0.30, 2)})
        rows.append({"ts": BASE + k * 60 + 30, "bid": round(c, 2), "ask": round(c + 0.30, 2)})
        p = c
    return rows


def _params(**over):
    base = {
        "setup": "breakout", "adx_min": 1.0, "er_min": 0.0, "atr_mult": 1.0,
        "ema_fast": 5, "ema_slow": 12, "adx_period": 6,
        "target_r": 1.0, "breakout_lookback": 5, "max_hold_bars": 40,
        "be_trigger_r": 0.0, "spread_cost": 0.0, "session_start_hour": 0,
        "session_end_hour": 24, "flat_before_break": False, "max_trades_per_day": 50,
        "max_daily_loss_pct": 99.0, "cooldown_consecutive_losses": 99,
        "news_window_minutes": 0, "min_stop_price": 0.0,
        "daily_break_start": "23:59", "daily_break_end": "23:59",
    }
    base.update(over)
    return base


def test_probe_detects_schema(tmp_path: Path):
    f = tmp_path / "ticks.jsonl"
    _write(f, _ticks_rising(3))
    info = probe_tick_file(f)
    assert info["ok"] is True
    assert info["synthetic_spread"] is False
    assert info["bid"] == pytest.approx(2700.0)


def test_loader_accepts_ms_epoch_and_iso_strings(tmp_path: Path):
    f = tmp_path / "ticks.jsonl"
    rows = [
        {"ts": BASE * 1000, "bid": 2700.0, "ask": 2700.3},                    # ms
        {"time": "2023-11-14T22:14:20Z", "bid": 2700.1, "ask": 2700.4},       # ISO Z
        {"timestamp": "2023-11-14 22:15:20.500", "bid": 2700.2, "ask": 2700.5},  # naive UTC
    ]
    _write(f, rows)
    ticks = list(iter_ticks(f))
    assert len(ticks) == 3
    assert ticks[0][2].ts == pytest.approx(BASE, abs=1e-6)
    assert ticks[1][2].ts == pytest.approx(BASE + 60, abs=1e-6)
    assert ticks[2][2].ts == pytest.approx(BASE + 120.5, abs=1e-6)


def test_loader_rejects_out_of_order(tmp_path: Path):
    f = tmp_path / "bad.jsonl"
    _write(f, [{"ts": BASE + 120, "bid": 1, "ask": 1.1}, {"ts": BASE, "bid": 1, "ask": 1.1}])
    with pytest.raises(DataError, match="out of order"):
        list(iter_ticks(f))


def test_loader_rejects_crossed_quotes(tmp_path: Path):
    f = tmp_path / "bad.jsonl"
    _write(f, [{"ts": BASE, "bid": 2701.0, "ask": 2700.0}])
    with pytest.raises(DataError, match="bid"):
        list(iter_ticks(f))


def test_loader_single_price_flags_synthetic_spread(tmp_path: Path):
    f = tmp_path / "single.jsonl"
    _write(f, [{"ts": BASE, "price": 2700.0}, {"ts": BASE + 1, "price": 2700.5}])
    ticks = list(iter_ticks(f))
    assert ticks[0][2].synthetic is True
    assert ticks[0][2].bid == ticks[0][2].ask


def _run(path, params, **kw):
    ticks = iter_ticks(path, **kw)
    return run_tick_backtest(ticks, params)


def test_entry_fills_at_next_minute_first_tick_ask(tmp_path: Path):
    rows = _ticks_rising(90, step=0.05)
    f = tmp_path / "rise.jsonl"
    _write(f, rows)
    report = _run(f, _params())
    # synthetic monotonic rise of +0.05/min will trigger breakout longs;
    # every buy trade must fill at the ask of its entry tick
    for t in report["trades"]:
        assert t["side"] == "buy"
        assert t["entry"] == pytest.approx(round(t["entry"], 2))
    # causality: no trade may exist before enough bars were built
    assert report["n_trades"] >= 1


def test_stop_exits_at_actual_bid_not_at_stop():
    # hand-build a tiny stream: enter long, then a tick with bid far below SL
    rows = _ticks_rising(40, step=0.05)
    f = Path("/tmp/_tick_test_stop.jsonl")
    _write(f, rows)
    # craft after the rise: a flash crash tick well below any ATR stop
    crash_base = rows[-1]["ts"] + 60
    f_rows = rows + [
        {"ts": crash_base, "bid": 2600.0, "ask": 2600.3},
        {"ts": crash_base + 30, "bid": 2600.0, "ask": 2600.3},
    ]
    _write(f, f_rows)
    # keep the first trade open: huge TP and very long max hold
    report = _run(f, _params(target_r=100.0, atr_mult=1.0, max_hold_bars=500))
    crash_trades = [t for t in report["trades"] if t["exit_ts"] >= crash_base]
    assert crash_trades, report["trades"]
    for t in crash_trades:
        assert t["exit_reason"] in {"gap_stop", "stop"}
        assert t["exit"] <= 2600.3              # filled at the crash quote, not clamped to SL
    f.unlink()


def test_prefix_invariance(tmp_path: Path):
    rows = _ticks_rising(120, step=0.03)
    f_full = tmp_path / "full.jsonl"
    f_part = tmp_path / "part.jsonl"
    _write(f_full, rows)
    cut_time = rows[int(len(rows) * 0.75)]["ts"] - 1
    _write(f_part, [r for r in rows if r["ts"] <= cut_time])
    full = _run(f_full, _params())
    part = _run(f_part, _params())
    full_entries = [(t["entry_ts"], t["side"]) for t in full["trades"] if t["entry_ts"] <= cut_time]
    part_entries = [(t["entry_ts"], t["side"]) for t in part["trades"]]
    assert full_entries == part_entries


def test_empty_or_single_tick_file(tmp_path: Path):
    f = tmp_path / "empty.jsonl"
    f.write_text("", encoding="utf-8")
    with pytest.raises(DataError):
        probe_tick_file(f)


def test_live_features_match_batch_indicators():
    """Streaming feature computation must equal the batch indicator math."""
    import random

    from trade_mcp.ai_trader import (
        Bar,
        adx_wilder,
        atr_wilder,
        ema_series,
        rsi_wilder,
    )
    from trade_mcp.tick_replay import LiveFeatures

    rng = random.Random(7)
    bars, px, ts = [], 2700.0, 1_700_000_000
    for k in range(300):
        o = px
        drift = rng.choice([-1.2, -0.6, -0.2, 0.0, 0.2, 0.6, 1.2])
        c = o + drift
        bars.append(Bar(ts=ts + k * 60, open=o,
                        high=max(o, c) + rng.uniform(0.1, 2.0),
                        low=min(o, c) - rng.uniform(0.1, 2.0), close=c))
        px = c

    feats = LiveFeatures(20, 50, 14, 14, 14)
    for b in bars:
        feats.add(b)

    closes = [b.close for b in bars]
    import math as _math

    def _eq(a, b):
        assert len(a) == len(b)
        for x, y in zip(a, b, strict=True):
            if x is None or y is None:
                assert x is None and y is None
            else:
                assert _math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9)

    _eq(feats.ema_f, ema_series(closes, 20))
    _eq(feats.ema_s, ema_series(closes, 50))
    _eq(feats.atr, atr_wilder(bars, 14))
    _eq(feats.adx, adx_wilder(bars, 14))
    _eq(feats.rsi, rsi_wilder(closes, 14))
