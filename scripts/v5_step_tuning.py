#!/usr/bin/env python3
"""Run pre-registered V5-STEP-TUNING sweep (one factor: step_pips)."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from forward_test.frozen_config_v5_step_tuning import V5_CONFIG, verify_lock_v5  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v5_step"
OUT.mkdir(exist_ok=True)
MONTHS = ["2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]


def month_bounds(ym: str) -> tuple[int, int]:
    y, m = (int(x) for x in ym.split("-"))
    a = int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp())
    b = int(datetime(y + (m == 12), (m % 12) + 1, 1, tzinfo=timezone.utc).timestamp())
    return a, b


def cfg_for(step, base):
    c = dict(base)
    c.update({"id": f"STEP_{step}", "step_pips": step, "max_legs": 6,
              "lot_mult": 1.0, "max_lot": 0.01, "delta_mult": 1.0, "f1_addon": False})
    return c


def month_stats(res):
    s = res["summary"]
    return {"n_baskets": s["n_baskets"], "n_legs": s["n_legs"],
            "legs_per_basket": s["legs_per_basket"], "net_usd": s["net_usd"],
            "pf_legs": s["pf_legs"], "gp": s["gross_profit_legs"], "gl": s["gross_loss_legs"],
            "worst_floating_open": s["worst_floating_open"],
            "max_basket_hold_h": s["max_basket_hold_h"], "n_gt48h": s["n_gt48h"],
            "n_time_cap_closed": s["n_time_cap_closed"],
            "n_weekend_flatten": s["n_weekend_flatten"],
            "n_pyramid_legs": s["n_pyramid_legs"], "verdict": res["verdict"]}


def agg(parts):
    def g(k): return sum(p[k] for p in parts)
    nb, nl = g("n_baskets"), g("n_legs")
    gp, gl = g("gp"), g("gl")
    return {"n_baskets": nb, "n_legs": nl,
            "legs_per_basket": round(nl / nb, 3) if nb else 0.0,
            "net_usd": round(g("net_usd"), 2),
            "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
            "worst_floating_open": round(min(p["worst_floating_open"] for p in parts), 2),
            "max_basket_hold_h": round(max(p["max_basket_hold_h"] for p in parts), 2),
            "n_gt48h": g("n_gt48h"), "n_time_cap_closed": g("n_time_cap_closed"),
            "n_weekend_flatten": g("n_weekend_flatten"), "n_pyramid_legs": g("n_pyramid_legs"),
            "verdict": "FAILED_KILL" if any(p["verdict"].startswith("FAILED") for p in parts) else "RUNNING"}


def agg_exact(results):
    lp = [x["net_pnl_usd"] for r in results for x in r["legs"]]
    gp = sum(x for x in lp if x > 0)
    gl = sum(-x for x in lp if x < 0)
    a = agg([month_stats(r) for r in results])
    a["pf_legs"] = round(gp / gl, 2) if gl > 0 else 99.0
    return a


def sweep(part):
    lock = verify_lock_v5()
    z = np.load(ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz")
    ts, bid, ask = z["ts"], z["bid"], z["ask"]
    steps = V5_CONFIG["step_grid_pips"]
    sel = steps[:5] if part == 1 else steps[5:]
    cache_p = OUT / f"part{part}.json"
    cache = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {"hash": lock, "data": {}}
    base = V5_CONFIG["controlled_fixed"]
    for step in sel:
        key = f"STEP_{step}"
        if key in cache["data"]:
            print("cached", key, flush=True)
            continue
        cfg = cfg_for(step, base)
        per_arm = {}
        for arm in V5_CONFIG["arms"]:
            rows_by_month = {}
            for ym in MONTHS:
                lo, hi = month_bounds(ym)
                m = (ts >= lo) & (ts < hi)
                rows_by_month[ym] = list(zip(ts[m].tolist(), bid[m].tolist(),
                                             ask[m].tolist(), strict=False))
            results = [run_v4_basket_engine(rows_by_month[ym], arm=arm, lot=0.01, cfg=cfg)
                       for ym in MONTHS]
            per_arm[arm] = {"months": {ym: month_stats(r) for ym, r in zip(MONTHS, results, strict=False)},
                            "oos": agg_exact(results)}
            print(f"{key} {arm} OOS depth={per_arm[arm]['oos']['legs_per_basket']} "
                  f"net={per_arm[arm]['oos']['net_usd']} pf={per_arm[arm]['oos']['pf_legs']} "
                  f"float={per_arm[arm]['oos']['worst_floating_open']}", flush=True)
        cache["data"][key] = per_arm
        cache_p.write_text(json.dumps(cache), encoding="utf-8")
    return 0


def baseline():
    lock = verify_lock_v5()
    z = np.load(ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz")
    ts, bid, ask = z["ts"], z["bid"], z["ask"]
    base = V5_CONFIG["controlled_fixed"]
    cfg = cfg_for(None, base)
    out = {}
    for arm in V5_CONFIG["arms"]:
        results = []
        for ym in MONTHS:
            lo, hi = month_bounds(ym)
            m = (ts >= lo) & (ts < hi)
            rows = list(zip(ts[m].tolist(), bid[m].tolist(), ask[m].tolist(), strict=False))
            results.append(run_v4_basket_engine(rows, arm=arm, lot=0.01, cfg=cfg))
        out[arm] = {"months": {ym: month_stats(r) for ym, r in zip(MONTHS, results, strict=False)},
                    "oos": agg_exact(results)}
        print("BASELINE", arm, out[arm]["oos"], flush=True)
    (OUT / "baseline.json").write_text(json.dumps({"hash": lock, "data": out}), encoding="utf-8")
    return 0


def score_of(a, b):
    def sc(x):
        return (min(x["legs_per_basket"], 3.0) + 0.5 * min(x["pf_legs"], 2.0)
                + 0.002 * max(-3000.0, min(3000.0, x["net_usd"]))
                - 0.002 * max(0.0, -x["worst_floating_open"]))
    return (sc(a) + sc(b)) / 2


def report():
    data = {"BASELINE": json.loads((OUT / "baseline.json").read_text())["data"]}
    for part in (1, 2):
        p = OUT / f"part{part}.json"
        if p.exists():
            data.update(json.loads(p.read_text())["data"])
    folds = V5_CONFIG["folds"]
    rows = []
    for key, arms in data.items():
        fscores, safe = [], True
        for f in folds:
            st = {arm: agg([arms[arm]["months"][m] for m in f["test"]]) for arm in V5_CONFIG["arms"]}
            if any(st[arm]["n_gt48h"] != 0 or st[arm]["max_basket_hold_h"] > 48.01
                   or st[arm]["verdict"] != "RUNNING" for arm in st):
                safe = False
            fscores.append(score_of(st["A"], st["B"]))
        oos = {arm: arms[arm]["oos"] for arm in V5_CONFIG["arms"]}
        c = V5_CONFIG["pass_criteria"]
        passed = all(oos[arm]["legs_per_basket"] >= c["legs_per_basket_mean_min"]
                     and oos[arm]["n_gt48h"] <= c["n_gt48h_max"]
                     and oos[arm]["max_basket_hold_h"] <= c["max_basket_hold_h_max"]
                     and oos[arm]["verdict"] == c["verdict"]
                     and oos[arm]["net_usd"] > c["net_usd_min_gt"]
                     and oos[arm]["pf_legs"] >= c["pf_legs_min"]
                     and oos[arm]["worst_floating_open"] >= c["worst_floating_open_min"]
                     for arm in V5_CONFIG["arms"]) if key != "BASELINE" else False
        rows.append({"key": key, "safe_all_folds": safe,
                     "median_score": round(float(np.median(fscores)), 4),
                     "fold_scores": [round(x, 4) for x in fscores],
                     "pass_oos": passed, "oos": oos})
    rows.sort(key=lambda r: (-r["median_score"], 0 if r["key"].startswith("STEP_") else 1))
    (OUT / "report.json").write_text(json.dumps({"hash": verify_lock_v5(), "rows": rows}, indent=1),
                                     encoding="utf-8")
    for r in rows:
        print(f"{r['key']:10s} safe={str(r['safe_all_folds']):5s} med={r['median_score']:.3f} "
              f"folds={r['fold_scores']} PASS={r['pass_oos']} "
              f"OOS depth={r['oos']['A']['legs_per_basket']}/{r['oos']['B']['legs_per_basket']} "
              f"net={r['oos']['A']['net_usd']}/{r['oos']['B']['net_usd']} "
              f"pf={r['oos']['A']['pf_legs']}/{r['oos']['B']['pf_legs']} "
              f"float={r['oos']['A']['worst_floating_open']}/{r['oos']['B']['worst_floating_open']}", flush=True)
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "report"
    raise SystemExit({"sweep1": lambda: sweep(1), "sweep2": lambda: sweep(2),
                      "baseline": baseline, "report": report}[cmd]())
