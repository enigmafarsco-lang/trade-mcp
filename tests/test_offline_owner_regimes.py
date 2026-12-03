"""Mechanical invariants on fictional, bid/ask paths. These are NOT tests of market profitability."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_m5_turn_ladder as sim
import offline_owner_regimes as owner

U = 1609459200
T = U + 7200  # NOT an offset to use for market data
B = 30 * 60
GOLD = sim.lab.DEFAULT_ALPARI_SPECS[sim.lab.GOLD]
INDEX = sim.lab.DEFAULT_ALPARI_SPECS["NAS100_i"]


def quote(t, bid, side=1):
    b, a = round(bid, 6), round(bid + 0.10, 6)
    if side == -1:
        b, a = round(400 - a, 6), round(400 - b, 6)
    return sim.lab.Quote(T + t, U + t + 0.25, b, a, 1)


def shaped(prefix, suffix, side=1, wick=1.0):
    """30 complete M1 bodies then (offset, signed change since entry). No polling interpolation."""
    p = 100.0
    path = []
    for j, move in enumerate(prefix):
        path.extend(
            quote(j * 60 + t, p + x, side) for t, x in [(0, 0), (20, wick), (40, -wick), (59, move)]
        )
        p += move
    path.extend(quote(len(prefix) * 60 + t, p + x, side) for t, x in suffix)
    return path


def bars(moves):
    p = 0.0
    out = []
    for j, d in enumerate(moves):
        out.extend((j * 60 + t, p + x * d) for t, x in [(0, 0), (20, 0.33), (40, 0.67), (59, 1)])
        p += d
    return [*out, (len(moves) * 60, p)]


def replay(rows, spec=GOLD, costs=sim.DEFAULT_COSTS):
    r = owner.Run(spec, costs)
    sim.replay(rows, spec, {}, costs, owner=r)
    return r, r.report()


def initial(r, rows, name, side=1):
    i = next(i for i, q in enumerate(rows) if q.ts == T + B)
    engine = r.engines[name] if name in r.engines else r.engines["ALIGN"]
    return engine.stats[name].paired[i, side]


@pytest.mark.parametrize("side", [1, -1])
def test_scalps_targets_complete_candles_quote_delays_and_paid_side(side):
    post = [
        (0, 0),
        (20, 0.55),
        (40, 0.7),
        (59, 1.2),
        (60, 1.2),
        (60.5, 1.22),
        (64, 1.26),
        (80, 2.05),
        (90, 2.16),
        (100, 2.4),
        (119, 2.55),
        (120, 2.55),
        (140, 2.9),
        (155, 3.25),
        (179, 3.3),
        (180, 3.3),
    ]
    rows = shaped([0.02] * 30, post, side)
    r, out = replay(rows, costs=sim.Costs(5))
    for name, end in {
        "SCALP_SEC": 64,
        "SCALP_BAR": 120,
        "TIME2": 120,
        "TIME3": 180,
        "BANK2": 90,
        "BANK3": 155,
        "TIME2_OR2": 90,
        "TIME2_OR3": 120,
        "TIME3_OR2": 90,
        "TIME3_OR3": 155,
    }.items():
        c = initial(r, rows, name, side)
        assert rows[c.index].ts == T + B + end
        # One side of actual spread plus the round-trip fee, not an exact invented $2 fill.
        assert c.net == pytest.approx(dict(post)[end] - 0.10 - 0.05)
    assert initial(r, rows, "BANK2", side).net == 2.01
    assert out["arms"]["ALIGN"]["closed"] == 0 and out["arms"]["ALIGN"]["censored"] == 1


@pytest.mark.parametrize("side", [1, -1])
def test_hold_two_opposing_bodies_not_one_no_immediate_flip_rearm_and_time_lock(side):
    rows = shaped([0.02] * 30, bars([-0.16] * 9), side, wick=0.9)
    r, out = replay(rows)
    for name, secs in [("SCALP_SEC", 60), ("SCALP_BAR", 60), ("TURN1", 60), ("ALIGN", 120)]:
        c = initial(r, rows, name, side)
        assert rows[c.index].ts == T + B + secs and c.net < 0
    for n in ("ALIGN", "WAIT180"):
        examples = r.engines[n].examples
        assert examples[1]["chart"] == sim.lab.chart_label(
            T + B + 300
        )  # M5 only now confirms SELL/BUY
        assert examples[0]["side"] != examples[1]["side"]
        assert out["arms"][n]["reentries"] == 1
        assert out["handoffs"][n]["median_exit_to_first_fresh_s"] == 180
    assert out["gates"]["ALIGN"]["flat_minute_without_setup"] > 0


@pytest.mark.parametrize("side", [1, -1])
def test_next_fresh_m1_can_trade_a_whole_new_cycle_while_control_is_still_open(side):
    # No journal or scheduled 20-minute exit. The last quote hits the protective stop
    # for the original STOP_ONLY position. Both engines see exactly the same quotes.
    post = bars([0.02, 0.02, -0.12, -0.12, -0.12, 0.12, 0.12] + [-0.01] * 13)
    t, move = post[-1]
    post[-1] = (t, move - 4.0)
    rows = shaped([0.02] * 30, post, side, wick=0.9)
    run, report = replay(rows)

    def closed_cycles(name):
        paired = run.engines[name].stats[name].paired
        return [
            (rows[i].ts - (T + B), direction, rows[c.index].ts - (T + B))
            for (i, direction), c in sorted(paired.items())
        ]

    assert closed_cycles("STOP_ONLY") == [(0, side, 20 * 60)]
    # Flat after two opposite M1s at +4m. No flip on the exit quote. At +5m
    # the *next* complete M1 and the just-closed M5 agree on the new side.
    assert closed_cycles("ALIGN") == [(0, side, 4 * 60), (5 * 60, -side, 7 * 60)]
    arms = report["arms"]
    assert arms["STOP_ONLY"]["exits"] == {"hard_stop": 1}
    assert arms["ALIGN"]["exits"] == {"M1_turn": 2}
    assert arms["ALIGN"]["losses"] == 2  # count the new trade even when it loses
    assert arms["ALIGN"]["reentries"] == 2 and arms["ALIGN"]["censored"] == 1


def test_first_mark_is_spread_not_adverse_move_and_red_exit_can_destroy_a_recovery():
    rows = shaped([0.02] * 30, bars([0, 0, 0.5]))
    _, report = replay(rows)
    assert report["arms"]["RED1"]["exits"] == report["arms"]["RED2"]["exits"] == {}
    rows = shaped([0.02] * 30, bars([-0.25, 1.1, 0.6, -0.10, -0.10]))
    r, d = replay(rows)
    assert rows[initial(r, rows, "RED1").index].ts == T + B + 60
    assert initial(r, rows, "RED1").net < 0 < initial(r, rows, "ALIGN").net
    same = d["effects"]["RED1-ALIGN"]["same"]
    assert same["lost_recovery"] == same["cut_winner"] == 1 and same["saved_green_loss"] == 0
    assert d["arms"]["RED2"]["exits"] == {"M1_turn": 1}
    # Slight green on the second candle, still more than one extra spread below first mark.
    rows = shaped([0.02] * 30, bars([-0.4, 0.05, 0.2]))
    r, _ = replay(rows)
    assert rows[initial(r, rows, "RED2").index].ts == T + B + 120


def test_same_entry_green_then_loss_vs_positive_scalp_not_just_fewer_losses_from_fewer_entries():
    rows = shaped([0.02] * 30, bars([0.70, -0.1, -1.30]))
    r, d = replay(rows)
    assert initial(r, rows, "ALIGN").green and initial(r, rows, "ALIGN").net < 0
    assert initial(r, rows, "SCALP_SEC").net > 0
    assert (
        owner.same_entries(
            r.engines["ALIGN"].stats["ALIGN"].paired,
            r.engines["SCALP_SEC"].stats["SCALP_SEC"].paired,
        )["saved_green_loss"]
        == 1
    )
    assert d["arms"]["ALIGN"]["green_to_loss"] == 1


@pytest.mark.parametrize("side", [1, -1])
def test_ten_is_a_ceiling_and_equal_sizing_uses_the_exact_same_fills_and_costs(side):
    rows = shaped([0.02] * 30, bars([1.0] * 22 + [-0.04, -0.04]), side, wick=0.12)
    r, d = replay(rows, INDEX, sim.Costs(1.0))
    stop = initial(r, rows, "ALIGN", side)
    close = rows[stop.index]
    assert close.ts == T + B + 24 * 60 and d["arms"]["GROW10"]["exits"] == {"M1_turn": 1}
    for name, n, growing in [
        ("ALIGN", 1, False),
        ("GROW3", 3, True),
        ("EQUAL3", 3, False),
        ("GROW10", 10, True),
        ("EQUAL10", 10, False),
    ]:
        # With the extra per-lot fee the old locked profit cannot fund L2 at 2 or 3 minutes.
        times = [0, *range(240, (n + 1) * 120, 120)]
        fills = [q.fill(side) for q in rows if q.ts - T - B in times]
        lots = [0.01 * (k + 1 if growing else 1) for k in range(n)]
        expected = sum(
            (side * (close.mark(side) - price) - 1.0) * lot
            for price, lot in zip(fills, lots, strict=True)
        )
        a = d["arms"][name]
        assert a["max_legs"] == n and a["net"] == pytest.approx(round(expected, 2))
        assert a["max_lot"] == pytest.approx(sum(lots))
        assert a["stress_marked"] == pytest.approx(round(expected - 0.10 * sum(lots), 2), abs=0.011)
    assert d["arms"]["GROW10"]["max_lot"] == 0.55
    _, tight = replay(rows, INDEX, sim.Costs(1, 0.031))
    assert tight["arms"]["GROW10"]["max_legs"] == 2 and tight["gates"]["ALIGN"]["add_lot_cap"] > 0
    _, gold = replay(rows, GOLD, sim.Costs(1.0))
    assert gold["arms"]["GROW10"]["max_lot"] <= 0.06


def test_size_projections_are_censored_not_phantom_closes_and_gap_can_exceed_budget():
    rows = shaped([0.02] * 30, bars([1.0] * 24), wick=0.12)
    _, base = replay(rows, INDEX)
    a = base["arms"]["GROW10"]
    assert a["entries"] == a["censored"] == 1 and a["net"] == a["closed"] == 0 and a["end_mark"] > 0
    q = rows[-1]
    crash = replace(q, ts=q.ts + 1, receipt=q.receipt + 1, bid=q.bid - 100, ask=q.ask - 100)
    _, hit = replay([*rows, crash], INDEX)
    b = hit["arms"]["GROW10"]
    assert b["max_legs"] == 10 and b["losses"] == 1 and b["worst_close"] < -owner.BUDGET
    assert b["segment_dd"] > abs(b["net"]) and b["stress_net"] < b["net"]
    _, cut = replay([*rows, replace(crash, segment=2)], INDEX)
    assert cut["arms"]["GROW10"] == a  # boundary first; new segment has no 30-minute history
    _, frozen = replay(
        [
            *rows,
            *(replace(q, ts=q.ts + t, receipt=q.receipt + t) for t in range(10, 311, 10)),
            replace(crash, ts=q.ts + 311, receipt=q.receipt + 311),
        ],
        INDEX,
    )
    assert (
        frozen["arms"]["GROW10"]["net"] == 0
        and frozen["arms"]["GROW10"]["end_mark"] == a["end_mark"]
    )


def test_risk_and_no_averaging_gates_and_distinct_s1_intra_minute_warning():
    f = owner.History.describe(
        [owner.Bar(T + k * 60, 100, 100.55, 99.55, 100.1) for k in range(30)], 1
    )
    q = quote(B, 100)
    e = owner.Engine(owner.RULES[0], GOLD, sim.Costs(3, 0.06))
    e.step(0, q, f, True, 1, 100, owner.session(q), None, 100)
    assert [v.volume for v in e.b.views[:3]] == [0.01, 0.03, 0.02]  # 5.60 / ((1.60+.1)*100+3)
    assert all(v.volume * ((e.b.dist + q.spread) * 100 + 3) <= owner.BUDGET for v in e.b.views)
    fresh = replace(f, last=T + B + 60)
    e.add(quote(B + 120, 99.9), fresh, 0, 100)
    assert e.gates["add_not_green"] == 1 and len(e.b.fills) == 1
    e.add(quote(B + 180, 100.9), replace(fresh, last=T + B + 120), 0, 100)
    assert e.gates["add_stop_or_risk"] == 1 and len(e.b.fills) == 1
    e.add(quote(B + 240, 103.0), replace(fresh, last=T + B + 180), 1, None)
    assert e.gates["add_no_fx_or_spread"] == 1 and len(e.b.fills) == 1
    for why, unit, atr in [("no_unit_spread_or_size", None, 1), ("L1_cap_or_risk", 100, 20)]:
        k = owner.Engine(owner.RULES[0], GOLD, sim.DEFAULT_COSTS)
        k.step(0, q, replace(f, atr=atr), True, 0, unit, owner.session(q), None, 100)
        assert k.b is None and k.gates[why] == 1
    # Actual 11 consecutive completed second buckets; entry frame holds BUY; forming body now falling.
    rows = shaped([0.02] * 30, [(t, -0.0015 * t * t) for t in range(14)])
    _, rep = replay(rows)
    assert rep["arms"]["WARN_S1"]["exits"] == {"intra_M1_warning": 1}
    assert rep["arms"]["TURN1"]["censored"] == rep["arms"]["ALIGN"]["censored"] == 1


def test_prior_half_hour_strict_alternation_and_high_volatility_gate_are_separate():
    def closed(signs, hot):
        return [
            owner.Bar(T + k * 60, 100, 100 + (3 if hot and k >= 25 else 0.3), 99.9, 100 + 0.05 * s)
            for k, s in enumerate(signs)
        ]

    signs = [1, -1] * 15
    f = owner.History.describe(closed(signs, True), -1)
    assert f.regime == "RANGE" and f.hot_flips and f.alternates
    # Penultimate sign changed: still a hot/reversing tape, but not a strict +-+- alternation.
    g = owner.History.describe(closed([*signs[:-1], 1], True), 1)
    assert g.run == 2 and g.hot_flips and not g.alternates
    q = quote(B, 100)
    for name, expected in [("RANGE_2", False), ("RANGE_ALLOW_ALT", True), ("SWITCH", False)]:
        rule = next(r for r in owner.RULES if r.name == name)
        e = owner.Engine(rule, GOLD, sim.DEFAULT_COSTS)
        e.step(0, q, f, True, 0, 100, owner.session(q), None, 100)
        assert (e.b is not None) == expected
    # Same profitable, protected two-M1 add; change JUST the hot-flip veto.
    for name, added in [("ALIGN", True), ("NO_HOT_ADDS", False)]:
        e = owner.Engine(next(r for r in owner.RULES if r.name == name), GOLD, sim.DEFAULT_COSTS)
        e.step(0, q, replace(g, atr=0.2), True, 0, 100, owner.session(q), None, 100)
        e.step(
            1,
            quote(B + 120, 103),
            replace(g, last=T + B + 60),
            True,
            0,
            100,
            owner.session(q),
            None,
            103,
        )
        assert (len(e.b.fills) == 2) == added
        assert e.gates["add_no_stack_regime"] == int(not added)


def test_t2_forecast_precedes_two_divergent_futures_and_counts_failed_and_right_censored_waves():
    past = [0.3, -0.1, -0.1, -0.1] * 7 + [0.3, -0.1]
    short, ds = replay(shaped(past, bars([0.30, -0.10])))
    long, dl = replay(shaped(past, bars([-0.10, -0.10, -0.10, 0.30])))
    a = short.engines["T2_LONGER"].examples[0]
    assert a == long.engines["T2_LONGER"].examples[0]
    assert (a["regime"], a["chart"], a["side"], a["t1"], a["expected_t2"]) == (
        "RANGE",
        sim.lab.chart_label(T + B),
        "SELL",
        1,
        3,
    )
    assert (
        ds["waves"]["predict_longer"]["not_longer"] == dl["waves"]["predict_longer"]["longer"] == 1
    )
    # Even a correct duration forecast can lose after crossing the spread twice-sided.
    assert ds["arms"]["T2_LONGER"]["losses"] == dl["arms"]["T2_LONGER"]["losses"] == 1
    assert dl["arms"]["T2_LONGER"]["net"] == -0.10
    _, cut = replay(shaped(past, [(0, 0)]))
    assert cut["arms"]["T2_LONGER"]["censored"] == 1
    assert cut["waves"]["predict_longer"] == {"turns": 1, "censored": 1}
    # First accessible turn within a forming candle can fail before its first confirmation.
    runup = bars([-0.1, -0.1, 0.3])
    p = runup[-1][1]
    runup += [(180 + t, p - 0.002 * t * t) for t in range(1, 13)] + [
        (200, p + 0.05),
        (220, p + 0.08),
        (239, p + 0.20),
        (240, p + 0.20),
    ]
    early, de = replay(shaped(past, runup))
    ex = early.engines["T2_EARLY_S1"].examples[0]
    assert (
        ex["side"] == "SELL"
        and T + B + 180
        < next(q.ts for q in shaped(past, runup) if sim.lab.chart_label(q.ts) == ex["chart"])
        < T + B + 240
    )
    assert de["arms"]["T2_EARLY_S1"]["exits"] == {"unconfirmed_turn": 1}


def test_session_uses_only_verified_receipt_with_coverage_denominator_and_target_fixed_at_entry():
    past = [0.3, -0.1, -0.1, -0.1] * 7 + [0.3, -0.1]
    # January: 12:30 UTC = 16:00 Tehran. Chart is deliberately unrelated.
    rows = [replace(q, receipt=q.receipt + 12 * 3600 - 10) for q in shaped(past, bars([-1.2, 0.1]))]
    r, d = replay(rows)
    pre, post = "2021-01-01 08to16", "2021-01-01 from16"
    assert (
        d["activity"][pre]["warm_seconds"] == 9.75 and d["activity"][post]["warm_seconds"] == 110.25
    )
    c = d["arms"]["TEHRAN_1_2"]
    assert c["exits"] == {"cash_target": 1} and c["by_entry_session"][pre][
        "entries_per_warm_hour"
    ] == round(3600 / 9.75, 2)
    assert r.engines["RANGE_2"].stats["RANGE_2"].summary()["exits"] == {"M1_turn": 1}
    legacy = [sim.LegacyQuote(q.ts, None, q.bid, q.ask, q.segment) for q in rows]
    _, old = replay(legacy)
    assert list(old["activity"]) == ["NO_UTC"] and "TEHRAN_1_2" not in old["arms"]
    assert "TEHRAN_1_2" in old["skipped_policies"] and "TEHRAN_1_2-RANGE_2" not in old["effects"]


def test_exact_ledger_overlay_and_next_wave_do_not_affect_scanning_or_session_clock(tmp_path):
    rows = shaped([0.02] * 30, bars([0.3, 0.3, -0.1, -0.1]))
    path = tmp_path / "s1_ticks_XAUUSD_i_20210101.jsonl"

    def write(p, records):
        p.write_text("".join(json.dumps(x) + "\n" for x in records))

    write(
        path,
        [
            dict(bid=q.bid, ask=q.ask, ts=q.ts, received_ts_utc=q.receipt, ts_basis="mt5_chart")
            for q in rows
        ],
    )

    def run():
        return sim.study(
            tmp_path, date(2021, 1, 1), rows[-1].receipt + 1, [GOLD.symbol], owner_regimes=True
        )["symbols"][GOLD.symbol]["VERIFIED"]

    a = run()
    assert a["owner"]["arms"]["ALIGN"]["closed"] == 1 and a["parity"] is None
    first, last = rows[0], rows[-1]

    def wave(first, last, engine):
        return dict(
            symbol=GOLD.symbol,
            engine=engine,
            recorded_utc=sim.lab.utc(last.receipt),
            side="buy",
            opened_at=first.ts,
            closed_at=last.ts,
            avg_entry=first.ask,
            exit_price=last.bid,
            total_volume=0.01,
            net_pnl_usd=round(last.bid - first.ask, 2),
            legs_count=1,
        )

    write(
        tmp_path / sim.lab.JOURNALS[0], [wave(first, rows[-2], "OTHER"), wave(last, last, sim.M5)]
    )
    b = run()
    assert (
        a["owner"]["arms"] == b["owner"]["arms"] and a["owner"]["effects"] == b["owner"]["effects"]
    )
    assert b["owner"]["matched_ledger_at_ALIGN"]["sibling_open"] >= 1
    assert b["recorded_matched_entry_sessions"] == {"2021-01-01 pre08": 2}
    assert b["recorded_next_closed_wave"]["counts"]["other_engine"] == 1
    assert owner.ledger_overlap([1, 2, 3, 4, 5], [(1, 4, sim.M5), (2, 5, "OTHER")], sim.M5) == {
        "unknown": 2,
        "native_open": 1,
        "both_open": 1,
        "sibling_open": 1,
    }


def test_entry_timing_compares_common_episode_side_first_fills_and_counts_unpaired_false_starts():
    native = {(90, -1): (110, 1010.0, 97.0), (300, 1): (300, 1200.0, 105.0)}
    entries = {(90, -1): (90, 990.0, 100.0), (280, -1): (280, 1180.0, 101.0)}
    c = {(90, -1): owner.Close(106, -0.45, False), (280, -1): owner.Close(281, -1.23, False)}
    d = owner.entry_timing(native, entries, c)
    assert (d["common"], d["earlier"], d["median_lead_s"], d["median_signed_price_advantage"]) == (
        1,
        1,
        20,
        3,
    )
    assert (
        d["model_only"]
        == d["native_only"]
        == d["lost_before_native"]
        == d["model_only_closed_loss"]
        == 1
    )


def test_partial_initial_minute_partial_entry_bar_and_cooldown_are_not_evidence():
    # Starting 20s into the first bucket: cannot count 30 complete M1s at B.
    rows = shaped([0.02] * 30, bars([0.40, 0.40, 0.40, 0.40]))[1:]
    _, r = replay(rows)
    assert r["first_entries"]["ALIGN"][0]["chart"] == sim.lab.chart_label(T + B + 60)
    shifted = [replace(q, ts=q.ts + 0.2) for q in shaped([0.02] * 31, bars([0.40] * 4))]
    # Entry is 0.2 into a bucket, so that whole bucket is excluded from post-entry time2.
    r, _ = replay(shifted)
    key = next(iter(r.engines["TIME2"].stats["TIME2"].paired))
    c = r.engines["TIME2"].stats["TIME2"].paired[key]
    assert shifted[c.index].ts - shifted[key[0]].ts == 180
    # A confirmed, still-positive M5 lets us compare the flat timer with a fresh signal.
    rows = shaped([0.02] * 30, bars([-0.12, -0.12, 0.25, 0.25, 0.25, 0.25]))
    _, r = replay(rows)
    assert r["gates"]["WAIT180"]["cooldown"] == 2
    assert r["handoffs"]["WAIT180"]["median_fresh_to_entry_s"] == 120
    assert r["handoffs"]["ALIGN"]["median_fresh_to_entry_s"] == 0
    assert r["handoffs"]["WAIT180"]["transitions"] == {"align:+1 -> align:+1 -> align:+1": 1}


def test_hot_single_closes_all_only_when_already_stacked_quiet_target_is_not_time_of_day():
    f = owner.History.describe(
        [owner.Bar(T + k * 60, 100, 100.12, 99.88, 100.1) for k in range(30)], 1
    )
    q = quote(B, 100)
    p = owner.session(q)
    for name, must_close in [("HOT_SINGLE", True), ("NO_HOT_ADDS", False)]:
        e = owner.Engine(next(x for x in owner.RULES if x.name == name), INDEX, sim.DEFAULT_COSTS)
        e.step(0, q, f, True, 0, 1, p, None, 100)
        e.step(1, quote(B + 120, 104), replace(f, last=T + B + 60), True, 1, 1, p, None, 104)
        assert len(e.b.fills) == 2
        e.step(
            2,
            quote(B + 180, 104),
            replace(f, last=T + B + 120, hot_flips=True),
            True,
            0,
            1,
            p,
            None,
            104,
        )
        assert (e.b is None) == must_close
        assert e.stats[name].exits["became_hot_while_stacked"] == int(must_close)
    for quiet, expected in [(True, 1), (False, 2)]:
        e = owner.Engine(
            next(x for x in owner.RULES if x.name == "QUIET_1_2"), GOLD, sim.DEFAULT_COSTS
        )
        frame = replace(f, regime="RANGE", turn=True, run=1, quiet=quiet)
        e.step(0, q, frame, True, 0, 100, p, None, 100)
        assert p.endswith("pre08") and e.b.target == expected


def test_cli_no_journal_crypto_symbol_supported_cutoff_exclusive_target_day_warmth_required(
    tmp_path, capsys
):
    rows = shaped([0.02] * 30, [(0, 0), (1, 0), (2, -10)])
    opts = [
        "--day",
        "2021-01-01",
        "--owner-regimes",
        "--logs-dir",
        str(tmp_path),
        "--symbols",
        "BITCOIN_i",
        "--json",
        "--previous-days",
        "1",
        "--legacy-prefix",
        "--before-utc",
        "00:30:02.25",
    ]
    path = tmp_path / "s1_ticks_BITCOIN_i_20210101.jsonl"

    def write(p, qs, legacy=False):
        with p.open("w") as file:
            for q in qs:
                fields = {} if legacy else dict(received_ts_utc=q.receipt, ts_basis="mt5_chart")
                print(json.dumps(dict(ts=q.ts, bid=q.bid, ask=q.ask, **fields)), file=file)

    write(path, rows)
    write(tmp_path / "s1_ticks_BITCOIN_i_20201231.jsonl", rows, True)
    assert sim.main(opts) == 0
    a, b = json.loads(capsys.readouterr().out)["separate_days"]
    assert a["symbols"]["BITCOIN_i"]["LEGACY_CHART"]["owner"]["skipped_policies"]
    d = b["symbols"]["BITCOIN_i"]["VERIFIED"]["owner"]
    assert d["warm_quotes"] == 2 and d["arms"]["ALIGN"]["censored"] == 1
    assert not b["recorded"]["PAPER"]["available"]
    write(path, rows[:3])
    assert sim.main(opts) == 2  # previous day still warms; target day does not


def test_common_native_warm_window_compares_actual_engine_event_with_m1_s1_and_no_feedback():
    from test_offline_m5_turn_ladder import N, trend

    rows = trend() + [quote(N + 481, 103.4)]
    r = owner.Run(GOLD, sim.DEFAULT_COSTS)
    native, ref = sim.replay(rows, GOLD, {}, sim.DEFAULT_COSTS, owner=r, field_test=True)
    assert (native, ref) == sim.replay(rows, GOLD, {}, sim.DEFAULT_COSTS, field_test=True)
    d = r.report()
    m5 = r.engines["M5_SOURCE"].examples[0]
    assert (m5["chart"], m5["entry"]) == (
        sim.lab.chart_label(ref[0]["opened_at"]),
        ref[0]["avg_entry"],
    )
    assert d["arms"]["M5_SOURCE"]["entries"] == d["arms"]["S1_WARM"]["entries"] == 1
    comparison = d["timing_vs_native"]["S1_WARM"]
    assert (
        comparison["common"] == 1 and comparison["median_lead_s"] == -60
    )  # 'fast' is not guaranteed earlier
    assert comparison["median_signed_price_advantage"] < 0


def test_spreadsheet_loss_saved_is_not_net_profit_and_domains_never_pool():
    import csv
    import io

    _, d = replay(shaped([0.02] * 30, bars([-0.25, 1.1, 0.6, -0.1, -0.1])))
    days = [
        dict(day_file=str(day), symbols={"S": {domain: {"owner": d}}})
        for day, domain in [(1, "VERIFIED"), (2, "LEGACY_CHART")]
    ]
    file = io.StringIO()
    owner.comparison_table({"separate_days": days}, file)
    file.seek(0)
    rows = [
        r
        for r in csv.DictReader(file, delimiter="\t")
        if r["policy"] == "RED1" and r["control"] == "ALIGN"
    ]
    assert [r["clock"] for r in rows] == ["VERIFIED", "LEGACY_CHART"]
    assert all(
        r["lost_recoveries"] == "1"
        and float(r["delta_net_usd"]) < 0
        and float(r["gross_loss_saved_usd"]) < 0
        for r in rows
    )
