"""Basket grid strategy reproducing the method decoded from amir's real trades.

Rules (from FINDINGS_PHASE1.md, verified against the CSV):
  * One basket = one direction. The first entry opens at the signal price.
  * While the basket is open and price moves ``step`` points against the last
    entry, add one entry. Lot doubles (``multiplier``) every ``entries_per_level``.
  * NO stop loss. The whole basket closes when price reaches the weighted-average
    entry plus/minus ``target`` points (in the profit direction).
  * Adds stop at ``max_levels`` levels; the basket then waits for the target.

Pure stdlib. Prices are mid prices; no spread is modelled (the real fills show
~0.5-1 point of spread on TP exits, see ``calibrate_from_csv``).

The entry signal is a callable, because the trader's entry trigger is still an
open question (phase 2). ``signal(i, price) -> "buy" | "sell" | None``.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from load_trades import group_baskets, levels, load_positions

CONTRACT_SIZE = 100  # XAUUSD: 100 oz per lot (verified against broker profit)


@dataclass(frozen=True)
class BasketParams:
    base_lot: float = 0.01
    step: float = 5.0            # points against the last entry before adding
    target: float = 5.0          # points beyond weighted-average entry for TP
    multiplier: float = 2.0      # lot multiplier per level
    entries_per_level: int = 1   # entries sharing one lot size
    max_levels: int = 9          # observed maximum in the real data


@dataclass
class BasketResult:
    side: str
    open_index: int
    close_index: int
    entries: int
    max_lot: float
    total_lot: float
    pnl: float
    max_floating_loss: float
    closed: bool


@dataclass
class _Open:
    side: str
    open_index: int
    entries: List[Tuple[float, float]] = field(default_factory=list)  # (price, lot)
    worst: float = 0.0

    @property
    def total_lot(self) -> float:
        return sum(lot for _, lot in self.entries)

    def wavg(self) -> float:
        return sum(p * lot for p, lot in self.entries) / self.total_lot

    def floating(self, price: float) -> float:
        sign = 1 if self.side == "buy" else -1
        return sum(sign * (price - p) * lot * CONTRACT_SIZE for p, lot in self.entries)


def lot_for_entry(n: int, params: BasketParams) -> float:
    """Lot of the (n+1)-th entry (n = entries already in the basket)."""
    level = n // max(1, params.entries_per_level)
    return round(params.base_lot * (params.multiplier ** level), 2)


def simulate(
    prices: Sequence[float],
    signal: Callable[[int, float], Optional[str]],
    params: BasketParams = BasketParams(),
) -> List[BasketResult]:
    """Run the basket method over a mid-price series. Returns closed + open-at-end baskets."""
    if params.step <= 0 or params.target <= 0:
        raise ValueError("step and target must be positive")
    if params.max_levels < 1 or params.base_lot <= 0:
        raise ValueError("max_levels and base_lot must be positive")

    results: List[BasketResult] = []
    cur: Optional[_Open] = None
    for i, price in enumerate(prices):
        if cur is None:
            side = signal(i, price)
            if side in ("buy", "sell"):
                cur = _Open(side=side, open_index=i)
                cur.entries.append((price, lot_for_entry(0, params)))
            continue

        # 1) target check on the weighted-average entry (no look-ahead: uses this tick only)
        tp = cur.wavg() + params.target if cur.side == "buy" else cur.wavg() - params.target
        hit = price >= tp if cur.side == "buy" else price <= tp
        cur.worst = min(cur.worst, cur.floating(price))
        if hit:
            pnl = cur.floating(tp)  # closed at the target price
            results.append(BasketResult(
                side=cur.side, open_index=cur.open_index, close_index=i,
                entries=len(cur.entries),
                max_lot=max(l for _, l in cur.entries), total_lot=cur.total_lot,
                pnl=pnl, max_floating_loss=cur.worst, closed=True))
            cur = None
            continue

        # 2) add a level when price moved `step` against the last entry
        last_price = cur.entries[-1][0]
        adverse = (last_price - price) if cur.side == "buy" else (price - last_price)
        levels_used = (len(cur.entries) - 1) // max(1, params.entries_per_level) + 1
        if adverse >= params.step and levels_used < params.max_levels:
            cur.entries.append((price, lot_for_entry(len(cur.entries), params)))

    if cur is not None:  # still open at the end of the series: report, not closed
        last = prices[-1]
        results.append(BasketResult(
            side=cur.side, open_index=cur.open_index, close_index=len(prices) - 1,
            entries=len(cur.entries), max_lot=max(l for _, l in cur.entries),
            total_lot=cur.total_lot, pnl=cur.floating(last),
            max_floating_loss=cur.worst, closed=False))
    return results


def summarize(results: Sequence[BasketResult]) -> dict:
    closed = [r for r in results if r.closed]
    return {
        "baskets": len(results),
        "closed": len(closed),
        "open_at_end": len(results) - len(closed),
        "win_rate": (sum(1 for r in closed if r.pnl > 0) / len(closed)) if closed else 0.0,
        "net_pnl": sum(r.pnl for r in results),
        "worst_floating": min((r.max_floating_loss for r in results), default=0.0),
        "max_entries": max((r.entries for r in results), default=0),
    }


def calibrate_from_csv(path: Path) -> dict:
    """Measure the rule parameters from the real broker history (not hand-tuned)."""
    pos = load_positions(path)
    bk = group_baskets(pos)
    steps, mults, targets = [], [], []
    for members in bk.values():
        ops = [p.open_price for p in members]
        steps += [abs(b - a) for a, b in zip(ops, ops[1:])]
        lv = levels(members)
        mults += [b[0] / a[0] for a, b in zip(lv, lv[1:]) if a[0] > 0]
        tp = members[0].tp
        if tp:
            vol = sum(p.volume for p in members)
            wavg = sum(p.open_price * p.volume for p in members) / vol
            sign = 1 if members[0].side == "buy" else -1
            targets.append(sign * (tp - wavg))
    return {
        "step_median": statistics.median(steps),
        "multiplier_median": statistics.median(mults),
        "target_median": statistics.median(targets),
        "max_levels": max(len(levels(m)) for m in bk.values()),
    }
