"""Basket grid strategy reproducing the method decoded from amir's real trades.

Rules (FINDINGS_PHASE1.md, verified against the broker CSV):
  * One basket = one direction. The first entry opens on the signal.
  * While the basket is open and price moves ``step`` points against the last
    entry, add one entry. Lot doubles (``multiplier``) every ``entries_per_level``.
  * NO stop loss. The whole basket closes when price reaches the weighted-average
    entry plus/minus ``target`` points (profit direction).
  * Adds stop at ``max_levels`` levels; the basket then waits for the target.

Execution model (quote-based): buys open and add at ASK and close at BID; sells
open and add at BID and close at ASK. Closes are at the tick that crosses the
target (not at the exact target price), like a real broker fill.
Contract: 100 oz per lot (verified against broker profit).

The entry trigger is a pluggable callable ``signal(i, bid, ask) -> "buy"|"sell"|None``.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from load_trades import group_baskets, levels, load_positions

CONTRACT_SIZE = 100  # XAUUSD: 100 oz per lot


@dataclass(frozen=True)
class BasketParams:
    base_lot: float = 0.01
    step: float = 5.0            # points against the last entry before adding
    target: float = 5.0          # points beyond weighted-average entry for TP
    multiplier: float = 2.0      # lot multiplier per level
    entries_per_level: int = 1   # entries sharing one lot size
    max_levels: int = 9          # observed maximum in the real data
    cap_exit: bool = False       # if True: at the level cap, close the basket at market
    rebound_r: Optional[float] = None  # if set: close in loss after a rebound of R pts off the trough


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
    exit_reason: str = "target"  # "target" | "cap" | "open"


@dataclass
class _Open:
    side: str
    open_index: int
    entries: List[Tuple[float, float]] = field(default_factory=list)  # (exec_price, lot)
    worst: float = 0.0
    trough: Optional[float] = None  # lowest bid (buy) / highest ask (sell) since open

    @property
    def total_lot(self) -> float:
        return sum(lot for _, lot in self.entries)

    def wavg(self) -> float:
        return sum(p * lot for p, lot in self.entries) / self.total_lot

    def close_price(self, bid: float, ask: float) -> float:
        return bid if self.side == "buy" else ask

    def open_price(self, bid: float, ask: float) -> float:
        return ask if self.side == "buy" else bid

    def pnl_at(self, bid: float, ask: float) -> float:
        sign = 1 if self.side == "buy" else -1
        c = self.close_price(bid, ask)
        return sum(sign * (c - p) * lot * CONTRACT_SIZE for p, lot in self.entries)


def lot_for_entry(n: int, params: BasketParams) -> float:
    """Lot of the (n+1)-th entry (n = entries already in the basket)."""
    level = n // max(1, params.entries_per_level)
    return round(params.base_lot * (params.multiplier ** level), 2)


def _check(params: BasketParams) -> None:
    if params.step <= 0 or params.target <= 0:
        raise ValueError("step and target must be positive")
    if params.max_levels < 1 or params.base_lot <= 0:
        raise ValueError("max_levels and base_lot must be positive")


def simulate_quotes(
    quotes: Sequence[Tuple[float, float]],
    signal: Callable[[int, float, float], Optional[str]],
    params: BasketParams = BasketParams(),
    one_per_side: bool = True,
) -> List[BasketResult]:
    """Run the basket method over a bid/ask series.

    ``one_per_side``: a buy basket and a sell basket may be open together (hedge
    account, as the trader does). A signal on a side whose basket is already open
    is ignored. With ``one_per_side=False`` only one basket is open at a time.
    Returns closed baskets plus any still open at the end of the series.
    """
    _check(params)
    results: List[BasketResult] = []
    slots: dict = {"buy": None, "sell": None}

    def open_any() -> bool:
        return any(v is not None for v in slots.values())

    for i, (bid, ask) in enumerate(quotes):
        # 1) manage open baskets (target check, then adds)
        for side in ("buy", "sell"):
            cur = slots[side]
            if cur is None:
                continue
            wavg = cur.wavg()
            if side == "buy":
                hit = bid >= wavg + params.target
            else:
                hit = ask <= wavg - params.target
            cur.worst = min(cur.worst, cur.pnl_at(bid, ask))
            last_px = cur.entries[-1][0]
            adverse = (last_px - ask) if side == "buy" else (bid - last_px)
            levels_used = (len(cur.entries) - 1) // max(1, params.entries_per_level) + 1
            at_cap = levels_used >= params.max_levels
            cap_hit = params.cap_exit and at_cap and adverse >= params.step
            reb_hit = False
            if params.rebound_r is not None and cur.trough is not None:
                if side == "buy":
                    reb_hit = bid < wavg and cur.trough < wavg and bid >= cur.trough + params.rebound_r
                else:
                    reb_hit = ask > wavg and cur.trough > wavg and ask <= cur.trough - params.rebound_r
            if hit or cap_hit or reb_hit:
                reason = "target" if hit else ("rebound" if reb_hit else "cap")
                results.append(BasketResult(
                    side=side, open_index=cur.open_index, close_index=i,
                    entries=len(cur.entries),
                    max_lot=max(l for _, l in cur.entries), total_lot=cur.total_lot,
                    pnl=cur.pnl_at(bid, ask), max_floating_loss=cur.worst, closed=True,
                    exit_reason=reason))
                slots[side] = None
                continue
            px_close = bid if side == "buy" else ask
            if cur.trough is None:
                cur.trough = px_close
            else:
                cur.trough = min(cur.trough, px_close) if side == "buy" else max(cur.trough, px_close)
            if adverse >= params.step and not at_cap:
                cur.entries.append((cur.open_price(bid, ask), lot_for_entry(len(cur.entries), params)))

        # 2) new basket on signal
        sig = signal(i, bid, ask)
        if sig in ("buy", "sell") and slots[sig] is None:
            if one_per_side or not open_any():
                cur = _Open(side=sig, open_index=i)
                cur.entries.append((cur.open_price(bid, ask), lot_for_entry(0, params)))
                cur.trough = bid if sig == "buy" else ask
                slots[sig] = cur

    last_bid, last_ask = quotes[-1] if quotes else (0.0, 0.0)
    for side, cur in slots.items():
        if cur is not None:
            results.append(BasketResult(
                side=side, open_index=cur.open_index, close_index=len(quotes) - 1,
                entries=len(cur.entries), max_lot=max(l for _, l in cur.entries),
                total_lot=cur.total_lot, pnl=cur.pnl_at(last_bid, last_ask),
                max_floating_loss=cur.worst, closed=False, exit_reason="open"))
    return results


def simulate(
    prices: Sequence[float],
    signal: Callable[[int, float], Optional[str]],
    params: BasketParams = BasketParams(),
) -> List[BasketResult]:
    """Mid-price variant (bid == ask == price). Kept for simple synthetic paths."""
    return simulate_quotes([(p, p) for p in prices],
                           lambda i, b, a: signal(i, b), params)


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


def _pf(gp: float, gl: float):
    return round(gp / gl, 3) if gl > 0 else float("inf")


def full_stats(results: Sequence[BasketResult]) -> dict:
    """Profit factor, gross/net, drawdown of closed-basket equity, and other stats."""
    closed = [r for r in results if r.closed]
    pnls = [r.pnl for r in closed]
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    eq = peak = dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    open_b = [r for r in results if not r.closed]
    open_pnl = sum(r.pnl for r in open_b)
    return {
        "baskets_closed": len(closed),
        "baskets_open_at_end": len(open_b),
        "open_floating_usd": round(sum(r.pnl for r in open_b), 2),
        "gross_profit": round(gp, 2),
        "gross_loss": round(-gl, 2),
        "net_profit": round(sum(pnls), 2),
        # PF counts open baskets' floating P&L too (an open losing basket is a loss).
        # Closed-only PF ignores them and reports inf when every closed basket won.
        "profit_factor": _pf(gp + max(0.0, open_pnl), gl + max(0.0, -open_pnl)),
        "profit_factor_closed_only": _pf(gp, gl),
        "win_rate_pct": round(100 * len(wins) / len(closed), 2) if closed else 0.0,
        "avg_win": round(statistics.mean(wins), 2) if wins else 0.0,
        "avg_loss": round(statistics.mean(losses), 2) if losses else 0.0,
        "largest_win": round(max(pnls), 2) if pnls else 0.0,
        "largest_loss": round(min(pnls), 2) if pnls else 0.0,
        "max_closed_equity_dd": round(dd, 2),
        "expectancy_per_basket": round(statistics.mean(pnls), 3) if pnls else 0.0,
        "avg_entries": round(statistics.mean(r.entries for r in results), 2) if results else 0.0,
        "max_entries": max((r.entries for r in results), default=0),
        "max_total_lot": round(max((r.total_lot for r in results), default=0.0), 2),
        "worst_floating_usd": round(min((r.max_floating_loss for r in results), default=0.0), 2),
        "exits_target": sum(1 for r in closed if r.exit_reason == "target"),
        "exits_cap": sum(1 for r in closed if r.exit_reason == "cap"),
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
