"""Fictional 2021 quotes, never market evidence. Native M5 generates its own entries."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_m5_turn_ladder as sim

U = 1609459200
T = U + 7200  # deliberately different chart clock; NOT a conversion for old rows
DAY = date(2021, 1, 1)
SPEC = sim.lab.DEFAULT_ALPARI_SPECS[sim.lab.GOLD]
N = 21 * 300  # cold EMA21 warmup


def quote(t, bid, side=1):
    b, a = round(bid, 3), round(bid + 0.06, 3)
    if side < 0:
        b, a = round(400 - a, 3), round(400 - b, 3)
    return sim.lab.Quote(T + t, U + t + 0.25, b, a, 1)


def warm_path(side=1):
    # Mid-price M5 EMA pullbacks and higher breaks, not a seeded basket or mocked signal.
    out = []
    for j in range(21):
        for t in range(0, 300, 10):
            d = -min(t, 60) * 0.05 + max(0, min(180, t - 60)) * (3.4 / 180)
            out.append(quote(300 * j + t, 100 + 0.4 * j + d, side))
    return out


def bid(t):
    j = min(t, 359)
    return 108.4 + 0.02 * j + 0.00045 * j * j - max(0, t - 359) * 0.007


def trend(side=1, last=480):
    return warm_path(side) + [quote(N + t, bid(t), side) for t in range(last + 1)]


def bounce(stop_at):
    def price(t):
        if t < stop_at:
            return 108.4 + 0.02 * min(120, t)
        return 103 + min(t - stop_at, 300 - stop_at) * 7.2 / (300 - stop_at)

    return warm_path() + [quote(N + t, price(t)) for t in range(302)]


def run(path, costs=sim.DEFAULT_COSTS):
    return sim.replay(path, SPEC, {}, costs)


def new_arm(name, costs=sim.DEFAULT_COSTS):
    return sim.Arm(name, SPEC, costs, {n: sim.Score() for n in sim.ARMS})


def test_pinned_component_config_matches_clean_factory_not_process_env(monkeypatch):
    from trade_mcp.m5_candle_trend_engine import build_m5_pullback_config

    keys = ("TRADE_MCP_GOLD_M5_COUNTER_STREAK", "TRADE_MCP_GOLD_M5_ATR_LEN")
    for k in keys:
        monkeypatch.delenv(k, raising=False)
    ref = build_m5_pullback_config()
    monkeypatch.setenv(keys[0], "3")
    monkeypatch.setenv(keys[1], "6")
    assert replace(new_arm("NATIVE180").eng.cfg, entry_guard=None) == ref
    assert build_m5_pullback_config().counter_streak_exit_bars == 3
    v = new_arm("TURN_FRESH").eng.cfg
    assert (
        replace(
            v, entry_guard=None, m1_counter_exit=False, counter_streak_exit_bars=5, cooldown_sec=180
        )
        == ref
    )


@pytest.mark.parametrize("side", [1, -1])
def test_only_closed_minutes_seconds_and_signed_acceleration(side):
    f = sim.TapeSignal(SPEC.digits)
    for t in range(120):
        sig = f.update(quote(t, bid(t), side))
        assert sig.direction == 0
    # Even a huge contrary first price of the FORMING bar is not closed evidence.
    sig = f.update(quote(120, 80, side))
    assert (sig.direction, sig.m1_growing, sig.tick_direction) == (side, True, side)
    assert (sig.first_minute, sig.last_minute) == (T, T + 60)
    # A missing closed bucket is not a stale/repeated 1s signal.
    assert f.update(quote(122, bid(122), side)).tick_direction == 0
    g = sim.TapeSignal(2)
    for t in range(121):
        slow = g.update(quote(t, 100 + 0.08 * t, side))
    assert slow.direction == side and not slow.m1_growing and not slow.tick_direction


@pytest.mark.parametrize("s", [1, -1], ids=["BUY", "SELL"])
def test_generated_ladder_fills_on_fresh_ticks_and_closes_all_together(s):
    rows = trend(s) + [quote(N + 481, 103.4, s)]
    d, ref = run(rows)
    assert [
        (r["side"], r["total_volume"], r["opened_at"], r["closed_at"], r["exit_reason"])
        for r in ref
    ] == [("buy" if s == 1 else "sell", 0.01, T + N, T + N + 481, "trail_sl")]
    a = d["arms"]
    assert d["turn180_common"]["earlier_better"] == 1
    assert a["NATIVE180"]["marked"] == pytest.approx(-5.06)
    # L2 and L3 pay their own spreads; verify lots, entries and COMMON exit independently.
    q0, q2, q3, close = (quote(N + t, bid(t), s) for t in (0, 180, 300, 480))
    marks = [
        100 * lot * s * (close.mark(s) - q.fill(s))
        for q, lot in zip((q0, q2, q3), (0.01, 0.02, 0.03), strict=True)
    ]
    for i, arm in enumerate(("TURN_FRESH", "PLUS2", "PLUS23"), start=1):
        v = a[arm]
        assert v["closed"] == v["m1_exits"] == 1 and not v["censored"]
        assert v["net_closed"] == pytest.approx(round(sum(marks[:i]), 2))
        assert v["l2"] == int(i >= 2) and v["l3"] == int(i == 3)
        assert v["stress_marked"] < v["marked"]
    equal = a["EQUAL23"]
    assert equal["l2"] == equal["l3"] == 1 and equal["closed"] == equal["m1_exits"] == 1
    assert equal["marked"] == pytest.approx(round(marks[0] + marks[1] / 2 + marks[2] / 3, 2))
    assert equal["stress_marked"] == pytest.approx(equal["marked"] - 0.18)
    assert d["effects"]["PLUS23-EQUAL23"]["marked"] == pytest.approx(
        a["PLUS23"]["marked"] - equal["marked"]
    )
    assert d["gates"]["TURN_FRESH"]["also_S1_attempts"] == 3
    assert d["gates"]["TURN_FRESH"]["add_veto_stop_or_risk"] == 1


def test_replacing_counter_streak_can_hold_longer_not_just_truncate_native_horizon():
    r = warm_path()
    for j in range(5):
        # Five red M5s, each with just ONE red M1. No two-M1 turn yet.
        for t in range(300):
            d = -min(59, t) * 0.012 + max(0, t - 59) * 0.0016
            r.append(quote(N + j * 300 + t, 108.4 + 0.09 * j + d))
    r.extend(quote(N + 1500 + t, 108.86 - 0.004 * t) for t in range(121))
    d, ref = run(r)
    assert len(ref) == 1 and (ref[0]["exit_reason"], ref[0]["closed_at"]) == (
        "counter_streak",
        T + N + 1500,
    )
    assert d["arms"]["TURN180"]["m1_exits"] == 1 and d["turn180_common"]["longer_hold"] == 1


def test_exit_can_cut_a_winner_and_gap_can_overrun_budget_on_all_legs():
    d, _ = run(trend() + [quote(N + 481, bid(480) + 10), quote(N + 482, bid(480) + 4)])
    assert d["turn180_common"]["cut_native_winner"] == 1
    assert d["arms"]["TURN180"]["net_closed"] < d["arms"]["NATIVE180"]["net_closed"]
    # Same growing path/eligible adds; now the price jumps BEFORE the two closed opposite M1s.
    d, ref = run(trend(last=358) + [quote(N + 359, 103.4)])
    assert ref[0]["exit_reason"] == "trail_sl" and not d["arms"]["PLUS23"]["m1_exits"]
    a = d["arms"]
    assert (
        a["PLUS23"]["l3"] == 1
        and a["PLUS23"]["marked"] < a["PLUS2"]["marked"] < a["TURN_FRESH"]["marked"]
    )
    assert a["PLUS23"]["worst_mark"] < -5.6 and a["PLUS23"]["max_segment_dd"] > abs(
        a["PLUS23"]["marked"]
    )


@pytest.mark.parametrize(("stop_at", "opens"), [(151, 1), (251, 0)])
def test_native_cooldown_vs_fresh_m1_after_real_exit_not_an_automatic_flip(stop_at, opens):
    d, ref = run(bounce(stop_at))
    assert (
        len(ref) == 1
        and ref[0]["closed_at"] == T + N + stop_at
        and ref[0]["exit_reason"] == "hard_sl"
    )
    for k in ("NATIVE180", "TURN180"):
        assert not d["arms"][k]["early_entries"] and not d["arms"][k]["censored"]
    for k in ("FRESH5", "TURN_FRESH"):
        assert d["gates"][k]["setups_inside_180"] == 1
        assert d["gates"][k]["not_fresh"] == 1 - opens
        assert d["arms"][k]["early_entries"] == d["arms"][k]["censored"] == opens
        assert d["arms"][k]["closed"] == 1  # never book an EOF exit


def test_elapsed_time_never_opens_an_unconfirmed_setup_in_fresh_arm():
    arm = new_arm("FRESH5")
    arm.unit = 100
    arm.eng.trades_closed = [{"closed_at": T}]
    arm.q = quote(601, 100)
    for sig, blocked in [
        (sim.Signal(0), True),
        (sim.Signal(direction=1, first_minute=T - 60), True),
        (sim.Signal(direction=-1, first_minute=T + 420), True),
        (sim.Signal(direction=1, first_minute=T + 420), False),
    ]:
        arm.signal = sig
        assert arm.entry_guard(arm.eng, "buy", {}, None) == blocked
    # Minutes can confirm on a tape without *any* native M5 setup.
    d, ref = run([quote(t, 100 + 0.1 * t) for t in range(180)])
    assert (
        not ref
        and d["warm_ticks"] == 0
        and all(v["closed"] == v["censored"] == 0 for v in d["arms"].values())
    )


def test_caps_and_round_trip_fees_and_unchanged_path_controls():
    path = trend() + [quote(N + 481, 103.4)]
    d, _ = run(path)
    costly, _ = run(path, sim.Costs(2, 0.035))
    a, b = d["arms"], costly["arms"]
    assert b["PLUS2"]["l2"] == 1 and b["PLUS23"]["l3"] == 0 and b["PLUS2"] == b["PLUS23"]
    assert b["TURN_FRESH"]["net_closed"] == pytest.approx(a["TURN_FRESH"]["net_closed"] - 0.02)
    assert b["PLUS2"]["net_closed"] == pytest.approx(a["PLUS2"]["net_closed"] - 0.06)
    assert (
        costly["gates"]["TURN_FRESH"]["add_veto_lot_cap_or_step"] == 2
    )  # two distinct eligible minutes
    caps, _ = run(path, sim.Costs(0, 0.025))
    assert caps["arms"]["TURN_FRESH"] == caps["arms"]["PLUS2"] == caps["arms"]["PLUS23"]


@pytest.mark.parametrize(
    ("price", "stop", "unit", "reason"),
    [
        (109, 109, 100, "not_green_net"),
        (115, 100.01, 100, "stop_or_risk"),
        (115, 114, None, "no_usd"),
    ],
)
def test_no_averaging_a_red_leg_or_accepting_an_unbudgeted_stop(price, stop, unit, reason):
    arm = new_arm("TURN_FRESH")
    arm.side = 1
    arm.entry_unit = 100
    arm.risk = 5.6
    arm.unit = unit
    arm.legs = [sim.Leg(T, 100, 0.01, 0.06), sim.Leg(T + 150, 110, 0.02, 0.06)]
    arm.eng.basket = {"stop": stop, "stop_locked": True}
    q = quote(420, price)
    assert arm._pnl(arm.legs, q.bid) > 0
    arm.try_add(q, sim.Signal(1, True, 1, T + 300, T + 360))
    assert len(arm.legs) == 2 and arm.counts["add_veto_" + reason] == 1


def test_gap_and_frozen_price_censor_at_last_observation_without_synthetic_fills():
    before = trend(last=350)
    a, _ = run(before)
    gap = replace(quote(N + 391, 75), segment=2)
    b, ref = run([*before, gap])
    assert not ref
    assert b["segments"] == 2 and a["arms"] == b["arms"]
    assert a["arms"]["PLUS23"]["censored"] == 1 and not a["arms"]["PLUS23"]["closed"]
    # Also split a frozen stream even though heartbeats never exceeded 30 seconds.
    flat = [quote(N + t, bid(350)) for t in range(351, 660)]
    d, _ = run([*before, *flat, quote(N + 660, 75)])
    assert d["segments"] == 2 and d["arms"]["PLUS23"]["net_closed"] == 0
    assert d["arms"]["PLUS23"]["end_marks"] == a["arms"]["PLUS23"]["end_marks"]


def row(q, tagged=True):
    r = {"ts": q.ts, "bid": q.bid, "ask": q.ask, "private": "SHOULD_NOT_BE_PRINTED"}
    if tagged:
        r.update(ts_basis="mt5_chart", received_ts_utc=q.receipt)
    return r


def daily(logs, symbol=sim.lab.GOLD):
    return logs / f"s1_ticks_{symbol.replace(' ', '_')}_20210101.jsonl"


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path.stat().st_size


def test_read_only_day_sources_and_clock_domains_never_spliced(tmp_path):
    live, archive = tmp_path / "live", tmp_path / "sata"
    live.mkdir()
    archive.mkdir()
    old, marker, after = row(quote(-1, 100), False), row(quote(0, 101)), row(quote(1, 102))
    n = write_jsonl(daily(live), [old, marker, after, row(quote(2, 103), False)])
    write_jsonl(daily(archive), [old, old])
    r = sim.study(live, DAY, U + 1.25, [sim.lab.GOLD], include_prefix=True)
    g = r["symbols"][sim.lab.GOLD]
    assert (
        g["VERIFIED"]["ticks"] == g["LEGACY_CHART"]["ticks"] == 1
    )  # exclusive cutoff, no old tail
    assert g["LEGACY_CHART"]["parity"] is None and g["VERIFIED"]["parity"] is None
    assert sim.legacy_rows(daily(live), n, U, U + 1.25)[0][0].receipt is None
    assert "NOT per-tick UTC" in g["LEGACY_CHART"]["note"]
    assert r["orders_submitted"] == 0 and "SHOULD_NOT_BE_PRINTED" not in json.dumps(r)
    assert len(list(live.iterdir())) == 1 and daily(live).stat().st_size == n
    old_only = sim.study(archive, DAY, U + 30, [sim.lab.GOLD], include_prefix=True)["symbols"][
        sim.lab.GOLD
    ]
    assert not old_only["LEGACY_CHART"]["ticks"] and not old_only["VERIFIED"]["ticks"]
    assert (
        sim.study(archive, DAY, None, [sim.lab.GOLD])["symbols"][sim.lab.GOLD]["LEGACY_CHART"][
            "ticks"
        ]
        == 1
    )
    assert (
        "skip"
        in sim.study(live, DAY, None, [sim.lab.GOLD])["symbols"][sim.lab.GOLD]["LEGACY_CHART"]
    )
    with pytest.raises(ValueError, match="cutoff"):
        sim.study(archive, DAY, None, [sim.lab.GOLD], include_prefix=True)


@pytest.mark.parametrize(
    "marker",
    [
        {"ts_basis": "mt5_chart"},
        {"ts_basis": "mt5_chart", "received_ts_utc": U + 50},
        {"ts_basis": "wrong", "received_ts_utc": U + 10},
    ],
)
def test_old_prefix_is_not_utc_even_if_labels_look_right(tmp_path, marker):
    p = daily(tmp_path)
    tags = row(quote(5, 102), False) | marker
    n = write_jsonl(p, [row(quote(0, 99), False), tags, row(quote(12, 102))])
    rows, note = sim.legacy_rows(p, n, U, U + 50)
    assert not rows and "not a valid in-window anchor" in note


def test_legacy_cross_never_uses_verified_later_usdjpy_or_own_cross_as_usd(tmp_path):
    for sym in ("GBPJPY_i", "USDJPY_i"):
        write_jsonl(daily(tmp_path, sym), [row(quote(t, 155), False) for t in (0, 10, 41)])
    r = sim.study(tmp_path, DAY, None, ["GBPJPY_i"])
    g = r["symbols"]["GBPJPY_i"]["LEGACY_CHART"]
    assert "USD conversion" in g["skip"] and "arms" not in g
    s = tmp_path / "prior.json"
    s.write_text(json.dumps({"GBPJPY_i": {"usd_per_unit": 620.0}}))
    r = sim.study(tmp_path, DAY, None, ["GBPJPY_i"], specs_file=s)
    assert r["symbols"]["GBPJPY_i"]["LEGACY_CHART"]["segments"] == 2 and r["specs_sha256"]


def test_no_future_fx_at_the_actual_native_signal():
    rows = trend(last=0)
    spec = sim.lab.DEFAULT_ALPARI_SPECS["GBPJPY_i"]
    rates = sim.lab.Rates(type("FXTape", (), {"rows": [quote(N + 1, 161)]})())
    r, ref = sim.replay(rows, spec, {"USDJPY_i": rates}, sim.DEFAULT_COSTS)
    assert not ref and r["gates"]["NATIVE180"]["no_usd_at_signal"] == 1
    assert r["arms"]["NATIVE180"]["censored"] == 0


def test_journal_is_validation_only_exact_unique_baseline_or_no_claim(tmp_path):
    rows = trend() + [quote(N + 481, 103.4)]
    _, ref = run(rows)
    close = ref[0] | {"recorded_utc": sim.lab.utc(rows[-1].receipt)}
    p = daily(tmp_path)
    write_jsonl(p, (row(q) for q in rows))
    j = tmp_path / sim.lab.JOURNALS[0]
    write_jsonl(j, [close])
    r = sim.study(tmp_path, DAY, rows[-1].receipt + 1, [sim.lab.GOLD])
    g = r["symbols"][sim.lab.GOLD]["VERIFIED"]
    assert g["parity"]["status"] == "EXACT_ON_COVERED_SUBSET" and g["parity"]["exact"] == 1
    write_jsonl(j, [close | {"net_pnl_usd": 200}])
    h = sim.study(tmp_path, DAY, rows[-1].receipt + 1, [sim.lab.GOLD])["symbols"][sim.lab.GOLD][
        "VERIFIED"
    ]
    assert (
        h["arms"] == g["arms"]
        and h["parity"]["status"] == "BASELINE_NOT_REPRODUCED"
        and not h["parity"]["exact"]
    )
    # Distinct quotes at the SAME fill label are not nearest-matched.
    with p.open("a") as f:
        f.write(json.dumps(row(replace(rows[-1], ask=rows[-1].ask + 0.01))) + "\n")
    k = sim.study(tmp_path, DAY, rows[-1].receipt + 1, [sim.lab.GOLD])["symbols"][sim.lab.GOLD][
        "VERIFIED"
    ]
    assert (
        k["parity"]["status"] == "NO_COMPARABLE_CLOSES" and k["parity"]["unique_clock_paths"] == 0
    )


def test_cli_requires_an_explicit_clock_scope_and_does_not_load_backups(tmp_path, capsys):
    p = daily(tmp_path)
    write_jsonl(p.with_suffix(".old.jsonl"), [row(quote(0, 100))])
    p.touch()
    cmd = ["--logs-dir", str(tmp_path), "--day", "2021-01-01", "--symbols", sim.lab.GOLD]
    assert sim.main([*cmd, "--legacy-file-day"]) == 2 and "empty tape" in capsys.readouterr().out
    for args in (
        [],
        ["--before-utc", "03:00:00+02:00"],
        ["--legacy-file-day", "--fee-per-lot", "NaN"],
    ):
        with pytest.raises(SystemExit) as e:
            sim.main([*cmd, *args])
        assert e.value.code == 2
