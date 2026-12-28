"""V4-BASKET research engine: causal price-ladder pyramid add-ons on V3-48H-CAP core.

Reuses V3 entry signal, VWAP/TP, 48h cap, Friday >=16:00 UTC flatten and all
governance verbatim; the ONLY extension is optional price-ladder add-on legs.
Pre-registration: docs/V4-BASKET-PREREG-FA.md (hash f8117265...).
Research replay only, ORDERS=0, No-Go for paper/live.
"""

from __future__ import annotations

import random
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import numpy as np

from forward_test.frozen_config_v4_basket import HASH_V4, V4_CONFIG, verify_lock_v4
from trade_mcp.v2_prereg_engine import (  # noqa: E402
    COST_USD_PER_LOT,
    GS,
    PIP,
    USD_PIP_LOT,
    _admit,
    _gs_candidates,
    _h1_trend_causal,
)
from trade_mcp.v3_48h_engine import (  # noqa: E402
    MC_FLOAT_DD_Q99,
    MC_MTM_MULT,
    V3_48H_CONFIG,
)

verify_lock_v4()


def run_v4_basket_engine(rows: list[tuple[float, float, float]] | Any,
                         *, arm: str = "A", lot: float = 0.01,
                         cfg: dict[str, Any] | None = None,
                         pattern_gate: Any = None,
                         exit_policy: dict[str, Any] | None = None,
                         max_trades: int = 5000) -> dict[str, Any]:
    """Run one pre-registered V4-BASKET config on a 1-second (ts, bid, ask) stream."""
    if arm not in ("A", "B"):
        raise ValueError("arm must be 'A' or 'B'")
    cfg = cfg or V4_CONFIG["grid"][0]
    step_pips = cfg.get("step_pips")
    max_legs_basket = int(cfg.get("max_legs") or 1)
    lot_mult = float(cfg.get("lot_mult") or 1.0)
    max_lot = float(cfg.get("max_lot") or lot)
    delta_mult = float(cfg.get("delta_mult") or 1.0)
    f1_addon = bool(cfg.get("f1_addon", True))
    ladder_direction = str(cfg.get("ladder_direction", "COUNTER"))
    if ladder_direction not in ("COUNTER", "PRO"):
        raise ValueError("ladder_direction must be 'COUNTER' or 'PRO'")
    cooldown = int(V4_CONFIG["pyramid_mechanism"]["cooldown_sec"])
    ts = np.array([int(float(r[0])) for r in rows], dtype=np.int64)
    bid = np.array([float(r[1]) for r in rows], dtype=np.float64)
    ask = np.array([float(r[2]) for r in rows], dtype=np.float64)
    mid = 0.5 * (bid + ask)
    n = len(ts)
    if n < GS["ma1_win"] + GS["lb1"] + GS["avg_n"] + GS["sum_len"]:
        return {"config_hash": HASH_V4, "engine": f"V4-BASKET/{cfg['id']}", "arm": arm,
                "verdict": "INSUFFICIENT_DATA",
                "error": "need >= 2066 1-second ticks for GS warm-up",
                "summary": {}, "monthly": [], "legs": [], "baskets": [], "flags": []}

    gov = V3_48H_CONFIG["gov"]
    caps = V3_48H_CONFIG["caps"]
    cap_sec = int(caps["max_basket_hold_sec"])
    trend = _h1_trend_causal(ts, mid)
    cands = _gs_candidates(ts, bid, ask, mid, lot)
    cand_t = np.array([c[0] for c in cands], dtype=np.int64) if cands else np.empty(0, dtype=np.int64)
    rng = random.Random(V3_48H_CONFIG["arm_A"]["seed"])
    knots_u, knots_d = (V3_48H_CONFIG["arm_A"]["knots_u"],
                        V3_48H_CONFIG["arm_A"]["knots_d"])
    delta_b = float(V3_48H_CONFIG["arm_B"]["delta_pips"])
    weekday = (ts // 86400 + 3) % 7  # 1970-01-01 = Thursday (Mon=0 -> 3)
    hour_of_day = (ts // 3600) % 24
    flatten_now = ((weekday == caps["weekend_flatten_weekday"])
                   & (hour_of_day >= caps["weekend_flatten_hour_utc"]))

    baskets: dict[str, dict[str, Any]] = {}
    legs_by_idx: dict[int, dict[str, Any]] = {}
    p = 0
    ticket_seq = basket_seq = n_baskets = n_legs_closed = 0
    closed_pnl = gp_legs = gl_legs = peak = maxdd = 0.0
    worst_float_open = max_concurrent = 0
    flags: list[str] = []
    reasons: dict[str, int] = defaultdict(int)
    gate_reasons: dict[str, int] = defaultdict(int)
    leg_rows: list[dict[str, Any]] = []
    basket_rows: list[dict[str, Any]] = []
    monthly: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    verdict, kill_time, last_tick_t = "RUNNING", None, int(ts[0])

    def month_of(t: int) -> str:
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")

    def float_of(b: dict[str, Any], b_px: float, a_px: float) -> float:
        sign = 1.0 if b["direction"] == "BUY" else -1.0
        px = b_px if b["direction"] == "BUY" else a_px
        vwap = b["vwap_num"] / b["vol_sum"]
        return sign * (px - vwap) / PIP * USD_PIP_LOT * b["vol_sum"]

    def record_leg(b: dict[str, Any], entry_ts: int, exit_t: int,
                   side: str, pnl: float, why: str,
                   entry_px: float, exit_px: float) -> None:
        nonlocal closed_pnl, gp_legs, gl_legs, n_legs_closed, peak, maxdd
        gp_legs += max(pnl, 0.0)
        gl_legs += max(-pnl, 0.0)
        n_legs_closed += 1
        closed_pnl += pnl
        b["total_pnl"] += pnl
        peak, maxdd = max(peak, closed_pnl), max(maxdd, peak - closed_pnl)
        mon = monthly[month_of(exit_t)]
        mon["net"] += pnl
        mon["n_legs"] += 1
        mon["gp"] += max(pnl, 0.0)
        mon["gl"] += max(-pnl, 0.0)
        if len(leg_rows) < max_trades:
            leg_rows.append({
                "entry_ts": entry_ts, "exit_ts": exit_t, "month": month_of(exit_t),
                "side": side, "entry": round(entry_px, 3), "exit": round(exit_px, 3),
                "delta_pips": round(b["delta"], 2),
                "open_time_utc": datetime.fromtimestamp(entry_ts, timezone.utc).isoformat(),
                "close_time_utc": datetime.fromtimestamp(exit_t, timezone.utc).isoformat(),
                "hold_min": round((exit_t - entry_ts) / 60.0, 2),
                "net_pnl_usd": round(pnl, 2), "result": "WIN" if pnl > 0 else "LOSS",
                "close_reason": why,
            })

    def finish_basket(b: dict[str, Any], exit_t: int, why: str) -> None:
        nonlocal n_baskets
        n_baskets += 1
        reasons[why] += 1
        mon = monthly[month_of(exit_t)]
        mon["n_baskets"] += 1
        if len(basket_rows) < max_trades:
            basket_rows.append({
                "basket_id": b["bid"], "direction": b["direction"],
                "n_legs": b["total_legs"], "delta_pips": round(b["delta"], 2),
                "open_ts": b["open_ts"], "close_ts": exit_t, "month": month_of(exit_t),
                "hold_min": round((exit_t - b["open_ts"]) / 60.0, 2),
                "net_pnl_usd": round(b["total_pnl"], 2), "close_reason": why,
                "equity": round(closed_pnl, 2),
            })
        if baskets.get(b["direction"]) is b:
            del baskets[b["direction"]]

    def close_basket(b: dict[str, Any], exit_t: int, i: int, why: str) -> None:
        exit_px = float(bid[i] if b["direction"] == "BUY" else ask[i])
        sign = 1.0 if b["direction"] == "BUY" else -1.0
        for ci in list(b["legs"]):
            m = legs_by_idx.pop(ci)
            pnl = sign * (exit_px - m["entry_px"]) / PIP * USD_PIP_LOT * m["vol"] - COST_USD_PER_LOT * m["vol"]
            record_leg(b, m["entry_ts"], exit_t, b["direction"], pnl, why,
                       m["entry_px"], exit_px)
        b["legs"].clear()
        finish_basket(b, exit_t, why)

    for i in range(n):
        now, b_px, a_px = int(ts[i]), float(bid[i]), float(ask[i])
        if (baskets and now - last_tick_t > gov["feed_gap_sec"]
                and not any(x.startswith("FEED_GAP") for x in flags)):
            flags.append(f"FEED_GAP {now - last_tick_t}s @ {now}")
        if baskets:
            float_open = sum(float_of(b, b_px, a_px) for b in baskets.values())
            worst_float_open = min(worst_float_open, float_open)
            if float_open <= gov["dd_kill"]:
                verdict = f"FAILED_KILL (DD_KILL {float_open:.0f})"
                kill_time = now
                flags.append(f"DD_KILL {float_open:.0f} @ {now}")
                for dr in list(baskets):
                    close_basket(baskets[dr], now, i, "KILL_FLATTEN")
                break
            if float_open <= gov["dd_alert"] and not any(x.startswith("DD_ALERT") for x in flags):
                flags.append(f"DD_ALERT {float_open:.0f} @ {now}")
            env = MC_FLOAT_DD_Q99 * MC_MTM_MULT
            if abs(float_open) > env and not any(x.startswith("MC_ENVELOPE_WARNING") for x in flags):
                flags.append(f"MC_ENVELOPE_WARNING float={float_open:.0f} @ {now}")
        total_legs = sum(len(b["legs"]) for b in baskets.values())
        halt_new = total_legs >= gov["legs_block"]
        max_concurrent = max(max_concurrent, total_legs)
        if total_legs >= gov["legs_alert"] and not any(x.startswith("LEGS_ALERT") for x in flags):
            flags.append(f"LEGS_ALERT {total_legs} @ {now}")
        # V3 difference #3: no PF_KILL (calibrated for unbounded holding)
        last_tick_t = now
        # V3 difference #2: Friday >= 16:00 UTC causal weekend flatten
        if flatten_now[i]:
            for direction in ("BUY", "SELL"):
                b = baskets.get(direction)
                if b is not None:
                    close_basket(b, now, i, "WEEKEND_FLATTEN")
        active_sides = [m["side"] for m in legs_by_idx.values()]
        while p < len(cands) and cand_t[p] <= now:
            side, entry_px, vol = cands[p][1], cands[p][2], cands[p][3]
            ok = _admit(side, active_sides, str(trend[i])) and not halt_new and not flatten_now[i]
            gate_reasons["ADMITTED" if ok else "BLOCKED_F1"] = gate_reasons.get(
                "ADMITTED" if ok else "BLOCKED_F1", 0) + 1
            if ok:
                ticket_seq += 1
                b = baskets.get(side)
                if b is None:
                    basket_seq += 1
                    if arm == "A":
                        u = rng.random()
                        delta = knots_d[-1]
                        for ki in range(len(knots_u) - 1):
                            if knots_u[ki] <= u <= knots_u[ki + 1]:
                                f = (u - knots_u[ki]) / (knots_u[ki + 1] - knots_u[ki])
                                delta = knots_d[ki] + f * (knots_d[ki + 1] - knots_d[ki])
                                break
                    else:
                        delta = delta_b
                    baskets[side] = {
                        "bid": basket_seq, "direction": side,
                        "delta": delta * delta_mult,
                        "open_ts": now, "legs": [], "vwap_num": 0.0, "vol_sum": 0.0,
                        "total_pnl": 0.0, "total_legs": 0,
                        "last_entry_px": entry_px, "last_addon_ts": now,
                        "pattern_ok": bool(pattern_gate is None or pattern_gate(i, side)),
                    }
                    b = baskets[side]
                legs_by_idx[p] = {"ticket": ticket_seq, "side": side, "vol": vol,
                                  "entry_px": entry_px, "entry_ts": now}
                active_sides.append(side)
                b["legs"].append(p)
                b["total_legs"] += 1
                b["vwap_num"] += entry_px * vol
                b["vol_sum"] += vol
                b["last_entry_px"], b["last_addon_ts"] = entry_px, now
            p += 1
        # V4 extension: causal price-ladder pyramid add-ons (Amir-style spacing)
        n_pyramid = 0
        if step_pips is not None and not flatten_now[i] and not halt_new:
            step = float(step_pips) * PIP
            if sum(len(b["legs"]) for b in baskets.values()) >= gov["legs_block"]:
                step = None  # global legs_block=16 enforced after GS entries too
            for direction in ("BUY", "SELL"):
                b = baskets.get(direction)
                if b is None or b["total_legs"] >= max_legs_basket or not b.get("pattern_ok", True):
                    continue
                if now - b["last_addon_ts"] < cooldown:
                    continue
                if ladder_direction == "PRO":
                    px_move = (b_px - b["last_entry_px"]) if direction == "BUY" else (b["last_entry_px"] - a_px)
                else:
                    px_move = (b["last_entry_px"] - b_px) if direction == "BUY" else (a_px - b["last_entry_px"])
                if px_move < step:
                    continue
                if f1_addon and not _admit(direction, active_sides, str(trend[i])):
                    continue
                entry_px = a_px if direction == "BUY" else b_px
                vol = min(lot * (lot_mult ** max(0, b["total_legs"] - 1)), max_lot)
                ticket_seq += 1
                legs_by_idx[-ticket_seq] = {
                    "ticket": ticket_seq, "side": direction, "vol": vol,
                    "entry_px": entry_px, "entry_ts": now,
                }
                active_sides.append(direction)
                b["legs"].append(-ticket_seq)
                b["total_legs"] += 1
                b["vwap_num"] += entry_px * vol
                b["vol_sum"] += vol
                b["last_entry_px"], b["last_addon_ts"] = entry_px, now
                gate_reasons["PYRAMID_ADDON"] = gate_reasons.get("PYRAMID_ADDON", 0) + 1
                n_pyramid += 1
        # TP has priority on ties
        for direction in ("BUY", "SELL"):
            b = baskets.get(direction)
            if b is None:
                continue
            sign = 1.0 if direction == "BUY" else -1.0
            target = b["vwap_num"] / b["vol_sum"] + sign * b["delta"] * PIP
            if (b_px >= target) if direction == "BUY" else (a_px <= target):
                close_basket(b, now, i, "LIMIT_ARM")
        # Optional V8 research exit policy (default None -> exact V4/V6/V7 parity)
        if exit_policy is not None:
            kind = exit_policy.get("kind")
            limit_usd = float(exit_policy.get("limit_usd", -200.0))
            reverse_sec = int(exit_policy.get("reverse_sec", 60))
            for direction in ("BUY", "SELL"):
                b = baskets.get(direction)
                if b is None:
                    continue
                sign = 1.0 if direction == "BUY" else -1.0
                if kind == "FSTOP" and float_of(b, b_px, a_px) <= limit_usd:
                    close_basket(b, now, i, "BASKET_FLOAT_STOP")
                elif (kind == "BRAKE" and b["total_legs"] >= 2 and i >= reverse_sec
                      and sign * (mid[i] - mid[i - reverse_sec]) < 0.0):
                    close_basket(b, now, i, "BRAKE_EXIT")
        # V3 difference #1: hard 48h basket time cap
        for direction in ("BUY", "SELL"):
            b = baskets.get(direction)
            if b is not None and now - b["open_ts"] >= cap_sec:
                close_basket(b, now, i, "TIME_CAP_48H")
    for direction in list(baskets):
        close_basket(baskets[direction], int(ts[-1]), n - 1, "END_OF_DATA")

    lp = [r["net_pnl_usd"] for r in leg_rows]
    bp = [r["net_pnl_usd"] for r in basket_rows]
    gp, gl = sum(x for x in lp if x > 0), sum(-x for x in lp if x < 0)
    bgp, bgl = sum(x for x in bp if x > 0), sum(-x for x in bp if x < 0)
    return {
        "config_hash": HASH_V4, "engine": f"V4-BASKET/{cfg['id']}", "arm": arm, "lot": lot, "cfg": cfg["id"],
        "verdict": verdict,
        "kill_time_utc": (datetime.fromtimestamp(kill_time, timezone.utc).isoformat()
                          if kill_time else None),
        "range_utc": [datetime.fromtimestamp(int(ts[0]), timezone.utc).isoformat(),
                      datetime.fromtimestamp(int(ts[-1]), timezone.utc).isoformat()],
        "ticks_1s": n, "candidates": len(cands), "gate_reasons": dict(gate_reasons),
        "close_reasons": dict(reasons), "flags": flags,
        "summary": {
            "n_baskets": n_baskets, "n_legs": n_legs_closed,
            "gross_profit_legs": round(gp, 2), "gross_loss_legs": round(gl, 2),
            "net_usd": round(closed_pnl, 2),
            "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
            "pf_baskets": round(bgp / bgl, 2) if bgl > 0 else 99.0,
            "wr_leg_pct": round(100 * sum(1 for x in lp if x > 0) / len(lp), 2) if lp else 0.0,
            "wr_basket_pct": round(100 * sum(1 for x in bp if x > 0) / len(bp), 2) if bp else 0.0,
            "expectancy_leg": round(sum(lp) / len(lp), 2) if lp else 0.0,
            "maxdd_closed": round(maxdd, 2), "worst_floating_open": round(worst_float_open, 2),
            "max_concurrent_legs": max_concurrent,
            "legs_per_basket": round(n_legs_closed / n_baskets, 2) if n_baskets else 0.0,
            "mean_leg_hold_min": round(float(np.mean([r["hold_min"] for r in leg_rows])), 1) if leg_rows else 0.0,
            "median_leg_hold_min": round(float(np.median([r["hold_min"] for r in leg_rows])), 1) if leg_rows else 0.0,
            "max_leg_hold_h": round(max((r["hold_min"] for r in leg_rows), default=0.0) / 60.0, 2),
            "max_basket_hold_h": round(max((r["hold_min"] for r in basket_rows), default=0.0) / 60.0, 2),
            "n_gt48h": sum(1 for r in basket_rows if r["hold_min"] / 60.0 > 48.0),
            "n_time_cap_closed": reasons.get("TIME_CAP_48H", 0),
            "n_weekend_flatten": reasons.get("WEEKEND_FLATTEN", 0),
            "n_pyramid_legs": gate_reasons.get("PYRAMID_ADDON", 0),
        },
        "monthly": [{"month": m, "n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                     "net_usd": round(float(v["net"]), 2),
                     "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0}
                    for m, v in sorted(monthly.items())],
        "legs": leg_rows, "baskets": basket_rows,
    }

