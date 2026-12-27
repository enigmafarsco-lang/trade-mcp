"""Independent pre-registered V3-48H-CAP engine for Candle Replay Studio.

Separate engine from the immutable FROZEN_V2 (a4b312c6...):
  * identical causal GS_phase10 entries + ValidatedF1 gate + VWAP/TP + lot/cost
  * hard 48h basket time cap (TIME_CAP_48H; TP wins on ties)
  * Friday >= 16:00 UTC weekend flatten (WEEKEND_FLATTEN; no new entries)
  * PF_KILL removed (DD_KILL/DD_ALERT/legs/feed-gap governance unchanged)

Hash lock: d3739833ebcab9e732f4ebc362988831102c058124b94fed83aee22b75d55341
Pre-registration: docs/V3-48H-CAP-PREREG-FA.md
Status: research replay only, ORDERS=0, No-Go for paper (Pass 1/A failed).
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import numpy as np

from trade_mcp.v2_prereg_engine import (  # noqa: E402
    COST_USD_PER_LOT,
    GS,
    PIP,
    USD_PIP_LOT,
    _admit,
    _gs_candidates,
    _h1_trend_causal,
)

V3_48H_CONFIG = {
    "version": "3.0-48H-CAP",
    "based_on_v2_hash": "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa",
    "entry": {"h1_ema": 20, "cold_start": "counter_h1_if_flat",
              "addon": "counter_h1_and_n_same>=1", "aligned": "always_reject"},
    "arm_A": {"knots_u": [0.0, 0.10, 0.50, 0.90, 1.00],
              "knots_d": [5.0, 15.8, 50.8, 82.0, 100.0], "seed": 20250911},
    "arm_B": {"delta_pips": 50.0},
    "basket": {"pip": 0.1, "usd_pip_lot": 10.0, "cost_pips": 2.0},
    "caps": {"max_basket_hold_sec": 172800, "weekend_flatten_weekday": 4,
             "weekend_flatten_hour_utc": 16, "tp_priority_on_tie": True},
    "gov": {"dd_alert": -10000.0, "dd_kill": -15000.0, "legs_alert": 12,
            "legs_block": 16, "feed_gap_sec": 300, "pf_metric": "legs",
            "kill_pf_legs": None, "kill_min_baskets": None},
}
EXPECTED_HASH_V3 = "d3739833ebcab9e732f4ebc362988831102c058124b94fed83aee22b75d55341"
HASH_V3 = hashlib.sha256(json.dumps(V3_48H_CONFIG, sort_keys=True).encode()).hexdigest()
if HASH_V3 != EXPECTED_HASH_V3:  # pragma: no cover - lock self-check
    raise RuntimeError(f"[ABORT v3] config hash drift: {HASH_V3}")

MC_FLOAT_DD_Q99 = 4330.0
MC_MTM_MULT = 1.5


def run_v3_48h_engine(rows: list[tuple[float, float, float]] | Any,
                      *, arm: str = "A", lot: float = 0.01,
                      max_trades: int = 5000) -> dict[str, Any]:
    """Run V3-48H-CAP Arm A or B on a 1-second (ts, bid, ask) tick stream."""
    if arm not in ("A", "B"):
        raise ValueError("arm must be 'A' or 'B'")
    ts = np.array([int(float(r[0])) for r in rows], dtype=np.int64)
    bid = np.array([float(r[1]) for r in rows], dtype=np.float64)
    ask = np.array([float(r[2]) for r in rows], dtype=np.float64)
    mid = 0.5 * (bid + ask)
    n = len(ts)
    if n < GS["ma1_win"] + GS["lb1"] + GS["avg_n"] + GS["sum_len"]:
        return {"config_hash": HASH_V3, "engine": "V3-48H-CAP", "arm": arm,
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
                        "bid": basket_seq, "direction": side, "delta": delta,
                        "open_ts": now, "legs": [], "vwap_num": 0.0, "vol_sum": 0.0,
                        "total_pnl": 0.0, "total_legs": 0,
                    }
                    b = baskets[side]
                legs_by_idx[p] = {"ticket": ticket_seq, "side": side, "vol": vol,
                                  "entry_px": entry_px, "entry_ts": now}
                active_sides.append(side)
                b["legs"].append(p)
                b["total_legs"] += 1
                b["vwap_num"] += entry_px * vol
                b["vol_sum"] += vol
            p += 1
        # TP has priority on ties
        for direction in ("BUY", "SELL"):
            b = baskets.get(direction)
            if b is None:
                continue
            sign = 1.0 if direction == "BUY" else -1.0
            target = b["vwap_num"] / b["vol_sum"] + sign * b["delta"] * PIP
            if (b_px >= target) if direction == "BUY" else (a_px <= target):
                close_basket(b, now, i, "LIMIT_ARM")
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
        "config_hash": HASH_V3, "engine": "V3-48H-CAP", "arm": arm, "lot": lot,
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
        },
        "monthly": [{"month": m, "n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                     "net_usd": round(float(v["net"]), 2),
                     "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0}
                    for m, v in sorted(monthly.items())],
        "legs": leg_rows, "baskets": basket_rows,
    }


def run_v3_48h_segments(rows: list[tuple[float, float, float]] | Any,
                        *, seam_reset_ts: tuple[float, ...] | list[float] = (),
                        **kwargs: Any) -> dict[str, Any]:
    """Run V3-48H-CAP over continuous segments separated by history seams."""
    seam_set = set(float(x) for x in (seam_reset_ts or ()))
    if not seam_set:
        return run_v3_48h_engine(rows, **kwargs)
    segs: list[list[tuple[float, float, float]]] = []
    cur: list[tuple[float, float, float]] = []
    for r in rows:
        if float(r[0]) in seam_set and cur:
            segs.append(cur)
            cur = []
        cur.append(r)
    if cur:
        segs.append(cur)
    parts = [run_v3_48h_engine(s, **kwargs) for s in segs if len(s) >= 3]
    if not parts:
        return {"config_hash": HASH_V3, "engine": "V3-48H-CAP",
                "arm": kwargs.get("arm", "A"), "verdict": "NO_DATA",
                "summary": {}, "monthly": [], "legs": [], "baskets": [], "flags": []}
    legs = [x for p in parts for x in p["legs"]]
    baskets = [x for p in parts for x in p["baskets"]]
    lp = [float(x["net_pnl_usd"]) for x in legs]
    bp = [float(x["net_pnl_usd"]) for x in baskets]
    gp, gl = sum(x for x in lp if x > 0), sum(-x for x in lp if x < 0)
    bgp, bgl = sum(x for x in bp if x > 0), sum(-x for x in bp if x < 0)
    months: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for p in parts:
        for m in p["monthly"]:
            months[m["month"]]["n_baskets"] += m["n_baskets"]
            months[m["month"]]["n_legs"] += m["n_legs"]
            months[m["month"]]["net"] += m["net_usd"]
    return {
        "config_hash": HASH_V3, "engine": "V3-48H-CAP",
        "arm": kwargs.get("arm", "A"), "lot": kwargs.get("lot", 0.01),
        "verdict": "FAILED_KILL" if any(p["verdict"].startswith("FAILED") for p in parts) else "RUNNING",
        "range_utc": [parts[0]["range_utc"][0], parts[-1]["range_utc"][-1]],
        "ticks_1s": sum(p["ticks_1s"] for p in parts),
        "candidates": sum(p["candidates"] for p in parts), "segments": len(parts),
        "close_reasons": {k: sum(p["close_reasons"].get(k, 0) for p in parts)
                          for k in sorted({k for p in parts for k in p["close_reasons"]})},
        "gate_reasons": {k: sum(p["gate_reasons"].get(k, 0) for p in parts)
                         for k in sorted({k for p in parts for k in p["gate_reasons"]})},
        "flags": [x for p in parts for x in p["flags"]][:20],
        "summary": {
            "n_baskets": len(baskets), "n_legs": len(legs),
            "gross_profit_legs": round(gp, 2), "gross_loss_legs": round(gl, 2),
            "net_usd": round(sum(lp), 2),
            "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
            "pf_baskets": round(bgp / bgl, 2) if bgl > 0 else 99.0,
            "wr_leg_pct": round(100 * sum(1 for x in lp if x > 0) / len(lp), 2) if lp else 0.0,
            "wr_basket_pct": round(100 * sum(1 for x in bp if x > 0) / len(bp), 2) if bp else 0.0,
            "expectancy_leg": round(sum(lp) / len(lp), 2) if lp else 0.0,
            "maxdd_closed": max((p["summary"]["maxdd_closed"] for p in parts), default=0.0),
            "worst_floating_open": min((p["summary"]["worst_floating_open"] for p in parts), default=0.0),
            "max_concurrent_legs": max((p["summary"]["max_concurrent_legs"] for p in parts), default=0),
            "max_basket_hold_h": max((b["hold_min"] / 60.0 for b in baskets), default=0.0),
            "n_gt48h": sum(1 for b in baskets if b["hold_min"] / 60.0 > 48.0),
            "n_time_cap_closed": sum(p["summary"]["n_time_cap_closed"] for p in parts),
            "n_weekend_flatten": sum(p["summary"]["n_weekend_flatten"] for p in parts),
        },
        "monthly": [{"month": m, "n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                     "net_usd": round(float(v["net"]), 2),
                     "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0}
                    for m, v in sorted(months.items())],
        "legs": legs, "baskets": baskets,
    }
