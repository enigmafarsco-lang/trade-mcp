#!/usr/bin/env python3
"""Pre-Registered Forward Test Harness v2.0 (three frozen fixes over v1.0).

  1. Shadow tolerance: 2% -> 3%
  2. Kill-PF: 1.30 -> 1.00 (breakeven, leg-level)
  3. Governance PF = leg-level (§5 metric), float DD envelope = q99 x 1.5

Reuses v1's causal M1 feed, exact native-broker P&L accounting and crash-
recoverable journal; refuses to run if FROZEN_V2 hash != preregistration_v2.hash.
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forward_test_harness as h1  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402

PIP, USD_PIP_LOT = fc2.PIP, fc2.USD_PIP_LOT
COST_USD_PER_LOT = fc2.COST_USD_PER_LOT
HALF_SPREAD = fc2.HALF_SPREAD
FROZEN_V2, HASH_V2 = fc2.FROZEN_V2, fc2.HASH_V2
PREREG_HASH_FILE = fc2.PREREG_HASH_FILE
HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent
EXPECTED_HASH_V2 = "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"
EXPECTED_ENVELOPE_HASH = "ee44fc75addb14ac40c25f636d0d0f80cc2c6206eac7b0e908c3ebbd9cc185a2"
EXPECTED_GS_DATA_HASH = "786746a0503de5be90adf445ddcbfd75d1369ace113ac3ae4fbc750e0784ff2c"
ENVELOPE_HASH_FILE = HERE / "envelope_v2.sha256"
GS_DATA_HASH_FILE = HERE / "gs_data_v2.sha256"


def _envelope_hash_ok() -> tuple[bool, str]:
    stored = ENVELOPE_HASH_FILE.read_text(encoding="utf-8").strip() if ENVELOPE_HASH_FILE.exists() else ""
    return (stored == EXPECTED_ENVELOPE_HASH, stored or "MISSING")


def _gs_data_hash() -> str:
    files = sorted((DATA_DIR / "history").glob("2026-*/optimized_trades.csv"))
    dig = hashlib.sha256()
    for p in files:
        dig.update(str(p.relative_to(DATA_DIR)).encode())
        dig.update(hashlib.sha256(p.read_bytes()).digest())
    return dig.hexdigest()


def paper_readiness_check(*, arm: str, account: str | None = None,
                          balance: float | None = None,
                          spread_pips: float | None = None,
                          hedging_allowed: bool = False, ntp_synced: bool = False,
                          journal_dir: Path | None = None,
                          backup_dir: Path | None = None) -> list[str]:
    """7-item PAPER READINESS CHECKLIST; any FAIL => paper_entrypoint() aborts."""
    lock_stored = (PREREG_HASH_FILE.read_text(encoding="utf-8").strip()
                   if PREREG_HASH_FILE.exists() else "MISSING")
    lock_ok = lock_stored == EXPECTED_HASH_V2 == HASH_V2
    env_ok, env_stored = _envelope_hash_ok()
    print(f"[{'LOCK OK' if lock_ok else 'LOCK FAIL'}] {lock_stored}")
    print(f"[{'ENVELOPE OK' if env_ok else 'ENVELOPE FAIL'}] {env_stored}")
    expected_account = "DEMO_1" if arm == "A" else "DEMO_2"
    gs_ok = GS_DATA_HASH_FILE.exists() and (
        GS_DATA_HASH_FILE.read_text(encoding="utf-8").strip() == EXPECTED_GS_DATA_HASH == _gs_data_hash())
    journal_ok = bool(journal_dir and backup_dir and journal_dir.is_dir() and backup_dir.is_dir())
    checks = [
        ("1. two separate DEMO accounts, same broker",
         account == expected_account,
         f"expected --account {expected_account} for Arm {arm}, got {account}"),
        ("2. initial balance >= $30K (recommend $50K)",
         balance is not None and balance >= 30000.0,
         f"balance={balance}; worst historical float=-$8,827"),
        ("3. hedging allowed + XAUUSD spread <= 2.0 pips",
         hedging_allowed and spread_pips is not None and spread_pips <= 2.0,
         f"hedging_allowed={hedging_allowed}, spread_pips={spread_pips}"),
        ("4. FROZEN_V2 lock verified at startup", lock_ok, lock_stored),
        ("5. envelope_v2 hash verified at startup", env_ok, env_stored),
        ("6. GS_phase10 data frozen", gs_ok, EXPECTED_GS_DATA_HASH),
        ("7. journaling + daily backup + NTP sync",
         journal_ok and ntp_synced,
         f"journal_dir={journal_dir}, backup_dir={backup_dir}, ntp_synced={ntp_synced}"),
    ]
    failures: list[str] = []
    for label, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {label} — {detail}")
        if not ok:
            failures.append(f"{label}: {detail}")
    return failures


@dataclass
class Tick:
    time: datetime
    bid: float
    ask: float
    m5_closes: list[float] = field(default_factory=list)
    h1_closes: list[float] = field(default_factory=list)
    h1_trend: str = "FLAT"


@dataclass
class Leg:
    ticket: int
    order_type: str
    volume: float
    open_price: float
    open_time: datetime
    current_price: float = 0.0


@dataclass
class Basket:
    bid: int
    direction: str
    arm: str
    delta_pips: float
    legs: list[Leg] = field(default_factory=list)
    cand_idxs: list[int] = field(default_factory=list)
    open_s: int = 0
    worst_float: float = 0.0
    natural_leg_pnls: list[float] = field(default_factory=list)
    natural_pnl_sum: float = 0.0

    def vwap(self) -> float:
        v = sum(leg.volume for leg in self.legs)
        return sum(leg.open_price * leg.volume for leg in self.legs) / v if v else 0.0

    def floating_pnl_usd(self, t: Tick) -> float:
        """Literal v2.0 formula (gross MtM, no cost deducted)."""
        px = t.bid if self.direction == "BUY" else t.ask
        sign = 1.0 if self.direction == "BUY" else -1.0
        total_vol = sum(leg.volume for leg in self.legs)
        return sign * (px - self.vwap()) / PIP * USD_PIP_LOT * total_vol

    def floating_pnl_net(self, bid: float, ask: float) -> float:
        """MtM net of 2-pip cost (comparable to v1 risk metrics)."""
        px = bid if self.direction == "BUY" else ask
        return sum(self.leg_pnl(leg, px) for leg in self.legs)

    def leg_pnl(self, leg: Leg, exit_px: float) -> float:
        sign = 1.0 if self.direction == "BUY" else -1.0
        return (
            sign * (exit_px - leg.open_price) / PIP * USD_PIP_LOT * leg.volume
            - COST_USD_PER_LOT * leg.volume
        )

    def target_price(self) -> float:
        d = self.delta_pips * PIP
        return self.vwap() + d if self.direction == "BUY" else self.vwap() - d


class ValidatedF1GateV2:
    """Frozen §1 v2.0: counter-H1 if flat; add-on counter-H1 & n_same>=1."""

    def h1_trend(self, h1_closes: list[float]) -> str:
        if len(h1_closes) < 21:
            return "FLAT"
        k = 2.0 / (fc2.FROZEN_V2["entry"]["h1_ema"] + 1)
        ema = h1_closes[0]
        for c in h1_closes[1:]:
            ema = c * k + ema * (1.0 - k)
        slope = ema - sum(h1_closes[-20:]) / 20
        return "BULL" if slope > 1.0 else "BEAR" if slope < -1.0 else "FLAT"

    def admit(self, candidate_type: str, open_legs: list[Leg],
              h1_trend: str) -> bool:
        aligned = ((candidate_type == "BUY" and h1_trend == "BULL")
                   or (candidate_type == "SELL" and h1_trend == "BEAR"))
        if aligned:
            return False
        counter = ((candidate_type == "SELL" and h1_trend == "BULL")
                   or (candidate_type == "BUY" and h1_trend == "BEAR"))
        if not counter:
            return False
        if not open_legs:
            return True
        return sum(1 for leg in open_legs if leg.order_type == candidate_type) >= 1


class ArmASampler:
    def __init__(self) -> None:
        self.rng = random.Random(FROZEN_V2["arm_A"]["seed"])

    def sample_delta(self) -> float:
        u = self.rng.random()
        U, D = FROZEN_V2["arm_A"]["knots_u"], FROZEN_V2["arm_A"]["knots_d"]
        for i in range(len(U) - 1):
            if U[i] <= u <= U[i + 1]:
                f = (u - U[i]) / (U[i + 1] - U[i])
                return D[i] + f * (D[i + 1] - D[i])
        return D[-1]


class GovAction(Enum):
    CONTINUE = 1
    HALT_NEW = 2
    FLATTEN_FAIL = 3


class GovernanceV2:
    """Frozen §3 v2.0: leg PF kill 1.00; floating DD envelope = q99 x 1.5."""

    def __init__(self, mc_float_dd_q99: float = 5000.0) -> None:
        self.flags: list[str] = []
        self._kinds: set[str] = set()
        self.mc_envelope = mc_float_dd_q99 * FROZEN_V2["mc_envelope"]["mtm_multiplier"]

    def flag(self, msg: str) -> None:
        kind = msg.split()[0]
        if kind not in self._kinds:
            self._kinds.add(kind)
            self.flags.append(msg)

    def check(self, open_baskets: list[Basket], t: Tick,
              n_closed_baskets: int, gross_profit_legs: float,
              gross_loss_legs: float, last_tick_time: datetime) -> tuple[GovAction, str]:
        float_pnl = sum(b.floating_pnl_usd(t) for b in open_baskets)
        if float_pnl <= FROZEN_V2["gov"]["dd_kill"]:
            return GovAction.FLATTEN_FAIL, f"DD_KILL {float_pnl:.0f}"
        if float_pnl <= FROZEN_V2["gov"]["dd_alert"]:
            self.flag(f"DD_ALERT {float_pnl:.0f} @ {t.time}")
        if abs(float_pnl) > self.mc_envelope:
            self.flag(f"MC_ENVELOPE_WARNING float={float_pnl:.0f} envelope={self.mc_envelope:.0f} @ {t.time}")
        total_legs = sum(len(b.legs) for b in open_baskets)
        if total_legs >= FROZEN_V2["gov"]["legs_block"]:
            return GovAction.HALT_NEW, "LEGS_BLOCK"
        if total_legs >= FROZEN_V2["gov"]["legs_alert"]:
            self.flag(f"LEGS_ALERT {total_legs} @ {t.time}")
        if (n_closed_baskets >= FROZEN_V2["gov"]["kill_min_baskets"]
                and gross_loss_legs > 0):
            pf_legs = gross_profit_legs / gross_loss_legs
            if pf_legs < FROZEN_V2["gov"]["kill_pf_legs"]:
                return GovAction.FLATTEN_FAIL, f"PF_KILL legs={pf_legs:.2f}"
        gap = (t.time - last_tick_time).total_seconds()
        if gap > FROZEN_V2["gov"]["feed_gap_sec"] and open_baskets:
            self.flag(f"FEED_GAP {gap:.0f}s @ {t.time}")
        return GovAction.CONTINUE, ""


class LedgerV2:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.closed_pnl = 0.0
        self.gross_profit_legs = 0.0
        self.gross_loss_legs = 0.0
        self.n_baskets = 0
        self.n_legs_closed = 0
        self.peak = 0.0
        self.maxdd_closed = 0.0
        self.equity_curve: list[float] = []
        self.basket_records: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    ev = json.loads(line)
                    self.events.append(ev)
                    if ev.get("t") == "basket_close":
                        for lp in (ev.get("leg_pnls") or [ev["pnl"]]):
                            self.close_leg(float(lp))
                        self._apply_basket_close(
                            float(ev["pnl"]), ev.get("leg_pnls") or [ev["pnl"]],
                            eq=ev.get("eq"), time_s=ev.get("time_s"), record=False)

    def close_leg(self, pnl: float) -> None:
        self.gross_profit_legs += max(pnl, 0.0)
        self.gross_loss_legs += max(-pnl, 0.0)
        self.n_legs_closed += 1

    def _apply_basket_close(self, pnl: float, leg_pnls: list[float], *,
                            eq: float | None = None, time_s: int | None = None,
                            record: bool = True) -> None:
        self.closed_pnl += pnl
        self.n_baskets += 1
        self.peak = max(self.peak, self.closed_pnl)
        self.maxdd_closed = max(self.maxdd_closed, self.peak - self.closed_pnl)
        self.equity_curve.append(round(float(eq) if eq is not None else self.closed_pnl, 2))
        if record:
            ev = {"t": "basket_close", "pnl": round(pnl, 2),
                  "leg_pnls": [round(x, 2) for x in leg_pnls],
                  "eq": round(self.closed_pnl, 2), "time_s": time_s}
            self.append(ev)

    def append(self, ev: dict[str, Any]) -> None:
        self.events.append(ev)
        if self.path:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ev, default=str) + "\n")

    def pf_legs(self) -> float:
        return (self.gross_profit_legs / self.gross_loss_legs
                if self.gross_loss_legs > 0 else 99.0)

    def curve_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.equity_curve).encode()).hexdigest()


def close_out_basket(b: Basket, ledger: LedgerV2, leg_pnls: list[float],
                     now_s: int, why: str, trace: dict[str, Any] | None = None) -> None:
    pnl = float(sum(leg_pnls))
    for lp in leg_pnls:
        ledger.close_leg(lp)
    ledger._apply_basket_close(pnl, leg_pnls, time_s=now_s)
    ledger.basket_records.append({
        "pnl": pnl, "leg_pnls": [round(x, 2) for x in leg_pnls],
        "worst_float": b.worst_float, "why": why, "close_s": now_s,
        "open_s": b.open_s, "n_legs": len(b.cand_idxs),
    })
    if trace is not None:
        trace.setdefault("closes", []).append({
            "basket_id": b.bid, "time_s": now_s, "why": why,
            "pnl": pnl, "leg_pnls": [round(x, 2) for x in leg_pnls],
            "nat_pnl": [round(x, 2) for x in b.natural_leg_pnls],
        })


def run_v2(feed: dict[str, Any], arm: str, *, outdir: Path | None = None,
           gate_mode: str = "f1", governance_enabled: bool = True,
           kill_after_baskets: int | None = None,
           perturb_from_s: int | None = None,
           mc_float_dd_q99: float = 5000.0,
           return_ledger: bool = False, resume: bool = False,
           trace: dict[str, Any] | None = None) -> Any:
    fc2.verify_lock_v2()
    gate = ValidatedF1GateV2()
    journal_path = (outdir / f"journal_{arm}.jsonl") if outdir else None
    if journal_path and not resume and journal_path.exists():
        journal_path.unlink()
    ledger = LedgerV2(journal_path) if journal_path else LedgerV2()
    gov = GovernanceV2(mc_float_dd_q99)
    sampler = ArmASampler() if arm == "A" else None
    open_baskets: list[Basket] = []
    open_legs: list[Leg] = []
    cands = feed["candidates"]
    ts, cl = feed["m1_ts"], feed["m1_cl"]
    entry_s = cands["entry_s"].to_numpy(dtype=np.int64)
    close_s = cands["close_s"].to_numpy(dtype=np.int64)
    cand_native = cands["native_pnl"].to_numpy(dtype=float)
    order = np.argsort(entry_s, kind="stable")
    ticket_to_cand: dict[int, int] = {}
    close_events: dict[int, list[int]] = {}
    for k in range(len(cands)):
        b = int(np.searchsorted(ts, int(close_s[k]), side="right") - 1)
        close_events.setdefault(b, []).append(k)
    h1_end, h1_diff = feed["h1_end"], feed["h1_diff"]
    h1_trend = np.full(len(ts), "FLAT", dtype=object)
    for i in range(len(ts)):
        j = int(np.searchsorted(h1_end, int(ts[i]) + 60, side="right")) - 1
        if j >= 20:
            h1_trend[i] = "BULL" if h1_diff[j] > 1.0 else "BEAR" if h1_diff[j] < -1.0 else "FLAT"
    i_start = int(np.searchsorted(ts, int(entry_s.min()), side="left"))
    i_end = int(np.searchsorted(ts, int(close_s.max()), side="right"))
    ticket_seq, basket_seq, next_ord = 0, 0, 0
    last_t: datetime | None = None
    verdict = "RUNNING"
    peak_float_eq, max_float_dd, worst_float_open, max_concurrent = 0.0, 0.0, 0.0, 0
    now_s = int(ts[i_start])

    for bar_i in range(i_start, i_end):
        now_s = int(ts[bar_i])
        px = float(cl[bar_i])
        if perturb_from_s is not None and now_s >= perturb_from_s:
            px += 100.0
        bid, ask = px - HALF_SPREAD, px + HALF_SPREAD
        t = Tick(datetime.fromtimestamp(now_s + 60, tz=timezone.utc), bid, ask,
                 h1_trend=str(h1_trend[bar_i]))
        for b in open_baskets:
            b.worst_float = min(b.worst_float, b.floating_pnl_net(bid, ask))
        float_open = sum(b.floating_pnl_net(bid, ask) for b in open_baskets)
        float_eq = ledger.closed_pnl + float_open
        peak_float_eq = max(peak_float_eq, float_eq)
        max_float_dd = min(max_float_dd, float_eq - peak_float_eq)
        worst_float_open = min(worst_float_open, float_open)
        max_concurrent = max(max_concurrent, len(open_legs))

        if last_t is not None and governance_enabled:
            state, why = gov.check(open_baskets, t, ledger.n_baskets,
                                   ledger.gross_profit_legs,
                                   ledger.gross_loss_legs, last_t)
            if state == GovAction.FLATTEN_FAIL:
                for b in list(open_baskets):
                    exit_px = bid if b.direction == "BUY" else ask
                    all_pnls = b.natural_leg_pnls + [b.leg_pnl(leg, exit_px) for leg in b.legs]
                    close_out_basket(b, ledger, all_pnls, now_s, "KILL_FLATTEN", trace)
                    open_legs = [leg for leg in open_legs if leg not in b.legs]
                open_baskets.clear()
                verdict = f"FAILED_KILL ({why})"
                ledger.append({"t": "kill", "why": why, "time_s": now_s})
                break
        else:
            state, why = GovAction.CONTINUE, ""
        last_t = t.time

        # §1 entries (causal candidate stream)
        while next_ord < len(cands) and entry_s[order[next_ord]] <= now_s + 60:
            k = int(order[next_ord])
            cand = cands.iloc[k]
            admitted = gate_mode == "none" or gate.admit(
                str(cand["type"]), open_legs, t.h1_trend)
            if admitted and state != GovAction.HALT_NEW and (
                    kill_after_baskets is None or ledger.n_baskets < kill_after_baskets):
                ticket_seq += 1
                ticket_to_cand[ticket_seq] = k
                leg = Leg(ticket_seq, str(cand["type"]), float(cand["volume"]),
                          float(cand["open_price"]), t.time)
                open_legs.append(leg)
                same = [b for b in open_baskets if b.direction == leg.order_type]
                if not same:
                    basket_seq += 1
                    delta = sampler.sample_delta() if sampler else FROZEN_V2["arm_B"]["delta_pips"]
                    open_baskets.append(Basket(basket_seq, leg.order_type, arm, delta,
                                               [leg], [k], now_s))
                else:
                    same[0].legs.append(leg)
                    same[0].cand_idxs.append(k)
                ledger.append({"t": "open", "leg": leg.ticket, "time_s": now_s})
                if trace is not None:
                    active = [b for b in open_baskets if leg in b.legs]
                    trace.setdefault("opens", []).append({
                        "ticket": leg.ticket, "cand_k": k, "time_s": now_s,
                        "basket_id": active[0].bid if active else -1,
                    })
            next_ord += 1

        # §2 limit close-all at VWAP +/- delta
        for b in list(open_baskets):
            hit = bid >= b.target_price() if b.direction == "BUY" else ask <= b.target_price()
            if hit:
                exit_px = bid if b.direction == "BUY" else ask
                all_pnls = b.natural_leg_pnls + [b.leg_pnl(leg, exit_px) for leg in b.legs]
                close_out_basket(b, ledger, all_pnls, now_s, "LIMIT_ARM", trace)
                open_legs = [leg for leg in open_legs if leg not in b.legs]
                open_baskets.remove(b)

        # Natural broker closes of individual legs
        for k in close_events.get(bar_i, []):
            for b in list(open_baskets):
                survivors = []
                for leg in b.legs:
                    if ticket_to_cand.get(leg.ticket) == k:
                        pnl = float(cand_native[k]) - COST_USD_PER_LOT * leg.volume
                        b.natural_leg_pnls.append(pnl)
                        b.natural_pnl_sum += pnl
                        open_legs.remove(leg)
                    else:
                        survivors.append(leg)
                if survivors:
                    b.legs = survivors
                else:
                    close_out_basket(b, ledger, b.natural_leg_pnls, now_s, "Natural_Exit", trace)
                    open_baskets.remove(b)

        if kill_after_baskets is not None and ledger.n_baskets >= kill_after_baskets:
            verdict = "DIAGNOSTIC_KILL_MIDWAY"
            ledger.append({"t": "diagnostic_kill", "time_s": now_s})
            break

    for b in list(open_baskets):
        for leg in b.legs:
            pnl = float(cand_native[ticket_to_cand[leg.ticket]]) - COST_USD_PER_LOT * leg.volume
            b.natural_leg_pnls.append(pnl)
        close_out_basket(b, ledger, b.natural_leg_pnls, now_s, "Natural_Exit", trace)
        open_baskets.remove(b)
    open_legs.clear()

    p = np.array([r["pnl"] for r in ledger.basket_records], dtype=float)
    lp = np.array([x for r in ledger.basket_records for x in r["leg_pnls"]], dtype=float)
    rep = {
        "version": "2.0", "arm": arm, "gate": gate_mode, "verdict": verdict,
        "net": round(ledger.closed_pnl, 2),
        "pf_legs": round(ledger.pf_legs(), 2),
        "pf_basket": round(float(p[p > 0].sum() / -p[p <= 0].sum()), 2) if (p <= 0).any() else 99.0,
        "n_baskets": ledger.n_baskets, "n_closed_legs": ledger.n_legs_closed,
        "wr_leg_pct": round(float((lp > 0).mean() * 100), 1) if len(lp) else 0.0,
        "wr_basket_pct": round(float((p > 0).mean() * 100), 1) if len(p) else 0.0,
        "expectancy_basket_usd": round(float(p.mean()), 2) if len(p) else 0.0,
        "expectancy_leg_usd": round(float(lp.mean()), 2) if len(lp) else 0.0,
        "maxdd_closed": round(ledger.maxdd_closed, 2),
        "worst_trade_usd": round(float(lp.min()), 2) if len(lp) else 0.0,
        "worst_floating_open_pnl_usd": round(worst_float_open, 2),
        "max_floating_dd_usd": round(max_float_dd, 2),
        "max_concurrent_legs": max_concurrent,
        "mc_float_dd_q99": mc_float_dd_q99,
        "mc_float_dd_envelope": round(-mc_float_dd_q99 * fc2.FROZEN_V2["mc_envelope"]["mtm_multiplier"], 2),
        "curve_hash": ledger.curve_hash(),
        "flags": gov.flags,
        "config_hash": HASH_V2,
    }
    if outdir:
        (outdir / f"final_{arm}_v2.json").write_text(
            json.dumps(rep, indent=2, ensure_ascii=False), encoding="utf-8")
    return (rep, ledger) if return_ledger else rep


def paper_entrypoint(args: Any | None = None) -> None:
    if args is None:
        sys.exit("[ABORT v2] --mode paper requires a live DEMO feed adapter and TWO SEPARATE "
                 "DEMO ACCOUNTS (DEMO_1 Arm A, DEMO_2 Arm B, equal initial balance). "
                 "No broker/connector is connected; paper/live NOT started.")
    failures = paper_readiness_check(
        arm=args.arm, account=args.account, balance=args.balance,
        spread_pips=args.spread_pips, hedging_allowed=args.hedging_allowed,
        ntp_synced=args.ntp_synced, journal_dir=args.journal_dir,
        backup_dir=args.backup_dir)
    failures.append("8. live DEMO feed adapter connected: NO broker/connector is connected")
    sys.exit("[ABORT v2] PAPER NOT STARTED — unmet readiness conditions:\n  - "
             + "\n  - ".join(failures))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Pre-Registered Forward Test Harness v2.0")
    ap.add_argument("--mode", choices=("shadow", "paper"), required=True)
    ap.add_argument("--account", choices=("DEMO_1", "DEMO_2"), default=None)
    ap.add_argument("--balance", type=float, default=None)
    ap.add_argument("--spread-pips", type=float, default=None)
    ap.add_argument("--hedging-allowed", action="store_true")
    ap.add_argument("--ntp-synced", action="store_true")
    ap.add_argument("--journal-dir", type=Path, default=None)
    ap.add_argument("--backup-dir", type=Path, default=None)
    ap.add_argument("--arm", choices=("A", "B"), required=True)
    ap.add_argument("--dataset", choices=("gs", "amir"), default="gs")
    ap.add_argument("--gate", choices=("f1", "none"), default="f1")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--out-dir", type=Path, default=HERE / "runs_v2")
    ap.add_argument("--disable-gov", action="store_true")
    ap.add_argument("--mc-float-dd-q99", type=float, default=5000.0)
    args = ap.parse_args(argv)
    stored = fc2.verify_lock_v2(auto_create=False)
    print(f"[LOCK v2.0] HASH_V2 = {stored}")
    if args.mode == "paper":
        paper_entrypoint(args)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    feed = h1.load_shadow_feed(args.data_dir, args.dataset)
    rep = run_v2(feed, args.arm, outdir=args.out_dir, gate_mode=args.gate,
                 governance_enabled=not args.disable_gov,
                 mc_float_dd_q99=args.mc_float_dd_q99)
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
