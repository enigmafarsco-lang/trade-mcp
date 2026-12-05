#!/usr/bin/env python3
"""Inspect log contents, not trades to place. Standalone, stdlib only; no strategy imports.

Writes a private local filename/schema key and a separate shareable structural inventory.
Only known field names/types, symbols, clock ranges, counts and fingerprints are shared.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import re
import stat
import sys
import tempfile
import zlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path

LINE_LIMIT = 256 * 1024
DOC_LIMIT = 4 * 1024**2
REPORT_LIMIT = 96 * 1024**2
GAP = 30
FREEZE = 300
# Disclosure vocabulary only; neither scanning nor record classification requires these symbols.
SYMBOLS = {
    s + "_i"
    for s in (
        "XAUUSD",
        "XAGUSD",
        "NAS100",
        "US30",
        "US500",
        "GER40",
        "WTI",
        "BRN",
        "BITCOIN",
        "ETHEREUM",
        "USDJPY",
        "GBPUSD",
        "GBPJPY",
        "EURJPY",
        "AUDJPY",
        "BRENTF7",
        "CRUDEF7",
        "DJCJPC",
        "SOXX ETF CFD",
        "TQQQUS ETF CFD",
        "UPRO ETF CFD",
        "MICRON TECH CFD",
        "PALANTIR TECH CFD",
    )
}
FILE_SYMBOLS = {s.replace(" ", "_"): s for s in SYMBOLS}
JOURNALS = {
    "gold_demo_v5_trades.jsonl": "gold_shadow_journal_name",
    "multi_symbol_aw_v5_trades.jsonl": "paper_journal_name",
}
KNOWN_NAMES = JOURNALS | {
    "gold_demo_v5_orders.jsonl": "gold_order_event_name",
    "paper_close_requests.jsonl": "paper_close_request_name",
    "paper_close_results.jsonl": "paper_close_result_name",
    "gold_demo_v5_state.json": "gold_state_name",
}
EXTENSIONS = {
    ".jsonl",
    ".ndjson",
    ".json",
    ".csv",
    ".tsv",
    ".log",
    ".txt",
    ".gz",
    ".zip",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".parquet",
    ".xz",
    ".bz2",
    ".tar",
}
TAPE = re.compile(r"s1_ticks_([^/\\]+?)_(\d{8})([T_-]\d{4,6}Z?)?\.jsonl\Z")
SAFE_FIELDS = frozenset(
    """
ts ts_basis received_ts_utc time time_msc timestamp timestamp_ms date utc ts_utc bid ask b a mid
last price spread symbol name m1 M1 m5 M5 m1_context m5_context bias label support resistance atr_m1
atr o h l c open high low close tick_volume tickvol real_volume volume vol digits point timeframe tf
bar ohlc quote tick candles bars ticks rates rows data start_ts tick_size tick_value trade_tick_size trade_tick_value
contract_size trade_contract_size volume_min volume_step usd_per_unit usd_per_unit_override currency_profit
recorded_utc opened_at closed_at avg_entry exit_price exit_reason close_reason net_pnl_usd total_volume
legs_count partial_taken engine _engine side venue paper_only action status retcode request_id worker_session_id
summary trades_closed recent_trades open_positions live_state schema updated_utc started_utc generated_utc
scanned_utc orders_submitted files_count total_ticks candidates ranked_results usd_per_price_unit
""".split()  # noqa: SIM905
)
CHILDREN = ("m1", "M1", "m1_context", "m5", "M5", "m5_context", "bar", "ohlc", "quote", "tick")
CONTEXT = {"bias", "label", "support", "resistance", "atr", "atr_m1"}
CANDLE = (("open", "high", "low", "close"), ("o", "h", "l", "c"))
CLOSE = {
    "opened_at",
    "closed_at",
    "avg_entry",
    "exit_price",
    "net_pnl_usd",
    "total_volume",
    "symbol",
    "side",
}
TYPE = {
    int: "number",
    float: "number",
    str: "text",
    dict: "object",
    list: "array",
    bool: "bool",
    type(None): "null",
}


def valid_day(s):
    # date.fromisoformat did not accept YYYYMMDD until 3.11.
    try:
        return date.fromisoformat(s if "-" in s else f"{s[:4]}-{s[4:6]}-{s[6:]}")
    except (TypeError, ValueError):
        return None


def number(v):
    if v is None or isinstance(v, bool):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return x if math.isfinite(x) else None


def stamp(v):
    x = number(v)
    return x if x is not None and 0 < x < 253402300799 else None


def label(x, utc=False):
    if x is None:
        return None
    dt = datetime.fromtimestamp(x, timezone.utc)
    return (dt if utc else dt.replace(tzinfo=None)).isoformat(timespec="milliseconds")


def zoned(v):
    if not isinstance(v, str) or len(v) > 48:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return stamp(dt.timestamp()) if dt.utcoffset() is not None else None
    except (ValueError, OSError, OverflowError):
        return None


def name_hint(name):
    """A hint only; never count a quote, candle or trade from a basename."""
    m = TAPE.fullmatch(name)
    if m and (d := valid_day(m[2])):
        return dict(
            role="timestamped_capture_name" if m[3] else "daily_tape_name",
            symbol=FILE_SYMBOLS.get(m[1], "unlisted"),
            basename=name if m[1] in FILE_SYMBOLS else None,
            file_day=d.isoformat(),
        )
    return (
        {"role": KNOWN_NAMES[name], "basename": name}
        if name in KNOWN_NAMES
        else {"role": "unrecognised_name"}
    )


def omit(name):
    n = name.lower()
    if n.startswith(".") or any(
        x in n
        for x in ("password", "credential", "secret", "token", "private_key", "account", "login")
    ):
        return "private_or_hidden"
    if re.search(r"(?:^|[._-])(?:env|config|auth|settings|wallet|keys?|apikey)(?:[._-]|$)", n):
        return "private_or_hidden"
    if re.search(r"(?:^|[._-])(?:bak|backup|bad|quarantine|old)(?:[._-]|$)", n) or n.endswith("~"):
        return "backup_or_quarantine"
    if re.search(r"(?:^|[._-])(?:orders?|deals?|requests?|results?|state|locks?)(?:[._-]|$)", n):
        return "orders_control_or_state"
    if n.endswith(
        (
            ".gz",
            ".xz",
            ".bz2",
            ".zip",
            ".tar",
            ".7z",
            ".db",
            ".sqlite",
            ".sqlite3",
            ".parquet",
            ".pem",
            ".key",
            ".env",
            ".pfx",
            ".ini",
            ".toml",
            ".yaml",
            ".yml",
        )
    ):
        return "archive_database_or_config"
    return None


class Coverage:
    """Observed bucket runs. Conservative rewind breaks; no forward fills or ATR claims."""

    def __init__(self):
        self.n = self.segments = self.max_m1 = self.max_m5 = self.max_s1 = 0
        self.zero_spread = self.duplicates = 0
        self.gaps = Counter()
        self.breaks = Counter()
        self.max_gap = self.frozen_max = self.longest_s = self.spread_sum = 0.0
        self.first = self.final = self.utc_first = self.utc_final = None
        self.reset()

    def reset(self):
        self.prev = None
        self.active = False
        self.last_change = None
        self.second = None
        self.run = 0

    def add(self, t, receipt, bid, ask):
        now = t if receipt is None else receipt
        self.n += 1
        if self.first is None:
            self.first, self.utc_first = t, receipt
        self.final, self.utc_final = t, receipt
        pair = (bid, ask)
        self.zero_spread += int(bid == ask)
        self.spread_sum += ask - bid
        if self.prev is not None:
            pt, pn, pp = self.prev
            dt = now - pn
            dc = t - pt
            self.duplicates += int(dt == dc == 0 and pair == pp)
            self.gaps[
                "back"
                if dt < 0
                else "same"
                if dt == 0
                else "up_to_1s"
                if dt <= 1
                else "1_to_10s"
                if dt <= 10
                else "10_to_30s"
                if dt <= GAP
                else "over_30s"
            ] += 1
            self.max_gap = max(self.max_gap, dt)
            if dt < 0 or dc < 0 or max(dt, dc) > GAP:
                self.breaks["rewind" if min(dt, dc) < 0 else "gap_over_30s"] += 1
                self.reset()
            elif pair != pp:
                self.last_change = now
            else:
                still = now - self.last_change
                self.frozen_max = max(self.frozen_max, still)
                if still >= FREEZE:
                    self.breaks["unchanged_300s"] += int(self.active)
                    self.active = False
                    self.prev = t, now, pair
                    return
        if self.prev is None:
            self.last_change = now
        self.prev = t, now, pair
        if not self.active:
            self.active = True
            self.segments += 1
            self.started_at = now
            self.start_m1 = math.ceil(t / 60)
            self.start_m5 = math.ceil(t / 300)
            self.second = None
            self.run = 0
        self.longest_s = max(self.longest_s, now - self.started_at)
        sec = int(now)
        if sec != self.second:
            self.run = self.run + 1 if self.second is not None and sec == self.second + 1 else 1
            self.max_s1 = max(self.max_s1, self.run)
            self.second = sec
        self.max_m1 = max(self.max_m1, int(t // 60) - self.start_m1)
        self.max_m5 = max(self.max_m5, int(t // 300) - self.start_m5)

    def report(self):
        return dict(
            rows=self.n,
            chart_first=label(self.first),
            chart_last=label(self.final),
            receipt_first_utc=label(self.utc_first, True),
            receipt_last_utc=label(self.utc_final, True),
            segments=self.segments,
            clock_delta_bins=dict(self.gaps),
            zero_spread_rows=self.zero_spread,
            mean_spread_price_units=round(self.spread_sum / self.n, 9) if self.n else None,
            longest_segment_seconds=round(self.longest_s, 3),
            adjacent_identical_samples=self.duplicates,
            breaks=dict(self.breaks),
            max_observed_gap_s=round(self.max_gap, 3),
            max_unchanged_s=round(self.frozen_max, 3),
            max_observed_s1_run=self.max_s1,
            max_complete_chart_m1_run=self.max_m1,
            max_complete_chart_m5_run=self.max_m5,
            has_11_closed_observed_seconds=self.max_s1 >= 12,
            has_30_complete_m1=self.max_m1 >= 30,
            has_21_complete_m5=self.max_m5 >= 21,
        )


def ohlc(r):
    for keys in CANDLE:
        if keys[0] not in r or not all(k in r for k in keys):
            continue
        o, h, low, c = (number(r[k]) for k in keys)
        return (
            "valid"
            if None not in (o, h, low, c) and 0 < low <= min(o, c) <= max(o, c) <= h
            else "invalid"
        )
    return None


class Profile:
    def __init__(self, window=None):
        self.window = window
        self.kinds = Counter()
        self.issues = Counter()
        self.features = Counter()
        self.clocks = Counter()
        self.fields = defaultdict(Counter)
        self.examples = {}
        self.close_lo = self.close_hi = None
        self.extra = defaultdict(Counter)
        self.symbols = Counter()
        self.domains = {}
        self.active = None
        self.symbol = None
        self.tagged = False
        self.anchor = None
        self.utc_first = self.utc_last = None

    def interrupt(self):
        if self.active is not None:
            self.domains[self.active].reset()
            self.active = None

    def issue(self, reason):
        self.issues[reason] += 1
        self.interrupt()

    def schema(self, r, parent=""):
        for k, v in r.items():
            if k in SAFE_FIELDS:
                self.fields[parent + k][TYPE[type(v)]] += 1
            elif parent + k in self.extra or (
                len(self.extra) < 64 and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,47}", k)
            ):
                self.extra[parent + k][TYPE[type(v)]] += 1  # keys disclosed ONLY in local index

    def example(self, kind, r):
        if kind not in self.examples:
            self.examples[kind] = {
                k: (
                    {sub: TYPE[type(x)] for sub, x in v.items() if sub in SAFE_FIELDS}
                    if k in CHILDREN and isinstance(v, dict)
                    else TYPE[type(v)]
                )
                for k, v in r.items()
                if k in SAFE_FIELDS
            }

    def row(self, r):
        if not isinstance(r, dict):
            self.issue("non_object_record")
            return
        self.schema(r)
        for k in CHILDREN:
            sub = r.get(k)
            if isinstance(sub, dict):
                self.schema(sub, k + ".")
                shape = ohlc(sub)
                if shape:
                    self.features[f"{k}.ohlc_{shape}"] += 1
                if "bid" in sub and "ask" in sub:
                    bid, ask = number(sub["bid"]), number(sub["ask"])
                    if bid is not None and ask is not None and 0 < bid <= ask <= 1e12:
                        self.features[f"{k}.two_sided_quote"] += 1
                if CONTEXT.intersection(sub):
                    self.features[f"{k}.context"] += 1
        sym = r.get("symbol")
        sym = sym if isinstance(sym, str) else None
        if sym:
            self.symbols[sym if sym in SYMBOLS else "unlisted"] += 1
        if (
            "usd_per_price_unit" in r
            or "usd_per_unit" in r
            or "trade_tick_value" in r
            or "tick_value" in r
        ):
            self.features["conversion_fields_not_yet_calibrated"] += 1
        tagged = "ts_basis" in r or "received_ts_utc" in r
        first_tag = tagged and not self.tagged
        self.tagged |= tagged
        if "action" in r or "retcode" in r or "request_id" in r:
            kind = "event_or_request_shape"
        elif CLOSE.issubset(r):
            kind = "strategy_close_shape"
            if (write_time := zoned(r.get("recorded_utc"))) is not None:
                self.close_lo = min(self.close_lo or write_time, write_time)
                self.close_hi = max(self.close_hi or write_time, write_time)
                self.features["close_with_zoned_write_time"] += 1
            if all(
                number(r[k]) is not None
                for k in (
                    "opened_at",
                    "closed_at",
                    "avg_entry",
                    "exit_price",
                    "total_volume",
                    "net_pnl_usd",
                )
            ):
                self.features["numeric_close_labels_prices_lot_pnl"] += 1
        elif (
            "summary" in r
            or "trades_closed" in r
            or "live_state" in r
            or "open_positions" in r
            or ("orders_submitted" in r and "schema" in r)
        ):
            kind = "summary_or_snapshot_shape"
        elif shape := ohlc(r):
            kind = "ohlc_" + shape
            frame = r.get("timeframe", r.get("tf"))
            tf = (
                {"m1": "M1", "1m": "M1", "m5": "M5", "5m": "M5"}.get(
                    str(frame).lower(), "unspecified"
                )
                if isinstance(frame, str)
                else "unspecified"
            )
            self.features[f"bar_timeframe_{tf}"] += 1
        elif "bid" in r or "ask" in r:
            bid, ask = number(r.get("bid")), number(r.get("ask"))
            if bid is None or ask is None or not 0 < bid <= ask <= 1e12:
                kind = "invalid_or_one_sided_quote"
            else:
                self.kinds["two_sided_quote"] += 1
                t = stamp(r.get("ts"))
                receipt = stamp(r.get("received_ts_utc"))
                if t is None:
                    domain = "missing_or_invalid_chart_ts"
                elif not tagged:
                    domain = "legacy_after_tag" if self.tagged else "legacy_prefix"
                elif receipt is None or r.get("ts_basis") != "mt5_chart":
                    domain = "unverified_clock_fields"
                else:
                    domain = "verified_receipt"
                self.clocks[domain] += 1
                self.example(domain, r)
                if domain == "verified_receipt":
                    if self.utc_first is None:
                        self.utc_first = receipt
                    self.utc_last = receipt
                    if first_tag:
                        self.anchor = receipt
                    if self.window and not self.window[0] <= receipt < self.window[1]:
                        self.features["verified_outside_comparison_window"] += 1
                        self.interrupt()
                        return
                elif domain not in ("legacy_prefix", "legacy_after_tag"):
                    self.interrupt()
                    return
                if self.active != domain or self.symbol != sym:
                    self.interrupt()
                if domain not in self.domains:
                    self.domains[domain] = Coverage()
                self.domains[domain].add(
                    t, receipt if domain == "verified_receipt" else None, bid, ask
                )
                self.active, self.symbol = domain, sym
                return
        else:
            kind = "unclassified_object"
        self.kinds[kind] += 1
        self.example(kind, r)
        self.interrupt()

    def legacy_scope(self):
        if "legacy_prefix" not in self.clocks:
            return None
        if not self.window:
            return "file_order_only_no_reference_window"
        lo, hi = self.window
        if self.anchor is not None and lo <= self.anchor < hi:
            return "before_in_window_marker_not_per_tick_UTC"
        if not self.tagged and hi - lo == 86400:
            return "old_only_full_file_day_not_UTC"
        return "unbounded_for_reference_cutoff"

    def report(self):
        return dict(
            legacy_prefix_scope=self.legacy_scope(),
            record_shapes=dict(self.kinds),
            parse_issues=dict(self.issues),
            field_types=dict(self.fields),
            other_field_types={
                f"extra_{i}": self.extra[k] for i, k in enumerate(sorted(self.extra), 1)
            },
            type_only_examples=self.examples,
            journal_recorded_range_utc=[label(self.close_lo, True), label(self.close_hi, True)]
            if self.close_lo
            else None,
            field_evidence=dict(self.features),
            symbol_field_counts=dict(self.symbols),
            quote_clock_counts=dict(self.clocks),
            first_tag_was_valid_quote_utc=label(self.anchor, True),
            first_valid_receipt_utc=label(self.utc_first, True),
            last_valid_receipt_utc=label(self.utc_last, True),
            verified_coverage_window_utc=[label(v, True) for v in self.window]
            if self.window
            else None,
            coverage={k: c.report() for k, c in self.domains.items()},
        )


@dataclass(frozen=True)
class Item:
    root: int
    path: Path
    relative: Path
    st: os.stat_result
    skip: str | None


def discover(roots, depth):
    files = []
    states = []
    for n, root in enumerate(roots, 1):
        skipped = Counter()
        states.append(dict(id=n, status="listed", not_descended=skipped))

        if root.is_symlink() or not root.is_dir():
            states[-1]["status"] = "missing_or_not_real_directory"
            continue

        def unreadable(_error, state=states[-1]):
            state["status"] = "incomplete_directory_listing"
            state["not_descended"]["unreadable_directory"] += 1

        for base, dirs, names, fd in os.fwalk(root, follow_symlinks=False, onerror=unreadable):
            rel = Path(base).relative_to(root)
            descend = []
            for name in sorted([*dirs, *names]):
                if len(files) >= 20000:
                    raise ValueError("directory census too large; choose narrower log roots")
                try:
                    st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except OSError:
                    skipped["vanished_or_unreadable"] += 1
                    continue
                why = omit(name)
                if stat.S_ISDIR(st.st_mode):
                    if why or len(rel.parts) >= depth:
                        skipped[why or "depth_limit"] += 1
                    else:
                        descend.append(name)
                else:
                    if not stat.S_ISREG(st.st_mode):
                        why = "symlink_or_special"
                    files.append(Item(n, root / rel / name, rel / name, st, why))
            dirs[:] = descend
    return files, states


def safe_open(path, st):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    f = os.fdopen(fd, "rb")
    now = os.fstat(fd)
    if not stat.S_ISREG(now.st_mode) or not os.path.samestat(now, st):
        f.close()
        raise ValueError("rotated_or_not_regular")
    return f


def lines(f, left, digest, profile):
    """Hash *all* selected bytes (including bad/partial rows), bound each line in memory."""
    too_big = False
    while left:
        b = f.readline(min(left, LINE_LIMIT + 1))
        if not b:
            raise ValueError("input_shortened")
        left -= len(b)
        digest.update(b)
        too_big |= len(b) > LINE_LIMIT
        if b.endswith(b"\n"):
            if too_big:
                profile.issue("oversize_line")
            else:
                yield b
            too_big = False
        elif not left:
            profile.issue("unterminated_tail")
        else:
            too_big = True


def json_doc(raw, p):
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError, RecursionError):
        p.issue("malformed_json_document")
        return
    if isinstance(data, dict):
        arrays = [
            k
            for k in ("rows", "ticks", "rates", "bars", "candles", "m1", "m5", "M1", "M5", "data")
            if isinstance(data.get(k), list)
        ]
        if not arrays:
            p.row(data)
            return
        p.schema(data)
        p.example("document_container", data)
        if "schema" in data and "orders_submitted" in data:
            p.features["embedded_in_report_document"] += 1
        for key in arrays:
            p.features["document_array_" + key] += 1
            p.interrupt()
            for row in data[key]:
                p.row(row)
    elif isinstance(data, list):
        for row in data:
            p.row(row)
    else:
        p.issue("non_object_document")


def inspect_file(item, size, window):
    """Inspect the pinned prefix. An unstable input loses its coverage, not just its checksum."""
    p = Profile(window)
    digest = hashlib.sha256()
    suffix = item.path.suffix.lower()
    with safe_open(item.path, item.st) as f:
        initial = os.fstat(f.fileno())
        if initial.st_size < item.st.st_size or (
            initial.st_size == item.st.st_size and initial.st_mtime_ns != item.st.st_mtime_ns
        ):
            raise ValueError("input_changed_since_listing")
        sample = f.read(min(size, 4096)).lstrip()
        f.seek(0)
        if not size:
            fmt = "empty"
        elif sample.startswith((b"\xff\xfe", b"\xfe\xff")):
            return dict(status="metadata_only", reason="utf16_text_requires_adapter"), {}
        elif suffix == ".json":
            fmt = "json_document"
        elif suffix in (".jsonl", ".ndjson"):
            fmt = "json_lines"
        elif suffix in (".csv", ".tsv"):
            fmt = "delimited_text"
        elif sample.startswith(b"{"):
            fmt = (
                "json_lines"
                if b"\n" in sample and sample.split(b"\n", 1)[0].rstrip().endswith(b"}")
                else "json_document"
            )
        elif sample.startswith(b"["):
            fmt = "json_document"
        else:
            return dict(status="metadata_only", reason="unrecognised_format"), {}
        if fmt == "json_document":
            if size > DOC_LIMIT:
                return dict(status="metadata_only", reason="large_json_document"), {}
            raw = f.read(size)
            if len(raw) != size:
                raise ValueError("input_shortened")
            digest.update(raw)
            json_doc(raw, p)
        elif fmt == "delimited_text":
            header = None
            head = sample.splitlines()[0] if sample.splitlines() else b""
            delim = max((",", "\t", ";"), key=lambda s: head.count(s.encode()))
            for raw in lines(f, size, digest, p):
                try:
                    cells = next(
                        csv.reader([raw.decode("utf-8-sig")], delimiter=delim, strict=True)
                    )
                except (csv.Error, UnicodeError, StopIteration):
                    p.issue("malformed_delimited_line")
                    continue
                if header is None:
                    header = [s.strip().strip("<>").lower() for s in cells]
                    if not header or len(set(header)) != len(header):
                        raise ValueError("ambiguous_delimited_header")
                elif len(cells) != len(header):
                    p.issue("column_count_mismatch")
                else:
                    p.row(dict(zip(header, cells, strict=True)))
        elif fmt == "json_lines":
            for raw in lines(f, size, digest, p):
                try:
                    row = json.loads(raw)
                except (ValueError, UnicodeError, RecursionError):
                    p.issue("malformed_json_line")
                    continue
                p.row(row)
        end = item.path.stat(follow_symlinks=False)
        if (
            not os.path.samestat(item.st, end)
            or end.st_size < initial.st_size
            or (end.st_size == initial.st_size and end.st_mtime_ns != initial.st_mtime_ns)
        ):
            raise ValueError("input_changed_while_reading")
    return dict(
        status="inspected",
        format=fmt,
        bytes_inspected=size,
        sha256=digest.hexdigest(),
        **p.report(),
    ), p.extra


def reference(path):
    """Read only previous manifest fields. No I/O paths are ever taken from the report."""
    if path is None:
        return "not_supplied", {}, {}
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode):
            return "not_a_regular_file", {}, {}
        with safe_open(path, st) as f:
            if path.suffix.lower() == ".gz":
                with gzip.GzipFile(fileobj=f) as z:
                    raw = z.read(REPORT_LIMIT + 1)
            else:
                raw = f.read(REPORT_LIMIT + 1)
        if len(raw) > REPORT_LIMIT:
            return "size_limit", {}, {}
        report = json.loads(raw)
        del raw
        days = report.get("separate_days", [report])
        pins = {}
        windows = {}
        if (
            report.get("orders_submitted") != 0
            or not isinstance(days, list)
            or not 1 <= len(days) <= 15
        ):
            raise ValueError("not_a_study")
        for d in days:
            day = date.fromisoformat(d["day_file"])
            start = datetime.combine(day, time.min, timezone.utc).timestamp()
            stop = zoned(d.get("before_utc"))
            if stop is not None and start < stop <= start + 86400:
                windows[day.isoformat()] = (start, stop)
            for name, fact in d["files"].items():
                if name not in JOURNALS and not TAPE.fullmatch(name):
                    continue
                n = fact.get("bytes")
                h = fact.get("sha256")
                if (
                    type(n) is not int
                    or n < 0
                    or not isinstance(h, str)
                    or not re.fullmatch("[a-f0-9]{64}", h)
                ):
                    continue
                if name in pins and pins[name] != (n, h):
                    raise ValueError("inconsistent_fingerprints")
                pins[name] = n, h
        if not pins:
            return "no_input_fingerprints", {}, {}
    except FileNotFoundError:
        return "not_found", {}, {}
    except (
        OSError,
        EOFError,
        zlib.error,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        return "unreadable_or_not_a_study", {}, {}
    return "loaded_manifest_only", pins, windows


def data_use(row, top_level):
    """Descriptive input triage, not a loader, warm engine or statement of profitability."""
    if row["status"] != "inspected":
        return ["not_inspected"]
    kinds = row["record_shapes"]
    h = row["name_hint"]
    flags = []
    if kinds.get("two_sided_quote"):
        if (
            not top_level
            or h["role"] != "daily_tape_name"
            or h["symbol"] == "unlisted"
            or row["format"] != "json_lines"
        ):
            flags.append("quote_file_requires_identity_or_adapter_review")
        elif row["symbol_field_counts"].keys() - {h["symbol"]}:
            flags.append("symbol_field_disagrees_with_daily_name")
        elif not row["coverage"].keys() & {"legacy_prefix", "verified_receipt"}:
            flags.append("no_supported_clock_in_scope")
        else:
            flags.append("daily_quote_input_candidate_not_fill_parity")
    if row["quote_clock_counts"].keys() & {"legacy_prefix", "legacy_after_tag"}:
        flags.append("no_Tehran_attribution_for_legacy_rows")
    if "legacy_after_tag" in row["quote_clock_counts"]:
        flags.append("do_not_splice_old_rows_after_clock_marker")
    if "strategy_close_shape" in kinds:
        flags.append("close_observations_not_continuous_prices")
    if "summary_or_snapshot_shape" in kinds or "event_or_request_shape" in kinds:
        flags.append("not_a_market_tape_on_these_rows")
    if "ohlc_valid" in kinds:
        flags.append("bar_shapes_not_executable_seconds")
    if h["role"] == "daily_tape_name" and not kinds.get("two_sided_quote"):
        flags.append("daily_name_without_two_sided_rows")
    if any(k.endswith(".context") for k in row["field_evidence"]):
        flags.append("context_fields_are_not_OHLC_evidence")
    if row["legacy_prefix_scope"] == "unbounded_for_reference_cutoff":
        flags.append("legacy_prefix_not_admissible_for_reference_cutoff")
    if "conversion_fields_not_yet_calibrated" in row["field_evidence"]:
        flags.append("check_conversion_units_and_pre_period_provenance")
    if row["prior_prefix"] in ("different_prefix", "shorter_than_prior"):
        flags.append("do_not_attribute_prior_results_to_these_bytes")
    return flags or ["no_direct_tick_or_close_input_identified"]


def inspect(roots, depth=1, prior=None, progress=False):
    """All byte lengths fixed before content reads. Separate folders, files, clocks and symbols."""
    resolved = [root.resolve() for root in roots]
    if not 1 <= len(roots) <= 4 or not 0 <= depth <= 3:
        raise ValueError("choose 1..4 log roots and depth 0..3")
    for i, r in enumerate(resolved):
        if r in (Path("/"), Path.home().resolve()) or any(
            r.is_relative_to(q) or q.is_relative_to(r) for q in resolved[:i]
        ):
            raise ValueError("choose distinct, non-overlapping log directories, not home or /")
    status, pins, windows = reference(prior)
    items, states = discover(roots, depth)
    files = []
    local = {}
    comparisons = Counter()
    matched = set()
    overlaps = defaultdict(list)
    by_digest = defaultdict(list)
    for i, item in enumerate(items, 1):
        name = item.path.name
        hint = name_hint(name)
        code = f"F{i:04d}"
        n = item.st.st_size
        pin = pins.get(name) if item.root == 1 and len(item.relative.parts) == 1 else None
        if progress and (i == 1 or i % 25 == 0):
            print(f"Inspecting {i}/{len(items)} ...", file=sys.stderr, flush=True)
        fields = {}
        if item.skip:
            detail = dict(status="metadata_only", reason=item.skip)
        else:
            try:
                detail, fields = inspect_file(
                    item,
                    min(n, pin[0]) if pin else n,
                    windows.get(hint.get("file_day")) if pin else None,
                )
            except OSError:
                detail = dict(status="unreadable_or_changed", reason="file_error")
            except ValueError as exc:
                reason = str(exc)
                detail = dict(
                    status="unreadable_or_changed",
                    reason=reason
                    if reason
                    in {
                        "input_shortened",
                        "input_changed_since_listing",
                        "input_changed_while_reading",
                        "rotated_or_not_regular",
                        "ambiguous_delimited_header",
                    }
                    else "unreadable",
                )
        ext = item.path.suffix.lower()
        row = dict(
            id=code,
            root=item.root,
            name_hint=hint,
            extension=ext if ext in EXTENSIONS else "other",
            bytes_at_listing=n,
            **detail,
        )
        row["prior_prefix"] = "no_comparison"
        if pin:
            matched.add(name)
            if "sha256" not in row:
                check = "not_checked"
            elif n < pin[0]:
                check = "shorter_than_prior"
            elif row["sha256"] != pin[1]:
                check = "different_prefix"
            else:
                check = "same_prefix_now_longer" if n > pin[0] else "same_bytes"
            row.update(prior_prefix=check, prior_bytes=pin[0])
            comparisons[check] += 1
        if hint["role"] != "unrecognised_name" and not item.skip:
            overlaps[str(item.relative)].append(row)
        if row.get("bytes_inspected"):
            by_digest[row["sha256"]].append(code)
        row["data_use"] = data_use(row, len(item.relative.parts) == 1)
        files.append(row)
        local[code] = dict(
            root=item.root, relative=str(item.relative), other_field_names=sorted(fields)
        )
    absent = sorted(pins.keys() - matched)
    if absent:
        comparisons["absent_in_first_root"] = len(absent)
    return dict(
        schema="owner-log-inventory/v1",
        strategies_run=0,
        orders_submitted=0,
        roots=states,
        prior_manifest=dict(
            status=status,
            fingerprinted_files=len(pins),
            comparison_root=1,
            checks=dict(comparisons),
            absent_name_hints=[name_hint(n) for n in absent],
        ),
        files=files,
        identical_nonempty_prefixes=[ids for ids in by_digest.values() if len(ids) > 1],
        same_named_sources=[
            dict(
                files=[r["id"] for r in group],
                comparison="not_compared"
                if any("sha256" not in r for r in group)
                else "identical_inspected_prefixes"
                if len({r["sha256"] for r in group}) == 1
                else "different_inspected_prefixes",
            )
            for group in overlaps.values()
            if len({r["root"] for r in group}) > 1
        ],
    ), local


def display(report):
    print("INSPECTION ONLY | no replay, no MT5, ORDERS=0")
    prior = report["prior_manifest"]
    print(
        f"Prior input manifest: {prior['status']}; root 1 fingerprints={prior['fingerprinted_files']} checks={prior['checks']}"
    )
    for root in report["roots"]:
        rows = [r for r in report["files"] if r["root"] == root["id"]]
        shapes = Counter(k for r in rows for k in r.get("record_shapes", {}))
        reasons = Counter(r["reason"] for r in rows if "reason" in r)
        print(
            f"ROOT {root['id']} {root['status']}: {len(rows)} entries; files containing each shape={dict(shapes)}; not read={dict(reasons)}; directories not scanned={dict(root['not_descended'])}"
        )
    # Show field-level evidence and coverage without dumping many megabytes of input or output.
    shown = set()
    for r in report["files"]:
        for k, shape in r.get("type_only_examples", {}).items():
            if k not in shown:
                shown.add(k)
                print(f"SHAPE {k} (types only) {r['id']}: {json.dumps(shape, sort_keys=True)}")
    # Terminal is a preview only; no symbol allowlist or filename filter in the census.
    displayed = Counter()
    for r in report["files"]:
        h = r["name_hint"]
        for domain, c in r.get("coverage", {}).items():
            n = r["root"]
            displayed[n] += 1
            if displayed[n] <= 16:
                print(
                    f"COVER root={n} {r['id']} {h.get('file_day', '-')} {h.get('symbol', '-')} {domain}: "
                    f"rows={c['rows']} runs(max S1/M1/M5)={c['max_observed_s1_run']}/{c['max_complete_chart_m1_run']}/{c['max_complete_chart_m5_run']}"
                )
    for n, total in displayed.items():
        if total > 16:
            print(
                f"ROOT {n}: showing first 16 of {total} file/domain coverage rows; ALL in inventory."
            )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--logs-dir",
        nargs="+",
        required=True,
        type=Path,
        help="One to four disjoint log directories; first is the original study source",
    )
    ap.add_argument(
        "--depth",
        type=int,
        default=1,
        choices=range(4),
        help="Directory levels below each root; default 1",
    )
    ap.add_argument(
        "--prior-report",
        type=Path,
        help="Optional existing owner-regimes JSON[.gz]; verifies original bytes, does NOT repeat its strategies",
    )
    ap.add_argument(
        "--output-parent",
        type=Path,
        help="Existing directory OUTSIDE the input roots for a new private result directory (default system temp)",
    )
    args = ap.parse_args(argv)
    roots = [p.expanduser() for p in args.logs_dir]
    try:
        parent = (args.output_parent or Path(tempfile.gettempdir())).expanduser().resolve()
        if not parent.is_dir() or any(parent.is_relative_to(p.resolve()) for p in roots):
            raise ValueError("output parent must exist outside all input trees")
        report, local = inspect(
            roots, args.depth, args.prior_report.expanduser() if args.prior_report else None, True
        )
        out = Path(tempfile.mkdtemp(prefix="owner-log-map-", dir=parent))
        index = out / "local-index.json"
        inventory = out / "inventory.json.gz"
        with os.fdopen(
            os.open(index, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8"
        ) as f:
            json.dump(local, f, ensure_ascii=True, indent=2)
        with (
            os.fdopen(os.open(inventory, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f,
            gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z,
        ):
            z.write(
                json.dumps(
                    report, ensure_ascii=True, allow_nan=False, separators=(",", ":")
                ).encode()
            )
    except (OSError, ValueError) as exc:
        ap.exit(2, f"Log inventory: {exc}\n")
    display(report)
    print(f"LOCAL_INDEX (keep private)={index}\nINVENTORY={inventory}")
    return 0 if any(sum(r.get("record_shapes", {}).values()) for r in report["files"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
