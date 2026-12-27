"""
PRO_TREND_STARTER_ENGINE (v1.0-PRO-TREND)
=========================================
موتور استارتر و شروع معاملاتی بومی (GS) با فیلتر هم‌جهت روند:
- ورود اولیه و لگ‌های بعدی: فقط و فقط هم‌جهت با روند H1/H4
- ورود خلاف روند: اکیداً ممنوع (REJECT)
- موتور خروج و استاپ: دقیقاً همان ساختار VWAP +/- delta و حاکمیت سبدی
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Tuple
import numpy as np


class TrendState(Enum):
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    FLAT = "FLAT"


class OrderSide(Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class ProTrendStarterConfig:
    h1_ema_period: int = 20
    h1_sma_period: int = 20
    h1_trend_threshold_pips: float = 1.0

    max_basket_legs: int = 12
    min_leg_distance_pips: float = 15.0
    max_spread_pips: float = 3.0

    target_delta_pips: float = 50.0
    basket_max_dd_usd: float = -15000.0
    pip_value_usd_per_lot: float = 10.0


@dataclass
class TradeLeg:
    leg_id: int
    side: OrderSide
    open_price: float
    lot_size: float
    open_timestamp: float
    open_h1_trend: TrendState


@dataclass
class ActiveBasket:
    basket_id: int
    side: OrderSide
    legs: List[TradeLeg] = field(default_factory=list)
    is_closed: bool = False
    close_price: Optional[float] = None
    close_timestamp: Optional[float] = None
    close_reason: Optional[str] = None

    @property
    def total_lots(self) -> float:
        return sum(leg.lot_size for leg in self.legs)

    @property
    def vwap(self) -> float:
        if not self.legs:
            return 0.0
        weighted_sum = sum(leg.open_price * leg.lot_size for leg in self.legs)
        return weighted_sum / self.total_lots

    @property
    def leg_count(self) -> int:
        return len(self.legs)


class H1TrendDetector:
    """تشخیص‌دهنده روند بر اساس آخرین کندل‌های بسته‌شده H1"""

    @staticmethod
    def calculate_trend(
        closed_h1_closes: List[float], config: ProTrendStarterConfig
    ) -> TrendState:
        if len(closed_h1_closes) < max(config.h1_ema_period, config.h1_sma_period):
            return TrendState.FLAT

        closes = np.array(closed_h1_closes, dtype=float)
        alpha = 2.0 / (config.h1_ema_period + 1)
        ema = closes[0]
        for c in closes[1:]:
            ema = (c * alpha) + (ema * (1.0 - alpha))

        sma = np.mean(closes[-config.h1_sma_period :])
        diff_pips = (ema - sma) / 0.1

        if diff_pips >= config.h1_trend_threshold_pips:
            return TrendState.BULLISH
        elif diff_pips <= -config.h1_trend_threshold_pips:
            return TrendState.BEARISH
        else:
            return TrendState.FLAT


class ProTrendStarterEngine:
    """
    موتور استارتر:
    - فیلتر ورود: فقط هم‌جهت روند بازار
    - موتور استاپ و خروج: منطق سبدی VWAP + Delta
    """

    def __init__(self, config: ProTrendStarterConfig):
        self.cfg = config
        self.active_basket: Optional[ActiveBasket] = None
        self.basket_counter = 0
        self.leg_counter = 0

    def evaluate_starter_entry(
        self,
        signal_side: OrderSide,
        current_bid: float,
        current_ask: float,
        timestamp: float,
        closed_h1_closes: List[float],
        base_lot: float = 0.1,
    ) -> Tuple[bool, str, Optional[TradeLeg]]:
        spread_pips = (current_ask - current_bid) / 0.1
        if spread_pips > self.cfg.max_spread_pips:
            return (
                False,
                f"REJECT: Spread too high ({spread_pips:.2f}p > {self.cfg.max_spread_pips}p)",
                None,
            )

        current_trend = H1TrendDetector.calculate_trend(closed_h1_closes, self.cfg)

        if current_trend == TrendState.FLAT:
            return False, "REJECT: Market is FLAT (No clear trend)", None

        if signal_side == OrderSide.BUY and current_trend != TrendState.BULLISH:
            return (
                False,
                f"REJECT: BUY signal ignored because trend is {current_trend.value} (Counter-trend blocked)",
                None,
            )

        if signal_side == OrderSide.SELL and current_trend != TrendState.BEARISH:
            return (
                False,
                f"REJECT: SELL signal ignored because trend is {current_trend.value} (Counter-trend blocked)",
                None,
            )

        exec_price = current_ask if signal_side == OrderSide.BUY else current_bid

        if self.active_basket is None:
            self.basket_counter += 1
            self.leg_counter += 1
            new_leg = TradeLeg(
                leg_id=self.leg_counter,
                side=signal_side,
                open_price=exec_price,
                lot_size=base_lot,
                open_timestamp=timestamp,
                open_h1_trend=current_trend,
            )
            self.active_basket = ActiveBasket(
                basket_id=self.basket_counter,
                side=signal_side,
                legs=[new_leg],
            )
            return (
                True,
                f"ACCEPTED: New Pro-Trend Basket started [{signal_side.value} | Trend: {current_trend.value}]",
                new_leg,
            )

        basket = self.active_basket
        if signal_side != basket.side:
            return (
                False,
                f"REJECT: Signal side {signal_side.value} does not match active basket {basket.side.value}",
                None,
            )

        if basket.leg_count >= self.cfg.max_basket_legs:
            return (
                False,
                f"REJECT: Max basket legs reached ({self.cfg.max_basket_legs})",
                None,
            )

        last_leg = basket.legs[-1]
        distance_pips = abs(exec_price - last_leg.open_price) / 0.1
        if distance_pips < self.cfg.min_leg_distance_pips:
            return (
                False,
                f"REJECT: Distance ({distance_pips:.1f}p) < Min required ({self.cfg.min_leg_distance_pips}p)",
                None,
            )

        self.leg_counter += 1
        new_leg = TradeLeg(
            leg_id=self.leg_counter,
            side=signal_side,
            open_price=exec_price,
            lot_size=base_lot,
            open_timestamp=timestamp,
            open_h1_trend=current_trend,
        )
        basket.legs.append(new_leg)
        return (
            True,
            f"ACCEPTED: Added Leg #{basket.leg_count} to active {signal_side.value} basket",
            new_leg,
        )

    def evaluate_basket_exit_and_stops(
        self, current_bid: float, current_ask: float, timestamp: float
    ) -> Tuple[bool, Optional[str], float]:
        if self.active_basket is None:
            return False, None, 0.0

        basket = self.active_basket
        vwap = basket.vwap
        delta_usd = self.cfg.target_delta_pips * 0.1

        floating_pnl_usd = 0.0
        for leg in basket.legs:
            if leg.side == OrderSide.BUY:
                leg_pnl = (
                    (current_bid - leg.open_price)
                    / 0.1
                    * self.cfg.pip_value_usd_per_lot
                    * leg.lot_size
                )
            else:
                leg_pnl = (
                    (leg.open_price - current_ask)
                    / 0.1
                    * self.cfg.pip_value_usd_per_lot
                    * leg.lot_size
                )
            floating_pnl_usd += leg_pnl

        if floating_pnl_usd <= self.cfg.basket_max_dd_usd:
            basket.is_closed = True
            basket.close_timestamp = timestamp
            basket.close_reason = "GOVERNANCE_DD_KILL"
            self.active_basket = None
            return True, "GOVERNANCE_DD_KILL", floating_pnl_usd

        if basket.side == OrderSide.BUY:
            target_price = vwap + delta_usd
            if current_bid >= target_price:
                basket.is_closed = True
                basket.close_price = current_bid
                basket.close_timestamp = timestamp
                basket.close_reason = "VWAP_PLUS_DELTA_TP"
                self.active_basket = None
                return True, "VWAP_PLUS_DELTA_TP", floating_pnl_usd

        elif basket.side == OrderSide.SELL:
            target_price = vwap - delta_usd
            if current_ask <= target_price:
                basket.is_closed = True
                basket.close_price = current_ask
                basket.close_timestamp = timestamp
                basket.close_reason = "VWAP_MINUS_DELTA_TP"
                self.active_basket = None
                return True, "VWAP_MINUS_DELTA_TP", floating_pnl_usd

        return False, None, floating_pnl_usd
