#!/usr/bin/env python3
"""Run the pre-registered V4-BASKET pyramid grid (IS select -> single OOS check)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from forward_test.frozen_config_v4_basket import V4_CONFIG, verify_lock_v4  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v4_basket"
OUT.mkdir(exist_ok=True)


def month_bounds(ym: str) -> tuple[int, int]:
    y, m = (int(x) for x in ym.split("-"))
    a = int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp())
    b = int(datetime(y + (m == 12), (m % 12) + 1, 1, tzinfo=timezone.utc).timestamp())
    return a, b


def run_chunk(ts, bid, ask, lo, hi, cfg, arm):
    m = (ts >= lo) & (ts < hi)
    rows = list(zip(ts[m].tolist(), bid[m].tolist(), ask[m].tolist(), strict=False))
    return run_v4_basket_engine(rows, arm=arm, lot=0.01, cfg=cfg)


def aggregate(results):
    lp = [x for r in results for x in r["legs"]]
    bp = [x for r in results for x in r["baskets"]]
    gp = sum(x["net_pnl_usd"] for x in lp if x["net_pnl_usd"] > 0)
    gl = sum(-x["net_pnl_usd"] for x in lp if x["net_pnl_usd"] < 0)
    return {
        "n_baskets": len(bp), "n_legs": len(lp),
        "legs_per_basket": round(len(lp) / len(bp), 3) if bp else 0.0,
        "net_usd": round(sum(x["net_pnl_usd"] for x in lp), 2),
        "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
        "worst_floating_open": round(min(r["summary"]["worst_floating_open"] for r in results), 2),
        "max_basket_hold_h": round(max(r["summary"]["max_basket_hold_h"] for r in results), 2),
        "n_gt48h": sum(r["summary"]["n_gt48h"] for r in results),
        "n_time_cap_closed": sum(r["summary"]["n_time_cap_closed"] for r in results),
        "n_weekend_flatten": sum(r["summary"]["n_weekend_flatten"] for r in results),
        "n_pyramid_legs": sum(r["summary"]["n_pyramid_legs"] for r in results),
        "verdict": "FAILED_KILL" if any(r["verdict"].startswith("FAILED") for r in results) else "RUNNING",
        "monthly": {x["month"]: {"n_legs": x["n_legs"], "net_usd": x["net_usd"]}
                    for r in results for x in r["monthly"]},
    }


def is_safe(arms_res):
    return all(r["n_gt48h"] == 0 and r["max_basket_hold_h"] <= 48.01
               and r["verdict"] == "RUNNING" for r in arms_res.values())


def main():
    lock = verify_lock_v4()
    z = np.load(ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz")
    ts, bid, ask = z["ts"], z["bid"], z["ask"]
    is_months = V4_CONFIG["split"]["in_sample_months"]
    oos_months = V4_CONFIG["split"]["out_of_sample_months"]
    is_bounds = [(m, *month_bounds(m)) for m in is_months]
    oos_bounds = [(m, *month_bounds(m)) for m in oos_months]

    stage = sys.argv[1] if len(sys.argv) > 1 else "is"
    if stage == "is":
        out = {}
        for cfg in V4_CONFIG["grid"]:
            cid = cfg["id"]
            arms = {}
            for arm in V4_CONFIG["arms"]:
                parts = [run_chunk(ts, bid, ask, lo, hi, cfg, arm) for _m, lo, hi in is_bounds]
                arms[arm] = aggregate(parts)
            depth = sum(a["legs_per_basket"] for a in arms.values()) / len(arms)
            pf = sum(a["pf_legs"] for a in arms.values()) / len(arms)
            fl = max(abs(a["worst_floating_open"]) for a in arms.values())
            out[cid] = {"cfg": cfg, "safe": is_safe(arms), "depth": round(depth, 3),
                        "pf": round(pf, 2), "abs_float": fl, "arms": arms}
            print(f"IS {cid:24s} safe={out[cid]['safe']} depth={depth:.2f} pf={pf:.2f} "
                  f"net={arms['A']['net_usd']}/{arms['B']['net_usd']} "
                  f"float={arms['A']['worst_floating_open']}/{arms['B']['worst_floating_open']}", flush=True)
        (OUT / "is_grid.json").write_text(json.dumps({"hash": lock, "results": out}, indent=1), encoding="utf-8")
        sel = [k for k, v in out.items() if v["safe"]]
        sel.sort(key=lambda k: (-out[k]["depth"], -out[k]["pf"], out[k]["abs_float"]))
        print("SELECTED FOR OOS:", sel[:2])
    elif stage == "oos":
        ids = sys.argv[2:] or ["P0_V3_BASE", "P1_STEP50_L6_F1"]
        grid = {c["id"]: c for c in V4_CONFIG["grid"]}
        out = {}
        for cid in ids:
            cfg = grid[cid]
            arms = {}
            for arm in V4_CONFIG["arms"]:
                parts = [run_chunk(ts, bid, ask, lo, hi, cfg, arm) for _m, lo, hi in oos_bounds]
                arms[arm] = aggregate(parts)
            c = V4_CONFIG["pass_criteria"]
            passed = all(
                a["legs_per_basket"] >= c["legs_per_basket_mean_min"]
                and a["n_gt48h"] <= c["n_gt48h_max"]
                and a["max_basket_hold_h"] <= c["max_basket_hold_h_max"]
                and a["verdict"] == c["verdict"]
                and a["net_usd"] > c["net_usd_min_gt"]
                and a["pf_legs"] >= c["pf_legs_min"]
                and a["worst_floating_open"] >= c["worst_floating_open_min"]
                for a in arms.values()
            )
            out[cid] = {"cfg": cfg, "pass": passed, "arms": arms}
            print(f"OOS {cid:24s} PASS={passed} depth={arms['A']['legs_per_basket']}/{arms['B']['legs_per_basket']} "
                  f"net={arms['A']['net_usd']}/{arms['B']['net_usd']} "
                  f"pf={arms['A']['pf_legs']}/{arms['B']['pf_legs']} "
                  f"float={arms['A']['worst_floating_open']}/{arms['B']['worst_floating_open']} "
                  f"maxhold={arms['A']['max_basket_hold_h']}/{arms['B']['max_basket_hold_h']} "
                  f"gt48={arms['A']['n_gt48h']}/{arms['B']['n_gt48h']}", flush=True)
        (OUT / "oos_results.json").write_text(json.dumps({"hash": lock, "results": out}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
