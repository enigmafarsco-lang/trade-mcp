#!/usr/bin/env python3
"""Project saved owner reports into reviewable public research aggregates. No replay or Git."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import math
import re
import stat
import sys
import zlib
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also under python -I -S
import inspect_owner_logs as inv  # noqa: E402
import offline_owner_regimes as owner  # noqa: E402

# Only the two original producer formats are supported. A report never supplies an I/O path.
STUDY = re.compile(r"owner-regimes-([0-9]{4}-[0-9]{2}-[0-9]{2})-([0-9a-f]{12})\.json\.gz")
BUNDLE_LIMIT = 12 << 20  # full plain-text bundle; Git does its own compression
POLICIES = set(owner.CONTROLS) | {"ALIGN"}
DOMAINS = ("VERIFIED", "LEGACY_CHART")
REGIMES = ("TREND", "MIXED", "RANGE")
ARM = (
    "entries reentries closed wins losses loss_pct net gross_loss avg_loss stress_net censored "
    "end_mark marked stress_marked segment_dd worst_basket_mark worst_close green_to_loss "
    "max_legs max_lot median_hold_s"
)
COHORT = "entries reentries closed wins losses net gross_loss green_to_loss censored end_mark entries_per_warm_hour"
GATES = (
    "signals occupied need_fresh_bar cooldown alternating no_unit_spread_or_size L1_cap_or_risk "
    "flat_minute_without_setup add_no_stack_regime add_no_fx_or_spread add_size add_lot_cap "
    "add_not_green add_stop_or_risk adds"
)
SHAPES = "two_sided_quote invalid_or_one_sided_quote strategy_close_shape ohlc_valid ohlc_invalid summary_or_snapshot_shape event_or_request_shape unclassified_object"
COVER = "rows segments longest_segment_seconds max_observed_s1_run max_complete_chart_m1_run max_complete_chart_m5_run max_observed_gap_s max_unchanged_s zero_spread_rows"
FILE_REASONS = [
    "symlink_or_special",
    "private_or_hidden",
    "backup_or_quarantine",
    "orders_control_or_state",
    "archive_database_or_config",
    "utf16_text_requires_adapter",
    "unrecognised_format",
    "large_json_document",
    "file_error",
    "input_shortened",
    "input_changed_since_listing",
    "input_changed_while_reading",
    "rotated_or_not_regular",
    "ambiguous_delimited_header",
    "unreadable",
]
CHECKS = "same_prefix_now_longer same_bytes absent_in_first_root different_prefix shorter_than_prior not_checked"
CLOCKS = ("legacy_prefix", "legacy_after_tag", "verified_receipt")
SKIPS = {
    "empty tape": "empty_tape",
    "no day tape in this source": "missing_day_tape",
    "no usable rows": "no_usable_rows",
    "missing independent USD conversion; pre-period --specs required for legacy cross": "missing_usd_conversion",
}


class InvalidReport(ValueError):
    """A fixed diagnostic safe to display without echoing input fields."""


def require(ok, why="unexpected report schema"):
    if not ok:
        raise InvalidReport(why)


def load(path):
    st = path.lstat()
    require(
        stat.S_ISREG(st.st_mode) and st.st_size <= inv.REPORT_LIMIT,
        "expected a small regular gzip report, not a link or raw log",
    )
    with inv.safe_open(path, st) as f, gzip.GzipFile(fileobj=f) as z:
        raw = z.read(inv.REPORT_LIMIT + 1)
    require(len(raw) <= inv.REPORT_LIMIT, "report too large")
    data = json.loads(raw)
    require(isinstance(data, dict))
    return data


def scalar(v):
    require(
        v is None or (type(v) in (int, float) and math.isfinite(v)), "non-numeric public metric"
    )
    return v


def metrics(src, fields):
    require(isinstance(src, dict))
    return {k: scalar(src[k]) for k in fields.split() if k in src}


def enum(s, allowed):
    require(isinstance(s, str) and s in allowed, "unknown label in a public field")
    return s


def day(s):
    require(isinstance(s, str) and date.fromisoformat(s).isoformat() == s)
    return s


def jsonl(rows):
    return "".join(
        json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n" for r in rows
    ).encode("ascii")


def session(s, clock):
    if clock == "LEGACY_CHART":
        return enum(s, ("NO_UTC",))
    d, period = s.split(" ")
    return day(d) + " " + enum(period, ("pre08", "08to16", "from16"))


def inventory_rows(report):
    require(
        report.get("schema") == "owner-log-inventory/v1"
        and type(report.get("orders_submitted")) is int
        and report["orders_submitted"] == 0
        and type(report.get("strategies_run")) is int
        and report["strategies_run"] == 0,
        "not an offline owner inventory",
    )
    prior = report["prior_manifest"]
    roots = report["roots"]
    require(isinstance(roots, list) and 1 <= len(roots) <= 4)
    rows = [
        dict(
            type="inventory",
            schema="public-owner-coverage/v1",
            prior_status=enum(
                prior["status"],
                (
                    "loaded_manifest_only",
                    "not_supplied",
                    "not_found",
                    "no_input_fingerprints",
                    "not_a_regular_file",
                    "size_limit",
                    "unreadable_or_not_a_study",
                ),
            ),
            fingerprinted_files=scalar(prior["fingerprinted_files"]),
            root_1_checks=metrics(prior["checks"], CHECKS),
        )
    ]
    for i, root in enumerate(roots, 1):
        require(type(root["id"]) is int and root["id"] == i)
        rows.append(
            dict(
                type="root",
                root=i,
                status=enum(
                    root["status"],
                    ("listed", "incomplete_directory_listing", "missing_or_not_real_directory"),
                ),
                not_descended=metrics(
                    root["not_descended"],
                    "depth_limit unreadable_directory vanished_or_unreadable private_or_hidden backup_or_quarantine orders_control_or_state archive_database_or_config",
                ),
            )
        )
    pins = {}
    windows = {}
    files = report["files"]
    require(isinstance(files, list) and len(files) <= 20000)
    for i, r in enumerate(files, 1):
        root = r["root"]
        require(type(root) is int and 1 <= root <= len(roots) and r["id"] == f"F{i:04d}")
        h = r["name_hint"]
        role = enum(
            h["role"],
            {
                *inv.KNOWN_NAMES.values(),
                "timestamped_capture_name",
                "daily_tape_name",
                "unrecognised_name",
            },
        )
        status = enum(r["status"], ("inspected", "metadata_only", "unreadable_or_changed"))
        chk = enum(r["prior_prefix"], ["no_comparison", *CHECKS.split()])
        v = dict(
            type="file", file=r["id"], root=root, name_role=role, status=status, prior_prefix=chk
        )
        if "symbol" in h:
            v["name_symbol"] = enum(h["symbol"], inv.SYMBOLS | {"unlisted"})
        if "file_day" in h:
            v["name_day"] = day(h["file_day"])
        if root == 1 and chk in ("same_prefix_now_longer", "same_bytes"):
            name = h["basename"]
            require(name and name not in pins and r["bytes_inspected"] == r["prior_bytes"])
            pins[name] = r["prior_bytes"], r["sha256"]  # private equality check only
            if role == "daily_tape_name":
                windows[name] = r["verified_coverage_window_utc"]
        if status == "inspected":
            v.update(
                format=enum(
                    r["format"], ("empty", "json_lines", "json_document", "delimited_text")
                ),
                record_shapes=metrics(r["record_shapes"], SHAPES),
                parse_issues=metrics(
                    r["parse_issues"],
                    "non_object_record oversize_line unterminated_tail malformed_json_document non_object_document malformed_delimited_line column_count_mismatch malformed_json_line",
                ),
                daily_input_candidate="daily_quote_input_candidate_not_fill_parity"
                in r["data_use"],
                verified_scope="reference_window"
                if r["verified_coverage_window_utc"]
                else "inspected_prefix",
                observed_symbols={
                    enum(s, inv.SYMBOLS | {"unlisted"}): scalar(n)
                    for s, n in r["symbol_field_counts"].items()
                },
                field_evidence=metrics(
                    r["field_evidence"],
                    " ".join(
                        f"{c}.{k}"
                        for c in inv.CHILDREN
                        for k in ("context", "ohlc_valid", "ohlc_invalid", "two_sided_quote")
                    )
                    + " bar_timeframe_unspecified bar_timeframe_M1 bar_timeframe_M5 verified_outside_comparison_window conversion_fields_not_yet_calibrated",
                ),
                quote_clocks=metrics(
                    r["quote_clock_counts"],
                    " ".join(CLOCKS) + " missing_or_invalid_chart_ts unverified_clock_fields",
                ),
                legacy_scope=enum(
                    r["legacy_prefix_scope"],
                    (
                        "file_order_only_no_reference_window",
                        "before_in_window_marker_not_per_tick_UTC",
                        "old_only_full_file_day_not_UTC",
                        "unbounded_for_reference_cutoff",
                    ),
                )
                if r["legacy_prefix_scope"] is not None
                else None,
                coverage={enum(k, CLOCKS): metrics(c, COVER) for k, c in r["coverage"].items()},
            )
        else:
            v["reason"] = enum(r["reason"], FILE_REASONS)
        rows.append(v)
    return rows, pins, windows


def clean_model(m, clock):
    def groups(src, fields):
        return {session(k, clock): metrics(v, fields) for k, v in src.items()}

    arms = {}
    for name, v in m["arms"].items():
        a = arms[enum(name, POLICIES)] = dict(
            **metrics(v, ARM),
            by_entry_session=groups(v["by_entry_session"], COHORT),
            by_entry_regime={
                enum(k, REGIMES): metrics(x, COHORT) for k, x in v["by_entry_regime"].items()
            },
            leg_counts=metrics(v["leg_counts"], "1 2 3 4 5 6 7 8 9 10"),
            exits=metrics(
                v["exits"],
                "hard_stop locked_stop became_hot_while_stacked cash_target unconfirmed_turn intra_M1_warning M1_turn initial_red observed_second extra_M1 time_cap",
            ),
        )
        if name in m["gates"]:
            a["gates"] = metrics(m["gates"][name], GATES)
        if name in m["handoffs"]:
            a["handoffs"] = metrics(
                m["handoffs"][name],
                "exit_to_first_fresh_n median_exit_to_first_fresh_s median_fresh_to_entry_s fresh_but_no_entry no_fresh_before_boundary",
            )
        if name in m["timing_vs_native"]:
            a["timing_vs_native"] = metrics(
                m["timing_vs_native"][name],
                "common earlier same_clock median_lead_s median_signed_price_advantage lost_before_native model_only native_only model_only_closed_loss",
            )
    effects = {}
    for label, e in m["effects"].items():
        b, a = label.split("-")
        require(b in arms and a in arms)
        effects[f"{b}-{a}"] = dict(
            delta=metrics(e["delta"], "net gross_loss stress_marked segment_dd"),
            same=metrics(e["same"], "both_closed saved_green_loss lost_recovery cut_winner"),
        )
    details = dict(
        warm_quotes=scalar(m["warm_quotes"]),
        minutes=metrics(m["minutes"], "TREND MIXED RANGE strict_alternation hot_flips quiet"),
        activity=groups(
            m["activity"],
            "warm_seconds quotes changed_quotes changes_per_hour avg_spread avg_prior_atr",
        ),
        waves={
            enum(k, ("predict_longer", "predict_not_longer", "no_history")): metrics(
                v, "turns longer not_longer censored"
            )
            for k, v in m["waves"].items()
        },
        skipped_policies={
            enum(k, ("TEHRAN_1_2",)): enum(v, ("requires verified receipt",))
            for k, v in m["skipped_policies"].items()
        },
    )
    return arms, effects, details


def tape_scope(note):
    # The original bounded-prefix note includes a precise receipt timestamp. Do not export it.
    if note.startswith("old prefix before UTC marker "):
        return "bounded_legacy_prefix_not_UTC"
    return {
        "UTC receipt window": "verified_receipt_window",
        "old-schema file only; file date, not a UTC window": "whole_legacy_file_day_not_UTC",
        "first tagged row is not a valid in-window anchor": "invalid_reference_anchor",
        "old-only/unbounded prefix; no in-window receipt anchor": "no_reference_anchor",
    }[note]


def study_rows(report, tag, rev):
    days = report.get("separate_days", [report])
    require(isinstance(days, list) and 1 <= len(days) <= 15)
    require(type(report["orders_submitted"]) is int and report["orders_submitted"] == 0)
    rows = [dict(type="study", schema="public-owner-model/v1", study_revision_label=rev)]
    refs = []
    pins = {}
    windows = {}
    for d in days:
        date_tag = day(d["day_file"])
        require(
            type(d["orders_submitted"]) is int
            and d["orders_submitted"] == 0
            and d.get("scope")
            == "offline owner-rule and native M5 counterfactuals, NOT worker, broker or account P/L",
            "not an offline owner-regimes report",
        )
        cutoff = inv.label(inv.zoned(d["before_utc"]), True)
        require(cutoff is not None)
        rows.append(
            dict(
                type="day",
                day_file=date_tag,
                before_utc_exclusive=cutoff,
                custom_specs=d.get("specs_sha256") is not None,
                **metrics(d, "fee_per_lot max_total_lot"),
            )
        )
        symbols = {}
        refs.append(dict(day_file=date_tag, symbols=symbols))
        for name, g in d["symbols"].items():
            sym = enum(name, inv.SYMBOLS)
            base = dict(day_file=date_tag, symbol=sym)
            symbols[sym] = {}
            if "skip" in g:
                rows.append(dict(type="symbol", **base, status=SKIPS[g["skip"]]))
                continue
            for clock in DOMAINS:
                if clock not in g:
                    continue
                ds = g[clock]
                key = dict(**base, clock=clock)
                v = dict(
                    type="domain",
                    **key,
                    scope=tape_scope(ds["note"]),
                    **metrics(ds, "ticks segments engine_ticks warm_ticks"),
                )
                if "skip" in ds:
                    rows.append(dict(**v, status=SKIPS[ds["skip"]]))
                    continue
                arms, effects, details = clean_model(ds["owner"], clock)
                rows.append(
                    dict(
                        **v,
                        status="modeled" if details["warm_quotes"] else "no_warm_owner_window",
                        **details,
                    )
                )
                symbols[sym][clock] = dict(
                    owner=dict(warm_quotes=details["warm_quotes"], arms=arms, effects=effects)
                )
                rows.extend(
                    dict(type="arm", **key, policy=n, **a)
                    for n, a in arms.items()
                    if details["warm_quotes"]
                )
        for n, f in d["files"].items():
            size, digest = f["bytes"], f["sha256"]
            require(type(size) is int and size >= 0 and re.fullmatch("[a-f0-9]{64}", digest))
            require(n not in pins or pins[n] == (size, digest))
            pins[n] = size, digest
            if n not in inv.JOURNALS:
                require(inv.TAPE.fullmatch(n))
                windows[n] = [date_tag + "T00:00:00.000+00:00", cutoff]
    require(refs[-1]["day_file"] == tag, "study filename does not match target day")
    stream = io.StringIO()
    owner.comparison_table(dict(separate_days=refs), stream)
    return rows, stream.getvalue().encode(), pins, windows


def export(output, inputs):
    files = {}
    coverage = study = None
    tag = "inventory"
    for path in inputs:
        if path.name == "inventory.json.gz" and coverage is None:
            coverage, observed, actual_windows = inventory_rows(load(path))
            files["coverage.jsonl"] = jsonl(coverage)
        elif (m := STUDY.fullmatch(path.name)) and study is None:
            tag = day(m[1])
            study, table, expected, expected_windows = study_rows(load(path), tag, m[2])
            files["comparisons.tsv"] = table
        else:
            raise InvalidReport(
                "use inventory.json.gz and/or the original owner-regimes-DAY-REV.json.gz, never the private index or raw logs"
            )
    require(files, "no reports selected")
    if study is not None:
        if coverage is not None:
            require(
                coverage[0]["prior_status"] == "loaded_manifest_only"
                and coverage[0]["fingerprinted_files"] == len(expected)
                and expected
                and expected == observed
                and expected_windows == actual_windows,
                "the inventory does not match this study’s root-1 prefixes and windows; share either report separately, not as a matched pair",
            )
            study[0].update(comparison_root=1, matched_input_prefixes=len(expected))
        else:
            study[0].update(comparison_root=None, matched_input_prefixes=None)
        files["model-summary.jsonl"] = jsonl(study)
    require(
        sum(map(len, files.values())) <= BUNDLE_LIMIT, "public bundle exceeds 12 MiB; not prepared"
    )
    require(
        output.is_dir() and not output.is_symlink() and not any(output.iterdir()),
        "expected an empty staging directory",
    )
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        with (output / name).open("xb") as f:
            f.write(data)
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return f"{tag}-{digest.hexdigest()[:16]}"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("staging", type=Path)
    p.add_argument("reports", type=Path, nargs="+")
    a = p.parse_args()
    try:
        print(export(a.staging, a.reports))
    except InvalidReport as e:
        p.exit(2, f"Export stopped: {e}.\n")
    except FileNotFoundError:
        p.exit(
            2,
            "Report or staging directory not found. Use saved output paths, not the logs directory.\n",
        )
    except (
        OSError,
        EOFError,
        zlib.error,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        OverflowError,
    ):
        p.exit(2, "Export stopped: malformed or incompatible report. Nothing published.\n")


if __name__ == "__main__":
    main()
