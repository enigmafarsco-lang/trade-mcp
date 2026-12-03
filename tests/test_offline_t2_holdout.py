"""Prospective protocol mechanics only. All test quotes/returns here are fictional."""

import csv
import hashlib
import json
import os
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from statistics import mean

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import offline_t2_holdout as h  # noqa: E402

GOLD = h.lab.DEFAULT_ALPARI_SPECS["XAUUSD_i"]
PRIVATE = "do-not-export-this-ticket-or-snapshot"
DAY = h.DAYS[0]
UTC = h.datetime.combine(DAY, h.time.min, h.timezone.utc).timestamp()
CHART = UTC + 7200  # fixture clocks are intentionally distinct


def quote(second, price, *, segment=1):
    return h.lab.Quote(
        CHART + second, UTC + second + 0.25, round(price, 5), round(price + 0.1, 5), segment
    )


def tape(minutes=82):
    price = 100
    rows = []
    for j in range(minutes):
        d = (0.3, -0.1, -0.1, -0.1)[j % 4]
        for off, x in [(0, 0), (20, 0.18), (40, -0.15), (59, d)]:
            rows.append(quote(j * 60 + off, price + x))
        price += d
    return rows


def write_rows(root, symbol, rows, *, day=DAY):
    p = root / f"s1_ticks_{symbol.replace(' ', '_')}_{day:%Y%m%d}.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return p


def record(q):
    return dict(
        ts_basis="mt5_chart",
        received_ts_utc=q.receipt,
        ts=q.ts,
        bid=q.bid,
        ask=q.ask,
        unused=PRIVATE,
    )


def test_fixed_plan_needs_no_tapes_and_cannot_run_early(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(h, "pin_files", lambda *a: pytest.fail("read the holdout"))
    assert h.main(["--plan"]) == 0
    clock = json.loads(capsys.readouterr().out)
    assert clock == json.loads(
        (ROOT / "reports/research/20261202-t2-forward-plan.json").read_text()
    )
    assert clock["offers_by_symbol"][GOLD.symbol] == {h.BASE: 16, h.TARGET: 4}
    assert sum(s[h.TARGET] for s in clock["offers_by_symbol"].values()) == 178
    assert sum(s[h.BASE] for s in clock["offers_by_symbol"].values()) == 640
    assert clock["seeds"] == list(range(16)) and len(clock["days_utc"]) == 5
    with pytest.raises(ValueError, match="not closed"):
        h.study(tmp_path, now=h.END - timedelta(microseconds=1))
    p = tmp_path / "summary.jsonl"
    p.write_text("{}\n")
    monkeypatch.setattr(h, "SOURCE", p)
    with pytest.raises(ValueError, match="pinned"):
        h.plan()


def test_veto_consumes_offer_and_opens_a_later_trade_base_cannot_take():
    # At the second turn the base just closed, but the blind arm was flat. Never sample base fills.
    calls = []

    def accept(i):
        calls.append(i)
        return i != 0

    costs = h.sim.Costs(3, 0.02)
    base = h.owner.Engine(h.RULES[h.BASE], GOLD, costs)
    blind = h.owner.Engine(replace(h.RULES[h.BASE], name="BLIND"), GOLD, costs, offer_gate=accept)
    f = h.owner.History.describe(
        [h.owner.Bar(CHART + i * 60, 100, 100.4, 99.9, 100.1) for i in range(30)], 0
    )
    f = replace(f, regime="RANGE", side=1, turn=True, t1=5, t2_expected=None, alternates=False)
    q = quote(30 * 60, 100)

    def step(e, i, q, frame, unit=100):
        e.step(i, q, frame, True, 0, unit, h.owner.session(q), None, 100)

    for e in (base, blind):
        step(e, 0, q, f)
    assert base.b and blind.b is None and calls == [0]
    step(blind, 1, quote(30 * 60 + 1, 100), replace(f, t2_expected=1000))
    assert calls == [0] and blind.b is None  # cannot redraw or react to a t2 forecast
    fresh = replace(f, last=f.last + 60, side=-1, t1=1, t2_expected=None)
    for e in (base, blind):
        step(e, 2, quote(31 * 60, 100.1), fresh)
    assert base.b is None and base.gates["need_fresh_bar"] == 1
    assert blind.b.side == -1 and blind.b.index == 2 and calls == [0, 2]
    assert blind.b.entry == quote(31 * 60, 100.1).bid and len(blind.b.fills) == 1
    # A passing coin cannot bypass conversion/risk; the same rejected offer is never retried.
    for unit, atr, why in [(None, 0.12, "no_unit_spread_or_size"), (100, 100, "L1_cap_or_risk")]:
        e = h.owner.Engine(h.RULES[h.BASE], GOLD, costs, offer_gate=lambda i: True)
        step(e, 0, q, replace(f, atr=atr), unit)
        assert not e.b and e.gates[why] == 1


def test_gate_is_keyed_by_current_quote_not_history_or_future():
    def mask(seed, indices, day=DAY, sym=GOLD.symbol):
        gate = h.blind_gate(day, sym, seed, 4, 16)
        return [gate(i) for i in indices]

    prefix = mask(0, range(100))
    assert 0 < sum(prefix) < 100
    assert prefix == mask(0, range(1000))[:100] == list(reversed(mask(0, reversed(range(100)))))
    assert prefix != mask(1, range(100)) and prefix != mask(0, range(100), h.DAYS[1])
    assert prefix != mask(0, range(100), sym="WTI_i")
    # Reproducible wire format; independent of Python hash randomization.
    bits = hashlib.blake2b(
        f"{h.PROTOCOL}|{DAY.isoformat()}|{GOLD.symbol}|0|17".encode(), digest_size=8
    ).digest()
    assert prefix[17] == (int.from_bytes(bits, "big") < 2**62)


def test_shared_clock_gaps_freezes_costs_and_ungated_parity():
    rows = tape(66)
    last = rows[-1]
    rows += [replace(last, ts=last.ts + s, receipt=last.receipt + s) for s in range(10, 321, 10)]
    rows += [replace(q, ts=q.ts + 4600, receipt=q.receipt + 4600, segment=2) for q in tape(34)]
    costs = h.sim.Costs(3, 0.02)
    ref = h.owner.Run(GOLD, costs)
    h.sim.replay(rows, GOLD, {}, costs, owner=ref)
    orig = ref.report()
    new = h.replay_cell(rows, DAY, GOLD, {}, {h.TARGET: 1, h.BASE: 1}, costs=costs, seeds=(0,))
    assert new["waves"] == orig["waves"] and new["warm_quotes"] == orig["warm_quotes"]
    assert new["warm_seconds"] == pytest.approx(
        sum(x["warm_seconds"] for x in orig["activity"].values())
    )
    assert new["arms"]["BLIND_00"] == new["arms"][h.BASE] and new["arms"][h.BASE]["entries"] > 0
    for name in (h.BASE, h.TARGET):
        for field in (
            "entries",
            "closed",
            "censored",
            "net",
            "gross_loss",
            "end_mark",
            "marked",
            "stress_marked",
            "segment_dd",
        ):
            assert new["arms"][name][field] == orig["arms"][name][field]
    never = h.replay_cell(rows, DAY, GOLD, {}, {h.TARGET: 0, h.BASE: 1}, costs=costs, seeds=(0,))
    assert never["arms"]["BLIND_00"]["signals"] == new["arms"][h.BASE]["signals"]
    assert never["arms"]["BLIND_00"]["entries"] == never["arms"]["BLIND_00"]["passed_screen"] == 0
    assert never["comparison"]["frequency_flag"] == "inactive_one_or_both"
    assert never["arms"][h.TARGET] == new["arms"][h.TARGET]


def test_complete_fixed_block_readonly_summary_all_seeds_and_missing_cells(tmp_path):
    root = tmp_path / "logs"
    root.mkdir()
    rows = tape()
    p = write_rows(root, GOLD.symbol, [record(q) for q in rows])
    p.chmod(0o400)
    orig = p.read_bytes()
    # No substitution of a legacy/chart record, adjacent day, conflicting symbol, or absent FX file.
    write_rows(
        root,
        "WTI_i",
        [dict(ts=CHART, bid=123, ask=124), dict(record(rows[0]), received_ts_utc=UTC + 86400)],
    )
    write_rows(root, "AUDJPY_i", map(record, rows))
    write_rows(root, "EURJPY_i", [dict(record(rows[0]), symbol=GOLD.symbol)])
    write_rows(root, "NAS100_i", map(record, rows[1::-1]))
    write_rows(root, "US30_i", [])
    write_rows(
        root, GOLD.symbol, map(record, rows), day=h.DAYS[1]
    )  # same bytes but wrong receipt day
    (root / "gold_demo_v5_trades.jsonl").symlink_to(tmp_path / "nonexistent")  # never opened
    report, manifest = h.study(root, now=h.END)
    assert len(report["strata"]) == 105 and report["orders_submitted"] == 0
    cells = {(r["symbol"], r["day_file"]): r for r in report["strata"]}
    assert len(cells) == 105

    def at(sym, day=DAY):
        return cells[sym, day.isoformat()]

    for sym, status in [
        ("US30_i", "empty_file"),
        ("USDJPY_i", "missing_file"),
        ("AUDJPY_i", "missing_verified_fx"),
        ("EURJPY_i", "conflicting_symbol"),
        ("WTI_i", "no_verified_rows"),
        ("NAS100_i", "ambiguous_receipt_order"),
    ]:
        assert at(sym)["status"] == status and "comparison" not in at(sym)
    assert at(GOLD.symbol, h.DAYS[1])["status"] == "no_verified_rows"
    g = at(GOLD.symbol)
    assert g["coverage_flag"] == "primary_coverage"
    seeds = [g["arms"][f"BLIND_{s:02d}"] for s in h.SEEDS]
    assert len(g["arms"]) == 18
    assert all(x["entries"] == x["closed"] + x["censored"] for x in g["arms"].values())
    c = g["comparison"]
    t = g["arms"][h.TARGET]
    ts = t["stress_marked"]
    ss = [x["stress_marked"] for x in seeds]
    assert c["blind_entries_mean"] == mean(x["entries"] for x in seeds)
    assert c["delta_stress"] == pytest.approx(ts - mean(ss), abs=0.000001)
    assert c["delta_stress_per_warm_hour"] == pytest.approx(
        (ts - mean(ss)) * 3600 / g["warm_seconds"], abs=0.000001
    )
    assert (c["t2_above_seeds"], c["t2_equal_seeds"], c["t2_below_seeds"]) == (
        sum(ts > x for x in ss),
        ss.count(ts),
        sum(ts < x for x in ss),
    )
    assert (
        g["arms"][h.BASE]["signals"] == seeds[0]["signals"]
        and len({x["entries"] for x in seeds}) > 1
    )
    assert p.read_bytes() == orig and statmode(p) == 0o400
    out = h.save(report, manifest, tmp_path)
    assert statmode(out) == 0o700
    public = (out / "report.json").read_text() + (out / "summary.tsv").read_text()
    assert all(
        bad not in public
        for bad in (
            PRIVATE,
            str(root),
            '"bid":',
            '"ask":',
            '"ticket":',
            hashlib.sha256(orig).hexdigest(),
        )
    )
    assert all(statmode(f) == 0o600 for f in out.iterdir())
    assert hashlib.sha256(orig).hexdigest() in (out / "private-inputs.json").read_text()
    with (out / "summary.tsv").open() as f:
        tab = list(csv.DictReader(f, delimiter="\t"))
    assert len(tab) == 105 and all(not r["delta_stress"] for r in tab if r["status"] != "modeled")


def statmode(p):
    return p.stat().st_mode & 0o777


def test_rotation_links_and_growth_refuse_mixed_inputs(tmp_path):
    p = write_rows(tmp_path, GOLD.symbol, [record(quote(1, 100))])
    pins = h.pin_files(tmp_path, [GOLD.symbol])
    pin = pins[DAY, GOLD.symbol]
    with p.open("a") as f:
        f.write("{}\n")
    with pytest.raises(ValueError, match="changed"):
        h.load_day_tape(pin, DAY, GOLD.symbol, [])
    renamed = tmp_path / "different"
    p.rename(renamed)
    p.symlink_to(renamed)
    with pytest.raises(ValueError, match="not a regular"):
        h.pin_files(tmp_path, [GOLD.symbol])
    with pytest.raises(OSError):
        h.load_day_tape(pin, DAY, GOLD.symbol, [])
    p.unlink()
    p.write_bytes(renamed.read_bytes())
    os.utime(p, ns=(pin[1].st_atime_ns, pin[1].st_mtime_ns))
    with pytest.raises(ValueError, match="rotated"):
        h.load_day_tape(pin, DAY, GOLD.symbol, [])


def test_one_warm_quote_keeps_boundary_mark_without_a_rate_and_missing_fx_is_not_a_loss():
    rows = tape(30) + [quote(30 * 60, 100.2)]
    cells = {h.TARGET: 1, h.BASE: 1}
    g = h.replay_cell(rows, DAY, GOLD, {}, cells, seeds=(0,))
    assert g["coverage_flag"] == "no_warm_duration" and g["warm_seconds"] == 0
    assert g["arms"][h.TARGET]["entries"] == g["arms"][h.TARGET]["censored"] == 1
    assert g["arms"][h.TARGET]["end_mark"] < 0 and g["arms"][h.TARGET]["closed"] == 0
    assert g["comparison"]["delta_stress_per_warm_hour"] is None
    jpy = h.lab.DEFAULT_ALPARI_SPECS["AUDJPY_i"]
    # AS-OF rates never backfill an earlier entry with a later FX tick.
    from types import SimpleNamespace

    future = h.lab.Rates(SimpleNamespace(rows=[replace(rows[-1], receipt=rows[-1].receipt + 20)]))
    bad = h.replay_cell(rows, DAY, jpy, {"USDJPY_i": future}, cells, seeds=(0,))
    assert bad["status"] == "no_warm_usd_conversion" and "comparison" not in bad
    assert (
        h.replay_cell(rows[:8], DAY, GOLD, {}, cells, seeds=(0,))["status"] == "no_30_complete_m1"
    )
