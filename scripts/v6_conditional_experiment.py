#!/usr/bin/env python3
"""Run pre-registered V6 pattern-gated conditional basket experiment."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from forward_test.frozen_config_v6_conditional import V6_CONFIG, verify_lock_v6  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402
from scripts.v6_pattern_discovery import rolling_extrema  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v6_conditional"
OUT.mkdir(exist_ok=True)
MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
IS = V6_CONFIG["is_months"]
OOS = V6_CONFIG["oos_months"]


def month_bounds(ym: str) -> tuple[int, int]:
    y, m = (int(x) for x in ym.split("-"))
    a = int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp())
    b = int(datetime(y + (m == 12), (m % 12) + 1, 1, tzinfo=timezone.utc).timestamp())
    return a, b


def make_gate(mid: np.ndarray, window: int, thresh_usd: float):
    hi, lo = rolling_extrema(mid, window)
    def gate(i: int, side: str) -> bool:
        if np.isnan(hi[i]) or np.isnan(lo[i]):
            return False
        return bool((hi[i] - mid[i] <= thresh_usd) if side == "BUY" else (mid[i] - lo[i] <= thresh_usd))
    return gate


def aggregate(results):
    lp = [x["net_pnl_usd"] for r in results for x in r["legs"]]
    bp = [x["net_pnl_usd"] for r in results for x in r["baskets"]]
    gp, gl = sum(x for x in lp if x > 0), sum(-x for x in lp if x < 0)
    return {
        "n_baskets": len(bp), "n_legs": len(lp),
        "legs_per_basket": round(len(lp) / len(bp), 3) if bp else 0.0,
        "net_usd": round(sum(lp), 2), "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
        "worst_floating_open": round(min(r["summary"]["worst_floating_open"] for r in results), 2),
        "max_basket_hold_h": round(max(r["summary"]["max_basket_hold_h"] for r in results), 2),
        "n_gt48h": sum(r["summary"]["n_gt48h"] for r in results),
        "n_pyramid_legs": sum(r["summary"]["n_pyramid_legs"] for r in results),
        "verdict": "FAILED_KILL" if any(r["verdict"].startswith("FAILED") for r in results) else "RUNNING",
        "monthly": [{"month": m["month"], "net_usd": m["net_usd"], "n_legs": m["n_legs"]}
                    for r in results for m in r["monthly"]],
    }


def score_of(a, b):
    def sc(x):
        return (min(x["legs_per_basket"], 3.0) + 0.5 * min(x["pf_legs"], 2.0)
                + 0.002 * max(-3000.0, min(3000.0, x["net_usd"]))
                - 0.002 * max(0.0, -x["worst_floating_open"]))
    return (sc(a) + sc(b)) / 2


def cfg_for(step):
    c = dict(V6_CONFIG["fixed"])
    c.update({"id": f"COND_STEP_{step}", "step_pips": (None if step <= 0 else step)})
    return c


def run(step, months, arm, data_by_month, window, thresh):
    cfg = cfg_for(step)
    results = []
    for ym in months:
        rows, mid = data_by_month[ym]
        gate = make_gate(mid, window, thresh)
        results.append(run_v4_basket_engine(rows, arm=arm, lot=0.01, cfg=cfg, pattern_gate=gate))
    return aggregate(results)


def main():
    lock = verify_lock_v6()
    z = np.load(ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz")
    ts, bid, ask = z["ts"], z["bid"], z["ask"]
    data = {}
    for ym in MONTHS:
        lo, hi = month_bounds(ym)
        m = (ts >= lo) & (ts < hi)
        data[ym] = (list(zip(ts[m].tolist(), bid[m].tolist(), ask[m].tolist(), strict=False)),
                    0.5 * (bid[m] + ask[m]))
    mode = sys.argv[1] if len(sys.argv) > 1 else "is"
    window, thresh = (900, 0.50) if mode != "sens" else (300, 0.50)
    if mode in ("is", "sens"):
        out = {}
        for step in V6_CONFIG["step_grid_pips"]:
            arms = {arm: run(step, IS, arm, data, window, thresh) for arm in V6_CONFIG["arms"]}
            safe = all(a["n_gt48h"] == 0 and a["max_basket_hold_h"] <= 48.01
                       and a["verdict"] == "RUNNING" for a in arms.values())
            sc = score_of(arms["A"], arms["B"])
            out[f"STEP_{step}"] = {"safe": safe, "score": round(sc, 4), "arms": arms}
            print(f"{mode} STEP_{step:3d} safe={safe} score={sc:.3f} "
                  f"depth={arms['A']['legs_per_basket']}/{arms['B']['legs_per_basket']} "
                  f"net={arms['A']['net_usd']}/{arms['B']['net_usd']} "
                  f"pf={arms['A']['pf_legs']}/{arms['B']['pf_legs']} "
                  f"float={arms['A']['worst_floating_open']}/{arms['B']['worst_floating_open']}", flush=True)
        (OUT / f"{mode}_grid.json").write_text(json.dumps({"hash": lock, "window": window,
                                                           "thresh": thresh, "results": out}, indent=1),
                                               encoding="utf-8")
        sel = sorted([k for k, v in out.items() if v["safe"]], key=lambda k: -out[k]["score"])
        print("SELECTED:", sel[:2])
    elif mode == "oos":
        steps = [int(x) for x in sys.argv[2:]] or [50, 0]
        out = {}
        c = V6_CONFIG["pass_criteria"]
        for step in steps:
            arms = {arm: run(step, OOS, arm, data, 900, 0.50) for arm in V6_CONFIG["arms"]}
            passed = all(a["legs_per_basket"] >= c["legs_per_basket_mean_min"]
                         and a["n_gt48h"] <= c["n_gt48h_max"]
                         and a["max_basket_hold_h"] <= c["max_basket_hold_h_max"]
                         and a["verdict"] == c["verdict"]
                         and a["net_usd"] > c["net_usd_min_gt"]
                         and a["pf_legs"] >= c["pf_legs_min"]
                         and a["worst_floating_open"] >= c["worst_floating_open_min"]
                         for a in arms.values()) if step > 0 else False
            out[f"STEP_{step}"] = {"pass": passed, "arms": arms}
            print(f"OOS STEP_{step:3d} PASS={passed} "
                  f"depth={arms['A']['legs_per_basket']}/{arms['B']['legs_per_basket']} "
                  f"net={arms['A']['net_usd']}/{arms['B']['net_usd']} "
                  f"pf={arms['A']['pf_legs']}/{arms['B']['pf_legs']} "
                  f"float={arms['A']['worst_floating_open']}/{arms['B']['worst_floating_open']} "
                  f"gt48={arms['A']['n_gt48h']}/{arms['B']['n_gt48h']}", flush=True)
        (OUT / "oos_results.json").write_text(json.dumps({"hash": lock, "results": out}, indent=1),
                                              encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
