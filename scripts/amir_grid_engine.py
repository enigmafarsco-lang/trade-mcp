#!/usr/bin/env python3
"""Amir Grid Engine: rules measured from ReportHistory-amir.csv (NOT a live motor)."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Optional


@dataclass
class Leg:
    time: object
    direction: int          # +1 BUY, -1 SELL
    entry: float
    volume: float
    tp: Optional[float] = None


@dataclass
class AmirGridConfig:
    step_usd: float = 4.90
    base_volume: float = 0.01
    volume_mult: float = 1.0
    usd_per_dollar_per_lot: float = 100.0
    max_legs: int = 24
    max_lots: float = 0.24
    tp_usd: Optional[float] = None
    basket_target_usd: float = 0.0
    hard_floating_loss: float = 150.0
    uncapped: bool = False
    max_adds_per_tick: int = 1


@dataclass
class Stats:
    starts: int = 0
    adds: int = 0
    kills: int = 0
    closed_baskets: int = 0
    green_baskets: int = 0
    closed_net: float = 0.0
    max_floating_loss: float = 0.0
    max_lots: float = 0.0
    max_adverse_price: float = 0.0
    basket_net: float = 0.0
    basket_open_lots: float = 0.0


class AmirGridEngine:
    def __init__(self, cfg: Optional[AmirGridConfig] = None):
        self.cfg = cfg or AmirGridConfig()
        if self.cfg.step_usd <= 0:
            raise ValueError("step_usd must be positive")
        self.book: dict[int, list[Leg]] = {1: [], -1: []}
        self.anchor: dict[int, float] = {}
        self.stats = Stats()
        self._basket_realized = {1: 0.0, -1: 0.0}

    def can_start(self, direction: int) -> bool:
        return not self.book[direction]

    def start(self, time, direction: int, bid: float, ask: float,
              volume: Optional[float] = None) -> bool:
        d = 1 if direction in (1, "BUY") else -1 if direction in (-1, "SELL") else 0
        if d == 0 or not self.can_start(d):
            return False
        px = ask if d == 1 else bid
        vol = self.cfg.base_volume if volume is None else volume
        if vol <= 0 or self._lots() + vol > self.cfg.max_lots:
            return False
        self._open(time, d, px, vol)
        self.anchor[d] = px
        self.stats.starts += 1
        return True

    def on_tick(self, time, bid: float, ask: float) -> None:
        if bid <= 0 or ask < bid:
            return
        self._mark_adverse(bid, ask)
        self._close_tps(time, bid, ask)
        self._maybe_basket_exit(time, bid, ask)
        floating = self._floating(bid, ask)
        self.stats.max_floating_loss = min(self.stats.max_floating_loss, floating)
        self.stats.max_lots = max(self.stats.max_lots, self._lots())
        if not self.cfg.uncapped and floating <= -abs(self.cfg.hard_floating_loss):
            self._flatten(time, bid, ask)
            self.stats.kills += 1
            return
        self._maybe_add(time, bid, ask)

    def finish(self, time, bid: float, ask: float) -> Stats:
        self._flatten(time, bid, ask)
        return self.stats

    def _lots(self) -> float:
        return sum(p.volume for legs in self.book.values() for p in legs)

    def _floating(self, bid: float, ask: float) -> float:
        k = self.cfg.usd_per_dollar_per_lot
        pnl = 0.0
        for d, legs in self.book.items():
            px = bid if d == 1 else ask
            pnl += sum((px - p.entry) * d * p.volume * k for p in legs)
        return pnl

    def _mark_adverse(self, bid: float, ask: float) -> None:
        for d, legs in self.book.items():
            if not legs or d not in self.anchor:
                continue
            px = bid if d == 1 else ask
            self.stats.max_adverse_price = max(
                self.stats.max_adverse_price, (self.anchor[d] - px) * d
            )

    def _open(self, time, d: int, px: float, vol: float) -> None:
        tp = None if self.cfg.tp_usd is None else px + d * self.cfg.tp_usd
        self.book[d].append(Leg(time, d, px, vol, tp))

    def _maybe_add(self, time, bid: float, ask: float) -> None:
        made = 0
        for d, legs in self.book.items():
            while legs and made < self.cfg.max_adds_per_tick and len(legs) < self.cfg.max_legs:
                level = legs[-1].entry - d * self.cfg.step_usd
                px = ask if d == 1 else bid
                crossed = px <= level if d == 1 else px >= level
                if not crossed:
                    break
                vol = legs[-1].volume * self.cfg.volume_mult
                if vol <= 0 or self._lots() + vol > self.cfg.max_lots:
                    return
                self._open(time, d, level, vol)
                self.stats.adds += 1
                made += 1

    def _drop(self, time, d: int, leg: Leg, px: float) -> None:
        k = self.cfg.usd_per_dollar_per_lot
        net = (px - leg.entry) * d * leg.volume * k
        self.stats.closed_net += net
        self._basket_realized[d] += net
        self.book[d].remove(leg)
        if not self.book[d]:
            self._close_basket(d)

    def _close_tps(self, time, bid: float, ask: float) -> None:
        for d, legs in list(self.book.items()):
            for leg in list(legs):
                if leg.tp is None:
                    continue
                px = bid if d == 1 else ask
                hit = px >= leg.tp if d == 1 else px <= leg.tp
                if hit:
                    self._drop(time, d, leg, leg.tp)

    def _maybe_basket_exit(self, time, bid: float, ask: float) -> None:
        if self.cfg.tp_usd is not None:
            return
        k = self.cfg.usd_per_dollar_per_lot
        for d, legs in list(self.book.items()):
            if not legs:
                continue
            vol = sum(p.volume for p in legs)
            vwap = sum(p.entry * p.volume for p in legs) / vol
            px = bid if d == 1 else ask
            back = px >= vwap if d == 1 else px <= vwap
            floating = sum((px - p.entry) * d * p.volume * k for p in legs)
            if back and floating >= self.cfg.basket_target_usd:
                for leg in list(legs):
                    self._drop(time, d, leg, px)

    def _flatten(self, time, bid: float, ask: float) -> None:
        for d, legs in list(self.book.items()):
            px = bid if d == 1 else ask
            for leg in list(legs):
                self._drop(time, d, leg, px)

    def _close_basket(self, d: int) -> None:
        self.stats.closed_baskets += 1
        if self._basket_realized[d] > 0:
            self.stats.green_baskets += 1
        self.stats.basket_net += self._basket_realized[d]
        self._basket_realized[d] = 0.0
        self.anchor.pop(d, None)


def measure(report_path: str) -> None:
    from amir_baskets import baskets
    from amir_starter import parse_mt5_report

    pos = parse_mt5_report(report_path)
    B = baskets(pos, 0)
    steps, ratios, minutes, tp_dist = [], [], [], []
    both = 0
    events = []
    for p in pos:
        events += [(p.open_time, 1, p.direction), (p.close_time, -1, p.direction)]
        tp = getattr(p, "tp", None) or getattr(p, "take_profit", None)
        if tp and p.open_price:
            tp_dist.append((float(tp) - p.open_price) * (1 if p.direction == "BUY" else -1))
    open_dir = {"BUY": 0, "SELL": 0}
    for t, delta, direction in sorted(events):
        open_dir[direction] += delta
        both += open_dir["BUY"] > 0 and open_dir["SELL"] > 0
    for b in B:
        for i in range(1, len(b)):
            prev, p = b[i - 1], b[i]
            sign = 1 if p.direction == "BUY" else -1
            steps.append((prev.open_price - p.open_price) * sign)
            if prev.volume:
                ratios.append(p.volume / prev.volume)
            minutes.append((p.open_time - prev.open_time).total_seconds() / 60)

    def show(name, xs):
        if not xs:
            print(f"{name}: نیست")
            return
        xs = sorted(xs)
        n = len(xs)
        print(f"{name}: n={n}  p10={xs[n//10]:.2f}  p50={xs[n//2]:.2f}  p90={xs[9*n//10]:.2f}")

    show("گام خلاف‌جهت $", steps)
    show("نسبت حجم به افزودن قبلی", ratios)
    show("فاصلهٔ زمانی افزودن (دقیقه)", minutes)
    show("فاصلهٔ TP تا ورود $ (مثبت=درست)", tp_dist)
    edges = [0, 1, 2, 3, 4, 5, 6, 8, 10, 15, 25, 50, 10**9]
    counts = [sum(1 for x in steps if edges[i] <= x < edges[i + 1]) for i in range(len(edges) - 1)]
    print("هیستوگرام گام:", list(zip(edges[:-1], counts)))
    print(f"رویدادهای هر دو جهت باز: {both}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/amir_grid_engine.py ReportHistory-amir.csv")
    measure(sys.argv[1])
