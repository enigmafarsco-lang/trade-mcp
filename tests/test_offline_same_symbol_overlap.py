"""Mechanical A/B checks on fictional bid/ask paths. No owner prices, orders or live changes."""

import csv
import hashlib
import json
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from random import Random

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_same_symbol_overlap as ov  # noqa: E402

cash = ov.cash
GOLD = cash.lab.DEFAULT_ALPARI_SPECS["XAUUSD_i"]
UTC = int(datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp())
T = UTC + 7200
COSTS = cash.sim.Costs(5)  # 0.05 USD per 0.01-lot ticket, IN ADDITION to its spread


def q(t, move, side=1, *, receipt=None, segment=1):
    bid, ask = 100 + move, 100.1 + move
    if side == -1:
        bid, ask = 400 - ask, 400 - bid
    return cash.lab.Quote(
        T + t, UTC + (t if receipt is None else receipt), round(bid, 6), round(ask, 6), segment
    )


def frame(last, side, **kwargs):
    bars = [cash.owner.Bar(T + j * 60, 100, 100.4, 99.4, 100 + side * 0.02) for j in range(30)]
    return replace(cash.owner.History.describe(bars, side), last=T + last, atr=1.0, **kwargs)


@pytest.mark.parametrize("side", [1, -1])
def test_second_trade_can_open_while_first_is_losing_and_take_profit_before_it(side):
    a = ov.Pair(GOLD, COSTS, 1, 2)
    f, f1 = frame(-60, side), frame(0, side)
    a.step(0, q(0, 0, side), f, True, 100)
    for i in range(1, 60):
        a.step(i, q(i, 0, side), f, False, 100)
    assert a.two.peak_open == 1  # no stacking per tick on the entry's M1
    a.step(60, q(60, -0.3, side), f1, True, 100)
    assert a.one.slots[0].pos.index == 0
    assert [s.pos.index for s in a.two.slots] == [0, 60]
    assert a.two.tags[60].control_full and a.two.tags[60].overlap
    a.step(61, q(61, 0.9, side), f1, False, 100)
    assert a.two.slots[0].pos.index == 0 and a.two.slots[1].pos is None
    assert a.two.slots[1].stats.paired[60, side].net == 1.05
    a.step(62, q(61.75, 0.95, side), f1, False, 100)
    assert a.two.slots[1].pos is None  # not yet 1s since the second ticket closed
    a.step(63, q(62, 0.95, side), f1, False, 100)
    assert a.two.slots[1].pos.index == 63  # a real release: ROLL can reuse that same M1
    a.step(80, q(80, 1.4, side), f1, False, 100)
    a.end(80, q(80, 1.4, side))
    r = a.summary()
    assert (r["one_entries"], r["two_entries"], r["one_net"], r["two_net"]) == (1, 3, 1.25, 2.30)
    assert r["overlap_entries"] == r["filled_on_one_full"] == 2
    assert (
        r["overlap_closed"]
        == r["overlap_censored"]
        == r["overlap_rearm_same_m1"]
        == r["one_full_m1"]
        == 1
    )
    assert r["delta_net"] == r["overlap_net"] == 1.05 and r["overlap_end_mark"] == 0.30
    assert r["delta_stress"] == r["overlap_stress"] == 1.15
    assert r["overlap_seconds"] == 19 and r["one_dd"] == 0.45 and r["two_dd"] == 0.60


def test_total_effect_accounts_for_a_displaced_trade_not_just_the_attached_tickets_pnl():
    a = ov.Pair(GOLD, COSTS, 1, 1)
    # One late ticket at this ATR is affordable, two of that risk are not.
    f, f1 = frame(-60, 1), replace(frame(0, 1), atr=1.75)
    a.step(0, q(0, 0), f, True, 100)
    a.step(1, q(60, 0.7), f1, True, 100)  # extra ticket at a WORSE price
    a.step(2, q(61, 1.3, receipt=61.75), f1, False, 100)  # only original takes profit
    a.step(3, q(62, 1.3, receipt=62.25), f1, False, 100)  # next calendar second but not 1s elapsed
    assert a.one.slots[0].pos is None
    a.step(4, q(62, 1.3, receipt=62.75), f1, False, 100)
    assert set(a.one.tags) == {4} and set(a.two.tags) == {
        1
    }  # same release/M1; the surviving ticket still reserves its entry risk
    assert a.two.vetoes["risk"] == 1
    a.step(5, q(65, -2.1), f1, False, 100)
    a.end(5, q(65, -2.1))
    r = a.summary()
    assert r["one_entries"] == r["two_entries"] == 2
    assert r["one_only"] == r["two_only"] == 1
    assert r["one_net"] == -2.40 and r["two_net"] == -1.80
    assert r["overlap_net"] == r["on_one_full_net"] == -2.95 and r["delta_net"] == 0.60
    assert (
        r["one_only_stress"] == -3.65 and r["two_only_stress"] == r["on_one_full_stress"] == -3.05
    )
    assert r["delta_stress"] == 0.60


def test_overlap_can_actually_hurt_and_stops_and_boundary_marks_are_independent():
    a = ov.Pair(GOLD, COSTS, 0, 1)
    f = frame(0, 1)
    a.step(0, q(0, 0), frame(-60, 1), True, 100)
    a.step(1, q(60, 0.9), f, True, 100)
    a.step(2, q(62, -1), f, False, 100)
    assert a.two.slots[0].pos.index == 0 and a.two.slots[1].stats.exits == {"hard_stop": 1}
    a.end(2, q(62, -1))
    r = a.summary()
    assert r["one_closed"] == 0 and r["one_censored"] == r["two_censored"] == 1
    assert r["one_end_mark"] == r["two_end_mark"] == -1.15
    assert r["delta_net"] == r["overlap_net"] == -2.05 and r["delta_stress"] == -2.15


def test_opposite_sides_are_gross_separate_tickets_and_dd_marks_whole_book_at_each_quote():
    a = ov.Pair(GOLD, COSTS, 0, 1)
    f = frame(0, -1, run=1)
    a.step(0, q(0, 0), frame(-60, 1), True, 100)
    a.step(1, q(60, 1), f, True, 100)
    assert [s.pos.side for s in a.two.slots] == [1, -1]
    a.step(2, q(80, 0.2), f, False, 100)
    a.end(2, q(80, 0.2))
    r = a.summary()
    assert (
        r["overlap_entries"] == r["overlap_opposite"] == r["overlap_censored"] == 1
        and r["overlap_closed"] == 0
    )
    assert r["two_censored"] == 2 and r["delta_net"] == r["overlap_net"] == 0
    assert r["delta_marked"] == r["overlap_end_mark"] == 0.65 and r["delta_stress"] == 0.55
    assert (
        r["peak_gross_lots"] == 0.02
        and r["peak_reserved_usd"] == 3.50
        and r["overlap_seconds"] == 20
    )
    assert r["one_dd"] == 0.80 and r["two_dd"] == 0.15  # NOT sum or max of the two tickets' DDs
    # End clears everything time-/segment-local. First new warmed offer isn't blocked by old bars or timers.
    a.step(3, q(1000, 0, segment=2), frame(-60, 1), True, 100)
    assert set(a.two.tags) == set(a.one.tags) == {3} and a.two.double_seconds == 20


def test_third_offer_refused_then_slot_zero_can_be_an_overlapping_fill_common_to_both_books():
    a = ov.Pair(GOLD, COSTS, 1, 1)
    f2 = frame(60, 1)
    a.step(0, q(0, 0), frame(-60, 1), True, 100)
    a.step(1, q(60, 0.7), frame(0, 1), True, 100)
    for i in (120, 121):
        a.step(i, q(i, 0.75), f2, i == 120, 100)
        assert set(a.two.tags) == {0, 1}  # even a third *qualified* entry can't pass cap=2
    a.step(122, q(122, 1.3), f2, False, 100)
    a.step(123, q(123, 1.3), f2, False, 100)
    assert a.two.slots[0].pos.index == a.one.slots[0].pos.index == 123
    assert a.two.tags[123].overlap and not a.two.tags[123].only  # tag by book state, not slot ID
    a.end(123, q(123, 1.3))
    r = a.summary()
    assert r["two_full_m1"] == r["two_only"] == r["filled_on_one_full"] == 1
    assert r["overlap_entries"] == r["overlap_censored"] == 2
    assert r["overlap_stress"] == 0.10 and r["delta_stress"] == 0.35


def test_turn_is_counted_from_each_entry_not_the_oldest_one_no_close_all():
    a = ov.Pair(GOLD, COSTS, 0, 1)
    a.step(0, q(1, 0), frame(-60, 1), False, 100)
    f = frame(0, 1)
    # First execution of the second M1 offer delayed by missing conversion on the roll.
    a.step(1, q(60, 0), f, True, None)
    a.step(2, replace(q(65, 0), ask=100.25), f, False, 80)
    assert a.two.slots[1].pos.entry == 100.25 and a.two.slots[1].pos.unit == 80
    a.step(3, q(120, 0), frame(60, -1, run=1, m5=1), True, None)
    a.step(4, q(180, 0), frame(120, -1, run=2, m5=1), True, None)
    assert a.two.slots[0].stats.exits == {"M1_turn": 1} and a.two.slots[1].pos.index == 2
    # For ticket 2 the 60..120 bar began *before* its own entry; wait for another full opposite bar.
    a.step(5, q(240, 0), frame(180, -1, run=3), True, None)
    assert a.two.slots[1].stats.exits == {"M1_turn": 1} and not a.two.tags
    # No current FX on this exit. Reprice with THIS ticket's entry unit/ask and fee.
    assert a.two.overlaps.net == pytest.approx((100 - 100.25) * 0.01 * 80 - 0.05)
    a.step(6, q(241, 0), frame(180, -1, run=3), False, 100)
    assert [s.pos.side for s in a.two.slots if s.pos] == [-1]


@pytest.mark.parametrize("atr,cap,reason", [(2.0, None, "risk"), (0.30, 0.015, "lots")])
def test_lot_and_stressed_risk_budget_are_per_symbol_not_twice_the_desk_limit(atr, cap, reason):
    a = ov.Pair(GOLD, cash.sim.Costs(5, cap), 0, 1)
    f = replace(frame(-60, 1), atr=atr)
    a.step(0, q(0, 0), f, True, 100)
    f = replace(f, last=T)
    a.step(1, q(60, 0), f, True, 100)
    a.step(2, q(61, 0), f, False, 100)
    a.end(2, q(61, 0))
    r = a.summary()
    assert r["one_entries"] == r["two_entries"] == 1 and r["delta_net"] == r["delta_stress"] == 0
    assert r["overlap_entries"] == r["one_full_m1"] == 0
    assert a.two.vetoes[reason] == 1 and r["peak_reserved_usd"] <= cash.owner.BUDGET


def path(minutes=70):
    # Complete M1 & M5 bid candles into the *real* feed. Reproducible varying closes.
    rng = Random(27)
    move = 0.0
    rows = []
    for m in range(minutes):
        d = 0.02 if m < 30 else rng.choice([0.4, 0.7, 0.03, -0.21, -0.65])
        for t, x in [(0, 0), (10, 0.15), (25, -0.1), (40, 0.01), (59, d)]:
            rows.append(q(m * 60 + t, move + x))
        move += d
    return rows


def test_all_one_slot_levels_match_roll_v1_and_accounting_reconciles_across_freeze_and_gap():
    rows = path()
    last = rows[-1]
    rows.extend(replace(last, ts=last.ts + d, receipt=last.receipt + d) for d in range(10, 330, 10))
    rows.extend(replace(x, ts=x.ts + 6000, receipt=x.receipt + 6000, segment=2) for x in path(45))
    base = {r["policy"]: r for r in cash.replay(rows, GOLD, {}, COSTS, 1)}
    pairs = ov.replay(rows, GOLD, {}, COSTS, 1)
    assert {r["tp_usd"] for r in pairs} == {0, 1, 2}
    for r in pairs:
        b = base[f"ROLL_TP{r['tp_usd']}"]
        for k, old in [
            ("entries", "entries"),
            ("closed", "closed"),
            ("censored", "censored"),
            ("net", "net"),
            ("stress", "stress_marked"),
            ("end_mark", "end_mark"),
            ("dd", "segment_dd"),
            ("gross_loss", "gross_loss"),
        ]:
            assert r["one_" + k] == b[old]
        assert r["one_entries"] - r["one_only"] == r["two_entries"] - r["two_only"]
        assert r["two_entries"] == r["two_closed"] + r["two_censored"]
        assert r["overlap_entries"] == r["overlap_closed"] + r["overlap_censored"] > 0
        assert r["filled_on_one_full"] <= r["two_only"]
        assert r["delta_stress"] == pytest.approx(
            r["two_only_stress"] - r["one_only_stress"], abs=0.020001
        )
        assert 0 < r["overlap_seconds"] <= r["warm_s"] and r["peak_open"] == 2
        assert r["peak_reserved_usd"] <= cash.owner.BUDGET and r["peak_gross_lots"] <= 0.06


def test_owner_cli_has_sanitized_dollars_by_symbol_separate_sums_and_missing_not_zero(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "logs"
    root.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    inp = root / "s1_ticks_XAUUSD_i_20261202.jsonl"
    inp.write_text(
        "".join(
            json.dumps(
                dict(
                    ts=x.ts,
                    received_ts_utc=x.receipt,
                    ts_basis="mt5_chart",
                    bid=x.bid,
                    ask=x.ask,
                    ignore="private-id",
                )
            )
            + "\n"
            for x in path()
        )
    )
    inp.chmod(0o400)
    digest = hashlib.sha256(inp.read_bytes()).hexdigest()
    (root / "s1_ticks_US30_i_20261202.jsonl").write_text(
        json.dumps(dict(ts=T, bid=100, ask=101)) + "\n"
    )
    args = [
        "--day",
        "2026-12-02",
        "--before-utc",
        "17:14:08",
        "--logs-dir",
        str(root),
        "--symbols",
        GOLD.symbol,
        "WTI_i",
        "US30_i",
    ]
    assert ov.main(args) == 0
    msg = capsys.readouterr()
    lines = msg.out.splitlines()
    assert lines[0] == f"BEGIN OVERLAP {ov.PROTOCOL}" and lines[-1] == "END OVERLAP"
    printed = list(csv.DictReader(lines[2:-1], delimiter="|"))
    assert len(printed) == 8
    full = Path(next(s[8:] for s in msg.err.splitlines() if s.startswith("SUMMARY=")))
    with full.open() as f:
        records = list(csv.DictReader(f, delimiter="\t"))
    assert len(records) == 5 and "two_only_stress" in records[0]
    for x in printed:
        if x["symbol"] == GOLD.symbol:
            row = next(
                r for r in records if r["tp_usd"] == x["tp_usd"] and r["symbol"] == x["symbol"]
            )
            assert all(v == row[k] for k, v in x.items())
            agg = next(r for r in printed if r["symbol"] == "SUM(1)" and r["tp_usd"] == x["tp_usd"])
            assert float(agg["delta_stress"]) == float(x["delta_stress"]) and agg["two_dd"] == ""
        elif x["symbol"] in ("WTI_i", "US30_i"):
            assert not x["delta_net"] and x["status"] in ("missing_file", "no_verified_rows")
    assert "private-id" not in msg.out and digest not in msg.out
    assert (inp.stat().st_mode & 0o777) == 0o400 and hashlib.sha256(
        inp.read_bytes()
    ).hexdigest() == digest
    assert digest in (full.parent / "private-inputs.json").read_text()
    cash_args = ["--logs-dir", str(root), "--symbols", "WTI_i"]
    assert ov.main(cash_args + ["--day", "2026-12-02"]) == 2
    assert "SUM(" not in capsys.readouterr().out
    with pytest.raises(SystemExit) as ex:
        ov.main(cash_args + ["--day", "2026-12-07"])
    assert ex.value.code == 2 and "reserved" in capsys.readouterr().err
