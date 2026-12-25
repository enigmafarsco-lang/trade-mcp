# src/trade_mcp/starter_trend.py
# Starter مستقل برای fa14e785 - روند-همراه، بدون وابستگی به فایل
from dataclasses import dataclass
from typing import List, Optional, Tuple


@dataclass
class Candle:
    open: float
    high: float
    low: float
    close: float


def ema(values: List[float], period: int) -> List[float]:
    if len(values) < period:
        return []
    k = 2 / (period + 1)
    out = [sum(values[:period]) / period]
    for v in values[period:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def atr(candles: List[Candle], p: int = 14) -> float:
    if len(candles) < p + 1:
        return 0.0
    trs = [
        max(
            c.high - c.low,
            abs(c.high - candles[i - 1].close),
            abs(c.low - candles[i - 1].close),
        )
        for i, c in enumerate(candles)
        if i > 0
    ]
    return sum(trs[-p:]) / p


class TrendGate:
    THRESHOLD = 1.0  # دلار برای XAU

    @classmethod
    def h1_trend(cls, closes: List[float]) -> str:
        if len(closes) < 20:
            return "FLAT"
        e = ema(closes, 20)[-1]
        d = closes[-1] - e
        if d > cls.THRESHOLD:
            return "BULL"
        if d < -cls.THRESHOLD:
            return "BEAR"
        return "FLAT"

    @classmethod
    def evaluate(
        cls, candidate: str, h1_closes: List[float], open_positions: list
    ) -> Tuple[bool, str]:
        trend = cls.h1_trend(h1_closes)
        if trend == "FLAT":
            return False, "REJECT_FLAT"
        if trend == "BULL" and candidate == "SELL":
            return False, "REJECT_COUNTER_TREND"
        if trend == "BEAR" and candidate == "BUY":
            return False, "REJECT_COUNTER_TREND"
        is_with = (trend == "BULL" and candidate == "BUY") or (
            trend == "BEAR" and candidate == "SELL"
        )
        if not is_with:
            return False, "REJECT_NOT_WITH_TREND"
        if any(p.direction != candidate for p in open_positions):
            return False, "REJECT_OPPOSITE_BASKET"
        if len(open_positions) == 0:
            return True, "ACCEPT_COLD_START_LEG1"
        if any(p.direction == candidate for p in open_positions):
            return True, f"ACCEPT_PYRAMID_LEG_{len(open_positions) + 1}"
        return False, "REJECT_UNKNOWN"


class LiveGS_Trend:
    """جایگزین زنده فایل 4 ماهه - پولبک به EMA + تاییدیه"""

    def generate(
        self,
        m15_candles: List[Candle],
        m5_candles: List[Candle],
        price: float,
        h1_trend: str,
    ) -> Optional[str]:
        if len(m15_candles) < 50 or len(m5_candles) < 2:
            return None
        closes_m15 = [c.close for c in m15_candles]
        e20 = ema(closes_m15, 20)[-1]
        e50 = ema(closes_m15, 50)[-1]
        a = atr(m15_candles)
        if a <= 0:
            return None
        if h1_trend == "BULL" and abs(price - e20) < 0.6 * a and price > e50:
            prev, cur = m5_candles[-2], m5_candles[-1]
            if cur.close > prev.open and cur.close > cur.open:
                return "BUY"
        if h1_trend == "BEAR" and abs(price - e20) < 0.6 * a and price < e50:
            prev, cur = m5_candles[-2], m5_candles[-1]
            if cur.close < prev.open and cur.close < cur.open:
                return "SELL"
        return None


def calculate_stop(
    entry: float, direction: str, swing: float, a: float, buf: float = 0.25
) -> float:
    return (swing - buf * a) if direction == "BUY" else (swing + buf * a)
