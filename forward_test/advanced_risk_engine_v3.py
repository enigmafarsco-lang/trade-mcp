#!/usr/bin/env python3
"""Advanced Causal Risk & Exit Engine (v3.0) — RESEARCH / EVALUATION ONLY.

Verbatim transcription of the user-supplied v3.0 design (three proposed upgrades
over v2.0: H1/H4 multi-timeframe gradient gate, time-decaying basket target,
and spread filter), with ONE documented arithmetic correction:

  * Pasted code: `floating_pnl_usd = pnl_pips * self.pip_size * 10.0 * total_vol`
    With PIP=0.1 and 1 lot = 100 oz, the correct USD value of `pnl_pips` is
    `pnl_pips * (pip_size * 100.0) * total_vol = pnl_pips * 10.0 * total_vol`.
    The pasted formula understates USD P&L by exactly 10x, making
    `emergency_dd_kill_usd=-15000` unreachable (max float ~ -$1K on 0.01 lot).
    Default `legacy_pnl_formula=False` uses the corrected factor; pass True to
    reproduce the literal pasted formula.

Known gaps in the pasted design (NOT silently fixed):
  * `m15_atr` is declared in MarketDataSnapshot but never used by any filter;
    despite the "Dynamic Spread/Volatility Filter" title, there is NO volatility
    or ATR logic — only a static `max_spread_pips` cap.
  * `evaluate_basket_exit` assumes all open legs share one direction (`legs[0]`);
    valid only because `evaluate_entry_filters` blocks hedging / opposite
    direction while a book is open (different from frozen v2.0 rules).
  * No commission / spread-cost model; no natural (broker) exit handling.
  * max_spread_pips=2.5 with PIP=0.1 means $0.25 total spread — far tighter
    than real XAUUSD feeds (Alpari median ~$0.517, Dukascopy ~$0.570).

This module is NOT part of FROZEN_V2. It must not be used to start paper/live;
LIVE remains prohibited until two independent forward passes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

V3_RESEARCH_NOTE = "v3.0 research engine; FROZEN_V2 unchanged; no paper/live"


@dataclass
class MarketDataSnapshot:
    time: datetime
    bid: float
    ask: float
    m15_atr: float  # in pips — declared but unused by v3.0 filters
    h1_closes: list[float]  # Strictly closed bars
    h4_closes: list[float]  # Strictly closed bars


@dataclass
class TradeLeg:
    ticket: int
    direction: str  # 'BUY' or 'SELL'
    volume: float
    open_price: float
    open_time: datetime


class AdvancedRiskEngineV3:
    def __init__(
        self,
        pip_size: float = 0.1,  # $0.10 = 1 pip for XAUUSD
        base_tp_pips: float = 50.0,
        min_decay_tp_pips: float = 10.0,
        max_spread_pips: float = 2.5,
        emergency_dd_kill_usd: float = -15000.0,
        *,
        legacy_pnl_formula: bool = False,
    ) -> None:
        self.pip_size = pip_size
        self.base_tp_pips = base_tp_pips
        self.min_decay_tp_pips = min_decay_tp_pips
        self.max_spread_pips = max_spread_pips
        self.emergency_dd_kill_usd = emergency_dd_kill_usd
        self.legacy_pnl_formula = legacy_pnl_formula
        self.open_legs: dict[int, TradeLeg] = {}

    # ── ۱. محاسبات گرادیان و تشخیص رژیم ماکرو (H1 / H4) ──────────────
    @staticmethod
    def _calculate_ema_gradient(closes: list[float], period: int = 20) -> float:
        """Calculates normalized slope gradient of EMA."""
        if len(closes) < period + 5:
            return 0.0
        k = 2.0 / (period + 1)
        ema = [closes[0]]
        for price in closes[1:]:
            ema.append(price * k + ema[-1] * (1.0 - k))

        slope = (ema[-1] - ema[-6]) / (closes[-1] * 0.001)
        return float(slope)

    def evaluate_entry_filters(
        self, candidate_direction: str, snapshot: MarketDataSnapshot
    ) -> tuple[bool, str]:
        """Multi-Timeframe Gradient Gatekeeper."""
        current_spread_pips = (snapshot.ask - snapshot.bid) / self.pip_size
        if current_spread_pips > self.max_spread_pips:
            return False, f"WIDE_SPREAD ({current_spread_pips:.1f} pips)"

        grad_h1 = self._calculate_ema_gradient(snapshot.h1_closes, period=20)
        grad_h4 = self._calculate_ema_gradient(snapshot.h4_closes, period=20)

        # 1. Block Runaway Macro Trend
        if candidate_direction == "SELL" and grad_h1 > 2.5 and grad_h4 > 2.0:
            return False, "BLOCKED_BY_H4_MACRO_BULL_RUNAWAY"
        if candidate_direction == "BUY" and grad_h1 < -2.5 and grad_h4 < -2.0:
            return False, "BLOCKED_BY_H4_MACRO_BEAR_RUNAWAY"

        # 2. Validated F1 Gate: Reject Trend-Chasing
        if candidate_direction == "BUY" and grad_h1 > 0.8:
            return False, "BLOCKED_F1_CHASING_H1_BULL"
        if candidate_direction == "SELL" and grad_h1 < -0.8:
            return False, "BLOCKED_F1_CHASING_H1_BEAR"

        # 3. Add-on check (Must have >=1 same dir if book open)
        if self.open_legs:
            n_same = sum(
                1 for leg in self.open_legs.values()
                if leg.direction == candidate_direction
            )
            if n_same == 0:
                return False, "BLOCKED_HEDGING_OR_NEW_DIR_WHILE_OPEN"

        return True, "ADMITTED"

    # ── ۲. تارگت منعطف زمانی (Time-Decay) ────────────────────────────
    def get_dynamic_basket_tp_pips(self, basket_age_hours: float) -> float:
        """Reduces target towards breakeven after 4 hours of stagnation."""
        if basket_age_hours <= 4.0:
            return self.base_tp_pips
        decay_factor = min(1.0, (basket_age_hours - 4.0) / 20.0)
        target = self.base_tp_pips - decay_factor * (
            self.base_tp_pips - self.min_decay_tp_pips
        )
        return float(target)

    # ── ۳. ارزیابی خروج سبد ─────────────────────────────────────────
    def evaluate_basket_exit(self, snapshot: MarketDataSnapshot) -> dict[str, Any]:
        if not self.open_legs:
            return {"action": "HOLD"}

        legs = list(self.open_legs.values())
        direction = legs[0].direction
        total_vol = sum(leg.volume for leg in legs)
        vwap = sum(leg.open_price * leg.volume for leg in legs) / total_vol

        current_ref_price = snapshot.bid if direction == "BUY" else snapshot.ask
        sign = 1.0 if direction == "BUY" else -1.0

        pnl_pips = sign * (current_ref_price - vwap) / self.pip_size
        if self.legacy_pnl_formula:  # literal pasted code (10x understatement)
            floating_pnl_usd = pnl_pips * self.pip_size * 10.0 * total_vol
        else:
            # 1 lot XAUUSD = 100 oz => $0.10 move = $10.00/lot
            floating_pnl_usd = pnl_pips * (self.pip_size * 100.0) * total_vol

        if floating_pnl_usd <= self.emergency_dd_kill_usd:
            return {
                "action": "CLOSE_ALL",
                "reason": f"EMERGENCY_DD_KILL (${floating_pnl_usd:,.0f})",
                "tickets": list(self.open_legs.keys()),
            }

        earliest_time = min(leg.open_time for leg in legs)
        basket_age_hours = (snapshot.time - earliest_time).total_seconds() / 3600.0
        current_target_pips = self.get_dynamic_basket_tp_pips(basket_age_hours)

        if pnl_pips >= current_target_pips:
            return {
                "action": "CLOSE_ALL",
                "reason": f"DECAY_TP_HIT (+{pnl_pips:.1f}p >= target {current_target_pips:.1f}p, age {basket_age_hours:.1f}h)",
                "tickets": list(self.open_legs.keys()),
            }

        return {
            "action": "HOLD",
            "pnl_pips": pnl_pips,
            "target_pips": current_target_pips,
            "floating_usd": floating_pnl_usd,
        }
