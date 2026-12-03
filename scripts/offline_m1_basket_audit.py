#!/usr/bin/env python3
"""Paired, journal-anchored study of closed M1 entries, exits and winner-only adds.

Input: a V5.16 day's local recorder and strategy-close JSONL files. Never opens a
bridge, loads dotenv, starts a worker, submits orders or writes to the input tree.
Original entries/exit events are held fixed, NOT regenerated using a different
engine. This measures interventions on recorded opportunities, not a portfolio
backtest with new signals after early exits. See docs/OFFLINE-M1-BASKET-FA.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from statistics import median

src = Path(__file__).resolve().parents[1] / "src"
if (src / "trade_mcp").is_dir():
    sys.path.insert(0, str(src))

from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS, AlpariSymbolSpec  # noqa: E402

GOLD = "XAUUSD_i"
JOURNALS = ("gold_demo_v5_trades.jsonl", "multi_symbol_aw_v5_trades.jsonl")
ARMS = ("BASE", "VETO2", "ALIGN2", "EXIT2", "EXIT3", "GUARD1", "ADD1", "GUARD2", "ADD2")
ENDPOINT_FAILURE = "missing/ambiguous exact fill tick"
GAP = 30.0  # seconds; frozen recorder heartbeat is normally at most 10 s apart


def number(v):
    if isinstance(v, bool):
        raise ValueError("boolean number")
    x = float(v)
    if not math.isfinite(x):
        raise ValueError("non-finite number")
    return x


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec="milliseconds")


def prefix_rows(path, size, meta, *, source=None):
    """Pin complete lines in the original append order; identify the input, not the machine."""
    h = hashlib.sha256()
    handle = path.open("rb") if source is None else nullcontext(source)
    with handle as f:
        left = size
        while left:
            line = f.readline(left)
            if not line:
                raise ValueError(f"{path.name}: file shortened while reading; use a frozen copy")
            h.update(line)
            left -= len(line)
            if not line.endswith(b"\n"):
                meta["partial_tail"] += 1
                break
            try:
                r = json.loads(line)
                if not isinstance(r, dict):
                    raise ValueError
            except (ValueError, UnicodeError):
                meta["malformed"] += 1
                r = {}
            yield r
    meta["bytes"], meta["sha256"] = size, h.hexdigest()


@dataclass(frozen=True, slots=True)
class Quote:
    ts: float  # chart coordinate, for engine timestamps & candle buckets
    receipt: float  # observed UTC, for study inclusion & cross-symbol ordering
    bid: float
    ask: float
    segment: int

    def fill(self, side):
        return self.ask if side == 1 else self.bid

    def mark(self, side):
        return self.bid if side == 1 else self.ask

    @property
    def spread(self):
        return self.ask - self.bid


class Tape:
    def __init__(
        self,
        path,
        size,
        start,
        until,
        endpoints,
        *,
        diagnose=False,
        source=None,
        expected_symbol=None,
    ):
        self.rows: list[Quote] = []
        self.index: dict[float, int] = {}
        self.meta = Counter()
        cut = True
        seg = 0
        # Forensics only: remember *why* an exact label was rejected, never its
        # price. In particular, do not invent a receipt for historical rows.
        self.rejected_endpoints: dict[float, set[str]] = defaultdict(set)

        def note_rejection(row, why):
            try:
                key = round(number(row.get("ts")), 3)
            except (TypeError, ValueError, OverflowError):
                return
            if key in endpoints:
                self.rejected_endpoints[key].add(why)

        for r in prefix_rows(path, size, self.meta, source=source):
            try:
                if "received_ts_utc" not in r or r.get("ts_basis") != "mt5_chart":
                    self.meta["unverified_clock"] += 1
                    if diagnose:
                        old_shape = "ts_basis" not in r and "received_ts_utc" not in r and "ts" in r
                        self.meta["both_clock_fields_absent"] += int(old_shape)
                        note_rejection(r, "no_clock_fields" if old_shape else "unverified_clock")
                    cut = True
                    continue
                receipt = number(r["received_ts_utc"])
                if not start <= receipt < until:
                    self.meta["outside_window"] += 1
                    if diagnose:
                        note_rejection(r, "outside_utc_window")
                    cut = True
                    continue
                if (
                    expected_symbol is not None
                    and r.get("symbol", expected_symbol) != expected_symbol
                ):
                    self.meta["wrong_symbol"] += 1
                    cut = True
                    continue
                ts, bid, ask = (number(r[k]) for k in ("ts", "bid", "ask"))
                if not (0 < ts < 253402300799 and 0 < bid <= ask <= 1e12):
                    raise ValueError
            except (KeyError, ValueError, TypeError, OverflowError):
                self.meta["bad_quote"] += 1
                if diagnose:
                    note_rejection(r, "bad_quote_or_clock")
                cut = True
                continue
            if self.rows:
                prev = self.rows[-1]
                if (ts, receipt, bid, ask) == (prev.ts, prev.receipt, prev.bid, prev.ask):
                    self.meta["duplicates"] += 1
                    continue
                # Mild re-anchoring within ONE minute: keep *every* price in observed
                # order. Crossing a minute backwards or a missing path breaks the segment.
                cut |= (
                    not 0 <= receipt - prev.receipt <= GAP
                    or ts - prev.ts > GAP
                    or ts < prev.ts - 1.5
                    or int(ts // 60) < int(prev.ts // 60)
                )
            if cut:
                seg += 1
                cut = False
            stamp = round(ts, 3)
            if stamp in endpoints:
                self.index[stamp] = -1 if stamp in self.index else len(self.rows)
            self.rows.append(Quote(ts, receipt, bid, ask, seg))
        self.meta.update(rows=len(self.rows), segments=seg)


@dataclass(frozen=True)
class Wave:
    symbol: str
    engine: str
    side: int
    opened: float
    closed: float
    recorded: float
    entry: float
    exit: float
    lot: float
    pnl: float
    simple: bool
    reason: str = "unknown"
    named_engine: bool = True


def read_journal(path, size, start, until, meta):
    waves = {}
    conflicts = set()
    for r in prefix_rows(path, size, meta):
        try:
            stamp = datetime.fromisoformat(r["recorded_utc"].replace("Z", "+00:00"))
            if stamp.utcoffset() is None:
                raise ValueError
            t = stamp.timestamp()
        except (KeyError, AttributeError, ValueError, OverflowError):
            meta["unverified_recorded_utc"] += 1
            continue
        if not start <= t < until:
            continue
        try:
            symbol = r["symbol"]
            if (
                symbol not in DEFAULT_ALPARI_SPECS
                or (symbol == GOLD) != (path.name == JOURNALS[0])
                or r.get("paper_only") is False
            ):
                raise ValueError
            side = {"buy": 1, "sell": -1}[r["side"].lower()]
            opened, closed, entry, exit_px, lot, pnl = (
                number(r[k])
                for k in (
                    "opened_at",
                    "closed_at",
                    "avg_entry",
                    "exit_price",
                    "total_volume",
                    "net_pnl_usd",
                )
            )
            if not (0 < opened <= closed and min(entry, exit_px, lot) > 0):
                raise ValueError
            engine = str(r.get("engine") or r.get("_engine") or "UNKNOWN")
            reason = str(r.get("exit_reason") or r.get("close_reason") or "").lower()
            simple = (
                r.get("legs_count") == 1
                and not reason.startswith("p50+")
                and not r.get("partial_taken")
                and not r.get("partial_closed_vol")
                and not r.get("banked_pnl_usd")
            )
            w = Wave(
                symbol,
                engine,
                side,
                opened,
                closed,
                t,
                entry,
                exit_px,
                lot,
                pnl,
                simple,
                reason or "unknown",
                bool(r.get("engine")),
            )
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            meta["invalid_day_row"] += 1
            continue
        key = (symbol, engine, side, opened, closed)
        if key in waves:
            meta["duplicate_key"] += 1
            old = waves[key]
            if (old.entry, old.exit, old.lot, old.pnl, old.simple) != (
                entry,
                exit_px,
                lot,
                pnl,
                simple,
            ):
                conflicts.add(key)
            elif (w.reason, w.named_engine) != (old.reason, old.named_engine):
                waves[key] = replace(
                    old,
                    reason=old.reason if old.reason == w.reason else "ambiguous",
                    named_engine=old.named_engine or w.named_engine,
                )
        else:
            waves[key] = w
    meta["conflicting_keys"] = len(conflicts)
    return [w for k, w in waves.items() if k not in conflicts]


@dataclass
class Minute:
    start: int
    open: float
    last: Quote

    @property
    def sign(self):
        return (self.last.bid > self.open) - (self.last.bid < self.open)


class Candles:
    """MT5-style bid bodies. No decision at a theoretical minute end without a quote."""

    def __init__(self):
        self.forming = None
        self.closed = deque(maxlen=5)
        self.m5 = 0
        self.usable = False

    def update(self, q):
        start = int(q.ts // 60) * 60
        b = self.forming
        if b and b.start == start:
            b.last = q
            return False
        if b and self.usable and b.start == start - 60:
            self.closed.append(b)
        else:
            self.closed.clear()
            self.m5 = 0
        if start % 300 == 0:
            self.m5 = 0
            if len(self.closed) == 5 and self.closed[0].start == start - 300:
                move = self.closed[-1].last.bid - self.closed[0].open
                self.m5 = (move > 0) - (move < 0)
        self.forming = Minute(start, q.bid, q)
        self.usable = b is not None or q.ts == start  # initial partial bucket is not testimony
        return bool(self.closed)

    def streak(self, n, side, since=0.0):
        return (
            len(self.closed) >= n
            and self.closed[-n].start >= since
            and all(self.closed[-i].sign == side for i in range(1, n + 1))
        )


class Rates:
    """As-of quote of another symbol, never interpolate, backfill, or use its day's median."""

    def __init__(self, tape):
        self.times = [q.receipt for q in tape.rows]
        self.bids = [q.bid for q in tape.rows]
        if any(b < a for a, b in zip(self.times, self.times[1:], strict=False)):
            self.times.clear()
            self.bids.clear()  # ambiguous receipt clock

    def bid_at(self, now):
        i = bisect_right(self.times, now) - 1
        return self.bids[i] if i >= 0 and now - self.times[i] <= GAP else None


def usd_unit(spec: AlpariSymbolSpec, q: Quote, fx: dict[str, Rates]) -> float | None:
    """A fixed price-to-USD factor per opportunity, checked against the journal later."""
    if spec.usd_per_unit_override > 0:
        return spec.usd_per_unit_override
    if spec.currency_profit == "USD":
        return spec.contract_size
    jpy = (
        q.bid
        if spec.symbol == "USDJPY_i"
        else fx["USDJPY_i"].bid_at(q.receipt)
        if "USDJPY_i" in fx
        else None
    )
    if jpy and spec.currency_profit == "JPY":
        return spec.contract_size / jpy
    eur = fx["EURJPY_i"].bid_at(q.receipt) if "EURJPY_i" in fx else None
    if eur and jpy and spec.currency_profit == "EUR":
        return spec.contract_size * eur / jpy
    return None


def legal(lot: float, spec: AlpariSymbolSpec) -> bool:
    return lot >= spec.volume_min - 1e-9 and math.isclose(
        lot / spec.volume_step, round(lot / spec.volume_step), rel_tol=0, abs_tol=1e-7
    )


@dataclass(frozen=True)
class Limits:
    risk_usd: float = 5.60  # planned basket loss at L1 BE after adding; NOT a gap guarantee
    fee_per_lot: float = 0.0  # modeled round-trip USD/lot, in addition to quoted spread
    max_total_lot: float | None = None  # tighter desk/symbol ceiling when known
    add_require_m5: bool = False  # the original add proposal uses M1; stricter control is optional


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True)
class Outcome:
    pnl: float
    when: float
    reason: str
    stress_cost: float
    worst_mark: float
    added: float = 0.0
    blocked: bool = False


def matched_path(
    w: Wave, tape: Tape, spec: AlpariSymbolSpec, fx: dict[str, Rates]
) -> tuple[int, int, float] | str:
    """Exact executable single-leg path and independent USD unit, or a reason to abstain."""
    if not w.simple:
        return "partial/multileg/unknown path"
    if not legal(w.lot, spec):
        return "off-step L1 volume"
    rows = tape.rows
    lo, hi = (tape.index.get(round(t, 3), -1) for t in (w.opened, w.closed))
    if lo < 0 or hi < lo:
        return ENDPOINT_FAILURE
    first, last = rows[lo], rows[hi]
    if first.segment != last.segment:
        return "gap/bad clock inside trade"
    if not -1.1 <= w.recorded - last.receipt <= 30:
        return "close receipt mismatch"
    s, v = w.side, w.lot
    entry = first.fill(s)
    tick_tol = 0.51 * 10**-spec.digits + 1e-9
    if abs(w.entry - entry) > tick_tol or abs(w.exit - last.mark(s)) > tick_tol:
        return "fill price mismatch"
    unit = usd_unit(spec, first, fx)
    if unit is None:
        return "no verified USD conversion"
    gross = s * (last.mark(s) - entry) * v * unit
    if abs(w.pnl - gross) > max(0.02, 0.01 * abs(w.pnl)):
        return "USD baseline mismatch"

    return lo, hi, unit


def evaluate(
    w: Wave, tape: Tape, spec: AlpariSymbolSpec, fx: dict[str, Rates], limits: Limits, siblings=()
):
    """Evaluate SAME recorded wave in every arm. Future fields are for scope/parity only."""
    path = matched_path(w, tape, spec, fx)
    if isinstance(path, str):
        return path
    lo, hi, unit = path
    rows = tape.rows
    first, last = rows[lo], rows[hi]
    s, v = w.side, w.lot
    entry = first.fill(s)
    gross = s * (last.mark(s) - entry) * v * unit

    # Warm observation only, no simulated trades in the prefix. Covers previous
    # complete M5 even for an entry in its last minute or after a short restart.
    p = lo
    while p and rows[p - 1].segment == first.segment and rows[p - 1].ts >= first.ts - 660:
        p -= 1
    bars = Candles()
    fee = limits.fee_per_lot
    first_green = None
    peak, peak_receipt = -math.inf, first.receipt
    exit_at = {2: hi, 3: hi}
    adds = {1: None, 2: None}
    floor_exit = {1: hi, 2: hi}
    blocked = {1: False, 2: False}
    attempted = overlap_at_signal = False
    entry_ctx = None
    for i in range(p, hi + 1):
        q = rows[i]
        just_closed = bars.update(q)
        if i < lo:
            continue
        mark = q.mark(s)
        cash = (s * (mark - entry) * unit - fee) * v
        if cash > peak:
            peak, peak_receipt = cash, q.receipt
        if money(cash) > 0 and first_green is None:
            first_green = q.ts
        if i == lo:
            entry_ctx = (
                "aligned"
                if bars.streak(2, s)
                else "opposed"
                if bars.streak(2, -s)
                else "mixed"
                if len(bars.closed) >= 2
                else "unknown",
                bars.m5,
            )
        if i == hi:
            break  # original close (including a protective stop or manual exit) always wins ties
        for mult in adds:
            if adds[mult] is not None and s * (mark - entry) <= 0:
                floor_exit[mult] = min(i, floor_exit[mult])
        if not just_closed or i == lo:
            continue
        for n in exit_at:
            if (
                exit_at[n] == hi
                and first_green is not None
                and bars.streak(n, -s, since=w.opened)
                and first_green <= bars.closed[-n].start
            ):
                exit_at[n] = i
        if (
            not attempted
            and i < exit_at[2]
            and money(cash) > 0
            and (not limits.add_require_m5 or bars.m5 == s)
            and bars.streak(2, s, since=w.opened)
            and all(
                money((s * (b.last.mark(s) - entry) * unit - fee) * v) > 0
                for b in list(bars.closed)[-2:]
            )
        ):
            attempted = True
            # Reconstruct whether a previously opened sibling is *still* open now.
            # A sibling that only opens in the future must not veto today's decision.
            overlap_at_signal = any(t0 <= q.ts < t1 for t0, t1 in siblings)
            if overlap_at_signal:
                continue
            for mult in adds:
                v2 = v * mult
                # Install an ADDITIONAL floor at L1 entry, not the hindsight stop_final.
                # The native close event remains binding for both legs. Risk at that
                # floor, including fees + one extra spread on L2, must fit before fill.
                loss_at_floor = (s * (q.fill(s) - entry) + q.spread) * unit * v2 + fee * (v + v2)
                cap = limits.max_total_lot or math.inf
                if w.symbol == GOLD:
                    cap = min(
                        cap, 0.06 if w.engine == "M5_EMA_PULLBACK_PRO" else 1.2
                    )  # 1x research ceiling
                if (
                    legal(v2, spec)
                    and money(cash - (q.spread * unit + fee) * v2) > 0
                    and s * (mark - entry) >= max(q.spread, 0.30 if w.symbol == GOLD else 0.0)
                    and v + v2 <= cap + 1e-9
                    and loss_at_floor <= limits.risk_usd + 1e-9
                    and (w.symbol != GOLD or v2 <= 0.40 + 1e-9)
                ):
                    adds[mult] = i
                else:
                    blocked[mult] = True

    @lru_cache(None)
    def worst_signed_mark(a, b):
        return min(s * rows[j].mark(s) for j in range(a, b + 1))

    def close(i, reason, *, add=None, mult=0, blocked=False):
        mark = rows[i].mark(s)
        pnl = (s * (mark - entry) * unit - fee) * v
        stress = first.spread * unit * v
        v2 = v * mult if add is not None else 0.0
        worst = (worst_signed_mark(lo, i if not v2 else add) - s * entry) * unit * v - fee * v
        if v2:
            a = rows[add]
            low = worst_signed_mark(add, i)
            worst = min(
                worst, ((low - s * entry) * v + (low - s * a.fill(s)) * v2) * unit - fee * (v + v2)
            )
            pnl += (s * (mark - a.fill(s)) * unit - fee) * v2
            stress += a.spread * unit * v2
        return Outcome(money(pnl), rows[i].receipt, reason, stress, worst, v2, blocked)

    base = close(hi, "native")
    veto = Outcome(0.0, first.receipt, "skip_entry", 0.0, 0.0)
    m1, m5 = entry_ctx
    outcomes = {
        "BASE": base,
        "VETO2": veto if m1 == "opposed" else base,
        "ALIGN2": base if m1 == "aligned" and m5 == s else veto,
    }
    for n, i in exit_at.items():
        outcomes[f"EXIT{n}"] = close(i, "m1_reversal" if i < hi else "native")
    for mult, a in adds.items():
        i = min(exit_at[2], floor_exit[mult])
        reason = "native" if i == hi else "extra_floor" if i == floor_exit[mult] else "m1_reversal"
        # Paired no-add control: identical eligibility, floor, and exit tick. Only volume differs.
        outcomes[f"GUARD{mult}"] = close(i, reason, blocked=blocked[mult])
        outcomes[f"ADD{mult}"] = close(i, reason, add=a, mult=mult, blocked=blocked[mult])
    return dict(
        symbol=w.symbol,
        engine=w.engine,
        side="BUY" if s == 1 else "SELL",
        entry_utc=utc(first.receipt),
        native_exit_utc=utc(last.receipt),
        volume=v,
        m1_at_entry=m1,
        m5_body_at_entry=m5,
        peak_l1_usd=round(peak, 2),
        peak_l1_utc=utc(peak_receipt),
        native_reason=w.reason,
        journal_usd=w.pnl,
        baseline_error_usd=round(gross - w.pnl, 4),
        sibling_open_at_signal=overlap_at_signal,
        entry_price=entry,
        native_exit_price=last.mark(s),
        usd_per_unit=unit,
        add_utc={str(k): utc(rows[i].receipt) if i is not None else None for k, i in adds.items()},
        outcomes=outcomes,
    )


def money(x):
    return round(x, 2) or 0.0


def metrics(details, arm):
    rows = [d["outcomes"][arm] for d in details]
    cashflows = defaultdict(float)
    delta_by_symbol = defaultdict(float)
    for d, r in zip(details, rows, strict=True):
        cashflows[r.when] += r.pnl
        delta_by_symbol[d["symbol"]] += r.pnl - d["outcomes"]["BASE"].pnl
    realized = peak = dd = 0.0
    for stamp in sorted(cashflows):
        realized += cashflows[stamp]
        peak = max(peak, realized)
        dd = max(dd, peak - realized)
    traded = [r.pnl for r in rows if r.reason != "skip_entry"]
    delta = sum(delta_by_symbol.values())
    return dict(
        n=len(traded),
        wins=sum(x > 0 for x in traded),
        losses=sum(x < 0 for x in traded),
        gross_loss=money(sum(min(0.0, x) for x in traded)),
        gross_profit=money(sum(max(0.0, x) for x in traded)),
        net=money(realized),
        delta=money(delta),
        closed_dd=money(dd),
        worst=money(min(traded)) if traded else None,
        worst_observed_mark=money(
            min((r.worst_mark for r in rows if r.reason != "skip_entry"), default=0.0)
        )
        if traded
        else None,
        extra_spread_net=money(realized - sum(r.stress_cost for r in rows)),
        saved=sum(
            r.pnl > d["outcomes"]["BASE"].pnl + 0.005 for d, r in zip(details, rows, strict=True)
        ),
        clipped=sum(
            r.pnl < d["outcomes"]["BASE"].pnl - 0.005 for d, r in zip(details, rows, strict=True)
        ),
        cut=sum(r.reason == "m1_reversal" for r in rows),
        adds=sum(r.added > 0 for r in rows),
        risk_veto=sum(r.blocked for r in rows),
        delta_without_best_symbol=money(delta - max(delta_by_symbol.values()))
        if len(delta_by_symbol) > 1
        else None,
    )


def summary(details):
    return {a: metrics(details, a) for a in ARMS} if details else {}


def load_specs(path):
    """Only accept numeric, pre-period calibration; never import account snapshots or infer it from P/L."""
    specs = dict(DEFAULT_ALPARI_SPECS)
    blob = path.read_bytes()
    raw = json.loads(blob)
    if not isinstance(raw, dict) or not raw:
        raise ValueError("expected {symbol: {usd_per_unit, volume_min, volume_step, digits}}")
    fields = {
        "usd_per_unit": "usd_per_unit_override",
        "volume_min": "volume_min",
        "volume_step": "volume_step",
        "digits": "digits",
    }
    for sym, values in raw.items():
        if (
            sym not in specs
            or not isinstance(values, dict)
            or not values
            or values.keys() - fields.keys()
        ):
            raise ValueError("not a sanitized symbol calibration file")
        update = {fields[k]: number(v) for k, v in values.items()}
        if "digits" in update:
            d = update["digits"]
            if not d.is_integer() or not 0 <= d <= 9:
                raise ValueError("invalid digits")
            update["digits"] = int(d)
        if any(v <= 0 for k, v in update.items() if k != "digits"):
            raise ValueError("invalid contract/volume calibration")
        specs[sym] = replace(specs[sym], **update)
    return specs, hashlib.sha256(blob).hexdigest()


def chart_label(stamp):
    """Render the numeric chart coordinate verbatim (no host TZ, no UTC suffix)."""
    try:
        return (
            datetime.fromtimestamp(stamp, timezone.utc)
            .replace(tzinfo=None)
            .isoformat(timespec="milliseconds")
        )
    except (ValueError, OverflowError, OSError):
        return None


def clock_observation(tape):
    if tape is None:
        return None
    rows, meta = tape.rows, tape.meta

    def pair(q):
        return dict(
            mt5_chart=chart_label(q.ts),
            received_utc=utc(q.receipt),
            chart_minus_receipt_s=round(q.ts - q.receipt, 3),
        )

    return dict(
        verified_window_rows=len(rows),
        segments=meta["segments"],
        unverified_clock_file_rows=meta["unverified_clock"],
        both_clock_fields_absent_file_rows=meta["both_clock_fields_absent"],
        outside_window_file_rows=meta["outside_window"],
        bad_quote_file_rows=meta["bad_quote"],
        first=pair(rows[0]) if rows else None,
        last=pair(rows[-1]) if rows else None,
        chart_minus_receipt_range_s=[
            round(fn(q.ts - q.receipt for q in rows), 3) for fn in (min, max)
        ]
        if rows
        else None,
    )


def explain_endpoints(w, tape):
    def status(t):
        stamp = round(t, 3)
        idx = tape.index.get(stamp)
        if idx is not None:
            return "ambiguous" if idx == -1 else "unique"
        return "+".join(sorted(tape.rejected_endpoints.get(stamp, ()))) or "absent"

    left, right = status(w.opened), status(w.closed)
    if left == right == "unique":  # evaluate already rejected the ordering of the indices
        return "both_unique_but_reversed"
    return f"open={left}/close={right}"


def native_followups(waves, tape, *, details=False):
    """Next observed open among one symbol's *already closed* strategy waves.

    Don't count two closes as the source of one next trade. Times here are
    journal chart coordinates, not inferred open UTCs. This is descriptive,
    not a signal test, no-entry verdict, or proof of an uninterrupted worker.
    """
    ordered = sorted(waves, key=lambda w: round(w.opened, 3))
    starts = [round(w.opened, 3) for w in ordered]
    n_open = Counter(starts)
    n_close = Counter(round(w.closed, 3) for w in waves)
    # Is another known interval still open at the source exit?
    latest_ends = []
    for w in ordered:
        latest_ends.append(max(latest_ends[-1] if latest_ends else 0, round(w.closed, 3)))
    offsets = [w.closed - w.recorded for w in waves]
    offset_span = max(offsets) - min(offsets) if offsets else 0
    counts, transitions, audit_rows = Counter(), defaultdict(list), []
    for w in sorted(waves, key=lambda w: w.recorded):
        end = round(w.closed, 3)
        i = bisect_right(starts, end)
        row = dict(
            from_engine=w.engine, close_mt5=chart_label(w.closed), recorded_utc=utc(w.recorded)
        )
        if offset_span > GAP:
            # Incompatible chart/receipt references somewhere on this symbol.
            # Decline a timeline rather than splice a clock jump into a handoff.
            status = "clock_uncertain"
        elif n_close[end] > 1 or n_open[end] > int(round(w.opened, 3) == end):
            status = "same_stamp_order_unknown"
        elif latest_ends[i - 1] > end:
            status = "already_open_at_exit"
        elif i == len(ordered):
            status = "no_later_closed_wave"
        elif n_open[starts[i]] > 1:
            status = "multiple_next_at_same_stamp"
        else:
            nxt = ordered[i]
            obs_gap = None
            clock_ok = w.recorded <= nxt.recorded + 1.1
            if tape is not None:
                a, b = (tape.index.get(t, -1) for t in (end, starts[i]))
                if a >= 0:
                    clock_ok &= -1.1 <= w.recorded - tape.rows[a].receipt <= GAP
                if b >= 0:
                    clock_ok &= tape.rows[b].receipt <= nxt.recorded + 1.1
                if a >= 0 and b >= 0:
                    q, r = tape.rows[a], tape.rows[b]
                    clock_ok &= a < b and r.receipt >= q.receipt
                    if clock_ok and q.segment == r.segment:
                        obs_gap = round(r.receipt - q.receipt, 3)
            if not clock_ok:
                status = "clock_uncertain"
            elif not (w.named_engine and nxt.named_engine) or "UNKNOWN" in (w.engine, nxt.engine):
                status = "unknown_engine"
            else:
                status = "same_engine" if w.engine == nxt.engine else "other_engine"
                row.update(
                    to_engine=nxt.engine,
                    next_open_mt5=chart_label(starts[i]),
                    chart_gap_s=round(starts[i] - end, 3),
                    paired_receipt_gap_s=obs_gap,
                    same_side=nxt.side == w.side,
                    next_journal_usd=nxt.pnl,
                )
                transitions[w.engine, nxt.engine].append(row)
        counts[status] += 1
        if details:
            audit_rows.append(dict(row, status=status))
    result = dict(
        counts=dict(counts),
        ledger_offset_span_s=round(offset_span, 3) if waves else None,
        transitions=[
            dict(
                from_engine=a,
                to_engine=b,
                n=len(rs),
                paired_stamps_n=sum(r["paired_receipt_gap_s"] is not None for r in rs),
                median_chart_gap_s=round(median(r["chart_gap_s"] for r in rs), 3),
                same_side_n=sum(r["same_side"] for r in rs),
                wins=sum(r["next_journal_usd"] > 0 for r in rs),
                losses=sum(r["next_journal_usd"] < 0 for r in rs),
                next_journal_net=money(sum(r["next_journal_usd"] for r in rs)),
            )
            for (a, b), rs in sorted(transitions.items())
        ],
    )
    if details:
        result["rows"] = audit_rows
    return result


def study(
    logs: Path,
    day: date,
    until: float,
    names=None,
    limits=DEFAULT_LIMITS,
    *,
    details=False,
    specs_path=None,
    diagnose=False,
):
    start = datetime.combine(day, time.min, timezone.utc).timestamp()
    if not logs.is_dir():
        raise ValueError("logs directory missing; Copy Report text is not a quote tape")
    selected = set(names or [s for s in DEFAULT_ALPARI_SPECS if s != "BRN_i"])

    def tick_name(s):
        return f"s1_ticks_{s.replace(' ', '_')}_{day:%Y%m%d}.jsonl"

    specs, calibration = load_specs(specs_path) if specs_path else (DEFAULT_ALPARI_SPECS, None)
    needed = [*JOURNALS, *(tick_name(s) for s in selected | {"USDJPY_i", "EURJPY_i"})]
    sizes = {n: (logs / n).stat().st_size for n in needed if (logs / n).is_file()}
    files = {}
    waves = defaultdict(list)
    for name in JOURNALS:
        if name in sizes:
            meta = Counter()
            for w in read_journal(logs / name, sizes[name], start, until, meta):
                if w.symbol in selected:
                    waves[w.symbol].append(w)
            files[name] = dict(meta)
    fx = {}
    currencies = {
        specs[s].currency_profit
        for s in waves
        if s != "USDJPY_i" and not specs[s].usd_per_unit_override
    }
    crosses = (
        {"USDJPY_i", "EURJPY_i"}
        if "EUR" in currencies
        else {"USDJPY_i"}
        if "JPY" in currencies
        else set()
    )
    for sym in sorted(crosses):
        name = tick_name(sym)
        if name in sizes:
            t = Tape(logs / name, sizes[name], start, until, set())
            fx[sym] = Rates(t)
            files[name] = dict(t.meta)
            del t
    all_details = []
    symbols = {}
    for sym in sorted(selected):
        ws = waves[sym]
        reasons = Counter()
        excluded_usd = Counter()
        matched = []
        name = tick_name(sym)
        tape = None
        endpoints_failed = Counter()
        if (ws or diagnose) and name in sizes and sizes[name]:
            endpoints = {round(t, 3) for w in ws for t in (w.opened, w.closed)}
            tape = Tape(logs / name, sizes[name], start, until, endpoints, diagnose=diagnose)
            files[name] = dict(tape.meta)
        for w in ws:
            # A close-only journal cannot prove there are no unreported OPEN siblings.
            # Don't pyramid opportunities that even the supplied ledger shows overlap.
            siblings = [(o.opened, o.closed) for o in ws if o is not w]
            r = evaluate(w, tape, specs[sym], fx, limits, siblings) if tape else "no tape"
            if isinstance(r, str):
                reasons[r] += 1
                excluded_usd[r] += w.pnl
                if diagnose and r == ENDPOINT_FAILURE:
                    endpoints_failed[explain_endpoints(w, tape)] += 1
            else:
                matched.append(r)
        all_details.extend(matched)
        symbols[sym] = dict(
            journal_n=len(ws),
            journal_usd=money(sum(w.pnl for w in ws)),
            tape_bytes=sizes.get(name),
            matched_n=len(matched),
            matched_journal_usd=money(sum(d["journal_usd"] for d in matched)),
            abs_repricing_error_usd=money(sum(abs(d["baseline_error_usd"]) for d in matched)),
            excluded=dict(reasons),
            excluded_usd={k: money(v) for k, v in excluded_usd.items()},
            by_engine=dict(Counter(r["engine"] for r in matched)),
            arms=summary(matched),
        )
        if diagnose:
            symbols[sym]["diagnosis"] = dict(
                clock=clock_observation(tape),
                endpoint_failures=dict(endpoints_failed),
                native_followups=native_followups(ws, tape, details=details),
                green_to_red=[
                    dict(
                        engine=d["engine"],
                        side=d["side"],
                        peak=d["peak_l1_usd"],
                        peak_utc=d["peak_l1_utc"],
                        native_utc=d["native_exit_utc"],
                        reason=d["native_reason"],
                        journal=d["journal_usd"],
                        base=d["outcomes"]["BASE"].pnl,
                        exit2=d["outcomes"]["EXIT2"].pnl,
                        exit3=d["outcomes"]["EXIT3"].pnl,
                    )
                    for d in matched
                    if d["peak_l1_usd"] > 0 and d["outcomes"]["BASE"].pnl < 0
                ],
            )
        del tape
    venues, diagnosis_totals = {}, {}
    for venue, gold in [("PAPER", False), ("GOLD_SHADOW", True)]:
        ds = [d for d in all_details if (d["symbol"] == GOLD) == gold]
        if diagnose:
            rows = [r for s, r in symbols.items() if (s == GOLD) == gold]
            failures, next_counts = Counter(), Counter()
            for row in rows:
                d = row["diagnosis"]
                failures.update(d["endpoint_failures"])
                next_counts.update(d["native_followups"]["counts"])
            diagnosis_totals[venue] = dict(
                matched_n=len(ds),
                journal_n=sum(r["journal_n"] for r in rows),
                endpoint_failures=dict(failures),
                next_counts=dict(next_counts),
            )
        venues[venue] = dict(
            arms=summary(ds),
            m1_at_entry=dict(Counter(d["m1_at_entry"] for d in ds)),
            green_to_realized_loss=sum(
                d["peak_l1_usd"] > 0 and d["outcomes"]["BASE"].pnl < 0 for d in ds
            ),
            by_engine={
                engine: summary([d for d in ds if d["engine"] == engine])
                for engine in sorted({d["engine"] for d in ds})
            },
            by_native_exit_utc_half={
                part: summary([d for d in ds if (d["native_exit_utc"][11:13] < "12") == am])
                for part, am in [("AM", True), ("PM", False)]
            },
        )
    result = dict(
        scope="paired single-leg strategy closes; no new signals, no open baskets, not broker deals",
        day=day.isoformat(),
        before_utc=utc(until),
        orders_submitted=0,
        limits=vars(limits),
        calibration_sha256=calibration,
        matched_n=len(all_details),
        journal_n=sum(len(ws) for ws in waves.values()),
        missing_journals=[n for n in JOURNALS if n not in sizes],
        files=files,
        symbols=symbols,
        venues=venues,
    )
    if diagnose:
        result["diagnosis_totals"] = diagnosis_totals
        result["diagnosis_scope"] = (
            "CLOCK uses paired in-window ticks, not exchange fill time. ENDPOINT explains only exact-label "
            "exclusions, never repairs them. GREEN→RED uses matched executable L1 marks. NEXT uses all valid "
            "as-of closed strategy intervals per symbol; open or missing waves and unlogged signals are invisible. "
            "Chart-only gaps are not verified UTC durations. Next-wave journal P/L is observed, not incremental."
        )
    if details:
        result["waves"] = [
            dict(
                d,
                outcomes={
                    a: dict(
                        net=money(r.pnl),
                        exit_utc=utc(r.when),
                        reason=r.reason,
                        added_lot=r.added,
                        risk_veto=r.blocked,
                        worst_observed_mark=money(r.worst_mark),
                    )
                    for a, r in d["outcomes"].items()
                },
            )
            for d in all_details
        ]
    return result


def display(out):
    print(
        f"{out['day']} | ORDERS=0 | {out['matched_n']}/{out['journal_n']} strategy closes matched | no broker deals"
    )
    for name in out["missing_journals"]:
        print(f"MISSING: {name}")
    for sym, row in out["symbols"].items():
        tape = row["tape_bytes"]
        print(
            f"{sym}: {row['matched_n']}/{row['journal_n']} matched; journal ${row['journal_usd']:+.2f}; "
            f"tape={tape if tape is not None else 'missing'} bytes; excluded={row['excluded']}"
        )
    for venue, v in out["venues"].items():
        print(
            f"\n{venue} · M1 at entry {v['m1_at_entry']} · green then closed red {v['green_to_realized_loss']}"
        )
        if not v["arms"]:
            print("No matched baseline — no result.")
            continue
        print(
            "arm        N   W      net    delta  closedDD    worst    stress  better/worse  cuts adds risk-veto"
        )
        for a, r in v["arms"].items():
            worst = "-" if r["worst"] is None else f"{r['worst']:.2f}"
            print(
                f"{a:<7} {r['n']:4} {r['wins']:3} {r['net']:8.2f} {r['delta']:8.2f} {r['closed_dd']:9.2f} "
                f"{worst:>8} {r['extra_spread_net']:9.2f} {r['saved']:5}/{r['clipped']:<5} {r['cut']:5} {r['adds']:4} {r['risk_veto']:5}"
            )
        print(
            "Size-only deltas vs identical no-add exits: "
            + ", ".join(
                f"ADD{k} − GUARD{k}: ${v['arms'][f'ADD{k}']['net'] - v['arms'][f'GUARD{k}']['net']:+.2f}"
                for k in (1, 2)
            )
        )


def display_diagnosis(out):
    print(
        f"{out['day']} before {out['before_utc']} (exclusive) | ORDERS=0 | "
        f"matched {out['matched_n']}/{out['journal_n']} strategy closes; not broker Deals"
    )
    for name in out["missing_journals"]:
        print(f"MISSING: {name}")
    print(
        "CLOCK: same recorded quote, MT5 label vs UTC receipt. Unverified rows count the whole file prefix."
    )
    print(
        "NEXT: next known open among already CLOSED waves only; no_later_closed_wave is censored, not a veto."
    )
    for venue, totals in out["diagnosis_totals"].items():
        print(
            f"TOTAL {venue} {totals['matched_n']}/{totals['journal_n']} "
            f"ENDPOINT={totals['endpoint_failures']} NEXT={totals['next_counts']}"
        )
    for sym, data in out["symbols"].items():
        d = data["diagnosis"]
        venue = "GOLD_SHADOW" if sym == GOLD else "PAPER"
        print(
            f"\n{sym} ({venue}): matched {data['matched_n']}/{data['journal_n']} · excluded {data['excluded']}"
        )
        c = d["clock"]
        if c is None:
            print("  CLOCK no tape" if data["tape_bytes"] is None else "  CLOCK empty tape")
        else:
            pair = c["last"]
            print(
                f"  CLOCK verified={c['verified_window_rows']} segments={c['segments']} "
                f"unverified={c['unverified_clock_file_rows']} (both fields absent={c['both_clock_fields_absent_file_rows']}) "
                f"outside={c['outside_window_file_rows']} bad={c['bad_quote_file_rows']}"
            )
            if pair:
                print(
                    f"    last {pair['mt5_chart']} MT5 / {pair['received_utc']} UTC · "
                    f"chart minus receipt range (s) {c['chart_minus_receipt_range_s']}"
                )
        if d["endpoint_failures"]:
            print(f"  ENDPOINT {d['endpoint_failures']}")
        for r in d["green_to_red"]:
            print(
                f"  GREEN→RED {r['engine']} {r['side']}: {r['peak']:+.2f} @ {r['peak_utc'][11:23]} UTC "
                f"→ BASE {r['base']:+.2f} @ {r['native_utc'][11:23]} UTC ({r['reason']}, journal {r['journal']:+.2f}); "
                f"EXIT2 {r['exit2']:+.2f}, EXIT3 {r['exit3']:+.2f}"
            )
        if data["journal_n"]:
            f = d["native_followups"]
            print(f"  NEXT {f['counts']}")
            for t in f["transitions"]:
                print(
                    f"    {t['from_engine']} → {t['to_engine']}: n={t['n']} paired stamps={t['paired_stamps_n']} "
                    f"median chart gap={t['median_chart_gap_s']:g}s · same side={t['same_side_n']} · "
                    f"next closed W/L={t['wins']}/{t['losses']} net={t['next_journal_net']:+.2f}"
                )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--logs-dir", type=Path, required=True)
    p.add_argument(
        "--add-require-m5",
        action="store_true",
        help="Stricter add-only comparison: require the last complete M5 body to agree as well",
    )
    p.add_argument("--day", type=date.fromisoformat, required=True)
    p.add_argument(
        "--before-utc",
        metavar="HH:MM:SS",
        help="Exclusive cutoff on verified recorder/journal UTC receipts",
    )
    p.add_argument(
        "--specs",
        type=Path,
        help="Optional pre-period numeric symbol calibration JSON (not an account snapshot)",
    )
    p.add_argument("--symbols", nargs="+", choices=sorted(DEFAULT_ALPARI_SPECS))
    p.add_argument(
        "--diagnose",
        action="store_true",
        help="Explain paired clock/endpoint coverage, matched green-to-red exits, and the next "
        "observed same-symbol entry among as-of closed journal waves (no replay of missed signals)",
    )
    p.add_argument(
        "--basket-risk-usd",
        type=float,
        default=5.60,
        help="Modeled loss cap at additional L1-entry floor, not a gap guarantee",
    )
    p.add_argument("--max-total-lot", type=float, help="Optional tighter L1+L2 lot ceiling")
    p.add_argument(
        "--fee-per-lot", type=float, default=0.0, help="Additional round-trip USD fee per lot"
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Aggregate results with coverage, input hashes, and time splits",
    )
    p.add_argument(
        "--details",
        action="store_true",
        help="Include matched per-wave price-direction/lot/time outcomes in JSON (no account/ticket IDs)",
    )
    a = p.parse_args(argv)
    try:
        if (
            not number(a.basket_risk_usd) > 0
            or number(a.fee_per_lot) < 0
            or (a.max_total_lot is not None and number(a.max_total_lot) <= 0)
        ):
            raise ValueError("invalid costs/limits")
        start = datetime.combine(a.day, time.min, timezone.utc)
        until = start.timestamp() + 86400
        if a.before_utc is not None:
            cut = time.fromisoformat(a.before_utc.replace("Z", "+00:00"))
            if cut.utcoffset() not in (None, timedelta(0)):
                raise ValueError(
                    "--before-utc is a UTC cutoff, not a local or MT5 chart time with an offset"
                )
            until = datetime.combine(a.day, cut, timezone.utc).timestamp()
        out = study(
            a.logs_dir.expanduser(),
            a.day,
            until,
            a.symbols,
            Limits(a.basket_risk_usd, a.fee_per_lot, a.max_total_lot, a.add_require_m5),
            details=a.details,
            specs_path=a.specs,
            diagnose=a.diagnose,
        )
    except (OSError, ValueError, TypeError, OverflowError) as e:
        p.exit(2, f"Offline audit: {e}\n")
    if a.json or a.details:
        print(json.dumps(out, ensure_ascii=False, allow_nan=False, indent=2))
    elif a.diagnose:
        display_diagnosis(out)
    else:
        display(out)
    return 0 if out["matched_n"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
