#!/usr/bin/env python3
"""Offline single-position M1/M5 replay: executable cash targets × fresh vs rolling entry history.

Reads one pinned VERIFIED file-day; never reads a close ledger or calls the worker/broker.
This is separate from both the closed-trade EXIT2 audit and the locked T2 holdout.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import stat
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import pairwise
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # works in a git archive with -I -S
import inspect_owner_logs as inv  # noqa: E402
import offline_m5_turn_ladder as sim  # noqa: E402
import offline_owner_regimes as owner  # noqa: E402

lab = sim.lab
TARGETS = (0, 1, 2)  # 0 = no cash target; NEVER a zero-dollar exit
FX = ("USDJPY_i", "EURJPY_i")
PROTOCOL = "owner-cash-rearm/v1"


@dataclass(frozen=True, slots=True)
class Offer:
    """Ordinary entry gates, evaluated from this quote; no position/clock gate here."""

    side: int
    unit: float
    dist: float
    risk: float  # planned entry-stop loss including the extra spread + round-trip fee


@dataclass(slots=True)
class Position:
    index: int
    side: int
    opened: float  # chart coordinate for full post-entry M1s, NOT the re-arm clock
    instant: float  # observed receipt timestamp
    entry: float
    unit: float
    dist: float
    stop_gain: float
    regime: str
    period: str
    view: owner.View

    def value(self, q, fee):
        gain = self.side * (q.mark(self.side) - self.entry)
        return gain, self.view.pnl(gain, self.unit, fee)


@dataclass(frozen=True, slots=True)
class Exit:
    receipt: float
    chart: float
    last_m1: int
    reason: str  # reporting only; no entry predicate reads it


class Arm:
    """One independent L1 slot. History/Frame is a read-only market input, never trade state."""

    def __init__(self, spec, costs, *, fresh, target, entry_bars):
        self.spec, self.costs = spec, costs
        self.fresh, self.target, self.entry_bars = fresh, target, entry_bars
        self.name = f"{'FRESH' if fresh else 'ROLL'}_TP{target}"
        self.lot = round(math.ceil(spec.volume_min / spec.volume_step - 1e-9) * spec.volume_step, 8)
        self.cap = min(0.06 if spec.symbol == lab.GOLD else math.inf, costs.lot_cap or math.inf)
        self.stats = owner.Stats()  # same executable marks, fees, boundary and stress accounting
        self.pos: Position | None = None
        self.last_exit: Exit | None = None
        self.reused = self.same_m1 = 0
        self.after_tp_same_m1 = 0
        self.min_gap = self.min_tp_gap = None

    def settle(self, i, q, why):
        b = self.pos
        _, pnl = b.value(q, self.costs.fee)
        self.stats.settle(b, b.view, pnl, i, q.receipt - b.instant, why)
        self.pos = None

    def end(self, i, q):
        if self.pos is not None:
            self.settle(i, q, "boundary")  # mark at last seen quote; not a TP/closed trade
        self.last_exit = None
        self.stats.seg_bank = self.stats.seg_peak = 0.0

    def manage(self, i, q, f, roll):
        """Advance one already-open ticket; return its exit reason, never a new entry."""
        b = self.pos
        gain, pnl = b.value(q, self.costs.fee)
        if gain <= b.stop_gain:
            why = "locked_stop" if b.stop_gain >= 0 else "hard_stop"
        elif self.target and pnl >= self.target - 1e-10:  # unrounded executable net USD
            why = "cash_target"
        elif roll and f.side == -b.side and f.run >= 2 and f.last - 60 >= b.opened:
            why = "M1_turn"
        else:
            if gain >= b.dist:
                b.stop_gain = max(b.stop_gain, gain - b.dist)
            self.stats.mark(pnl)
            b.view.green |= lab.money(pnl) > 0
            return
        self.settle(i, q, why)
        self.last_exit = Exit(q.receipt, q.ts, f.last, why)
        return why

    def offer(self, q, f, unit) -> Offer | None:
        # Deliberately no once-per-minute latch: reassess current costs and the latest
        # *closed* M1/M5 on each observed quote, even inside the same minute as a TP.
        side = f.side
        if not side or side != f.m5 or f.run < self.entry_bars or f.alternates:
            return
        if unit is None or not math.isfinite(unit) or unit <= 0 or q.spread <= 0 or f.atr <= 0:
            return
        dist = max(1.6 * f.atr, 3 * q.spread)
        risk = ((dist + q.spread) * unit + self.costs.fee) * self.lot
        if (
            risk > owner.BUDGET + 1e-9
            or self.lot > self.cap + 1e-9
            or not lab.legal(self.lot, self.spec)
        ):
            return
        return Offer(side, unit, dist, risk)

    def enter(self, i, q, f, offer):
        side, unit, dist = offer.side, offer.unit, offer.dist
        prev = self.last_exit
        v = owner.View(1, "base", self.stats)
        v.fill(self.lot, 0.0, q.spread, unit)
        b = self.pos = Position(
            i, side, q.ts, q.receipt, q.fill(side), unit, dist, -dist, f.regime, owner.session(q), v
        )
        for counts in (
            self.stats.closes,
            self.stats.regimes[b.regime],
            self.stats.periods[b.period],
        ):
            counts.update(entries=1, reentries=int(prev is not None))
        self.stats.mark(b.value(q, self.costs.fee)[1])  # pay the new spread + fee, every entry
        if prev:
            gap = q.receipt - prev.receipt
            self.min_gap = gap if self.min_gap is None else min(gap, self.min_gap)
            self.reused += int(f.last - 60 * (self.entry_bars - 1) < prev.chart)
            self.same_m1 += int(f.last == prev.last_m1)
            if prev.reason == "cash_target":
                self.after_tp_same_m1 += int(f.last == prev.last_m1)
                self.min_tp_gap = gap if self.min_tp_gap is None else min(gap, self.min_tp_gap)

    def step(self, i, q, f, roll, unit):
        if self.pos is not None:
            self.manage(i, q, f, roll)
            return  # never close and reopen on one quote
        prev = self.last_exit
        if prev and q.receipt < prev.receipt + 1.0:
            return
        # Only this matched control clips the entry evidence at the previous exit.
        oldest = f.last - 60 * (self.entry_bars - 1)
        if self.fresh and prev and oldest < prev.chart:
            return
        offer = self.offer(q, f, unit)
        if offer is not None:
            self.enter(i, q, f, offer)

    def summary(self):
        a = self.stats.summary()
        return {
            k: a[k]
            for k in (
                "entries",
                "reentries",
                "closed",
                "wins",
                "losses",
                "gross_loss",
                "net",
                "censored",
                "end_mark",
                "stress_marked",
                "segment_dd",
            )
        } | dict(
            policy=self.name,
            reused_m1=self.reused,
            same_m1=self.same_m1,
            min_gap_s=None if self.min_gap is None else round(self.min_gap, 6),
            after_tp_same_m1=self.after_tp_same_m1,
            min_tp_gap_s=None if self.min_tp_gap is None else round(self.min_tp_gap, 6),
            cash_exits=self.stats.exits["cash_target"],
            turn_exits=self.stats.exits["M1_turn"],
            stop_exits=self.stats.exits["locked_stop"] + self.stats.exits["hard_stop"],
        )


def feed_quotes(rows, spec, fx, arms):
    """One immutable stream of closed-bar frames and as-of units for every supplied policy."""
    prev = last_warm = None
    warm = priced = 0
    seconds = 0.0
    for i, q, new in sim.observed_quotes(rows):
        if q.receipt is None or (prev and q.receipt < prev[1].receipt):
            raise ValueError("cash replay requires ordered verified receipts")
        if new:
            if prev:
                for arm in arms:
                    arm.end(*prev)
            bars, history = lab.Candles(), owner.History()
            last_warm = None
        prev = (i, q)
        bars.update(q)
        roll = history.update(q, bars.m5)
        if history.frame is None:
            continue
        warm += 1
        if last_warm is not None:
            seconds += q.receipt - last_warm
        last_warm = q.receipt
        unit = lab.usd_unit(spec, q, fx)  # checked anew on entry; fixed for that one position
        priced += int(unit is not None)
        for arm in arms:
            arm.step(i, q, history.frame, roll, unit)
    if prev:
        for arm in arms:
            arm.end(*prev)
    coverage = dict(warm_quotes=warm, priced_warm_quotes=priced, warm_s=round(seconds, 3))
    if not warm or not priced:
        return coverage | dict(status="no_30_complete_m1" if not warm else "no_warm_fx")
    return coverage | dict(status="modeled" if warm == priced else "modeled_partial_fx")


def replay(rows, spec, fx, costs, entry_bars):
    arms = [
        Arm(spec, costs, fresh=fresh, target=t, entry_bars=entry_bars)
        for fresh in (True, False)
        for t in TARGETS
    ]
    coverage = feed_quotes(rows, spec, fx, arms)
    if not coverage["status"].startswith("modeled"):
        return [coverage]
    summaries = {a.name: a.summary() for a in arms}
    result = []
    for a in arms:
        row = summaries[a.name]
        prefix = "FRESH" if a.fresh else "ROLL"
        result.append(
            coverage
            | row
            | dict(
                d_stress_vs_tp0=lab.money(
                    row["stress_marked"] - summaries[f"{prefix}_TP0"]["stress_marked"]
                ),
                d_stress_vs_fresh=lab.money(
                    row["stress_marked"] - summaries[f"FRESH_TP{a.target}"]["stress_marked"]
                ),
            )
        )
    return result


def pin_day(root, day, symbols):
    if not root.is_dir():
        raise ValueError("one stable logs directory is required")
    pins = {}
    for s in symbols:
        p = root / f"s1_ticks_{s.replace(' ', '_')}_{day:%Y%m%d}.jsonl"
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"not a regular file: {p.name}")
        pins[s] = (p, st)
    return pins


def read_tape(pin, s, start, until, manifest, *, endpoints=frozenset()):
    if not pin:
        return None, "missing_file"
    p, st = pin
    with inv.safe_open(p, st) as src:
        t = lab.Tape(p, st.st_size, start, until, endpoints, source=src, expected_symbol=s)
        for end in (os.fstat(src.fileno()), p.lstat()):
            if not os.path.samestat(st, end) or (st.st_size, st.st_mtime_ns) != (
                end.st_size,
                end.st_mtime_ns,
            ):
                raise ValueError(f"{p.name} changed; use a stable recording")
    manifest[s] = dict(bytes=st.st_size, sha256=t.meta["sha256"])
    if t.meta["wrong_symbol"]:
        return None, "conflicting_symbol"
    if any(a.receipt > b.receipt for a, b in pairwise(t.rows)):
        return None, "ambiguous_receipt_order"
    if not t.rows:
        return None, "no_verified_rows" if st.st_size else "empty_file"
    return t, None


def study(
    root: Path,
    day: date,
    cutoff: time | None,
    symbols,
    costs,
    entry_bars,
    *,
    progress=None,
    replay_cell=replay,
):
    if date(2026, 12, 7) <= day <= date(2026, 12, 11):
        raise ValueError("Dec 7–11 are reserved for the separate T2 holdout")
    start = datetime.combine(day, time.min, timezone.utc)
    until = datetime.combine(day, cutoff, timezone.utc) if cutoff else start + timedelta(days=1)
    if until <= start:
        raise ValueError("UTC cutoff leaves no time in the selected file-day")
    if (
        not 1 <= entry_bars <= 30
        or not 0 <= costs.fee < math.inf
        or (costs.lot_cap is not None and not 0 < costs.lot_cap < math.inf)
    ):
        raise ValueError("need 1..30 M1s, a finite nonnegative fee and a positive lot cap")
    names = sorted(set(symbols))
    needed_fx = set()
    for s in names:
        spec = lab.DEFAULT_ALPARI_SPECS[s]
        if not spec.usd_per_unit_override and s != "USDJPY_i":
            needed_fx.update({"JPY": FX[:1], "EUR": FX}.get(spec.currency_profit, ()))
    pins = pin_day(root, day, sorted(set(names) | needed_fx))
    manifest, out, fx, cached = {}, [], {}, {}

    def read(s):
        return read_tape(pins.get(s), s, start.timestamp(), until.timestamp(), manifest)

    for s in sorted(needed_fx):
        t, err = cached[s] = read(s)
        if not err:
            fx[s] = lab.Rates(t)
    for i, s in enumerate(names, 1):
        if progress:
            progress(f"[{i}/{len(names)}] {day} {s}")
        t, err = cached[s] if s in cached else read(s)
        spec = lab.DEFAULT_ALPARI_SPECS[s]
        rows = [dict(status=err)] if err else replay_cell(t.rows, spec, fx, costs, entry_bars)
        base = dict(
            day_utc=day.isoformat(),
            before_utc=until.isoformat(),
            symbol=s,
            entry_m1=entry_bars,
            fee_per_lot=costs.fee,
            lot_cap=costs.lot_cap,
        )
        out.extend(base | r for r in rows)
    return out, manifest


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
    "policy",
    "entries",
    "reentries",
    "reused_m1",
    "same_m1",
    "min_gap_s",
    "after_tp_same_m1",
    "min_tp_gap_s",
    "cash_exits",
    "turn_exits",
    "stop_exits",
    "closed",
    "wins",
    "losses",
    "gross_loss",
    "net",
    "censored",
    "end_mark",
    "stress_marked",
    "segment_dd",
    "d_stress_vs_tp0",
    "d_stress_vs_fresh",
)


def run_cli(argv, *, description, protocol, marker, columns, replay_cell, compact=None):
    p = argparse.ArgumentParser(description=description)
    p.add_argument("--logs-dir", type=Path, required=True)
    p.add_argument("--day", type=date.fromisoformat, required=True)
    p.add_argument(
        "--before-utc",
        type=lambda s: datetime.strptime(s, "%H:%M:%S").time(),
        help="exclusive HH:MM:SS on the file day; default full UTC day",
    )
    p.add_argument(
        "--symbols",
        nargs="+",
        choices=sorted(lab.DEFAULT_ALPARI_SPECS),
        default=sorted(lab.DEFAULT_ALPARI_SPECS),
    )
    p.add_argument(
        "--entry-m1",
        type=int,
        default=1,
        help="number of consecutive aligned closed M1 bodies, 1..30",
    )
    p.add_argument(
        "--fee-per-lot",
        type=float,
        default=0.0,
        help="round-trip USD per lot, beyond quoted spread",
    )
    p.add_argument("--max-total-lot", type=float, help="optional tighter ceiling")
    a = p.parse_args(argv)
    try:
        root = a.logs_dir.expanduser().resolve(strict=True)
        tmp = Path(os.environ.get("TMPDIR") or "/tmp").resolve(strict=True)
        if tmp.is_relative_to(root):
            raise ValueError("output parent must be outside the logs directory")
        rows, manifest = study(
            root,
            a.day,
            a.before_utc,
            a.symbols,
            sim.Costs(a.fee_per_lot, a.max_total_lot),
            a.entry_m1,
            replay_cell=replay_cell,
            progress=lambda msg: print(msg, file=sys.stderr, flush=True),
        )
        out = Path(tempfile.mkdtemp(dir=tmp, prefix=marker.lower().replace("_", "-") + "."))
        path = out / "summary.tsv"
        with path.open("x", newline="", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            writer = csv.DictWriter(f, columns, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        with (out / "private-inputs.json").open("x", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            json.dump(
                dict(protocol=protocol, revision=os.environ.get("RESEARCH_REV"), files=manifest),
                f,
                sort_keys=True,
                allow_nan=False,
            )
            f.write("\n")
    except (ValueError, OSError, OverflowError) as exc:
        p.exit(2, f"Offline {protocol}: {exc}\n")
    print(f"SUMMARY={path}", file=sys.stderr)
    print(f"BEGIN {marker} {protocol}")
    if compact is None:
        print(path.read_text(encoding="utf-8"), end="")
    else:
        compact(rows, sys.stdout)
    print(f"END {marker}")
    return 0 if any(r["status"].startswith("modeled") for r in rows) else 2


def main(argv=None):
    return run_cli(
        argv,
        description=__doc__,
        protocol=PROTOCOL,
        marker="CASH_REARM",
        columns=COLUMNS,
        replay_cell=replay,
    )


if __name__ == "__main__":
    raise SystemExit(main())
