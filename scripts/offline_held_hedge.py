#!/usr/bin/env python3
"""Test signed overlays *during matched recorded strategy trades*. No cash TP or ticket-count limit.

Holds the parent and its observed exit event fixed. Not a regeneration of worker signals, a broker
account, or the P/L of the subsequent router path. See docs/HELD-HEDGE-AND-STOP-START-FA.md.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import stat
import sys
import tempfile
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_cash_rearm as tape_io  # noqa: E402

lab = tape_io.lab
PROTOCOL = "held-parent-overlay/v1"
ARMS = ("BASE", "GREEN", "RED", "BOTH")
OFFER_SOURCES = ("JOURNAL_OPEN", "M1_M5")
ENGINES = {
    "M5_EMA_PULLBACK_PRO",
    "M5_SUPERTREND_FLIP",
    "CRYPTO_WAVE_V5",
    "VSNAP6_24H",
    "VSNAP6_24H_VARLOT",
    "SHOCK10_DYN_RUN",
    "MACRO_WAVE_DYN",
    "ZSCORE_MR_24H",
}


@dataclass(frozen=True, slots=True)
class Limits:
    # *Incremental* stress budget. The original parent's initial SL need not be known.
    extra_risk: float = 5.60
    fee: float = 0.0  # round trip USD/lot
    lot_cap: float | None = None  # gross open lot, not signed net

    def __post_init__(self):
        if not (
            0 < self.extra_risk < math.inf
            and 0 <= self.fee < math.inf
            and (self.lot_cap is None or 0 < self.lot_cap < math.inf)
        ):
            raise ValueError(
                "need positive finite extra risk/cap and nonnegative finite round-trip fee"
            )


@dataclass(frozen=True, slots=True)
class Decision:
    side: int  # 0 for doji or disagreement, distinct from unknown/cold
    m5_range: float  # last full closed M5 bid range; not the parent stop or native ATR
    observed: bool = False  # timestamp from another recorded native L1; do not impose M1 direction


def market(rows, observed=None):
    """Segment identities (0=frozen) and first receipts after a new M1 closed. No lookahead."""
    seg = [0] * len(rows)
    epoch = 0
    events = {}
    for i, q, new in tape_io.sim.observed_quotes(rows):
        minute = int(q.ts // 60)
        bucket = minute // 5
        if new:
            epoch += 1
            bars = lab.Candles()
            prev = old_bucket = None
            last_range = None
            hi = low = q.bid
        seg[i] = epoch
        bars.update(q)
        if bucket != old_bucket:
            full = len(bars.closed) == 5 and bars.closed[0].start == (bucket - 1) * 300
            last_range = hi - low if full else None
            hi = low = q.bid
        else:
            hi = max(hi, q.bid)
            low = min(low, q.bid)
        if observed is not None:
            if i in observed:
                events[i] = (
                    Decision(observed[i], last_range, True) if last_range is not None else None
                )
        elif prev is not None and minute != prev:
            events[i] = None
            if last_range is not None and bars.closed:
                side = bars.closed[-1].sign
                events[i] = Decision(side if side == bars.m5 else 0, last_range)
        prev, old_bucket = minute, bucket
    return seg, events


class FxTape:
    """Bid/ask as known at the decision receipt. Don't backfill, even from one second later."""

    def __init__(self, tape):
        self.rows = tape.rows
        self.times = [q.receipt for q in self.rows]  # read_tape already rejects backwards receipts
        self.active = bytearray(len(self.rows))
        for i, _, _ in tape_io.sim.observed_quotes(self.rows):
            self.active[i] = 1

    def at(self, now):
        i = bisect_right(self.times, now) - 1
        return (
            self.rows[i] if i >= 0 and self.active[i] and now - self.times[i] <= lab.GAP else None
        )

    def bid_at(
        self, now
    ):  # the unmodified journal parity check uses its original entry-unit protocol
        q = self.at(now)
        return q.bid if q is not None else None


@dataclass(frozen=True, slots=True)
class Units:
    credit: float
    debit: float

    def dollars(self, gain):
        return gain * (self.credit if gain >= 0 else self.debit)


def asof_units(spec, q, fx):
    if spec.usd_per_unit_override > 0 or spec.currency_profit == "USD":
        u = spec.usd_per_unit_override or spec.contract_size
        return Units(u, u)

    def cross(name):
        return fx[name].at(q.receipt) if name in fx else None

    j = q if spec.symbol == "USDJPY_i" else cross("USDJPY_i")
    if j is None:
        return None
    # Positive JPY buys USD at ask; to cover a JPY debit sell USD at bid.
    pos, neg = spec.contract_size / j.ask, spec.contract_size / j.bid
    if spec.currency_profit == "JPY":
        return Units(pos, neg)
    if spec.currency_profit == "EUR":
        e = cross("EURJPY_i")
        if e is not None:
            return Units(pos * e.bid, neg * e.ask)
    return None


@dataclass(frozen=True, slots=True)
class Ticket:
    side: int
    entry: float
    lot: float
    dist: float
    risk: float
    green: bool
    source_side: int
    source_fill: float

    def gain(self, q):
        return self.side * (q.mark(self.side) - self.entry)

    def net(self, q, units, fee):
        return self.lot * (units.dollars(self.gain(q)) - fee)


@dataclass
class Totals:
    counts: Counter = field(default_factory=Counter)
    sums: Counter = field(default_factory=Counter)
    peaks: Counter = field(default_factory=Counter)

    def merge(self, other):
        self.counts.update(other.counts)
        self.sums.update(other.sums)
        self.peaks |= other.peaks  # nonnegative per-parent maxima, never sum drawdowns across paths

    def row(self):
        counts = (
            "parents",
            "parents_ge30m",
            "offers_green",
            "offers_red",
            "offers_flat",
            "source_disagrees",
            "adds",
            "hedges",
            "fills_ge30m",
            "child_stops",
            "switch_closes",
            "parent_closes",
            "child_wins",
            "child_losses",
            "budget_veto",
            "lot_veto",
            "neutral_veto",
            "spread_veto",
        )
        pnl = (
            "journal_net",
            "base_net",
            "add_net",
            "hedge_net",
            "joint_net",
            "delta_net",
            "source_side_same_turnover_net",
            "delta_vs_source_same_turnover",
            "delta_stress",
            "joint_stress",
        )
        return (
            {k: self.counts[k] for k in counts}
            | {k: lab.money(self.sums[k]) for k in pnl}
            | {
                k: round(self.peaks[k], 6)
                for k in (
                    "peak_tickets",
                    "peak_gross_lots",
                    "peak_abs_net_lots",
                    "peak_extra_reserved",
                    "worst_parent_dd",
                    "worst_joint_dd",
                )
            }
        )


class Book:
    def __init__(self, arm, w, spec, lim):
        self.arm, self.side, self.parent_lot, self.lim = arm, w.side, w.lot, lim
        self.lot = round(math.ceil(spec.volume_min / spec.volume_step - 1e-9) * spec.volume_step, 8)
        self.cap = lim.lot_cap or math.inf
        self.tickets = []
        self.r = Totals()
        self.real = 0.0
        self.peak = self.base_peak = 0.0

    def close(self, t, q, units, why):
        pnl = t.net(q, units, self.lim.fee)
        self.real += pnl
        self.r.counts[why] += 1
        self.r.counts.update(
            child_wins=int(lab.money(pnl) > 0), child_losses=int(lab.money(pnl) < 0)
        )
        self.r.sums["add_net" if t.green else "hedge_net"] += pnl
        # Equal-lot, identical entry & exit QUOTES control. It borrows this exit clock;
        # NOT a free-running strategy or an assertion the other side survived its own stop.
        src_net = t.lot * (
            units.dollars(t.source_side * (q.mark(t.source_side) - t.source_fill)) - self.lim.fee
        )
        self.r.sums["source_side_same_turnover_net"] += src_net
        self.r.sums["delta_vs_source_same_turnover"] += pnl - src_net

    def mark(self, q, base, units):
        eq = base + self.real + sum(t.net(q, units, self.lim.fee) for t in self.tickets)
        self.peak = max(self.peak, eq)
        self.base_peak = max(self.base_peak, base)
        p = self.r.peaks
        p["worst_joint_dd"] = max(p["worst_joint_dd"], self.peak - eq)
        p["worst_parent_dd"] = max(p["worst_parent_dd"], self.base_peak - base)
        p["peak_tickets"] = max(p["peak_tickets"], 1 + len(self.tickets))
        p["peak_gross_lots"] = max(
            p["peak_gross_lots"], self.parent_lot + len(self.tickets) * self.lot
        )
        exposure = self.parent_lot * self.side + sum(t.lot * t.side for t in self.tickets)
        p["peak_abs_net_lots"] = max(p["peak_abs_net_lots"], abs(exposure))

    def step(self, q, base, d, units, age, *, parent_exit=False):
        keep = []
        for t in self.tickets:
            if t.gain(q) <= -t.dist:
                self.close(
                    t, q, units, "child_stops"
                )  # fill at observed bid/ask, even through stop
            elif parent_exit:
                self.close(t, q, units, "parent_closes")
            else:
                keep.append(t)
        self.tickets = keep
        self.mark(q, base, units)
        if parent_exit or d is None or not d.side:
            return
        flat = abs(base) < 1e-9
        green = base > 0
        side = self.side if green else -self.side
        self.r.counts["offers_flat" if flat else "offers_green" if green else "offers_red"] += 1
        self.r.counts["source_disagrees"] += int(not flat and side != d.side)
        if self.arm == "BASE" or flat:
            return
        if not d.observed and d.side != side:
            return  # fresh closed M1 confirmed by last closed M5, not just the entry spread
        keep = []
        for t in self.tickets:
            if t.side != side:
                self.close(t, q, units, "switch_closes")
            else:
                keep.append(t)
        self.tickets = keep
        if (green and self.arm == "RED") or (not green and self.arm == "GREEN"):
            return
        lot = self.lot
        # Do not call an oversized reversal a hedge. Existing children are now all this role.
        if not green and (len(keep) + 1) * lot > self.parent_lot + 1e-9:
            self.r.counts["neutral_veto"] += 1
            return
        if self.parent_lot + (1 + len(keep)) * lot > self.cap + 1e-9:
            self.r.counts["lot_veto"] += 1
            return
        if q.spread <= 0:
            self.r.counts["spread_veto"] += 1
            return
        dist = max(1.6 * d.m5_range, 3 * q.spread)
        stress = q.spread * units.debit * lot
        risk = (dist * units.debit + self.lim.fee) * lot + stress
        reserved = risk + sum(t.risk for t in keep)
        if reserved > self.lim.extra_risk + 1e-9:
            self.r.counts["budget_veto"] += 1
            return
        self.tickets.append(
            Ticket(side, q.fill(side), lot, dist, risk, green, d.side, q.fill(d.side))
        )
        self.r.peaks["peak_extra_reserved"] = max(self.r.peaks["peak_extra_reserved"], reserved)
        self.r.counts["adds" if green else "hedges"] += 1
        self.r.counts["fills_ge30m"] += int(age >= 1800)
        self.r.sums["child_stress_cost"] += stress
        self.mark(q, base, units)


def replay(w, tape, spec, fx, lim, path, seg, events):
    lo, hi, _ = path
    if hi <= lo:
        return "no_held_interval"
    if not seg[lo] or seg[lo] != seg[hi]:
        return "freeze_or_discontinuity"
    books = {a: Book(a, w, spec, lim) for a in ARMS}
    first = tape.rows[lo]
    entry = first.fill(w.side)
    for i in range(lo, hi + 1):
        q = tape.rows[i]
        age = q.receipt - first.receipt
        units = asof_units(spec, q, fx)
        if units is None:
            return "missing_mark_fx"
        if i == lo:
            stress = first.spread * units.debit * w.lot
        parent_gross = units.dollars(w.side * (q.mark(w.side) - entry)) * w.lot
        if i == hi and abs(parent_gross - w.pnl) > max(0.02, 0.01 * abs(w.pnl)):
            return "exit FX baseline mismatch"
        parent_net = parent_gross - lim.fee * w.lot
        d = None
        if lo < i < hi and i in events:
            d = events[i]
            if d is None:
                return "missing_closed_history"  # not a zero-return opportunity
        for b in books.values():
            b.step(q, parent_net, d, units, age, parent_exit=i == hi)
    for b in books.values():
        r = b.r
        r.counts.update(parents=1, parents_ge30m=int(age >= 1800))
        r.sums.update(
            journal_net=w.pnl,
            base_net=parent_net,
            joint_net=parent_net + b.real,
            delta_net=b.real,
            delta_stress=b.real - r.sums["child_stress_cost"],
            joint_stress=parent_net + b.real - stress - r.sums["child_stress_cost"],
        )
    return {a: b.r for a, b in books.items()}


@dataclass
class JournalFD:
    """Adapter for the pinned read_journal API: parse the checked descriptor, never reopen a name."""

    name: str
    src: object

    def open(self, mode):
        assert mode == "rb"
        return nullcontext(self.src)


def journal(p, st, start, until, manifest):
    meta = Counter()
    with tape_io.inv.safe_open(p, st) as src:
        waves = lab.read_journal(JournalFD(p.name, src), st.st_size, start, until, meta)
        for end in (os.fstat(src.fileno()), p.lstat()):
            if not os.path.samestat(st, end) or (st.st_size, st.st_mtime_ns) != (
                end.st_size,
                end.st_mtime_ns,
            ):
                raise ValueError(f"{p.name} changed; use a stable recording")
    manifest[p.name] = dict(bytes=st.st_size, sha256=meta["sha256"])
    return waves, {
        k: meta[k]
        for k in (
            "malformed",
            "invalid_day_row",
            "unverified_recorded_utc",
            "conflicting_keys",
            "duplicate_key",
            "partial_tail",
        )
    }


def administrative(w):
    return w.reason.startswith("eof") or w.reason in {
        "daily_loss_halt",
        "sl_too_close_to_market",
        "broker_open_rejected",
        "studio_paper_close",
        "market_freeze_halt",
    }


def observed_starts(ws, tape, spec):
    """Identify an observed L1 by its opening stamp/side/price, NOT its ultimate return.

    A finalized simple row gives an auditable first fill. A multileg average,
    a tied timestamp, or an unknown entry isn't an opportunity at price zero.
    """
    signals, issues = {}, {}
    for u in ws:
        i = tape.index.get(round(u.opened, 3), -1)
        if (
            not u.simple
            or not u.named_engine
            or u.reason in {"sl_too_close_to_market", "broker_open_rejected", "daily_loss_halt"}
        ):
            err = "unverified_sibling_l1"
        elif i < 0 or abs(u.entry - tape.rows[i].fill(u.side)) > 0.51 * 10**-spec.digits + 1e-9:
            err = "unmatched_sibling_open"
        elif tape.rows[i].receipt > u.recorded + 1.1:
            err = "inconsistent_sibling_receipt"
        elif i in signals:
            err = "tied_sibling_opens"
        else:
            signals[i] = u.side
            continue
        issues[round(u.opened, 3)] = err
    return signals, issues


def candidates(ws):
    """Never use a nested child again as a new primary bet. Equal timestamps lack an order."""
    prior_end = -1.0
    for ts, group in groupby(sorted(ws, key=lambda w: w.opened), key=lambda w: round(w.opened, 3)):
        peers = list(group)
        why = (
            "nested_or_tied_entry"
            if ts < prior_end or len(peers) > 1
            else "same_stamp_handoff_unknown"
            if ts == prior_end
            else None
        )
        for w in peers:
            yield w, why
        prior_end = max(prior_end, max(round(w.closed, 3) for w in peers))


def study(root, day, cutoff, symbols, lim, offers="JOURNAL_OPEN"):
    if offers not in OFFER_SOURCES:
        raise ValueError("unknown offer stream")
    if date(2026, 12, 7) <= day <= date(2026, 12, 11):
        raise ValueError("Dec 7–11 reserved for separate holdout")
    start = datetime.combine(day, time.min, timezone.utc)
    until = datetime.combine(day, cutoff, timezone.utc) if cutoff else start + timedelta(days=1)
    if until <= start or not root.is_dir():
        raise ValueError("need non-empty window and one stable logs directory")
    names = sorted(set(symbols))
    fx_names = set()
    for s in names:
        spec = lab.DEFAULT_ALPARI_SPECS[s]
        if not spec.usd_per_unit_override and s != "USDJPY_i":
            fx_names.update(
                {"JPY": tape_io.FX[:1], "EUR": tape_io.FX}.get(spec.currency_profit, ())
            )
    pins = tape_io.pin_day(root, day, sorted(set(names) | fx_names))
    manifest = {}
    by = defaultdict(list)
    jmeta = {}
    jpins = {}

    def venue(s):
        return "GOLD_SHADOW" if s == lab.GOLD else "PAPER"

    for v, n in zip(("GOLD_SHADOW", "PAPER"), lab.JOURNALS, strict=True):
        if v not in {venue(s) for s in names}:
            continue
        p = root / n
        try:
            st = p.lstat()
        except FileNotFoundError:
            jmeta[v] = dict(status="missing_journal")
            continue
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"not a regular journal: {n}")
        jpins[v] = (p, st)
    for v, (p, st) in jpins.items():
        waves, quality = journal(p, st, start.timestamp(), until.timestamp(), manifest)
        jmeta[v] = dict(status="read" if st.st_size else "empty_journal", **quality)
        for w in waves:
            by[w.symbol].append(w)

    def read(s):
        stamps = {round(t, 3) for w in by[s] for t in (w.opened, w.closed)}
        return tape_io.read_tape(
            pins.get(s), s, start.timestamp(), until.timestamp(), manifest, endpoints=stamps
        )

    cached = {s: read(s) for s in fx_names}
    fx = {s: FxTape(t) for s, (t, err) in cached.items() if not err}
    coverage = []
    groups = defaultdict(Totals)
    venue_totals = defaultdict(Totals)
    long_hold = defaultdict(Totals)
    m5_roots = defaultdict(Totals)
    for s in names:
        v = venue(s)
        ws = by[s]
        excluded = Counter()
        ok = 0
        included_net = 0.0
        later_opposite = None
        n_opens = 0
        spec = lab.DEFAULT_ALPARI_SPECS[s]
        t, err = cached[s] if s in cached else read(s)
        if jmeta[v]["status"] != "read":
            status = jmeta[v]["status"]
        elif err:
            status = err
        elif not ws:
            status = "no_in_window_journal_parents"
        else:
            observed, issues = (
                observed_starts(ws, t, spec) if offers == "JOURNAL_OPEN" else (None, {})
            )
            seg, signals = market(t.rows, observed)
            issue_stamps = sorted(issues)
            # Descriptive followups on this symbol's closed journal. Require a paired
            # receipt gap; later opposite trades are NOT credited to an inside hedge.
            following = lab.native_followups(ws, t, details=True)["rows"]
            later_opposite = sum(
                x.get("paired_receipt_gap_s") is not None and not x["same_side"] for x in following
            )
            for w, why in candidates(ws):
                if why is not None:
                    excluded[why] += 1
                    continue
                if (
                    not w.named_engine
                    or w.engine == "UNKNOWN"
                    or w.reason in {"ambiguous", "unknown"}
                ):
                    excluded["unattributed_parent"] += 1
                    continue
                if administrative(w):
                    excluded["administrative_or_rejected"] += 1
                    continue
                k = bisect_right(issue_stamps, round(w.opened, 3))
                if k < len(issue_stamps) and issue_stamps[k] < round(w.closed, 3):
                    excluded[issues[issue_stamps[k]]] += 1
                    continue
                path = lab.matched_path(w, t, spec, fx)
                res = (
                    path
                    if isinstance(path, str)
                    else replay(w, t, spec, fx, lim, path, seg, signals)
                )
                if isinstance(res, str):
                    excluded[res] += 1
                    continue
                ok += 1
                included_net += w.pnl
                n_opens += sum(
                    res["BASE"].counts[k] for k in ("offers_green", "offers_red", "offers_flat")
                )
                eng = w.engine if w.engine in ENGINES else "OTHER_OR_UNKNOWN"
                for arm, r in res.items():
                    groups[v, s, eng, arm].merge(r)
                    venue_totals[v, arm].merge(r)
                    if eng == "M5_EMA_PULLBACK_PRO":
                        m5_roots[v, arm].merge(r)
                    if r.counts["parents_ge30m"]:
                        long_hold[v, arm].merge(r)  # descriptive after the run, never an entry gate
            status = (
                ("paired_with_offers" if n_opens else "paired_no_offers")
                if ok
                else "no_evaluable_parent"
            )
        if ws and not ok and not excluded:
            excluded[status] = len(ws)
        coverage.append(
            dict(
                venue=v,
                symbol=s,
                status=status,
                journal_parents=len(ws),
                evaluable=ok,
                eligible_stream_events=n_opens if ok else None,
                observed_postclose_opposite_paired=later_opposite,
                excluded_journal_net=lab.money(sum(w.pnl for w in ws) - included_net)
                if ws
                else None,
                excluded=dict(excluded),
            )
        )
    return dict(
        protocol=PROTOCOL,
        offers=offers,
        day=day.isoformat(),
        before_utc=until.isoformat(),
        fee_per_lot=lim.fee,
        extra_risk_usd=lim.extra_risk,
        max_gross_lot=lim.lot_cap,
        journal_quality=jmeta,
        coverage=coverage,
        rows=[
            dict(venue=v, symbol=s, engine=e, arm=a) | r.row()
            for (v, s, e, a), r in sorted(groups.items())
        ],
        m5_parent=[dict(venue=v, arm=a) | r.row() for (v, a), r in sorted(m5_roots.items())],
        held_ge30m=[dict(venue=v, arm=a) | r.row() for (v, a), r in sorted(long_hold.items())],
        totals=[dict(venue=v, arm=a) | r.row() for (v, a), r in sorted(venue_totals.items())],
    ), manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--logs-dir", type=Path, required=True)
    p.add_argument("--day", type=date.fromisoformat, required=True)
    p.add_argument("--before-utc", type=lambda x: datetime.strptime(x, "%H:%M:%S").time())
    p.add_argument(
        "--symbols",
        nargs="+",
        choices=sorted(lab.DEFAULT_ALPARI_SPECS),
        default=sorted(lab.DEFAULT_ALPARI_SPECS),
    )
    p.add_argument("--fee-per-lot", type=float, default=0.0)
    p.add_argument(
        "--offers",
        choices=OFFER_SOURCES,
        default="JOURNAL_OPEN",
        help="Actual recorded sibling entry instants (primary) or a separate hypothetical M1/M5 offer stream",
    )
    p.add_argument("--extra-risk-usd", type=float, default=5.60)
    p.add_argument("--max-gross-lot", type=float)
    a = p.parse_args(argv)
    try:
        root = a.logs_dir.expanduser().resolve(strict=True)
        tmp = Path(os.environ.get("TMPDIR") or "/tmp").resolve(strict=True)
        if tmp.is_relative_to(root):
            raise ValueError("scratch must be outside input tree")
        report, manifest = study(
            root,
            a.day,
            a.before_utc,
            a.symbols,
            Limits(a.extra_risk_usd, a.fee_per_lot, a.max_gross_lot),
            a.offers,
        )
        out = Path(tempfile.mkdtemp(dir=tmp, prefix="held-hedge."))
        for n, contents in [
            ("summary.json", report),
            (
                "private-inputs.json",
                dict(revision=os.environ.get("RESEARCH_REV"), protocol=PROTOCOL, files=manifest),
            ),
        ]:
            with (out / n).open("x", encoding="utf-8") as f:
                os.fchmod(f.fileno(), 0o600)
                json.dump(contents, f, indent=2, sort_keys=True, allow_nan=False)
                f.write("\n")
    except (OSError, ValueError, OverflowError) as exc:
        p.exit(2, f"Offline held-parent overlay: {exc}\n")
    print(f"SUMMARY={out}/summary.json", file=sys.stderr)
    print("BEGIN HELD_HEDGE", PROTOCOL)
    print(
        "WINDOW",
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in ("rows", "totals", "coverage", "held_ge30m", "m5_parent")
            },
            sort_keys=True,
        ),
    )
    for row in report["coverage"]:
        print("COVER", json.dumps(row, sort_keys=True))
    for row in report["totals"]:
        print("TOTAL", json.dumps(row, sort_keys=True))
    for row in report["m5_parent"]:
        print("M5_PARENT", json.dumps(row, sort_keys=True))
    for row in report["held_ge30m"]:
        print("HELD_GE30M", json.dumps(row, sort_keys=True))
    print("END HELD_HEDGE")
    return 0 if report["totals"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
