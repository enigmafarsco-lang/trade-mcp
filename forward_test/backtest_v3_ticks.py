#!/usr/bin/env python3
"""Evaluate user-supplied AdvancedRiskEngineV3 (v3.0 research) on 6-month real XAUUSD ticks.

Runs three entry streams x three spread configurations, all on the same downloaded
Dukascopy tick feed (2026-07-02..2026-12-23 UTC):
  streams: AUTONOMOUS_GS (causal GS entries from real ticks),
           FROZEN_CANDIDATES (exact history/optimized_trades.csv),
           AMIR_SEP (exact history/2026-09/amir_trades.csv — the Sep DD_KILL stream)
  configs: V3_DEFAULT (max_spread_pips=2.5, real bid/ask),
           V3_NO_SPREAD_CAP (real bid/ask, cap disabled),
           V3_V2_SPREAD (synthetic v2 spread 1.5 pips = $0.15, cap 2.5 passes)

FROZEN_V2 is NOT modified. No paper/live. Cost $20/lot added for comparability.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import advanced_risk_engine_v3 as v3  # noqa: E402
import backtest_6m_ticks as b6  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import tick_data_6m as td  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "runs_v3_ticks"
PIP, USD_PIP_LOT, COST = fc2.PIP, fc2.USD_PIP_LOT, fc2.COST_USD_PER_LOT


def build_bars(ts: np.ndarray, mid: np.ndarray) -> dict[str, Any]:
    """Strictly closed H1/H4 closes and v3 EMA gradients (causal, no look-ahead)."""
    m1_ts, m1_cl, _ = td.m1_and_h1(ts, mid)
    out: dict[str, Any] = {}
    for label, secs in (("h1", 3600), ("h4", 14400)):
        b_open = (m1_ts // secs) * secs
        bounds = np.flatnonzero(np.diff(b_open) != 0) + 1
        ends = np.concatenate((bounds, [len(b_open)]))
        closes = np.array([float(m1_cl[e - 1]) for e in ends], dtype=np.float64)
        bar_close = b_open[ends - 1].astype(np.int64) + secs
        grad = np.array([v3.AdvancedRiskEngineV3._calculate_ema_gradient(closes[:j + 1].tolist())
                         for j in range(len(closes))], dtype=np.float64)
        out[label + "_close"] = closes
        out[label + "_bar_close"] = bar_close
        out[label + "_grad"] = grad
        out[label + "_idx"] = (np.searchsorted(bar_close, ts, side="right") - 1).astype(np.int32)
    return out


def amir_sep_candidates() -> np.ndarray:
    rows = []
    with (ROOT / "history" / "2026-09" / "amir_trades.csv").open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            t0 = int(datetime.strptime(r["open_time"], "%Y.%m.%d %H:%M:%S")
                     .replace(tzinfo=timezone.utc).timestamp())
            t1 = int(datetime.strptime(r["close_time"], "%Y.%m.%d %H:%M:%S")
                     .replace(tzinfo=timezone.utc).timestamp())
            rows.append((t0, str(r["side"]).upper(), float(r["open_price"]),
                         float(r["lot"]), t1, float(r["pnl_usd"])))
    rows.sort(key=lambda x: (x[0], x[4]))
    return np.array(rows, dtype=object).reshape(-1, 6)


def run_v3(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray, mid: np.ndarray,
           bars: dict[str, Any], cands: np.ndarray, *, label: str,
           spread_mode: str, base_tp_pips: float = 50.0,
           min_decay_tp_pips: float = 10.0, max_spread_pips: float = 2.5,
           legacy_pnl_formula: bool = False) -> dict[str, Any]:
    eng = v3.AdvancedRiskEngineV3(
        base_tp_pips=base_tp_pips, min_decay_tp_pips=min_decay_tp_pips,
        max_spread_pips=max_spread_pips, legacy_pnl_formula=legacy_pnl_formula)
    h1_c, h4_c = bars["h1_close"], bars["h4_close"]
    j1_all, j4_all = bars["h1_idx"], bars["h4_idx"]
    if spread_mode == "v2_spread":
        b_px_all = mid - fc2.HALF_SPREAD
        a_px_all = mid + fc2.HALF_SPREAD
    else:
        b_px_all, a_px_all = bid, ask

    cand_t = np.array([int(x[0]) for x in cands], dtype=np.int64)
    cand_side = [str(x[1]).upper() for x in cands]
    cand_px = [float(x[2]) for x in cands]
    cand_vol = [float(x[3]) for x in cands]
    n_c = len(cands)
    p = 0
    ticket = 0
    closed_pnl = 0.0
    gp = 0.0
    gl = 0.0
    peak = 0.0
    maxdd = 0.0
    worst_float_open = 0.0
    max_hold_h = 0.0
    leg_holds: list[float] = []
    leg_pnls: list[float] = []
    basket_pnls: list[float] = []
    basket_holds: list[float] = []
    reasons: dict[str, int] = defaultdict(int)
    gate_reasons: dict[str, int] = defaultdict(int)
    monthly: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    last_entry_sec = int(cand_t[-1]) if n_c else int(ts[0])
    start_i = int(np.searchsorted(ts, cand_t[0], side="left")) if n_c else 0
    snap = v3.MarketDataSnapshot(datetime.fromtimestamp(int(ts[0]), timezone.utc),
                                 0.0, 0.0, 0.0, [], [])
    exit_snap = v3.MarketDataSnapshot(datetime.fromtimestamp(int(ts[0]), timezone.utc),
                                      0.0, 0.0, 0.0, [], [])

    def month_of(t: int) -> str:
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m")

    def close_all(exit_t: int, i: int, why: str) -> None:
        nonlocal closed_pnl, gp, gl, peak, maxdd, max_hold_h
        legs = list(eng.open_legs.values())
        direction = legs[0].direction
        ref = float(b_px_all[i] if direction == "BUY" else a_px_all[i])
        sign = 1.0 if direction == "BUY" else -1.0
        tot = 0.0
        first_t = min(int(leg.open_time.timestamp()) for leg in legs)
        for leg in legs:
            pnl = sign * (ref - leg.open_price) / PIP * USD_PIP_LOT * leg.volume - COST * leg.volume
            tot += pnl
            gp += max(pnl, 0.0)
            gl += max(-pnl, 0.0)
            leg_pnls.append(pnl)
            hold_h = (exit_t - int(leg.open_time.timestamp())) / 3600.0
            leg_holds.append(hold_h)
            max_hold_h = max(max_hold_h, hold_h)
        closed_pnl += tot
        basket_pnls.append(tot)
        basket_holds.append((exit_t - first_t) / 3600.0)
        peak = max(peak, closed_pnl)
        maxdd = max(maxdd, peak - closed_pnl)
        reasons[why] += 1
        mon = monthly[month_of(exit_t)]
        mon["net"] += tot
        mon["n_baskets"] += 1
        mon["n_legs"] += len(legs)
        mon["gp"] += sum(x for x in leg_pnls[-len(legs):] if x > 0)
        mon["gl"] += sum(-x for x in leg_pnls[-len(legs):] if x < 0)
        eng.open_legs.clear()

    for i in range(start_i, len(ts)):
        now = int(ts[i])
        b_px, a_px = float(b_px_all[i]), float(a_px_all[i])
        snap.time = datetime.fromtimestamp(now, timezone.utc)
        snap.bid, snap.ask = b_px, a_px
        # 1) v3 basket exit (decay TP / emergency kill)
        if eng.open_legs:
            direction = next(iter(eng.open_legs.values())).direction
            vwap = sum(leg.open_price * leg.volume for leg in eng.open_legs.values()) / sum(
                leg.volume for leg in eng.open_legs.values())
            sign = 1.0 if direction == "BUY" else -1.0
            fl = sign * ((b_px if direction == "BUY" else a_px) - vwap) / PIP * USD_PIP_LOT * sum(
                leg.volume for leg in eng.open_legs.values())
            worst_float_open = min(worst_float_open, fl)
            exit_snap.time = snap.time
            exit_snap.bid, exit_snap.ask = b_px, a_px
            res = eng.evaluate_basket_exit(exit_snap)
            if res["action"] == "CLOSE_ALL":
                close_all(now, i, res["reason"].split(" ")[0])
        # 2) v3 entry gatekeeper on candidates
        while p < n_c and cand_t[p] <= now:
            side, px, vol = cand_side[p], cand_px[p], cand_vol[p]
            j1, j4 = int(j1_all[i]), int(j4_all[i])
            snap.h1_closes = [] if j1 < 0 else h1_c[:j1 + 1].tolist()
            snap.h4_closes = [] if j4 < 0 else h4_c[:j4 + 1].tolist()
            ok, reason = eng.evaluate_entry_filters(side, snap)
            gate_reasons[reason.split(" (")[0]] += 1
            if ok:
                ticket += 1
                eng.open_legs[ticket] = v3.TradeLeg(
                    ticket, side, vol, px, datetime.fromtimestamp(now, timezone.utc))
            p += 1
        if now > last_entry_sec + 14 * 86400 and not eng.open_legs:
            break
    if eng.open_legs:
        close_all(int(ts[-1]), len(ts) - 1, "END_OF_DATA")

    return {
        "label": label, "stream": label.split("__")[0], "spread_mode": spread_mode,
        "cap_pips": max_spread_pips, "candidates": n_c,
        "admitted": gate_reasons.get("ADMITTED", 0),
        "gate_reasons": dict(gate_reasons), "close_reasons": dict(reasons),
        "n_baskets": len(basket_pnls), "n_legs": len(leg_pnls),
        "net": round(closed_pnl, 2),
        "gp": round(gp, 2), "gl": round(gl, 2),
        "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
        "maxdd_closed": round(maxdd, 2),
        "worst_floating_open": round(worst_float_open, 2),
        "max_leg_hold_h": round(max_hold_h, 2),
        "p90_leg_hold_h": round(float(np.percentile(leg_holds, 90)), 2) if leg_holds else 0.0,
        "p95_leg_hold_h": round(float(np.percentile(leg_holds, 95)), 2) if leg_holds else 0.0,
        "median_leg_hold_h": round(float(np.median(leg_holds)), 2) if leg_holds else 0.0,
        "median_basket_hold_h": round(float(np.median(basket_holds)), 2) if basket_holds else 0.0,
        "baskets_le_4h": sum(1 for x in basket_holds if x <= 4.0),
        "baskets_4_24h": sum(1 for x in basket_holds if 4.0 < x <= 24.0),
        "baskets_24_72h": sum(1 for x in basket_holds if 24.0 < x <= 72.0),
        "baskets_gt_72h": sum(1 for x in basket_holds if x > 72.0),
        "baskets_gt_24h": sum(1 for x in basket_holds if x > 24.0),
        "baskets_gt_153h": sum(1 for x in basket_holds if x > 153.0),
        "monthly": {m: {"n_baskets": int(v["n_baskets"]), "n_legs": int(v["n_legs"]),
                        "net": round(float(v["net"]), 2),
                        "pf_legs": round(float(v["gp"] / v["gl"]), 2) if v["gl"] > 0 else 99.0}
                    for m, v in sorted(monthly.items())},
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    print("[bars] computing causal closed H1/H4 gradients...", flush=True)
    bars = build_bars(ts, mid)
    streams = {
        "AUTONOMOUS_GS": b6.autonomous_gs_entries(ts, bid, ask, mid),
        "FROZEN_CANDIDATES": b6.frozen_candidates(ROOT),
        "AMIR_SEP": amir_sep_candidates(),
    }
    configs = [
        ("V3_DEFAULT", "real", dict(max_spread_pips=2.5)),
        ("V3_NO_SPREAD_CAP", "real", dict(max_spread_pips=1e6)),
        ("V3_V2_SPREAD", "v2_spread", dict(max_spread_pips=2.5)),
    ]
    results: dict[str, Any] = {}
    for sname, cands in streams.items():
        for cname, smode, kw in configs:
            key = f"{sname}__{cname}"
            r = run_v3(ts, bid, ask, mid, bars, cands, label=key, spread_mode=smode, **kw)
            results[key] = r
            print(f"[{key}] cand={r['candidates']} adm={r['admitted']} "
                  f"baskets={r['n_baskets']} legs={r['n_legs']} net={r['net']} "
                  f"PF={r['pf_legs']} MaxDD={r['maxdd_closed']} float={r['worst_floating_open']} "
                  f"maxhold={r['max_leg_hold_h']}h >24h={r['baskets_gt_24h']}", flush=True)
    (OUT / "reports_v3_ticks.json").write_text(
        json.dumps({"ticks": {"raw": d["raw_ticks"], "1s_rows": len(ts),
                              "spread_pips_median": round(float(np.median((ask - bid) / PIP)), 2),
                              "pct_seconds_spread_le_2_5": round(
                                  100 * float(np.mean((ask - bid) / PIP <= 2.5)), 3)},
                    "results": results}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
