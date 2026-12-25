#!/usr/bin/env python3
"""Incremental, strictly causal FROZEN_V2 Arm A/B engine for live paper trading.

Mirrors ``trade_mcp.v2_prereg_engine.run_frozen_v2_engine`` tick-for-tick on a
1-second ``(ts, bid, ask)`` stream, emitting executable order events instead of
only recording closed-leg statistics.  No config drift: all constants are
imported from the frozen, hash-locked ``v2_prereg_engine`` (``HASH_V2``).

Warm-up requirement: ``GS`` windows are tick-indexed, so ``ready`` becomes True
only after ``2064`` 1-second ticks (first valid ``gs_arr`` index ``2063`` plus
one).  Until then the engine only observes; it never emits a leg.
"""

from __future__ import annotations

import random
import statistics
from collections import defaultdict, deque
from datetime import datetime, timezone
from typing import Any

from trade_mcp.v2_prereg_engine import (
    COST_USD_PER_LOT,
    EXPECTED_HASH_V2,
    FROZEN_V2,
    GS,
    HASH_V2,
    PIP,
    USD_PIP_LOT,
    _admit,
)

if HASH_V2 != EXPECTED_HASH_V2:  # pragma: no cover - lock self-check
    raise RuntimeError(f"[ABORT v2] config hash drift: {HASH_V2}")

WARMUP_TICKS = (GS["ma1_win"] - 1 + GS["lb1"] + GS["avg_n"] - 1) + GS["sum_len"]


class FrozenV2Live:
    """Causal streaming twin of the frozen batch engine.

    ``on_tick(ts, bid, ask)`` returns a list of event dicts:
      * ``{"type": "OPEN_LEG", "leg_ticket", "side", "volume", "price", "ts", "basket_id"}``
      * ``{"type": "CLOSE_LEG", "leg_ticket", "side", "volume", "price", "ts",
           "basket_id", "reason"}`` (one per leg of a closed basket)
      * ``{"type": "FLAG", "text"}``
      * ``{"type": "HALT", "verdict", "ts"}``
    ``flush()`` closes any still-open baskets with ``END_OF_DATA``.
    """

    def __init__(self, arm: str = "A", lot: float = 0.01,
                 mc_float_dd_q99: float = 4330.0) -> None:
        if arm not in ("A", "B"):
            raise ValueError("arm must be 'A' or 'B'")
        self.arm = arm
        self.lot = float(lot)
        self.config_hash = HASH_V2
        self.mc_float_dd_q99 = float(mc_float_dd_q99)
        self.gov = FROZEN_V2["gov"]

        self.i = 0
        self.verdict = "RUNNING"
        self.kill_time: int | None = None
        self.halted = False
        self.last_tick_t: int | None = None
        self.flags: list[str] = []
        self.gate_reasons: dict[str, int] = defaultdict(int)
        self.close_reasons: dict[str, int] = defaultdict(int)

        # Tick-indexed GS rolling windows.
        self._ma1_q: deque[float] = deque(maxlen=GS["ma1_win"])
        self._ma2_q: deque[float] = deque(maxlen=GS["ma2_win"] + GS["lb2"])
        self._ma1_prev: deque[float] = deque(maxlen=GS["lb1"])
        self._grad_q: deque[float] = deque(maxlen=GS["avg_n"])
        self._gavg_q: deque[float] = deque(maxlen=GS["sum_len"])
        self.armed_dir = 0
        self.armed_idx = -1
        self.pending: deque[tuple[int, str, float, float]] = deque()

        # Closed-H1 trend state (mirrors _h1_trend_causal's first-mid-per-minute).
        self._cur_hour: int | None = None
        self._last_minute_first_mid: float | None = None
        self._cur_minute: int | None = None
        self._h1_closes: list[float] = []
        self._h1_bar_closes: list[int] = []
        self._ema = 0.0
        self.trend = "FLAT"

        # Basket / leg state.
        self.ticket_seq = 0
        self.basket_seq = 0
        self.n_baskets = 0
        self.n_legs_closed = 0
        self.closed_pnl = 0.0
        self.gp_legs = 0.0
        self.gl_legs = 0.0
        self.peak = 0.0
        self.maxdd = 0.0
        self.worst_float_open = 0.0
        self.max_concurrent = 0
        self.baskets: dict[str, dict[str, Any]] = {}
        self.legs_by_ticket: dict[int, dict[str, Any]] = {}
        self.leg_rows: list[dict[str, Any]] = []
        self.basket_rows: list[dict[str, Any]] = []
        self.monthly: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        self._rng = random.Random(FROZEN_V2["arm_A"]["seed"])
        self._knots_u = FROZEN_V2["arm_A"]["knots_u"]
        self._knots_d = FROZEN_V2["arm_A"]["knots_d"]
        self._delta_b = float(FROZEN_V2["arm_B"]["delta_pips"])

    @property
    def ready(self) -> bool:
        """True once the tick-indexed GS warm-up is complete."""
        return self.i >= WARMUP_TICKS and len(self._gavg_q) >= GS["sum_len"]

    @property
    def open_legs(self) -> int:
        return len(self.legs_by_ticket)

    def _flag(self, text: str, events: list[dict[str, Any]]) -> None:
        if text not in self.flags:
            self.flags.append(text)
            events.append({"type": "FLAG", "text": text})

    @staticmethod
    def _month_of(t: int) -> str:
        return datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m")

    def _update_trend(self, now: int, mid: float) -> None:
        minute = int(now) // 60
        if self._cur_minute is None:
            self._cur_minute = minute
            self._cur_hour = (minute * 60) // 3600 * 3600
            self._last_minute_first_mid = mid
            return
        if minute == self._cur_minute:
            return
        hour = (minute * 60) // 3600 * 3600
        if hour != self._cur_hour:
            assert self._last_minute_first_mid is not None
            self._h1_closes.append(self._last_minute_first_mid)
            self._h1_bar_closes.append(int(self._cur_hour) + 3600)
            k = 2.0 / (FROZEN_V2["entry"]["h1_ema"] + 1)
            self._ema = (self._h1_closes[0] if len(self._h1_closes) == 1
                         else self._ema * (1.0 - k) + self._h1_closes[-1] * k)
            self._cur_hour = hour
        self._cur_minute = minute
        self._last_minute_first_mid = mid
        if len(self._h1_closes) >= 20 and self._h1_bar_closes[-1] <= now:
            ma20 = sum(self._h1_closes[-20:]) / 20.0
            diff = self._ema - ma20
            self.trend = ("BULL" if diff > 1.0 else
                          "BEAR" if diff < -1.0 else "FLAT")
        else:
            self.trend = "FLAT"

    def _gs_tick(self, now: int, bid: float, ask: float, mid: float) -> None:
        self._ma1_q.append(mid)
        q2 = self._ma2_q
        q2.append(mid)
        if len(self._ma1_q) < GS["ma1_win"]:
            return
        ma1 = sum(self._ma1_q) / GS["ma1_win"]
        if len(self._ma1_prev) == GS["lb1"]:
            grad = ma1 - self._ma1_prev[0]
            self._grad_q.append(grad)
        self._ma1_prev.append(ma1)
        if len(self._grad_q) == GS["avg_n"]:
            self._gavg_q.append(sum(self._grad_q) / GS["avg_n"])
        if len(self._gavg_q) < GS["sum_len"]:
            return                      # warm-up incomplete
        gv = sum(self._gavg_q)
        i = self.i
        if self.armed_dir == 0:
            if gv <= -GS["arm_thr"]:
                self.armed_dir, self.armed_idx = 1, i
            elif gv >= GS["arm_thr"]:
                self.armed_dir, self.armed_idx = -1, i
            return
        if i - self.armed_idx > GS["max_wait"]:
            self.armed_dir = 0
            return
        # ma2 slope over lb2 ticks, both over a 300-tick window.
        s = sum(q2)
        head8 = sum(list(q2)[:GS["lb2"]])
        tail8 = sum(list(q2)[-GS["lb2"]:])
        slope = ((s - head8) - (s - tail8)) / GS["ma2_win"]
        if self.armed_dir == 1 and gv >= GS["trig_thr"] and slope > 0:
            self.pending.append((int(now), "BUY", float(ask), self.lot))
            self.armed_dir = 0
        elif self.armed_dir == -1 and gv <= -GS["trig_thr"] and slope < 0:
            self.pending.append((int(now), "SELL", float(bid), self.lot))
            self.armed_dir = 0

    def _float_of(self, b: dict[str, Any], b_px: float, a_px: float) -> float:
        sign = 1.0 if b["direction"] == "BUY" else -1.0
        px = b_px if b["direction"] == "BUY" else a_px
        vwap = b["vwap_num"] / b["vol_sum"]
        return sign * (px - vwap) / PIP * USD_PIP_LOT * b["vol_sum"]

    def _record_leg(self, b: dict[str, Any], entry_ts: int, exit_t: int,
                    side: str, pnl: float, why: str,
                    entry_px: float, exit_px: float) -> None:
        self.gp_legs += max(pnl, 0.0)
        self.gl_legs += max(-pnl, 0.0)
        self.n_legs_closed += 1
        self.closed_pnl += pnl
        b["total_pnl"] += pnl
        self.peak, self.maxdd = max(self.peak, self.closed_pnl), max(
            self.maxdd, self.peak - self.closed_pnl)
        mon = self.monthly[self._month_of(exit_t)]
        mon["net"] += pnl
        mon["n_legs"] += 1
        mon["gp"] += max(pnl, 0.0)
        mon["gl"] += max(-pnl, 0.0)
        self.leg_rows.append({
            "entry_ts": entry_ts, "exit_ts": exit_t, "month": self._month_of(exit_t),
            "side": side, "entry": round(entry_px, 3), "exit": round(exit_px, 3),
            "delta_pips": round(b["delta"], 2),
            "open_time_utc": datetime.fromtimestamp(entry_ts, timezone.utc).isoformat(),
            "close_time_utc": datetime.fromtimestamp(exit_t, timezone.utc).isoformat(),
            "hold_min": round((exit_t - entry_ts) / 60.0, 2),
            "net_pnl_usd": round(pnl, 2), "result": "WIN" if pnl > 0 else "LOSS",
            "close_reason": why,
        })

    def _finish_basket(self, b: dict[str, Any], exit_t: int, why: str) -> None:
        self.n_baskets += 1
        self.close_reasons[why] += 1
        mon = self.monthly[self._month_of(exit_t)]
        mon["n_baskets"] += 1
        self.basket_rows.append({
            "basket_id": b["bid"], "direction": b["direction"],
            "n_legs": b["total_legs"], "delta_pips": round(b["delta"], 2),
            "open_ts": b["open_ts"], "close_ts": exit_t, "month": self._month_of(exit_t),
            "hold_min": round((exit_t - b["open_ts"]) / 60.0, 2),
            "net_pnl_usd": round(b["total_pnl"], 2), "close_reason": why,
            "equity": round(self.closed_pnl, 2),
        })
        if self.baskets.get(b["direction"]) is b:
            del self.baskets[b["direction"]]

    def _close_basket(self, b: dict[str, Any], exit_t: int,
                      bid: float, ask: float, why: str,
                      events: list[dict[str, Any]]) -> None:
        exit_px = float(bid if b["direction"] == "BUY" else ask)
        sign = 1.0 if b["direction"] == "BUY" else -1.0
        for lt in list(b["legs"]):
            m = self.legs_by_ticket.pop(lt)
            pnl = (sign * (exit_px - m["entry_px"]) / PIP * USD_PIP_LOT * m["vol"]
                   - COST_USD_PER_LOT * m["vol"])
            self._record_leg(b, m["entry_ts"], exit_t, b["direction"], pnl, why,
                             m["entry_px"], exit_px)
            events.append({
                "type": "CLOSE_LEG", "leg_ticket": lt, "side": b["direction"],
                "volume": m["vol"], "price": exit_px, "ts": int(exit_t),
                "basket_id": b["bid"], "reason": why, "net_pnl_usd": round(pnl, 2),
            })
        b["legs"].clear()
        self._finish_basket(b, exit_t, why)

    def _kill(self, now: int, verdict: str, why: str,
              bid: float, ask: float, events: list[dict[str, Any]]) -> None:
        self.verdict = verdict
        self.kill_time = int(now)
        self.halted = True
        self._flag(why, events)
        for dr in list(self.baskets):
            self._close_basket(self.baskets[dr], now, bid, ask, "KILL_FLATTEN", events)
        events.append({"type": "HALT", "verdict": verdict, "ts": int(now)})

    def warmup_tick(self, ts: float | int, bid: float, ask: float) -> None:
        """Prime the tick-indexed GS/H1 windows without emitting any order."""
        if self.halted:
            return
        now, b_px, a_px = int(ts), float(bid), float(ask)
        self._update_trend(now, 0.5 * (b_px + a_px))
        self._gs_tick(now, b_px, a_px, 0.5 * (b_px + a_px))
        self.pending.clear()
        self.last_tick_t = now
        self.i += 1

    def on_tick(self, ts: float | int, bid: float, ask: float) -> list[dict[str, Any]]:
        """Process one 1-second tick and return the resulting order/flag events."""
        events: list[dict[str, Any]] = []
        if self.halted:
            return events
        now, b_px, a_px = int(ts), float(bid), float(ask)
        mid = 0.5 * (b_px + a_px)

        # H1 trend and GS candidate generation are purely observational.
        self._update_trend(now, mid)
        self._gs_tick(now, b_px, a_px, mid)

        gov = self.gov
        if self.baskets and self.last_tick_t is not None:
            if (now - self.last_tick_t > gov["feed_gap_sec"]
                    and not any(x.startswith("FEED_GAP") for x in self.flags)):
                self._flag(f"FEED_GAP {now - self.last_tick_t}s @ {now}", events)
            float_open = sum(self._float_of(b, b_px, a_px) for b in self.baskets.values())
            self.worst_float_open = min(self.worst_float_open, float_open)
            if float_open <= gov["dd_kill"]:
                self._kill(now, f"FAILED_KILL (DD_KILL {float_open:.0f})",
                           f"DD_KILL {float_open:.0f} @ {now}", b_px, a_px, events)
                self.i += 1
                return events
            if float_open <= gov["dd_alert"]:
                self._flag(f"DD_ALERT {float_open:.0f} @ {now}", events)
            env = self.mc_float_dd_q99 * FROZEN_V2["mc_envelope"]["mtm_multiplier"]
            if abs(float_open) > env:
                self._flag(f"MC_ENVELOPE_WARNING float={float_open:.0f} @ {now}", events)
        total_legs = len(self.legs_by_ticket)
        halt_new = total_legs >= gov["legs_block"]
        self.max_concurrent = max(self.max_concurrent, total_legs)
        if total_legs >= gov["legs_alert"]:
            self._flag(f"LEGS_ALERT {total_legs} @ {now}", events)
        if (self.n_baskets >= gov["kill_min_baskets"] and self.gl_legs > 0
                and self.gp_legs / self.gl_legs < gov["kill_pf_legs"]):
            self._kill(now, f"FAILED_KILL (PF_KILL {self.gp_legs / self.gl_legs:.2f})",
                       f"PF_KILL @ {now}", b_px, a_px, events)
            self.i += 1
            return events
        self.last_tick_t = now

        active_sides = [m["side"] for m in self.legs_by_ticket.values()]
        while self.pending and self.pending[0][0] <= now:
            cand_t, side, entry_px, vol = self.pending.popleft()
            ok = _admit(side, active_sides, self.trend)
            self.gate_reasons["ADMITTED" if ok else "BLOCKED_F1"] = (
                self.gate_reasons.get("ADMITTED" if ok else "BLOCKED_F1", 0) + 1)
            if ok and not halt_new:
                self.ticket_seq += 1
                b = self.baskets.get(side)
                if b is None:
                    self.basket_seq += 1
                    if self.arm == "A":
                        u = self._rng.random()
                        delta = self._knots_d[-1]
                        for ki in range(len(self._knots_u) - 1):
                            if self._knots_u[ki] <= u <= self._knots_u[ki + 1]:
                                f = ((u - self._knots_u[ki]) /
                                     (self._knots_u[ki + 1] - self._knots_u[ki]))
                                delta = (self._knots_d[ki] +
                                         f * (self._knots_d[ki + 1] - self._knots_d[ki]))
                                break
                    else:
                        delta = self._delta_b
                    self.baskets[side] = {
                        "bid": self.basket_seq, "direction": side, "delta": delta,
                        "open_ts": now, "legs": [], "vwap_num": 0.0, "vol_sum": 0.0,
                        "total_pnl": 0.0, "total_legs": 0,
                    }
                    b = self.baskets[side]
                lt = self.ticket_seq
                self.legs_by_ticket[lt] = {
                    "ticket": lt, "side": side, "vol": vol,
                    "entry_px": entry_px, "entry_ts": now,
                }
                active_sides.append(side)
                b["legs"].append(lt)
                b["total_legs"] += 1
                b["vwap_num"] += entry_px * vol
                b["vol_sum"] += vol
                events.append({
                    "type": "OPEN_LEG", "leg_ticket": lt, "side": side,
                    "volume": vol, "price": entry_px, "ts": now, "basket_id": b["bid"],
                })
        for direction in ("BUY", "SELL"):
            b = self.baskets.get(direction)
            if b is None:
                continue
            sign = 1.0 if direction == "BUY" else -1.0
            target = b["vwap_num"] / b["vol_sum"] + sign * b["delta"] * PIP
            if (b_px >= target) if direction == "BUY" else (a_px <= target):
                self._close_basket(b, now, b_px, a_px, "LIMIT_ARM", events)
        self.i += 1
        return events

    def flush(self, ts: float | int | None = None,
              bid: float | None = None, ask: float | None = None) -> list[dict[str, Any]]:
        """Close remaining baskets at the last observed prices (END_OF_DATA)."""
        events: list[dict[str, Any]] = []
        if self.halted or not self.baskets:
            return events
        now = int(ts) if ts is not None else (self.last_tick_t or 0)
        b_px = float(bid) if bid is not None else 0.0
        a_px = float(ask) if ask is not None else 0.0
        for direction in list(self.baskets):
            self._close_basket(self.baskets[direction], now, b_px, a_px,
                               "END_OF_DATA", events)
        return events

    def summary(self) -> dict[str, Any]:
        lp = [r["net_pnl_usd"] for r in self.leg_rows]
        bp = [r["net_pnl_usd"] for r in self.basket_rows]
        gp, gl = sum(x for x in lp if x > 0), sum(-x for x in lp if x < 0)
        bgp, bgl = sum(x for x in bp if x > 0), sum(-x for x in bp if x < 0)
        return {
            "config_hash": HASH_V2, "arm": self.arm, "lot": self.lot,
            "verdict": self.verdict, "ready": self.ready,
            "ticks_1s": self.i, "open_legs": len(self.legs_by_ticket),
            "flags": list(self.flags),
            "gate_reasons": dict(self.gate_reasons),
            "close_reasons": dict(self.close_reasons),
            "summary": {
                "n_baskets": self.n_baskets, "n_legs": self.n_legs_closed,
                "gross_profit_legs": round(gp, 2), "gross_loss_legs": round(gl, 2),
                "net_usd": round(self.closed_pnl, 2),
                "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
                "pf_baskets": round(bgp / bgl, 2) if bgl > 0 else 99.0,
                "wr_leg_pct": round(100 * sum(1 for x in lp if x > 0) / len(lp), 2) if lp else 0.0,
                "wr_basket_pct": round(100 * sum(1 for x in bp if x > 0) / len(bp), 2) if bp else 0.0,
                "expectancy_leg": round(sum(lp) / len(lp), 2) if lp else 0.0,
                "maxdd_closed": round(self.maxdd, 2),
                "worst_floating_open": round(self.worst_float_open, 2),
                "max_concurrent_legs": self.max_concurrent,
                "legs_per_basket": round(self.n_legs_closed / self.n_baskets, 2) if self.n_baskets else 0.0,
                "mean_leg_hold_min": round(float(
                    sum(r["hold_min"] for r in self.leg_rows) / len(self.leg_rows)), 1) if self.leg_rows else 0.0,
                "median_leg_hold_min": round(float(statistics.median(
                    r["hold_min"] for r in self.leg_rows)), 1) if self.leg_rows else 0.0,
                "max_leg_hold_h": round(max(
                    (r["hold_min"] for r in self.leg_rows), default=0.0) / 60.0, 2),
            },
            "monthly": [{"month": m, "n_baskets": int(v["n_baskets"]),
                         "n_legs": int(v["n_legs"]), "net_usd": round(float(v["net"]), 2),
                         "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0}
                        for m, v in sorted(self.monthly.items())],
            "legs": self.leg_rows, "baskets": self.basket_rows,
        }
