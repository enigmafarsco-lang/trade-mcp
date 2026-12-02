"""Invented prices/dates only. These tests establish mechanics, never a trading result."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import offline_m1_basket_audit as lab

DAY = date(2021, 2, 3)
UTC0 = datetime(2021, 2, 3, tzinfo=timezone.utc).timestamp()
T = UTC0 + 7200  # deliberate two-hour chart-label offset
SPEC = lab.DEFAULT_ALPARI_SPECS[lab.GOLD]
MINUTES = [
    (98, 98.4),
    (98.4, 98.8),
    (98.8, 99.2),
    (99.2, 99.6),
    (99.6, 100),
    (100, 100.6),
    (100.6, 101),
    (101.05, 102),
    (102, 101.7),
    (101.7, 101.3),
    (101.2, 100.9),
    (100.8, 99.5),
    (99.4, 99.4),
]


def market(*, side=1, minutes=MINUTES):
    out = []
    for m, (o, c) in enumerate(minutes):
        for sec in range(0, 60, 10):
            t = m * 60 + sec
            b = round(o + (c - o) * sec / 50, 3)
            a = round(b + 0.10, 3)
            if side < 0:
                b, a = round(200 - a, 3), round(200 - b, 3)
            out.append(lab.Quote(T + t, UTC0 + t + 0.25, b, a, 1))
    return out


def pair(rows, side=1, start=300, end=720, **changes):
    idx = {r.ts: i for i, r in enumerate(rows)}
    entry = rows[idx[T + start]].fill(side)
    endq = rows[idx[T + end]]
    w = lab.Wave(
        lab.GOLD,
        "M5_EMA_PULLBACK_PRO",
        side,
        T + start,
        T + end,
        endq.receipt,
        entry,
        endq.mark(side),
        0.01,
        round(side * (endq.mark(side) - entry), 2),
        True,
    )
    return replace(w, **changes), SimpleNamespace(index=idx, rows=rows)


def calc(rows=None, side=1, start=300, end=720, limits=lab.DEFAULT_LIMITS, siblings=(), **kw):
    w, t = pair(market(side=side) if rows is None else rows, side, start, end, **kw)
    return lab.evaluate(w, t, SPEC, {}, limits, siblings)


@pytest.mark.parametrize("s", [1, -1])
def test_two_full_bodies_correct_side_and_exit_prices_with_spread(s):
    d = calc(side=s)
    a = d["outcomes"]
    assert d["m1_at_entry"] == "aligned" and d["m5_body_at_entry"] == s
    assert a["ALIGN2"] == a["BASE"] == a["VETO2"]
    assert a["BASE"].pnl == pytest.approx(-0.70)
    assert d["peak_l1_usd"] == pytest.approx(1.9)
    assert a["EXIT2"].when == UTC0 + 600.25 and a["EXIT2"].pnl == pytest.approx(1.10)
    assert a["EXIT3"].when == UTC0 + 660.25 and a["EXIT3"].pnl == pytest.approx(0.70)
    for k in (1, 2):
        add = a[f"ADD{k}"]
        guard = a[f"GUARD{k}"]
        assert d["add_utc"][str(k)] == lab.utc(UTC0 + 420.25)  # not once for every tick in green
        assert add.added == 0.01 * k and add.when == guard.when == a["EXIT2"].when
        assert add.pnl - guard.pnl == pytest.approx(0.05 * k)  # each L2 paid its own spread
        assert add.stress_cost == pytest.approx(0.1 * (1 + k))


def test_no_forced_flip_and_mean_reverter_identified():
    d = calc(rows=market(), side=-1, engine="ZSCORE_MR_24H")
    a = d["outcomes"]
    assert d["m1_at_entry"] == "opposed" and d["m5_body_at_entry"] == 1
    assert a["ALIGN2"].reason == a["VETO2"].reason == "skip_entry" and a["VETO2"].pnl == 0
    assert d["side"] == "SELL" and a["BASE"].pnl > 0  # a veto can sacrifice a winner


def test_partial_entry_minute_doji_original_exit_priority_and_unknown_history():
    assert calc(start=320)["add_utc"]["1"] == lab.utc(UTC0 + 480.25)  # not the entry minute
    assert calc(end=420)["outcomes"]["ADD1"].added == 0  # native closes at add quote
    assert calc(end=600)["outcomes"]["EXIT2"].reason == "native"
    r = market(minutes=[*MINUTES[:8], (102, 102), *MINUTES[9:]])
    assert calc(rows=r)["outcomes"]["EXIT2"].when == UTC0 + 660.25  # doji breaks the streak
    d = calc(rows=[q for q in market() if q.ts >= T + 300])
    a = d["outcomes"]
    assert (
        d["m1_at_entry"] == "unknown"
        and a["ALIGN2"].reason == "skip_entry"
        and a["VETO2"] == a["BASE"]
    )
    short = calc(start=320, end=350)["outcomes"]
    assert all(short[k] == short["BASE"] for k in ("EXIT2", "EXIT3"))


def test_green_must_precede_reversal_not_appear_on_fill_quote_after_it():
    r = market(minutes=[*MINUTES[:5], (100, 99.7), (99.7, 99.4), (101, 101), *MINUTES[8:]])
    d = calc(rows=r, end=430)
    assert d["peak_l1_usd"] > 0 and d["outcomes"]["EXIT2"] == d["outcomes"]["BASE"]


def test_floor_is_extra_not_hindsight_stop_or_guaranteed_fill():
    r = market()
    idx = 43
    r[idx] = replace(r[idx], bid=97, ask=97.10)
    a = calc(rows=r)["outcomes"]
    assert a["ADD2"].reason == "extra_floor" and a["ADD2"].when == UTC0 + 430.25
    assert a["GUARD2"].pnl == pytest.approx(-3.10) and a["ADD2"].pnl == pytest.approx(-11.4)
    assert a["ADD2"].pnl < -lab.Limits().risk_usd
    assert a["ADD2"].worst_mark == pytest.approx(-11.4)


def test_constraints_and_second_size_have_paired_controls():
    a = calc(limits=lab.Limits(risk_usd=1.4))["outcomes"]
    assert a["ADD1"].added == 0.01 and not a["ADD1"].blocked
    assert a["ADD2"].blocked and a["ADD2"].added == 0 and a["ADD2"] == a["GUARD2"]
    a = calc(limits=lab.Limits(max_total_lot=0.02))["outcomes"]
    assert a["ADD2"].blocked and a["ADD1"].added == 0.01
    a = calc(limits=lab.Limits(fee_per_lot=2))["outcomes"]
    assert a["BASE"].pnl == pytest.approx(-0.72)
    assert a["ADD2"].pnl == pytest.approx(1.20 - 0.06)  # three hundredths of a round-trip lot


def test_no_future_price_or_sibling_used_at_signal():
    a = calc()
    b = calc(end=610, siblings=((T + 480, T + 550),))
    assert (
        a["outcomes"]["EXIT2"] == b["outcomes"]["EXIT2"]
        and a["outcomes"]["ADD2"] == b["outcomes"]["ADD2"]
    )
    assert not b["sibling_open_at_signal"]
    c = calc(siblings=((T + 400, T + 450),))
    assert c["sibling_open_at_signal"] and c["outcomes"]["ADD1"].added == 0


def test_parity_and_partial_guards():
    assert calc(entry=99.99) == "fill price mismatch"
    assert calc(pnl=-10) == "USD baseline mismatch"
    assert calc(simple=False) == "partial/multileg/unknown path"
    assert calc(lot=0.012) == "off-step L1 volume"
    assert calc(recorded=UTC0 + 780) == "close receipt mismatch"


def test_jpy_cross_never_divide_by_cross_itself_or_take_a_future_rate():
    spec = lab.DEFAULT_ALPARI_SPECS["GBPJPY_i"]
    q = lab.Quote(T, UTC0 + 10, 209.3, 209.31, 1)
    assert lab.usd_unit(spec, q, {}) is None
    rates = lab.Rates(
        SimpleNamespace(
            rows=[replace(q, receipt=UTC0, bid=160), replace(q, receipt=UTC0 + 11, bid=170)]
        )
    )
    fx = {"USDJPY_i": rates}
    assert (
        lab.usd_unit(spec, q, fx) == 625
        and lab.usd_unit(spec, replace(q, receipt=UTC0 + 100), fx) is None
    )
    assert lab.usd_unit(replace(spec, usd_per_unit_override=626), q, {}) == 626
    # Document the conditional production FALLBACK finding, not an assertion about a real fill.
    assert spec.usd_per_price_unit(q.bid) == pytest.approx(100000 / 209.3)


def jsonl(path, rows):
    path.write_text("".join(json.dumps(x) + "\n" for x in rows))


def capture(logs, *, rows=None):
    r = market() if rows is None else rows
    quotes = [
        {
            "ts": q.ts,
            "received_ts_utc": q.receipt,
            "ts_basis": "mt5_chart",
            "bid": q.bid,
            "ask": q.ask,
        }
        for q in r
    ]
    tape = logs / "s1_ticks_XAUUSD_i_20210203.jsonl"
    jsonl(tape, quotes)
    w, _ = pair(r)
    record = dict(
        symbol=w.symbol,
        engine=w.engine,
        side="buy",
        opened_at=w.opened,
        closed_at=w.closed,
        recorded_utc=lab.utc(w.recorded),
        avg_entry=w.entry,
        exit_price=w.exit,
        total_volume=w.lot,
        net_pnl_usd=w.pnl,
        legs_count=1,
        exit_reason="native",
        stop_final=199.99,
        unused_private_field="MUST-NOT-PRINT",
    )
    journal = logs / lab.JOURNALS[0]
    jsonl(journal, [record, record])
    return quotes, record, tape, journal


def test_cli_reads_frozen_prefix_no_accounts_writes_or_utc_chart_mixup(tmp_path, capsys):
    _, _, path, j = capture(tmp_path)
    j.write_bytes(j.read_bytes() + b'{"in_progress"')
    inputs = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    argv = [
        "--day",
        DAY.isoformat(),
        "--logs-dir",
        str(tmp_path),
        "--symbols",
        lab.GOLD,
        "WTI_i",
        "--details",
    ]
    assert lab.main(argv) == 0
    raw = capsys.readouterr().out
    out = json.loads(raw)
    assert "MUST-NOT-PRINT" not in raw
    assert out["matched_n"] == out["journal_n"] == 1 and out["orders_submitted"] == 0
    assert (
        out["venues"]["PAPER"]["arms"] == {}
        and out["venues"]["GOLD_SHADOW"]["arms"]["BASE"]["net"] == -0.7
    )
    assert (
        out["missing_journals"] == [lab.JOURNALS[1]]
        and out["symbols"]["WTI_i"]["tape_bytes"] is None
    )
    assert out["files"][j.name]["duplicate_key"] == out["files"][j.name]["partial_tail"] == 1
    assert (
        len(out["files"][path.name]["sha256"]) == 64 and out["waves"][0]["m1_at_entry"] == "aligned"
    )
    assert lab.main([*argv, "--before-utc", "00:12:00"]) == 2
    assert json.loads(capsys.readouterr().out)["matched_n"] == 0
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == inputs


@pytest.mark.parametrize(
    "bad,reason",
    [
        ("gap", "gap/bad clock inside trade"),
        ("missing", "missing/ambiguous exact fill tick"),
        ("repeated", "missing/ambiguous exact fill tick"),
        ("no-clock", "missing/ambiguous exact fill tick"),
    ],
)
def test_bad_tape_never_turns_missing_data_into_trades(tmp_path, bad, reason):
    qs, _, path, _ = capture(tmp_path)
    if bad == "gap":
        del qs[37:42]
    elif bad == "repeated":
        qs.insert(30, {**qs[30], "bid": 99})
    elif bad == "no-clock":
        for q in qs:
            del q["received_ts_utc"]
    else:
        del qs[30]
    jsonl(path, qs)
    out = lab.study(tmp_path, DAY, UTC0 + 86400, [lab.GOLD])
    assert out["matched_n"] == 0
    assert out["symbols"][lab.GOLD]["excluded"] == {reason: 1}


def test_sanitized_specs_and_partial_p50_cannot_be_mistaken_for_single(tmp_path):
    _, row, _, ledger = capture(tmp_path)
    path = tmp_path / "cal.json"
    path.write_text(json.dumps({lab.GOLD: {"usd_per_unit": 99.99, "volume_step": 0.01}}))
    out = lab.study(tmp_path, DAY, UTC0 + 86400, [lab.GOLD], specs_path=path)
    assert out["matched_n"] == 1 and out["calibration_sha256"]
    jsonl(ledger, [{**row, "exit_reason": "p50+trail_sl"}])
    out = lab.study(tmp_path, DAY, UTC0 + 86400, [lab.GOLD])
    assert not out["matched_n"]
    path.write_text('{"XAUUSD_i":{"password":"not-a-calibration"}}')
    with pytest.raises(ValueError, match="calibration"):
        lab.load_specs(path)


def test_actual_engine_wave_format_reprices_on_synthetic_capture(tmp_path):
    from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine, build_m5_pullback_config

    rows = market()
    q0, q1 = rows[30], rows[72]
    e = M5CandleTrendEngine(cfg=build_m5_pullback_config())
    ev = e._open_position(
        ts=q0.ts, bid=q0.bid, ask=q0.ask, side="buy", sl_dist=5.6, trigger="synthetic"
    )
    assert ev["leg_lot"] == 0.01
    wave = e.close_open(q1.ts, q1.bid, q1.ask, "synthetic_native_exit")[0]["wave"]
    _, _, _, p = capture(tmp_path)
    jsonl(p, [dict(wave, recorded_utc=lab.utc(q1.receipt))])
    out = lab.study(tmp_path, DAY, UTC0 + 86400, [lab.GOLD], details=True)
    assert out["matched_n"] == 1 and out["waves"][0]["baseline_error_usd"] == 0


def test_optional_m5_on_add_changes_only_add_qualification():
    # Downward previous M5, but two full rising and profitable M1s since entry.
    prefix = [(105 - i, 104 - i) for i in range(5)]
    r = market(minutes=[*prefix, *MINUTES[5:]])
    plain = calc(rows=r, end=440)
    strict = calc(rows=r, end=440, limits=lab.Limits(add_require_m5=True))
    assert plain["outcomes"]["ADD1"].added == 0.01 and strict["outcomes"]["ADD1"].added == 0
    assert plain["outcomes"]["EXIT2"] == strict["outcomes"]["EXIT2"]


def test_normalized_paper_and_gold_shadow_remain_separate(tmp_path):
    quotes, row, _, _ = capture(tmp_path)
    path = tmp_path / "s1_ticks_WTI_i_20210203.jsonl"
    jsonl(path, quotes)
    # Same price path but WTI = 1,000 USD/price unit per 1 lot, NOT Gold's 100.
    jsonl(
        tmp_path / lab.JOURNALS[1],
        [{**row, "symbol": "WTI_i", "engine": "ZSCORE_MR_24H", "net_pnl_usd": -7}],
    )
    out = lab.study(tmp_path, DAY, UTC0 + 86400, ["WTI_i", lab.GOLD])
    assert out["matched_n"] == 2
    assert out["venues"]["PAPER"]["arms"]["BASE"]["net"] == -7
    assert out["venues"]["GOLD_SHADOW"]["arms"]["BASE"]["net"] == -0.7
    assert out["venues"]["PAPER"]["by_engine"]["ZSCORE_MR_24H"]["ADD1"]["risk_veto"] == 1


def test_diagnose_clock_pair_and_green_to_red_share_real_receipt_cutoff(tmp_path, capsys):
    _, _, path, journal = capture(tmp_path)
    end = UTC0 + 721
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    plain = lab.study(tmp_path, DAY, end, [lab.GOLD])
    diag = lab.study(tmp_path, DAY, end, [lab.GOLD], diagnose=True)
    assert plain["venues"] == diag["venues"] and diag["matched_n"] == 1  # no changed arm or cohort
    d = diag["symbols"][lab.GOLD]["diagnosis"]
    c = d["clock"]
    assert c["verified_window_rows"] == 73 and c["outside_window_file_rows"] == 5
    assert c["last"] == dict(
        mt5_chart="2021-02-03T02:12:00.000",
        received_utc=lab.utc(UTC0 + 720.25),
        chart_minus_receipt_s=7199.75,
    )
    assert c["chart_minus_receipt_range_s"] == [7199.75, 7199.75] and d["endpoint_failures"] == {}
    assert d["green_to_red"] == [
        dict(
            engine="M5_EMA_PULLBACK_PRO",
            side="BUY",
            peak=1.9,
            peak_utc=lab.utc(UTC0 + 470.25),
            native_utc=lab.utc(UTC0 + 720.25),
            reason="native",
            journal=-0.70,
            base=-0.70,
            exit2=1.10,
            exit3=0.70,
        )
    ]
    assert d["native_followups"]["counts"] == {"no_later_closed_wave": 1}
    args = [
        "--logs-dir",
        str(tmp_path),
        "--day",
        DAY.isoformat(),
        "--symbols",
        lab.GOLD,
        "--diagnose",
    ]
    assert lab.main(args) == 0
    text = capsys.readouterr().out
    assert all(k in text for k in ("ORDERS=0", "CLOCK", "GREEN→RED", "NEXT", "native"))
    assert (
        "MUST-NOT-PRINT" not in text
        and {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    )
    assert diag["files"][path.name]["sha256"] == plain["files"][path.name]["sha256"]
    assert diag["files"][journal.name]["duplicate_key"] == 1


@pytest.mark.parametrize(
    "failure,pair_reason",
    [
        ("legacy", "open=no_clock_fields/close=no_clock_fields"),
        ("mixed", "open=unverified_clock/close=outside_utc_window"),
        ("bad", "open=unique/close=bad_quote_or_clock"),
        ("missing", "open=absent/close=unique"),
        ("reused", "open=unique/close=ambiguous"),
        ("both", "open=no_clock_fields+outside_utc_window/close=absent"),
        ("reversed", "both_unique_but_reversed"),
    ],
)
def test_diagnosis_splits_rejected_exact_labels_never_promotes_them(tmp_path, failure, pair_reason):
    qs, _, path, _ = capture(tmp_path)
    end = UTC0 + 800
    if failure == "legacy":
        for q in qs:
            del q["ts_basis"], q["received_ts_utc"]
    elif failure == "mixed":
        del qs[30]["ts_basis"]
        qs[72]["received_ts_utc"] = end  # exclusive
    elif failure == "bad":
        qs[72]["ask"] = None
    elif failure == "missing":
        del qs[30]
    elif failure == "both":
        del qs[72]
        qs.append({**qs[30], "received_ts_utc": end})
        del qs[30]["ts_basis"], qs[30]["received_ts_utc"]
    elif failure == "reversed":
        qs[30], qs[72] = qs[72], qs[30]
    else:
        qs.insert(72, {**qs[72], "ask": qs[72]["ask"] + 0.10})
    jsonl(path, qs)
    out = lab.study(tmp_path, DAY, end, [lab.GOLD], diagnose=True)
    row = out["symbols"][lab.GOLD]
    assert (
        row["matched_n"] == 0 and row["excluded"] == {lab.ENDPOINT_FAILURE: 1} and row["arms"] == {}
    )
    assert row["diagnosis"]["endpoint_failures"] == {pair_reason: 1}
    if failure == "legacy":
        clock = row["diagnosis"]["clock"]
        assert clock["last"] is None and clock["both_clock_fields_absent_file_rows"] == len(qs)


def test_native_followups_use_all_asof_journal_closes_not_just_repriced_waves(tmp_path):
    _, row, _, j = capture(tmp_path)

    def wave(engine, t0, t1, **changes):
        return {
            **row,
            "engine": engine,
            "opened_at": T + t0,
            "closed_at": T + t1,
            "recorded_utc": lab.utc(UTC0 + t1 + 0.25),
            **changes,
        }

    a = wave("M5", 10, 50, side="sell")
    b = wave("FAST", 70, 100, legs_count=3, net_pnl_usd=1.0)
    c = wave("CALM", 90, 120)
    d = wave("CALM", 130, 160, net_pnl_usd=-2.0)
    # The next basket is actually open at 185, but still isn't a CLOSE known at this cutoff.
    later = wave("FUTURE", 170, 200)
    jsonl(j, [b, a, b, d, c, later])  # out of file order and duplicated
    jsonl(tmp_path / lab.JOURNALS[1], [{**a, "engine": "OTHER_SYMBOL", "symbol": "WTI_i"}])
    out = lab.study(tmp_path, DAY, UTC0 + 200.25, [lab.GOLD, "WTI_i"], diagnose=True, details=True)
    row = out["symbols"][lab.GOLD]
    f = row["diagnosis"]["native_followups"]
    assert (
        row["journal_n"] == 4
        and row["matched_n"] == 0
        and out["files"][j.name]["duplicate_key"] == 1
    )
    assert f["counts"] == {
        "other_engine": 1,
        "already_open_at_exit": 1,
        "same_engine": 1,
        "no_later_closed_wave": 1,
    }
    assert sum(f["counts"].values()) == len(f["rows"]) == row["journal_n"]
    assert out["diagnosis_totals"]["GOLD_SHADOW"]["next_counts"] == f["counts"]
    assert out["diagnosis_totals"]["PAPER"]["next_counts"] == {"no_later_closed_wave": 1}
    assert f["rows"][0]["to_engine"] == "FAST" and f["rows"][0]["paired_receipt_gap_s"] == 20
    assert [t["next_journal_net"] for t in f["transitions"]] == [
        -2,
        1,
    ]  # no double counting after overlap
    assert f["transitions"][-1]["same_side_n"] == 0
    assert "FUTURE" not in json.dumps(out) and "MUST-NOT-PRINT" not in json.dumps(out)
    wti = out["symbols"]["WTI_i"]["diagnosis"]
    assert wti["native_followups"]["counts"] == {"no_later_closed_wave": 1} and wti["clock"] is None


def test_next_at_same_millisecond_ties_unknown_names_and_clock_changes_are_not_attributions():
    w, _ = pair(market())

    def wave(a, b, name="M5", **kw):
        return replace(w, opened=T + a, closed=T + b, recorded=UTC0 + b, engine=name, **kw)

    def counts(*ws):
        return lab.native_followups(ws, None)["counts"]

    a = wave(3, 10)
    assert counts(a, wave(10.0001, 11, "X"))["same_stamp_order_unknown"] == 1
    assert counts(a, wave(4, 10, "X"), wave(14, 19, "Y")) == {
        "same_stamp_order_unknown": 2,
        "no_later_closed_wave": 1,
    }
    assert counts(a, wave(12, 14, "X"), wave(12.0001, 18, "Y")) == {
        "multiple_next_at_same_stamp": 1,
        "already_open_at_exit": 1,
        "no_later_closed_wave": 1,
    }
    assert counts(a, wave(13, 20, "FAST_SHOCK6", named_engine=False))["unknown_engine"] == 1
    assert counts(a, replace(wave(13, 20), recorded=UTC0 + 3620)) == {"clock_uncertain": 2}


def test_paired_receipts_cannot_prove_a_handoff_backwards_or_across_a_tape_break():
    qs = market()
    w, t = pair(qs, start=100, end=150)
    n, _ = pair(qs, start=160, end=200, engine="OTHER")
    qs[t.index[n.opened]] = replace(qs[t.index[n.opened]], receipt=UTC0 + 149)
    assert lab.native_followups([w, n], t)["counts"]["clock_uncertain"] == 1
    qs[t.index[n.opened]] = replace(qs[t.index[n.opened]], receipt=UTC0 + 160.25, segment=2)
    tr = lab.native_followups([w, n], t)["transitions"][0]
    assert tr["n"] == 1 and not tr["paired_stamps_n"]  # only journal chart-label evidence


def test_cli_rejects_offset_in_utc_cutoff_instead_of_silently_treating_it_as_utc(tmp_path, capsys):
    capture(tmp_path)
    argv = [
        "--day",
        DAY.isoformat(),
        "--logs-dir",
        str(tmp_path),
        "--symbols",
        lab.GOLD,
        "--diagnose",
        "--json",
        "--before-utc",
    ]
    with pytest.raises(SystemExit) as exc:
        lab.main(argv + ["02:12:01+02:00"])
    assert exc.value.code == 2 and "UTC cutoff" in capsys.readouterr().err
    assert lab.main(argv + ["00:12:01Z"]) == 0
    assert json.loads(capsys.readouterr().out)["before_utc"] == lab.utc(UTC0 + 721)
