#!/usr/bin/env python3
"""Abandoned Basket Rescue — Conditional Time-Stop for Unrecoverable Baskets.

RESEARCH MODULE ONLY. Does NOT change entry logic or normal TP logic.
Only proposes closing baskets meeting ALL THREE conditions simultaneously:
  1. Age > 48 hours
  2. Floating PnL < -100 pips from VWAP
  3. H4 macro gradient strongly AGAINST basket direction (|gradient| > 2.0)

FROZEN_V2 is immutable. No paper/live until independent pre-registration and
two separate forwards.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class BasketSnapshot:
    """Current state of one open basket."""
    direction: str  # 'BUY' or 'SELL'
    vwap: float
    current_price: float  # bid for BUY, ask for SELL
    total_volume: float
    n_legs: int
    open_time: datetime  # earliest leg open time
    floating_pnl_pips: float  # from VWAP


@dataclass
class H4Context:
    """Strictly causal H4 data (closed bars only)."""
    gradient: float  # normalized EMA20 slope
    atr_pips: float  # declared in proposal; unused by should_close


class AbandonedBasketRescue:
    """Conditional time-stop: closes baskets that are provably unrecoverable."""

    def __init__(
        self,
        min_age_hours: float = 48.0,
        abandonment_pips: float = 100.0,
        gradient_threshold: float = 2.0,
        pip_size: float = 0.1,  # XAUUSD: $0.10 = 1 pip
    ) -> None:
        self.min_age_hours = min_age_hours
        self.abandonment_pips = abandonment_pips
        self.gradient_threshold = gradient_threshold
        self.pip_size = pip_size

    def _h4_against_basket(self, direction: str, gradient: float) -> bool:
        """Is H4 macro trend strongly opposing this basket?"""
        # Strong bull H4 vs SELL basket, or strong bear H4 vs BUY basket
        return ((direction == "SELL" and gradient > self.gradient_threshold)
                or (direction == "BUY" and gradient < -self.gradient_threshold))

    def should_close(
        self, basket: BasketSnapshot, h4: H4Context, current_time: datetime
    ) -> tuple[bool, str]:
        """Returns (should_close, reason). Only True when ALL 3 conditions met."""
        age_hours = (current_time - basket.open_time).total_seconds() / 3600.0
        if age_hours < self.min_age_hours:
            return False, f"TOO_YOUNG ({age_hours:.0f}h < {self.min_age_hours:.0f}h)"

        if basket.floating_pnl_pips >= -self.abandonment_pips:
            return False, (
                f"NOT_DEEP_ENOUGH "
                f"({basket.floating_pnl_pips:.1f}p > -{self.abandonment_pips:.0f}p)"
            )

        if not self._h4_against_basket(basket.direction, h4.gradient):
            return False, (
                f"H4_NOT_AGAINST "
                f"(grad={h4.gradient:.2f}, dir={basket.direction})"
            )

        return True, (
            f"ABANDONED_BASKET_CLOSE "
            f"(age={age_hours:.0f}h, "
            f"pnl={basket.floating_pnl_pips:.1f}p, "
            f"h4_grad={h4.gradient:.2f})"
        )

    def evaluate_all(
        self, baskets: list[BasketSnapshot], h4: H4Context, current_time: datetime
    ) -> list[dict]:
        """Evaluate all open baskets. Returns list of close orders."""
        orders = []
        for b in baskets:
            close, reason = self.should_close(b, h4, current_time)
            if close:
                orders.append({
                    "action": "CLOSE_BASKET",
                    "direction": b.direction,
                    "n_legs": b.n_legs,
                    "reason": reason,
                })
        return orders
