"""Observation only, for an isolated native V5 M5-hybrid shadow process. No broker API.

M5 computes a real side before its mutex. The three flat/pending engines, instead,
are given a rolling two-second cooldown *before* they run their detectors. For those
we probe one native dispatch on a disposable flat engine, never a second timeline.
A counterfactual pending intent is not a fill. Z has no such mutex.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import asdict

from trade_mcp.all_weather_paper import AllWeatherPaperSuite
from trade_mcp.fast_snap_engines import FastSnapEngine
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine
from trade_mcp.native_observation import MODELS, identity, observer
from trade_mcp.s1_impulse_audit import PullbackDipEngine
from trade_mcp.s1_velocity_surfer import S1VelocitySurferEngine

FLAT = (FastSnapEngine, S1VelocitySurferEngine, PullbackDipEngine)


def pending(e):
    return getattr(e, "pending_order", getattr(e, "pending", None))


def entry(p):
    return p and p["kind"] in ("entry", "open")


class NativeTrace:
    def __init__(self, router, symbol):
        if router.wave_model not in MODELS or router.engine_version != "v5":
            raise ValueError("only the native V5 M5 hybrids are in the protocol")
        self.router = router
        self.symbol = symbol
        self.gold = isinstance(router, AllWeatherPaperSuite)
        self.suite = router if self.gold else router.suite
        self.unit = self.suite._multiplier if self.gold else router.usd_per_price_unit
        self.seq = 0
        self.counts = Counter()
        self.intrinsic = {}
        self.mask = {}
        self.queued = {}

    def engines(self):
        engines = dict(self.suite.engines)
        if not self.gold and self.router.m5_engine is not None:
            e = self.router.m5_engine
            engines[e.cfg.name] = e
        return engines

    def config(self):
        r = self.router
        return {
            "venue": "GOLD_SHADOW" if self.gold else "PAPER",
            "model": r.wave_model,
            "version": r.engine_version,
            "risk_mult": r.risk_multiplier,
            "m5_risk_mult": getattr(r, "m5_risk_multiplier", None),
            "lot_scale": getattr(r, "lot_scale", 1),
            "price_scale": getattr(r, "price_scale", 1),
            "native_usd_per_unit": self.unit,
            "freeze_sec": r.stale_freeze_sec,
            "reopen_sec": r.reopen_warmup_sec,
            "teleport_sec": r.teleport_cooldown_sec,
            "teleport_jump": r.max_single_tick_jump_price
            if self.gold
            else r.max_single_tick_jump_norm,
            "engines": {name: asdict(e.cfg) for name, e in self.engines().items()},
        }

    def parents(self):
        out = []
        for name, e in self.engines().items():
            b = e.basket
            if b is None:
                continue
            native = self.gold or isinstance(e, M5CandleTrendEngine)
            ps = 1 if native else self.router.price_scale
            ls = 1 if native else self.router.lot_scale
            side = b["side"]
            sign = 1 if side == "buy" else -1
            avg, vol = b["avg_entry"] * ps, b["total_volume"] * ls
            banked = b.get("banked_pnl_usd", 0)
            mark = self.bid if sign == 1 else self.ask
            out.append(
                {
                    "id": identity(name, b),
                    "engine": name,
                    "wave": b["wave_id"],
                    "side": side,
                    "opened_at": b["opened_at"],
                    "avg": avg,
                    "vol": vol,
                    "stop": b["stop"] * ps,
                    "legs": len(b.get("legs", [1])),
                    "partial": bool(b.get("partial_taken")),
                    "banked": banked,
                    "mark": mark,
                    "native_gross": banked + sign * (mark - avg) * vol * self.unit,
                }
            )
        return out

    def guards(self):
        return {
            "frozen": self.router._is_frozen,
            "reopen_until": self.router._reopen_block_until,
            "teleport_until": self.router._teleport_block_until,
        }

    def decision(self, name, side, status, reasons, *, parents=None, **details):
        e = self.suite.engines.get(name)
        if status == "occupancy" and isinstance(e, (S1VelocitySurferEngine, PullbackDipEngine)):
            # Both engines recheck spread at the delayed native fill. VSNAP does not.
            details["fill_spread_cap"] = e.cfg.max_spread_price * getattr(
                self.router, "price_scale", 1
            )
        self.decisions.append(
            {
                "index": len(self.decisions),
                "source": name,
                "side": side,
                "status": status,
                "reasons": reasons,
                "parents": self.parents() if parents is None else parents,
                **details,
            }
        )

    def m5_candidate(self, e, side, trigger, bar, external, atr, spread, ctx):
        # Called at the mutex, not on every candle and not after a protective exit.
        occupied = (["own_open"] if e.basket is not None else []) + (
            ["sibling_open"] if external else []
        )
        dist = e._entry_stop_distance(atr, spread)
        lot = e._entry_lot(dist)
        other = []
        if self.ts < e.cooldown_until:
            other.append("cooldown")
        if veto := e._m1_entry_veto(side, ctx):
            other.append(veto)
        if lot is None:
            other.append("size_risk")
        if e.cfg.entry_guard is not None:
            other.append("custom_guard_not_probed")
        self.decision(
            e.cfg.name,
            side,
            "veto" if other else "occupancy" if occupied else "candidate",
            occupied + other,
            trigger=trigger,
            bar=bar[0],
            ohlc=bar[1:],
            atr=atr,
            lot=lot,
            stop_dist=dist,
            ready_ts=self.ts,
            cooldown_until=e.cooldown_until,
        )

    def before_engine(self, name, e, bid, ask, ctx):
        self.old_pending = pending(e)
        if e.basket is not None and not isinstance(e, M5CandleTrendEngine):
            self.counts["own_basket_management_dispatches"] += 1
        self.at_boundary = (
            self.parents() if self.start_ids or self.suite._has_open_position() else []
        )
        if not (
            isinstance(e, FLAT)
            and self.holder
            and e.basket is None
            and self.old_pending is None
            and e.cooldown_until >= self.ts + 2.0
        ):
            return
        # Gold dispatches M5 before SHOCK10: the holder that caused the block can already
        # have closed. Never attach its residual two seconds of cooldown to another wave.
        present = any(p["id"] == self.holder for p in self.at_boundary)
        self.counts["flat_ticks_probed"] += 1
        # Only ever clone a FLAT, non-pending engine. Prior finalized waves are irrelevant
        # to all three detectors and can span days; do not copy growing history per tick.
        memo = {id(e.waves_closed): []}
        # These HTF rings store only immutable numeric tuples; isolate their *containers*
        # (on_tick can clear/append) without walking ~4,000 frozen samples per held tick.
        # Mutable in-progress bars, the S1 range buckets, metrics and configs are deep-copied.
        if isinstance(e, (PullbackDipEngine, FastSnapEngine)):
            for buf in (e._sec_hist, e._min_hist, e._htf_seed):
                memo[id(buf)] = buf.copy()
        twin = deepcopy(e, memo)
        twin.cooldown_until = 0.0
        args = {"ts": self.ts, "bid": bid, "ask": ask}
        if not isinstance(e, FastSnapEngine):
            args["m1_context"] = ctx
        twin.on_tick(**args)
        p = pending(twin)
        if not entry(p):
            self.counts["flat_probe_no_pending"] += 1
            for k, v in vars(twin).items():
                if k.startswith("signals_blocked_") and v > getattr(e, k):
                    self.counts[f"{name}:{k}"] += 1
            return
        g = self.guards()
        reasons = ["sibling_cooldown"]
        if not present:
            reasons.append("holder_already_closed")
        if (
            self.ts < max(self.intrinsic.get(name, 0), g["reopen_until"], g["teleport_until"])
            or e.cooldown_until > self.ts + 2.0
        ):
            reasons.append("independent_cooldown")
        if name == "SHOCK10_DYN_RUN" and self.suite.fast_shock_engine.basket is not None:
            reasons.append("vsnap_coordination")
        self.decision(
            name,
            p["side"],
            "occupancy" if len(reasons) == 1 else "veto",
            reasons,
            parents=self.at_boundary,
            ready_ts=p["fill_ts"],
            stage="would_queue_not_filled",
            intent_engine_space=dict(p),
            cooldown_until=e.cooldown_until,
            independent_until=self.intrinsic.get(name, 0),
        )

    def coordinated_veto(self, name, p):
        # The *actual* SHOCK10 engine queued this; the suite is about to discard it.
        self.decision(
            name,
            p["side"],
            "occupancy",
            ["vsnap_coordination"],
            parents=self.at_boundary,
            ready_ts=p["fill_ts"],
            stage="queued_then_cancelled",
            intent_engine_space=dict(p),
        )

    def after_engine(self, name, e, evs):
        p = pending(e)
        old = self.queued.get(name)
        fill = next((ev for ev in evs if ev["type"] == "OPEN_L1"), None)
        if old is not None and p is not old[0]:
            if not fill:
                reasons = ["pending_dropped_without_fill"]
                if self.ts < max(
                    self.router._teleport_block_until,
                    self.router._reopen_block_until,
                    getattr(e, "_teleport_block_until", 0),
                ):
                    reasons = ["jump_or_reopen_window"]
                elif (
                    isinstance(e, (S1VelocitySurferEngine, PullbackDipEngine))
                    and self.ts >= old[0]["fill_ts"]
                    and e.last_metrics.get("spread", 0) > e.cfg.max_spread_price
                ):
                    reasons = ["fill_spread"]
                self.decision(
                    name,
                    old[0]["side"],
                    "not_filled",
                    reasons,
                    parents=self.at_boundary,
                    queued_at=old[1],
                    ready_ts=old[0]["fill_ts"],
                )
            self.queued.pop(name)
        if p is not self.old_pending and entry(p):
            self.queued[name] = (p, [self.seq, len(self.decisions)])
            self.decision(
                name,
                p["side"],
                "pending",
                [],
                parents=self.at_boundary,
                ready_ts=p["fill_ts"],
                stage="native_queue_not_filled",
                intent_engine_space=dict(p),
            )
        for ev in evs:
            if ev["type"] == "OPEN_L1" and not isinstance(e, M5CandleTrendEngine):
                self.decision(
                    name,
                    ev["side"],
                    "admitted",
                    [],
                    parents=self.at_boundary,
                    ready_ts=self.ts,
                    stage="native_fill",
                    wave=ev["wave_id"],
                    queued_at=old[1] if old is not None else None,
                )
            if ev["type"] == "CLOSE_ALL" and isinstance(e, FLAT):
                self.intrinsic[name] = e.cooldown_until
                self.mask.pop(name, None)
        # Remember *only* the router's +2 assignment, not a post-loss cooldown.
        if isinstance(e, FLAT) and self.holder and e.cooldown_until == self.ts + 2.0 and not evs:
            self.mask[name] = (e, e.cooldown_until)

    def step(self, ts, receipt, bid, ask, ctx):
        """Dispatch exactly once. Return original native events and optional sparse research frame."""
        self.seq += 1
        self.ts, self.bid, self.ask = ts, bid, ask
        pre = self.parents()
        self.start_ids = [p["id"] for p in pre]
        self.holder = next((p["id"] for p in pre if p["engine"].startswith("M5_")), None)
        self.decisions = []
        for name, e in self.suite.engines.items():
            if isinstance(e, FLAT):
                old = self.mask.get(name)
                if old is None or old[0] is not e or old[1] != e.cooldown_until:
                    self.intrinsic[name] = e.cooldown_until
                    self.mask.pop(name, None)
        token = observer.set(self)
        try:
            evs = self.router.on_tick(ts=ts, bid=bid, ask=ask, m1_context=ctx)
        finally:
            observer.reset(token)
        m5 = self.suite.m5_trend_engine if self.gold else self.router.m5_engine
        closed_bars = len(m5._bars) if m5 is not None else None
        if m5 is not None:
            self.counts["m5_cold_ticks"] += (
                closed_bars < max(m5.cfg.ema_slow, m5.cfg.atr_len + 2) or not m5._atr
            )
        self.counts["teleport_triggers"] = self.router.teleport_blocks
        self.counts["reopen_resets"] = self.router.reopen_resets
        self.counts["ticks"] += 1
        self.counts["held_ticks"] += bool(pre)
        self.counts["frozen_ticks"] += self.router._is_frozen
        # An outer guard can cancel a queue AND return without dispatching the suite.
        for name, (request, origin) in list(self.queued.items()):
            if pending(self.suite.engines[name]) is not request:
                self.decision(
                    name,
                    request["side"],
                    "not_filled",
                    ["outer_guard_or_reset"],
                    queued_at=origin,
                    ready_ts=request["fill_ts"],
                )
                del self.queued[name]
        self.counts["guard_window_ticks"] += self.ts < max(
            self.router._reopen_block_until, self.router._teleport_block_until
        )
        if not (pre or evs or self.decisions):
            return evs, None
        for d in self.decisions:
            if (
                d["source"].startswith("M5_")
                and not any(r in ("sibling_open", "own_open") for r in d["reasons"])
                and any(ev["type"] == "OPEN_L1" and ev["engine"] == d["source"] for ev in evs)
            ):
                d["status"] = "admitted"
                d["reasons"] = []
        return evs, {
            "kind": "frame",
            "symbol": self.symbol,
            "seq": self.seq,
            "ts": ts,
            "utc": receipt,
            "bid": bid,
            "ask": ask,
            "m1": dict(ctx),
            "guards": self.guards(),
            "m5_closed_bars": closed_bars,
            "before": self.start_ids,
            "parents": self.parents(),
            "decisions": self.decisions,
            "events": evs,
        }
