"""Invented prices. Exercise *real* native detectors, not journal-derived offers."""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pytest

from trade_mcp.all_weather_paper import AllWeatherPaperSuite
from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5
from trade_mcp.native_observation import observer
from trade_mcp.native_shadow import NativeTrace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import read_native_shadow as read  # noqa: E402

T = 1609502400.0
M5 = "M5_EMA_PULLBACK_PRO"
FAST = "VSNAP6_24H"


def hybrid(gold, scale=1.3):
    if gold:
        return AllWeatherPaperSuite(wave_model="v5_m5_pullback")
    return NormalizedAllWeatherV5("TOY", price_scale=scale, usd_per_price_unit=100, lot_scale=1.5)


def seed_trend(r):
    bars = []
    for i in range(-180, 0):
        p = 3600 + max(i // 5, -8) * 1.2
        bars.append([T + i * 60, p - 0.3, p + 0.4, p - 4, p, 100])
    r.seed_m1_bars(bars, server_now_ts=T, spread=0.1)


def price(i):
    return 3599 + 0.0055 * i if i < 300 else 3600.3 - 0.22 * max(0, i - 310)


def run_path(gold, *, cd=0, scale=1.3):
    r = hybrid(gold, scale)
    seed_trend(r)
    t = NativeTrace(r, "TOY")
    t.suite.fast_shock_engine.cooldown_until = cd
    baseline = deepcopy(r)
    frames = []
    for i in range(366):
        bid = price(i) - 0.05
        tick = dict(ts=T + i, bid=bid, ask=bid + 0.1, m1_context={})
        expected = baseline.on_tick(**tick)
        events, f = t.step(T + i, T + i, bid, bid + 0.1, {})
        assert events == expected
        if f:
            f.update(
                units=[100, 100],
                m1_asof=T + i - 10,
                last_m1_close=T + i - 30,
                m1_seeded=120,
                quote_age=0,
                fx={},
            )
            frames.append(f)
    assert (
        r == baseline
    )  # state as well as returned events, including buffers, DD, cooldowns & pending
    assert observer.get() is None
    return t, frames


@pytest.mark.parametrize("gold", [True, False], ids=["gold", "normalized"])
def test_actual_signal_before_occupancy_and_unchanged_protective_exit(gold):
    t, frames = run_path(gold)
    decisions = [(f["seq"], d) for f in frames for d in f["decisions"]]
    blocked = [(seq, d) for seq, d in decisions if d["status"] == "occupancy"]
    assert len(blocked) == (9 if gold else 2)
    seq, d = blocked[0]
    assert (seq, d["source"], d["side"], d["reasons"]) == (
        333 if gold else 340,
        FAST,
        "sell",
        ["sibling_cooldown"],
    )
    assert len(d["parents"]) == 1 and d["parents"][0]["engine"] == M5
    assert d["parents"][0]["native_gross"] < 0 and d["stage"] == "would_queue_not_filled"
    assert d["ready_ts"] == T + seq - 1 + 0.25
    # Real protective stop on +340, followed by independently queued and admitted FastSnap.
    stop = next(f for f in frames if any(e["type"] == "CLOSE_ALL" for e in f["events"]))
    assert stop["seq"] == 341 and stop["events"][0]["wave"]["exit_reason"] == "hard_sl"
    assert [
        (seq, d["status"])
        for seq, d in decisions
        if d["source"] == FAST and d["status"] != "occupancy"
    ] == [(343, "pending"), (344, "admitted")]
    fill = next(d for _, d in decisions if d["source"] == FAST and d["status"] == "admitted")
    assert fill["parents"] == [] and fill["queued_at"] == [343, 0]
    study = read.SymbolStudy(
        dict(spec={"digits": 2}, econ={"min": 0.01, "step": 0.01}, **t.config()), "toy", 3, 0.5
    )
    for f in frames:
        study.frame(f)
    if gold:
        assert study.c["pairs"] == 1 and study.c["offer:repeat_after_first"] == 7
        pair = study.pairs[0]
        assert [pair["action_seq"], pair["exit_seq"]] == [334, 341]
        assert pair["net"] == pytest.approx([-6.73, -5.19, -5.32])
        assert pair["stress_net"] == pytest.approx([-6.83, -5.29, -5.52])
    else:
        assert not study.pairs and study.c["excluded:closed_before_action"] == 1
        f = next(f for f in frames if f["seq"] == 344)
        assert f["parents"][0]["vol"] == pytest.approx(f["events"][0]["leg_lot"])
        assert f["parents"][0]["avg"] == pytest.approx(f["bid"])


def test_other_cooldown_is_not_an_occupancy_only_opportunity():
    _, frames = run_path(True, cd=T + 336)
    ds = {f["seq"]: d for f in frames for d in f["decisions"] if d["source"] == FAST}
    assert ds[333]["status"] == "veto" and "independent_cooldown" in ds[333]["reasons"]
    assert ds[336]["status"] == "veto"  # last native loss-cooldown second, despite rolling +2
    assert ds[337]["status"] == "occupancy"


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("own", ["own_open"]),
        ("sibling", ["sibling_open"]),
        ("risk", ["own_open", "size_risk"]),
        ("m1", ["own_open", "m1_counter"]),
        ("cooldown", ["own_open", "cooldown"]),
        ("custom", ["own_open", "custom_guard_not_probed"]),
    ],
)
def test_m5_guard_at_real_bar_close(mode, expected):
    r = hybrid(True)
    seed_trend(r)
    t = NativeTrace(r, "TOY")
    m = r.m5_trend_engine
    for i in range(300):
        t.step(T + i, T + i, price(i) - 0.05, price(i) + 0.05, {"bias": -1})
    if mode == "sibling":
        # Controlled pre-existing native basket only; M5 candidate never injected.
        r.fast_shock_engine.pending = {
            "kind": "entry",
            "fill_ts": T + 300,
            "side": "sell",
            "speed": 3,
            "sl_dist": 10,
        }
    else:
        assert m._open_position(
            ts=T + 299,
            bid=price(299) - 0.05,
            ask=price(299) + 0.05,
            side="sell",
            sl_dist=7,
            trigger="fixture",
        )
    if mode == "risk":
        m.cfg.target_sl_usd = 0.005
    elif mode == "cooldown":
        m.cooldown_until = T + 310
    elif mode == "m1":
        m.cfg.m1_counter_veto = True
    elif mode == "custom":

        def never(*_):
            pytest.fail("a custom guard skipped by the native route must not run")

        m.cfg.entry_guard = never
    _, f = t.step(T + 300, T + 300, 3600.25, 3600.35, {"bias": -1})
    d = next(d for d in f["decisions"] if d["source"] == M5)
    assert d["side"] == "buy" and d["trigger"] == "EMA_PB" and d["bar"] == T
    assert d["reasons"] == expected and d["status"] == (
        "occupancy" if len(expected) == 1 else "veto"
    )
    assert len(d["parents"]) == 1 and not any(
        e["engine"] == M5 and e["type"] == "OPEN_L1" for e in f["events"]
    )


@pytest.mark.parametrize("gold", [False, True])
def test_admitted_z_sibling_is_not_a_mutex_veto(gold):
    r = hybrid(gold, 1)
    t = NativeTrace(r, "TOY")
    m = r.m5_trend_engine if gold else r.m5_engine
    closes = [3600 + (0.55 if i % 2 else -0.55) for i in range(59)] + [3604.2]
    bars = [[T + (i - 60) * 60, p, p + 0.3, p - 0.3, p, 1] for i, p in enumerate(closes)]
    r.seed_m1_bars(bars, server_now_ts=T, spread=0.1)
    t.step(T, T, 3603.8, 3603.9, {})
    m._open_position(ts=T, bid=3603.8, ask=3603.9, side="buy", sl_dist=3.2, trigger="fixture")
    for i in range(1, 61):
        _, f = t.step(T + i, T + i, 3603.8, 3603.9, {})
    z = next(d for d in f["decisions"] if d["source"] == "ZSCORE_MR_24H")
    assert z["status"] == "admitted" and z["side"] == "sell" and z["parents"][0]["engine"] == M5
    assert len(f["parents"]) == 2 and observer.get() is None


def test_coordination_discards_real_shock_queue_before_execution():
    from trade_mcp.s1_dual_radar import make_synthetic_dual_session

    r = hybrid(True)
    t = NativeTrace(r, "TOY")
    baseline = deepcopy(r)
    seen = []
    for ts, bid, ask, ctx in make_synthetic_dual_session():
        ev, f = t.step(ts, ts, bid, ask, ctx)
        assert ev == baseline.on_tick(ts=ts, bid=bid, ask=ask, m1_context=ctx)
        if f:
            seen.extend(d for d in f["decisions"] if d["source"] == "SHOCK10_DYN_RUN")
    assert seen and all(
        d["status"] == "occupancy"
        and d["stage"] == "queued_then_cancelled"
        and d["intent_engine_space"]["kind"] == "open"
        and d["reasons"] == ["vsnap_coordination"]
        and any(p["engine"] == FAST for p in d["parents"])
        for d in seen
    )
    assert r == baseline


@pytest.mark.parametrize("gold", [True, False])
def test_jump_cancels_real_pending_without_misclassifying_a_veto(gold):
    t = NativeTrace(hybrid(gold, 1), "TOY")
    created = None
    for i in range(90):
        bid = 3600 + 0.22 * max(0, i - 35)
        _, f = t.step(T + i, T + i, bid, bid + 0.3, {})
        if f and any(d["status"] == "pending" for d in f["decisions"]):
            created = f
            break
    assert created
    ev, jump = t.step(T + i + 1, T + i + 1, bid + 9, bid + 9.3, {})
    assert not ev and jump["guards"]["teleport_until"] > jump["ts"]
    [rejected] = jump["decisions"]
    assert rejected["status"] == "not_filled" and rejected["queued_at"] == [created["seq"], 0]
    assert rejected["reasons"] == ["outer_guard_or_reset"] and not jump["parents"]
