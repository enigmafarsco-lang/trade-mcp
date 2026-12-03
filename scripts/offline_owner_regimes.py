"""Predeclared discretion-to-rules experiment. Offline owner-rule replay and shared forward-only quote feed.

All decisions run forward on observed quotes. No broker, files, journal inputs, training
or order API. See docs/OFFLINE-OWNER-REGIMES-FA.md for assumptions and counterfactuals.
"""

from __future__ import annotations

import csv
import math
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import lru_cache
from itertools import groupby
from statistics import median
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import offline_m1_basket_audit as lab

BUDGET = 5.60  # planned per symbol/basket, never a guarantee through a price jump


@lru_cache(maxsize=4096)
def local_bucket(utc_minute: int) -> str:
    try:
        tz = ZoneInfo("Asia/Tehran")
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            "Asia/Tehran time zone data required for verified session analysis"
        ) from exc
    dt = datetime.fromtimestamp(60 * utc_minute, timezone.utc).astimezone(tz)
    bucket = "pre08" if dt.hour < 8 else "08to16" if dt.hour < 16 else "from16"
    return f"{dt.date().isoformat()} {bucket}"


def session(q):
    return local_bucket(int(q.receipt // 60)) if q.receipt is not None else "NO_UTC"


def clock(q):
    return q.receipt if q.receipt is not None else q.ts


@dataclass(slots=True)
class Bar:
    start: int
    o: float
    h: float
    low: float
    c: float

    @property
    def sign(self):
        return (self.c > self.o) - (self.c < self.o)


@dataclass(frozen=True, slots=True)
class Frame:
    last: int  # start stamp of the last CLOSED M1
    side: int
    run: int  # includes only observed adjacent, non-doji, same-sign bodies
    m5: int  # direction of last CLOSED five-minute bid body
    atr: float
    er: float
    regime: str
    alternates: bool
    quiet: bool
    hot_flips: bool
    turn: bool  # first CLOSED M1 of the prospective t2 after opposite t1
    t1: int  # length of the just-finished t1, 0 when left-censored/unknown
    t2_expected: float | None
    # Estimate for the other direction, without waiting for the current run to flip.
    early_t2_expected: float | None


class History:
    """Keep precisely the last 30 whole chart minutes, not the forming candle."""

    def __init__(self):
        self.closed = deque(maxlen=30)
        self.forming = None
        self.usable = False
        self.frame = None

    def update(self, q, m5):
        t = int(q.ts // 60) * 60
        b = self.forming
        if b is not None and b.start == t:
            b.h, b.low, b.c = max(b.h, q.bid), min(b.low, q.bid), q.bid
            return False
        if b is not None and self.usable and b.start + 60 == t:
            self.closed.append(b)
        else:
            self.closed.clear()
        self.forming = Bar(t, q.bid, q.bid, q.bid, q.bid)
        self.usable = (b is not None and b.start + 60 == t) or q.ts == t
        self.frame = self.describe(list(self.closed), m5) if len(self.closed) == 30 else None
        return self.frame is not None

    @staticmethod
    def describe(bars, m5):
        signs = [b.sign for b in bars]
        prev = bars[0].o
        path = 0.0
        ranges = []
        for b in bars:
            path += abs(b.c - prev)
            ranges.append(max(b.h - b.low, abs(b.h - prev), abs(b.low - prev)))
            prev = b.c
        er = abs(prev - bars[0].o) / path if path > 0 else 0.0
        regime = "RANGE" if er <= 0.30 else "TREND" if er >= 0.60 else "MIXED"
        flips = [s * v < 0 for s, v in zip(signs, signs[1:], strict=False)]
        alt = all(flips[-3:])  # four strictly alternating non-dojis
        hot = sum(flips[-5:]) >= 3 and sum(ranges[-5:]) / 5 > 1.5 * sum(ranges[:-5]) / 25
        runs = [(k, len(list(g))) for k, g in groupby(signs)]
        s, n = runs[-1]

        # Neither left-censored first run nor unfinished last run is a training label.
        def expect(side):
            prior = [count for k, count in runs[1:-1] if k == side]
            return median(prior) if side and len(prior) >= 2 else None

        turn = bool(s and n == 1 and len(runs) >= 2 and runs[-2][0] == -s)
        return Frame(
            bars[-1].start,
            s,
            n,
            m5,
            sum(ranges[-14:]) / 14,
            er,
            regime,
            alt,
            sum(ranges[-5:]) / 5 < 0.7 * sum(ranges[:-5]) / 25,
            hot,
            turn,
            runs[-2][1] if turn and len(runs) > 2 else 0,
            expect(s),
            expect(-s) if len(runs) > 1 else None,
        )


@dataclass(frozen=True)
class Rule:
    name: str
    entry: str = "align"
    exit: str = "two_against"
    target: float = 0.0
    max_bars: int = 0
    wait: int = 0
    veto_alt: bool = True
    ladder: bool = False
    add_filter: str = ""
    native_window: bool = False


# These are operational choices, not parameters fitted to the evaluated day.
RULES = (
    Rule("ALIGN", ladder=True),
    Rule("CONFIRM2", entry="align2"),
    Rule("SIGNED_S1", entry="align_s1"),
    Rule("M5_SOURCE", entry="native_event", native_window=True),
    Rule("M1_WARM", native_window=True),
    Rule("S1_WARM", entry="align_s1", native_window=True),
    Rule("WAIT180", wait=180),
    Rule("ALLOW_ALT", veto_alt=False),
    Rule("TURN1", exit="one_against"),
    Rule("WARN_S1", exit="warning"),
    Rule("SCALP_SEC", exit="after_second"),
    Rule("SCALP_BAR", exit="after_bar"),
    Rule("STOP_ONLY", exit="protect"),
    *(Rule(f"TIME{n}", exit="protect", max_bars=n) for n in (2, 3)),
    *(Rule(f"BANK{p}", exit="protect", target=p) for p in (2, 3)),
    *(Rule(f"TIME{n}_OR{p}", exit="protect", max_bars=n, target=p) for n in (2, 3) for p in (2, 3)),
    Rule("RED1", exit="red1"),
    Rule("RED2", exit="red2"),
    Rule("PYR_S1", ladder=True, add_filter="seconds"),
    Rule("NO_HOT_ADDS", ladder=True, add_filter="hot"),
    Rule("HOT_SINGLE", ladder=True, add_filter="single"),
    Rule("ANY_TURN_2", entry="any_turn", exit="one_against", target=2, max_bars=3),
    Rule("RANGE_TIME", entry="range", exit="one_against", max_bars=3, ladder=True),
    Rule("RANGE_1", entry="range", exit="one_against", target=1, max_bars=3),
    Rule("RANGE_2", entry="range", exit="one_against", target=2, max_bars=3),
    Rule(
        "RANGE_ALLOW_ALT", entry="range", exit="one_against", target=2, max_bars=3, veto_alt=False
    ),
    Rule("ALL_WAVES", entry="range", exit="one_against"),
    Rule("T2_LONGER", entry="t2", exit="one_against"),
    Rule("T2_EARLY_S1", entry="early", exit="one_against"),
    Rule("TEHRAN_1_2", entry="clock", exit="one_against", max_bars=3),
    Rule("QUIET_1_2", entry="activity", exit="one_against", max_bars=3),
    Rule("SWITCH", entry="route"),
)
# Price every projection on the exact same accepted fills, with a common protective exit.
VIEWS = (
    ("ALIGN", 1, "base"),
    ("RISK_L1", 1, "risk"),
    ("ACCEL_L1", 1, "signal_l1"),
    ("EQUAL3", 3, "base"),
    ("GROW3", 3, "linear"),
    ("EQUAL10", 10, "base"),
    ("ACCEL10", 10, "signal"),
    ("RISK10", 10, "distance"),
    ("GROW10", 10, "linear"),
)
CONTROLS = {r.name: "ALIGN" for r in RULES if r.name != "ALIGN"} | {
    "M1_WARM": "M5_SOURCE",
    "S1_WARM": "M5_SOURCE",
    "RISK_L1": "ALIGN",
    "ACCEL_L1": "RISK_L1",
    "EQUAL3": "ALIGN",
    "GROW3": "EQUAL3",
    "GROW10": "EQUAL10",
    "EQUAL10": "ALIGN",
    "ACCEL10": "RISK10",
    "RISK10": "EQUAL10",
    "SCALP_SEC": "TURN1",
    "SCALP_BAR": "TURN1",
    "PYR_S1": "GROW10",
    "NO_HOT_ADDS": "GROW10",
    "HOT_SINGLE": "NO_HOT_ADDS",
    "RANGE_2": "ANY_TURN_2",
    "RANGE_1": "RANGE_2",
    "RANGE_ALLOW_ALT": "RANGE_2",
    "RANGE_TIME_ADD": "RANGE_TIME",
    "T2_LONGER": "ALL_WAVES",
    "T2_EARLY_S1": "T2_LONGER",
    "TEHRAN_1_2": "RANGE_2",
    "QUIET_1_2": "RANGE_2",
    **{r.name: "STOP_ONLY" for r in RULES if r.exit == "protect" and r.name != "STOP_ONLY"},
}


@dataclass(frozen=True, slots=True)
class Close:
    index: int
    net: float
    green: bool


class Stats:
    def __init__(self):
        self.closes = Counter()
        self.depth = Counter()
        self.net = self.loss = self.end_mark = self.closed_cost = self.cens_cost = 0.0
        self.worst = self.dd = self.peak_lots = 0.0
        self.worst_close = None
        self.seg_bank = self.seg_peak = 0.0
        self.exits = Counter()
        self.periods = defaultdict(Counter)
        self.regimes = defaultdict(Counter)
        self.paired = {}  # ex post only, unambiguous (quote index across this input, side)
        self.holds = []

    def mark(self, pnl):
        eq = self.seg_bank + pnl
        self.seg_peak = max(self.seg_peak, eq)
        self.dd = max(self.dd, self.seg_peak - eq)
        self.worst = min(self.worst, pnl)

    def settle(self, b, v, pnl, i, age, reason):
        self.mark(pnl)
        by = [self.closes, self.periods[b.period], self.regimes[b.regime]]
        self.depth[v.n] += 1
        if reason == "boundary":
            self.end_mark += pnl
            self.cens_cost += v.stress
            for c in by:
                c.update(censored=1, end_mark=pnl)
            return
        cents = lab.money(pnl)
        for c in by:
            c.update(
                closed=1,
                wins=int(cents > 0),
                losses=int(cents < 0),
                net=pnl,
                gross_loss=-pnl if cents < 0 else 0.0,
                green_to_loss=int(v.green and cents < 0),
            )
        self.net += pnl
        self.seg_bank += pnl
        self.loss += -pnl if cents < 0 else 0.0
        self.closed_cost += v.stress
        self.worst_close = pnl if self.worst_close is None else min(self.worst_close, pnl)
        self.exits[reason] += 1
        self.holds.append(age)
        self.paired[(b.index, b.side)] = Close(i, cents, v.green)

    def summary(self):
        c = self.closes

        def groups(items):
            return {p: {k: round(x, 2) for k, x in v.items()} for p, v in items.items()}

        return dict(
            entries=c["entries"],
            reentries=c["reentries"],
            closed=c["closed"],
            wins=c["wins"],
            losses=c["losses"],
            loss_pct=round(100 * c["losses"] / c["closed"], 2) if c["closed"] else None,
            net=lab.money(self.net),
            gross_loss=lab.money(self.loss),
            avg_loss=lab.money(self.loss / c["losses"]) if c["losses"] else None,
            stress_net=lab.money(self.net - self.closed_cost),
            censored=c["censored"],
            end_mark=lab.money(self.end_mark),
            marked=lab.money(self.net + self.end_mark),
            stress_marked=lab.money(self.net + self.end_mark - self.closed_cost - self.cens_cost),
            segment_dd=lab.money(self.dd),
            worst_basket_mark=lab.money(self.worst),
            worst_close=lab.money(self.worst_close) if self.worst_close is not None else None,
            green_to_loss=c["green_to_loss"],
            max_legs=max(self.depth, default=0),
            leg_counts=dict(self.depth),
            max_lot=round(self.peak_lots, 8),
            median_hold_s=round(median(self.holds), 2) if self.holds else None,
            exits=dict(self.exits),
            by_entry_session=groups(self.periods),
            by_entry_regime=groups(self.regimes),
        )


@dataclass(slots=True)
class View:
    cap: int
    mode: str
    stats: Stats
    volume: float = 0.0
    offset: float = 0.0  # sum of side*(fill-first_fill)*lot, avoids large notional subtraction
    stress: float = 0.0
    green: bool = False
    n: int = 0

    def fill(self, quantity, relative, spread, unit):
        self.n += 1
        self.volume += quantity
        self.offset += quantity * relative
        self.stress += quantity * spread * unit
        self.stats.peak_lots = max(self.stats.peak_lots, self.volume)

    def pnl(self, gain, unit, fee):
        return (gain * self.volume - self.offset) * unit - fee * self.volume


@dataclass(slots=True)
class Basket:
    index: int
    side: int
    opened: float  # chart coordinate, candle membership only
    instant: float  # receipt when verified; otherwise legacy chart coordinate
    period: str
    regime: str
    mode: str  # entry rule actually used by this simulated engine
    entry: float
    spread: float
    unit: float
    lot: float
    dist: float
    risk: float
    stop_gain: float  # signed price gain at protective stop, relative to L1
    exit: str
    target: float
    max_bars: int
    ladder: bool
    views: list[View]
    fills: list = field(
        default_factory=list
    )  # (signed relative fill, aligned S1, distance-sized lot)
    last_fill: float = 0.0
    last_attempt: int = -1
    bars: int = 0
    due: float | None = None
    confirm_minute: int | None = None


def trigger(mode, f, fast, q, forming_open):
    if mode.startswith("align"):
        if (
            f.m5 != f.side
            or (mode == "align2" and f.run < 2)
            or (mode == "align_s1" and fast != f.side)
        ):
            return 0
        return f.side
    if mode != "any_turn" and f.regime != "RANGE":
        return 0
    if mode == "early":
        # Before the first counter M1 closes: only a forecast, never its turning-point price.
        s = -f.side
        return (
            s
            if s
            and f.early_t2_expected is not None
            and f.early_t2_expected > f.run
            and fast == s
            and s * (q.bid - forming_open) > 0
            else 0
        )
    if not f.turn or (
        mode == "t2" and not (f.t1 and f.t2_expected is not None and f.t2_expected > f.t1)
    ):
        return 0
    return f.side


class Engine:
    def __init__(self, rule, spec, costs, *, offer_gate: Callable[[int], bool] | None = None):
        self.offer_gate = offer_gate  # optional offline thinning; sees ONLY the current quote index
        self.r, self.spec, self.costs = rule, spec, costs
        self.base = round(
            math.ceil(spec.volume_min / spec.volume_step - 1e-9) * spec.volume_step, 8
        )
        self.cap = min(
            55 * self.base, 0.06 if spec.symbol == lab.GOLD else math.inf, costs.lot_cap or math.inf
        )
        if rule.name == "ALIGN":
            self.views = VIEWS
        elif rule.name == "RANGE_TIME":
            self.views = (("RANGE_TIME", 1, "base"), ("RANGE_TIME_ADD", 10, "linear"))
        else:
            self.views = ((rule.name, 10 if rule.ladder or rule.entry == "route" else 1, "linear"),)
        self.stats = {n: Stats() for n, *_ in self.views}
        self.gates = Counter()
        self.examples = []
        self.first_in_episode = {}
        self.opportunities = []
        self.handoffs = Counter()
        self.transitions = Counter()
        self.signal_gaps = []
        self.entry_gaps = []
        self.reset()

    def reset(self):
        for st in self.stats.values():
            st.seg_bank = st.seg_peak = 0.0
        self.b = None
        self.last_signal = -1
        self.evaluated = -1
        self.started_flat = False
        self.closed_at = None
        self.closed_instant = None
        self.source = None
        self.fresh_signal = None

    def settle(self, i, q, reason):
        b = self.b
        gain = b.side * (q.mark(b.side) - b.entry)
        for v in b.views:
            v.stats.settle(
                b, v, v.pnl(gain, b.unit, self.costs.fee), i, max(0.0, clock(q) - b.instant), reason
            )
        self.b = None
        self.closed_at = q.ts
        self.closed_instant = clock(q)
        self.source = (b.mode, b.side)
        self.fresh_signal = None

    def try_open(self, i, q, f, fast, unit, period, episode, forming_open, native_side):
        r = self.r
        mode = r.entry
        exit_name, target, max_bars, ladder = r.exit, r.target, r.max_bars, r.ladder
        if mode == "route":  # decide before entry; never relabel a losing trade as another regime
            if f.regime == "RANGE":
                mode, exit_name, target, max_bars = (
                    "range",
                    "one_against",
                    1.0 if f.quiet else 2.0,
                    3,
                )
            elif f.regime == "TREND" and not f.hot_flips:
                mode, ladder = "align", True
            else:
                mode, exit_name = "align", "after_bar"
        if mode == "clock":
            if q.receipt is None:
                return
            target = 2.0 if period.endswith("from16") else 1.0
        elif mode == "activity":
            target = 1.0 if f.quiet else 2.0
        side = native_side if mode == "native_event" else trigger(mode, f, fast, q, forming_open)
        if not side:
            return
        self.last_signal = f.last  # one candidate per completed M1, including all rejected offers
        g = self.gates
        g["signals"] += 1
        if self.offer_gate is not None and not self.offer_gate(i):
            g["blind_skip"] += 1
            return  # last_signal already consumed this offer; no intrabar redraw
        if r.name == "ALIGN":
            self.opportunities.append(i)  # ledger overlay ex post only
        if self.b is not None:
            g["occupied"] += 1
            return
        if self.closed_at is not None:
            needed = f.last - (60 if mode == "align2" else 0)
            if needed < self.closed_at or q.ts <= self.closed_at:
                g["need_fresh_bar"] += 1
                return
            if self.fresh_signal is None:
                self.fresh_signal = (clock(q), mode, side)
                self.signal_gaps.append(max(0.0, clock(q) - self.closed_instant))
            if r.wait and clock(q) - self.closed_instant < r.wait:
                g["cooldown"] += 1
                return
        if r.veto_alt and f.alternates:
            g["alternating"] += 1
            return
        lot = self.base
        fee = self.costs.fee
        if (
            unit is None
            or not math.isfinite(unit)
            or unit <= 0
            or q.spread <= 0
            or f.atr <= 0
            or not lab.legal(lot, self.spec)
        ):
            g["no_unit_spread_or_size"] += 1
            return
        dist = max(1.6 * f.atr, 3 * q.spread)
        per_lot = (dist + q.spread) * unit + fee
        risk = per_lot * lot  # stress one additional spread past stop
        if risk > BUDGET + 1e-9 or lot > self.cap + 1e-9:
            g["L1_cap_or_risk"] += 1
            return
        views = [View(limit, how, self.stats[name]) for name, limit, how in self.views]
        b = self.b = Basket(
            i,
            side,
            q.ts,
            clock(q),
            period,
            f.regime,
            mode,
            q.fill(side),
            q.spread,
            unit,
            lot,
            dist,
            risk,
            -dist,
            exit_name,
            target,
            max_bars,
            ladder,
            views,
        )
        b.fills = [(0.0, False, lot)]
        b.last_fill = q.ts
        for v in views:
            size = lot
            if v.mode == "risk" or (v.mode == "signal_l1" and fast == side):
                limit = min(
                    self.cap, BUDGET / per_lot, 2 * lot if v.mode == "signal_l1" else math.inf
                )
                size = max(
                    lot,
                    round(
                        math.floor(limit / self.spec.volume_step + 1e-10) * self.spec.volume_step, 8
                    ),
                )
            v.fill(size, 0.0, q.spread, unit)
            for c in (v.stats.closes, v.stats.periods[period], v.stats.regimes[f.regime]):
                c.update(entries=1, reentries=int(self.source is not None))
        if self.source is not None:
            first, first_mode, first_side = self.fresh_signal
            self.entry_gaps.append(max(0.0, clock(q) - first))
            self.transitions[
                f"{self.source[0]}:{self.source[1]:+} -> {first_mode}:{first_side:+} -> {mode}:{side:+}"
            ] += 1
        self.source = None
        if (
            r.name in ("ALIGN", "SIGNED_S1", "CONFIRM2", "M1_WARM", "S1_WARM")
            and episode is not None
        ):
            self.first_in_episode.setdefault((episode, side), (i, clock(q), b.entry))
        if len(self.examples) < 2:
            self.examples.append(
                dict(
                    chart=lab.chart_label(q.ts),
                    receipt=lab.utc(q.receipt) if q.receipt is not None else None,
                    side="BUY" if side == 1 else "SELL",
                    entry=b.entry,
                    m1=f.side,
                    m5=f.m5,
                    regime=f.regime,
                    t1=f.t1 if mode != "early" else f.run,
                    expected_t2=f.early_t2_expected if mode == "early" else f.t2_expected,
                )
            )

    def add(self, q, f, fast, unit):
        b = self.b
        n = len(b.fills) + 1
        s = b.side
        if (
            n > 10
            or b.last_attempt == f.last
            or f.last - 60 < b.last_fill
            or f.side != s
            or f.m5 != s
            or f.run < 2
        ):
            return
        if self.r.add_filter == "seconds" and fast != s:
            return
        b.last_attempt = f.last
        if (self.r.add_filter in ("hot", "single") and f.hot_flips) or (
            self.r.entry == "route" and (f.hot_flips or f.regime != "TREND")
        ):
            self.gates["add_no_stack_regime"] += 1
            return
        gain = s * (q.mark(s) - b.entry)
        rel = s * (q.fill(s) - b.entry)
        fee = self.costs.fee
        size = round(n * b.lot, 8)
        if unit is None or not math.isfinite(unit) or unit <= 0 or q.spread <= 0:
            self.gates["add_no_fx_or_spread"] += 1
            return
        if not lab.legal(size, self.spec):
            self.gates["add_size"] += 1
            return
        # Compare four sizing schedules on identical accepted fills. All use the same basket
        # budget. A smaller early position can lock in LESS profit than the linear master.
        # Distance mode also aims to risk no more than the original L1 per new leg alone.
        per_lot = (max(rel - b.stop_gain, 0.0) + q.spread) * max(b.unit, unit) + fee
        step = self.spec.volume_step
        distance = max(
            b.lot, min(size, round(math.floor(b.risk / per_lot / step + 1e-10) * step, 8))
        )
        trial = [*b.fills, (rel, fast == s, distance)]

        def schedule(mode):
            if mode == "base":
                return [b.lot] * n
            if mode == "distance":
                return [d for _, _, d in trial]
            return [
                round(k * b.lot, 8) if mode == "linear" or acc else b.lot
                for k, (_, acc, _) in enumerate(trial, 1)
            ]

        quantities = {}
        for mode in ("linear", "base", "distance", "signal"):
            lots = schedule(mode)
            total = sum(lots)
            if total > self.cap + 1e-9:
                self.gates["add_lot_cap"] += 1
                return
            offset = sum(x * v for (x, _, _), v in zip(trial, lots, strict=True))
            for u in (b.unit, unit):
                if (
                    any((gain - x) * u <= fee for x, _, _ in b.fills)
                    or (gain * total - offset) * u - total * fee <= 0
                ):
                    self.gates["add_not_green"] += 1
                    return
                at_stop = ((b.stop_gain - q.spread) * total - offset) * u - total * fee
                if b.stop_gain * u < fee or at_stop < -b.risk - 1e-9:
                    self.gates["add_stop_or_risk"] += 1
                    return
            quantities[mode] = lots[-1]
        # The open basket was executable on this quote immediately before paying for the add.
        for v in b.views:
            if n <= v.cap:
                before = v.pnl(gain, b.unit, fee)
                v.stats.mark(before)
                v.green |= lab.money(before) > 0
        b.fills = trial
        b.last_fill = q.ts
        self.gates["adds"] += 1
        for v in b.views:
            if n <= v.cap:
                v.fill(quantities[v.mode], rel, q.spread, b.unit)

    def exit_reason(self, q, f, roll, fast, forming_open):
        b = self.b
        s = b.side
        gain = s * (q.mark(s) - b.entry)
        post = roll and f.last >= b.opened
        if post:
            b.bars += 1
        # Stop wins ties. Never use a theoretical price at the time/target/stop boundary.
        if gain <= b.stop_gain:
            return "locked_stop" if b.stop_gain >= 0 else "hard_stop"
        if self.r.add_filter == "single" and f.hot_flips and len(b.fills) > 1:
            return "became_hot_while_stacked"
        if b.target and (gain * b.unit - self.costs.fee) * b.lot >= b.target - 1e-10:
            return "cash_target"
        if b.mode == "early" and roll and f.last == int(b.opened // 60) * 60 and f.side != s:
            return "unconfirmed_turn"
        if (
            b.exit == "warning"
            and q.ts > b.opened
            and fast == -s
            and s * (q.bid - forming_open) < 0
        ):
            return "intra_M1_warning"
        if (
            post
            and f.side == -s
            and b.exit != "protect"
            and (
                b.exit in ("one_against", "after_second", "after_bar")
                or (f.run >= 2 and f.last - 60 >= b.opened)
            )
        ):
            return "M1_turn"
        if (
            post
            and b.exit in ("red1", "red2")
            and b.bars == (1 if b.exit == "red1" else 2)
            and gain <= -2 * b.spread + 1e-12
            and gain * b.unit - self.costs.fee < 0
        ):
            return "initial_red"
        if b.due is not None and clock(q) >= b.due:
            return "observed_second"
        if post and b.confirm_minute is not None and f.last > b.confirm_minute:
            return "extra_M1"
        if post and b.max_bars and b.bars >= b.max_bars:
            return "time_cap"
        if post and f.side == s:
            if b.exit == "after_second" and b.due is None:
                b.due = clock(q) + 1.0
            if b.exit == "after_bar" and b.confirm_minute is None:
                b.confirm_minute = f.last
        return None

    def step(self, i, q, f, roll, fast, unit, period, episode, forming_open, native_side=0):
        eligible_window = not self.r.native_window or episode is not None
        if not eligible_window and self.b is None:
            return
        if self.r.entry == "clock" and q.receipt is None:
            return
        if roll:
            if self.evaluated >= 0 and self.last_signal != self.evaluated and self.started_flat:
                self.gates["flat_minute_without_setup"] += 1
            self.evaluated = f.last
            self.started_flat = self.b is None
        b = self.b
        if b is not None:
            reason = self.exit_reason(q, f, roll, fast, forming_open)
            if reason:
                self.settle(i, q, reason)
            else:
                gain = b.side * (q.mark(b.side) - b.entry)
                if gain >= b.dist:
                    b.stop_gain = max(b.stop_gain, gain - b.dist)  # common L1-based trail
                if b.ladder:
                    self.add(q, f, fast, unit)
        if (
            eligible_window
            and self.last_signal != f.last
            and (
                roll
                or self.r.entry in ("align_s1", "early")
                or (self.r.entry == "native_event" and native_side)
            )
        ):
            self.try_open(i, q, f, fast, unit, period, episode, forming_open, native_side)
        if self.b is not None:
            b = self.b
            gain = b.side * (q.mark(b.side) - b.entry)
            for v in b.views:
                pnl = v.pnl(gain, b.unit, self.costs.fee)
                v.stats.mark(pnl)
                v.green |= lab.money(pnl) > 0

    def end(self, i, q):
        if self.b is not None:
            self.settle(i, q, "boundary")
        elif self.source is not None:
            self.handoffs[
                "fresh_but_no_entry"
                if self.fresh_signal is not None
                else "no_fresh_before_boundary"
            ] += 1


def same_entries(base, other):
    """Only same executable entry quote AND direction, both closed. Never a signal."""
    c = Counter()
    for key in base.keys() & other.keys():
        a, b = base[key], other[key]
        c["both_closed"] += 1
        if b.index < a.index:
            c["earlier"] += 1
            c["saved_green_loss"] += int(a.green and a.net < 0 <= b.net)
            c["smaller_green_loss"] += int(a.green and a.net < b.net < 0)
            c["cut_winner"] += int(a.net > 0 and b.net < a.net)
            c["lost_recovery"] += int(b.net <= 0 < a.net)
        c["delta_on_common"] += b.net - a.net
    return {
        k: round(c[k], 2)
        for k in (
            "both_closed",
            "earlier",
            "saved_green_loss",
            "smaller_green_loss",
            "cut_winner",
            "lost_recovery",
            "delta_on_common",
        )
    }


def middle(values):
    return round(median(values), 3) if values else None


def entry_timing(native, other, closed):
    leads = []
    prices = []
    examples = []
    failed = 0
    for k in sorted(native.keys() & other.keys()):
        i, t, fill = other[k]
        j, u, late = native[k]
        side = k[1]
        leads.append(u - t)
        prices.append(side * (late - fill))
        c = closed.get((i, side))
        failed += int(i < j and c is not None and c.index <= j and c.net < 0)
        if len(examples) < 2:
            examples.append(
                dict(side=side, lead_s=round(u - t, 3), model_fill=fill, native_fill=late)
            )
    extra = other.keys() - native.keys()
    return dict(
        common=len(leads),
        earlier=sum(x > 0 for x in leads),
        same_clock=sum(x == 0 for x in leads),
        median_lead_s=middle(leads),
        median_signed_price_advantage=round(median(prices), 9) if prices else None,
        lost_before_native=failed,
        model_only=len(extra),
        native_only=len(native.keys() - other.keys()),
        model_only_closed_loss=sum(
            (c := closed.get((other[k][0], k[1]))) is not None and c.net < 0 for k in extra
        ),
        examples=examples,
    )


class WaveCheck:
    """Post-decision scoring of ALL observable range turns, including failed predictions and boundaries."""

    def __init__(self):
        self.counts = defaultdict(Counter)
        self.pending = None

    def observe(self, f):
        if self.pending:
            group, side, t1, n = self.pending
            if f.side == side:
                self.pending = (group, side, t1, n + 1)
            else:
                self.counts[group]["longer" if n > t1 else "not_longer"] += 1
                self.pending = None
        if f.regime == "RANGE" and f.turn and f.t1:
            group = (
                "no_history"
                if f.t2_expected is None
                else "predict_longer"
                if f.t2_expected > f.t1
                else "predict_not_longer"
            )
            self.pending = (group, f.side, f.t1, 1)
            self.counts[group]["turns"] += 1

    def end(self):
        if self.pending:
            self.counts[self.pending[0]]["censored"] += 1
            self.pending = None


class EngineFeed:
    """One symbol, file day and clock domain. Each supplied engine owns its basket state."""

    def __init__(self, engines: dict[str, Engine]):
        self.engines = engines
        self.waves = WaveCheck()
        self.exposure = defaultdict(Counter)
        self.frames = Counter()
        self.native = {}
        self.episode = None
        self.history = None
        self.warm_ticks = 0
        self.has_utc = None

    def begin(self):
        self.history = History()
        self.prior = None
        self.episode = None
        self.m5 = None
        for e in self.engines.values():
            e.reset()

    def step(self, i, q, sig, m5, unit, native_warm, native_entry):
        self.has_utc = q.receipt is not None
        roll = self.history.update(q, m5)
        f = self.history.frame
        if f is None:
            return
        self.warm_ticks += 1
        p = session(q)
        exp = self.exposure[p]
        exp["quotes"] += 1
        exp["spread_sum"] += q.spread
        if roll:
            exp["closed_minutes"] += 1
            exp["atr_sum"] += f.atr
            self.frames[f.regime] += 1
            self.frames["strict_alternation"] += int(f.alternates)
            self.frames["hot_flips"] += int(f.hot_flips)
            self.frames["quiet"] += int(f.quiet)
            self.waves.observe(f)
        now = clock(q)
        if self.prior is not None:
            then, oldp, bid, ask = self.prior
            # Receipt gaps >30s already broke the segment: at most one Tehran boundary.
            if oldp != p:
                split = math.floor(now / 60) * 60
                self.exposure[oldp]["seconds"] += split - then
                exp["seconds"] += now - split
            else:
                now = max(then, now)  # mild legacy chart re-anchoring is not extra time
                exp["seconds"] += now - then
            exp["changes"] += int((bid, ask) != (q.bid, q.ask))
        self.prior = now, p, q.bid, q.ask
        if native_warm:
            if m5 != self.m5:
                self.episode = i
                self.m5 = m5
            if native_entry:
                self.native.setdefault((self.episode, native_entry), (i, now, q.fill(native_entry)))
        episode = self.episode if native_warm else None
        for e in self.engines.values():
            e.step(
                i,
                q,
                f,
                roll,
                sig.tick_direction,
                unit,
                p,
                episode,
                self.history.forming.o,
                native_entry,
            )

    def end(self, i, q):
        for e in self.engines.values():
            e.end(i, q)
        self.waves.end()


class Run(EngineFeed):
    def __init__(self, spec, costs):
        super().__init__({r.name: Engine(r, spec, costs) for r in RULES})

    def report(self):
        skipped = {"TEHRAN_1_2": "requires verified receipt"} if self.has_utc is False else {}
        active = {n: e for n, e in self.engines.items() if n not in skipped}
        stats = {n: s for e in active.values() for n, s in e.stats.items()}
        arms = {n: s.summary() for n, s in stats.items()}
        activity = {}
        for p, x in self.exposure.items():
            sec = x["seconds"]
            activity[p] = dict(
                warm_seconds=round(sec, 3),
                quotes=x["quotes"],
                changed_quotes=x["changes"],
                changes_per_hour=round(3600 * x["changes"] / sec, 2) if sec else None,
                avg_spread=round(x["spread_sum"] / x["quotes"], 9),
                avg_prior_atr=round(x["atr_sum"] / x["closed_minutes"], 9)
                if x["closed_minutes"]
                else None,
            )
            for v in arms.values():
                cohort = v["by_entry_session"].setdefault(p, {"entries": 0})
                cohort["entries_per_warm_hour"] = (
                    round(3600 * cohort["entries"] / sec, 2) if sec else None
                )
        effects = {}
        pairs = [(a, b) for b, a in CONTROLS.items()] + [
            ("GROW3", "GROW10"),
            ("RANGE_TIME", "RANGE_2"),
            ("TURN1", "RANGE_TIME"),
            ("ALIGN", "ACCEL_L1"),
            ("M1_WARM", "S1_WARM"),
        ]
        for a, b in pairs:
            if a not in stats or b not in stats:
                continue
            effects[f"{b}-{a}"] = dict(
                delta={
                    k: lab.money(arms[b][k] - arms[a][k])
                    for k in (
                        "entries",
                        "reentries",
                        "closed",
                        "losses",
                        "net",
                        "gross_loss",
                        "marked",
                        "stress_marked",
                        "segment_dd",
                    )
                },
                same=same_entries(stats[a].paired, stats[b].paired),
            )
        return dict(
            warm_quotes=self.warm_ticks,
            skipped_policies=skipped,
            minutes=dict(self.frames),
            activity=activity,
            waves={k: dict(v) for k, v in self.waves.counts.items()},
            arms=arms,
            effects=effects,
            gates={n: dict(e.gates) for n, e in active.items()},
            handoffs={
                n: dict(
                    transitions=dict(e.transitions),
                    exit_to_first_fresh_n=len(e.signal_gaps),
                    median_exit_to_first_fresh_s=middle(e.signal_gaps),
                    median_fresh_to_entry_s=middle(e.entry_gaps),
                    **e.handoffs,
                )
                for n, e in active.items()
            },
            timing_vs_native={
                n: entry_timing(self.native, self.engines[n].first_in_episode, stats[n].paired)
                for n in ("ALIGN", "CONFIRM2", "SIGNED_S1", "M1_WARM", "S1_WARM")
            },
            first_entries={
                n: self.engines[n].examples for n in ("ALIGN", "T2_LONGER", "T2_EARLY_S1", "SWITCH")
            },
        )


def ledger_overlap(opportunities, intervals, native_name):
    """Descriptive ONLY, after replay: strict interiors of exactly matched, eventually closed paths.

    A missing interval isn't evidence that the worker was flat or a router actually vetoed.
    """
    counts = Counter()
    intervals = iter(sorted(intervals))
    upcoming = next(intervals, None)
    active = []
    for i in opportunities:
        while upcoming and upcoming[0] < i:
            active.append(upcoming)
            upcoming = next(intervals, None)
        active = [v for v in active if v[1] > i]
        names = {v[2] for v in active if v[2]}
        native = native_name in names
        sibling = bool(names - {native_name})
        key = (
            "both_open"
            if native and sibling
            else "native_open"
            if native
            else "sibling_open"
            if sibling
            else "unknown"
        )
        counts[key] += 1
    return dict(counts)


def comparison_table(report, stream):
    """Small spreadsheet of explicit contrasts. Never pool clock domains, symbols or days."""
    w = csv.writer(stream, delimiter="\t", lineterminator="\n")
    w.writerow(
        (
            "file_day",
            "symbol",
            "clock",
            "policy",
            "control",
            "entries",
            "control_entries",
            "closed",
            "control_closed",
            "losses",
            "gross_loss_usd",
            "gross_loss_saved_usd",
            "net_usd",
            "delta_net_usd",
            "censored",
            "control_censored",
            "delta_stress_marked_usd",
            "segment_dd_usd",
            "delta_segment_dd_usd",
            "common_closed",
            "saved_green_loss",
            "lost_recoveries",
            "cut_winners",
        )
    )
    for day in report.get("separate_days", [report]):
        for sym, groups in day["symbols"].items():
            for domain in ("VERIFIED", "LEGACY_CHART"):
                model = groups.get(domain, {}).get("owner", {})
                if not model.get("warm_quotes"):
                    continue
                for contrast, e in model["effects"].items():
                    name, base = contrast.split("-")
                    v = model["arms"][name]
                    a = model["arms"][base]
                    delta, same = e["delta"], e["same"]
                    w.writerow(
                        (
                            day["day_file"],
                            sym,
                            domain,
                            name,
                            base,
                            v["entries"],
                            a["entries"],
                            v["closed"],
                            a["closed"],
                            v["losses"],
                            v["gross_loss"],
                            lab.money(-delta["gross_loss"]),
                            v["net"],
                            delta["net"],
                            v["censored"],
                            a["censored"],
                            delta["stress_marked"],
                            v["segment_dd"],
                            delta["segment_dd"],
                            same["both_closed"],
                            same["saved_green_loss"],
                            same["lost_recovery"],
                            same["cut_winner"],
                        )
                    )


def display(d):
    print(
        f"  OWNER MODEL (not deals): warm quotes={d['warm_quotes']}, closed M1 regimes={d['minutes']}"
    )
    if not d["warm_quotes"]:
        print("    NO RESULT: no continuous 30 complete M1s.")
        return
    print("    policy           in/re  N/L  loss$   net$  cens/mark$  stressTotal$  segDD$  legs")
    for name, v in d["arms"].items():
        print(
            f"    {name:16} {v['entries']}/{v['reentries']} {v['closed']}/{v['losses']} "
            f"{v['gross_loss']:7.2f} {v['net']:8.2f} {v['censored']}/{v['end_mark']:.2f} "
            f"{v['stress_marked']:9.2f} {v['segment_dd']:8.2f} {v['max_legs']}"
        )
    for n in ("SCALP_SEC", "SCALP_BAR", "RED1", "RED2"):
        e = d["effects"][f"{n}-{CONTROLS[n]}"]
        print(f"    SAME {n}-{CONTROLS[n]}: {e['same']}")
    print(f"    WAVE (all observable range turns, not just entries): {d['waves']}")
    for p, v in d["activity"].items():
        print(f"    ACT {p}: {v}; ALIGN entry cohort: {d['arms']['ALIGN']['by_entry_session'][p]}")
    print(
        f"    LEAD S1_WARM vs native M5 (common warm episodes): {d['timing_vs_native']['S1_WARM']}"
    )
    print(f"    FLOW ALIGN: {d['gates']['ALIGN']}; {d['handoffs']['ALIGN']}")
    if "matched_ledger_at_ALIGN" in d:
        print(
            f"    Observed intervals at ALIGN offers (NOT router decisions): {d['matched_ledger_at_ALIGN']}"
        )
