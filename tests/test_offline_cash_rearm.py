"""Independent per-trade cash targets and a one-second re-arm. Fictional quotes only."""

import csv
import hashlib
import json
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_cash_rearm as cash  # noqa: E402

DAY = date(2026, 12, 2)
UTC = int(datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp())
CHART = UTC + 7200  # deliberately NOT UTC; never use this clock for the 1s embargo
B = 30 * 60
GOLD = cash.lab.DEFAULT_ALPARI_SPECS["XAUUSD_i"]
COSTS = cash.sim.Costs(5.0)  # 0.05 USD round trip at the base 0.01 lot


def q(t, move=0, side=1, *, receipt=None, segment=1):
    bid, ask = 100 + move, 100.1 + move
    if side == -1:
        bid, ask = 400 - ask, 400 - bid
    return cash.lab.Quote(
        CHART + t, UTC + (t if receipt is None else receipt), round(bid, 6), round(ask, 6), segment
    )


def frame(side=1):
    bars = [cash.owner.Bar(CHART + j * 60, 100, 100.8, 99.4, 100 + side * 0.02) for j in range(30)]
    return cash.owner.History.describe(bars, side)


def arm(target, *, fresh=False, bars=2):
    return cash.Arm(GOLD, COSTS, fresh=fresh, target=target, entry_bars=bars)


@pytest.mark.parametrize("side", [1, -1])
def test_targets_use_executable_net_and_only_rolling_arm_can_reuse_same_evidence(side):
    engines = [arm(1), arm(2), arm(1, fresh=True), arm(0)]
    f = frame(side)

    def step(i, quote, roll=False):
        for e in engines:
            e.step(i, quote, f, roll, 100)

    step(0, q(B, side=side), True)
    step(1, q(B + 1, 1.149, side))  # +0.999 USD AFTER spread + fee: displayed $1, not a hit
    assert all(e.pos is not None for e in engines)
    step(2, q(B + 2, 1.65, side, receipt=B + 2.75))
    one, two, fresh, hold = engines
    assert one.pos is fresh.pos is None and two.pos.index == hold.pos.index == 0
    assert one.stats.paired[0, side].net == 1.50  # pay the observed price, not the threshold
    step(3, q(B + 3, 1.55, side, receipt=B + 2.75))  # another quote, identical receipt instant
    step(4, q(B + 4, 1.55, side, receipt=B + 3.25))  # next wall-clock second, only 0.5s elapsed
    assert one.pos is fresh.pos is None
    step(5, q(B + 4, 1.55, side, receipt=B + 3.75))  # exactly one elapsed second; NO minute roll
    assert one.pos.index == 5 and one.pos.side == side and fresh.pos is None
    assert one.same_m1 == one.reused == 1 and one.min_gap == 1.0
    step(6, q(B + 5, 2.30, side, receipt=B + 5))
    assert two.pos is None and two.stats.paired[0, side].net == 2.15
    assert one.pos.index == 5  # TP2 closed its *own* original position, not TP1's new one
    step(7, q(B + 7, -2.9, side))
    assert one.pos is None and one.stats.closes["losses"] == 1  # the new trade can lose
    assert one.stats.exits == {"cash_target": 1, "hard_stop": 1}
    assert two.pos.index == 7 and two.min_gap == 2  # no fabricated +1s quote
    assert fresh.stats.closes["entries"] == 1


@pytest.mark.parametrize("side", [1, -1])
def test_two_counter_bars_must_follow_this_entry_but_need_not_follow_the_last_exit_to_reenter(side):
    e = arm(1)
    f = frame(side)
    e.step(0, q(B + 10, side=side), f, False, 100)
    opp = replace(f, side=-side, m5=side, run=2, last=CHART + B + 60)
    e.step(1, q(B + 120, -0.2, side), opp, True, 100)
    assert e.pos is not None  # first of these two bars began BEFORE the entry at B+10
    opp = replace(opp, last=opp.last + 60)
    e.step(2, q(B + 180, -0.3, side), opp, True, 100)
    assert e.pos is None and e.stats.exits == {"M1_turn": 1}
    e.step(3, q(B + 181, -0.3, side), opp, False, 100)
    assert e.pos is None  # M1 opposes M5; no forced flip
    opp = replace(opp, last=CHART + B + 240, m5=-side)
    e.step(4, q(B + 300, -0.4, side), opp, True, 100)
    assert e.pos.side == -side and e.stats.closes["reentries"] == 1


def test_rearm_checks_latest_frame_lookback_risk_spread_and_fx_on_every_observed_quote():
    e = arm(1, bars=3)
    f = frame()
    e.step(0, q(B), f, True, 100)
    e.step(1, q(B + 1, 1.5), f, False, 100)
    # Three-bar history can cross the exit, but 3 non-doji, aligned bars & real pricing are mandatory.
    for i, (bad, unit) in enumerate(
        [
            (replace(f, m5=-1), 100),
            (replace(f, side=0), 100),
            (replace(f, run=2), 100),
            (replace(f, alternates=True), 100),
            (f, None),
            (replace(f, atr=70), 100),
        ],
        start=2,
    ):
        e.step(i, q(B + i, 1.5), bad, False, unit)
        assert e.pos is None
    spreadless = q(B + 8, 1.5)
    e.step(8, replace(spreadless, ask=spreadless.bid), f, False, 100)
    assert e.pos is None
    new_frame = replace(f, side=-1, m5=-1)
    e.step(9, q(B + 10, 1.5), new_frame, False, 80)
    assert e.pos.unit == 80 and e.pos.side == -1 and e.min_gap == 9
    e.end(9, q(B + 10, 1.5))
    assert e.stats.closes["closed"] == e.stats.closes["censored"] == 1
    e.step(
        10, q(B + 600), f, True, 100
    )  # new segment after the feed rewarms: no cross-gap "reentry"
    assert e.stats.closes["entries"] == 3 and e.stats.closes["reentries"] == 1


def path(side=1):
    rows = [
        q(minute * 60 + t, minute * 0.02 + d, side)
        for minute in range(30)
        for t, d in [(0, 0), (20, 0.80), (40, -0.60), (59, 0.02)]
    ]
    return rows + [
        q(B + t, 0.6 + d, side)
        for t, d in [
            (0, 0),
            (1, 1.149),
            (2, 1.65),
            (2.5, 1.65),
            (3, 1.65),
            (7, 2.45),
            (8, 2.45),
            (10, 2.95),
        ]
    ]


@pytest.mark.parametrize("side", [1, -1])
def test_quote_feed_builds_only_closed_m1_and_m5_and_reports_six_independent_lifecycles(side):
    rows = path(side)
    rows.extend([q(B + 400, 6, side, segment=2), q(B + 415, 12, side, segment=2)])
    cells = {r["policy"]: r for r in cash.replay(rows, GOLD, {}, COSTS, 2)}
    assert len(cells) == 6
    old, one, two = (cells[n] for n in ("FRESH_TP1", "ROLL_TP1", "ROLL_TP2"))
    assert old["cash_exits"] == old["entries"] == 1 and old["net"] == 1.50
    assert one["cash_exits"] == one["entries"] == 2 and one["same_m1"] == one["reused_m1"] == 1
    assert one["after_tp_same_m1"] == 1 and one["min_tp_gap_s"] == 1
    assert old["after_tp_same_m1"] == 0 and old["min_tp_gap_s"] is None
    assert one["net"] == 2.65 and one["stress_marked"] == 2.45
    assert two["cash_exits"] == two["censored"] == two["reentries"] == 1 and two["net"] == 2.30
    assert two["end_mark"] == 0.35  # gap: marked at +10, not the first quote of the cold segment
    assert cells["ROLL_TP0"]["censored"] == 1 and cells["ROLL_TP0"]["closed"] == 0
    assert one["d_stress_vs_fresh"] == pytest.approx(one["stress_marked"] - old["stress_marked"])
    for r in cells.values():
        assert r["closed"] == r["cash_exits"] + r["turn_exits"] + r["stop_exits"]
        assert r["entries"] == r["closed"] + r["censored"]
        assert r["warm_s"] == 10 and r["warm_quotes"] == r["priced_warm_quotes"] == 8
    # If the last closed M5 is UP, making the *forming* M5 very negative doesn't change it.
    disaligned = path()[: 30 * 4]
    disaligned[-1] = q(B - 1, 0.54)  # M1 from .58 to .54 DOWN, M5 from .50 to .54 UP
    r = cash.replay(disaligned + [q(B, -4), q(B + 1, -8)], GOLD, {}, COSTS, 1)
    assert all(x["entries"] == 0 for x in r)


def write(root, symbol, records):
    p = root / f"s1_ticks_{symbol}_20261202.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in records))
    return p


def record(x):
    return dict(
        ts_basis="mt5_chart",
        received_ts_utc=x.receipt,
        ts=x.ts,
        bid=x.bid,
        ask=x.ask,
        ignored="do-not-export-this-order-id",
    )


def test_pinned_cli_cutoff_missing_data_and_no_raw_prices_in_owner_output(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "logs"
    root.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    inp = write(root, GOLD.symbol, [record(qt) for qt in path()])
    inp.chmod(0o400)
    digest = hashlib.sha256(inp.read_bytes()).hexdigest()
    write(root, "GBPJPY_i", map(record, path()))  # future FX is never backfilled
    write(root, "USDJPY_i", [record(q(B + 20))])
    write(root, "WTI_i", [dict(ts=CHART, bid=100, ask=101)])
    write(root, "NAS100_i", [record(q(10)), record(q(9))])
    write(root, "GER40_i", [record(q(0)) | {"symbol": "X"}])
    (root / "gold_demo_v5_trades.jsonl").symlink_to(tmp_path / "not-there")
    args = [
        "--logs-dir",
        str(root),
        "--day",
        "2026-12-02",
        "--before-utc",
        "00:30:10",
        "--entry-m1",
        "2",
        "--fee-per-lot",
        "5",
        "--symbols",
        GOLD.symbol,
        "GBPJPY_i",
        "WTI_i",
        "NAS100_i",
        "GER40_i",
        "US30_i",
    ]
    assert cash.main(args) == 0
    msg = capsys.readouterr()
    output = Path(
        next(
            line.removeprefix("SUMMARY=")
            for line in msg.err.splitlines()
            if line.startswith("SUMMARY=")
        )
    )
    assert "BEGIN CASH_REARM" in msg.out and "END CASH_REARM" in msg.out
    assert all(bad not in msg.out for bad in (str(root), "do-not-export", '"bid"', digest))
    with output.open() as f:
        cells = list(csv.DictReader(f, delimiter="\t"))
    one = next(r for r in cells if r["policy"] == "ROLL_TP1")
    assert one["net"] == "1.5" and one["censored"] == "1"
    assert one["cash_exits"] == "1" and one["min_gap_s"] == "1.0"  # final +10 tick outside cutoff
    statuses = {r["symbol"]: r["status"] for r in cells}
    assert statuses == {
        GOLD.symbol: "modeled",
        "GBPJPY_i": "no_warm_fx",
        "WTI_i": "no_verified_rows",
        "GER40_i": "conflicting_symbol",
        "NAS100_i": "ambiguous_receipt_order",
        "US30_i": "missing_file",
    }
    assert all(not r["net"] for r in cells if not r["policy"])
    assert (
        inp.stat().st_mode & 0o777 == 0o400
        and hashlib.sha256(inp.read_bytes()).hexdigest() == digest
    )
    assert digest in (output.parent / "private-inputs.json").read_text()
    assert output.parent.stat().st_mode & 0o777 == 0o700 and output.stat().st_mode & 0o777 == 0o600


def test_refuse_mutated_tapes_bad_costs_and_reserved_dates(tmp_path, monkeypatch):
    p = write(tmp_path, GOLD.symbol, [record(q(0))])
    pins = cash.pin_day(tmp_path, DAY, [GOLD.symbol])
    with p.open("a") as f:
        f.write("{}\n")
    with pytest.raises(ValueError, match="changed"):
        cash.read_tape(pins[GOLD.symbol], GOLD.symbol, UTC, UTC + 86400, {})
    p.unlink()
    p.symlink_to(tmp_path / "other")
    with pytest.raises(ValueError, match="regular"):
        cash.pin_day(tmp_path, DAY, [GOLD.symbol])
    monkeypatch.setattr(
        cash, "pin_day", lambda *args: pytest.fail("touched reserved/invalid inputs")
    )
    for day, n, fee, cap in [
        (date(2026, 12, 7), 1, 0, None),
        (DAY, 0, 0, None),
        (DAY, 1, float("nan"), None),
        (DAY, 1, 0, -1),
    ]:
        with pytest.raises(ValueError):
            cash.study(tmp_path, day, None, [GOLD.symbol], cash.sim.Costs(fee, cap), n)


def test_matched_fresh_control_waits_for_whole_lookback_not_a_new_m5_bar():
    e, fresh = arm(1), arm(1, fresh=True)
    f = frame()
    for a in (e, fresh):
        a.step(0, q(B + 10), f, False, 100)
        a.step(1, q(B + 12, 1.5), f, False, 100)
        a.step(2, q(B + 13, 1.5), f, False, 100)
    assert e.pos.index == 2 and e.reused == e.after_tp_same_m1 == 1
    assert fresh.pos is None
    for i in (1, 2, 3):
        fresh.step(2 + i, q(B + 60 * i, 1.5), replace(f, last=CHART + B + 60 * (i - 1)), True, 100)
        assert (fresh.pos is not None) == (i == 3)
    assert fresh.min_tp_gap == 168 and fresh.reused == fresh.same_m1 == 0


def test_no_tp_single_leg_matches_shared_owner_exit_costs_on_regular_fixture():
    tail = [0.02, 0.02, -0.12, -0.12, -0.12, 0.12, 0.12] + [-0.01] * 13
    rows = path()[: 30 * 4]
    px = 0.6
    for i, move in enumerate(tail):
        rows.extend(
            q(B + 60 * i + t, px + weight * move)
            for t, weight in ((0, 0), (20, 0.33), (40, 0.67), (59, 1))
        )
        px += move
    rows.append(q(B + 60 * len(tail), px - 4))
    ref = cash.owner.Run(GOLD, COSTS)
    cash.sim.replay(rows, GOLD, {}, COSTS, owner=ref)
    base = ref.report()["arms"]["ALIGN"]
    a = next(x for x in cash.replay(rows, GOLD, {}, COSTS, 1) if x["policy"] == "FRESH_TP0")
    for k in (
        "entries",
        "reentries",
        "closed",
        "censored",
        "net",
        "gross_loss",
        "end_mark",
        "stress_marked",
        "segment_dd",
    ):
        assert a[k] == base[k]
    assert a["turn_exits"] == base["exits"]["M1_turn"] == 2 and a["cash_exits"] == 0
