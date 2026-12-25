#!/usr/bin/env python3
"""Pre-registered FROZEN_V2 optimized gold engine — read-only research replay.

Verbatim constants from ``forward_test/frozen_config_v2.py`` (SHA-256
``a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa``).
Entries: causal GS_phase10 tick state machine (thr=1075, ma1=850/lb1=200/
avg_n=16/sum_len=1000, ma2=300/lb2=8, max_wait=10000) + ValidatedF1GateV2
(closed H1 bars only: counter_h1_if_flat, add-on counter_h1 & n_same>=1,
aligned always reject).
Exits: Arm A ICDF delta (seed 20250911) / Arm B fixed 50.0 pips, VWAP over
OPEN legs, bid/ask LIMIT touch, $20/lot cost; v2 governance (float DD alert
-$10K / kill -$15K, legs alert 12 / block 16, leg PF kill 1.00 after 50
baskets, feed gap 300s). No stop-loss / trailing / time-stop / DD-cap on exits.

READ-ONLY backtest engine: ORDERS=0. Does NOT start paper or live trading.
LIVE remains prohibited until two independent forward passes.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import numpy as np

PIP = 0.1
USD_PIP_LOT = 10.0
COST_USD_PER_LOT = 20.0
SPREAD_PIPS = 1.5
HALF_SPREAD = SPREAD_PIPS * PIP / 2.0

FROZEN_V2 = {
    "version": "2.0",
    "entry": {
        "h1_ema": 20,
        "cold_start": "counter_h1_if_flat",
        "addon": "counter_h1_and_n_same>=1",
        "aligned": "always_reject",
    },
    "arm_A": {
        "knots_u": [0.0, 0.10, 0.50, 0.90, 1.00],
        "knots_d": [5.0, 15.8, 50.8, 82.0, 100.0],
        "seed": 20250911,
    },
    "arm_B": {"delta_pips": 50.0},
    "gov": {
        "dd_alert": -10000.0,
        "dd_kill": -15000.0,
        "legs_alert": 12,
        "legs_block": 16,
        "kill_pf_legs": 1.00,
        "kill_min_baskets": 50,
        "feed_gap_sec": 300,
        "pf_metric": "legs",
    },
    "shadow": {
        "tolerance": 0.03,
        "targets": {
            "ArmB_GS": {"pf": 2.44, "net": 22849.17},
            "ArmB_Amir": {"pf": 2.56, "net": 81765.00},
        },
    },
    "mc_envelope": {"quantile": 0.99, "mtm_multiplier": 1.5},
    "test": {
        "min_weeks": 4,
        "max_weeks": 8,
        "pass_pf_legs": 1.50,
        "pass_maxdd_closed": 8000.0,
    },
}

EXPECTED_HASH_V2 = "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"
HASH_V2 = hashlib.sha256(json.dumps(FROZEN_V2, sort_keys=True).encode()).hexdigest()
if HASH_V2 != EXPECTED_HASH_V2:  # pragma: no cover - lock self-check
    raise RuntimeError(f"[ABORT v2] config hash drift: {HASH_V2}")

GS = {"ma1_win": 850, "lb1": 200, "avg_n": 16, "sum_len": 1000,
      "arm_thr": 800.0, "trig_thr": 1075.0, "ma2_win": 300, "lb2": 8,
      "max_wait": 10000}


def _h1_trend_causal(ts: np.ndarray, mid: np.ndarray) -> np.ndarray:
    """Closed-H1 ValidatedF1GateV2 trend (EMA20 vs mean20, ±$1.0), strictly causal."""
    m1 = (ts // 60) * 60
    uniq, idx = np.unique(m1, return_index=True)
    m1_ts, m1_cl = uniq.astype(np.int64), mid[idx]
    hour = (m1_ts // 3600) * 3600
    bounds = np.flatnonzero(np.diff(hour) != 0) + 1
    ends = np.concatenate((bounds, [len(hour)]))
    h1_close = np.array([float(m1_cl[e - 1]) for e in ends], dtype=np.float64)
    h1_bar_close = hour[ends - 1].astype(np.int64) + 3600
    k = 2.0 / (FROZEN_V2["entry"]["h1_ema"] + 1)
    ema = np.empty(len(h1_close), dtype=np.float64)
    e = h1_close[0]
    for i, c in enumerate(h1_close):
        e = c * k + e * (1.0 - k)
        ema[i] = e
    diff = np.full(len(h1_close), np.nan, dtype=np.float64)
    if len(h1_close) >= 20:
        ma20 = np.convolve(h1_close, np.ones(20) / 20.0, mode="valid")
        diff[19:] = ema[19:] - ma20
    j = np.searchsorted(h1_bar_close, ts, side="right") - 1  # bar_close <= now
    out = np.full(len(ts), "FLAT", dtype=object)
    ok = j >= 19
    out[ok] = np.where(diff[j[ok]] > 1.0, "BULL",
                       np.where(diff[j[ok]] < -1.0, "BEAR", "FLAT"))
    return out


def _gs_candidates(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray,
                   mid: np.ndarray, lot: float) -> list[tuple[int, str, float, float]]:
    """Vectorized causal GS_phase10 tick state machine (frozen params, thr=1075)."""
    n = len(mid)
    pref = np.empty(n + 1, dtype=np.float64)
    pref[0] = 0.0
    np.cumsum(mid, out=pref[1:])
    w1, w2 = GS["ma1_win"], GS["ma2_win"]
    ma1 = np.full(n, np.nan, dtype=np.float64)
    ma2 = np.full(n, np.nan, dtype=np.float64)
    ma1[w1 - 1:] = (pref[w1:] - pref[:-w1]) / w1
    ma2[w2 - 1:] = (pref[w2:] - pref[:-w2]) / w2
    grad = np.zeros(n, dtype=np.float64)
    lb1 = GS["lb1"]
    grad[w1 - 1 + lb1:] = ma1[w1 - 1 + lb1:] - ma1[w1 - 1: n - lb1]
    gp = np.empty(n + 1, dtype=np.float64)
    gp[0] = 0.0
    np.cumsum(grad, out=gp[1:])
    an, sl = GS["avg_n"], GS["sum_len"]
    gavg = np.zeros(n, dtype=np.float64)
    ok = w1 - 1 + lb1 + an - 1
    gavg[ok:] = (gp[ok + 1:] - gp[ok + 1 - an: n + 1 - an]) / an
    gpref = np.empty(n + 1, dtype=np.float64)
    gpref[0] = 0.0
    np.cumsum(gavg, out=gpref[1:])
    start = ok + sl - 1
    if start >= n:
        return []
    gs_arr = np.full(n, np.nan, dtype=np.float64)
    gs_arr[start:] = gpref[start + 1:] - gpref[start + 1 - sl: n + 1 - sl]

    out: list[tuple[int, str, float, float]] = []
    armed_dir, armed_idx = 0, -1
    for i in range(start, n):
        gv = gs_arr[i]
        if armed_dir == 0:
            if gv <= -GS["arm_thr"]:
                armed_dir, armed_idx = 1, i
            elif gv >= GS["arm_thr"]:
                armed_dir, armed_idx = -1, i
            continue
        if i - armed_idx > GS["max_wait"]:
            armed_dir = 0
            continue
        slope = ma2[i] - ma2[i - GS["lb2"]]
        if armed_dir == 1 and gv >= GS["trig_thr"] and slope > 0:
            out.append((int(ts[i]), "BUY", float(ask[i]), lot))
            armed_dir = 0
        elif armed_dir == -1 and gv <= -GS["trig_thr"] and slope < 0:
            out.append((int(ts[i]), "SELL", float(bid[i]), lot))
            armed_dir = 0
    return out


def _admit(side: str, open_sides: list[str], trend: str) -> bool:
    aligned = (side == "BUY" and trend == "BULL") or (side == "SELL" and trend == "BEAR")
    if aligned:
        return False
    counter = (side == "SELL" and trend == "BULL") or (side == "BUY" and trend == "BEAR")
    if not counter:
        return False
    return not open_sides or sum(1 for s in open_sides if s == side) >= 1


def run_frozen_v2_engine(rows: list[tuple[float, float, float]] | Any,
                         *, arm: str = "A", lot: float = 0.01,
                         max_trades: int = 5000,
                         mc_float_dd_q99: float = 4330.0) -> dict[str, Any]:
    """Run FROZEN_V2 Arm A or B on a 1-second (ts, bid, ask) tick stream."""
    if arm not in ("A", "B"):
        raise ValueError("arm must be 'A' or 'B'")
    ts = np.array([int(float(r[0])) for r in rows], dtype=np.int64)
    bid = np.array([float(r[1]) for r in rows], dtype=np.float64)
    ask = np.array([float(r[2]) for r in rows], dtype=np.float64)
    mid = 0.5 * (bid + ask)
    n = len(ts)
    if n < GS["ma1_win"] + GS["lb1"] + GS["avg_n"] + GS["sum_len"]:
        return {"config_hash": HASH_V2, "arm": arm, "verdict": "INSUFFICIENT_DATA",
                "error": "need >= 2066 1-second ticks for GS warm-up",
                "summary": {}, "monthly": [], "legs": [], "baskets": [], "flags": []}

    trend = _h1_trend_causal(ts, mid)
    cands = _gs_candidates(ts, bid, ask, mid, lot)
    cand_t = np.array([c[0] for c in cands], dtype=np.int64) if cands else np.empty(0, dtype=np.int64)
    rng = random.Random(FROZEN_V2["arm_A"]["seed"])
    knots_u, knots_d = FROZEN_V2["arm_A"]["knots_u"], FROZEN_V2["arm_A"]["knots_d"]
    delta_b = float(FROZEN_V2["arm_B"]["delta_pips"])
    gov = FROZEN_V2["gov"]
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
            env = mc_float_dd_q99 * FROZEN_V2["mc_envelope"]["mtm_multiplier"]
            if abs(float_open) > env and not any(x.startswith("MC_ENVELOPE_WARNING") for x in flags):
                flags.append(f"MC_ENVELOPE_WARNING float={float_open:.0f} @ {now}")
        total_legs = sum(len(b["legs"]) for b in baskets.values())
        halt_new = total_legs >= gov["legs_block"]
        max_concurrent = max(max_concurrent, total_legs)
        if total_legs >= gov["legs_alert"] and not any(x.startswith("LEGS_ALERT") for x in flags):
            flags.append(f"LEGS_ALERT {total_legs} @ {now}")
        if (n_baskets >= gov["kill_min_baskets"] and gl_legs > 0
                and gp_legs / gl_legs < gov["kill_pf_legs"]):
            verdict = f"FAILED_KILL (PF_KILL {gp_legs / gl_legs:.2f})"
            kill_time = now
            for dr in list(baskets):
                close_basket(baskets[dr], now, i, "KILL_FLATTEN")
            break
        last_tick_t = now
        active_sides = [m["side"] for m in legs_by_idx.values()]
        while p < len(cands) and cand_t[p] <= now:
            side, entry_px, vol = cands[p][1], cands[p][2], cands[p][3]
            ok = _admit(side, active_sides, str(trend[i]))
            gate_reasons["ADMITTED" if ok else "BLOCKED_F1"] = gate_reasons.get(
                "ADMITTED" if ok else "BLOCKED_F1", 0) + 1
            if ok and not halt_new:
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
        for direction in ("BUY", "SELL"):
            b = baskets.get(direction)
            if b is None:
                continue
            sign = 1.0 if direction == "BUY" else -1.0
            target = b["vwap_num"] / b["vol_sum"] + sign * b["delta"] * PIP
            if (b_px >= target) if direction == "BUY" else (a_px <= target):
                close_basket(b, now, i, "LIMIT_ARM")
    for direction in list(baskets):
        close_basket(baskets[direction], int(ts[-1]), n - 1, "END_OF_DATA")

    lp = [r["net_pnl_usd"] for r in leg_rows]
    bp = [r["net_pnl_usd"] for r in basket_rows]
    gp, gl = sum(x for x in lp if x > 0), sum(-x for x in lp if x < 0)
    bgp, bgl = sum(x for x in bp if x > 0), sum(-x for x in bp if x < 0)
    return {
        "config_hash": HASH_V2, "arm": arm, "lot": lot, "verdict": verdict,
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
        },
        "monthly": [{"month": m, "n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                     "net_usd": round(float(v["net"]), 2),
                     "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0}
                    for m, v in sorted(monthly.items())],
        "legs": leg_rows, "baskets": basket_rows,
    }


def run_frozen_v2_segments(rows: list[tuple[float, float, float]] | Any,
                           *, seam_reset_ts: tuple[float, ...] | list[float] = (),
                           **kwargs: Any) -> dict[str, Any]:
    """Run FROZEN_V2 over continuous segments separated by history seams."""
    seam_set = set(float(x) for x in (seam_reset_ts or ()))
    if not seam_set:
        return run_frozen_v2_engine(rows, **kwargs)
    segs: list[list[tuple[float, float, float]]] = []
    cur: list[tuple[float, float, float]] = []
    for r in rows:
        if float(r[0]) in seam_set and cur:
            segs.append(cur)
            cur = []
        cur.append(r)
    if cur:
        segs.append(cur)
    parts = [run_frozen_v2_engine(s, **kwargs) for s in segs if len(s) >= 3]
    if not parts:
        return {"config_hash": HASH_V2, "arm": kwargs.get("arm", "A"),
                "verdict": "NO_DATA", "summary": {}, "monthly": [],
                "legs": [], "baskets": [], "flags": []}
    legs = [x for p in parts for x in p["legs"]]
    baskets = [x for p in parts for x in p["baskets"]]
    lp = [float(x["net_pnl_usd"]) for x in legs]
    bp = [float(x["net_pnl_usd"]) for x in baskets]
    gp, gl = sum(x for x in lp if x > 0), sum(-x for x in lp if x < 0)
    bgp, bgl = sum(x for x in bp if x > 0), sum(-x for x in bp if x < 0)
    s0 = parts[0]["summary"]
    months: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for p in parts:
        for m in p["monthly"]:
            months[m["month"]]["n_baskets"] += m["n_baskets"]
            months[m["month"]]["n_legs"] += m["n_legs"]
            months[m["month"]]["net"] += m["net_usd"]
    return {
        "config_hash": HASH_V2,
        "arm": kwargs.get("arm", "A"),
        "lot": kwargs.get("lot", 0.01),
        "verdict": "FAILED_KILL" if any(p["verdict"].startswith("FAILED") for p in parts) else "RUNNING",
        "range_utc": [parts[0]["range_utc"][0], parts[-1]["range_utc"][-1]],
        "ticks_1s": sum(p["ticks_1s"] for p in parts),
        "candidates": sum(p["candidates"] for p in parts),
        "segments": len(parts),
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
            "maxdd_closed": max((p["summary"].get("maxdd_closed", 0.0) for p in parts), default=0.0),
            "worst_floating_open": min((p["summary"].get("worst_floating_open", 0.0) for p in parts), default=0.0),
            "max_concurrent_legs": max((p["summary"].get("max_concurrent_legs", 0) for p in parts), default=0),
            "legs_per_basket": round(len(legs) / len(baskets), 2) if baskets else 0.0,
            "mean_leg_hold_min": s0.get("mean_leg_hold_min", 0.0),
            "median_leg_hold_min": s0.get("median_leg_hold_min", 0.0),
            "max_leg_hold_h": max((p["summary"].get("max_leg_hold_h", 0.0) for p in parts), default=0.0),
        },
        "monthly": [{"month": m, "n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                     "net_usd": round(float(v["net"]), 2)}
                    for m, v in sorted(months.items())],
        "legs": legs, "baskets": baskets,
    }
