#!/usr/bin/env python3
"""Paired one- vs two-position M1/M5 books on one verified symbol tape. Offline; no orders."""

from __future__ import annotations

import csv
import sys
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_cash_rearm as cash  # noqa: E402

PROTOCOL = "owner-symbol-overlap/v1"
money = cash.lab.money


@dataclass(slots=True)
class Tag:
    risk: float  # reserve the original stressed loss in USD until this ticket leaves the book
    overlap: bool  # true if ANOTHER position survived exit processing on this fill quote
    only: bool = False  # attribution below is set AFTER both books decide
    control_full: bool = False


@dataclass(slots=True)
class Outcomes:
    closed: int = 0
    censored: int = 0
    net: float = 0.0
    end_mark: float = 0.0
    cost: float = 0.0

    def record(self, pos, q, fee, boundary):
        _, pnl = pos.value(q, fee)
        self.cost += pos.view.stress
        if boundary:
            self.censored += 1
            self.end_mark += pnl
        else:
            self.closed += 1
            self.net += pnl

    @property
    def entries(self):
        return self.closed + self.censored

    @property
    def stress(self):
        return self.net + self.end_mark - self.cost


LEVELS = (
    "entries",
    "closed",
    "censored",
    "net",
    "end_mark",
    "marked",
    "stress",
    "gross_loss",
    "dd",
)


class Book:
    """One symbol, one target, one capacity. Slots are independent tickets, not basket legs."""

    def __init__(self, capacity, spec, costs, target, entry_bars):
        self.slots = [
            cash.Arm(spec, costs, fresh=False, target=target, entry_bars=entry_bars)
            for _ in range(capacity)
        ]
        self.fee = costs.fee
        self.tags: dict[int, Tag] = {}  # original accepted quote index; at most `capacity` live
        self.overlaps, self.only, self.control_full = Outcomes(), Outcomes(), Outcomes()
        self.opposite = self.rearm_same_m1 = 0
        self.peak_open = 0
        self.peak_lot = self.peak_risk = self.double_seconds = 0.0
        self.dd = self.seg_peak = 0.0
        self.previous_receipt = self.rearm_from = self.entry_frame = None
        self.vetoes = Counter()
        self.last_veto = {}  # diagnostics count distinct M1s per reason, not repeated ticks

    def mark_equity(self, q):
        # Mark ALL positions at the same quote. Per-slot DDs cannot be added together.
        equity = sum(
            s.stats.seg_bank + (s.pos.value(q, self.fee)[1] if s.pos else 0.0) for s in self.slots
        )
        self.seg_peak = max(self.seg_peak, equity)
        self.dd = max(self.dd, self.seg_peak - equity)

    def finish(self, pos, q, *, boundary):
        tag = self.tags.pop(pos.index)
        for keep, ledger in (
            (tag.overlap, self.overlaps),
            (tag.only, self.only),
            (tag.control_full, self.control_full),
        ):
            if keep:
                ledger.record(pos, q, self.fee, boundary)

    def refuse(self, reason, minute):
        if self.last_veto.get(reason) != minute:
            self.vetoes[reason] += 1
            self.last_veto[reason] = minute
        return reason

    def step(self, i, q, f, roll, offer):
        if self.previous_receipt is not None and len(self.tags) == 2:
            self.double_seconds += q.receipt - self.previous_receipt
        self.previous_receipt = q.receipt
        for s in self.slots:
            pos = s.pos
            if pos is not None and s.manage(i, q, f, roll) is not None:
                self.finish(pos, q, boundary=False)
                self.rearm_from = q.receipt
        self.mark_equity(q)
        if offer is None or (self.rearm_from is not None and q.receipt < self.rearm_from + 1.0):
            return "ineligible"
        n = len(self.tags)
        # To grow an occupied book we need new evidence OR a real exit since its
        # last fill. A release rearms ROLL even if the other position survives.
        # One old M1 without either event must not generate a clone every tick.
        same_m1 = bool(n and f.last == self.entry_frame)
        if same_m1 and self.rearm_from is None:
            return "same_signal"
        template = self.slots[0]
        lots = (n + 1) * template.lot  # gross, no credit for opposite sides or locked profit
        risk = offer.risk + sum(tag.risk for tag in self.tags.values())
        if lots > template.cap + 1e-9:
            return self.refuse("lots", f.last)
        if risk > cash.owner.BUDGET + 1e-9:
            return self.refuse("risk", f.last)
        if n == len(self.slots):
            return self.refuse("full", f.last)  # capacity alone refused this qualified offer

        self.opposite += int(any(s.pos and s.pos.side != offer.side for s in self.slots))
        slot = next(s for s in self.slots if s.pos is None)
        slot.enter(i, q, f, offer)
        self.tags[i] = Tag(offer.risk, overlap=bool(n))
        self.entry_frame = f.last
        self.rearm_same_m1 += int(same_m1)
        self.rearm_from = None  # consume the release; at most one order per quote
        self.peak_open = max(self.peak_open, n + 1)
        self.peak_lot = max(self.peak_lot, lots)
        self.peak_risk = max(self.peak_risk, risk)
        self.mark_equity(q)  # new spread and entire fee on this quote
        return "filled"

    def end(self, i, q):
        for s in self.slots:
            if s.pos:
                self.finish(s.pos, q, boundary=True)
            s.end(i, q)
        self.seg_peak = 0.0
        self.previous_receipt = self.rearm_from = self.entry_frame = None
        self.last_veto.clear()

    def levels(self):
        stats = [s.stats for s in self.slots]
        net = sum(s.net for s in stats)
        end = sum(s.end_mark for s in stats)
        return dict(
            entries=sum(s.closes["entries"] for s in stats),
            closed=sum(s.closes["closed"] for s in stats),
            censored=sum(s.closes["censored"] for s in stats),
            net=money(net),
            end_mark=money(end),
            marked=money(net + end),
            stress=money(net + end - sum(s.closed_cost + s.cens_cost for s in stats)),
            gross_loss=money(sum(s.loss for s in stats)),
            dd=money(self.dd),
        )


class Pair:
    def __init__(self, spec, costs, target, entry_bars):
        self.target = target
        self.one = Book(1, spec, costs, target, entry_bars)
        self.two = Book(2, spec, costs, target, entry_bars)

    def step(self, i, q, f, roll, unit):
        # offer() consults only fixed specs/costs and *current* observable prices/frame.
        offer = self.one.slots[0].offer(q, f, unit)
        a = self.one.step(i, q, f, roll, offer)
        b = self.two.step(i, q, f, roll, offer)
        # Read both decisions only for attribution. Never create fills from the other book.
        if a == "filled" and b != "filled":
            self.one.tags[i].only = True
        if b == "filled" and a != "filled":
            self.two.tags[i].only = True
            self.two.tags[i].control_full = a == "full"

    def end(self, i, q):
        self.one.end(i, q)
        self.two.end(i, q)

    def summary(self):
        one, two = self.one, self.two
        a, b = one.levels(), two.levels()
        overlap = two.overlaps
        return (
            dict(tp_usd=self.target)
            | {f"one_{k}": v for k, v in a.items()}
            | {f"two_{k}": v for k, v in b.items()}
            | {f"delta_{k}": money(b[k] - a[k]) for k in ("net", "marked", "stress", "dd")}
            | dict(
                overlap_entries=overlap.entries,
                overlap_opposite=two.opposite,
                overlap_rearm_same_m1=two.rearm_same_m1,
                overlap_closed=overlap.closed,
                overlap_censored=overlap.censored,
                overlap_net=money(overlap.net),
                overlap_end_mark=money(overlap.end_mark),
                overlap_stress=money(overlap.stress),
                one_full_m1=one.vetoes["full"],
                filled_on_one_full=two.control_full.entries,
                on_one_full_net=money(two.control_full.net),
                on_one_full_stress=money(two.control_full.stress),
                one_only=one.only.entries,
                two_only=two.only.entries,
                one_only_stress=money(one.only.stress),
                two_only_stress=money(two.only.stress),
                two_full_m1=two.vetoes["full"],
                two_risk_veto_m1=two.vetoes["risk"],
                two_lot_veto_m1=two.vetoes["lots"],
                peak_open=two.peak_open,
                peak_gross_lots=round(two.peak_lot, 8),
                peak_reserved_usd=round(two.peak_risk, 6),
                overlap_seconds=round(two.double_seconds, 3),
            )
        )


def replay(rows, spec, fx, costs, entry_bars):
    pairs = [Pair(spec, costs, t, entry_bars) for t in cash.TARGETS]
    coverage = cash.feed_quotes(rows, spec, fx, pairs)
    if not coverage["status"].startswith("modeled"):
        return [coverage]
    return [coverage | p.summary() for p in pairs]


COLUMNS = (
    "day_utc",
    "before_utc",
    "symbol",
    "entry_m1",
    "fee_per_lot",
    "lot_cap",
    "status",
    "warm_quotes",
    "priced_warm_quotes",
    "warm_s",
    "tp_usd",
    *(f"{book}_{k}" for book in ("one", "two") for k in LEVELS),
    "delta_net",
    "delta_marked",
    "delta_stress",
    "delta_dd",
    "overlap_entries",
    "overlap_opposite",
    "overlap_rearm_same_m1",
    "overlap_closed",
    "overlap_censored",
    "overlap_net",
    "overlap_end_mark",
    "overlap_stress",
    "one_full_m1",
    "filled_on_one_full",
    "on_one_full_net",
    "on_one_full_stress",
    "one_only",
    "two_only",
    "one_only_stress",
    "two_only_stress",
    "two_full_m1",
    "two_risk_veto_m1",
    "two_lot_veto_m1",
    "peak_open",
    "peak_gross_lots",
    "peak_reserved_usd",
    "overlap_seconds",
)
# Pipe delimiters survive copying a table from a terminal. Only additive columns get totals.
ADDITIVE = (
    "one_entries",
    "two_entries",
    "overlap_entries",
    "overlap_censored",
    "overlap_net",
    "overlap_end_mark",
    "overlap_stress",
    "filled_on_one_full",
    "one_net",
    "two_net",
    "delta_net",
    "delta_marked",
    "one_stress",
    "two_stress",
    "delta_stress",
)


def compact(rows, stream):
    cfg = rows[0]
    print(
        f"day={cfg['day_utc']} before={cfg['before_utc']} entry_m1={cfg['entry_m1']} fee_per_lot={cfg['fee_per_lot']} lot_cap={cfg['lot_cap']} clock=VERIFIED",
        file=stream,
    )
    w = csv.DictWriter(
        stream,
        ("symbol", "status", "tp_usd", *ADDITIVE, "one_dd", "two_dd"),
        delimiter="|",
        lineterminator="\n",
        extrasaction="ignore",
    )
    w.writeheader()
    w.writerows(rows)
    for t in cash.TARGETS:
        modeled = [r for r in rows if r.get("tp_usd") == t and r["status"].startswith("modeled")]
        if modeled:
            sums = {k: sum(Decimal(str(r[k])) for r in modeled) for k in ADDITIVE}
            w.writerow(
                dict(symbol=f"SUM({len(modeled)})", status="sum_not_account", tp_usd=t) | sums
            )


def main(argv=None):
    return cash.run_cli(
        argv,
        description=__doc__,
        protocol=PROTOCOL,
        marker="OVERLAP",
        columns=COLUMNS,
        replay_cell=replay,
        compact=compact,
    )


if __name__ == "__main__":
    raise SystemExit(main())
