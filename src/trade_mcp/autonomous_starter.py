# src/trade_mcp/autonomous_starter.py
"""
Autonomous Starter Engine for fa14e785
جایگزین کامل فایل متنی تاریخچه ۴ ماهه امیر
منطق: شروع مستقل + ترید هم‌جهت با روند H1 + مدیریت ورودهای سبدی بر پایه VWAP
"""

from __future__ import annotations
from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class ActivePosition:
    ticket: int
    symbol: str
    direction: str  # "BUY" یا "SELL"
    volume: float
    open_price: float


class TrendFilterH1:
    """
    تشخیص روند H1 فقط از روی کندل‌های بسته‌شده (EMA20 با آستانه تاییدیه)
    """
    def __init__(self, threshold: float = 1.0, period: int = 20):
        self.threshold = threshold
        self.period = period

    def calculate_ema(self, values: List[float]) -> float:
        if len(values) < self.period:
            return sum(values) / len(values) if values else 0.0
        k = 2.0 / (self.period + 1)
        ema = sum(values[:self.period]) / float(self.period)
        for v in values[self.period:]:
            ema = (v * k) + (ema * (1.0 - k))
        return ema

    def get_trend(self, closed_h1_closes: List[float]) -> str:
        """
        خروجی: BULL (صعودی داغ), BEAR (نزولی داغ), FLAT (خنثی)
        """
        if len(closed_h1_closes) < self.period:
            return "FLAT"
        ema = self.calculate_ema(closed_h1_closes)
        diff = closed_h1_closes[-1] - ema
        if diff > self.threshold:
            return "BULL"
        elif diff < -self.threshold:
            return "BEAR"
        return "FLAT"


class AutonomousCandidateGenerator:
    """
    جایگزین فایل متنی امیر:
    تولید سیگنال ورود با استخراج کشش‌های میکرو (Micro-Pullbacks) در تایم‌فریم تیک/M1
    اما 'هم‌جهت با روند کلان' (Trend-Aligned Entry)
    """
    def __init__(self, pullback_pips: float = 2.0):
        self.pullback_pips = pullback_pips

    def scan_candidate(
        self,
        recent_m1_closes: List[float],
        current_price: float,
        h1_trend: str
    ) -> Optional[str]:
        if len(recent_m1_closes) < 3 or h1_trend == "FLAT":
            return None

        micro_delta = current_price - recent_m1_closes[-3]

        if h1_trend == "BULL" and micro_delta <= -self.pullback_pips:
            return "BUY"

        if h1_trend == "BEAR" and micro_delta >= self.pullback_pips:
            return "SELL"

        return None


class StarterGateFA14:
    """
    دروازه ورود و نگهبان دفتر معاملات:
    تطبیق کاندید ورود با پوزیشن‌های باز و اجازه ورود پله اول (Cold-Start) یا پله‌های بعد
    """
    @staticmethod
    def evaluate_entry(
        candidate: str,
        h1_trend: str,
        open_book: List[ActivePosition],
        max_allowed_legs: int = 4,
        min_leg_distance: float = 3.0,
    ) -> Tuple[bool, str]:

        if h1_trend == "BULL" and candidate != "BUY":
            return False, "REJECT_AGAINST_H1_BULL_TREND"
        if h1_trend == "BEAR" and candidate != "SELL":
            return False, "REJECT_AGAINST_H1_BEAR_TREND"
        if h1_trend == "FLAT":
            return False, "REJECT_MARKET_FLAT"

        opposite_legs = [p for p in open_book if p.direction != candidate]
        if opposite_legs:
            return False, "REJECT_OPPOSITE_BASKET_RUNNING"

        same_legs = [p for p in open_book if p.direction == candidate]

        if len(open_book) == 0:
            return True, "ACCEPT_COLD_START_LEG_1"

        if len(same_legs) >= max_allowed_legs:
            return False, "REJECT_MAX_BASKET_LEGS_REACHED"

        return True, f"ACCEPT_BASKET_LEG_{len(same_legs) + 1}"


class CompleteStarterEngine:
    """
    موتور استارت کامل آماده اتصال به سرور trade-mcp
    """
    def __init__(self, pullback_pips: float = 2.0, max_legs: int = 4):
        self.trend_filter = TrendFilterH1()
        self.candidate_gen = AutonomousCandidateGenerator(pullback_pips)
        self.gate = StarterGateFA14()
        self.max_legs = max_legs

    @staticmethod
    def calculate_vwap(positions: List[ActivePosition]) -> Optional[float]:
        if not positions:
            return None
        total_vol = sum(p.volume for p in positions)
        if total_vol <= 0:
            return None
        return round(sum(p.open_price * p.volume for p in positions) / total_vol, 3)

    def on_tick(
        self,
        current_price: float,
        recent_m1_closes: List[float],
        closed_h1_closes: List[float],
        open_book: List[ActivePosition],
    ) -> dict:
        trend = self.trend_filter.get_trend(closed_h1_closes)

        candidate = self.candidate_gen.scan_candidate(recent_m1_closes, current_price, trend)
        if not candidate:
            return {"action": "IDLE", "reason": "NO_VALID_PULLBACK"}

        is_approved, gate_reason = self.gate.evaluate_entry(
            candidate=candidate,
            h1_trend=trend,
            open_book=open_book,
            max_allowed_legs=self.max_legs,
        )

        if not is_approved:
            return {
                "action": "REJECT",
                "candidate": candidate,
                "reason": gate_reason,
                "trend": trend,
            }

        current_vwap = self.calculate_vwap(open_book)

        return {
            "action": "EXECUTE_PROPOSAL",
            "direction": candidate,
            "entry_price": current_price,
            "stage": gate_reason,
            "current_vwap": current_vwap,
            "basket_count": len(open_book),
            "trend": trend,
        }
