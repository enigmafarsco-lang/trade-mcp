"""Invented tapes only. Same experiment from a daily file, not invented strategy decisions."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import socket
import sys
from collections import Counter
from datetime import date, datetime, time, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native_replay_tapes as tape  # noqa: E402
import offline_native_red_replay as run  # noqa: E402

G = run.native.GOLD
D = run.DAYS[-1]
V, L = run.DOMAINS


def noon(d):
    return datetime.combine(d, time(12), timezone.utc).timestamp()


def name(d, s=G):
    return f"s1_ticks_{s.replace(' ', '_')}_{d:%Y%m%d}.jsonl"


def row(ts, bid=10, ask=11, *, tagged=False):
    r = dict(ts=ts, bid=bid, ask=ask, m1={"bias": 1, "label": "test"})
    if tagged:
        r.update(ts_basis="mt5_chart", received_ts_utc=ts - 7200 + 0.123)
    return r


def trend(d, *, tagged, stop=366, offset=0):
    """Four recorded observations per seed minute, then the known native EMA_PB / VSNAP turn."""
    t = noon(d) + offset
    for i in range(-120, 0):
        p = 3600 + max(i // 5, -8) * 1.2
        for sec, b in zip((0, 15, 30, 45), (p - 0.3, p + 0.4, p - 4, p), strict=True):
            yield row(t + i * 60 + sec, b, b + 0.1, tagged=tagged)
    for i in range(stop):
        p = 3599 + 0.0055 * i if i < 300 else 3600.3 - 0.22 * max(0, i - 310)
        yield row(t + i, p - 0.05, p + 0.05, tagged=tagged)


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def get(path, meta, day=D):
    return list(tape.samples((path, path.lstat()), day, G, meta))


def inputs(report, sym, day, clock, n=120):
    return next(
        r
        for r in report["cells"]
        if (r["symbol"], r["file_day"], r["clock"], r["seed_minutes"]) == (sym, str(day), clock, n)
    )


def test_four_file_days_native_pairing_without_terminal_or_proxy(tmp_path, monkeypatch):
    def offline(*a, **kw):
        pytest.fail("offline replay must never use a socket")

    monkeypatch.setattr(socket.socket, "connect", offline)
    for i, d in enumerate(run.DAYS):
        rows = list(trend(d, tagged=i >= 2))
        if (
            i == 2
        ):  # old prefix ends JUST after the first blocked red decision. Never splice clocks.
            rows[:0] = trend(d, tagged=False, offset=-3 * 3600, stop=333)
        write(tmp_path / name(d), rows)
    write(tmp_path / name(D, "NAS100_i"), trend(D, tagged=True))
    report, pairs = run.study(tmp_path, list(run.DAYS), [G, "NAS100_i"], run.Policy(), 0, {G: 3})
    assert report["orders"] == 0 and report["days_with_primary_dispatch"] == list(
        map(str, run.DAYS)
    )
    for i, d in enumerate(run.DAYS):
        clock = L if i < 2 else V
        cell = inputs(report, G, d, clock)
        c = cell["native"]
        assert cell["status"] == "paired" and c["ticks"] == 366 and c["native_opens"] == 2
        assert (
            c["decision:occupancy"],
            c["offer:red_opposite"],
            c["selected_parents"],
            c["pairs"],
        ) == (9, 8, 1, 1)
        assert (c["right_censored"], c["selected_censored"]) == (1, 0)
        (p,) = [
            p for p in pairs if (p["symbol"], p["file_day"], p["seed_minutes"]) == (G, str(d), 120)
        ]
        assert (
            p["parent_side"] == "buy"
            and p["decision"]["signal_side"] == "sell"
            and p["decision"]["parent_net"] < 0
        )
        assert (p["action_lots"], p["open_chart_ts"], p["action_chart_ts"], p["exit_chart_ts"]) == (
            0.01,
            noon(d) + 300,
            noon(d) + 333,
            noon(d) + 340,
        )
        if clock == L:
            assert p["action_utc"] is p["exit_utc"] is p["decision"]["utc"] is None
        else:
            assert p["action_utc"] == noon(d) + 333 - 7200 + 0.123
        assert p["net"] == pytest.approx([-6.73, -5.19, -5.32])
        assert p["stress_net"] == pytest.approx([-6.83, -5.29, -5.52])
    old = inputs(report, G, run.DAYS[2], L)
    assert old["native"]["selected_censored"] == 1 and old["comparison"] is None
    assert (
        inputs(report, "NAS100_i", D, V)["native"]["flat_ticks_probed"]
        and inputs(report, "NAS100_i", D, V)["native"]["native_closes"] > 0
    )
    assert inputs(report, "NAS100_i", run.DAYS[0], L)["status"] == "missing_file"
    # Never add the two seed policies, nor legacy and UTC results. Four days != four full UTC sessions.
    groups = [
        r
        for r in report["totals"]
        if r["file_day"] == "ALL" and r["seed_minutes"] == 120 and r["venue"] == "GOLD_SHADOW"
    ]
    assert len(groups) == 2
    assert all(r["pairs"] == 2 and r["comparison"]["hedge_minus_reduce"] == -0.26 for r in groups)
    f = io.StringIO()
    run.comparison_table(report["totals"], f)
    assert "NA\tNA" in f.getvalue() and "bid_ask" not in f.getvalue() and G not in f.getvalue()


def test_price_path_gap_not_repaired_by_later_ticks(tmp_path):
    rows = list(trend(D, tagged=True))
    first = 480 + 333  # decision at +332, no common subsequent quote within five seconds
    for delta in [6, 60]:
        path = write(tmp_path / name(D), rows[:first] + rows[first + delta :])
        report, pairs = run.study(tmp_path, [D], [G], run.Policy(), 3, {})
        cell = inputs(report, G, D, V)
        c = cell["native"]
        assert cell["comparison"] is None and not any(p["seed_minutes"] == 120 for p in pairs)
        if delta == 6:
            assert c["excluded:delayed_or_conflicted_action"] == 1
        else:
            # EOF of the original segment; do not force a close or retry the offer.
            assert c["selected_censored"] == 1
            with path.open("a") as f:
                print(json.dumps(row(noon(D) + 450, tagged=True)), file=f)
            report, _ = run.study(tmp_path, [D], [G], run.Policy(), 3, {})
            assert inputs(report, G, D, V)["input"]["segments"] == 2
            assert inputs(report, G, D, V)["native"]["selected_censored"] == 1


def test_real_seed_from_closed_observed_bid_minutes_not_a_forming_bar():
    b = tape.BidMinutes(1)
    assert not b.update(299, 1) and not b.update(305, 10)
    b.update(336, 9)
    b.update(356, 11)
    assert b.update(365, 999) and list(b.closed) == [[300, 10, 11, 9, 11]]
    b.update(366, 1)
    assert b.closed[-1] == [300, 10, 11, 9, 11]
    with pytest.raises(ValueError, match="non-contiguous"):
        b.update(600, 2)


def test_clock_strata_duplicate_rewind_holes_and_wrong_dates(tmp_path):
    t = noon(D)
    p = tmp_path / name(D)
    rows = [
        row(t),
        row(t),
        row(t + 2),
        row(t + 1),
        row(t + 3),
        row(t + 35),
        row(t + 36, 10, 10),
        row(t + 37),
        row(t + 38, tagged=True),
        row(t + 39),
        row(t + 40, tagged=True),
        row(t + 41, tagged=True) | {"received_ts_utc": t - 86400},
        row(t + 43, tagged=True),
        row(t + 432000),
    ]
    write(p, rows)
    with p.open("ab") as f:
        f.write(b"not JSON\n" + json.dumps(row(t + 44, tagged=True)).encode() + b"\npartial tail")
    m = Counter()
    q = get(p, m)
    assert [x.ts - t for x in q] == [0, 2, 3, 35, 37, 38, 40, 43, 44]
    assert [x.segment for x in q] == [1, 1, 2, 3, 4, 5, 6, 7, 8]
    assert all(x.utc is None for x in q[:5]) and all(x.utc is not None for x in q[5:])
    assert (
        m["duplicate_quote"]
        == m["rewound_quotes"]
        == m["gap_over_30s"]
        == m["zero_spread"]
        == m["malformed"]
        == m["partial_tail"]
        == 1
    )
    assert m["sha256"] == hashlib.sha256(p.read_bytes()).hexdigest()
    assert m["untagged_after_tag"] == 2


def test_freeze_stops_warmup_and_discards_old_state(tmp_path):
    t = noon(D)
    m = Counter()
    rows = [row(t + i) for i in range(0, 341, 10)] + [row(t + 341, 11, 12)]
    q = get(write(tmp_path / name(D), rows), m)
    assert m["frozen_rows"] == 5 and q[-2].age == 290
    assert q[-1].segment == 2 and q[-1].age == 0


def test_fx_only_earlier_fresh_two_sided_receipts_or_current_instrument():
    def sample(t, b, a, age=0, utc=True):
        return tape.Sample(t, t if utc else None, b, a, age, 1, None)

    j = tape.PriorRates(
        [
            sample(99, 90, 91, utc=False),
            sample(100, 150, 151),
            sample(130, 170, 171),
            sample(160, 171, 172),
            sample(160, 170, 174),
        ]
    )
    e = tape.PriorRates([sample(100, 180, 181)])
    fx = {"USDJPY_i": j, "EURJPY_i": e}
    spec = run.economics(run.DEFAULT_ALPARI_SPECS["GBPJPY_i"])

    def calc(s, q, sp=spec):
        return tape.units(s, sp, q, fx)

    assert j.at(100) is None and j.at(130)["ask"] == 151
    assert j.at(161) is None and j.at(195) is None
    assert calc("GBPJPY_i", sample(129, 10, 11)) == pytest.approx([1e5 / 151, 1e5 / 150])
    assert calc("GBPJPY_i", sample(129, 10, 11, utc=False)) is None
    assert calc("USDJPY_i", sample(129, 125, 126, utc=False)) == pytest.approx(
        [1e5 / 126, 1e5 / 125]
    )
    assert calc("USDJPY_i", sample(129, 125, 126, 31)) is None
    eur = run.economics(run.DEFAULT_ALPARI_SPECS["GER40_i"])
    assert calc("GER40_i", sample(129, 200, 201), eur) == pytest.approx([180 / 151, 181 / 150])
    assert calc("GER40_i", sample(131, 200, 201), eur) is None


def test_prefix_pinning_and_content_matched_owner_inventory(tmp_path):
    p = write(tmp_path / name(D), [row(noon(D))])
    st = p.lstat()
    h = hashlib.sha256(p.read_bytes()).hexdigest()
    with p.open("a") as f:
        print(json.dumps(row(noon(D) + 1)), file=f)
    meta = Counter()
    assert len(list(tape.samples((p, st), D, G, meta))) == 1
    assert meta["sha256"] == h and meta["bytes"] == st.st_size
    inv = tmp_path / "inventory.json.gz"
    rec = dict(
        root=1,
        status="inspected",
        name_hint={"basename": p.name, "role": "daily_tape_name"},
        bytes_inspected=st.st_size,
        sha256=h,
    )

    def pack(files):
        with gzip.open(inv, "wt") as f:
            json.dump(dict(schema="owner-log-inventory/v1", files=files), f)

    pack([rec, dict(rec, root=2, sha256="f" * 64)])
    report, _ = run.study(tmp_path, [D], [G], run.Policy(), 3, {}, inventory=inv)
    assert inputs(report, G, D, L)["input"]["quotes"] == 1 and report["inputs"][0]["sha256"] == h
    assert report["prefix_policy"] == "inventory_root_1_hash_verified"
    pack([dict(rec, sha256="f" * 64)])
    with pytest.raises(ValueError, match="differs"):
        run.study(tmp_path, [D], [G], run.Policy(), 3, {}, inventory=inv)
    pack([rec, rec])
    with pytest.raises(ValueError, match="ambiguous"):
        tape.inventory_prefixes(inv, {p.name})
    p.unlink()
    p.write_text("")
    with pytest.raises((ValueError, OSError)):
        list(tape.samples((p, st), D, G, Counter()))


def test_fail_closed_on_wrong_symbol_link_or_reserved_file_day(tmp_path):
    p = write(tmp_path / name(D), [row(noon(D)) | {"symbol": "GBPUSD_i"}])
    with pytest.raises(ValueError, match="conflicting symbol"):
        run.study(tmp_path, [D], [G], run.Policy(), 0, {})
    p.unlink()
    p.symlink_to(tmp_path / "not-a-tape")
    with pytest.raises(ValueError, match="not a regular file"):
        run.study(tmp_path, [D], [G], run.Policy(), 0, {})
    with pytest.raises(ValueError, match="historical file-days"):
        run.study(tmp_path, [date(2026, 12, 7)], [G], run.Policy(), 0, {})
    with pytest.raises(ValueError, match="unknown"):
        run.study(tmp_path, [D], ["../bad"], run.Policy(), 0, {})


def test_missing_and_short_files_report_na_not_a_zero_dollar_result(tmp_path, monkeypatch, capsys):
    import tempfile

    root = tmp_path / "input"
    root.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    p = write(root / name(D), [])
    rc = run.main(["--logs-dir", str(root), "--fee-per-lot", "0", "--symbols", G])
    assert rc == 2
    output = capsys.readouterr().out
    assert "requested_days=4 days_with_quotes=0" in output and "primary_pairs=0" in output
    report = json.loads(next(scratch.glob("*/summary.json")).read_text())
    assert inputs(report, G, D, V)["status"] == "empty_file"
    assert all(r["comparison"] is None for r in report["totals"])
    assert statmode(next(scratch.iterdir())) == 0o700
    p.write_text(json.dumps(row(noon(D), tagged=True)) + "\n")
    report, _ = run.study(root, [D], [G], run.Policy(), 0, {})
    assert inputs(report, G, D, V)["status"] == "too_short_for_seed"
    assert inputs(report, G, D, L)["status"] == "no_rows_in_stratum"


def statmode(p):
    return os.stat(p).st_mode & 0o777


def test_overlapping_old_chart_labels_are_not_replayed_twice(tmp_path):
    a, b = run.DAYS[:2]
    t = noon(a) + 12 * 3600
    write(tmp_path / name(a), [row(t), row(t + 1)])
    write(
        tmp_path / name(b),
        [row(t), row(t + 1), row(t + 2), row(t + 3, tagged=True) | {"received_ts_utc": t + 2}],
    )
    report, _ = run.study(tmp_path, [b, a], [G], run.Policy(), 0, {})
    assert [inputs(report, G, d, L)["input"]["quotes"] for d in (a, b)] == [2, 1]
    assert inputs(report, G, b, V)["input"]["quotes"] == 1
    assert report["inputs"][1]["legacy_overlap_prior_file"] == 2
