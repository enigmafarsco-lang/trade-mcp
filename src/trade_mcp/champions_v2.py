"""Champions V2 — honest mother/child (basket) trend engine. Paper only, ORDERS=0.

This module is the corrected redesign of the "champion" algorithm that was
developed across arena/c731f5dd (research lab + separate-children mode) and
arena/4dab924f (viewer + mother/child tests).  It keeps the two empirically
supported mothers (M5 impulse momentum, H1 Donchian-50 London) but rewrites
everything that the audit found dishonest or unsafe:

1.  HONEST LEG ACCOUNTING (fixes the 126%-324% pyramid overstatement).
    Every leg (mother and each child) is stored with its OWN entry price and
    volume.  Basket P&L is always ``sum((exit - leg.entry) * leg.volume)`` —
    never marked at the mother's original entry.  Commission is charged per
    leg *inside* realized equity, so later position sizes compound on money
    that was actually kept, not on gross.

2.  NO VOLUME-DRIVEN CASCADE (fixes the pyramid self-acceleration bug).
    In the old lab/port, the add condition was
    ``net_price * total_volume >= step_r * risk0 * legs``.  Because
    ``total_volume`` grows in proportion to ``legs``, the ``legs`` factor
    cancels and every subsequent leg fired on consecutive bars at an
    unchanged price.  Here a child requires, in order:
      a) the mother's *price* excursion (exit-side, mother volume only) has
         reached ``(k) * child_step_r`` in R units,
      b) a real pullback of >= ``pullback_atr`` x ATR from that peak,
      c) a re-acceleration closed bar (close beyond the prior bar's extreme
         in the trade direction),
      d) at least ``min_add_interval_bars`` bars since the previous add,
      e) the price still holds >= milestone - ``milestone_giveback_r`` R.
    Child sizes decay (default 1.0x, 0.5x of the mother) instead of growing.

3.  A STOP-LOCK THAT ACTUALLY LOCKS (fixes the false "cannot lose" claim).
    The old port locked the stop at ``original_entry + 0.05R``.  With legs
    added at worse prices the volume-weighted entry is above that for buys,
    so the basket could still lose, before costs.  Here the locked stop is
    solved from the basket VWAP so that
    ``pnl_at(stop) >= target_profit`` *after* per-leg commission:
    ``stop = vwap +/- (target + total_commission) / (total_volume * mult)``.
    A lock is only applied while it stays a safety margin away from the
    live market price (otherwise it would trigger instantly), and the audit
    documentation states plainly that gaps can still jump a locked stop —
    "cannot lose" is never claimed.

4.  AGGREGATE RISK CAPS, NOT JUST MARGIN.  Before any child is added the
    engine computes the basket's exact loss if stopped at the aggregate
    stop, and a stressed loss if price gaps ``gap_atr`` x ATR *through* the
    stop.  The child is shrunk or vetoed so both stay within configured
    percentages of equity.  A child is also vetoed when the aggregate stop
    is too close to its entry (< ``min_child_stop_atr`` x ATR, whipsaw) or
    already beyond it (born with a locked-profit stop -> meaningless R).

5.  NO SAME-BAR RE-ENTRY (cooldown), explicit warmup/silence accounting,
    validated inputs, position-aware adverse-first replay paths, full-data
    fingerprints, and end-of-window trades marked *censored* instead of
    being silently counted as ordinary closed trades.

The module is self-contained (stdlib + trade_mcp.indicators) and sends no
orders anywhere.  It is a research/paper engine: see
docs/CHAMPIONS-V2-AUDIT-FA.md for the full audit and for what still has to
be proven on real Alpari tick data before any live use.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any

from .indicators import adx as _adx_series
from .indicators import atr as _atr_series
from .indicators import ema as _ema_series

ENGINE_M5 = "M5_MOMENTUM_V2"
ENGINE_H1 = "H1_DONCHIAN50_V2"
BLOCKED_UTC_HOURS = (0, 1, 2, 3, 4, 5, 6, 21, 22, 23)


# --------------------------------------------------------------------------- config
@dataclass(frozen=True)
class ChampionsV2Config:
    """All knobs are explicit; invalid combinations raise at construction."""

    symbol: str = "XAUUSD_i"
    multiplier: float = 100.0  # USD per 1.00 price move per 1.00 lot (gold)
    contract_size: float = 100.0
    tick_size: float = 0.01
    leverage: float = 500.0
    initial_capital_usd: float = 1000.0

    # mother sizing
    sizing_mode: str = "risk"  # "risk" | "fixed" (fixed = clean attribution)
    risk_pct: float = 1.0  # user-year frontier favoured 1.0% over 1.5%
    fixed_lot: float = 0.05
    min_lot: float = 0.01
    max_lot: float = 0.10
    lot_step: float = 0.01
    dd_governor_pct: float = 12.0
    margin_cap_frac: float = 0.50

    # costs — modelled inside equity, per leg, from the start
    commission_per_lot: float = 7.0  # round-turn USD per lot, charged per leg
    swap_per_lot_per_day: float = 0.0  # set from your broker; nights are counted
    max_spread_usd: float = 0.40
    max_spread_frac_of_stop: float = 0.25

    # basket / children
    enable_children: bool = True
    max_children: int = 2  # mother + 2 children = "x3"; x10 was worse everywhere honest
    child_step_r: float = 1.0
    child_fracs: tuple[float, ...] = (1.0, 0.5, 0.35, 0.25, 0.2)
    min_add_interval_bars: int = 3
    pullback_atr: float = 0.35
    milestone_giveback_r: float = 0.35
    min_child_stop_atr: float = 0.35
    max_child_stop_r: float = 2.0
    lock_step_r: float = 0.25  # extra locked profit per child after the first
    max_basket_risk_pct: float = 2.0  # exact loss-at-stop after an add
    max_basket_stress_pct: float = 3.0  # loss if price gaps through the stop
    gap_atr: float = 0.5

    # mother filters (champion spec kept where evidence supported it)
    m15_adx_min: float = 18.0
    h1_adx_min: float = 20.0
    h1_adx_max: float | None = 35.0  # champion cap; inconclusive — configurable
    trail_arm_r: float = 0.8
    trail_buf_atr: float = 0.15
    m5_stop_cap_usd_001: float = 12.0
    h1_stop_cap_usd_001: float = 25.0
    min_h1_atr: float = 5.0
    cooldown_bars: int = 1
    blocked_hours: tuple[int, ...] = BLOCKED_UTC_HOURS

    enable_m5: bool = True
    enable_h1: bool = True

    def __post_init__(self) -> None:
        if self.sizing_mode not in ("risk", "fixed"):
            raise ValueError("sizing_mode must be 'risk' or 'fixed'")
        if not (0 < self.risk_pct <= 5.0):
            raise ValueError("risk_pct out of sane range (0, 5]")
        if self.max_children < 0:
            raise ValueError("max_children must be >= 0")
        if self.enable_children and len(self.child_fracs) < max(1, self.max_children):
            raise ValueError("child_fracs must cover max_children")
        if any(f <= 0 or f > 1.0 for f in self.child_fracs):
            raise ValueError("child fractions must be in (0, 1] (decay, never growth)")
        if self.child_step_r <= 0 or self.pullback_atr < 0:
            raise ValueError("child_step_r must be > 0 and pullback_atr >= 0")
        if self.min_add_interval_bars < 1:
            raise ValueError("min_add_interval_bars must be >= 1")
        if not (0 < self.max_basket_risk_pct <= 10.0):
            raise ValueError("max_basket_risk_pct out of sane range")
        if self.max_basket_stress_pct < self.max_basket_risk_pct:
            raise ValueError("stress cap must be >= stop-risk cap")
        if self.commission_per_lot < 0 or self.multiplier <= 0:
            raise ValueError("costs/multiplier invalid")


# --------------------------------------------------------------------------- data helpers
def validate_bars(bars: list[list[float]]) -> tuple[list[list[float]], dict[str, int]]:
    """Sort, de-duplicate and validate OHLCV bars. Nothing is silently mangled:
    every dropped row is counted in the returned diagnostics."""
    diag = {"dropped_invalid": 0, "dropped_duplicate": 0, "rows_in": len(bars)}
    clean: list[list[float]] = []
    seen: set[int] = set()
    for row in sorted(bars, key=lambda r: float(r[0])):
        try:
            ts, o, h, low, c = (float(row[i]) for i in range(5))
            v = float(row[5]) if len(row) > 5 else 0.0
        except (TypeError, ValueError, IndexError):
            diag["dropped_invalid"] += 1
            continue
        if not all(map(math.isfinite, (ts, o, h, low, c))) or ts <= 0 or min(o, h, low, c) <= 0:
            diag["dropped_invalid"] += 1
            continue
        if h < max(o, c) or low > min(o, c) or h < low:
            diag["dropped_invalid"] += 1
            continue
        key = int(ts)
        if key in seen:
            diag["dropped_duplicate"] += 1
            continue
        seen.add(key)
        clean.append([ts, o, h, low, c, v])
    diag["rows_out"] = len(clean)
    return clean, diag


def resample(bars: list[list[float]], period_seconds: int) -> list[list[float]]:
    """Aggregate sorted lower-TF bars.  The still-forming final bucket (its end
    is after the last input bar's close) is dropped — contexts stay causal."""
    if not bars:
        return []
    out: list[list[float]] = []
    cur: list[float] | None = None
    key: int | None = None
    for b in bars:
        k = int(b[0]) // period_seconds * period_seconds
        if k != key:
            if cur is not None:
                out.append(cur)
            cur = [float(k), b[1], b[2], b[3], b[4], b[5]]
            key = k
        else:
            assert cur is not None
            cur[2] = max(cur[2], b[2])
            cur[3] = min(cur[3], b[3])
            cur[4] = b[4]
            cur[5] += b[5]
    if cur is not None:
        last_close = float(bars[-1][0]) + _infer_period(bars)
        if key is not None and key + period_seconds <= last_close:
            out.append(cur)
    return out


def _infer_period(bars: list[list[float]]) -> int:
    diffs = [int(bars[i + 1][0] - bars[i][0]) for i in range(min(len(bars) - 1, 50))]
    diffs = [d for d in diffs if d > 0]
    return min(diffs) if diffs else 300


def validate_bars_and_spreads(
    bars: list[list[float]], spreads: list[float]
) -> tuple[list[list[float]], list[float], dict[str, int]]:
    """validate_bars + spreads re-aligned to the cleaned (sorted/deduped) bars."""
    if len(spreads) != len(bars):
        clean, diag = validate_bars(bars)
        return clean, [], diag
    pairs = sorted(zip(bars, spreads, strict=True), key=lambda p: float(p[0][0]))
    clean, diag = validate_bars([list(p[0]) for p in pairs])
    aligned: list[float] = []
    j = 0
    sorted_spreads = [float(p[1]) for p in pairs]
    sorted_ts = [int(float(p[0][0])) for p in pairs]
    for b in clean:
        ts = int(b[0])
        while j < len(sorted_ts) and sorted_ts[j] != ts:
            j += 1
        aligned.append(sorted_spreads[j] if j < len(sorted_spreads) else 0.0)
        j += 1
    return clean, aligned, diag


def _last_defined(series: list[float | None]) -> float | None:
    for v in reversed(series):
        if v is not None:
            return float(v)
    return None


def tf_context(bars: list[list[float]], period_seconds: int, at_ts: float) -> dict[str, Any] | None:
    """Causal HTF context: only bars whose CLOSE time is <= at_ts are used."""
    closed = [b for b in bars if float(b[0]) + period_seconds <= at_ts]
    if len(closed) < 30:
        return None
    closed = closed[-160:]  # recursive indicators have converged long before this
    closes = [b[4] for b in closed]
    highs = [b[2] for b in closed]
    lows = [b[3] for b in closed]
    ef = _last_defined(_ema_series(closes, 9))
    es = _last_defined(_ema_series(closes, 21))
    adx_vals, _, _ = _adx_series(highs, lows, closes, 14)
    adx_v = _last_defined(adx_vals)
    atr_v = _last_defined(_atr_series(highs, lows, closes, 14))
    if ef is None or es is None:
        return None
    return {"close": closes[-1], "ema_fast": ef, "ema_slow": es, "adx": adx_v, "atr": atr_v,
            "bars": len(closed)}


# --------------------------------------------------------------------------- basket
@dataclass
class Leg:
    leg_id: int
    role: str  # "mother" | "child"
    index: int  # 0 = mother, k = child k
    side: str
    volume: float
    entry: float
    opened_at: float
    entry_spread: float


@dataclass
class Basket:
    basket_id: int
    engine: str
    side: str
    legs: list[Leg]
    stop: float
    initial_stop_dist: float
    initial_risk_usd: float
    opened_at: float
    atr_ref: float = 0.0
    bars_held: int = 0
    bars_since_add: int = 10 ** 9
    children_born: int = 0
    trailed: bool = False
    peak_exit_px: float = 0.0  # best exit-side price seen (bid for buy, ask for sell)
    worst_exit_px: float = 0.0
    peak_since_add_px: float = 0.0
    pullback_seen: bool = False
    reaccel: bool = False
    impulse_mid: float | None = None
    best_bar_extreme: float = 0.0

    @property
    def total_volume(self) -> float:
        return round(sum(leg.volume for leg in self.legs), 10)

    @property
    def vwap(self) -> float:
        v = self.total_volume
        return sum(leg.entry * leg.volume for leg in self.legs) / v if v > 0 else 0.0

    @property
    def mother(self) -> Leg:
        return self.legs[0]

    def dir_sign(self) -> float:
        return 1.0 if self.side == "buy" else -1.0

    def gross_at(self, price: float, multiplier: float) -> float:
        """Honest gross: every leg marked at ITS OWN entry.  Always."""
        d = self.dir_sign()
        return sum(d * (price - leg.entry) * leg.volume for leg in self.legs) * multiplier

    def commission_total(self, cfg: ChampionsV2Config) -> float:
        return cfg.commission_per_lot * self.total_volume

    def net_at(self, price: float, cfg: ChampionsV2Config) -> float:
        return self.gross_at(price, cfg.multiplier) - self.commission_total(cfg)

    def loss_at_stop(self, cfg: ChampionsV2Config) -> float:
        return max(0.0, -self.net_at(self.stop, cfg))

    def stressed_loss(self, cfg: ChampionsV2Config) -> float:
        gap = cfg.gap_atr * max(self.atr_ref, cfg.tick_size)
        stressed = self.stop - self.dir_sign() * gap
        return max(0.0, -self.net_at(stressed, cfg))

    def peak_r(self) -> float:
        if self.initial_stop_dist <= 0:
            return 0.0
        d = self.dir_sign()
        return d * (self.peak_exit_px - self.mother.entry) / self.initial_stop_dist

    def mae_r(self) -> float:
        if self.initial_stop_dist <= 0:
            return 0.0
        d = self.dir_sign()
        return max(0.0, -d * (self.worst_exit_px - self.mother.entry) / self.initial_stop_dist)


# --------------------------------------------------------------------------- engine
class ChampionsV2Engine:
    """Bar+tick paper engine.  Feed closed M5 bars via on_bars and live quotes
    via on_tick.  One basket per mother engine.  ORDERS=0 by construction."""

    def __init__(self, cfg: ChampionsV2Config | None = None) -> None:
        self.cfg = cfg or ChampionsV2Config()
        self.baskets: dict[str, Basket] = {}
        self.closed_legs: list[dict[str, Any]] = []
        self.closed_baskets: list[dict[str, Any]] = []
        self.realized_net_usd = 0.0
        self.peak_equity_usd = self.cfg.initial_capital_usd
        self.max_dd_pct = 0.0
        self.silence: dict[str, int] = {}
        self._next_basket_id = 1
        self._next_leg_id = 1
        self._last_m5_ts = 0
        self._last_h1_close = 0
        self._bar_index = 0
        self._last_close_bar: dict[str, int] = {}
        self._m5_ctx_atr = 0.0

    # -- equity -------------------------------------------------------------
    def equity(self, bid: float = 0.0, ask: float = 0.0) -> float:
        eq = self.cfg.initial_capital_usd + self.realized_net_usd
        if bid > 0 and ask > 0:
            for b in self.baskets.values():
                ex = bid if b.side == "buy" else ask
                eq += b.net_at(ex, self.cfg)
        return eq

    def _silence(self, reason: str) -> None:
        self.silence[reason] = self.silence.get(reason, 0) + 1

    def _floor_lot(self, vol: float) -> float:
        step = self.cfg.lot_step
        return round(math.floor((vol + 1e-12) / step) * step, 2)

    # -- sizing ---------------------------------------------------------------
    def _mother_volume(self, stop_dist: float, price: float, bid: float, ask: float) -> float:
        cfg = self.cfg
        eq = self.equity(bid, ask)
        if eq <= 20.0 or stop_dist <= 0 or price <= 0:
            return 0.0
        if cfg.sizing_mode == "fixed":
            vol = self._floor_lot(cfg.fixed_lot)
        else:
            dd_pct = 0.0
            if self.peak_equity_usd > 0:
                dd_pct = 100.0 * max(0.0, self.peak_equity_usd - eq) / self.peak_equity_usd
            eff_risk = cfg.risk_pct * 0.5 if (cfg.dd_governor_pct > 0 and dd_pct >= cfg.dd_governor_pct) else cfg.risk_pct
            vol = self._floor_lot((eq * eff_risk / 100.0) / max(stop_dist * cfg.multiplier, 1e-9))
        vol = min(max(vol, cfg.min_lot), cfg.max_lot)
        # margin ceiling across the whole portfolio
        open_margin = sum(b.total_volume * cfg.contract_size * price / cfg.leverage for b in self.baskets.values())
        while vol >= cfg.min_lot and open_margin + vol * cfg.contract_size * price / cfg.leverage > eq * cfg.margin_cap_frac:
            vol = round(vol - cfg.lot_step, 2)
        return vol if vol >= cfg.min_lot else 0.0

    def _margin_ok(self, add_vol: float, price: float, bid: float, ask: float) -> bool:
        cfg = self.cfg
        eq = self.equity(bid, ask)
        if eq <= 20.0:
            return False
        used = sum(b.total_volume * cfg.contract_size * price / cfg.leverage for b in self.baskets.values())
        return used + add_vol * cfg.contract_size * price / cfg.leverage <= eq * cfg.margin_cap_frac

    # -- basket lifecycle -------------------------------------------------------
    def _open_basket(self, *, engine: str, side: str, entry_px: float, stop_dist: float,
                     ts: float, bid: float, ask: float, atr_ref: float,
                     impulse_mid: float | None) -> Basket | None:
        vol = self._mother_volume(stop_dist, entry_px, bid, ask)
        if vol <= 0:
            self._silence("sizing_blocked")
            return None
        leg = Leg(self._next_leg_id, "mother", 0, side, vol, round(entry_px, 4), float(ts),
                  round(max(0.0, ask - bid), 5))
        self._next_leg_id += 1
        stop = entry_px - stop_dist if side == "buy" else entry_px + stop_dist
        basket = Basket(
            basket_id=self._next_basket_id, engine=engine, side=side, legs=[leg],
            stop=round(stop, 4), initial_stop_dist=round(stop_dist, 4),
            initial_risk_usd=round(stop_dist * vol * self.cfg.multiplier, 4),
            opened_at=float(ts), atr_ref=atr_ref,
            peak_exit_px=round(bid if side == "buy" else ask, 4),
            worst_exit_px=round(bid if side == "buy" else ask, 4),
            peak_since_add_px=round(bid if side == "buy" else ask, 4),
            impulse_mid=impulse_mid, best_bar_extreme=round(entry_px, 4),
        )
        self._next_basket_id += 1
        self.baskets[engine] = basket
        return basket

    def close_basket(self, engine: str, *, exit_px: float, ts: float, reason: str,
                     censored: bool = False) -> dict[str, Any] | None:
        basket = self.baskets.pop(engine, None)
        if basket is None:
            return None
        cfg = self.cfg
        self._last_close_bar[engine] = self._bar_index
        nights = max(0, int((float(ts) - basket.opened_at) // 86400))
        leg_records = []
        for leg in basket.legs:
            gross = basket.dir_sign() * (exit_px - leg.entry) * leg.volume * cfg.multiplier
            comm = cfg.commission_per_lot * leg.volume
            swap = cfg.swap_per_lot_per_day * leg.volume * nights
            net = gross - comm - swap
            self.realized_net_usd = round(self.realized_net_usd + net, 4)
            rec = {
                "basket_id": basket.basket_id, "leg_id": leg.leg_id, "engine": engine,
                "role": leg.role, "leg_index": leg.index, "side": leg.side,
                "volume": leg.volume, "entry": leg.entry, "exit": round(exit_px, 4),
                "gross_usd": round(gross, 4), "commission_usd": round(comm, 4),
                "swap_usd": round(swap, 4), "net_pnl_usd": round(net, 4),
                "exit_reason": reason, "censored": censored,
                "opened_at": leg.opened_at, "closed_at": float(ts),
            }
            self.closed_legs.append(rec)
            leg_records.append(rec)
        summary = {
            "basket_id": basket.basket_id, "engine": engine, "side": basket.side,
            "legs_count": len(basket.legs), "children": basket.children_born,
            "total_volume": basket.total_volume, "vwap_entry": round(basket.vwap, 4),
            "gross_usd": round(sum(r["gross_usd"] for r in leg_records), 4),
            "commission_usd": round(sum(r["commission_usd"] for r in leg_records), 4),
            "swap_usd": round(sum(r["swap_usd"] for r in leg_records), 4),
            "net_pnl_usd": round(sum(r["net_pnl_usd"] for r in leg_records), 4),
            "initial_risk_usd": basket.initial_risk_usd,
            "basket_r": round(sum(r["net_pnl_usd"] for r in leg_records) / basket.initial_risk_usd, 4)
            if basket.initial_risk_usd > 0 else None,
            "mfe_r": round(basket.peak_r(), 4), "mae_r": round(basket.mae_r(), 4),
            "exit_reason": reason, "censored": censored,
            "opened_at": basket.opened_at, "closed_at": float(ts),
            "hold_seconds": round(max(0.0, float(ts) - basket.opened_at), 1),
        }
        self.closed_baskets.append(summary)
        eq = self.cfg.initial_capital_usd + self.realized_net_usd
        self.peak_equity_usd = max(self.peak_equity_usd, eq)
        if self.peak_equity_usd > 0:
            self.max_dd_pct = max(self.max_dd_pct,
                                  100.0 * (self.peak_equity_usd - eq) / self.peak_equity_usd)
        return summary

    def flatten_all(self, *, bid: float, ask: float, ts: float, reason: str = "flatten",
                    censored: bool = False) -> list[dict[str, Any]]:
        out = []
        for engine in list(self.baskets):
            b = self.baskets[engine]
            ex = bid if b.side == "buy" else ask
            rec = self.close_basket(engine, exit_px=ex, ts=ts, reason=reason, censored=censored)
            if rec:
                out.append(rec)
        return out

    # -- stop lock --------------------------------------------------------------
    def _lock_price(self, basket: Basket, target_profit_usd: float) -> float:
        """Stop price at which the basket's after-commission P&L equals target."""
        cfg = self.cfg
        unit = basket.total_volume * cfg.multiplier
        if unit <= 0:
            return basket.stop
        adj = (target_profit_usd + basket.commission_total(cfg)) / unit
        return basket.vwap + basket.dir_sign() * adj

    def _apply_lock(self, basket: Basket, *, market_exit_px: float) -> None:
        cfg = self.cfg
        if basket.children_born < 1:
            return
        target = 0.0 if basket.children_born == 1 else cfg.lock_step_r * (basket.children_born - 1) * basket.initial_risk_usd
        lock = self._lock_price(basket, target)
        # Only apply while the lock stays a safety margin away from the market;
        # a lock beyond the market would trigger instantly and lock nothing.
        safety = 0.05 * max(basket.atr_ref, cfg.tick_size)
        d = basket.dir_sign()
        applies = (d > 0 and lock < market_exit_px - safety and lock > basket.stop) or \
            (d < 0 and lock > market_exit_px + safety and lock < basket.stop)
        if applies:
            basket.stop = round(lock, 4)
            basket.trailed = True

    # -- children ---------------------------------------------------------------
    def _maybe_spawn_child(self, basket: Basket, *, bid: float, ask: float, ts: float) -> Leg | None:
        cfg = self.cfg
        if not cfg.enable_children or basket.children_born >= cfg.max_children:
            return None
        if bid <= 0 or ask <= 0:
            return None
        k = basket.children_born + 1
        d = basket.dir_sign()
        exit_px = bid if basket.side == "buy" else ask
        entry_px = ask if basket.side == "buy" else bid
        spread = max(0.0, ask - bid)

        # (a) price milestone, measured on the exit side in mother-R units
        milestone_r = k * cfg.child_step_r
        if basket.peak_r() < milestone_r - 1e-9:
            return None
        # (e) price still holds most of the milestone
        now_r = d * (exit_px - basket.mother.entry) / basket.initial_stop_dist if basket.initial_stop_dist > 0 else 0.0
        if now_r < milestone_r - cfg.milestone_giveback_r:
            return None
        # (b)+(c) pullback happened, then a re-acceleration bar closed
        if not (basket.pullback_seen and basket.reaccel):
            return None
        # (d) patience between adds
        if basket.bars_since_add < cfg.min_add_interval_bars:
            return None
        # child risk distance to the AGGREGATE stop (not an artificial own-1R)
        stop_dist_child = d * (entry_px - basket.stop)
        atr_ref = max(basket.atr_ref, cfg.tick_size)
        if stop_dist_child < cfg.min_child_stop_atr * atr_ref:
            self._silence("child_veto_stop_too_close_or_beyond_entry")
            return None
        if stop_dist_child > cfg.max_child_stop_r * basket.initial_stop_dist:
            self._silence("child_veto_stop_too_far")
            return None
        if spread > cfg.max_spread_usd or spread > cfg.max_spread_frac_of_stop * stop_dist_child:
            self._silence("child_veto_spread")
            return None

        # decaying size, then shrunk to the aggregate risk caps
        vol = self._floor_lot(basket.mother.volume * cfg.child_fracs[k - 1])
        eq = self.equity(bid, ask)
        if eq <= 20.0:
            return None
        while vol >= cfg.min_lot:
            trial_legs = [*basket.legs, Leg(-1, "child", k, basket.side, vol, entry_px, float(ts), spread)]
            trial = Basket(basket.basket_id, basket.engine, basket.side, trial_legs, basket.stop,
                           basket.initial_stop_dist, basket.initial_risk_usd, basket.opened_at,
                           atr_ref=basket.atr_ref)
            if trial.loss_at_stop(cfg) <= eq * cfg.max_basket_risk_pct / 100.0 and \
                    trial.stressed_loss(cfg) <= eq * cfg.max_basket_stress_pct / 100.0:
                break
            vol = round(vol - cfg.lot_step, 2)
        if vol < cfg.min_lot:
            self._silence("child_veto_risk_cap")
            return None
        if not self._margin_ok(vol, entry_px, bid, ask):
            self._silence("child_veto_margin")
            return None

        leg = Leg(self._next_leg_id, "child", k, basket.side, vol, round(entry_px, 4),
                  float(ts), round(spread, 5))
        self._next_leg_id += 1
        basket.legs.append(leg)
        basket.children_born = k
        basket.bars_since_add = 0
        basket.pullback_seen = False
        basket.reaccel = False
        basket.peak_since_add_px = exit_px
        self._apply_lock(basket, market_exit_px=exit_px)
        return leg

    def _track_excursion(self, basket: Basket, exit_px: float) -> None:
        cfg = self.cfg
        d = basket.dir_sign()
        if d > 0:
            basket.peak_exit_px = max(basket.peak_exit_px, exit_px)
            basket.worst_exit_px = min(basket.worst_exit_px, exit_px)
            basket.peak_since_add_px = max(basket.peak_since_add_px, exit_px)
            if basket.peak_since_add_px - exit_px >= cfg.pullback_atr * max(basket.atr_ref, cfg.tick_size):
                basket.pullback_seen = True
        else:
            basket.peak_exit_px = min(basket.peak_exit_px, exit_px)
            basket.worst_exit_px = max(basket.worst_exit_px, exit_px)
            basket.peak_since_add_px = min(basket.peak_since_add_px, exit_px)
            if exit_px - basket.peak_since_add_px >= cfg.pullback_atr * max(basket.atr_ref, cfg.tick_size):
                basket.pullback_seen = True

    # -- ticks --------------------------------------------------------------------
    def on_tick(self, *, bid: float, ask: float, ts: float) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        if bid <= 0 or ask <= 0 or ask < bid:
            return events
        for engine in list(self.baskets):
            basket = self.baskets.get(engine)
            if basket is None:
                continue
            exit_px = bid if basket.side == "buy" else ask
            self._track_excursion(basket, exit_px)
            hit = bid <= basket.stop if basket.side == "buy" else ask >= basket.stop
            if hit:
                reason = "trail_stop_hit" if basket.trailed else "stop_loss"
                rec = self.close_basket(engine, exit_px=exit_px, ts=ts, reason=reason)
                events.append({"type": "CLOSE", "basket": rec})
                continue
            leg = self._maybe_spawn_child(basket, bid=bid, ask=ask, ts=ts)
            if leg is not None:
                events.append({"type": "CHILD_OPEN", "engine": engine, "leg": asdict(leg)})
        return events

    # -- bars ---------------------------------------------------------------------
    def on_bars(self, *, m5_bars: list[list[float]], bid: float, ask: float,
                server_now_ts: float, warmup: bool = False) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        if bid <= 0 or ask <= 0:
            return events
        clean, _diag = validate_bars(m5_bars)
        closed = [b for b in clean if float(b[0]) + 300 <= server_now_ts + 1.0]
        closed = closed[-2500:]  # rolling window: ~8.7 days of M5, enough for H4 context
        if len(closed) < 40:
            self._silence("warmup_bars")
            return events
        last_ts = int(closed[-1][0])
        if last_ts <= self._last_m5_ts:
            return events
        self._last_m5_ts = last_ts
        self._bar_index += 1
        spread = max(0.0, ask - bid)

        m15 = resample(closed, 900)
        h1 = resample(closed, 3600)
        h4 = resample(h1, 14400)
        eval_ts = float(last_ts + 300)
        m5_atr = _last_defined(_atr_series([b[2] for b in closed[-60:]], [b[3] for b in closed[-60:]],
                                           [b[4] for b in closed[-60:]], 14))
        self._m5_ctx_atr = float(m5_atr or 0.0)
        ctx15 = tf_context(m15, 900, eval_ts)
        ctx1 = tf_context(h1, 3600, eval_ts)
        ctx4 = tf_context(h4, 14400, eval_ts)

        if self.cfg.enable_m5:
            events += self._process_m5(closed, ctx15, ctx1, ctx4, bid=bid, ask=ask,
                                       spread=spread, eval_ts=eval_ts,
                                       server_now_ts=server_now_ts, warmup=warmup)
        if self.cfg.enable_h1:
            events += self._process_h1(h1, bid=bid, ask=ask, spread=spread,
                                       server_now_ts=server_now_ts, warmup=warmup)
        return events

    # --- M5 mother ---------------------------------------------------------
    def _process_m5(self, closed, ctx15, ctx1, ctx4, *, bid, ask, spread, eval_ts,
                    server_now_ts, warmup) -> list[dict[str, Any]]:
        cfg = self.cfg
        events: list[dict[str, Any]] = []
        bar = closed[-1]
        o, h, low, c = bar[1], bar[2], bar[3], bar[4]
        atr_now = self._m5_ctx_atr or max(h - low, cfg.tick_size)
        basket = self.baskets.get(ENGINE_M5)

        if basket is not None:
            basket.bars_held += 1
            basket.bars_since_add += 1
            basket.atr_ref = atr_now
            exit_px = bid if basket.side == "buy" else ask
            self._track_excursion(basket, exit_px)
            # re-acceleration: directional close beyond the prior bar's extreme
            prev = closed[-2]
            if basket.side == "buy":
                basket.reaccel = c > o and c > prev[2]
            else:
                basket.reaccel = c < o and c < prev[3]
            # fast invalidation cut (kept: disabling it hurt in the lab)
            net_now = basket.net_at(exit_px, cfg)
            imp = basket.impulse_mid
            if (basket.bars_held <= 2 and net_now < 0 and imp is not None
                    and ((basket.side == "buy" and c < o and c < imp)
                         or (basket.side == "sell" and c > o and c > imp))):
                rec = self.close_basket(ENGINE_M5, exit_px=exit_px, ts=server_now_ts,
                                        reason="fast_invalidation_cut")
                events.append({"type": "CLOSE", "basket": rec})
                basket = None
            else:
                # monotonic bar-close trail, armed in basket-R
                if basket.initial_risk_usd > 0 and net_now >= cfg.trail_arm_r * basket.initial_risk_usd - 1e-9:
                    buf = cfg.trail_buf_atr * atr_now
                    if basket.side == "buy":
                        be = basket.mother.entry + max(cfg.tick_size, 0.05)
                        cand = min(c - cfg.tick_size, max(basket.stop, be, low - buf))
                        if cand > basket.stop:
                            basket.stop = round(cand, 4)
                            basket.trailed = True
                    else:
                        be = basket.mother.entry - max(cfg.tick_size, 0.05)
                        cand = max(c + spread + cfg.tick_size, min(basket.stop, be, h + spread + buf))
                        if cand < basket.stop:
                            basket.stop = round(cand, 4)
                            basket.trailed = True
                self._apply_lock(basket, market_exit_px=exit_px)
                leg = self._maybe_spawn_child(basket, bid=bid, ask=ask, ts=server_now_ts)
                if leg is not None:
                    events.append({"type": "CHILD_OPEN", "engine": ENGINE_M5, "leg": asdict(leg)})

        if basket is not None or ENGINE_M5 in self.baskets:
            return events
        # ---- entry ------------------------------------------------------------
        if warmup:
            self._silence("warmup")
            return events
        if self._bar_index - self._last_close_bar.get(ENGINE_M5, -10 ** 9) <= cfg.cooldown_bars:
            self._silence("cooldown")
            return events
        hour = int(eval_ts // 3600) % 24
        if hour in cfg.blocked_hours:
            self._silence("blocked_hour")
            return events
        sig = self._impulse_signal(closed, atr_now, spread)
        if sig is None:
            self._silence("no_signal")
            return events
        ok, why = self._htf_allows(sig["side"], ctx15, ctx1, ctx4)
        if not ok:
            self._silence(f"htf_{why}")
            return events
        side = sig["side"]
        entry_px = ask if side == "buy" else bid
        stop_dist = self._m5_stop_dist(sig, entry_px, spread)
        if spread > cfg.max_spread_usd or spread > cfg.max_spread_frac_of_stop * stop_dist:
            self._silence("spread_gate")
            return events
        basket = self._open_basket(engine=ENGINE_M5, side=side, entry_px=entry_px,
                                   stop_dist=stop_dist, ts=server_now_ts, bid=bid, ask=ask,
                                   atr_ref=atr_now, impulse_mid=sig["impulse_mid"])
        if basket is not None:
            events.append({"type": "OPEN", "engine": ENGINE_M5, "basket_id": basket.basket_id})
        return events

    def _impulse_signal(self, closed, atr_now: float, spread: float) -> dict[str, Any] | None:
        if len(closed) < 20 or atr_now <= 0:
            return None
        b = closed[-1]
        o, h, low, c = b[1], b[2], b[3], b[4]
        rng = h - low
        body = abs(c - o)
        if rng <= 0 or body <= 0:
            return None
        if not (1.25 * atr_now <= rng <= 3.0 * atr_now):
            return None
        side = "buy" if c > o else ("sell" if c < o else None)
        if side is None:
            return None
        close_pos = (c - low) / rng if side == "buy" else (h - c) / rng
        if body / rng < 0.60 or close_pos < 0.72:
            return None
        if spread > 0 and spread > rng * 0.22:
            return None
        prev_closes = [x[4] for x in closed[-4:-1]]
        if side == "buy" and c <= max(prev_closes):
            return None
        if side == "sell" and c >= min(prev_closes):
            return None
        return {"side": side, "impulse_low": low, "impulse_high": h, "impulse_range": rng,
                "impulse_mid": (o + c) / 2.0, "atr": atr_now}

    def _m5_stop_dist(self, sig: dict[str, Any], entry_px: float, spread: float) -> float:
        cfg = self.cfg
        atr_v = float(sig["atr"])
        if sig["side"] == "buy":
            struct = max(entry_px - sig["impulse_low"], sig["impulse_range"] * 0.85, atr_v * 1.1)
        else:
            struct = max(sig["impulse_high"] + spread - entry_px, sig["impulse_range"] * 0.85, atr_v * 1.1)
        max_dist = cfg.m5_stop_cap_usd_001 / max(0.01 * cfg.multiplier, 1e-9)
        min_dist = max(spread * 2.5, cfg.tick_size)
        return round(min(max(struct, min_dist), max_dist), 4)

    def _htf_allows(self, side: str, ctx15, ctx1, ctx4) -> tuple[bool, str]:
        cfg = self.cfg
        if ctx15 is None or ctx15.get("adx") is None:
            return False, "m15_unavailable"
        if ctx15["adx"] < cfg.m15_adx_min:
            return False, "m15_low_adx"
        if side == "buy" and not (ctx15["close"] >= ctx15["ema_fast"] >= ctx15["ema_slow"]):
            return False, "m15_bias"
        if side == "sell" and not (ctx15["close"] <= ctx15["ema_fast"] <= ctx15["ema_slow"]):
            return False, "m15_bias"
        if ctx1 is None or ctx1.get("adx") is None:
            return False, "h1_unavailable"
        if ctx1["adx"] < cfg.h1_adx_min:
            return False, "h1_low_adx"
        if cfg.h1_adx_max is not None and ctx1["adx"] > cfg.h1_adx_max:
            return False, "h1_high_adx"
        if side == "buy" and ctx1["close"] < ctx1["ema_slow"]:
            return False, "h1_bias"
        if side == "sell" and ctx1["close"] > ctx1["ema_slow"]:
            return False, "h1_bias"
        if ctx4 is None:
            return False, "h4_unavailable"
        if side == "buy" and ctx4["ema_fast"] < ctx4["ema_slow"]:
            return False, "h4_bias"
        if side == "sell" and ctx4["ema_fast"] > ctx4["ema_slow"]:
            return False, "h4_bias"
        return True, "ok"

    # --- H1 mother -----------------------------------------------------------
    def _process_h1(self, h1, *, bid, ask, spread, server_now_ts, warmup) -> list[dict[str, Any]]:
        cfg = self.cfg
        events: list[dict[str, Any]] = []
        if len(h1) < 55:
            self._silence("warmup_h1")
            return events
        last_close = int(h1[-1][0]) + 3600
        if last_close <= self._last_h1_close:
            return events
        self._last_h1_close = last_close
        bar = h1[-1]
        eval_ts = float(last_close)
        atr_v = _last_defined(_atr_series([b[2] for b in h1[-70:]], [b[3] for b in h1[-70:]],
                                          [b[4] for b in h1[-70:]], 14))
        atr_now = float(atr_v or 0.0)
        basket = self.baskets.get(ENGINE_H1)

        if basket is not None:
            basket.bars_held += 1
            basket.bars_since_add += 1
            if atr_now > 0:
                basket.atr_ref = atr_now
            exit_px = bid if basket.side == "buy" else ask
            self._track_excursion(basket, exit_px)
            prev = h1[-2]
            basket.reaccel = (bar[4] > bar[1] and bar[4] > prev[2]) if basket.side == "buy" \
                else (bar[4] < bar[1] and bar[4] < prev[3])
            win20 = h1[-21:-1]
            dc_lo = min(x[3] for x in win20)
            dc_hi = max(x[2] for x in win20)
            closed_now = False
            if basket.bars_held >= 100:
                rec = self.close_basket(ENGINE_H1, exit_px=exit_px, ts=server_now_ts,
                                        reason="max_100_h1_bars")
                events.append({"type": "CLOSE", "basket": rec})
                closed_now = True
            elif (basket.side == "buy" and bar[4] < dc_lo) or (basket.side == "sell" and bar[4] > dc_hi):
                rec = self.close_basket(ENGINE_H1, exit_px=exit_px, ts=server_now_ts,
                                        reason="donchian20_exit")
                events.append({"type": "CLOSE", "basket": rec})
                closed_now = True
            else:
                sdist = basket.initial_stop_dist
                if basket.side == "buy":
                    basket.best_bar_extreme = max(basket.best_bar_extreme, bar[2])
                    if atr_now > 0 and (bar[4] - basket.mother.entry) >= 1.5 * sdist:
                        cand = max(basket.stop, basket.mother.entry, basket.best_bar_extreme - 2.5 * atr_now)
                        if cand > basket.stop:
                            basket.stop = round(cand, 4)
                            basket.trailed = True
                else:
                    basket.best_bar_extreme = min(basket.best_bar_extreme, bar[3]) if basket.best_bar_extreme else bar[3]
                    if atr_now > 0 and (basket.mother.entry - (bar[4] + spread)) >= 1.5 * sdist:
                        cand = min(basket.stop, basket.mother.entry, basket.best_bar_extreme + spread + 2.5 * atr_now)
                        if cand < basket.stop:
                            basket.stop = round(cand, 4)
                            basket.trailed = True
                self._apply_lock(basket, market_exit_px=exit_px)
                leg = self._maybe_spawn_child(basket, bid=bid, ask=ask, ts=server_now_ts)
                if leg is not None:
                    events.append({"type": "CHILD_OPEN", "engine": ENGINE_H1, "leg": asdict(leg)})
            if closed_now:
                basket = None

        if basket is not None:
            return events
        if warmup:
            self._silence("warmup")
            return events
        if self._bar_index - self._last_close_bar.get(ENGINE_H1, -10 ** 9) <= cfg.cooldown_bars:
            self._silence("cooldown")
            return events
        hour = int(eval_ts // 3600) % 24
        if not (8 <= hour < 16):
            self._silence("h1_outside_london")
            return events
        if atr_now < cfg.min_h1_atr:
            self._silence("h1_low_atr")
            return events
        win50 = h1[-51:-1]
        dc50_hi = max(x[2] for x in win50)
        dc50_lo = min(x[3] for x in win50)
        side = "buy" if bar[4] > dc50_hi else ("sell" if bar[4] < dc50_lo else None)
        if side is None:
            self._silence("h1_inside_dc50")
            return events
        if spread > cfg.max_spread_usd:
            self._silence("spread_gate")
            return events
        entry_px = ask if side == "buy" else bid
        max_sdist = cfg.h1_stop_cap_usd_001 / max(0.01 * cfg.multiplier, 1e-9)
        sdist = round(min(max(2.5 * atr_now, spread * 4.0), max_sdist), 4)
        basket = self._open_basket(engine=ENGINE_H1, side=side, entry_px=entry_px,
                                   stop_dist=sdist, ts=server_now_ts, bid=bid, ask=ask,
                                   atr_ref=atr_now, impulse_mid=None)
        if basket is not None:
            basket.best_bar_extreme = entry_px
            events.append({"type": "OPEN", "engine": ENGINE_H1, "basket_id": basket.basket_id})
        return events

    # -- summary ------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        live = [b for b in self.closed_baskets if not b["censored"]]
        cens = [b for b in self.closed_baskets if b["censored"]]
        pnls = [b["net_pnl_usd"] for b in live]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p <= 0]
        gp, gl = sum(wins), abs(sum(losses))
        eq = self.cfg.initial_capital_usd
        peak = eq
        dd_usd = 0.0
        for b in live:  # already in close order
            eq += b["net_pnl_usd"]
            peak = max(peak, eq)
            dd_usd = max(dd_usd, peak - eq)
        return {
            "symbol": self.cfg.symbol, "paper_only": True, "orders_submitted": 0,
            "baskets": len(live), "censored_baskets": len(cens),
            "legs": len([leg for leg in self.closed_legs if not leg["censored"]]),
            "net_usd": round(sum(pnls), 2),
            "censored_net_usd": round(sum(b["net_pnl_usd"] for b in cens), 2),
            "pf": round(gp / gl, 3) if gl > 0 else (99.0 if gp > 0 else None),
            "win_rate_pct": round(100.0 * len(wins) / len(live), 2) if live else None,
            "max_dd_usd": round(dd_usd, 2),
            "max_dd_pct": round(self.max_dd_pct, 2),
            "expectancy_r": round(sum(b["basket_r"] for b in live if b["basket_r"] is not None) / len(live), 4)
            if live else None,
            "realized_net_usd": round(self.realized_net_usd, 2),
            "silence": dict(sorted(self.silence.items(), key=lambda kv: -kv[1])),
        }


# --------------------------------------------------------------------------- replay
def data_fingerprint(bars: list[list[float]], spreads: list[float], cfg: ChampionsV2Config) -> str:
    """Hash of the FULL input + config (the old fingerprint hashed only the
    first/last bars and five spreads, so mid-file changes were invisible)."""
    h = hashlib.sha256()
    h.update(json.dumps(bars, separators=(",", ":")).encode())
    h.update(json.dumps([round(s, 6) for s in spreads], separators=(",", ":")).encode())
    h.update(json.dumps(asdict(cfg), sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


def run_replay(m5_bars: list[list[float]], spreads: list[float], *,
               cfg: ChampionsV2Config | None = None, warmup_bars: int = 0,
               path: str = "adverse") -> dict[str, Any]:
    """Deterministic M5-bar replay.

    Intrabar path uses four quotes (O, extreme, extreme, C).  With
    ``path='adverse'`` the adverse extreme is visited first *relative to the
    open basket's side* (long: low first; short: high first; flat: against
    the bar's own direction) — the old harness ordered extremes by bar
    direction only, which silently gave half the trades a favourable path.
    Warmup bars build HTF context with entries disabled.
    """
    cfg = cfg or ChampionsV2Config()
    clean, spreads, diag = validate_bars_and_spreads(m5_bars, spreads)
    if not spreads:
        spreads = [cfg.max_spread_usd] * len(clean)
    eng = ChampionsV2Engine(cfg)
    n_warm = max(0, min(warmup_bars, len(clean)))
    for i, bar in enumerate(clean):
        ts = float(bar[0])
        sp = spreads[i] if i < len(spreads) else cfg.max_spread_usd
        o, h, low, c = bar[1], bar[2], bar[3], bar[4]
        window = clean[max(0, i + 1 - 2500): i + 1]
        if i < n_warm:
            eng.on_bars(m5_bars=window, bid=c, ask=c + sp,
                        server_now_ts=ts + 300, warmup=True)
            continue
        if path == "favorable":
            seq = [o, h, low, c] if c >= o else [o, low, h, c]
        else:  # adverse-first, position aware
            sides = {b.side for b in eng.baskets.values()}
            if "buy" in sides:
                seq = [o, low, h, c]
            elif "sell" in sides:
                seq = [o, h, low, c]
            else:
                seq = [o, low, h, c] if c >= o else [o, h, low, c]
        for k, px in enumerate(seq):
            eng.on_tick(bid=px, ask=px + sp, ts=ts + (60, 150, 240, 299)[k])
        eng.on_bars(m5_bars=window, bid=c, ask=c + sp, server_now_ts=ts + 300)
    if clean:
        last = clean[-1]
        sp = spreads[-1] if spreads else cfg.max_spread_usd
        eng.flatten_all(bid=last[4], ask=last[4] + sp, ts=float(last[0] + 300),
                        reason="replay_end", censored=True)
    return {
        "fingerprint": data_fingerprint(clean, spreads, cfg),
        "diagnostics": diag,
        "summary": eng.summary(),
        "baskets": eng.closed_baskets,
        "legs": eng.closed_legs,
    }
