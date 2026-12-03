"""Content/clock/provenance tests on fictional 2021 inputs. No market verdicts."""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import inspect_owner_logs as inv  # noqa: E402

U = 1609459200
T = U + 7200
DAILY = "s1_ticks_XAUUSD_i_20210101.jsonl"
JOURNAL = "gold_demo_v5_trades.jsonl"


def tick(i, tag=True, **extras):
    return {
        "ts": T + i,
        "bid": 100 + i * 0.01,
        "ask": 100.12 + i * 0.01,
        **({"ts_basis": "mt5_chart", "received_ts_utc": U + i} if tag else {}),
        **extras,
    }


def dump(p, rows):
    raw = b"".join(json.dumps(r).encode() + b"\n" for r in rows)
    p.write_bytes(raw)
    return raw


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def previous(p, files):
    d = {
        "files": {n: {"bytes": len(raw), "sha256": sha(raw)} for n, raw in files.items()},
        "before_utc": inv.label(U + 10, True),
        "day_file": "2021-01-01",
    }
    p.write_bytes(gzip.compress(json.dumps({"orders_submitted": 0, "separate_days": [d]}).encode()))
    return p


def inspect(root, *others, prior=None):
    report, index = inv.inspect([root, *others], prior=prior)
    rows = {(r["root"], index[r["id"]]["relative"]): r for r in report["files"]}
    return report, rows, index


def test_mixed_clocks_partial_tags_and_appended_bytes_match_exact_reference_not_live_tail(tmp_path):
    logs = tmp_path / "live"
    logs.mkdir()
    path = logs / DAILY
    raw = dump(
        path,
        [
            tick(0, False),
            tick(1, False),
            tick(2),
            tick(3),
            tick(4, False),
            tick(5, False, received_ts_utc=U + 5),
            tick(6, False, ts_basis="mt5_chart"),
            tick(7, ts_basis="something_else"),
            tick(8, received_ts_utc=float("nan")),
            tick(10),
        ],
    )
    ref = previous(tmp_path / "study.json.gz", {DAILY: raw})
    path.write_bytes(raw + b'{"more":true}\n')
    report, rows, _ = inspect(logs, prior=ref)
    r = rows[1, DAILY]
    c = r["coverage"]
    assert report["prior_manifest"]["checks"] == {"same_prefix_now_longer": 1}
    assert r["bytes_inspected"] == len(raw) < r["bytes_at_listing"] and r["sha256"] == sha(raw)
    assert r["record_shapes"] == {"two_sided_quote": 10}
    assert r["quote_clock_counts"] == {
        "legacy_prefix": 2,
        "legacy_after_tag": 1,
        "verified_receipt": 3,
        "unverified_clock_fields": 4,
    }
    assert (
        c["verified_receipt"]["rows"] == 2
        and r["field_evidence"]["verified_outside_comparison_window"] == 1
    )
    assert c["verified_receipt"]["receipt_first_utc"] == inv.label(U + 2, True)
    assert c["legacy_prefix"]["receipt_first_utc"] is None and c["legacy_prefix"][
        "chart_first"
    ] == inv.label(T)
    assert r["legacy_prefix_scope"] == "before_in_window_marker_not_per_tick_UTC"
    assert r["data_use"] == [
        "daily_quote_input_candidate_not_fill_parity",
        "no_Tehran_attribution_for_legacy_rows",
        "do_not_splice_old_rows_after_clock_marker",
    ]
    # Existing prefix was rewritten in place using equally many bytes: never claim identity.
    path.write_bytes(raw.replace(b"100.12", b"101.12", 1))
    r = inspect(logs, prior=ref)[1][1, DAILY]
    assert (
        r["prior_prefix"] == "different_prefix"
        and r["data_use"][-1] == "do_not_attribute_prior_results_to_these_bytes"
    )
    path.write_bytes(raw[:-3])
    r = inspect(logs, prior=ref)[1][1, DAILY]
    assert r["prior_prefix"] == "shorter_than_prior" and r["parse_issues"]["unterminated_tail"] == 1


def test_unanchored_old_file_and_invalid_first_marker_do_not_gain_a_utc_cutoff_or_tehran():
    for window, extra, expect in [
        ((U, U + 86400), [], "old_only_full_file_day_not_UTC"),
        ((U, U + 4), [], "unbounded_for_reference_cutoff"),
        ((U, U + 4), [tick(2, ts_basis="wrong"), tick(3)], "unbounded_for_reference_cutoff"),
        ((U, U + 4), [tick(4)], "unbounded_for_reference_cutoff"),
        (None, [tick(3)], "file_order_only_no_reference_window"),
    ]:
        p = inv.Profile(window)
        p.row(tick(0, False))
        for r in extra:
            p.row(r)
        d = p.report()
        assert d["legacy_prefix_scope"] == expect
        assert d["coverage"]["legacy_prefix"]["receipt_last_utc"] is None


def test_reconstruction_prerequisites_use_complete_adjacent_observations_not_number_of_ticks():
    p = inv.Profile()
    # 105 min of changing quotes, 10s apart. Complete M5/M1 count, no consecutive S1 evidence.
    for i in range(0, 6301, 10):
        p.row(tick(i))
    d = p.report()["coverage"]["verified_receipt"]
    assert (
        d["max_complete_chart_m5_run"],
        d["max_complete_chart_m1_run"],
        d["max_observed_s1_run"],
    ) == (21, 105, 1)
    assert (
        d["has_21_complete_m5"]
        and d["has_30_complete_m1"]
        and not d["has_11_closed_observed_seconds"]
    )
    p = inv.Profile()
    p.row(tick(0.2))
    for i in range(1, 1801):
        p.row(tick(i))
    d = p.report()["coverage"]["verified_receipt"]
    assert d["max_complete_chart_m1_run"] == 29 and d["has_11_closed_observed_seconds"]
    p = inv.Profile()
    p.row(tick(0))
    p.row(tick(0))
    for i in range(10, 341, 10):
        p.row(tick(i, bid=100, ask=100.12))
    p.row(tick(350))
    p.row(tick(400))
    p.row(tick(399))
    p.row(tick(400, symbol="B"))
    p.issue("bad_record")
    p.row(tick(401, symbol="B"))
    d = p.report()["coverage"]["verified_receipt"]
    assert (
        d["breaks"] == {"unchanged_300s": 1, "gap_over_30s": 1, "rewind": 1} and d["segments"] == 6
    )
    assert (
        d["adjacent_identical_samples"] == 1
        and d["max_unchanged_s"] == 340
        and d["max_observed_gap_s"] == 50
    )
    p = inv.Profile()
    for i in range(12):
        p.row(tick(i, received_ts_utc=U + i * 2))
    assert (
        p.report()["coverage"]["verified_receipt"]["max_observed_s1_run"] == 1
    )  # not chart seconds


def test_file_names_are_not_schema_and_journal_fields_are_not_ticks_or_deals(tmp_path):
    ctx = {"bias": 1, "label": "private body", "support": None, "atr_m1": 0.12}
    bar = {"o": 100, "h": 102, "l": 99, "c": 101}
    src = tmp_path / "mystery-source.ndjson"
    ledger = dict(
        opened_at=T,
        closed_at=T + 100,
        avg_entry=100.0,
        exit_price=101.0,
        total_volume=0.1,
        symbol="XAUUSD_i",
        side="sell",
        net_pnl_usd=-1.0,
        recorded_utc=inv.label(U + 100, True),
    )
    dump(
        src,
        [
            tick(0, False, m1=ctx),
            tick(1, m1={"open": 1, "low": 0.9, "close": 1.1}),
            tick(2, m1=bar),
            ledger | tick(3),
            {"retcode": 1, "bid": 1, "ask": 1, "ts": T + 4},
            bar | {"timeframe": "M5"},
            {"summary": {}, "ts": T + 5, "bid": 1, "ask": 1},
            {"m5": {"bias": 0}},
            tick(6, bid=0),
        ],
    )
    dump(tmp_path / DAILY, [{"bid": 1}, {"close": 7}])
    _, files, _ = inspect(tmp_path)
    r = files[1, src.name]
    assert r["record_shapes"] == {
        "two_sided_quote": 3,
        "strategy_close_shape": 1,
        "event_or_request_shape": 1,
        "ohlc_valid": 1,
        "summary_or_snapshot_shape": 1,
        "unclassified_object": 1,
        "invalid_or_one_sided_quote": 1,
    }
    assert r["type_only_examples"]["legacy_prefix"]["m1"] == {
        "bias": "number",
        "label": "text",
        "support": "null",
        "atr_m1": "number",
    }
    assert (
        r["field_evidence"]["m1.ohlc_valid"]
        == r["field_evidence"]["m1.context"]
        == r["field_evidence"]["bar_timeframe_M5"]
        == 1
    )
    assert r["journal_recorded_range_utc"] == [inv.label(U + 100, True)] * 2
    assert r["data_use"][0] == "quote_file_requires_identity_or_adapter_review"
    assert files[1, DAILY]["data_use"] == ["daily_name_without_two_sided_rows"]


def test_discover_misnamed_text_csv_and_wrapped_candles_without_splicing(tmp_path):
    dump(tmp_path / "not_named_as_ticks.log", [tick(1), tick(2)])
    (tmp_path / "bars.csv").write_text(
        "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\tTF\n2021.01.01\t01:01\t1.1\t1.2\t1.0\t1.15\tM1\nwrong\tcolumns\n"
    )
    (tmp_path / "archive.json").write_text(
        json.dumps(
            {
                "ticks": [tick(k) for k in range(8)],
                "rows": [tick(k) for k in range(8, 16)],
                "bars": [{"o": 1, "h": 2, "l": 1, "c": 2}],
            }
        )
    )
    _, files, _ = inspect(tmp_path)
    assert files[1, "not_named_as_ticks.log"]["record_shapes"] == {"two_sided_quote": 2}
    csv = files[1, "bars.csv"]
    assert csv["record_shapes"] == {"ohlc_valid": 1} and csv["field_types"]["open"] == {"text": 1}
    assert (
        csv["parse_issues"] == {"column_count_mismatch": 1}
        and csv["field_evidence"]["bar_timeframe_M1"] == 1
    )
    r = files[1, "archive.json"]
    assert r["record_shapes"] == {"two_sided_quote": 16, "ohlc_valid": 1}
    assert r["coverage"]["verified_receipt"]["max_observed_s1_run"] == 8


def test_generation_boundaries_and_corrupt_or_oversize_records_are_explicit(tmp_path, monkeypatch):
    path = tmp_path / DAILY
    raw = dump(path, [tick(0, False)])
    monkeypatch.setattr(inv, "LINE_LIMIT", 120)
    tail = b"[" + b"x" * 2000 + b"]\nnull\n{bad}\n" + raw + raw[:-1]
    path.write_bytes(raw + tail)
    r = inspect(tmp_path)[1][1, DAILY]
    assert r["parse_issues"] == {
        "oversize_line": 1,
        "non_object_record": 1,
        "malformed_json_line": 1,
        "unterminated_tail": 1,
    }
    assert r["sha256"] == sha(raw + tail) and r["coverage"]["legacy_prefix"]["segments"] == 2
    items, _ = inv.discover([tmp_path], 0)
    path.rename(tmp_path / "former")
    path.write_bytes(raw + tail)
    with pytest.raises(ValueError, match="rotated"):
        inv.inspect_file(items[0], len(raw), None)


def test_skips_privileged_control_links_and_backups_without_opening_or_disclosing(
    tmp_path, monkeypatch
):
    root = tmp_path / "logs"
    root.mkdir()
    priv = tmp_path / "elsewhere"
    priv.mkdir()
    (priv / "private_secret").write_text("secret")
    for n in [
        ".env",
        "gold_demo_v5_orders.jsonl",
        "gold_demo_v5_state.json",
        "paper_close_results.jsonl",
        "passwords.json",
        "history.jsonl.bak-1",
        "archive.gz",
    ]:
        (root / n).write_text("never read")
    (root / "studio_state").mkdir()
    (root / "studio_state" / "history.json").write_text("never read")
    (root / "linked").symlink_to(priv, target_is_directory=True)
    (root / "linked.jsonl").symlink_to(priv / "private_secret")
    os.mkfifo(root / "stream.jsonl")
    path = root / "custom-ID-12345.jsonl"
    dump(
        path,
        [
            tick(
                0,
                m1={"label": "raw-secret"},
                unexpected_column="raw-secret",
                ticket="ticket-value",
                symbol="private-symbol",
            )
        ],
    )
    path.chmod(0o400)
    opened = []
    open_source = inv.safe_open

    def guarded(p, st):
        opened.append(p)
        assert p == path
        return open_source(p, st)

    monkeypatch.setattr(inv, "safe_open", guarded)
    r, files, local = inspect(root)
    public = json.dumps(r, allow_nan=False)
    assert opened == [path]
    for s in (
        "secret",
        "12345",
        "unexpected_column",
        "ticket-value",
        "private-symbol",
        str(tmp_path),
        "linked.jsonl",
    ):
        assert s not in public
    v = files[1, path.name]
    assert "unexpected_column" in local[v["id"]]["other_field_names"]
    assert v["symbol_field_counts"] == {"unlisted": 1} and local[v["id"]]["relative"] == path.name
    assert (
        files[1, "linked"]["reason"] == "symlink_or_special"
        and r["roots"][0]["not_descended"]["orders_control_or_state"] == 1
    )


def test_sources_not_merged_even_if_same_name_or_hash_and_report_cannot_supply_an_input_path(
    tmp_path,
):
    first, second = tmp_path / "live", tmp_path / "sata"
    first.mkdir()
    second.mkdir()
    raw = dump(first / DAILY, [tick(0)])
    dump(second / DAILY, [tick(1)])
    (second / "renamed.jsonl").write_bytes(raw)
    absent = "s1_ticks_AUDJPY_i_20210101.jsonl"
    ref = previous(
        tmp_path / "report.json.gz", {DAILY: raw, absent: raw, "../private.json": b"secret"}
    )
    r, fs, _ = inspect(first, second, prior=ref)
    assert r["prior_manifest"]["checks"] == {"same_bytes": 1, "absent_in_first_root": 1}
    assert r["prior_manifest"]["fingerprinted_files"] == 2
    assert r["same_named_sources"] == [
        {
            "files": [fs[1, DAILY]["id"], fs[2, DAILY]["id"]],
            "comparison": "different_inspected_prefixes",
        }
    ]
    assert r["identical_nonempty_prefixes"] == [[fs[1, DAILY]["id"], fs[2, "renamed.jsonl"]["id"]]]
    assert (
        fs[2, DAILY]["prior_prefix"] == "no_comparison"
        and fs[2, DAILY]["verified_coverage_window_utc"] is None
    )
    with pytest.raises(ValueError, match="non-overlapping"):
        inspect(first, first)


def test_single_isolated_inspection_cli_permissions_private_output_and_no_input_writes(tmp_path):
    root = tmp_path / "live"
    root.mkdir()
    path = root / DAILY
    raw = dump(path, [tick(0, m1={"label": "VALUE-SECRET"})])
    path.chmod(0o400)
    prior = tmp_path / "old.json.gz"
    prior.write_bytes(b"not gzip")
    cmd = [
        sys.executable,
        "-I",
        "-S",
        "-B",
        str(SCRIPTS / "inspect_owner_logs.py"),
        "--output-parent",
        str(tmp_path),
        "--logs-dir",
        str(root),
        str(tmp_path / "no-sata"),
        "--prior-report",
        str(prior),
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    out = Path(proc.stdout.split("INVENTORY=")[-1].strip())
    local = out.parent / "local-index.json"
    assert "INSPECTION ONLY" in proc.stdout and "VALUE-SECRET" not in proc.stdout
    assert stat.S_IMODE(out.parent.stat().st_mode) == 0o700 and all(
        stat.S_IMODE(p.stat().st_mode) == 0o600 for p in (out, local)
    )
    r = json.loads(gzip.decompress(out.read_bytes()))
    assert r["strategies_run"] == r["orders_submitted"] == 0
    assert (
        r["roots"][1]["status"] == "missing_or_not_real_directory"
        and r["prior_manifest"]["status"] == "unreadable_or_not_a_study"
    )
    assert (
        "VALUE-SECRET" not in json.dumps(r)
        and list(root.iterdir()) == [path]
        and path.read_bytes() == raw
    )
    assert subprocess.run([*cmd, "--output-parent", str(root)], capture_output=True).returncode == 2
    assert list(root.iterdir()) == [path]


def test_empty_unknown_and_large_documents_never_turn_into_market_or_coverage(
    tmp_path, monkeypatch
):
    (tmp_path / DAILY).touch()
    (tmp_path / "statefree.txt").write_text("normal log message\n")
    (tmp_path / "big.json").write_text("[{},{}]")
    monkeypatch.setattr(inv, "DOC_LIMIT", 5)
    _, fs, _ = inspect(tmp_path)
    assert fs[1, DAILY]["format"] == "empty" and fs[1, DAILY]["coverage"] == {}
    assert (
        fs[1, "big.json"]["reason"] == "large_json_document"
        and fs[1, "statefree.txt"]["status"] == "metadata_only"
    )
