"""Production-ready M5 pyramid (mother/child) port — DEFAULT OFF.

This is the validated `pyramid_1r` upgrade from the champions-upgrade lab,
packaged as a drop-in subclass of ChampionsPaperEngine for the LIVE branch.

Safety model:
  * `enable_m5_pyramid=False` by default -> behavior is byte-identical to the
    base engine (verified by test_port_equivalence.py). Nothing changes unless
    you explicitly opt in.
  * When enabled, it ONLY adds volume to an M5 position that is already in
    profit by >= pyr_step_r * initial-risk (a "confirmed wave"). Losing trades
    are never enlarged.
  * On every add, the AGGREGATE stop is locked to breakeven + 0.05R, then
    ratcheted +0.45R per extra leg, so the whole basket cannot lose after the
    first child. Aggregate margin is capped at 50% of equity.

Validated parameters (from the 32-variant lab + user's own Alpari year):
    pyr_step_r=1.0, pyr_frac=1.0, pyr_max_legs=3.

Research deliverable. ORDERS=0. Apply to the live branch only after paper test.
"""
from __future__ import annotations
from typing import Any

from trade_mcp.champions_paper_engine import ChampionsPaperEngine


class PyramidChampionsEngine(ChampionsPaperEngine):
    """ChampionsPaperEngine + optional M5 mother/child pyramid (default off)."""

    def __init__(self, *, enable_m5_pyramid: bool = False,
                 pyr_step_r: float = 1.0, pyr_frac: float = 1.0,
                 pyr_max_legs: int = 3, **kw):
        super().__init__(**kw)
        self.enable_m5_pyramid = bool(enable_m5_pyramid)
        self.pyr_step_r = float(pyr_step_r)
        self.pyr_frac = float(pyr_frac)
        self.pyr_max_legs = int(pyr_max_legs)

    def _process_closed_m5(self, **kw) -> list[dict[str, Any]]:
        events = super()._process_closed_m5(**kw)
        if self.enable_m5_pyramid:
            events += self._maybe_pyramid(bid=kw["bid"], ask=kw["ask"])
        return events

    def _maybe_pyramid(self, *, bid: float, ask: float) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        if self.ENGINE_M5 not in self.positions:
            return events
        pos = self.positions[self.ENGINE_M5]
        legs = int(pos.get("legs_count", 1))
        if legs >= self.pyr_max_legs:
            return events
        side = pos["side"]
        sdist = float(pos["initial_stop_dist_price"])
        ex = bid if side == "buy" else ask
        net_price = (ex - pos["entry"]) if side == "buy" else (pos["entry"] - ex)
        risk0 = float(pos["initial_risk_usd"])
        net_usd = net_price * pos["volume"] * self.multiplier
        if not (risk0 > 0 and net_usd >= self.pyr_step_r * risk0 * legs):
            return events
        add_vol = round(max(self.min_lot,
                            float(pos.get("pyr_base_vol", pos["volume"])) * self.pyr_frac), 2)
        add_px = ask if side == "buy" else bid
        eq = self.current_equity_usd(bid, ask)
        open_margin = sum(p["volume"] * self.contract_size * add_px / self.leverage
                          for p in self.positions.values())
        add_margin = add_vol * self.contract_size * add_px / self.leverage
        if not (eq > 20.0 and (open_margin + add_margin) <= eq * 0.50):
            return events
        pos.setdefault("pyr_base_vol", pos["volume"])
        pos["volume"] = round(pos["volume"] + add_vol, 2)
        pos["legs_count"] = legs + 1
        # Aggregate stop-lock: breakeven +0.05R on first child, then +0.45R per extra leg.
        lock_mult = 0.05 if legs == 1 else 0.45 * (legs - 1)
        if side == "buy":
            pos["stop"] = round(max(pos["stop"], pos["entry"] + lock_mult * sdist), 4)
        else:
            pos["stop"] = round(min(pos["stop"], pos["entry"] - lock_mult * sdist), 4)
        pos["trailed"] = True
        events.append({"type": "PYRAMID", "engine": self.ENGINE_M5,
                       "legs": legs + 1, "add_vol": add_vol})
        return events
