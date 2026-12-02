#!/usr/bin/env python3
"""Stateful offline M5 component experiment. No bridge, workers, dotenv, orders or input writes.

Compare a 2x2 exit/re-arm experiment, then price L2 and L3 on exactly the same
TURN_FRESH path. A replay is not a replication of the hybrid worker or a Deal.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also under python -I -S
import offline_m1_basket_audit as lab  # noqa: E402

from trade_mcp.m5_candle_trend_engine import M5CandleTrendConfig, M5CandleTrendEngine  # noqa: E402

M5 = "M5_EMA_PULLBACK_PRO"
SYMBOLS = sorted(
    s
    for s, spec in lab.DEFAULT_ALPARI_SPECS.items()
    if spec.asset_class != "CRYPTO" and s != "BRN_i"
)
POLICIES = ("NATIVE180", "FRESH5", "TURN180", "TURN_FRESH")
ARMS = (*POLICIES, "PLUS2", "PLUS23", "EQUAL23")


@dataclass(frozen=True, slots=True)
class LegacyQuote(lab.Quote):
    """Same chart/price interface as Quote, but deliberately NO receipt instant."""

    receipt: None


def legacy_rows(
    path: Path, size: int, start: float, until: float | None, *, full_file=False, meta=None
):
    """Unzoned, old-shape rows only. Never splice old and new clock regimes.

    For an as-of run the old prefix must PRECEDE a usable UTC marker in the
    pinned file, in append order. This bounds a file prefix, NOT UTC per tick.
    An old-only file can instead be studied explicitly, with no UTC cutoff.
    """
    rows = []
    if meta is None:
        meta = Counter()
    segment, cut, high = 0, True, 0.0
    for r in lab.prefix_rows(path, size, meta):
        if "ts_basis" in r or "received_ts_utc" in r:
            if full_file:
                return [], "not an exclusively old-schema file"
            try:
                receipt = lab.number(r["received_ts_utc"])
                ts, bid, ask = (lab.number(r[k]) for k in ("ts", "bid", "ask"))
                anchored = (
                    r.get("ts_basis") == "mt5_chart"
                    and start <= receipt < until
                    and ts > 0
                    and 0 < bid <= ask <= 1e12
                )
            except (KeyError, ValueError, TypeError, OverflowError):
                anchored = False
            if not anchored:
                return [], "first tagged row is not a valid in-window anchor"
            return rows, "old prefix before UTC marker " + lab.utc(receipt) + " (NOT per-tick UTC)"
        try:
            ts, bid, ask = (lab.number(r[k]) for k in ("ts", "bid", "ask"))
            if not (0 < ts < 253402300799 and 0 < bid <= ask <= 1e12):
                raise ValueError
        except (KeyError, ValueError, TypeError, OverflowError):
            cut = True
            continue
        if ts < high - 1.5 or int(ts // 60) < int(high // 60):
            cut = True
            continue  # do not count a rewound clock interval twice
        if rows and not cut and (ts, bid, ask) == (rows[-1].ts, rows[-1].bid, rows[-1].ask):
            continue
        if cut or ts - high > lab.GAP:
            segment += 1
        high, cut = max(high, ts), False
        rows.append(LegacyQuote(ts, None, bid, ask, segment))
    if full_file:
        return rows, "old-schema file only; file date, not a UTC window"
    return [], "old-only/unbounded prefix; no in-window receipt anchor"


@dataclass(frozen=True, slots=True)
class Signal:
    direction: int = 0
    m1_growing: bool = False
    tick_direction: int = 0
    first_minute: int = -1
    last_minute: int = -1


class TapeSignal:
    """Bid M1 bodies; two adjacent 5 s mid moves from 11 observed CLOSED seconds."""

    def __init__(self, digits):
        self.bars = lab.Candles()
        self.point = 10.0**-digits
        self.seconds = deque(maxlen=11)
        self.sec = None
        self.last_mid = 0.0
        self.recent = self.prior = 0.0
        self.direction = 0
        self.growing = False
        self.first = self.last = -1

    def update(self, q: lab.Quote) -> Signal:
        self.bars.update(q)
        bars = self.bars.closed
        if len(bars) < 2:
            self.direction, self.growing = 0, False
        elif bars[-1].start != self.last:
            a, b = bars[-2], bars[-1]
            self.first, self.last = a.start, b.start
            s = b.sign
            self.direction = s if s and s == a.sign and s * (b.last.bid - a.last.bid) > 0 else 0
            self.growing = s * (b.last.bid - b.open) >= s * (a.last.bid - a.open) + 0.5 * self.point
        # UTC receipt is monotonic within a verified segment. On legacy data
        # this is only the chart-coordinate second. Never forward-fill a gap.
        sec = int(q.receipt if q.receipt is not None else q.ts)
        if sec != self.sec:
            if self.sec is not None and sec == self.sec + 1:
                self.seconds.append(self.last_mid)
            else:
                self.seconds.clear()
            self.sec = sec
            if len(self.seconds) == 11:
                a, b, c = self.seconds[0], self.seconds[5], self.seconds[10]
                self.prior, self.recent = b - a, c - b
            else:
                self.prior = self.recent = 0.0
        self.last_mid = (q.bid + q.ask) * 0.5
        s = 1 if self.recent > 0 else -1
        fast = (
            s * self.prior > 0
            and s * (self.recent - self.prior) >= 0.5 * self.point
            and s * self.recent >= max(self.point, q.spread)
        )
        return Signal(self.direction, self.growing, s if fast else 0, self.first, self.last)


@dataclass(frozen=True, slots=True)
class Leg:
    ts: float
    price: float
    lot: float
    spread: float


@dataclass(frozen=True)
class Costs:
    fee: float = 0.0  # round trip per real lot; spread is ALREADY in the fill and mark
    lot_cap: float | None = None


class Score:
    def __init__(self):
        self.closed = self.win = self.censored = self.early = self.turn = self.l2 = self.l3 = 0
        self.net = self.end_marks = self.stress_cost = self.dd = self.worst = 0.0
        self.seg_realized = self.seg_peak = 0.0

    def mark(self, pnl):
        eq = self.seg_realized + pnl
        self.seg_peak = max(self.seg_peak, eq)
        self.dd = max(self.dd, self.seg_peak - eq)
        self.worst = min(self.worst, pnl)

    def settle(self, pnl, extra_spread, censored):
        self.mark(pnl)
        self.stress_cost += extra_spread
        if censored:
            self.censored += 1
            self.end_marks += pnl
        else:
            self.closed += 1
            self.win += int(lab.money(pnl) > 0)
            self.net += pnl
            self.seg_realized += pnl

    def summary(self):
        total = self.net + self.end_marks
        return dict(
            closed=self.closed,
            wins=self.win,
            net_closed=lab.money(self.net),
            censored=self.censored,
            end_marks=lab.money(self.end_marks),
            marked=lab.money(total),
            stress_marked=lab.money(total - self.stress_cost),
            max_segment_dd=lab.money(self.dd),
            worst_mark=lab.money(self.worst),
            early_entries=self.early,
            m1_exits=self.turn,
            l2=self.l2,
            l3=self.l3,
        )


@dataclass(frozen=True)
class Projection:
    limit: int
    score: Score
    equal_lots: bool = False  # exact accepted add times; only the lot changes


class Arm:
    """An actual native M5 engine. Extra units are a ledger, not changes to L1/SL."""

    def __init__(self, name, spec, costs, scores):
        self.turn = name in ("TURN180", "TURN_FRESH")
        self.fresh = name in ("FRESH5", "TURN_FRESH")
        self.spec, self.costs = spec, costs
        self.projections = [Projection(1, scores[name])]
        if name == "TURN_FRESH":
            self.projections.extend(
                [
                    Projection(2, scores["PLUS2"]),
                    Projection(3, scores["PLUS23"]),
                    Projection(3, scores["EQUAL23"], equal_lots=True),
                ]
            )
        # Pinned 1x defaults, no environment-based Gold staging overrides. Unit
        # below is set causally while flat; stale/missing conversions veto L1.
        cfg = M5CandleTrendConfig(
            symbol=spec.symbol,
            volume_min=spec.volume_min,
            volume_step=spec.volume_step,
            digits=spec.digits,
            max_lot_cap=0.06 if spec.symbol == lab.GOLD else 0.0,
            cooldown_sec=0.0 if self.fresh else 180.0,
            counter_streak_exit_bars=0 if self.turn else 5,
            m1_counter_exit=self.turn,
            entry_guard=self.entry_guard,
        )
        self.eng = M5CandleTrendEngine(cfg=cfg)
        self.legs = []
        self.signal = Signal()
        self.q = None
        self.unit = None
        self.last_attempt = self.last_m1_candidate = -1
        self.counts = Counter()
        self.closed_l1: dict[tuple, tuple[int, float]] = {}

    def entry_guard(self, eng, side, _ctx, _bar):
        if self.unit is None:
            self.counts["no_usd_at_signal"] += 1
            return True
        if self.fresh and eng.trades_closed:
            closed = eng.trades_closed[-1]["closed_at"]  # includes a close on this very tick
            if self.q.ts - closed < 180:
                self.counts["setups_inside_180"] += 1
            # Elapsed time alone never re-arms this version, not even after 180 s.
            # Both closed M1s must have STARTED after the previous exit; the native
            # M5 candidate remains mandatory. A turn is not an automatic flip.
            if (
                self.q.ts <= closed
                or self.signal.first_minute < closed
                or self.signal.direction != (1 if side == "buy" else -1)
            ):
                self.counts["not_fresh"] += 1
                return True
        return False

    def _pnl(self, legs: list[Leg], mark: float, unit=None, *, flat_lot=None) -> float:
        unit = self.entry_unit if unit is None else unit
        return sum(
            (flat_lot or leg.lot) * (self.side * (mark - leg.price) * unit - self.costs.fee)
            for leg in legs
        )

    def try_add(self, q, sig):
        if (
            len(self.projections) == 1
            or len(self.legs) >= 3
            or sig.last_minute == self.last_attempt
        ):
            return
        if not (
            sig.first_minute >= self.legs[-1].ts and sig.direction == self.side and sig.m1_growing
        ):
            return
        if sig.last_minute != self.last_m1_candidate:
            self.counts["growing_M1_while_open"] += 1
            self.last_m1_candidate = sig.last_minute
        if sig.tick_direction != self.side:
            return
        self.counts["also_S1_attempts"] += 1
        # One risk check per completed M1 signal. L3 must see two fresh bars
        # after L2 and a new S1 impulse; never reuse L2's signal.
        self.last_attempt = sig.last_minute
        if q.spread <= 0:
            self.counts["add_veto_unquoted_spread"] += 1
            return
        if self.unit is None:
            self.counts["add_veto_no_usd"] += 1
            return
        s = self.side
        units = {self.entry_unit, self.unit}  # plan at both fixed L1 valuation and current as-of FX
        first = self.legs[0]
        new = Leg(q.ts, q.fill(s), round(first.lot * (len(self.legs) + 1), 8), q.spread)
        legs = [*self.legs, new]
        stop = self.eng.basket["stop"]
        lots = sum(leg.lot for leg in legs)
        cap = min(
            6 * first.lot,
            self.costs.lot_cap or float("inf"),
            self.eng.cfg.max_lot_cap or float("inf"),
        )
        mark = q.mark(s)
        # Do not invent a tighter fill to make a larger leg pass. Existing
        # protective stop only; require cost-covered L1 AND budget for basket.
        if any(self._pnl([leg], mark, u) <= 0 for leg in self.legs for u in units) or any(
            self._pnl(legs, mark, u) <= 0 for u in units
        ):
            why = "not_green_net"
        elif not all(lab.legal(leg.lot, self.spec) for leg in legs) or lots > cap + 1e-9:
            why = "lot_cap_or_step"
        elif not self.eng.basket["stop_locked"] or any(
            s * (stop - first.price) * u < self.costs.fee
            or self._pnl(legs, stop, u) - lots * q.spread * u < -self.risk - 1e-9
            for u in units
        ):
            why = "stop_or_risk"
        else:
            self.legs.append(new)
            for view in self.projections:
                if view.limit >= len(self.legs):
                    if len(self.legs) == 2:
                        view.score.l2 += 1
                    else:
                        view.score.l3 += 1
            return
        self.counts["add_veto_" + why] += 1

    def snapshot(self, q, *, settle=False, censored=False):
        for view in self.projections:
            score, legs = view.score, self.legs[: view.limit]
            flat_lot = legs[0].lot if view.equal_lots else None
            pnl = self._pnl(legs, q.mark(self.side), flat_lot=flat_lot)
            if settle:
                score.settle(
                    pnl,
                    sum(leg.spread * (flat_lot or leg.lot) for leg in legs) * self.entry_unit,
                    censored,
                )
            else:
                score.mark(pnl)

    def step(self, i: int, q: lab.Quote, sig: Signal, unit: float | None) -> None:
        self.q, self.signal, self.unit = q, sig, unit
        if self.eng.basket is None and unit is not None:
            self.eng.cfg.usd_per_price_unit = self.eng.cfg.multiplier = unit
        bias = sig.direction if self.legs and sig.first_minute >= self.legs[0].ts else 0
        evs = self.eng.on_tick(ts=q.ts, bid=q.bid, ask=q.ask, m1_context={"bias": bias})
        for ev in evs:
            if ev["type"] == "OPEN_L1":
                self.side = 1 if ev["side"] == "buy" else -1
                self.entry_unit, self.entry_index = unit, i
                self.last_attempt = self.last_m1_candidate = -1
                b = self.eng.basket
                self.legs = [Leg(q.ts, b["avg_entry"], b["total_volume"], q.spread)]
                self.risk = min(
                    self.eng.cfg.target_sl_usd,
                    abs(b["avg_entry"] - b["stop"]) * unit * b["total_volume"],
                )
                if self.eng.trades_closed and q.ts - self.eng.trades_closed[-1]["closed_at"] < 180:
                    for view in self.projections:
                        view.score.early += 1
            elif ev["type"] == "CLOSE_ALL":
                first = self.legs[0]
                key = (self.entry_index, self.side, first.price, first.lot)
                self.closed_l1[key] = (i, lab.money(self._pnl([first], q.mark(self.side))))
                self.snapshot(q, settle=True)
                if ev["wave"]["exit_reason"] == "m1_counter_exit":
                    for view in self.projections:
                        view.score.turn += 1
                self.legs = []
        if self.legs:
            self.try_add(q, sig)
            self.snapshot(q)


def compare_exit_times(base: dict, turn: dict) -> Counter:
    """Ex post only: identical entry quote INDEX, side, price and size inside one segment.

    Use observed order, not a potentially repeated/backtracking chart label, for exits.
    """
    out = Counter()
    for key in base.keys() & turn.keys():
        old_i, old = base[key]
        new_i, new = turn[key]
        out["common_closed_L1"] += 1
        if new_i < old_i:
            out["earlier"] += 1
            out["earlier_better"] += int(new > old)
            out["earlier_worse"] += int(new < old)
            out["cut_native_winner"] += int(old > 0 and new < old)
            out["winner_to_nonwin"] += int(old > 0 and new <= 0)
        elif new_i > old_i:
            out["longer_hold"] += 1
    return out


def replay(
    rows: list[lab.Quote], spec: lab.AlpariSymbolSpec, fx: dict[str, lab.Rates], costs: Costs
):
    scores = {name: Score() for name in ARMS}
    reference, counts, arms = [], defaultdict(Counter), {}
    prev = None
    change_ts = trade_from = 0.0
    frozen = False
    segments = usable = warm_ticks = 0
    same_entries = Counter()

    def end():
        for arm in arms.values():
            if arm.legs:
                arm.snapshot(prev, settle=True, censored=True)  # not a synthetic CLOSE_ALL
            for view in arm.projections:
                view.score.seg_peak = view.score.seg_realized = 0.0
        if arms:
            reference.extend(arms["NATIVE180"].eng.trades_closed)
            same_entries.update(
                compare_exit_times(arms["NATIVE180"].closed_l1, arms["TURN180"].closed_l1)
            )
            for name, arm in arms.items():
                counts[name].update(arm.counts)

    for i, q in enumerate(rows):
        # On data loss or freeze, end the observed path and cold-start another.
        # No P/L across the hole, and no fill or cooldown inherited over it.
        now = q.receipt if q.receipt is not None else q.ts
        new = prev is None or q.segment != prev.segment
        if new or (q.bid, q.ask) != (prev.bid, prev.ask):
            change_ts = now
            frozen = False
        elif now - change_ts >= 300:
            frozen = True
        if new or frozen or not arms:
            end()
            arms = {}
            if not frozen:
                arms = {n: Arm(n, spec, costs, scores) for n in POLICIES}
                features = TapeSignal(spec.digits)
                segments += 1
                # Discard a partial initial M5; allow only natural closed-bar warmup.
                trade_from = (int(q.ts // 300) + (q.ts % 300 != 0)) * 300
        if arms:
            sig = features.update(q)
            if q.ts >= trade_from:
                unit = lab.usd_unit(spec, q, fx)
                for arm in arms.values():
                    arm.step(i, q, sig, unit)
                usable += 1
                engine = arms["NATIVE180"].eng
                warm_ticks += int(
                    len(engine._bars) >= max(engine.cfg.ema_slow, engine.cfg.atr_len + 2)
                    and (engine._atr or 0) > 0
                )
        prev = q
    end()
    arms_out = {a: v.summary() for a, v in scores.items()}
    effects = {
        f"{b}-{a}": {
            field: lab.money(arms_out[b][field] - arms_out[a][field])
            for field in ("net_closed", "marked", "stress_marked", "max_segment_dd")
        }
        for a, b in [
            ("NATIVE180", "TURN180"),
            ("NATIVE180", "FRESH5"),
            ("TURN180", "TURN_FRESH"),
            ("TURN_FRESH", "PLUS2"),
            ("PLUS2", "PLUS23"),
            ("EQUAL23", "PLUS23"),
        ]
    }
    return dict(
        segments=segments,
        engine_ticks=usable,
        warm_ticks=warm_ticks,
        turn180_common={
            k: same_entries[k]
            for k in (
                "common_closed_L1",
                "earlier",
                "earlier_better",
                "earlier_worse",
                "cut_native_winner",
                "winner_to_nonwin",
                "longer_hold",
            )
        },
        arms=arms_out,
        effects=effects,
        gates=dict(counts),
    ), reference


def compare_reference(waves, reference, rows, digits):
    """One-to-one exact native labels, side, prices, size, reason and USD. No nearest-time joins."""
    endpoints = {round(t, 3) for w in waves for t in (w.opened, w.closed)}
    index = {}
    for i, q in enumerate(rows):
        k = round(q.ts, 3)
        if k in endpoints:
            index[k] = -1 if k in index else i
    by_key = defaultdict(list)
    for r in reference:
        by_key[round(r["opened_at"], 3), round(r["closed_at"], 3), r["side"]].append(r)
    covered = exact = 0
    for w in waves:
        a, b = round(w.opened, 3), round(w.closed, 3)
        i, j = index.get(a, -1), index.get(b, -1)
        if i < 0 or j < i:
            continue
        q, r = rows[i], rows[j]
        if q.segment != r.segment or (
            r.receipt is not None and not -1.1 <= w.recorded - r.receipt <= lab.GAP
        ):
            continue
        covered += 1
        ls = by_key[a, b, "buy" if w.side == 1 else "sell"]
        tol = 0.51 * 10**-digits + 1e-9
        if len(ls) == 1:
            v = ls[0]
            if (
                w.simple
                and abs(v["avg_entry"] - w.entry) <= tol
                and abs(v["exit_price"] - w.exit) <= tol
                and abs(v["total_volume"] - w.lot) < 1e-8
                and v["exit_reason"] == w.reason
                and abs(v["net_pnl_usd"] - w.pnl) <= max(0.02, 0.01 * abs(w.pnl))
            ):
                exact += 1
                ls.clear()
    return dict(
        m5_journal_n=len(waves),
        unique_clock_paths=covered,
        reference_closed=len(reference),
        status="NO_COMPARABLE_CLOSES"
        if not covered or not reference
        else (
            "EXACT_ON_COVERED_SUBSET"
            if exact == covered == len(reference)
            else "BASELINE_NOT_REPRODUCED"
        ),
        exact=exact,
    )


DEFAULT_COSTS = Costs()


def study(
    logs: Path,
    day: date,
    until: float | None,
    symbols: list[str],
    *,
    include_prefix=False,
    specs_file=None,
    costs=DEFAULT_COSTS,
):
    if not logs.is_dir():
        raise ValueError("log directory missing (one source root per experiment)")
    specs, spec_hash = (
        lab.load_specs(specs_file) if specs_file else (lab.DEFAULT_ALPARI_SPECS, None)
    )
    start = datetime.combine(day, time.min, timezone.utc).timestamp()
    clocked = until is not None
    if include_prefix and not clocked:
        raise ValueError("legacy-prefix needs a verified receipt cutoff")
    syms = sorted(set(symbols))

    def tape_name(s):
        return f"s1_ticks_{s.replace(' ', '_')}_{day:%Y%m%d}.jsonl"

    crosses = set()
    if clocked:
        for s in syms:
            if not specs[s].usd_per_unit_override and s != "USDJPY_i":
                if specs[s].currency_profit in ("EUR", "JPY"):
                    crosses.add("USDJPY_i")
                if specs[s].currency_profit == "EUR":
                    crosses.add("EURJPY_i")
    needed = [tape_name(s) for s in set(syms) | crosses] + (list(lab.JOURNALS) if clocked else [])
    sizes = {n: (logs / n).stat().st_size for n in needed if (logs / n).is_file()}
    out = dict(
        day_file=day.isoformat(),
        before_utc=lab.utc(until) if clocked else None,
        scope="standalone 1x M5 cold-start research only, not hybrid/broker/net account P&L",
        orders_submitted=0,
        specs_sha256=spec_hash,
        fee_per_lot=costs.fee,
        max_total_lot=costs.lot_cap,
        missing_files=sorted(set(needed) - sizes.keys()),
        files={},
        symbols={},
    )
    waves = defaultdict(list)
    if clocked:
        for n in lab.JOURNALS:
            if n in sizes:
                meta = Counter()
                for w in lab.read_journal(logs / n, sizes[n], start, until, meta):
                    if w.engine == M5 and w.symbol in syms:
                        waves[w.symbol].append(w)
                out["files"][n] = dict(meta)
    fx = {}
    for sym in sorted(crosses):
        n = tape_name(sym)
        if n in sizes:
            t = lab.Tape(logs / n, sizes[n], start, until, set())
            fx[sym] = lab.Rates(t)
            out["files"][n] = dict(t.meta)
            del t
    for sym in syms:
        n = tape_name(sym)
        result = out["symbols"][sym] = {}
        if not sizes.get(n):
            result["skip"] = "empty tape" if n in sizes else "no day tape in this source"
            continue
        for domain in (["VERIFIED"] if clocked else []) + (
            ["LEGACY_CHART"] if include_prefix or not clocked else []
        ):
            if domain == "VERIFIED":
                t = lab.Tape(logs / n, sizes[n], start, until, set())
                rows, note = t.rows, "UTC receipt window"
                out["files"][n] = dict(t.meta)
                del t
            else:
                meta = Counter()
                rows, note = legacy_rows(
                    logs / n, sizes[n], start, until, full_file=not clocked, meta=meta
                )
                if not clocked:
                    out["files"][n] = dict(meta, pinned_bytes=sizes[n])
            group = result[domain] = dict(ticks=len(rows), note=note)
            if not rows:
                group["skip"] = "no usable rows"
                continue
            spec = specs[sym]
            rates = fx if domain == "VERIFIED" else {}
            if (
                spec.currency_profit != "USD"
                and not spec.usd_per_unit_override
                and sym != "USDJPY_i"
                and not all(
                    cur in rates and rates[cur].times
                    for cur in (
                        ("EURJPY_i", "USDJPY_i") if spec.currency_profit == "EUR" else ("USDJPY_i",)
                    )
                )
            ):
                group["skip"] = (
                    "missing independent USD conversion; pre-period --specs required for legacy cross"
                )
                continue
            data, ref = replay(rows, spec, rates, costs)
            group.update(data)
            journal = lab.JOURNALS[0 if sym == lab.GOLD else 1]
            group["parity"] = (
                compare_reference(waves[sym], ref, rows, spec.digits)
                if domain == "VERIFIED" and journal in sizes
                else None
            )
    return out


def display(out):
    print(
        f"{out['day_file']} | before UTC: {out['before_utc'] or 'NOT a UTC study'} | ORDERS=0 | {out['scope']}"
    )
    print(
        "Cens=end-of-segment open baskets (not fills); marked=closed + boundary marks. DD within observed segments only."
    )
    for sym, groups in out["symbols"].items():
        if "skip" in groups:
            print(f"{sym}: {groups['skip']}")
            continue
        for k, d in groups.items():
            print(
                f"\n{sym} {'(Gold research)' if sym == lab.GOLD else '(PAPER research)'} {k}: {d['ticks']} quotes · {d['note']}"
            )
            if "skip" in d:
                print("  NO RESULT: " + d["skip"])
                continue
            p = d["parity"]
            print(
                "  REF exact / simulated closes / journal with both endpoint labels / day M5 journal: "
                + (
                    f"{p['exact']} / {p['reference_closed']} / {p['unique_clock_paths']} / {p['m5_journal_n']} · {p['status']}"
                    if p is not None
                    else "not available"
                )
            )
            print(
                "  arm           N   W   closed$  cens    mark$   total$  stress$    segDD  <180  turn  L2 L3"
            )
            for a, v in d["arms"].items():
                print(
                    f"  {a:10s} {v['closed']:4d} {v['wins']:3d} {v['net_closed']:9.2f} {v['censored']:3d} {v['end_marks']:8.2f} "
                    f"{v['marked']:8.2f} {v['stress_marked']:8.2f} {v['max_segment_dd']:8.2f} {v['early_entries']:5d} "
                    f"{v['m1_exits']:5d} {v['l2']:3d} {v['l3']:2d}"
                )
            print(
                "  EFFECT (delta marked $, includes boundary marks): "
                + ", ".join(f"{label}={r['marked']:+.2f}" for label, r in d["effects"].items())
            )
            pairs = d["turn180_common"]
            print(
                f"  SAME simulated L1 (TURN180 vs NATIVE180): both closed={pairs['common_closed_L1']}, "
                f"earlier={pairs['earlier']} (better/worse {pairs['earlier_better']}/{pairs['earlier_worse']}, "
                f"cut native winners={pairs['cut_native_winner']}), longer={pairs['longer_hold']}"
            )
            print(
                f"  TURN_FRESH checks: {dict(d['gates']['TURN_FRESH'])}; segments={d['segments']}; "
                f"warm/engine quotes={d['warm_ticks']}/{d['engine_ticks']}"
            )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--logs-dir",
        required=True,
        type=Path,
        help="One authoritative root; never merge same-day archives",
    )
    p.add_argument("--day", required=True, type=date.fromisoformat)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--before-utc", help="Exclusive verified receipt cutoff HH:MM:SS")
    g.add_argument(
        "--legacy-file-day",
        action="store_true",
        help="Old-only daily file, chart time only; never combined with UTC results",
    )
    p.add_argument(
        "--legacy-prefix",
        action="store_true",
        help="Also replay old rows before first in-window dual-clock row, as a SEPARATE cohort",
    )
    p.add_argument("--symbols", nargs="+", choices=SYMBOLS, default=SYMBOLS)
    p.add_argument(
        "--fee-per-lot",
        type=float,
        default=0.0,
        help="Round-trip USD cost in addition to executable spread",
    )
    p.add_argument(
        "--max-total-lot", type=float, help="Optional tighter ceiling on basket size at an add"
    )
    p.add_argument(
        "--specs",
        type=Path,
        help="Independent pre-period numeric calibration, same schema as offline_m1_basket_audit",
    )
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        until = None
        if a.before_utc is not None:
            cut = time.fromisoformat(a.before_utc.replace("Z", "+00:00"))
            if cut.utcoffset() not in (None, timedelta(0)):
                raise ValueError("expected a UTC cutoff")
            until = datetime.combine(a.day, cut, timezone.utc).timestamp()
        if lab.number(a.fee_per_lot) < 0 or (
            a.max_total_lot is not None and lab.number(a.max_total_lot) <= 0
        ):
            raise ValueError("invalid cost/cap")
        out = study(
            a.logs_dir.expanduser(),
            a.day,
            until,
            a.symbols,
            include_prefix=a.legacy_prefix,
            specs_file=a.specs,
            costs=Costs(a.fee_per_lot, a.max_total_lot),
        )
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        p.exit(2, f"Offline M5 experiment: {exc}\n")
    if a.json:
        print(json.dumps(out, allow_nan=False, indent=2))
    else:
        display(out)
    return (
        0
        if any(
            isinstance(d, dict) and d.get("engine_ticks")
            for groups in out["symbols"].values()
            for d in groups.values()
        )
        else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
