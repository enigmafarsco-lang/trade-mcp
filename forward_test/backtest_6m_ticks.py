#!/usr/bin/env python3
"""6-month real-tick backtest of the v2.0 optimized engine.

Two clearly separated tests on real Dukascopy XAUUSD ticks (2026-07-01..2026-12-23 UTC):
  A) AUTONOMOUS_GS: frozen GS_phase10 tick state machine generates causal entries from
     Dukascopy ticks, then frozen ValidatedF1GateV2 + v2.0 basket/VWAP/TP + governance.
     Full 6-month out-of-sample robustness test (NOT the locked FROZEN_V2 shadow).
  B) FROZEN_CANDIDATES: exact frozen history/optimized_trades.csv entries (Sep 11..Dec 16)
     replayed with real Dukascopy tick bid/ask instead of Alpari M1 close + fixed spread.
     Feed/spread robustness check on the locked entry stream.

FROZEN_V2 config is NOT modified; real bid/ask spread (~5.7 pips) replaces the
frozen shadow's 1.5-pip synthetic spread. No paper/live involved.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forward_test_harness_v2 as h2  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import tick_data_6m as td  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "runs_6m_ticks"
PIP, USD_PIP_LOT, COST = fc2.PIP, fc2.USD_PIP_LOT, fc2.COST_USD_PER_LOT

# Frozen autonomous GS_phase10 parameters (scripts/phase10_autonomous_gs_bot.py)
GS = {"ma1_win": 850, "lb1": 200, "avg_n": 16, "sum_len": 1000,
      "arm_thr": 800.0, "trig_thr": 1075.0, "ma2_win": 300, "lb2": 8,
      "max_wait": 10000, "lot": 0.01}


def autonomous_gs_entries(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray,
                          mid: np.ndarray) -> np.ndarray:
    """Causal tick-level GS_phase10 state machine (vectorized precompute + linear state loop)."""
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
    # rolling mean of grad over avg_n
    gp = np.empty(n + 1, dtype=np.float64)
    gp[0] = 0.0
    np.cumsum(grad, out=gp[1:])
    an = GS["avg_n"]
    gavg = np.zeros(n, dtype=np.float64)
    ok = w1 - 1 + lb1 + an - 1
    gavg[ok:] = (gp[ok + 1:] - gp[ok + 1 - an: n + 1 - an]) / an
    gpref = np.empty(n + 1, dtype=np.float64)
    gpref[0] = 0.0
    np.cumsum(gavg, out=gpref[1:])
    sl = GS["sum_len"]
    gs = np.full(n, np.nan, dtype=np.float64)
    start = ok + sl - 1
    gs[start:] = gpref[start + 1:] - gpref[start + 1 - sl: n + 1 - sl]

    out: list[tuple[int, str, float, float]] = []
    armed_dir = 0
    armed_idx = -1
    arm_thr, trig_thr = GS["arm_thr"], GS["trig_thr"]
    ma2_lb = GS["lb2"]
    for i in range(start, n):
        gv = gs[i]
        if armed_dir == 0:
            if gv <= -arm_thr:
                armed_dir, armed_idx = 1, i
            elif gv >= arm_thr:
                armed_dir, armed_idx = -1, i
            continue
        if i - armed_idx > GS["max_wait"]:
            armed_dir = 0
            continue
        slope = ma2[i] - ma2[i - ma2_lb]
        if armed_dir == 1 and gv >= trig_thr and slope > 0:
            out.append((int(ts[i]), "BUY", float(ask[i]), GS["lot"]))
            armed_dir = 0
        elif armed_dir == -1 and gv <= -trig_thr and slope < 0:
            out.append((int(ts[i]), "SELL", float(bid[i]), GS["lot"]))
            armed_dir = 0
    arr = np.array(out, dtype=object).reshape(-1, 4) if out else np.empty((0, 4), dtype=object)
    return arr


def frozen_candidates(data_dir: Path) -> np.ndarray:
    """Exact frozen GS/Amir-confirmed candidate stream from history/optimized_trades.csv."""
    files = sorted((data_dir / "history").glob("2026-*/optimized_trades.csv"))
    rows = []
    for p in files:
        with p.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                rows.append((int(round(float(r["entry_ts"]))), str(r["side"]).upper(),
                             float(r["entry"]), float(r["lot"]),
                             int(round(float(r["exit_ts"]))), float(r["net_usd"])))
    rows.sort(key=lambda x: (x[0], x[4]))
    return np.array(rows, dtype=object).reshape(-1, 6)


def tick_h1_trend(ts: np.ndarray, mid: np.ndarray) -> np.ndarray:
    """Closed-H1 trend for every 1-second row (strictly bar_close <= now)."""
    m1_ts, _m1_cl, m1_trend = td.m1_and_h1(ts, mid)
    # For second t, latest M1 bar begins at (t//60)*60; frozen harness uses that bar's trend
    # (computed from H1 bars whose close <= bar start+60 <= now+60). To guarantee strict
    # causality at tick time t, use the previous completed minute's trend when inside a minute:
    minute_idx = (ts // 60) * 60
    j = np.searchsorted(m1_ts, minute_idx, side="right") - 1
    out = np.full(len(ts), "FLAT", dtype=object)
    ok = j >= 0
    out[ok] = m1_trend[j[ok]]
    return out


def run_tick_engine(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray,
                    trend: np.ndarray, cands: np.ndarray, arm: str,
                    *, mode: str, mc_float_dd_q99: float = 4330.0,
                    rescue: Any = None, h4_grad: np.ndarray | None = None,
                    h4_idx: np.ndarray | None = None,
                    entry_filter: Any = None,
                    max_basket_hold_sec: int | None = None,
                    pyramid_cap: int | None = None,
                    disable_pf_kill: bool = False,
                    delta_override_pips: float | None = None,
                    weekend_flatten: bool = False) -> dict[str, Any]:
    """Tick-level v2.0 engine: F1 gate + basket/VWAP/TP + governance on real bid/ask."""
    fc2.verify_lock_v2(auto_create=False)
    gate = h2.ValidatedF1GateV2()
    sampler = h2.ArmASampler() if arm == "A" else None
    delta_fixed = (float(delta_override_pips) if delta_override_pips is not None
                   else fc2.FROZEN_V2["arm_B"]["delta_pips"])
    n = len(ts)
    # Friday >= 16:00 UTC: before the earliest weekly market close (Fri 16:58 UTC)
    # 1970-01-01 was Thursday (weekday 3 with Mon=0)
    weekday = (ts // 86400 + 3) % 7
    hour_of_day = (ts // 3600) % 24
    flatten_now = ((weekday == 4) & (hour_of_day >= 16))
    cand_t = np.array([int(x[0]) for x in cands], dtype=np.int64)
    cand_side = [str(x[1]).upper() for x in cands]
    cand_px = [float(x[2]) for x in cands]
    cand_vol = [float(x[3]) for x in cands]
    has_natural = cands.shape[1] >= 6
    cand_exit_t = np.array([int(x[4]) for x in cands], dtype=np.int64) if has_natural else None
    cand_native = [float(x[5]) for x in cands] if has_natural else None
    close_order = np.argsort(cand_exit_t, kind="stable") if has_natural else None
    close_ptr = 0
    p = 0
    n_c = len(cands)
    baskets: dict[str, dict[str, Any]] = {}
    legs_by_idx: dict[int, dict[str, Any]] = {}
    ticket_seq = 0
    basket_seq = 0
    closed_pnl = 0.0
    gp_legs = 0.0
    gl_legs = 0.0
    n_baskets = 0
    n_legs_closed = 0
    peak = 0.0
    maxdd = 0.0
    worst_float_open = 0.0
    max_float_dd = 0.0
    peak_float_eq = 0.0
    max_concurrent = 0
    flags: list[str] = []
    reasons: dict[str, int] = defaultdict(int)
    n_filter_blocked = 0
    n_pyramid_blocked = 0
    leg_rows: list[dict[str, Any]] = []
    basket_rows: list[dict[str, Any]] = []
    monthly: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    verdict = "RUNNING"
    last_tick_t = int(ts[0])
    kill_time: int | None = None

    def month_of(t: int) -> str:
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")

    def float_of(b: dict[str, Any], b_px: float, a_px: float) -> float:
        sign = 1.0 if b["direction"] == "BUY" else -1.0
        px = b_px if b["direction"] == "BUY" else a_px
        vwap = b["vwap_num"] / b["vol_sum"]
        return sign * (px - vwap) / PIP * USD_PIP_LOT * b["vol_sum"]

    def record_leg(b: dict[str, Any], entry_ts: int, exit_t: int, side: str,
                   pnl: float, why: str, entry_px: float = 0.0, vol: float = 0.0) -> None:
        nonlocal closed_pnl, gp_legs, gl_legs, n_legs_closed, peak, maxdd
        gp_legs += max(pnl, 0.0)
        gl_legs += max(-pnl, 0.0)
        n_legs_closed += 1
        closed_pnl += pnl
        b["total_pnl"] += pnl
        peak = max(peak, closed_pnl)
        maxdd = max(maxdd, peak - closed_pnl)
        mon = monthly[month_of(exit_t)]
        mon["net"] += pnl
        mon["n_legs"] += 1
        mon["gp"] += max(pnl, 0.0)
        mon["gl"] += max(-pnl, 0.0)
        leg_rows.append({
            "entry_ts": entry_ts, "exit_ts": exit_t, "month": month_of(exit_t),
            "side": side, "delta_pips": round(b["delta"], 2),
            "open_time_utc": datetime.fromtimestamp(entry_ts, timezone.utc).isoformat(),
            "close_time_utc": datetime.fromtimestamp(exit_t, timezone.utc).isoformat(),
            "hold_min": round((exit_t - entry_ts) / 60.0, 2),
            "entry_px": round(entry_px, 3), "vol": vol,
            "net_pnl_usd": round(pnl, 2), "result": "WIN" if pnl > 0 else "LOSS",
            "close_reason": why,
        })

    def finish_basket(b: dict[str, Any], exit_t: int, why: str) -> None:
        nonlocal n_baskets
        n_baskets += 1
        reasons[why] += 1
        mon = monthly[month_of(exit_t)]
        mon["n_baskets"] += 1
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
            pnl = sign * (exit_px - m["entry_px"]) / PIP * USD_PIP_LOT * m["vol"] - COST * m["vol"]
            record_leg(b, m["entry_ts"], exit_t, b["direction"], pnl, why,
                       m["entry_px"], m["vol"])
        b["legs"].clear()
        finish_basket(b, exit_t, why)

    for i in range(n):
        now = int(ts[i])
        b_px, a_px = float(bid[i]), float(ask[i])
        # 1) Governance (gross floating MtM, frozen definition)
        if (baskets and now - last_tick_t > fc2.FROZEN_V2["gov"]["feed_gap_sec"]
                and not any(x.startswith("FEED_GAP") for x in flags)):
            flags.append(f"FEED_GAP {now - last_tick_t}s @ {now}")
        if baskets:
            float_open = sum(float_of(b, b_px, a_px) for b in baskets.values())
            worst_float_open = min(worst_float_open, float_open)
            float_eq = closed_pnl + float_open
            peak_float_eq = max(peak_float_eq, float_eq)
            max_float_dd = min(max_float_dd, float_eq - peak_float_eq)
            if float_open <= fc2.FROZEN_V2["gov"]["dd_kill"]:
                verdict = f"FAILED_KILL (DD_KILL {float_open:.0f})"
                kill_time = now
                flags.append(f"DD_KILL {float_open:.0f} @ {now}")
                for dr in list(baskets):
                    close_basket(baskets[dr], now, i, "KILL_FLATTEN")
                break
            if float_open <= fc2.FROZEN_V2["gov"]["dd_alert"] and not any(x.startswith("DD_ALERT") for x in flags):
                flags.append(f"DD_ALERT {float_open:.0f} @ {now}")
            env = mc_float_dd_q99 * fc2.FROZEN_V2["mc_envelope"]["mtm_multiplier"]
            if abs(float_open) > env and not any(x.startswith("MC_ENVELOPE_WARNING") for x in flags):
                flags.append(f"MC_ENVELOPE_WARNING float={float_open:.0f} @ {now}")
        total_legs = sum(len(b["legs"]) for b in baskets.values())
        max_concurrent = max(max_concurrent, total_legs)
        halt_new = total_legs >= fc2.FROZEN_V2["gov"]["legs_block"]
        if total_legs >= fc2.FROZEN_V2["gov"]["legs_alert"] and not any(x.startswith("LEGS_ALERT") for x in flags):
            flags.append(f"LEGS_ALERT {total_legs} @ {now}")
        if (not disable_pf_kill and n_baskets >= fc2.FROZEN_V2["gov"]["kill_min_baskets"]
                and gl_legs > 0 and gp_legs / gl_legs < fc2.FROZEN_V2["gov"]["kill_pf_legs"]):
            verdict = f"FAILED_KILL (PF_KILL {gp_legs / gl_legs:.2f})"
            kill_time = now
            for dr in list(baskets):
                close_basket(baskets[dr], now, i, "KILL_FLATTEN")
            break
        last_tick_t = now
        # 1b) Optional causal weekend flatten (before Friday market close)
        if weekend_flatten and flatten_now[i]:
            for direction in ("BUY", "SELL"):
                b = baskets.get(direction)
                if b is not None:
                    close_basket(b, now, i, "WEEKEND_FLATTEN")
        # 2) Entries (causal: candidate entry_ts <= now)
        active_legs = [h2.Leg(0, m["side"], 0.0, 0.0, None) for m in legs_by_idx.values()]
        while p < n_c and cand_t[p] <= now:
            side = cand_side[p]
            admitted = (gate.admit(side, active_legs, str(trend[i])) and not halt_new
                        and not (weekend_flatten and flatten_now[i]))
            if admitted and pyramid_cap is not None and side in baskets \
                    and baskets[side]["total_legs"] >= pyramid_cap:
                admitted = False
                n_pyramid_blocked += 1
            if admitted and entry_filter is not None and not entry_filter(side, i):
                admitted = False
                n_filter_blocked += 1
            if admitted:
                ticket_seq += 1
                entry_px, vol = cand_px[p], cand_vol[p]
                b = baskets.get(side)
                if b is None:
                    basket_seq += 1
                    delta = sampler.sample_delta() if sampler else delta_fixed
                    baskets[side] = {
                        "bid": basket_seq, "direction": side, "delta": delta,
                        "open_ts": now, "legs": [], "vwap_num": 0.0, "vol_sum": 0.0,
                        "total_pnl": 0.0, "total_legs": 0,
                    }
                    b = baskets[side]
                legs_by_idx[p] = {"ticket": ticket_seq, "side": side, "vol": vol,
                                  "entry_px": entry_px, "entry_ts": now}
                active_legs.append(h2.Leg(ticket_seq, side, vol, entry_px, None))
                b["legs"].append(p)
                b["total_legs"] += 1
                b["vwap_num"] += entry_px * vol
                b["vol_sum"] += vol
            p += 1
        # 3) Basket TP on real tick bid/ask
        for direction in ("BUY", "SELL"):
            b = baskets.get(direction)
            if b is None:
                continue
            sign = 1.0 if direction == "BUY" else -1.0
            vwap = b["vwap_num"] / b["vol_sum"]
            target = vwap + sign * b["delta"] * PIP
            hit = (b_px >= target) if direction == "BUY" else (a_px <= target)
            if hit:
                close_basket(b, now, i, "LIMIT_ARM")
        # 3a) Optional hard basket hold cap (research only; TP has priority on ties)
        if max_basket_hold_sec is not None:
            for direction in ("BUY", "SELL"):
                b = baskets.get(direction)
                if b is not None and now - b["open_ts"] >= max_basket_hold_sec:
                    close_basket(b, now, i, "TIME_CAP_48H")
        # 3b) Optional Abandoned Basket Rescue (research only; 1-minute cadence)
        if (rescue is not None and h4_grad is not None and h4_idx is not None
                and baskets and i % 60 == 0):
            from abandoned_basket_rescue import BasketSnapshot, H4Context
            h4_ctx = H4Context(gradient=float(h4_grad[h4_idx[i]]), atr_pips=0.0)
            now_dt = datetime.fromtimestamp(now, timezone.utc)
            for direction in ("BUY", "SELL"):
                b = baskets.get(direction)
                if b is None:
                    continue
                sign = 1.0 if direction == "BUY" else -1.0
                vwap = b["vwap_num"] / b["vol_sum"]
                px = b_px if direction == "BUY" else a_px
                snap = BasketSnapshot(
                    direction=direction, vwap=vwap, current_price=px,
                    total_volume=b["vol_sum"], n_legs=b["total_legs"],
                    open_time=datetime.fromtimestamp(b["open_ts"], timezone.utc),
                    floating_pnl_pips=sign * (px - vwap) / PIP)
                close, _why = rescue.should_close(snap, h4_ctx, now_dt)
                if close:
                    close_basket(b, now, i, "ABANDONED_RESCUE")
        # 4) Natural broker exits (frozen candidates only)
        while close_order is not None and close_ptr < n_c and cand_exit_t[close_order[close_ptr]] <= now:
            ci = int(close_order[close_ptr])
            close_ptr += 1
            if ci not in legs_by_idx:
                continue
            m = legs_by_idx[ci]
            b = baskets.get(m["side"])
            if b is None:
                continue
            pnl = cand_native[ci] - COST * m["vol"]
            record_leg(b, m["entry_ts"], now, m["side"], pnl, "Natural_Exit",
                       m["entry_px"], m["vol"])
            del legs_by_idx[ci]
            b["legs"].remove(ci)
            b["vwap_num"] -= m["entry_px"] * m["vol"]
            b["vol_sum"] -= m["vol"]
            if not b["legs"]:
                finish_basket(b, now, "Natural_Exit")
    last_i = n - 1
    for direction in list(baskets):
        close_basket(baskets[direction], int(ts[last_i]), last_i, "END_OF_DATA")

    lp = [r["net_pnl_usd"] for r in leg_rows]
    bp = [r["net_pnl_usd"] for r in basket_rows]
    gp = sum(x for x in lp if x > 0)
    gl = sum(-x for x in lp if x < 0)
    bgp = sum(x for x in bp if x > 0)
    bgl = sum(-x for x in bp if x < 0)
    assert abs(sum(r["net_pnl_usd"] for r in leg_rows) - closed_pnl) <= 0.005 * len(leg_rows) + 0.05
    assert abs(sum(r["net_pnl_usd"] for r in basket_rows) - closed_pnl) <= 0.005 * len(leg_rows) + 0.05
    rep = {
        "test": mode, "arm": arm,
        "data": "Dukascopy XAUUSD real ticks 2026-07-01..2026-12-23 UTC (1s)",
        "config_hash": fc2.HASH_V2, "verdict": verdict,
        "kill_time_utc": datetime.fromtimestamp(kill_time, timezone.utc).isoformat() if kill_time else None,
        "n_baskets": n_baskets, "n_legs": n_legs_closed,
        "gross_profit_legs": round(gp, 2), "gross_loss_legs": round(gl, 2),
        "net": round(closed_pnl, 2), "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
        "pf_baskets": round(bgp / bgl, 2) if bgl > 0 else 99.0,
        "wr_leg_pct": round(100 * sum(1 for x in lp if x > 0) / len(lp), 2) if lp else 0.0,
        "wr_basket_pct": round(100 * sum(1 for x in bp if x > 0) / len(bp), 2) if bp else 0.0,
        "expectancy_leg": round(sum(lp) / len(lp), 2) if lp else 0.0,
        "expectancy_basket": round(sum(bp) / len(bp), 2) if bp else 0.0,
        "best_leg": round(max(lp), 2) if lp else 0.0, "worst_leg": round(min(lp), 2) if lp else 0.0,
        "best_basket": round(max(bp), 2) if bp else 0.0, "worst_basket": round(min(bp), 2) if bp else 0.0,
        "maxdd_closed": round(maxdd, 2), "worst_floating_open": round(worst_float_open, 2),
        "max_floating_dd": round(max_float_dd, 2), "max_concurrent_legs": max_concurrent,
        "legs_per_basket": round(n_legs_closed / n_baskets, 2) if n_baskets else 0.0,
        "mean_leg_hold_min": round(float(np.mean([r["hold_min"] for r in leg_rows])), 1) if leg_rows else 0.0,
        "median_leg_hold_min": round(float(np.median([r["hold_min"] for r in leg_rows])), 1) if leg_rows else 0.0,
        "mean_basket_hold_min": round(float(np.mean([r["hold_min"] for r in basket_rows])), 1) if basket_rows else 0.0,
        "median_basket_hold_min": round(float(np.median([r["hold_min"] for r in basket_rows])), 1) if basket_rows else 0.0,
        "close_reasons": dict(reasons), "n_filter_blocked": n_filter_blocked,
        "n_pyramid_blocked": n_pyramid_blocked, "flags": flags,
        "monthly": {m: {"n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                        "net": round(float(v["net"]), 2),
                        "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0,
                        "gp": round(float(v["gp"]), 2), "gl": round(float(v["gl"]), 2)}
                    for m, v in sorted(monthly.items())},
    }
    return {"report": rep, "legs": leg_rows, "baskets": basket_rows}

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mode", choices=("AUTONOMOUS_GS", "FROZEN_CANDIDATES", "both"), default="both")
    ap.add_argument("--arm", choices=("A", "B", "both"), default="both")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    print(f"[ticks] {len(ts):,} 1s rows from {d['raw_ticks']:,} raw ticks", flush=True)
    trend = tick_h1_trend(ts, mid)
    modes = ["AUTONOMOUS_GS", "FROZEN_CANDIDATES"] if args.mode == "both" else [args.mode]
    arms = ["A", "B"] if args.arm == "both" else [args.arm]
    all_reports: dict[str, Any] = {}
    for mode in modes:
        if mode == "AUTONOMOUS_GS":
            cands = autonomous_gs_entries(ts, bid, ask, mid)
            print(f"[cands] AUTONOMOUS_GS: {len(cands):,} entries", flush=True)
        else:
            cands = frozen_candidates(ROOT)
            print(f"[cands] FROZEN_CANDIDATES: {len(cands):,} entries", flush=True)
        for arm in arms:
            res = run_tick_engine(ts, bid, ask, trend, cands, arm, mode=mode)
            key = f"{mode}_{arm}"
            all_reports[key] = res["report"]
            (OUT / f"legs_{key}.csv").write_text(
                "\n".join([",".join(res["legs"][0].keys())]
                          + [",".join(str(v) for v in r.values()) for r in res["legs"]]) + "\n",
                encoding="utf-8")
            (OUT / f"baskets_{key}.csv").write_text(
                "\n".join([",".join(res["baskets"][0].keys())]
                          + [",".join(str(v) for v in r.values()) for r in res["baskets"]]) + "\n",
                encoding="utf-8")
            print(f"[{key}] {res['report']['verdict']} | net={res['report']['net']} "
                  f"PF_legs={res['report']['pf_legs']} baskets={res['report']['n_baskets']} "
                  f"legs={res['report']['n_legs']} MaxDD={res['report']['maxdd_closed']} "
                  f"float={res['report']['worst_floating_open']}", flush=True)
    (OUT / "reports_6m_ticks.json").write_text(
        json.dumps({"ticks": {"raw": d["raw_ticks"], "1s_rows": len(ts),
                              "from_utc": datetime.fromtimestamp(int(ts[0]), timezone.utc).isoformat(),
                              "to_utc": datetime.fromtimestamp(int(ts[-1]), timezone.utc).isoformat(),
                              "median_spread_usd": round(float(np.median(ask - bid)), 3)},
                    "reports": all_reports}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
