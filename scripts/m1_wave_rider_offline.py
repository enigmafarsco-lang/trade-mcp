#!/usr/bin/env python3
"""Offline test of the owner's "M5 + M1 aligned -> ride the M1 wave" rule on recorded 1s ticks.

READ-ONLY and hermetic: standard library only; no MT5, bridge, dotenv, worker, order or
write to the input tree. Every input file is opened once, pinned to the byte length seen
at open (a live recorder may keep appending) and identified by size + SHA-256.

Rule under test -- fixed from the owner's wording BEFORE any result is looked at:
  entry   last CLOSED M1 body sign == last CLOSED M5 body sign (bid bodies, chart clock);
          one attempt per closed M1; the first observable quote that satisfies it.
  ride    stay while the M1 wave continues.
  exit    whichever comes first:
            turn      first CLOSED M1 with the opposite body sign          ("the wave died")
            time      cap of 1..4 complete M1 candles in the trade
            target    net mark >= $1 / $2 / $3
            giveback  tick level: once the trade showed >= 1 spread, exit at 50% of the peak
            nowave    "it was not a wave": no >= 1 spread of favourable move within N seconds
            stop      hard stop at max(1.6 * ATR14_M1, 3 * spread) from the fill
  fills   BUY enters on ask and marks/exits on bid; SELL the other way round, so the quoted
          spread is already inside every number. --fee-per-lot adds a round-turn commission.

This is a model on recorded quotes, not a broker Deal and not a promise of live P/L.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import math
import os
import random
import sys
import tempfile
from array import array
from bisect import bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

SCHEMA = "m1-wave-rider-offline/v1"
GAP = 30.0  # seconds; the recorders' heartbeat is normally far below this
EPS = 1e-9  # threshold comparisons are on decimal prices; do not let float noise decide them
RIDE_CAP = 60  # complete M1 candles; safety valve for the uncapped RIDE arm only
REF_T, REF_B = 3, 2.0  # the owner's literal rule: <=3 candles, <=$2, quick exit if not a wave
DAY_NAMES = ("VERIFIED", "LEGACY_CHART")


# --------------------------------------------------------------------------------------
# Symbol specs (verified Alpari defaults; --specs overrides them)
# --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Spec:
    symbol: str
    asset_class: str
    contract_size: float
    currency_profit: str
    digits: int
    volume_min: float = 0.01
    volume_step: float = 0.01
    usd_per_unit_override: float = 0.0

    @property
    def point(self) -> float:
        return 10.0 ** -self.digits

    @property
    def safe(self) -> str:
        return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in self.symbol)


DEFAULT_SPECS: dict[str, Spec] = {
    s.symbol: s
    for s in (
        Spec("XAUUSD_i", "METAL", 100.0, "USD", 2),
        Spec("XAGUSD_i", "METAL", 5000.0, "USD", 3),
        Spec("NAS100_i", "INDEX", 1.0, "USD", 1),
        Spec("US30_i", "INDEX", 1.0, "USD", 1),
        Spec("US500_i", "INDEX", 1.0, "USD", 1),
        Spec("GER40_i", "INDEX", 1.0, "EUR", 1),
        Spec("WTI_i", "ENERGY", 1000.0, "USD", 2),
        Spec("BRN_i", "ENERGY", 1000.0, "USD", 2),
        Spec("BITCOIN_i", "CRYPTO", 1.0, "USD", 2),
        Spec("ETHEREUM_i", "CRYPTO", 5.0, "USD", 2),
        Spec("USDJPY_i", "FX", 100000.0, "JPY", 3),
        Spec("GBPUSD_i", "FX", 100000.0, "USD", 5),
        Spec("GBPJPY_i", "FX", 100000.0, "JPY", 3),
        Spec("EURJPY_i", "FX", 100000.0, "JPY", 3),
        Spec("AUDJPY_i", "FX", 100000.0, "JPY", 3),
        Spec("BRENTF7_i", "ENERGY", 1000.0, "USD", 2),
        Spec("CRUDEF7_i", "ENERGY", 1000.0, "USD", 2),
        Spec("DJCJPC_i", "INDEX", 1.0, "USD", 1),
        Spec("SOXX ETF CFD_i", "STOCK", 1.0, "USD", 2),
        Spec("TQQQUS ETF CFD_i", "STOCK", 1.0, "USD", 2),
        Spec("UPRO ETF CFD_i", "STOCK", 1.0, "USD", 2),
        Spec("MICRON TECH CFD_i", "STOCK", 1.0, "USD", 2),
        Spec("PALANTIR TECH CFD_i", "STOCK", 1.0, "USD", 2),
    )
}


def load_specs(path: str | None) -> dict[str, Spec]:
    specs = dict(DEFAULT_SPECS)
    if not path:
        return specs
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = payload.items() if isinstance(payload, dict) else [(r.get("symbol"), r) for r in payload]
    for sym, row in rows:
        if not sym or not isinstance(row, dict):
            raise ValueError(f"bad --specs entry: {sym!r}")
        base = specs.get(sym)
        specs[sym] = Spec(
            symbol=sym,
            asset_class=str(row.get("asset_class") or (base.asset_class if base else "UNKNOWN")),
            contract_size=float(row.get("contract_size") or (base.contract_size if base else 1.0)),
            currency_profit=str(
                row.get("currency_profit") or (base.currency_profit if base else "USD")
            ).upper(),
            digits=int(row.get("digits") if row.get("digits") is not None else (base.digits if base else 2)),
            volume_min=float(row.get("volume_min") or (base.volume_min if base else 0.01)),
            volume_step=float(row.get("volume_step") or (base.volume_step if base else 0.01)),
            usd_per_unit_override=float(
                row.get("usd_per_unit_override") or (base.usd_per_unit_override if base else 0.0)
            ),
        )
    return specs


# --------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------
def number(v) -> float:
    if isinstance(v, bool):
        raise ValueError("boolean number")
    x = float(v)
    if not math.isfinite(x):
        raise ValueError("non-finite number")
    return x


def sign(x: float) -> int:
    return (x > 0) - (x < 0)


def utc_label(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def money(x: float, nd: int = 2) -> str:
    return f"{x:+,.{nd}f}"


def pf_text(gross_win: float, gross_loss: float) -> str:
    if gross_loss > 0:
        return f"{gross_win / gross_loss:.2f}"
    return "inf" if gross_win > 0 else "-"


def iter_rows(path: Path, size: int, meta: Counter):
    """Yield parsed dict rows (or None for a malformed line) from a pinned byte prefix."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        left = size
        while left > 0:
            line = handle.readline(left)
            if not line:
                raise ValueError(f"{path.name}: file shortened while reading; use a frozen copy")
            digest.update(line)
            left -= len(line)
            if not line.endswith(b"\n"):
                meta["partial_tail"] += 1
                break
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
            except (ValueError, UnicodeError):
                meta["malformed"] += 1
                row = None
            yield row
    meta["bytes"] = size
    meta["sha256"] = digest.hexdigest()


def parse_quote(row: dict, verified: bool, day_start: float, day_end: float):
    """(ts, clock, bid, ask) for a row of this clock domain, else None."""
    try:
        if verified:
            if row.get("ts_basis") != "mt5_chart" or "received_ts_utc" not in row:
                return None
            clock = number(row["received_ts_utc"])
            if not day_start <= clock < day_end:
                return None
        else:
            if "ts_basis" in row or "received_ts_utc" in row:
                return None  # a tagged row belongs to the VERIFIED domain, never to the legacy one
            clock = None
        ts, bid, ask = number(row["ts"]), number(row["bid"]), number(row["ask"])
        if not (0 < ts < 253402300799 and 0 < bid <= ask <= 1e12):
            return None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    return ts, (ts if clock is None else clock), bid, ask


def _entry_text(cfg: Config) -> str:
    if cfg.random_time and cfg.random_live:
        return "control: closed M1 candle with a body, ATR14>0 (the rule's trigger), side from a hash, no M5 rule"
    if cfg.random_time:
        return "control: every warm M1 minute, side from a hash, no M5 rule"
    if cfg.fade:
        return "diagnostic: OPPOSITE of the rule (M1 body sign == last closed M5 body sign, bid, chart clock)"
    return f"{cfg.entry} (M1 body sign == last closed M5 body sign, bid, chart clock)"


def code_revision() -> str:
    """Identifies the code that produced a report. The SHA-256 of this file works from a
    `git archive` copy too, where there is no .git directory."""
    return "script sha256:" + hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:12]


def _coin_side(bucket: int) -> int:
    """Deterministic +1/-1 for an M1 bucket: the same run always makes the same control trades."""
    return 1 if hashlib.blake2b(str(bucket).encode(), digest_size=1).digest()[0] & 1 else -1


class Rates:
    """As-of quote of another symbol: never interpolate, back-fill or use a day's median."""

    def __init__(self, tolerance: float):
        self.t = array("d")
        self.b = array("d")
        self.tolerance = tolerance  # seconds of backwards clock step that still counts as in order
        self.seen = 0
        self.out_of_order = 0  # rows whose clock is earlier than the row before them in the file
        self._last_raw: float | None = None

    @property
    def ok(self) -> bool:
        """Decided on the final counts, once the whole reference tape has been read. A running
        ratio would switch the series off early in the file, before the rest is seen."""
        return self.seen > 0 and self.out_of_order <= 0.05 * self.seen

    def add(self, clock: float, bid: float) -> None:
        """Keep every row. Comparing with the last KEPT row dropped a whole hour after a single
        forward clock spike, so the spike is kept and the series is sorted once in finish()."""
        self.seen += 1
        if self._last_raw is not None and clock < self._last_raw - self.tolerance:
            self.out_of_order += 1
        self._last_raw = clock
        self.t.append(clock)
        self.b.append(bid)

    def finish(self) -> None:
        """Sort by clock (stable) once every file has been read. bid_at() needs a sorted series."""
        if all(self.t[i] <= self.t[i + 1] for i in range(len(self.t) - 1)):
            return
        order = sorted(range(len(self.t)), key=self.t.__getitem__)
        self.t = array("d", (self.t[i] for i in order))
        self.b = array("d", (self.b[i] for i in order))

    def bid_at(self, now: float) -> float | None:
        if not self.ok or not self.t:
            return None
        i = bisect_right(self.t, now) - 1
        if i < 0 or now - self.t[i] > GAP:
            return None
        return self.b[i]


def usd_unit(spec: Spec, clock: float, bid: float, fx: dict[str, Rates]) -> float | None:
    """USD value of a +1.00 price move at 1.00 lot, fixed at the entry quote."""
    if spec.usd_per_unit_override > 0:
        return spec.usd_per_unit_override
    if spec.currency_profit == "USD":
        return spec.contract_size
    jpy = bid if spec.symbol == "USDJPY_i" else (fx["USDJPY_i"].bid_at(clock) if "USDJPY_i" in fx else None)
    if jpy and spec.currency_profit == "JPY":
        return spec.contract_size / jpy
    eur = fx["EURJPY_i"].bid_at(clock) if "EURJPY_i" in fx else None
    if eur and jpy and spec.currency_profit == "EUR":
        return spec.contract_size * eur / jpy
    return None


def legal_lot(lot: float, spec: Spec) -> bool:
    return lot >= spec.volume_min - 1e-9 and math.isclose(
        lot / spec.volume_step, round(lot / spec.volume_step), rel_tol=0, abs_tol=1e-7
    )


# --------------------------------------------------------------------------------------
# Exit arms
# --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Arm:
    name: str
    t: int  # cap on complete M1 candles in the trade (0 = none)
    target: float  # USD net mark target (0 = none)
    gb: float  # give-back fraction of the peak once armed (0 = off)
    nw: int  # "not a wave" deadline in seconds (0 = off)


def arm_name(t: int, target: float, gb: float, nw: int) -> str:
    parts = [f"T{t}" if t else "RIDE"]
    if target:
        parts.append(f"B{int(target)}")
    if gb:
        parts.append(f"GB{int(round(gb * 100))}")
    if nw:
        parts.append(f"NW{nw}")
    return "_".join(parts)


def build_arms(cfg: Config) -> list[Arm]:
    arms = [
        Arm(arm_name(t, b, gb, nw), t, b, gb, nw)
        for t in (0, 1, 2, 3, 4)
        for b in (0.0, 1.0, 2.0, 3.0)
        for gb in (0.0, cfg.giveback)
        for nw in (0, cfg.nowave_seconds)
    ]
    seen = {a.name for a in arms}
    for seconds in (5, 10, 20, 30, 60):
        arm = Arm(arm_name(REF_T, REF_B, 0.0, seconds), REF_T, REF_B, 0.0, seconds)
        if arm.name not in seen:
            arms.append(arm)
            seen.add(arm.name)
    return arms


@dataclass(frozen=True)
class Config:
    entry: str = "closed"
    # "drop": a quote more than 1.5 s behind the previous one is a late duplicate. It is ignored
    #         and the candle history is kept. "cut": it ends the segment, which clears the
    #         candle history and blocks entries for about 16 M1 minutes (the previous model).
    stale: str = "drop"
    lot_mode: str = "atr"
    atr_usd: float = 2.0
    lot: float = 0.01
    max_lot: float = 50.0
    fee_per_lot: float = 0.0
    stop_atr: float = 1.6
    stop_spread: float = 3.0
    warm_m1: int = 15
    nowave_seconds: int = 20
    giveback: float = 0.5
    live_min_body_atr: float = 0.5
    live_min_body_spread: float = 1.0
    min_body_spread: float = 0.0
    viable_spread_atr: float = 1.0 / 3.0
    legacy_prefix: bool = True
    no_legacy: bool = False
    fade: bool = False  # diagnostic only: enter the OPPOSITE side of the rule under test
    random_time: bool = False  # control only: enter every warm M1 minute, side from a hash, no M5 rule
    random_live: bool = False  # with random_time: enter only where the rule's trigger fires (closed M1
    # candle with a body and ATR14 > 0), side from a hash, no M5 rule. Same market conditions as the rule.


# --------------------------------------------------------------------------------------
# Tapes, candles and one candidate entry's forward path
# --------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Quote:
    ts: float  # chart coordinate: candle buckets
    clock: float  # UTC receipt for VERIFIED rows, chart ts for LEGACY_CHART rows
    bid: float
    ask: float
    seg: int


@dataclass(slots=True)
class Candle:
    start: int
    open: float
    high: float
    low: float
    close: float
    partial: bool

    @property
    def body(self) -> float:
        return self.close - self.open

    @property
    def sign(self) -> int:
        return sign(self.body)


class TradePath:
    """Everything that happened after one candidate entry, up to the RIDE exit."""

    __slots__ = (
        "side", "entry_ts", "entry_clock", "fill", "spread", "lot", "unit", "fee", "stop_dist",
        "bucket", "atr", "fav", "net", "ts", "peak", "trough", "closes", "arms", "ended",
        "end_reason", "finalized", "targets", "gbs", "nws", "ctx", "_ix", "_ix_n",
    )

    def __init__(self, q: Quote, side: int, *, lot: float, unit: float, fee: float,
                 stop_dist: float, atr: float, spread: float, targets, gbs, nws, ctx: dict):
        self.side = side
        self.entry_ts = q.ts
        self.entry_clock = q.clock
        self.fill = q.ask if side == 1 else q.bid
        self.spread = spread
        self.lot = lot
        self.unit = unit
        self.fee = fee
        self.stop_dist = stop_dist
        self.bucket = int(q.ts // 60) * 60
        self.atr = atr
        self.fav: list[float] = []
        self.net: list[float] = []
        self.ts: list[float] = []
        self.peak: list[float] = []
        self.trough: list[float] = []
        self.closes: list[tuple[int, int]] = []
        self.arms: list[Arm] = []
        self.ended = False
        self.end_reason: str | None = None
        self.finalized = False
        self.targets = targets
        self.gbs = gbs
        self.nws = nws
        self.ctx = ctx
        self._ix = None
        self._ix_n = -1
        self.push(q, None)

    def push(self, q: Quote, closed: Candle | None) -> None:
        mark = q.bid if self.side == 1 else q.ask
        fav = self.side * (mark - self.fill)
        i = len(self.fav)
        self.fav.append(fav)
        self.net.append(fav * self.lot * self.unit - self.fee)
        self.ts.append(q.ts)
        self.peak.append(fav if i == 0 else max(self.peak[i - 1], fav))
        self.trough.append(fav if i == 0 else min(self.trough[i - 1], fav))
        if fav <= -self.stop_dist + EPS:
            self.ended, self.end_reason = True, "stop"
        if closed is not None and closed.start >= self.bucket:
            self.closes.append((i, closed.sign))
            if closed.sign == -self.side:
                self.ended, self.end_reason = True, "turn"
            elif len(self.closes) >= RIDE_CAP:
                self.ended, self.end_reason = True, "ride_cap"

    def clock_at(self, idx: int) -> float:
        """Receipt (VERIFIED) or chart (LEGACY) clock of path index idx; both advance alike."""
        return self.entry_clock + (self.ts[idx] - self.entry_ts)

    def indices(self) -> dict:
        n = len(self.fav)
        if self._ix is not None and self._ix_n == n:
            return self._ix
        fav, net, peak, ts = self.fav, self.net, self.peak, self.ts
        stop = next((i for i in range(n) if fav[i] <= -self.stop_dist + EPS), None)
        targets = {}
        for b in self.targets:
            targets[b] = next((i for i in range(n) if net[i] >= b - EPS), None)
        gb = {}
        for g in self.gbs:
            keep = 1.0 - g
            gb[g] = next(
                (i for i in range(n)
                 if peak[i] >= self.spread - EPS and fav[i] <= keep * peak[i] + EPS),
                None,
            )
        nw = {}
        for s in self.nws:
            nw[s] = None
            for i in range(n):
                if ts[i] - self.entry_ts >= s:
                    if peak[i] < self.spread - EPS:
                        nw[s] = i
                    break
        turn = next((i for i, c in self.closes if c == -self.side), None)
        time_ix = {t: i for t, (i, _c) in enumerate(self.closes, start=1)}
        self._ix = {
            "stop": stop, "target": targets, "gb": gb, "nw": nw, "turn": turn,
            "time": time_ix, "cap": time_ix.get(RIDE_CAP),
        }
        self._ix_n = n
        return self._ix

    def exit_for(self, arm: Arm, ix: dict | None = None):
        """(index, reason) for this arm, or None while the arm is still open."""
        ix = ix or self.indices()
        best: int | None = None
        reason = None
        for name, idx in (
            ("stop", ix["stop"]),
            ("target", ix["target"].get(arm.target)),
            ("giveback", ix["gb"].get(arm.gb)),
            ("nowave", ix["nw"].get(arm.nw)),
            ("turn", ix["turn"]),
            ("time", ix["time"].get(arm.t)),
            ("ride_cap", ix["cap"]),
        ):
            if idx is not None and (best is None or idx < best):
                best, reason = idx, name
        return None if best is None else (best, reason)


# --------------------------------------------------------------------------------------
# Tallies
# --------------------------------------------------------------------------------------
class Tally:
    __slots__ = (
        "closed", "wins", "losses", "censored", "net", "gross_win", "gross_loss", "stress",
        "censored_mark", "reasons", "reason_net", "hold_sum", "candles", "dd", "peak",
        "realized", "worst",
    )

    def __init__(self):
        self.closed = self.wins = self.losses = self.censored = 0
        self.net = self.gross_win = self.gross_loss = self.stress = self.censored_mark = 0.0
        self.reasons: Counter = Counter()
        self.reason_net: defaultdict[str, float] = defaultdict(float)
        self.hold_sum = 0.0
        self.candles: Counter = Counter()
        self.dd = self.peak = self.realized = self.worst = 0.0

    def add(self, net: float, stress: float, reason: str, hold: float, candles: int) -> None:
        self.reasons[reason] += 1
        self.reason_net[reason] += net
        self.candles[candles] += 1
        if reason == "censored":
            # cut by a gap or by the end of the file: marked at the last quote of its segment,
            # reported, and never booked as P&L (neither its net nor its stress nor its draw-down)
            self.censored += 1
            self.censored_mark += net
            return
        self.stress += stress
        equity = self.realized + net
        self.peak = max(self.peak, equity)
        self.dd = max(self.dd, self.peak - equity)
        self.worst = min(self.worst, net)
        self.closed += 1
        self.net += net
        self.hold_sum += hold
        if net > 0:
            self.wins += 1
            self.gross_win += net
        elif net < 0:
            self.losses += 1
            self.gross_loss -= net
        self.realized += net

    def merge(self, other: Tally) -> None:
        self.closed += other.closed
        self.wins += other.wins
        self.losses += other.losses
        self.censored += other.censored
        self.net += other.net
        self.gross_win += other.gross_win
        self.gross_loss += other.gross_loss
        self.stress += other.stress
        self.censored_mark += other.censored_mark
        self.hold_sum += other.hold_sum
        self.reasons.update(other.reasons)
        for key, value in other.reason_net.items():
            self.reason_net[key] += value
        self.candles.update(other.candles)
        self.realized += other.realized
        self.dd = max(self.dd, other.dd)  # a pooled draw-down is at least the worst domain's
        self.peak = max(self.peak, other.peak)
        self.worst = min(self.worst, other.worst)

    def summary(self) -> dict:
        n = self.closed
        return {
            "closed": n, "wins": self.wins, "losses": self.losses,
            "win_pct": round(100.0 * self.wins / n, 2) if n else 0.0,
            "net": round(self.net, 2),
            "stress_net": round(self.net - self.stress, 2),
            "gross_win": round(self.gross_win, 2), "gross_loss": round(self.gross_loss, 2),
            "avg_win": round(self.gross_win / self.wins, 3) if self.wins else 0.0,
            "avg_loss": round(-self.gross_loss / self.losses, 3) if self.losses else 0.0,
            "profit_factor": round(self.gross_win / self.gross_loss, 3) if self.gross_loss else None,
            "max_dd": round(self.dd, 2), "worst_trade": round(self.worst, 2),
            "censored": self.censored, "censored_mark": round(self.censored_mark, 2),
            "avg_hold_s": round(self.hold_sum / n, 1) if n else 0.0,
            "reasons": dict(self.reasons),
            "reason_net": {k: round(v, 2) for k, v in self.reason_net.items()},
            "candles_at_exit": {str(k): v for k, v in sorted(self.candles.items())},
        }


class WaveTally:
    """What the forward path of every candidate entry looked like, before any exit rule."""

    def __init__(self):
        self.n = 0
        self.ends: Counter = Counter()
        self.mfe_atr: list[float] = []
        self.mae_atr: list[float] = []
        self.k = {
            k: {"reach": Counter(), "stop": 0, "turn": 0, "mfe_atr": [], "mfe_usd": []}
            for k in (1, 2, 3, 4)
        }

    def add(self, path: TradePath, ix: dict) -> None:
        n = len(path.fav)
        last = n - 1
        usd = path.lot * path.unit
        self.n += 1
        self.ends[path.end_reason or "censored"] += 1
        if path.atr > 0:
            self.mfe_atr.append(path.peak[last] / path.atr)
            self.mae_atr.append(path.trough[last] / path.atr)
        for k, slot in self.k.items():
            t_ix = ix["time"].get(k)
            bound = last if t_ix is None else t_ix
            for b in (1.0, 2.0, 3.0):
                hit = ix["target"][b]
                if hit is not None and hit <= bound:
                    slot["reach"][b] += 1
            if ix["stop"] is not None and ix["stop"] <= bound:
                slot["stop"] += 1
            if ix["turn"] is not None and ix["turn"] <= bound:
                slot["turn"] += 1
            slot["mfe_usd"].append(path.peak[bound] * usd)
            if path.atr > 0:
                slot["mfe_atr"].append(path.peak[bound] / path.atr)

    def merge(self, other: WaveTally) -> None:
        self.n += other.n
        self.ends.update(other.ends)
        self.mfe_atr += other.mfe_atr
        self.mae_atr += other.mae_atr
        for k in self.k:
            self.k[k]["reach"].update(other.k[k]["reach"])
            self.k[k]["stop"] += other.k[k]["stop"]
            self.k[k]["turn"] += other.k[k]["turn"]
            self.k[k]["mfe_atr"] += other.k[k]["mfe_atr"]
            self.k[k]["mfe_usd"] += other.k[k]["mfe_usd"]

    def summary(self) -> dict:
        def med(values):
            return round(median(values), 4) if values else None

        return {
            "entries": self.n,
            "ended_by": dict(self.ends),
            "median_mfe_atr": med(self.mfe_atr), "median_mae_atr": med(self.mae_atr),
            "by_candles": {
                str(k): {
                    "reach_usd": {str(int(b)): c for b, c in sorted(slot["reach"].items())},
                    "stop": slot["stop"], "turn": slot["turn"],
                    "median_mfe_atr": med(slot["mfe_atr"]), "median_mfe_usd": med(slot["mfe_usd"]),
                }
                for k, slot in self.k.items()
            },
        }


class TradeDump:
    """Streams every recorded trade of the printed arms to a CSV, so memory stays flat."""

    FIELDS = (
        "day", "symbol", "clock", "arm", "side", "lot", "entry_chart_ts", "exit_chart_ts",
        "entry_clock", "exit_clock", "hold_s", "candles", "entry_fill", "exit_mark", "net_usd",
        "stress_usd", "reason", "mfe_usd", "mae_usd", "m1_body", "m5_body", "atr", "spread", "hour",
    )

    def __init__(self, names: set[str], handle):
        self.names = names
        self.rows = 0
        self._writer = csv.DictWriter(handle, fieldnames=list(self.FIELDS))
        self._writer.writeheader()

    def add(self, row: dict) -> None:
        self._writer.writerow(row)
        self.rows += 1


class Pool:
    """Per-trade series of one arm across all domains (for pooled statistics)."""

    __slots__ = ("t", "net", "stress", "hold", "day", "sym", "dom")

    def __init__(self):
        self.t = array("d")
        self.net = array("d")
        self.stress = array("d")
        self.hold = array("d")
        self.day = array("h")
        self.sym = array("h")
        self.dom = array("h")  # index into the modeled-domain list; viability is known at the end

    def add(self, t: float, net: float, stress: float, hold: float, day: int, sym: int, dom: int):
        self.t.append(t)
        self.net.append(net)
        self.stress.append(stress)
        self.hold.append(hold)
        self.day.append(day)
        self.sym.append(sym)
        self.dom.append(dom)

    def stats(self, mask=None) -> dict:
        idx = list(range(len(self.t))) if mask is None else mask
        n = len(idx)
        if n == 0:
            return {"closed": 0, "wins": 0, "losses": 0, "win_pct": 0.0, "net": 0.0,
                    "stress_net": 0.0, "gross_win": 0.0, "gross_loss": 0.0, "avg_win": 0.0,
                    "avg_loss": 0.0, "profit_factor": None, "max_dd": 0.0, "t_stat": 0.0,
                    "median_hold_s": 0.0, "worst_trade": 0.0}
        idx.sort(key=self.t.__getitem__)
        wins = losses = 0
        net = gw = gl = stress = eq = peak = dd = worst = 0.0
        for i in idx:
            x = self.net[i]
            net += x
            stress += self.stress[i]
            if x > 0:
                wins += 1
                gw += x
            elif x < 0:
                losses += 1
                gl -= x
            worst = min(worst, x)
            eq += x
            peak = max(peak, eq)
            dd = max(dd, peak - eq)
        mean = net / n
        var = sum((self.net[i] - mean) ** 2 for i in idx) / (n - 1) if n > 1 else 0.0
        t_stat = mean / math.sqrt(var / n) if var > 0 else 0.0
        return {
            "closed": n, "wins": wins, "losses": losses,
            "win_pct": round(100.0 * wins / n, 2),
            "net": round(net, 2), "stress_net": round(net - stress, 2),
            "gross_win": round(gw, 2), "gross_loss": round(gl, 2),
            "avg_win": round(gw / wins, 3) if wins else 0.0,
            "avg_loss": round(-gl / losses, 3) if losses else 0.0,
            "profit_factor": round(gw / gl, 3) if gl else None,
            "max_dd": round(dd, 2), "t_stat": round(t_stat, 2),
            "median_hold_s": round(median(self.hold[i] for i in idx), 1),
            "worst_trade": round(worst, 2),
        }


# --------------------------------------------------------------------------------------
# One (day, symbol, clock) domain
# --------------------------------------------------------------------------------------
@dataclass
class DomainResult:
    day: str
    symbol: str
    clock: str
    file: str
    status: str = "no_usable_rows"
    ticks: int = 0
    segments: int = 0
    warm_minutes: int = 0
    spread_sum: float = 0.0
    zero_spread: int = 0
    atr_samples: list[float] = field(default_factory=list)  # every warm minute
    entry_atr: list[float] = field(default_factory=list)  # only the minutes that produced an entry
    lots: list[float] = field(default_factory=list)
    spread_usd: list[float] = field(default_factory=list)
    stop_usd: list[float] = field(default_factory=list)
    candidates: int = 0
    skipped_no_fx: int = 0
    counts: Counter = field(default_factory=Counter)
    arms: dict[str, Tally] = field(default_factory=dict)
    wave: WaveTally = field(default_factory=WaveTally)
    day_index: int = 0
    sym_index: int = 0
    dom_id: int = 0
    viable: bool = False

    @property
    def avg_spread(self) -> float:
        return self.spread_sum / self.ticks if self.ticks else 0.0

    @property
    def median_atr(self) -> float:
        return median(self.atr_samples) if self.atr_samples else 0.0

    @property
    def median_entry_atr(self) -> float:
        """ATR14(M1) at the entries; a day with static quotes outside the session has a
        median of zero over all minutes, which says nothing about the minutes that traded."""
        return median(self.entry_atr) if self.entry_atr else self.median_atr

    @property
    def spread_atr(self) -> float:
        atr = self.median_entry_atr
        return self.avg_spread / atr if atr > 0 else float("inf")

    def summary(self) -> dict:
        return {
            "day": self.day, "symbol": self.symbol, "clock": self.clock, "file": self.file,
            "status": self.status, "ticks": self.ticks, "segments": self.segments,
            "warm_minutes": self.warm_minutes, "avg_spread": round(self.avg_spread, 6),
            "median_atr_m1": round(self.median_atr, 6),
            "median_atr_at_entries": round(self.median_entry_atr, 6),
            "spread_over_atr": round(self.spread_atr, 4) if math.isfinite(self.spread_atr) else None,
            "cost_viable": self.viable,
            "median_lot": median(self.lots) if self.lots else None,
            "median_spread_usd": round(median(self.spread_usd), 3) if self.spread_usd else None,
            "median_stop_usd": round(median(self.stop_usd), 3) if self.stop_usd else None,
            "candidates": self.candidates, "skipped_no_fx": self.skipped_no_fx,
            "counts": dict(self.counts), "wave": self.wave.summary(),
            "arms": {name: tally.summary() for name, tally in self.arms.items()},
        }


class DomainSim:
    """Streams one file prefix into one clock domain: candles, entries, arms."""

    def __init__(self, *, day: date, symbol: str, clock: str, spec: Spec, cfg: Config,
                 arms: list[Arm], fx: dict[str, Rates], pools: dict[str, Pool], dump: list | None,
                 day_index: int, sym_index: int, file_name: str):
        self.verified = clock == "VERIFIED"
        self.day_start = float(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
        self.day_end = self.day_start + 86400.0
        self.spec, self.cfg, self.arms, self.fx = spec, cfg, arms, fx
        self.pools, self.dump = pools, dump
        self.active = True
        self.seg = -1
        self.cut = True
        self.prev: Quote | None = None
        self.forming: Candle | None = None
        self.closed: deque[Candle] = deque(maxlen=64)
        self.tr: deque[float] = deque(maxlen=14)
        self.prev_close: float | None = None
        self.atr: float | None = None
        self.m5_sign = 0
        self.m5_body = 0.0
        self.n_closed = 0
        self.last_candidate_bucket: int | None = None
        self.open_paths: list[TradePath] = []
        self.arm_open: dict[str, TradePath | None] = {a.name: None for a in arms}
        self.arm_last_exit: dict[str, float] = {}
        self.targets = sorted({a.target for a in arms if a.target > 0})
        self.gbs = sorted({a.gb for a in arms if a.gb > 0})
        self.nws = sorted({a.nw for a in arms if a.nw > 0})
        self.res = DomainResult(day.isoformat(), symbol, clock, file_name,
                                day_index=day_index, sym_index=sym_index)
        self.res.arms = {a.name: Tally() for a in arms}

    # -- input -------------------------------------------------------------------------
    def reject(self, reason: str) -> None:
        self.res.counts[reason] += 1
        self.cut = True

    def stop_at_marker(self) -> None:
        self.finish()

    def finish(self) -> None:
        if not self.active:
            return
        self._end_segment()
        self.active = False
        if self.res.ticks:
            self.res.segments = self.seg + 1
            if self.res.warm_minutes == 0:
                self.res.status = "no_warm_window"
            elif self.res.candidates == 0 and self.res.skipped_no_fx:
                self.res.status = "no_usd_conversion"
            elif self.res.candidates == 0:
                self.res.status = "no_entries"
            else:
                self.res.status = "modeled"
            self.res.viable = self.res.spread_atr <= self.cfg.viable_spread_atr + 1e-9

    def feed(self, row: dict) -> None:
        if not self.active:
            return
        parsed = parse_quote(row, self.verified, self.day_start, self.day_end)
        if parsed is None:
            if self.verified and row.get("ts_basis") != "mt5_chart":
                self.reject("unverified_clock")
            elif self.verified:
                self.reject("outside_window" if "received_ts_utc" in row else "bad_quote")
            else:
                self.reject("bad_quote")
            return
        ts, clock, bid, ask = parsed
        p = self.prev
        if p is not None:
            if (ts, clock, bid, ask) == (p.ts, p.clock, p.bid, p.ask):
                self.res.counts["duplicates"] += 1
                return
            if ts < p.ts - 1.5 and self.cfg.stale == "drop":
                self.res.counts["stale_dropped"] += 1
                return
            if (not 0 <= clock - p.clock <= GAP or ts - p.ts > GAP or ts < p.ts - 1.5
                    or int(ts // 60) < int(p.ts // 60)):
                self.cut = True
        if self.cut:
            self._end_segment()
            self.seg += 1
            self.cut = False
            self._reset_chain()
        q = Quote(ts, clock, bid, ask, self.seg)
        self.prev = q
        self._on_quote(q)

    # -- candles -----------------------------------------------------------------------
    def _reset_chain(self) -> None:
        self.forming = None
        self.closed.clear()
        self.tr.clear()
        self.prev_close = None
        self.atr = None
        self.m5_sign = 0
        self.m5_body = 0.0
        self.n_closed = 0
        self.last_candidate_bucket = None

    def _end_segment(self) -> None:
        for path in list(self.open_paths):
            self._finalize(path)
        self.open_paths.clear()

    def _candle_update(self, q: Quote) -> Candle | None:
        start = int(q.ts // 60) * 60
        c = self.forming
        if c is not None and c.start == start:
            c.high = max(c.high, q.bid)
            c.low = min(c.low, q.bid)
            c.close = q.bid
            return None
        closed = None
        if c is not None:
            if not c.partial and c.start == start - 60:
                closed = c
                self._on_closed(c)
            else:
                self._reset_chain()
        if start % 300 == 0:
            self._m5_update(start)
        self.forming = Candle(start, q.bid, q.bid, q.bid, q.bid, partial=(c is None and q.ts != start))
        return closed

    def _on_closed(self, c: Candle) -> None:
        self.closed.append(c)
        if self.prev_close is None:
            tr = c.high - c.low
        else:
            tr = max(c.high - c.low, abs(c.high - self.prev_close), abs(c.low - self.prev_close))
        self.tr.append(tr)
        self.prev_close = c.close
        if len(self.tr) == self.tr.maxlen:
            self.atr = sum(self.tr) / len(self.tr)
        self.n_closed += 1
        if self.atr is not None and self.n_closed >= self.cfg.warm_m1:
            self.res.warm_minutes += 1
            self.res.atr_samples.append(self.atr)

    def _m5_update(self, start: int) -> None:
        self.m5_sign = 0
        self.m5_body = 0.0
        if len(self.closed) < 5:
            return
        first = self.closed[-5]
        if first.start != start - 300:
            return
        for k in range(1, 5):
            if self.closed[-5 + k].start != first.start + 60 * k:
                return
        body = self.closed[-1].close - first.open
        self.m5_sign = sign(body)
        self.m5_body = body

    # -- quotes ------------------------------------------------------------------------
    def _on_quote(self, q: Quote) -> None:
        res = self.res
        res.ticks += 1
        spread = q.ask - q.bid
        res.spread_sum += spread
        if spread <= 0:
            res.zero_spread += 1
        closed = self._candle_update(q)
        finished = False
        for path in self.open_paths:
            path.push(q, closed)
            if path.ended and not path.finalized:
                self._finalize(path)
                finished = True
        if finished:
            self.open_paths = [p for p in self.open_paths if not p.finalized]
        self._maybe_signal(q, closed)

    def _lot_for(self, atr: float, unit: float) -> float:
        cfg, spec = self.cfg, self.spec
        if cfg.lot_mode == "min":
            return spec.volume_min
        if cfg.lot_mode == "fixed":
            return cfg.lot
        if atr <= 0 or unit <= 0:
            return spec.volume_min
        raw = cfg.atr_usd / (atr * unit)
        lot = round(math.floor(raw / spec.volume_step + 1e-9) * spec.volume_step, 6)
        return min(max(lot, spec.volume_min), max(cfg.max_lot, spec.volume_min))

    def _maybe_signal(self, q: Quote, closed: Candle | None) -> None:
        cfg = self.cfg
        if self.atr is None or self.n_closed < cfg.warm_m1:
            return
        if not cfg.random_time and self.m5_sign == 0:
            return
        if cfg.random_live and (closed is None or closed.sign == 0 or self.atr <= 0):
            return  # same trigger as the rule: a closed M1 candle that moved, in a live market
        bucket = int(q.ts // 60) * 60
        if self.last_candidate_bucket == bucket:
            return
        eff_spread = max(q.ask - q.bid, self.spec.point)
        if cfg.random_time:
            side = _coin_side(bucket)
            body = closed.body if (cfg.random_live and closed is not None) else 0.0
            fresh_ref = q.ts
        elif cfg.entry == "closed":
            if closed is None:
                return
            body = closed.body
            side = closed.sign
            fresh_ref = q.ts
            if cfg.min_body_spread > 0 and (
                abs(body) < cfg.min_body_spread * eff_spread
                or abs(self.m5_body) < cfg.min_body_spread * eff_spread
            ):
                return
        else:
            c = self.forming
            body = c.body
            side = c.sign
            fresh_ref = float(c.start)
            if abs(body) < max(cfg.live_min_body_spread * eff_spread, cfg.live_min_body_atr * self.atr):
                return
        if not cfg.random_time and (side == 0 or side != self.m5_sign):
            return
        if cfg.fade:
            side = -side  # diagnostic: the opposite of the rule under test
        unit = usd_unit(self.spec, q.clock, q.bid, self.fx)
        if unit is None:
            self.res.skipped_no_fx += 1
            return
        lot = self._lot_for(self.atr, unit)
        if not legal_lot(lot, self.spec):
            self.res.counts["illegal_lot"] += 1
            return
        stop_dist = max(cfg.stop_atr * self.atr, cfg.stop_spread * eff_spread)
        fee = cfg.fee_per_lot * lot
        ctx = {
            "m1_body": round(body, 6), "m5_body": round(self.m5_body, 6),
            "atr": round(self.atr, 6), "spread": round(q.ask - q.bid, 6),
            "hour": int(q.clock // 3600) % 24,
        }
        self.last_candidate_bucket = bucket
        res = self.res
        res.candidates += 1
        if self.atr <= 0:
            res.counts["zero_atr_entry"] += 1  # flat M1 range: sizing and stop are degenerate
        res.entry_atr.append(self.atr)
        res.lots.append(lot)
        res.spread_usd.append(eff_spread * lot * unit)
        res.stop_usd.append(stop_dist * lot * unit)
        path = TradePath(q, side, lot=lot, unit=unit, fee=fee, stop_dist=stop_dist, atr=self.atr,
                    spread=eff_spread, targets=self.targets, gbs=self.gbs, nws=self.nws, ctx=ctx)
        for arm in self.arms:
            old = self.arm_open[arm.name]
            if old is not None:
                found = old.exit_for(arm)
                if found is None:
                    continue  # still in the previous trade: no overlapping positions
                self._record(old, arm, found[0], found[1])
                self.arm_open[arm.name] = None
            last_exit = self.arm_last_exit.get(arm.name)
            if last_exit is not None:
                if cfg.entry == "closed" and fresh_ref <= last_exit:
                    continue
                if cfg.entry == "live" and fresh_ref < last_exit:
                    continue
            path.arms.append(arm)
            self.arm_open[arm.name] = path
        self.open_paths.append(path)

    def _finalize(self, path: TradePath) -> None:
        path.finalized = True
        ix = path.indices()
        for arm in path.arms:
            if self.arm_open.get(arm.name) is not path:
                continue
            self.arm_open[arm.name] = None
            found = path.exit_for(arm, ix)
            if found is None:
                self._record(path, arm, len(path.fav) - 1, "censored")
            else:
                self._record(path, arm, found[0], found[1])
        self.res.wave.add(path, ix)

    def _record(self, path: TradePath, arm: Arm, idx: int, reason: str) -> None:
        net = path.net[idx]
        usd = path.lot * path.unit
        stress = path.spread * usd
        hold = path.ts[idx] - path.entry_ts
        candles = sum(1 for i, _c in path.closes if i <= idx)
        self.arm_last_exit[arm.name] = path.ts[idx]
        self.res.arms[arm.name].add(net, stress, reason, hold, candles)
        if reason != "censored":  # pooled statistics are booked trades only, like every Tally
            self.pools[arm.name].add(path.ts[idx], net, stress, hold, self.res.day_index,
                                     self.res.sym_index, self.res.dom_id)
        if self.dump is not None and arm.name in self.dump.names:
            self.dump.add({
                "day": self.res.day, "symbol": self.res.symbol, "clock": self.res.clock,
                "arm": arm.name, "side": "BUY" if path.side == 1 else "SELL", "lot": path.lot,
                "entry_chart_ts": round(path.entry_ts, 3), "exit_chart_ts": round(path.ts[idx], 3),
                "entry_clock": round(path.entry_clock, 3), "exit_clock": round(path.clock_at(idx), 3),
                "hold_s": round(hold, 3), "candles": candles,
                "entry_fill": path.fill, "exit_mark": path.fill + path.side * path.fav[idx],
                "net_usd": round(net, 4), "stress_usd": round(stress, 4), "reason": reason,
                "mfe_usd": round(path.peak[idx] * usd, 4), "mae_usd": round(path.trough[idx] * usd, 4),
                **path.ctx,
            })


# --------------------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------------------
def run_file(path: Path, size: int, meta: Counter, *, day: date, spec: Spec, cfg: Config,
             arms: list[Arm], fx: dict[str, dict[str, Rates]], pools: dict[str, Pool],
             dump: list | None, day_index: int, sym_index: int, dom_base: int) -> list[DomainResult]:
    """One pass over a pinned prefix: a VERIFIED domain and a LEGACY_CHART domain."""
    sims = {
        clock: DomainSim(day=day, symbol=spec.symbol, clock=clock, spec=spec, cfg=cfg, arms=arms,
                         fx=fx.get(clock, {}), pools=pools, dump=dump, day_index=day_index,
                         sym_index=sym_index, file_name=path.name)
        for clock in DAY_NAMES
    }
    for k, sim in enumerate(sims.values()):
        sim.res.dom_id = dom_base + k
    verified, legacy = sims["VERIFIED"], sims["LEGACY_CHART"]
    if cfg.no_legacy:
        legacy.active = False
    for row in iter_rows(path, size, meta):
        if row is None:
            verified.reject("malformed")
            legacy.reject("malformed")
            continue
        if "ts_basis" in row or "received_ts_utc" in row:
            legacy.stop_at_marker()
            verified.feed(row)
        else:
            verified.reject("unverified_clock")
            if legacy.active:
                legacy.feed(row)
    verified.finish()
    legacy.finish()
    return [s.res for s in (verified, legacy) if s.res.ticks > 0]


def build_rates(path: Path, size: int, meta: Counter, *, day: date, verified: bool,
                rates: Rates) -> None:
    day_start = float(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
    for row in iter_rows(path, size, meta):
        if row is None:
            continue
        tagged = "ts_basis" in row or "received_ts_utc" in row
        if tagged != verified:
            if not verified:
                break  # the legacy prefix ends at the first tagged row
            continue
        parsed = parse_quote(row, verified, day_start, day_start + 86400.0)
        if parsed is not None:
            rates.add(parsed[1], parsed[2])


FX_REFERENCE_SYMBOLS = ("USDJPY_i", "EURJPY_i")


def load_fx_references(files) -> dict[str, dict[str, Rates]]:
    """One as-of series per (clock domain, symbol) spanning every day, read in day order.
    Keying by the file alone kept only the last day, so earlier days lost their quotes."""
    series: dict[tuple[str, str], Rates] = {}
    for day, symbol, path, size in sorted(files, key=lambda f: (f[0], f[1])):
        if symbol not in FX_REFERENCE_SYMBOLS:
            continue
        for clock in DAY_NAMES:
            rates = series.get((clock, symbol))
            if rates is None:
                rates = series[(clock, symbol)] = Rates(1.5 if clock == "LEGACY_CHART" else 0.25)
            build_rates(path, size, Counter(), day=day, verified=clock == "VERIFIED", rates=rates)
    fx: dict[str, dict[str, Rates]] = {clock: {} for clock in DAY_NAMES}
    for (clock, symbol), rates in series.items():
        rates.finish()
        if rates.t:
            fx[clock][symbol] = rates
    return fx


def resolve_days(args, logs_dir: Path) -> list[date]:
    if args.days:
        return sorted({date.fromisoformat(d) for d in args.days})
    if args.day:
        end = date.fromisoformat(args.day)
        return [end - timedelta(days=k) for k in range(max(0, args.previous_days), -1, -1)]
    found = set()
    for p in logs_dir.glob("s1_ticks_*_*.jsonl"):
        tail = p.stem.rsplit("_", 1)[-1]
        if len(tail) == 8 and tail.isdigit():
            try:
                found.add(date(int(tail[:4]), int(tail[4:6]), int(tail[6:])))
            except ValueError:
                continue
    if not found:
        raise FileNotFoundError(f"no s1_ticks_<SYM>_<YYYYMMDD>.jsonl files in {logs_dir}")
    return sorted(found)[-max(1, args.max_days):]


def build_demo(dirpath: Path, day: date) -> None:
    """Synthetic tapes for --demo: three symbols, a +2h chart clock, two recorder gaps."""
    t0 = int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp())
    rows = (
        ("XAUUSD_i", 3660.0, 0.40, 0.25, 0.004, 2),
        ("NAS100_i", 27480.0, 2.9, 2.0, 0.30, 1),
        ("USDJPY_i", 160.90, 0.024, 0.003, 0.0005, 3),
    )
    for k, (symbol, px, spread, sigma, drift, digits) in enumerate(rows):
        rng = random.Random(1234 + k)
        with (dirpath / f"s1_ticks_{symbol}_{day:%Y%m%d}.jsonl").open("w", encoding="utf-8") as out:
            for i in range(6 * 3600):
                if 7200 <= i < 7320 or 14400 <= i < 14445:
                    continue
                regime = 1 if (i // 1200) % 2 == 0 else -1
                px += drift * regime + rng.gauss(0.0, sigma)
                bid = round(px, digits)
                out.write(json.dumps({
                    "ts": t0 + i + 7200, "ts_basis": "mt5_chart", "received_ts_utc": t0 + i + 0.05,
                    "bid": bid, "ask": round(bid + spread, digits),
                    "m1": {"bias": 0, "label": "DEMO", "support": None, "resistance": None, "atr_m1": None},
                }) + "\n")


# --------------------------------------------------------------------------------------
# Aggregation and reporting
# --------------------------------------------------------------------------------------
def gate(pool: dict, cells: list[dict], days: list[dict]) -> dict:
    """Pre-set verdict gate; every part must hold on the same arm."""
    n_cells = len(cells)
    pos_cells = sum(1 for c in cells if c["net"] > 0)
    n_days = len(days)
    pos_days = sum(1 for d in days if d["net"] > 0)
    checks = {
        "stress_net_positive": pool["stress_net"] > 0,
        "cells_positive_ge_60pct": n_cells > 0 and pos_cells / n_cells >= 0.60,
        "days_positive_ge_two_thirds": n_days > 0 and pos_days / n_days >= 2.0 / 3.0 - 1e-9,
    }
    return {
        "checks": checks, "passed": all(checks.values()),
        "positive_cells": pos_cells, "cells": n_cells,
        "positive_days": pos_days, "days": n_days,
    }


def print_report(ctx: dict, out) -> None:
    w = out.write
    cfg: Config = ctx["cfg"]
    ref: str = ctx["ref_arm"]
    domains: list[DomainResult] = ctx["domains"]
    w("== M1 WAVE RIDER (offline, read-only, stdlib) ==\n")
    w(f"rev: {ctx['rev']}   logs: {ctx['logs_dir']}\n")
    if ctx["demo"]:
        w("**** SYNTHETIC DEMO TAPES - the numbers below are NOT market results ****\n")
    if cfg.fade:
        w("**** DIAGNOSTIC FADE MODE: every entry is the OPPOSITE of the rule under test ****\n")
    if cfg.random_time and cfg.random_live:
        w("**** CONTROL (LIVE-MATCHED): RANDOM SIDE at the rule's trigger times, the M5/M1 rule is NOT applied ****\n")
    elif cfg.random_time:
        w("**** CONTROL: RANDOM-TIME ENTRIES - every warm M1 minute, side from a hash, the M5/M1 rule is NOT applied ****\n")
    w(f"days: {', '.join(ctx['days'])}   files: {ctx['files_found']} found / {ctx['files_read']} read"
      f"   domains: {len(domains)} modeled, {len(ctx['skipped'])} without a usable result"
      f"   inputs: {ctx['total_bytes']:,} bytes, fingerprint {ctx['fingerprint']}\n")
    w(f"entry: {_entry_text(cfg)} | warm-up {cfg.warm_m1} M1"
      f" | one position per symbol | stop max({cfg.stop_atr}xATR14, {cfg.stop_spread}xspread)"
      f" | stale quotes: {cfg.stale}\n")
    lot_txt = (f"${cfg.atr_usd:.2f} per ATR14(M1)" if cfg.lot_mode == "atr"
               else "minimum lot" if cfg.lot_mode == "min" else f"fixed {cfg.lot}")
    w(f"lot: {lot_txt} (min {ctx['min_lot']:.2f}, max {cfg.max_lot:g}) | fee ${cfg.fee_per_lot:g}/lot round turn"
      f" | give-back {cfg.giveback:.0%} | no-wave {cfg.nowave_seconds}s | reference exit {ref}\n")

    if not domains:
        w("\nNo domain had usable rows. Check --logs-dir / --days and the file names.\n")
        return

    # [1] per symbol -------------------------------------------------------------------
    w(f"\n[1] PER SYMBOL (reference exit {ref}; pooled over days and clock domains)\n")
    w(f"{'symbol':20s} {'dom':>5s} {'warm_m':>7s} {'spread':>9s} {'atr@ent':>9s} {'sp/atr':>6s} "
      f"{'lot':>7s} {'sp$':>6s} {'stop$':>6s} {'cand':>5s} {'trades':>6s} {'win%':>6s} {'net$':>9s} "
      f"{'avgW':>6s} {'avgL':>6s} {'PF':>5s}\n")
    for row in ctx["by_symbol"]:
        w(f"{row['symbol'][:20]:20s} {row['domains']:>5s} {row['warm_minutes']:>7d} "
          f"{row['avg_spread']:>9.4f} {row['median_atr']:>9.4f} {row['spread_atr']:>6.2f} "
          f"{row['lot']:>7.2f} {row['spread_usd']:>6.2f} {row['stop_usd']:>6.2f} {row['candidates']:>5d} "
          f"{row['trades']:>6d} {row['win_pct']:>6.1f} {row['net']:>9.2f} {row['avg_win']:>6.2f} "
          f"{row['avg_loss']:>6.2f} {pf_text(row['gross_win'], row['gross_loss']):>5s}\n")

    # [2] by day -----------------------------------------------------------------------
    w(f"\n[2] REFERENCE EXIT {ref} BY DAY x CLOCK\n")
    w(f"{'day':10s} {'clock':12s} {'dom':>4s} {'trades':>6s} {'win%':>6s} {'net$':>9s} {'stress$':>9s} {'PF':>5s}\n")
    for row in ctx["by_day"]:
        w(f"{row['day']:10s} {row['clock']:12s} {row['domains']:>4d} {row['trades']:>6d} "
          f"{row['win_pct']:>6.1f} {row['net']:>9.2f} {row['stress_net']:>9.2f} "
          f"{pf_text(row['gross_win'], row['gross_loss']):>5s}\n")

    # [3] arms -------------------------------------------------------------------------
    w(f"\n[3] EXIT ARMS (same entries for every arm; viable = spread/ATR <= {cfg.viable_spread_atr:.2f})\n")
    w(f"{'arm':16s} {'trades':>6s} {'win%':>6s} {'net$':>9s} {'stress$':>9s} {'PF':>5s} {'maxDD$':>8s} "
      f"{'t':>6s} {'med_s':>6s} | {'viable':>6s} {'v_net$':>9s} {'v_win%':>6s}\n")
    for row in ctx["arm_rows"]:
        v = row["viable"]
        w(f"{row['arm']:16s} {row['closed']:>6d} {row['win_pct']:>6.1f} {row['net']:>9.2f} "
          f"{row['stress_net']:>9.2f} {pf_text(row['gross_win'], row['gross_loss']):>5s} {row['max_dd']:>8.2f} "
          f"{row['t_stat']:>6.2f} {row['median_hold_s']:>6.0f} | {v['closed']:>6d} {v['net']:>9.2f} "
          f"{v['win_pct']:>6.1f}\n")

    # [4] wave quality -----------------------------------------------------------------
    wave = ctx["wave"]
    w(f"\n[4] WAVE QUALITY ({wave['entries']} candidate entries, before any exit rule; "
      f"median MFE {wave['median_mfe_atr']} ATR / MAE {wave['median_mae_atr']} ATR)\n")
    w(f"{'within':>7s} {'reach+$1':>9s} {'reach+$2':>9s} {'reach+$3':>9s} {'stop hit':>9s} "
      f"{'wave died':>9s} {'med MFE':>9s} {'med MFE$':>9s}\n")
    for k in ("1", "2", "3", "4"):
        slot = wave["by_candles"][k]
        n = wave["entries"] or 1
        reach = slot["reach_usd"]
        w(f"{k + ' M1':>7s} {100.0 * reach.get('1', 0) / n:>8.1f}% {100.0 * reach.get('2', 0) / n:>8.1f}% "
          f"{100.0 * reach.get('3', 0) / n:>8.1f}% {100.0 * slot['stop'] / n:>8.1f}% "
          f"{100.0 * slot['turn'] / n:>8.1f}% {slot['median_mfe_atr'] if slot['median_mfe_atr'] is not None else 0:>9.2f} "
          f"{slot['median_mfe_usd'] if slot['median_mfe_usd'] is not None else 0:>9.2f}\n")

    # [5] reference detail -------------------------------------------------------------
    ref_stats = ctx["arm_stats"][ref]
    ref_tally = ctx["ref_tally"]
    w(f"\n[5] REFERENCE EXIT {ref} DETAIL\n")
    parts = []
    for reason, count in sorted(ref_tally["reasons"].items(), key=lambda kv: -kv[1]):
        avg = ref_tally["reason_net"][reason] / count
        parts.append(f"{reason} {count} (avg {money(avg)})")
    w("exit reasons: " + (" | ".join(parts) or "-") + "\n")
    candles = " ".join(f"{k}c:{v}" for k, v in ref_tally["candles_at_exit"].items())
    w(f"hold: median {ref_stats['median_hold_s']:.0f}s | candles at exit: {candles or '-'}"
      f" | censored at a gap/end: {ref_tally['censored']} (marked {money(ref_tally['censored_mark'])})\n")

    # [6] stability --------------------------------------------------------------------
    st = ctx["stability"]
    w(f"\n[6] STABILITY OF {ref}\n")
    w(f"day x symbol x clock cells with trades: {st['cells']} | positive {st['positive_cells']} "
      f"({100.0 * st['positive_cells'] / max(1, st['cells']):.0f}%) | median cell {money(st['median_cell'])}"
      f" | worst {money(st['worst_cell']['net'])} ({st['worst_cell']['label']})"
      f" | best {money(st['best_cell']['net'])} ({st['best_cell']['label']})\n")

    # [7] walk-forward -----------------------------------------------------------------
    if ctx["walk_forward"]:
        w("\n[7] WALK-FORWARD (pick the best arm on earlier days, apply it to the next day)\n")
        for row in ctx["walk_forward"]:
            w(f"{row['day']}: picked {row['arm']:16s} (prior {money(row['prior_net'])}) -> "
              f"{money(row['net'])} on {row['trades']} trades\n")

    # verdict --------------------------------------------------------------------------
    w("\nVERDICT GATE (pre-set: stress net > 0 AND >=60% of cells positive AND >=2/3 of days positive)\n")
    for label, key in (("reference exit", "gate_ref"), ("best pooled arm (selected after seeing results)", "gate_best")):
        g = ctx[key]
        flags = " ".join(f"{name}={'Y' if ok else 'N'}" for name, ok in g["checks"].items())
        w(f"  {label}: {flags} -> {'PASS' if g['passed'] else 'FAIL'}"
          f"  (cells {g['positive_cells']}/{g['cells']}, days {g['positive_days']}/{g['days']})\n")
    w(f"\n{ctx['arm_count']} exit arms were evaluated on the same entries; the best row is expected to look\n"
      "good by chance. Decide on day/symbol consistency, then re-run the chosen arm on unseen days.\n")
    if cfg.random_time and cfg.random_live:
        w("This control keeps the rule's trigger times and market conditions, and only the side is random.\n"
          "It was added after the all-minutes control was found to enter in flat markets (ATR 0). It is a\n"
          "sensitivity check, not part of the pre-set verdict. If the aligned rule does not beat it, the\n"
          "M5 alignment adds nothing at the same entry times.\n")
    elif cfg.random_time:
        w("This is a control: it shows what the same exits earn when entry timing and direction carry no\n"
          "information. If the aligned rule does not beat it on the same days, the rule adds nothing.\n")
    if cfg.fade:
        w("The pre-set gate was defined for the aligned rule. In fade mode it only describes this\n"
          "sample: the opposite side was chosen after seeing the aligned rule fail, so a PASS here\n"
          "is a new hypothesis and needs days that were not used to form it.\n")
    for note in ctx["notes"]:
        w(f"NOTE: {note}\n")
    w(f"REPORT={ctx['report_path']}\n")


# --------------------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------------------
def parse_args(argv):
    p = argparse.ArgumentParser(
        prog="m1_wave_rider_offline",
        description="Offline test of 'M5+M1 aligned -> ride the M1 wave' on recorded 1-second ticks.",
    )
    p.add_argument("--logs-dir", default=str(Path.home() / "trade-mcp-live" / "logs"))
    p.add_argument("--day", help="UTC file day YYYY-MM-DD (with --previous-days for earlier days)")
    p.add_argument("--previous-days", type=int, default=0, help="days before --day to include (0..14)")
    p.add_argument("--days", nargs="*", help="explicit UTC file days YYYY-MM-DD")
    p.add_argument("--max-days", type=int, default=3, help="without --day/--days: latest N days with files")
    p.add_argument("--symbols", nargs="*", help="restrict to these broker symbols")
    p.add_argument("--entry", choices=("closed", "live"), default="closed")
    p.add_argument("--lot-mode", choices=("atr", "min", "fixed"), default="atr")
    p.add_argument("--atr-usd", type=float, default=2.0, help="lot so that 1x ATR14(M1) is worth this many USD")
    p.add_argument("--lot", type=float, default=0.01, help="lot for --lot-mode fixed")
    p.add_argument("--max-lot", type=float, default=50.0)
    p.add_argument("--fee-per-lot", type=float, default=0.0, help="round-turn commission, USD per lot")
    p.add_argument("--stop-atr", type=float, default=1.6)
    p.add_argument("--stop-spread", type=float, default=3.0)
    p.add_argument("--warm-m1", type=int, default=15, help="closed M1 candles required before the first entry")
    p.add_argument("--nowave-seconds", type=int, default=20)
    p.add_argument("--giveback", type=float, default=0.5)
    p.add_argument("--live-min-body-atr", type=float, default=0.5)
    p.add_argument("--live-min-body-spread", type=float, default=1.0)
    p.add_argument("--min-body-spread", type=float, default=0.0,
                   help="closed entry: require |M1 body| and |M5 body| >= this many spreads")
    p.add_argument("--viable-spread-atr", type=float, default=1.0 / 3.0)
    p.add_argument("--no-legacy", action="store_true", help="ignore rows without the verified clock fields")
    p.add_argument("--stale", choices=("drop", "cut"), default="drop",
                   help="a quote more than 1.5 s behind the previous one: drop it (default, corrected model) "
                        "or cut the segment (previous model, for comparison)")
    p.add_argument("--side", choices=("aligned", "fade", "random-time", "random-live"), default="aligned",
                   help="fade = diagnostic: the opposite side of the rule; random-time = control: every warm "
                        "M1 minute, side from a hash; random-live = control at the rule's trigger times "
                        "(live market only), side from a hash (default: aligned)")
    p.add_argument("--specs", help="JSON file with symbol spec overrides")
    p.add_argument("--out", help="JSON report path (default: a private file in the temp dir)")
    p.add_argument("--dump-trades", help="CSV of closed trades for the printed arms")
    p.add_argument("--demo", action="store_true", help="run on synthetic tapes written to a temp dir")
    p.add_argument("--quiet", action="store_true", help="no progress on stderr")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if not 0 <= args.previous_days <= 14:
        print("--previous-days must be in 0..14", file=sys.stderr)
        return 2
    if args.warm_m1 < 15:
        print("--warm-m1 must be >= 15 (ATR14 and one complete M5 candle)", file=sys.stderr)
        return 2
    if not 0 < args.giveback < 1 or args.stop_atr <= 0 or args.stop_spread <= 0 or args.atr_usd <= 0:
        print("--giveback must be in (0,1); stop and lot multipliers must be positive", file=sys.stderr)
        return 2
    if args.nowave_seconds <= 0 or args.max_lot <= 0 or args.fee_per_lot < 0:
        print("--nowave-seconds and --max-lot must be positive; --fee-per-lot >= 0", file=sys.stderr)
        return 2
    cfg = Config(
        entry=args.entry, lot_mode=args.lot_mode, atr_usd=args.atr_usd, lot=args.lot,
        max_lot=args.max_lot, fee_per_lot=args.fee_per_lot, stop_atr=args.stop_atr,
        stop_spread=args.stop_spread, warm_m1=args.warm_m1, nowave_seconds=args.nowave_seconds,
        giveback=args.giveback, live_min_body_atr=args.live_min_body_atr,
        live_min_body_spread=args.live_min_body_spread, min_body_spread=args.min_body_spread,
        viable_spread_atr=args.viable_spread_atr, no_legacy=args.no_legacy, fade=args.side == "fade",
        random_time=args.side in ("random-time", "random-live"), random_live=args.side == "random-live",
        stale=args.stale,
    )
    try:
        specs = load_specs(args.specs)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"bad --specs: {exc}", file=sys.stderr)
        return 2
    arms = build_arms(cfg)
    ref_arm = arm_name(REF_T, REF_B, 0.0, cfg.nowave_seconds)
    # the printed subset of the grid: (candle cap, USD target, give-back on, no-wave on)
    show = [(0, 0, 0, 0), (1, 0, 0, 0), (2, 0, 0, 0), (3, 0, 0, 0), (4, 0, 0, 0),
            (1, 1, 0, 0), (3, 1, 0, 0), (3, 2, 0, 0), (3, 3, 0, 0), (4, 2, 0, 0), (4, 3, 0, 0),
            (3, 2, 0, 1), (3, 2, 1, 0), (3, 2, 1, 1), (1, 1, 0, 1), (4, 3, 1, 1)]
    by_key = {(a.t, a.target, a.gb > 0, a.nw > 0): a.name
              for a in arms if a.nw in (0, cfg.nowave_seconds)}
    printed = [by_key[(t, float(b), bool(g), bool(n))] for t, b, g, n in show]
    extra_nw = [a.name for a in arms if a.t == REF_T and a.target == REF_B and a.gb == 0.0
                and a.nw not in (0, cfg.nowave_seconds)]
    printed_set = set(printed) | set(extra_nw)

    demo_dir = None
    if args.demo:
        demo_dir = Path(tempfile.mkdtemp(prefix="m1-wave-demo-"))
        demo_day = date(2026, 12, 3)
        build_demo(demo_dir, demo_day)
        logs_dir, days = demo_dir, [demo_day]
    else:
        logs_dir = Path(args.logs_dir).expanduser()
        if not logs_dir.is_dir():
            print(f"logs dir not found: {logs_dir}", file=sys.stderr)
            return 2
        try:
            days = resolve_days(args, logs_dir)
        except ValueError as exc:
            print(f"bad day: {exc}", file=sys.stderr)
            return 2
        except FileNotFoundError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    symbols = sorted(s for s in specs if not args.symbols or s in set(args.symbols))
    if not symbols:
        print("no known symbol selected; check --symbols / --specs", file=sys.stderr)
        return 2

    files: list[tuple[date, str, Path, int]] = []
    for day in days:
        for symbol in symbols:
            path = logs_dir / f"s1_ticks_{specs[symbol].safe}_{day:%Y%m%d}.jsonl"
            try:
                size = path.stat().st_size
            except OSError:
                continue
            if size > 0:
                files.append((day, symbol, path, size))
    if not files:
        print(f"no non-empty tick files for {', '.join(d.isoformat() for d in days)} in {logs_dir}",
              file=sys.stderr)
        return 2

    def log(msg: str) -> None:
        if not args.quiet:
            print(msg, file=sys.stderr, flush=True)

    day_index = {d: i for i, d in enumerate(days)}
    sym_index = {s: i for i, s in enumerate(symbols)}
    fingerprint = hashlib.sha256()
    total_bytes = sum(size for _d, _s, _p, size in files)
    file_meta: dict[str, Counter] = {}

    # pass 1: FX reference tapes (USDJPY for JPY crosses, EURJPY+USDJPY for the EUR index).
    # This pass may stop early, so it keeps its own counters; the reported identity of every
    # file (size + SHA-256) comes from the one full pass below.
    try:
        fx = load_fx_references(files)
    except (OSError, ValueError) as exc:
        print(f"cannot read the FX reference tapes: {exc}", file=sys.stderr)
        return 2

    # pass 2: simulate every file once
    pools = {a.name: Pool() for a in arms}
    domains: list[DomainResult] = []
    skipped: list[DomainResult] = []
    with contextlib.ExitStack() as stack:
        dump = None
        if args.dump_trades:
            handle = stack.enter_context(open(args.dump_trades, "w", newline="", encoding="utf-8"))
            dump = TradeDump(printed_set, handle)
        for n, (day, symbol, path, size) in enumerate(files, 1):
            meta = file_meta.setdefault(path.name, Counter())
            log(f"[{n}/{len(files)}] {path.name} ({size / 1e6:.1f} MB)")
            try:
                res = run_file(path, size, meta, day=day, spec=specs[symbol], cfg=cfg, arms=arms,
                               fx=fx, pools=pools, dump=dump, day_index=day_index[day],
                               sym_index=sym_index[symbol], dom_base=2 * (n - 1))
            except (OSError, ValueError) as exc:
                print(f"cannot read {path}: {exc}", file=sys.stderr)
                return 2
            for d in res:
                if d.status == "modeled":
                    domains.append(d)
                else:
                    skipped.append(d)
                    log(f"    {d.clock}: {d.status} (ticks={d.ticks}, warm_minutes={d.warm_minutes})")
            fingerprint.update(f"{path.name}:{size}:{meta.get('sha256', '')}\n".encode())

    # aggregation ----------------------------------------------------------------------
    wave = WaveTally()
    for d in domains:
        wave.merge(d.wave)
    by_symbol = []
    for symbol in symbols:
        ds = [d for d in domains if d.symbol == symbol]
        if not ds:
            continue
        tally = Tally()
        for d in ds:
            tally.merge(d.arms[ref_arm])
        lots = [x for d in ds for x in d.lots]
        sp_usd = [x for d in ds for x in d.spread_usd]
        st_usd = [x for d in ds for x in d.stop_usd]
        atrs = sorted(x for d in ds for x in d.entry_atr)
        ticks = sum(d.ticks for d in ds)
        avg_spread = sum(d.spread_sum for d in ds) / ticks if ticks else 0.0
        med_atr = median(atrs) if atrs else 0.0
        by_symbol.append({
            "symbol": symbol,
            "domains": f"{sum(d.clock == 'VERIFIED' for d in ds)}V{sum(d.clock != 'VERIFIED' for d in ds)}L",
            "warm_minutes": sum(d.warm_minutes for d in ds),
            "avg_spread": avg_spread, "median_atr": med_atr,
            "spread_atr": avg_spread / med_atr if med_atr > 0 else float("inf"),
            "lot": median(lots) if lots else 0.0,
            "spread_usd": median(sp_usd) if sp_usd else 0.0,
            "stop_usd": median(st_usd) if st_usd else 0.0,
            "candidates": sum(d.candidates for d in ds),
            "trades": tally.closed, "win_pct": 100.0 * tally.wins / tally.closed if tally.closed else 0.0,
            "net": tally.net, "gross_win": tally.gross_win, "gross_loss": tally.gross_loss,
            "avg_win": tally.gross_win / tally.wins if tally.wins else 0.0,
            "avg_loss": -tally.gross_loss / tally.losses if tally.losses else 0.0,
        })
    by_day = []
    for day in days:
        for clock in DAY_NAMES:
            ds = [d for d in domains if d.day == day.isoformat() and d.clock == clock]
            if not ds:
                continue
            tally = Tally()
            for d in ds:
                tally.merge(d.arms[ref_arm])
            by_day.append({
                "day": day.isoformat(), "clock": clock, "domains": len(ds),
                "trades": tally.closed, "win_pct": 100.0 * tally.wins / tally.closed if tally.closed else 0.0,
                "net": tally.net, "stress_net": tally.net - tally.stress,
                "gross_win": tally.gross_win, "gross_loss": tally.gross_loss,
            })

    arm_stats = {a.name: pools[a.name].stats() for a in arms}
    viable_by_id = {d.dom_id: d.viable for d in domains}
    arm_rows = []
    for name in printed + extra_nw:
        row = dict(arm_stats[name])
        row["arm"] = name
        row["viable"] = pools[name].stats(
            [i for i, dom in enumerate(pools[name].dom) if viable_by_id.get(dom, False)]
        )
        arm_rows.append(row)

    ref_merged = Tally()
    for d in domains:
        ref_merged.merge(d.arms[ref_arm])
    cells = []
    for d in domains:
        t = d.arms[ref_arm]
        if t.closed:
            cells.append({"net": t.net, "label": f"{d.day} {d.symbol} {d.clock}", "trades": t.closed})
    cells.sort(key=lambda c: c["net"])
    stability = {
        "cells": len(cells),
        "positive_cells": sum(1 for c in cells if c["net"] > 0),
        "median_cell": median(c["net"] for c in cells) if cells else 0.0,
        "worst_cell": cells[0] if cells else {"net": 0.0, "label": "-"},
        "best_cell": cells[-1] if cells else {"net": 0.0, "label": "-"},
    }

    walk_forward = []
    for i, day in enumerate(days):
        if i == 0:
            continue
        prior: Counter = Counter()
        prior_trades: Counter = Counter()
        for earlier in days[:i]:
            for d in domains:
                if d.day == earlier.isoformat():
                    for name, t in d.arms.items():
                        prior[name] += t.net
                        prior_trades[name] += t.closed
        traded = [name for name in prior if prior_trades[name] > 0]
        if not traded:
            continue
        pick = max(traded, key=lambda k: (prior[k], k))
        tally = Tally()
        for d in domains:
            if d.day == day.isoformat():
                tally.merge(d.arms[pick])
        walk_forward.append({"day": day.isoformat(), "arm": pick, "prior_net": prior[pick],
                             "net": tally.net, "trades": tally.closed})

    best_name = max(arm_stats, key=lambda k: (arm_stats[k]["net"], k)) if arm_stats else ref_arm

    def gate_for(name: str) -> dict:
        cs, ds = [], []
        for d in domains:
            t = d.arms[name]
            if t.closed:
                cs.append({"net": t.net})
        for day in days:
            net = sum(d.arms[name].net for d in domains if d.day == day.isoformat())
            if any(d.arms[name].closed for d in domains if d.day == day.isoformat()):
                ds.append({"net": net})
        return gate(arm_stats[name], cs, ds)

    notes = []
    fx_status = []
    for clock in DAY_NAMES:
        for symbol, rates in sorted(fx[clock].items()):
            fx_status.append({"clock": clock, "symbol": symbol, "rows": rates.seen,
                              "kept": len(rates.t), "out_of_order": rates.out_of_order, "usable": rates.ok})
            if rates.out_of_order or not rates.ok:
                notes.append(f"FX reference {symbol} {clock}: {rates.out_of_order:,} of {rates.seen:,} rows had a clock "
                             "that ran backwards (kept, sorted by clock)"
                             + ("" if rates.ok else "; the clock is ambiguous, the series is not used"))
    zero_atr = sum(d.counts.get("zero_atr_entry", 0) for d in domains)
    cands = sum(d.candidates for d in domains)
    if zero_atr:
        notes.append(f"{zero_atr:,} of {cands:,} candidate entries ({100.0 * zero_atr / max(cands, 1):.1f}%) had "
                     "ATR14(M1) = 0 (flat market): their lot sits at the minimum and their stop is the spread floor")
    legacy_domains = sum(d.clock == "LEGACY_CHART" for d in domains)
    if legacy_domains:
        notes.append(f"{legacy_domains} LEGACY_CHART domain(s) have no verified UTC clock; their candles use the "
                     "broker chart clock and their 'day' is the file date. They are never mixed into a VERIFIED domain.")
    zero = sum(d.zero_spread for d in domains)
    ticks_all = sum(d.ticks for d in domains)
    if ticks_all and zero / ticks_all > 0.01:
        notes.append(f"{zero:,} of {ticks_all:,} quotes ({100.0 * zero / ticks_all:.1f}%) had a zero spread; "
                     "their fills are not costed by the tape.")
    for d in domains + skipped:
        if d.skipped_no_fx:
            notes.append(f"{d.day} {d.symbol} {d.clock}: {d.skipped_no_fx} candidate entries skipped for a missing "
                         "as-of USDJPY/EURJPY quote.")
    if skipped:
        why = Counter(d.status for d in skipped)
        notes.append("domains without a usable result: " + ", ".join(f"{k}={v}" for k, v in sorted(why.items())))
    if cfg.lot_mode == "atr":
        notes.append(f"lot rule: ${cfg.atr_usd:.2f} per ATR14(M1), clamped to the broker step/minimum; the stop risk "
                     f"is about {cfg.stop_atr * cfg.atr_usd:.2f} USD unless the minimum lot or the spread floor binds.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_path = Path(args.out) if args.out else Path(tempfile.gettempdir()) / f"m1-wave-rider-{stamp}.json"
    ctx = {
        "cfg": cfg, "ref_arm": ref_arm, "domains": domains, "days": [d.isoformat() for d in days],
        "logs_dir": str(logs_dir), "rev": os.environ.get("RESEARCH_REV") or code_revision(),
        "files_found": len(files), "files_read": len(files), "skipped": skipped,
        "total_bytes": total_bytes, "fingerprint": fingerprint.hexdigest()[:12],
        "min_lot": min(specs[s].volume_min for s in symbols),
        "by_symbol": by_symbol, "by_day": by_day, "arm_rows": arm_rows, "arm_stats": arm_stats,
        "wave": wave.summary(), "stability": stability,
        "walk_forward": walk_forward, "gate_ref": gate_for(ref_arm), "gate_best": gate_for(best_name),
        "best_arm": best_name, "arm_count": len(arms), "notes": notes, "report_path": str(report_path),
        "ref_tally": ref_merged.summary(), "demo": args.demo,
    }
    print_report(ctx, sys.stdout)

    report = {
        "schema": SCHEMA,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "revision": ctx["rev"],
        "config": {k: getattr(cfg, k) for k in cfg.__dataclass_fields__},
        "reference_arm": ref_arm, "best_pooled_arm": best_name,
        "days": ctx["days"], "logs_dir": ctx["logs_dir"],
        "inputs": [{"file": name, "bytes": m.get("bytes", 0), "sha256": m.get("sha256", ""),
                    "partial_tail": m.get("partial_tail", 0), "malformed": m.get("malformed", 0)}
                   for name, m in sorted(file_meta.items())],
        "input_fingerprint": fingerprint.hexdigest(),
        "domains": [d.summary() for d in domains],
        "skipped_domains": [d.summary() for d in skipped],
        "by_symbol": by_symbol, "by_day": by_day,
        "arms_pooled": arm_stats,
        "wave": wave.summary(), "stability": stability, "walk_forward": walk_forward,
        "gate_reference": ctx["gate_ref"], "gate_best_arm": ctx["gate_best"],
        "fx_reference": fx_status,
        "notes": notes,
    }
    fd = os.open(str(report_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True, default=float)
        handle.write("\n")
    if demo_dir is not None:
        log(f"demo tapes left in {demo_dir}")
    return 0 if domains else 2


if __name__ == "__main__":
    raise SystemExit(main())
