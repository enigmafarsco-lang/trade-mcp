"""Fictional matched-worker evidence: booked parent stays fixed, not a short cash-TP surrogate."""

import hashlib
import json
import sys
from dataclasses import replace
from datetime import date, datetime, time, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_held_hedge as h  # noqa: E402

G = h.lab.DEFAULT_ALPARI_SPECS["XAUUSD_i"]
N = h.lab.DEFAULT_ALPARI_SPECS["NAS100_i"]
DAY = date(2026, 12, 2)
UTC = int(datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp())
T = UTC + 7200


def q(sec, move, sign=1):
    bid, ask = 100 + move, 100.1 + move
    if sign < 0:
        bid, ask = 400 - ask, 400 - bid
    return h.lab.Quote(T + sec, UTC + sec, round(bid, 6), round(ask, 6), 1)


@pytest.mark.parametrize("sign", [1, -1])
def test_winner_add_then_opposite_hedge_from_parent_not_from_last_child(sign):
    w = SimpleNamespace(side=sign, lot=0.02)
    b = h.Book("BOTH", w, G, h.Limits(fee=5))
    first = q(0, 0, sign)
    entry = first.fill(sign)

    def step(t, move, d=None, exit_=False):
        px = q(t, move, sign)
        net = 0.02 * (sign * (px.mark(sign) - entry) * 100 - 5)
        b.step(
            px,
            net,
            None if d is None else h.Decision(sign * d, 1),
            h.Units(100, 100),
            t,
            parent_exit=exit_,
        )

    step(0, 0)
    step(60, 0.9, -1)  # positive parent, wrong market confirmation
    step(120, 0.9, 1)
    assert [x.side for x in b.tickets] == [sign]
    step(180, -0.4, -1)
    assert [x.side for x in b.tickets] == [-sign]
    assert b.r.sums["add_net"] == pytest.approx(
        -1.45
    )  # green on entry does NOT promise a green exit
    step(240, -0.9, -1)
    step(300, -1.3, -1)  # third hedge would REVERSE beyond flat
    assert [x.side for x in b.tickets] == [-sign, -sign] and b.r.counts["neutral_veto"] == 1
    step(360, -1.8, -1, True)
    assert not b.tickets and b.r.counts["adds"] == 1 and b.r.counts["hedges"] == 2
    assert b.r.counts["parent_closes"] == 2 and b.r.sums["hedge_net"] == pytest.approx(2.0)
    assert b.real == pytest.approx(0.55) and b.real - b.r.sums[
        "child_stress_cost"
    ] == pytest.approx(0.25)


def test_unrounded_fee_can_change_sign_and_short_stop_fills_at_ask_on_an_up_gap():
    b = h.Book("RED", SimpleNamespace(side=1, lot=0.01), G, h.Limits(fee=5))
    for pnl in (0.0, +0.001):
        b.step(q(60, 0.14), pnl, h.Decision(-1, 0.5), h.Units(100, 100), 60)
    assert not b.tickets
    # Gross parent +$0.04, modeled round-trip fee $0.05 => red.
    b.step(q(120, 0.14), -0.01, h.Decision(-1, 0.5), h.Units(80, 80), 120)
    assert b.tickets[0].entry == 100.14
    b.step(q(121, 2), +1.85, None, h.Units(60, 80), 121)
    assert not b.tickets and b.r.counts["child_stops"] == 1
    assert b.real == pytest.approx(
        (100.14 - 102.1) * 0.01 * 80 - 0.05
    )  # observed exit gap and liability-side FX


@pytest.mark.parametrize(
    "lim,reason", [(h.Limits(extra_risk=0.40), "budget_veto"), (h.Limits(lot_cap=0.02), "lot_veto")]
)
def test_distinct_cash_and_gross_lot_limits_without_hedge_margin_credit(lim, reason):
    b = h.Book("BOTH", SimpleNamespace(side=1, lot=0.02), G, lim)
    b.step(q(60, -0.4), -1, h.Decision(-1, 1), h.Units(100, 100), 60)
    assert not b.tickets and b.r.counts[reason] == 1


def path(minutes=48, sign=1):
    return [
        q(60 * m + t, 0.8 * (m + t / 60), sign) for m in range(minutes) for t in (0, 15, 30, 45, 59)
    ]


def inputs(root, spec=N, sign=1, minutes=48):
    rows = path(minutes, sign)
    lo, hi = 30, len(rows) - 5
    first, last = rows[lo], rows[hi]
    p = root / f"s1_ticks_{spec.symbol}_20261202.jsonl"
    p.write_text(
        "".join(
            json.dumps(
                dict(ts=x.ts, received_ts_utc=x.receipt, ts_basis="mt5_chart", bid=x.bid, ask=x.ask)
            )
            + "\n"
            for x in rows
        )
    )
    lot = 0.02 if spec == G else 0.2
    w = dict(
        symbol=spec.symbol,
        paper_only=True,
        engine="M5_EMA_PULLBACK_PRO",
        recorded_utc=datetime.fromtimestamp(last.receipt, timezone.utc).isoformat(),
        side="buy" if sign == 1 else "sell",
        opened_at=first.ts,
        closed_at=last.ts,
        avg_entry=first.fill(sign),
        exit_price=last.mark(sign),
        total_volume=lot,
        legs_count=1,
        net_pnl_usd=round(
            sign * (last.mark(sign) - first.fill(sign)) * spec.contract_size * lot, 2
        ),
        exit_reason="hard_sl",
        private_note="do-not-print-this",
    )
    j = root / h.lab.JOURNALS[0 if spec == G else 1]
    j.write_text(json.dumps(w) + "\n")
    return rows, w, p, j


@pytest.mark.parametrize("side", [1, -1])
def test_anchored_long_hold_not_closed_at_one_or_two_dollars_and_more_than_ten_open(side, tmp_path):
    rows, w, _, _ = inputs(tmp_path, sign=side)
    report, _ = h.study(tmp_path, DAY, None, [N.symbol], h.Limits(), "M1_M5")
    r = {x["arm"]: x for x in report["totals"]}
    base = r["BASE"]
    a = r["BOTH"]
    assert r["GREEN"] == dict(a, arm="GREEN") and r["RED"] == dict(base, arm="RED")
    assert a["parents"] == a["parents_ge30m"] == 1 and len(report["held_ge30m"]) == 4
    assert a["base_net"] == w["net_pnl_usd"] > 2 and base["delta_net"] == 0
    # First/last quote of the parent are never an extra fill; one per confirmed M1 decision.
    assert a["adds"] == 40 and a["fills_ge30m"] == 11 and a["peak_tickets"] == 41
    assert a["hedges"] == 0 and a["peak_extra_reserved"] <= 5.60
    want = sum(0.01 * (side * (rows[-5].mark(side) - rows[5 * m].fill(side))) for m in range(7, 47))
    assert a["delta_net"] == round(want, 2) and a["delta_stress"] == round(
        want - 0.1 * 0.01 * 40, 2
    )
    assert a["joint_net"] == pytest.approx(a["base_net"] + a["delta_net"], abs=0.011)
    # The forming M1 can move sharply, but a decision is still from CLOSED M1/M5.
    ix = 35
    seg, events = h.market(rows)
    changed = list(rows[: ix + 1])
    changed[ix] = q(420, -45, side)
    assert h.market(changed)[1][ix] == events[ix] and events[ix].side == side
    assert list(i for i in events if 30 < i < 40) == [35]


def test_cold_or_missing_path_is_not_a_zero_profit_hedge(tmp_path):
    rows, w, p, j = inputs(tmp_path)

    def outcome(w):
        j.write_text(json.dumps(w) + "\n")
        r, _ = h.study(tmp_path, DAY, None, [N.symbol], h.Limits(), "M1_M5")
        c = r["coverage"][0]
        assert c["journal_parents"] == 1 and c["evaluable"] == 0 and not r["totals"]
        return c

    assert "USD baseline mismatch" in outcome(w | {"net_pnl_usd": -99})["excluded"]
    assert "partial/multileg/unknown path" in outcome(w | {"legs_count": 3})["excluded"]
    assert (
        "administrative_or_rejected"
        in outcome(w | {"exit_reason": "broker_open_rejected"})["excluded"]
    )
    assert h.lab.ENDPOINT_FAILURE in outcome(w | {"opened_at": w["opened_at"] + 0.09})["excluded"]
    first = rows[0]
    end = rows[12]
    lot = w["total_volume"]
    cold = w | dict(
        opened_at=first.ts,
        avg_entry=first.ask,
        closed_at=end.ts,
        exit_price=end.bid,
        net_pnl_usd=round((end.bid - first.ask) * lot, 2),
        recorded_utc=datetime.fromtimestamp(end.receipt, timezone.utc).isoformat(),
    )
    assert "missing_closed_history" in outcome(cold)["excluded"]
    j.write_text(json.dumps(w) + "\n" + json.dumps(w | {"engine": "ZSCORE_MR_24H"}) + "\n")
    r, _ = h.study(tmp_path, DAY, None, [N.symbol], h.Limits(), "M1_M5")
    assert r["coverage"][0]["excluded"] == {"nested_or_tied_entry": 2}
    # Opening quote after the cutoff doesn't become a phantom match.
    r, _ = h.study(tmp_path, DAY, time(0, 4), [N.symbol], h.Limits())
    assert not r["totals"]
    p.unlink()
    r, _ = h.study(tmp_path, DAY, None, [N.symbol], h.Limits(), "M1_M5")
    assert r["coverage"][0]["status"] == "missing_file"


def test_crossing_freeze_and_missing_asof_fx_refused_not_hidden():
    rows = path()
    w = SimpleNamespace(side=1, lot=0.02, pnl=2)
    i = 50
    frozen = [*rows[:i]] + [
        replace(rows[i - 1], ts=rows[i - 1].ts + 10 * k, receipt=rows[i - 1].receipt + 10 * k)
        for k in range(1, 32)
    ]
    tape = SimpleNamespace(rows=frozen)
    seg, events = h.market(frozen)
    assert (
        h.replay(w, tape, N, {}, h.Limits(), (30, len(frozen) - 1, 1), seg, events)
        == "freeze_or_discontinuity"
    )
    spec = h.lab.DEFAULT_ALPARI_SPECS["GBPJPY_i"]
    seg, events = h.market(rows)
    assert (
        h.replay(w, SimpleNamespace(rows=rows), spec, {}, h.Limits(), (30, 60, 100), seg, events)
        == "missing_mark_fx"
    )


def test_cli_private_readonly_distinct_venues_no_new_worker_and_no_future_holdout(
    tmp_path, monkeypatch, capsys
):
    root = tmp_path / "logs"
    root.mkdir()
    _, w, p, j = inputs(root)
    inputs(root, G)
    j.chmod(0o400)
    digest = hashlib.sha256(j.read_bytes()).hexdigest()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    args = ["--logs-dir", str(root), "--day", "2026-12-02", "--before-utc", "17:14:08"]
    assert h.main([*args, "--symbols", N.symbol, G.symbol, "WTI_i"]) == 0
    msg = capsys.readouterr()
    out = Path(next(line[8:] for line in msg.err.splitlines() if line.startswith("SUMMARY=")))
    assert (
        "BEGIN HELD_HEDGE" in msg.out
        and "END HELD_HEDGE" in msg.out
        and "do-not-print-this" not in msg.out
        and digest not in msg.out
    )
    assert out.stat().st_mode & 0o777 == 0o600 and out.parent.stat().st_mode & 0o777 == 0o700
    report = json.loads(out.read_text())
    assert {x["venue"] for x in report["totals"]} == {"GOLD_SHADOW", "PAPER"} and len(
        report["totals"]
    ) == 8
    assert (
        digest in (out.parent / "private-inputs.json").read_text()
        and hashlib.sha256(j.read_bytes()).hexdigest() == digest
    )
    assert j.stat().st_mode & 0o777 == 0o400
    assert h.main([*args, "--symbols", "WTI_i"]) == 2 and "TOTAL " not in capsys.readouterr().out
    j.unlink()
    j.symlink_to(tmp_path / "refuse")
    with pytest.raises(ValueError, match="regular journal"):
        h.study(root, DAY, None, [N.symbol], h.Limits())
    with pytest.raises(ValueError, match="reserved"):
        h.study(root, date(2026, 12, 10), None, [N.symbol], h.Limits())


def test_stable_journal_reader_does_not_accept_racing_replacement(tmp_path):
    _, _, _, j = inputs(tmp_path)
    st = j.stat()
    with j.open("a") as f:
        f.write("{}\n")
    with pytest.raises(ValueError, match="changed"):
        h.journal(j, st, UTC, UTC + 86400, {})


def test_observed_sibling_clock_does_not_require_m1_alignment_or_sibling_future_profit(tmp_path):
    rows, w, _, j = inputs(tmp_path)

    def rec(a, b, side, engine):
        x, y = rows[a], rows[b]
        sx = 1 if side == "buy" else -1
        return w | dict(
            engine=engine,
            side=side,
            opened_at=x.ts,
            closed_at=y.ts,
            avg_entry=x.fill(sx),
            exit_price=y.mark(sx),
            net_pnl_usd=round(0.2 * sx * (y.mark(sx) - x.fill(sx)), 2),
            recorded_utc=datetime.fromtimestamp(y.receipt, timezone.utc).isoformat(),
        )

    root = rec(30, 235, "sell", w["engine"])
    a = rec(56, 58, "sell", "ZSCORE_MR_24H")
    b = rec(83, 90, "sell", "VSNAP6_24H")
    later = rec(236, 239, "buy", w["engine"])

    def run(*records):
        j.write_text("".join(json.dumps(row) + "\n" for row in records))
        report, _ = h.study(tmp_path, DAY, None, [N.symbol], h.Limits())
        return report, {x["arm"]: x for x in report["totals"]}

    report, x = run(root, a, b, later)
    both = x["BOTH"]
    assert report["offers"] == "JOURNAL_OPEN"
    assert report["coverage"][0]["excluded"] == {"nested_or_tied_entry": 2}
    assert (
        both["parents"] == 2
        and both["parents_ge30m"] == 1
        and both["hedges"] == 2
        and both["adds"] == 0
    )
    assert both["offers_red"] == both["source_disagrees"] == both["child_wins"] == 2
    assert (
        both["delta_net"] > 0 > both["source_side_same_turnover_net"]
        and x["BASE"]["base_net"] == both["base_net"]
    )
    assert x["RED"] == dict(both, arm="RED") and x["GREEN"]["hedges"] == 0
    assert both["delta_vs_source_same_turnover"] == pytest.approx(
        both["delta_net"] - both["source_side_same_turnover_net"], abs=0.011
    )
    _, y = run(root, b | {"net_pnl_usd": 999}, a | {"net_pnl_usd": -999}, later)
    assert x == y  # arrival order / later profit is not the strategy
    # Without either journaled sibling, later opposite trade is a fresh root; NEVER an inside hedge.
    _, z = run(later, root)
    assert z["BOTH"]["parents"] == 2 and z["BOTH"]["hedges"] == z["BOTH"]["adds"] == 0
    report, z = run(root, a | {"avg_entry": 12})
    assert not z and report["coverage"][0]["excluded"]["unmatched_sibling_open"] == 1
    report, z = run(root, a, a | {"engine": "VSNAP6_24H"})
    assert not z and report["coverage"][0]["excluded"]["tied_sibling_opens"] == 1


def test_conversion_at_decision_not_entry_or_exit_can_flip_the_policy_before_cent_rounding():
    # GBPJPY parent: +0.015 JPY price gain per unit at the signal. Moving USDJPY by
    # just 0.2% takes executable USD P&L through a fixed fee, without changing the bar.
    rows = [q(0, 0), q(1, 0.115), q(2, 0.2)]
    spec = h.lab.DEFAULT_ALPARI_SPECS["GBPJPY_i"]
    w = SimpleNamespace(side=1, lot=0.01, pnl=0.67)
    lim = h.Limits(fee=9.985)

    def run(mid):
        rates = h.FxTape(SimpleNamespace(rows=[q(0, 50), q(1, mid), q(2, 50)]))
        return h.replay(
            w,
            SimpleNamespace(rows=rows),
            spec,
            {"USDJPY_i": rates},
            lim,
            (0, 2, 100000 / 150),
            [1, 1, 1],
            {1: h.Decision(1, 0.2, True)},
        )["BOTH"].row()

    red = run(50.3)
    green = run(50.0)
    assert red["offers_red"] == red["hedges"] == green["offers_green"] == green["adds"] == 1
    assert red["adds"] == green["hedges"] == 0
    assert red["hedge_net"] == round((-0.185 * 100000 / 150 - 9.985) * 0.01, 2)
    assert red["base_net"] == green["base_net"] == round((0.1 * 100000 / 150.1 - 9.985) * 0.01, 2)


def test_eur_profit_uses_both_executable_conversion_sides_and_never_frozen_or_future_fx():
    js = h.FxTape(SimpleNamespace(rows=[q(10, 50)]))
    es = h.FxTape(SimpleNamespace(rows=[q(10, 65)]))
    fx = {"USDJPY_i": js, "EURJPY_i": es}
    spec = h.lab.DEFAULT_ALPARI_SPECS["GER40_i"]
    u = h.asof_units(spec, q(40, 0), fx)
    assert u.dollars(1) == pytest.approx(165 / 150.1) and u.dollars(-1) == pytest.approx(
        -165.1 / 150.0
    )
    assert h.asof_units(spec, q(41, 0), fx) is None and h.asof_units(spec, q(9, 0), fx) is None
    flat = h.FxTape(SimpleNamespace(rows=[q(i, 50) for i in range(0, 301, 10)] + [q(305, 50.1)]))
    assert (
        flat.bid_at(UTC + 299) == 150
        and flat.bid_at(UTC + 301) is None
        and flat.bid_at(UTC + 305) == 150.1
    )
