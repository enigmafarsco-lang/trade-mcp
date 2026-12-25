#!/usr/bin/env python3
"""Optimized Stop-Loss & Basket Exit Engine (user-supplied design, verbatim logic).

Based on Reverse-Engineering of Amir's Trading History (fa14e785).

Two faithful notes for backtesting (no logic changed by default):
* ``max_basket_drawdown_usd`` is declared in the original class but never used in
  ``evaluate_basket_exits``. ``enforce_basket_dd_cap=False`` preserves that exact
  behaviour; setting it True enables the intended account-protection check so it
  can be tested explicitly.
* ``pip_size=0.01`` means 1 engine pip = $0.01/oz = $1/lot, whereas the audit's
  pip convention is 0.1 ($10/pip/lot). Both interpretations are backtested.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np  # noqa: F401 - kept for API compatibility with the supplied design
import pandas as pd  # noqa: F401 - kept for API compatibility with the supplied design


@dataclass
class Position:
    ticket: int
    symbol: str
    order_type: str  # 'BUY' or 'SELL'
    volume: float
    open_price: float
    open_time: datetime
    current_price: float = 0.0
    mae_pips: float = 0.0  # Maximum Adverse Excursion


class AmirOptimizedRiskEngine:

    def __init__(
        self,
        pip_size: float = 0.01,  # For XAUUSD (0.01 = 1 pip / 10 cents)
        basket_tp_pips: float = 25.0,  # Target profit from Weighted Average Price (15-50 pips)
        max_tail_risk_pips: float = 280.0,  # Emergency Stop (P99 MAE threshold)
        max_basket_drawdown_usd: float = 7500.0,  # Hard Account Protection
        enforce_basket_dd_cap: bool = False,  # False = exact supplied behaviour (parameter unused)
    ):
        self.pip_size = pip_size
        self.basket_tp_pips = basket_tp_pips
        self.max_tail_risk_pips = max_tail_risk_pips
        self.max_basket_drawdown_usd = max_basket_drawdown_usd
        self.enforce_basket_dd_cap = enforce_basket_dd_cap
        self.positions: dict[int, Position] = {}

    def calculate_pips(
        self, price1: float, price2: float, order_type: str
    ) -> float:
        """Calculate pips difference based on direction."""
        if order_type == "BUY":
            return (price1 - price2) / self.pip_size
        else:
            return (price2 - price1) / self.pip_size

    def evaluate_f1_entry_filter(
        self,
        candidate_type: str,
        h1_trend: str,  # 'BULLISH' or 'BEARISH'
        open_positions_same_dir: int,
    ) -> bool:
        """F1 Entry Gatekeeper: Filters low-quality solo/trend-chasing entries.

        Rules:
        1. Counter-H1 regime trades have the highest edge (PF 2.04).
        2. Pyramid/Basket entries (open >= 1) perform significantly better than
        solos.
        """
        # Reject trend chasing in same direction of strong H1
        is_h1_aligned = (candidate_type == "BUY" and h1_trend == "BULLISH") or (
            candidate_type == "SELL" and h1_trend == "BEARISH"
        )

        # F1 Rule: Prefer counter-trend OR structured scaling
        return not (is_h1_aligned and open_positions_same_dir == 0)  # Reject solo trend-following

    def update_market_price(self, current_bid: float, current_ask: float):
        """Update current price and MAE for all tracked positions."""
        for pos in self.positions.values():
            pos.current_price = (
                current_bid if pos.order_type == "BUY" else current_ask
            )
            pnl_pips = self.calculate_pips(
                pos.current_price, pos.open_price, pos.order_type
            )
            if pnl_pips < 0:
                pos.mae_pips = max(pos.mae_pips, abs(pnl_pips))

    def evaluate_basket_exits(self) -> dict[str, Any]:
        """Evaluates whether the basket should close (Take Profit or Emergency Stop).

        Returns instructions for the execution engine.
        """
        if not self.positions:
            return {"action": "HOLD", "tickets": []}

        # Segregate by direction (Amir's baskets are 100% unidirectional)
        buys = [p for p in self.positions.values() if p.order_type == "BUY"]
        sells = [p for p in self.positions.values() if p.order_type == "SELL"]

        close_tickets = []
        exit_reasons = []

        for basket in [buys, sells]:
            if not basket:
                continue

            total_volume = sum(p.volume for p in basket)
            if total_volume == 0:
                continue

            # 1. Calculate Volume-Weighted Average Price (VWAP Entry)
            vwap_open = (
                sum(p.open_price * p.volume for p in basket) / total_volume
            )
            current_ref_price = basket[0].current_price
            direction = basket[0].order_type

            basket_pnl_pips = self.calculate_pips(
                current_ref_price, vwap_open, direction
            )

            # 2. Check Standard Basket Take-Profit (+15 to +50 pips above VWAP)
            if basket_pnl_pips >= self.basket_tp_pips:
                close_tickets.extend([p.ticket for p in basket])
                exit_reasons.append(
                    f"BASKET_TP_REACHED (+{basket_pnl_pips:.1f} pips from VWAP)"
                )
                continue

            # 3. Check Emergency Tail-Risk Protection (Catastrophic SL)
            # Only triggers if maximum MAE exceeds safe distribution (> 280 pips)
            max_leg_mae = max(p.mae_pips for p in basket)
            if max_leg_mae >= self.max_tail_risk_pips:
                close_tickets.extend([p.ticket for p in basket])
                exit_reasons.append(
                    f"EMERGENCY_TAIL_SL (Leg MAE {max_leg_mae:.1f} > {self.max_tail_risk_pips})"
                )

            # 4. Optional (off by default): the declared hard account-protection cap
            if self.enforce_basket_dd_cap:
                basket_usd = sum(
                    self.calculate_pips(p.current_price, p.open_price, p.order_type)
                    * self.pip_size
                    * 100.0
                    * p.volume
                    for p in basket
                )
                if basket_usd <= -self.max_basket_drawdown_usd:
                    close_tickets.extend([p.ticket for p in basket])
                    exit_reasons.append(f"BASKET_DD_CAP (${basket_usd:.0f})")

        if close_tickets:
            return {
                "action": "CLOSE_BASKET",
                "tickets": close_tickets,
                "reasons": exit_reasons,
            }

        return {"action": "HOLD", "tickets": []}
