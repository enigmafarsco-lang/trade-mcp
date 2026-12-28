#!/usr/bin/env python3
"""Full month-by-month comparison (months 06-12, both arms) for V3/V4/V5/V6 runs.

Standing requirement: every research/validation run ships complete per-month
tables, not only IS/OOS aggregates. Research replay only, ORDERS=0.
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402
from scripts.v6_conditional_experiment import make_gate, month_bounds  # noqa: E402
from trade_mcp.v3_48h_engine import run_v3_48h_segments  # noqa: E402

OUT = ROOT / "forward_test" / "runs_monthly_comp"
OUT.mkdir(exist_ok=True)
MONTHS = [f"2026-{m:02d}" for m in range(6, 13)]

CONFIGS = {
    "V3_BASE": {"step_pips": None},
    "V6_PATTERN_STEP15": {"step_pips": 15, "max_legs": 6, "lot_mult": 1.0,
                          "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False, "pattern": True},
    "V5_BLIND_STEP50": {"step_pips": 50, "max_legs": 6, "lot_mult": 1.0,
                        "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False},
    "V5_BLIND_STEP15": {"step_pips": 15, "max_legs": 6, "lot_mult": 1.0,
                        "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False},
    "V4_P2_STEP50_L10": {"step_pips": 50, "max_legs": 10, "lot_mult": 1.0,
                         "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": True},
}


def month_row(cid, arm, ym, res):
    s = res["summary"]
    cr = res["close_reasons"]
    return {
        "config": cid, "arm": arm, "month": ym,
        "n_baskets": s["n_baskets"], "n_legs": s["n_legs"],
        "legs_per_basket": s["legs_per_basket"],
        "net_usd": s["net_usd"], "pf_legs": s["pf_legs"],
        "worst_floating_open": s["worst_floating_open"],
        "max_basket_hold_h": s["max_basket_hold_h"],
        "n_gt48h": s["n_gt48h"],
        "time_cap": s["n_time_cap_closed"], "weekend_flatten": s["n_weekend_flatten"],
        "pyramid_legs": s.get("n_pyramid_legs", 0), "verdict": res["verdict"],
        "tp": cr.get("LIMIT_ARM", 0),
    }


def main():
    z = np.load(ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz")
    ts, bid, ask = z["ts"], z["bid"], z["ask"]
    keys = list(CONFIGS)
    part = sys.argv[1] if len(sys.argv) > 1 else "all"
    if part == "1":
        keys = keys[:3]
    elif part == "2":
        keys = keys[3:]
    cache_p = OUT / f"rows_{part}.json"
    rows = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else []
    for cid in keys:
        cfg = dict(CONFIGS[cid])
        use_pattern = bool(cfg.pop("pattern", False))
        cfg["id"] = cid
        for ym in MONTHS:
            lo, hi = month_bounds(ym)
            m = (ts >= lo) & (ts < hi)
            t_, b_, a_ = ts[m], bid[m], ask[m]
            rows_list = list(zip(t_.tolist(), b_.tolist(), a_.tolist(), strict=False))
            gate = make_gate(0.5 * (b_ + a_), 900, 0.50) if use_pattern else None
            for arm in ("A", "B"):
                res = (run_v3_48h_segments(rows_list, arm=arm, lot=0.01) if cid == "V3_BASE"
                       else run_v4_basket_engine(rows_list, arm=arm, lot=0.01, cfg=cfg,
                                                 pattern_gate=gate))
                rows.append(month_row(cid, arm, ym, res))
            print(cid, ym, "A", rows[-2]["net_usd"], "B", rows[-1]["net_usd"], flush=True)
        cache_p.write_text(json.dumps(rows), encoding="utf-8")
    with (OUT / f"monthly_{part}.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
