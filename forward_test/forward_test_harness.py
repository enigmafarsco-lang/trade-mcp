#!/usr/bin/env python3
"""Pre-Registered Forward Test Harness (PREREGISTRATION v1.0).

Modes:
  --mode shadow : historical replay on local M1 + candidate entries (machinery check only)
  --mode paper  : live DEMO feed; requires two separate demo accounts and a feed
                  adapter. Refuses to run without a real feed (no live connection).

Refuses to run if frozen config hash != preregistration.hash.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import amir_stop_loss_auditor as audit  # noqa: E402
import frozen_config as fc  # noqa: E402

PIP, USD_PIP_LOT, COST_USD_PER_LOT = fc.PIP, fc.USD_PIP_LOT, fc.COST_USD_PER_LOT
HALF_SPREAD = fc.HALF_SPREAD
FROZEN, HASH = fc.FROZEN, fc.HASH
PREREG_HASH_FILE = Path(__file__).resolve().parent / "preregistration.hash"
DATA_DIR = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------- #
# Data structures (causal M1 tick equivalent)
# --------------------------------------------------------------------------- #

@dataclass
class Tick:
    time: datetime        # bar close time (UTC); all data <= time
    time_s: int
    bid: float
    ask: float
    h1_trend: str         # CLOSED H1 bars only (bar_close <= time)


@dataclass
class Leg:
    ticket: int
    order_type: str
    volume: float
    open_price: float
    open_time: datetime
    native_pnl: float = 0.0  # recorded broker P&L (net of commission/swap)


@dataclass
class Basket:
    bid: int
    direction: str
    arm: str
    delta_pips: float
    legs: list[Leg] = field(default_factory=list)
    cand_idxs: list[int] = field(default_factory=list)
    open_s: int = 0
    close_s: int = 0
    worst_float: float = 0.0

    def vwap(self) -> float:
        v = sum(leg.volume for leg in self.legs)
        return sum(leg.open_price * leg.volume for leg in self.legs) / v if v else 0.0

    def total_volume(self) -> float:
        return sum(leg.volume for leg in self.legs)

    def target(self) -> float:
        d = self.delta_pips * PIP
        return self.vwap() + d if self.direction == "BUY" else self.vwap() - d

    def leg_pnl(self, leg: Leg, exit_px: float) -> float:
        sign = 1.0 if self.direction == "BUY" else -1.0
        return (
            sign * (exit_px - leg.open_price) / PIP * USD_PIP_LOT * leg.volume
            - COST_USD_PER_LOT * leg.volume
        )

    def floating_usd(self, bid: float, ask: float) -> float:
        px = bid if self.direction == "BUY" else ask
        return sum(self.leg_pnl(leg, px) for leg in self.legs)


# --------------------------------------------------------------------------- #
# Causal data feed from local history (shadow mode)
# --------------------------------------------------------------------------- #

def h1_trend_at_closed_bars(m1_ts: np.ndarray, m1_cl: np.ndarray) -> tuple[np.ndarray, list[float]]:
    """H1 EMA20 / SMA20 trend from CLOSED H1 bars only; threshold ±1.0 USD.

    Mirrors the frozen §1 ValidatedF1Gate.h1_trend exactly:
      k = 2/21, ema seeded at first close, slope = ema - mean(last 20),
      BULL if slope > 1.0, BEAR if slope < -1.0, else FLAT.
    """
    # Aggregate M1 -> H1 by calendar hour buckets (causal: bar closes at ts+3600).
    hour = (m1_ts // 3600) * 3600
    bounds = np.flatnonzero(np.diff(hour) != 0) + 1
    ends = np.concatenate((bounds, [len(hour)]))
    h1_end = np.array([int(m1_ts[e - 1]) + 60 for e in ends], dtype=np.int64)
    h1_close = np.array([float(m1_cl[e - 1]) for e in ends], dtype=float)
    ema = np.empty(len(h1_close), dtype=float)
    prev = h1_close[0]
    k = 2.0 / (FROZEN["entry"]["h1_ema"] + 1)
    for i, c in enumerate(h1_close):
        prev = c * k + prev * (1.0 - k)
        ema[i] = prev
    sma20 = pd.Series(h1_close).rolling(20, min_periods=20).mean().to_numpy()
    diff = ema - sma20
    return h1_end, diff


def load_shadow_feed(data_dir: Path, dataset: str) -> dict[str, Any]:
    """Load causal M1 ticks + GS/Amir candidate entries for shadow replay."""
    amir, _ = audit.load_real_data(data_dir)
    m1 = audit.load_m1_charts(data_dir).sort_values("minute_ts").reset_index(drop=True)
    m1_ts = m1["time"].to_numpy(dtype=np.int64)
    m1_cl = m1["close"].to_numpy(dtype=float)
    h1_end, h1_diff = h1_trend_at_closed_bars(m1_ts, m1_cl)

    if dataset == "amir":
        cands = pd.DataFrame({
            "entry_s": audit.to_epoch_s(amir["open_time"]).astype(np.int64),
            "close_s": audit.to_epoch_s(amir["close_time"]).astype(np.int64),
            "type": amir["type"].str.upper().to_numpy(),
            "volume": amir["lot"].to_numpy(dtype=float),
            "open_price": amir["open_price"].to_numpy(dtype=float),
            "native_pnl": (amir["pnl"].to_numpy(dtype=float)
                           - COST_USD_PER_LOT * amir["lot"].to_numpy(dtype=float)),
        })
    elif dataset == "gs":
        files = sorted((data_dir / "history").glob("2026-*/optimized_trades.csv"))
        gs = pd.concat([pd.read_csv(p) for p in files], ignore_index=True)
        cands = pd.DataFrame({
            "entry_s": np.round(gs["entry_ts"].to_numpy(dtype=float)).astype(np.int64),
            "close_s": np.round(gs["exit_ts"].to_numpy(dtype=float)).astype(np.int64),
            "type": gs["side"].str.upper().to_numpy(),
            "volume": gs["lot"].to_numpy(dtype=float),
            "open_price": gs["entry"].to_numpy(dtype=float),
            "native_pnl": gs["net_usd"].to_numpy(dtype=float),
        })
    else:
        raise ValueError(f"unknown dataset {dataset}")

    cands = cands.sort_values(["entry_s", "close_s"]).reset_index(drop=True)
    return {"m1_ts": m1_ts, "m1_cl": m1_cl, "h1_end": h1_end, "h1_diff": h1_diff,
            "candidates": cands}


# --------------------------------------------------------------------------- #
# §1 Entry gate (frozen)
# --------------------------------------------------------------------------- #

class ValidatedF1Gate:
    def h1_trend(self, h1c: list[float]) -> str:
        if len(h1c) < 21:
            return "FLAT"
        k = 2.0 / (FROZEN["entry"]["h1_ema"] + 1)
        ema = h1c[0]
        for c in h1c[1:]:
            ema = c * k + ema * (1.0 - k)
        slope = ema - sum(h1c[-20:]) / 20
        return "BULL" if slope > 1.0 else "BEAR" if slope < -1.0 else "FLAT"

    def admit(self, cand_type: str, book: list[Leg], h1_trend: str) -> bool:
        counter = (cand_type == "SELL" and h1_trend == "BULL") or (
            cand_type == "BUY" and h1_trend == "BEAR"
        )
        if not counter:
            return False  # §1 H1-aligned: always reject
        if not book:
            return True   # §1 cold-start leg: admit iff counter-H1 AND flat
        n_same = sum(1 for leg in book if leg.order_type == cand_type)
        return n_same >= 1  # §1 add-on leg


# --------------------------------------------------------------------------- #
# §2 Exit arms (frozen)
# --------------------------------------------------------------------------- #

class ArmA:
    def __init__(self) -> None:
        self.rng = random.Random(FROZEN["arm_A"]["seed"])

    def sample_delta(self) -> float:
        u = self.rng.random()
        knots_u, knots_d = FROZEN["arm_A"]["knots_u"], FROZEN["arm_A"]["knots_d"]
        for i in range(len(knots_u) - 1):
            if knots_u[i] <= u <= knots_u[i + 1]:
                f = (u - knots_u[i]) / (knots_u[i + 1] - knots_u[i])
                return knots_d[i] + f * (knots_d[i + 1] - knots_d[i])
        return knots_d[-1]


# --------------------------------------------------------------------------- #
# §3 Governance (test-level, not alpha)
# --------------------------------------------------------------------------- #

class Gov(Enum):
    CONTINUE = 1
    HALT_NEW = 2
    FLATTEN_FAIL = 3


class Governance:
    def __init__(self, mc_envelope: dict[str, Any] | None = None) -> None:
        self.flags: list[str] = []
        self._flag_kinds: set[str] = set()

    def flag(self, msg: str) -> None:
        kind = msg.split()[0]
        if kind not in self._flag_kinds:
            self._flag_kinds.add(kind)
            self.flags.append(msg)

    def check(self, book: list[Leg], open_baskets: list[Basket], t: Tick,
              closed_baskets: int, gross_p: float, gross_l: float,
              last_tick_t: datetime, float_dd: float,
              mc_envelope: dict[str, Any] | None = None) -> tuple[Gov, str]:
        if float_dd <= FROZEN["gov"]["dd_kill"]:
            return Gov.FLATTEN_FAIL, f"DD_KILL {float_dd:.0f}"
        if float_dd <= FROZEN["gov"]["dd_alert"]:
            self.flag(f"DD_ALERT {float_dd:.0f} @ {t.time}")
        if mc_envelope is not None:
            limit = mc_envelope.get("float_dd_q975")
            if limit is not None and float_dd < float(limit):
                self.flag(f"MC_ENVELOPE_WARNING {float_dd:.0f} @ {t.time}")
        if len(book) >= FROZEN["gov"]["legs_block"]:
            return Gov.HALT_NEW, "LEGS_BLOCK"
        if len(book) >= FROZEN["gov"]["legs_alert"]:
            self.flag(f"LEGS_ALERT {len(book)} @ {t.time}")
        if closed_baskets >= FROZEN["gov"]["kill_min_baskets"] and gross_l > 0:
            pf = gross_p / gross_l
            if pf < FROZEN["gov"]["kill_pf"]:
                return Gov.FLATTEN_FAIL, f"PF_KILL {pf:.2f}"
        if (t.time - last_tick_t).total_seconds() > FROZEN["gov"]["feed_gap_sec"] and book:
            self.flag(f"FEED_GAP @ {t.time}")
        return Gov.CONTINUE, ""


# --------------------------------------------------------------------------- #
# Metrics + crash-recoverable journal
# --------------------------------------------------------------------------- #

class Ledger:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.closed_pnl = 0.0
        self.gross_p_baskets = 0.0
        self.gross_l_baskets = 0.0
        self.gross_p_legs = 0.0
        self.gross_l_legs = 0.0
        self.n_baskets = 0
        self.n_legs = 0
        self.peak = 0.0
        self.maxdd = 0.0
        self.closed_pnls: list[float] = []
        self.basket_records: list[dict[str, Any]] = []
        self.equity_curve: list[float] = []
        self.events: list[dict[str, Any]] = []
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    ev = json.loads(line)
                    self.events.append(ev)
                    if ev.get("t") == "basket_close":
                        self._apply_basket_close(float(ev["pnl"]),
                                                 ev.get("leg_pnls") or [ev["pnl"]],
                                                 eq=ev.get("eq"), record=False)

    def _apply_basket_close(self, pnl: float, leg_pnls: list[float], *,
                            eq: float | None = None, time_s: int | None = None,
                            record: bool = True) -> None:
        self.closed_pnl += pnl
        self.gross_p_baskets += max(pnl, 0.0)
        self.gross_l_baskets += max(-pnl, 0.0)
        for lp in leg_pnls:
            self.gross_p_legs += max(lp, 0.0)
            self.gross_l_legs += max(-lp, 0.0)
            self.n_legs += 1
        self.n_baskets += 1
        self.peak = max(self.peak, self.closed_pnl)
        self.maxdd = max(self.maxdd, self.peak - self.closed_pnl)
        self.closed_pnls.append(round(pnl, 2))
        self.equity_curve.append(round(float(eq) if eq is not None else self.closed_pnl, 2))
        if record:
            ev = {"t": "basket_close", "pnl": round(pnl, 2),
                  "leg_pnls": [round(x, 2) for x in leg_pnls],
                  "eq": round(self.closed_pnl, 2)}
            if time_s is not None:
                ev["time_s"] = time_s
            self.append(ev)

    def append(self, ev: dict[str, Any]) -> None:
        self.events.append(ev)
        if self.path:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, default=str) + "\n")

    def pf(self) -> float:
        return self.gross_p_baskets / self.gross_l_baskets if self.gross_l_baskets > 0 else 99.0

    def pf_legs(self) -> float:
        return self.gross_p_legs / self.gross_l_legs if self.gross_l_legs > 0 else 99.0

    def curve_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.equity_curve).encode()).hexdigest()


# --------------------------------------------------------------------------- #
# Main replay loop
# --------------------------------------------------------------------------- #

def close_out_basket(b: Basket, journal: Ledger, pnl: float,
                     leg_pnls: list[float], now_s: int, why: str) -> None:
    journal._apply_basket_close(pnl, leg_pnls, time_s=now_s)
    journal.basket_records.append({
        "pnl": pnl, "worst_float": b.worst_float,
        "n_legs": len(b.legs), "cand_idxs": list(b.cand_idxs),
        "leg_pnls": [round(x, 2) for x in leg_pnls],
        "open_s": b.open_s, "close_s": now_s, "why": why,
    })


def run(feed: dict[str, Any], arm: str, gate_mode: str = "f1",
        outdir: Path | None = None, *, kill_after_baskets: int | None = None,
        mc_envelope: dict[str, Any] | None = None,
        perturb_from_s: int | None = None,
        resume: bool = False,
        governance_enabled: bool = True,
        return_ledger: bool = False) -> Any:
    """Run one arm on a causal feed.

    gate_mode: 'f1' (frozen §1) or 'none' (SHADOW DIAGNOSTIC ONLY — reproduces
    published unfiltered Arm B assertions, never used in forward test).
    kill_after_baskets: SHADOW DIAGNOSTIC ONLY — simulates mid-test kill for
    crash-recovery assertion.
    perturb_from_s: SHADOW DIAGNOSTIC ONLY — adds +100 USD to M1 closes from
    this timestamp onward (no-future-leak assertion).
    """
    fc.verify_lock(PREREG_HASH_FILE)
    if arm not in ("A", "B"):
        raise ValueError("arm must be A or B")
    journal_path = (outdir / f"journal_{arm}.jsonl") if outdir else None
    if journal_path and not resume and journal_path.exists():
        journal_path.unlink()  # fresh run: never mix with a previous journal
    journal = Ledger(journal_path) if journal_path else Ledger()
    if resume and outdir is None:
        raise ValueError("resume requires outdir")
    gate = ValidatedF1Gate()
    gov = Governance()
    sampler = ArmA() if arm == "A" else None
    book: list[Leg] = []
    open_baskets: list[Basket] = []
    cands = feed["candidates"]
    entry_s = cands["entry_s"].to_numpy(dtype=np.int64)
    close_s = cands["close_s"].to_numpy(dtype=np.int64)
    order = np.argsort(entry_s, kind="stable")
    cand_native = cands["native_pnl"].to_numpy(dtype=float)
    close_events: dict[int, list[int]] = {}
    for k in range(len(cands)):
        b = int(np.searchsorted(feed["m1_ts"], int(close_s[k]), side="right") - 1)
        close_events.setdefault(b, []).append(k)
    ts = feed["m1_ts"]
    # Precompute causal H1 trend per M1 bar (closed H1 bars only)
    h1_end, h1_diff = feed["h1_end"], feed["h1_diff"]
    h1_trend = np.full(len(ts), "FLAT", dtype=object)
    for i in range(len(ts)):
        j = int(np.searchsorted(h1_end, int(ts[i]) + 60, side="right")) - 1
        if j >= 20:
            h1_trend[i] = "BULL" if h1_diff[j] > 1.0 else "BEAR" if h1_diff[j] < -1.0 else "FLAT"
    feed["h1_trend"] = h1_trend
    ticket_to_cand: dict[int, int] = {}
    i_start = int(np.searchsorted(ts, int(entry_s.min()), side="left"))
    i_end = int(np.searchsorted(ts, int(close_s.max()), side="right"))
    ticket_seq, basket_seq, next_ord = 0, 0, 0
    last_t: datetime | None = None
    verdict = "RUNNING"
    peak_float_eq = 0.0
    max_float_dd = 0.0
    worst_float_open = 0.0
    max_concurrent = 0
    start_events = len(journal.events)

    for bar_i in range(i_start, i_end):
        now_s = int(ts[bar_i])
        px = float(feed["m1_cl"][bar_i])
        if perturb_from_s is not None and now_s >= perturb_from_s:
            px += 100.0
        bid, ask = px - HALF_SPREAD, px + HALF_SPREAD
        t = Tick(datetime.fromtimestamp(now_s, tz=timezone.utc), now_s,
                 bid, ask, feed["h1_trend"][bar_i])

        for b in open_baskets:
            b.worst_float = min(b.worst_float, b.floating_usd(bid, ask))
        float_open = sum(b.floating_usd(bid, ask) for b in open_baskets)
        float_eq = journal.closed_pnl + float_open
        peak_float_eq = max(peak_float_eq, float_eq)
        max_float_dd = min(max_float_dd, float_eq - peak_float_eq)
        worst_float_open = min(worst_float_open, float_open)
        max_concurrent = max(max_concurrent, len(book))

        if last_t is not None:
            state, why = (gov.check(book, open_baskets, t, journal.n_baskets,
                                    journal.gross_p_baskets, journal.gross_l_baskets, last_t,
                                    float_eq - peak_float_eq, mc_envelope)
                          if governance_enabled else (Gov.CONTINUE, ""))
            if state == Gov.FLATTEN_FAIL:
                for b in open_baskets:
                    exit_px = bid if b.direction == "BUY" else ask
                    leg_pnls = [b.leg_pnl(leg, exit_px) for leg in b.legs]
                    all_leg_pnls = getattr(b, "natural_leg_pnls", []) + leg_pnls
                    pnl = float(sum(all_leg_pnls))
                    close_out_basket(b, journal, pnl, all_leg_pnls, now_s, "KILL_FLATTEN")
                verdict = f"FAILED_KILL ({why})"
                journal.append({"t": "kill", "why": why, "time_s": now_s})
                break
        else:
            state, why = Gov.CONTINUE, ""
        last_t = t.time

        # §1 entries (candidates known at or before this bar close)
        while next_ord < len(cands) and entry_s[order[next_ord]] <= now_s + 60:
            k = int(order[next_ord])
            cand = cands.iloc[k]
            admitted = gate_mode == "none" or gate.admit(
                str(cand["type"]), book, t.h1_trend
            )
            if admitted and state != Gov.HALT_NEW and (
                kill_after_baskets is None or journal.n_baskets < kill_after_baskets
            ):
                ticket_seq += 1
                ticket_to_cand[ticket_seq] = k
                leg = Leg(ticket_seq, str(cand["type"]), float(cand["volume"]),
                          float(cand["open_price"]), t.time, float(cand["native_pnl"]))
                book.append(leg)
                same = [b for b in open_baskets if b.direction == leg.order_type]
                if not same:
                    basket_seq += 1
                    delta = sampler.sample_delta() if sampler else FROZEN["arm_B"]["delta_pips"]
                    open_baskets.append(Basket(basket_seq, leg.order_type, arm, delta,
                                               [leg], [k], now_s, 0, 0.0))
                else:
                    same[0].legs.append(leg)
                    same[0].cand_idxs.append(k)
                journal.append({"t": "open", "leg": leg.ticket, "time_s": now_s})
            next_ord += 1

        # §2 limit close-all at VWAP +/- delta (no exits Stop/Trailing/Time/DD-cap)
        for b in list(open_baskets):
            hit = (bid >= b.target()) if b.direction == "BUY" else (ask <= b.target())
            if hit:
                # Synthetic M1 price, 2-pip cost; native broker P&L for controls.
                exit_px = bid if b.direction == "BUY" else ask
                leg_pnls = [b.leg_pnl(leg, exit_px) for leg in b.legs]
                all_leg_pnls = getattr(b, "natural_leg_pnls", []) + leg_pnls
                pnl = float(sum(all_leg_pnls))
                close_out_basket(b, journal, pnl, all_leg_pnls, now_s, "LIMIT_ARM")
                for leg in b.legs:
                    book.remove(leg)
                open_baskets.remove(b)
                journal.append({"t": "exit", "basket": b.bid, "why": "LIMIT_ARM",
                                "time_s": now_s, "pnl": round(pnl, 2)})

        # Natural broker close of remaining open legs
        for k in close_events.get(bar_i, []):
            for b in list(open_baskets):
                survivors = []
                b.closed_natural_pnl = getattr(b, "closed_natural_pnl", 0.0)
                b.natural_leg_pnls = getattr(b, "natural_leg_pnls", [])
                for leg in b.legs:
                    if ticket_to_cand.get(leg.ticket) == k:
                        pnl = float(cand_native[k]) - COST_USD_PER_LOT * leg.volume
                        b.closed_natural_pnl += pnl
                        b.natural_leg_pnls.append(pnl)
                        book.remove(leg)
                        journal.append({"t": "exit", "basket": b.bid,
                                        "why": "Natural_Exit", "time_s": now_s,
                                        "pnl": round(pnl, 2)})
                    else:
                        survivors.append(leg)
                if survivors:
                    b.legs = survivors
                else:
                    close_out_basket(b, journal, b.closed_natural_pnl,
                                     b.natural_leg_pnls, now_s, "Natural_Exit")
                    open_baskets.remove(b)

        if kill_after_baskets is not None and journal.n_baskets >= kill_after_baskets:
            verdict = "DIAGNOSTIC_KILL_MIDWAY"
            journal.append({"t": "diagnostic_kill", "time_s": now_s})
            break

    # Survivors close at their recorded natural exit price
    for b in list(open_baskets):
        b.closed_natural_pnl = getattr(b, "closed_natural_pnl", 0.0)
        b.natural_leg_pnls = getattr(b, "natural_leg_pnls", [])
        for leg in b.legs:
            pnl = float(cand_native[ticket_to_cand[leg.ticket]]) - COST_USD_PER_LOT * leg.volume
            b.closed_natural_pnl += pnl
            b.natural_leg_pnls.append(pnl)
            journal.append({"t": "exit", "basket": b.bid, "why": "Natural_Exit",
                            "time_s": now_s, "pnl": round(pnl, 2)})
        close_out_basket(b, journal, b.closed_natural_pnl,
                         b.natural_leg_pnls, now_s, "Natural_Exit")
        open_baskets.remove(b)
    book.clear()

    rep = {
        "arm": arm, "gate": gate_mode, "verdict": verdict,
        "net": round(journal.closed_pnl, 2), "pf": round(journal.pf(), 2),
        "pf_legs": round(journal.pf_legs(), 2),
        "n_closed_legs": journal.n_legs,
        "wr_pct": round(100.0 * float(np.mean(np.array(journal.closed_pnls) > 0))
                        if journal.closed_pnls else 0.0, 1),
        "expectancy_usd": round(float(np.mean(journal.closed_pnls))
                                if journal.closed_pnls else 0.0, 2),
        "baskets": journal.n_baskets,
        "maxdd_closed": round(journal.maxdd, 2),
        "worst_trade_usd": round(min(journal.closed_pnls), 2) if journal.closed_pnls else 0.0,
        "worst_floating_open_pnl_usd": round(worst_float_open, 2),
        "max_floating_dd_usd": round(max_float_dd, 2),
        "max_concurrent_legs": max_concurrent,
        "curve_hash": journal.curve_hash(),
        "n_events_this_run": len(journal.events) - start_events,
        "flags": gov.flags,
        "config_hash": HASH,
    }
    if outdir:
        (outdir / f"final_{arm}.json").write_text(
            json.dumps(rep, indent=2, default=str), encoding="utf-8"
        )
    return (rep, journal) if return_ledger else rep


def paper_entrypoint(*_args: Any, **_kwargs: Any) -> None:
    """Paper mode requires a connected live DEMO feed + two separate accounts."""
    sys.exit(
        "[ABORT] --mode paper requires a live DEMO feed adapter and TWO SEPARATE "
        "DEMO ACCOUNTS (DEMO_1 for Arm A, DEMO_2 for Arm B, equal initial balance). "
        "No broker/connector is connected in this workspace; live and paper "
        "trading are NOT started."
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-Registered Forward Test Harness")
    ap.add_argument("--mode", choices=("shadow", "paper"), required=True)
    ap.add_argument("--arm", choices=("A", "B"), required=True)
    ap.add_argument("--dataset", choices=("gs", "amir"), default="gs")
    ap.add_argument("--gate", choices=("f1", "none"), default="f1",
                    help="'none' is SHADOW DIAGNOSTIC ONLY")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--out-dir", type=Path,
                    default=Path(__file__).resolve().parent / "runs")
    ap.add_argument("--kill-after-baskets", type=int, default=None)
    ap.add_argument("--perturb-from-s", type=int, default=None)
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--disable-gov", action="store_true",
                    help="SHADOW DIAGNOSTIC ONLY — reproduces published ungoverned backtests")
    args = ap.parse_args(argv)

    stored = fc.verify_lock(PREREG_HASH_FILE)
    print(f"[LOCK] preregistration hash = {stored}")
    if args.mode == "paper":
        paper_entrypoint()
    if args.gate == "none":
        print("[SHADOW DIAGNOSTIC] gate=none: NOT a pre-registered forward arm")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    feed = load_shadow_feed(args.data_dir, args.dataset)
    rep = run(feed, args.arm, gate_mode=args.gate, outdir=args.out_dir,
              kill_after_baskets=args.kill_after_baskets,
              perturb_from_s=args.perturb_from_s, resume=args.resume,
              governance_enabled=not args.disable_gov)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
