"""Inputs for the historical native replay: one root, frozen byte prefixes, original append order.

A legacy row has no UTC instant. Never join such rows across symbols. No bars, quotes or
seconds are synthesized in gaps. A file can have an old prefix followed by tagged receipts.
"""

from __future__ import annotations

import gzip
import json
import os
import re
from array import array
from bisect import bisect_left
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, time, timezone

import offline_cash_rearm as tape_io
from capture_native_shadow import fx_units
from read_native_shadow import GAP

VERIFIED = "VERIFIED_RECEIPT"
LEGACY = "LEGACY_CHART_ONLY"
FX = ("USDJPY_i", "EURJPY_i")
# Only historical file-days in (or before) the owner inventory. No path to the T2 holdout.
LAST_DAY = date(2026, 12, 3)


@dataclass(frozen=True, slots=True)
class Sample:
    ts: float
    utc: float | None
    bid: float
    ask: float
    age: float
    segment: int
    recorded_bias: int | None

    @property
    def domain(self):
        return LEGACY if self.utc is None else VERIFIED


def inventory_prefixes(path, names):
    """Content pins from the owner's original inventory, not paths or clock hints to follow."""
    with tape_io.inv.safe_open(path, path.lstat()) as src, gzip.GzipFile(fileobj=src) as gz:
        raw = gz.read(tape_io.inv.REPORT_LIMIT + 1)
    if len(raw) > tape_io.inv.REPORT_LIMIT:
        raise ValueError("inventory too large")
    doc = json.loads(raw)
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != "owner-log-inventory/v1"
        or not isinstance(doc.get("files"), list)
    ):
        raise ValueError("expected the original inventory.json.gz, not the public summaries")
    out = {}
    for r in doc["files"]:
        if not isinstance(r, dict) or r.get("root") != 1 or r.get("status") != "inspected":
            continue
        hint = r.get("name_hint", {})
        if not isinstance(hint, dict):
            continue
        name = hint.get("basename")
        if hint.get("role") != "daily_tape_name" or name not in names:
            continue
        n, h = r.get("bytes_inspected"), r.get("sha256")
        if (
            name in out
            or type(n) is not int
            or n < 0
            or not isinstance(h, str)
            or not re.fullmatch("[0-9a-f]{64}", h)
        ):
            raise ValueError("invalid or ambiguous daily prefix in root 1 inventory")
        out[name] = (n, h)
    if not out:
        raise ValueError("no matching root 1 daily prefixes in inventory")
    return out


def samples(pin, day, symbol, meta, fingerprint=None, *, legacy_after=None):
    if day > LAST_DAY:
        raise ValueError("file-day outside historical study")
    p, st = pin
    size = fingerprint[0] if fingerprint is not None else st.st_size
    if size > st.st_size:
        raise ValueError(f"{p.name} shorter than inventoried prefix")
    start = datetime.combine(day, time.min, timezone.utc).timestamp()
    prev = None
    high_chart = high_time = -1.0
    tagged = frozen = False
    changed = chart_changed = 0.0
    seg = 0

    def check(now):
        if (
            not os.path.samestat(st, now)
            or now.st_size < st.st_size
            or (now.st_size == st.st_size and now.st_mtime_ns != st.st_mtime_ns)
        ):
            raise ValueError(f"{p.name} rotated, shortened or edited; use a stable copy")

    with tape_io.inv.safe_open(p, st) as src:
        check(os.fstat(src.fileno()))
        for r in tape_io.lab.prefix_rows(p, size, meta, source=src):
            if not r:  # prefix_rows marks a malformed/empty record with an empty dict
                meta["bad_quote_or_clock"] += 1
                meta["bad_in_tagged_section"] += int(tagged)
                prev = None
                continue
            if r.get("symbol", symbol) != symbol:
                raise ValueError(f"conflicting symbol in {p.name}")
            new = "received_ts_utc" in r or "ts_basis" in r
            if new and not tagged:
                prev = None
                high_chart = high_time = -1.0
                tagged = True
            try:
                if new:
                    u = tape_io.lab.number(r["received_ts_utc"])
                    if r.get("ts_basis") != "mt5_chart" or not start <= u < start + 86400:
                        raise ValueError
                elif tagged:
                    meta["untagged_after_tag"] += 1
                    prev = None
                    continue
                else:
                    u = None
                ts, b, a = (tape_io.lab.number(r[k]) for k in ("ts", "bid", "ask"))
                # Loose chart date sanity check, NOT an inferred chart -> UTC offset.
                if a == b:
                    meta["zero_spread"] += 1
                    meta["bad_in_tagged_section"] += int(tagged)
                    prev = None
                    continue
                if not (start - 86400 <= ts < start + 2 * 86400 and 0 < b <= a <= 1e12):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError):
                meta["bad_quote_or_clock"] += 1
                meta["bad_in_tagged_section"] += int(tagged)
                prev = None
                continue
            if u is None and legacy_after is not None and ts <= legacy_after:
                # Unzoned duplicate/ambiguous interval in adjacent files: never pool it twice.
                meta["legacy_overlap_prior_file"] += 1
                prev = None
                continue
            now = ts if u is None else u
            key = (ts, now, b, a)
            if ts < high_chart or now < high_time:
                meta["rewound_quotes"] += 1
                if new and now < high_time:
                    meta["rewound_receipt"] += 1
                prev = None
                continue  # no sorting and no reuse of an overlapping interval
            if key == prev:
                meta["duplicate_quote"] += 1
                continue
            high_chart, high_time = ts, now
            cut = prev is None or ts - prev[0] > GAP or now - prev[1] > GAP
            if prev is not None and cut:
                meta["gap_over_30s"] += 1
            if cut or (b, a) != prev[2:]:
                changed, chart_changed = now, ts
            age = max(now - changed, ts - chart_changed)
            prev = key
            if age >= 300:
                meta["frozen_rows"] += 1
                frozen = True
                continue
            if cut or frozen:
                seg += 1
                frozen = False
            ctx = r.get("m1")
            bias = ctx.get("bias") if isinstance(ctx, dict) else None
            if type(bias) is not int or bias not in (-1, 0, 1):
                bias = None
            yield Sample(ts, u, b, a, age, seg, bias)
        check(os.fstat(src.fileno()))
        check(p.lstat())  # append-only growth allowed; never follow the tail
        if fingerprint is not None and meta["sha256"] != fingerprint[1]:
            raise ValueError(f"{p.name} differs from inventoried prefix")


class BidMinutes:
    """Only complete past *observed* minutes, starting on a clean M5 boundary."""

    def __init__(self, first_ts):
        self.start = (int(first_ts // 300) + int(first_ts % 300 != 0)) * 300
        self.cur = None
        self.closed = deque(maxlen=120)
        self.total = 0

    def update(self, ts, bid):
        if ts < self.start:
            return False
        m = int(ts // 60) * 60
        if self.cur and self.cur[0] == m:
            self.cur[2] = max(self.cur[2], bid)
            self.cur[3] = min(self.cur[3], bid)
            self.cur[4] = bid
            return False
        if self.cur:
            if m != self.cur[0] + 60:
                raise ValueError("non-contiguous M1 in continuous segment")
            self.closed.append(self.cur)
            self.total += 1
        self.cur = [m, bid, bid, bid, bid]  # no invented volume
        return bool(self.closed)


class PriorRates:
    """Two-sided FX, strictly earlier receipts from the same file-day. No same-ms tie lookahead."""

    def __init__(self, quotes):
        self.times, self.bids, self.asks, self.changed = (array("d") for _ in range(4))
        for q in quotes:
            if q.utc is None:
                continue
            if self.times and self.times[-1] == q.utc:
                if self.bids[-1] != q.bid or self.asks[-1] != q.ask:
                    self.bids[-1] = 0  # conflicting quotes in one receipt instant
                continue
            self.times.append(q.utc)
            self.bids.append(q.bid)
            self.asks.append(q.ask)
            self.changed.append(q.utc - q.age)

    def at(self, utc):
        i = bisect_left(self.times, utc) - 1
        if i >= 0 and self.bids[i] and utc - self.changed[i] <= GAP:
            return {"bid": self.bids[i], "ask": self.asks[i]}
        return None


def units(symbol, econ, q, rates):
    quotes = {}
    if econ["ccy"] != "USD":
        if q.utc is not None:
            for name, idx in rates.items():
                if rate := idx.at(q.utc):
                    quotes[name] = rate
        # The current instrument can itself be the conversion (not a legacy cross-symbol join).
        if q.age <= GAP:
            quotes[symbol] = {"bid": q.bid, "ask": q.ask}
        else:
            quotes.pop(symbol, None)
    return fx_units(econ, quotes, fresh=quotes.keys(), evidence={})
