#!/usr/bin/env python3
"""V7-SLOPE-LADDER pre-registered experiment on own 1s data (ORDERS=0).

Usage: python3 scripts/v7_slope_ladder.py is|oos|report
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from forward_test.frozen_config_v7_slope_ladder import HASH_V7, V7_CONFIG  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402
from scripts.v6_conditional_experiment import score_of  # noqa: E402
from trade_mcp.v3_48h_engine import run_v3_48h_segments  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v7_slope"
OUT.mkdir(exist_ok=True)
MONTHS = V7_CONFIG["months"]
F = V7_CONFIG["features"]
DATA = ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz"


def month_bounds(ym: str) -> tuple[int, int]:
    d = datetime.strptime(ym, "%Y-%m").replace(tzinfo=timezone.utc)
    nxt = (d.replace(day=28) + __import__("datetime").timedelta(days=4)).replace(day=1)
    return int(d.timestamp()), int(nxt.timestamp())


def data_by_month():
    z = np.load(DATA)
    ts, bid, ask = z["ts"], z["bid"], z["ask"]
    out = {}
    for ym in MONTHS:
        lo, hi = month_bounds(ym)
        m = (ts >= lo) & (ts < hi)
        t_, b_, a_ = ts[m], bid[m], ask[m]
        out[ym] = (list(zip(t_.tolist(), b_.tolist(), a_.tolist(), strict=False)),
                   0.5 * (b_ + a_))
    return out


def make_gate(mid: np.ndarray, kind: str):
    if kind == "ALL":
        return None

    def gate(i: int, side: str) -> bool:
        if i < 300:
            return False
        v300 = (mid[i] - mid[i - 300]) / 300 / 0.1
        if abs(v300) < F["steep_pips_per_s"]:
            return False
        if kind == "STEEP":
            return True
        sign = 1.0 if side == "BUY" else -1.0
        v60 = (mid[i] - mid[i - 60]) / 60 / 0.1
        vpr = (mid[i - 60] - mid[i - 300]) / 240 / 0.1
        return sign * v60 >= F["no_brake_ratio"] * sign * vpr

    return gate


def cfg_for(step: int, gate_name: str) -> dict:
    c = dict(V7_CONFIG["fixed"])
    c.update({"id": f"V7_{gate_name}_STEP_{step}", "step_pips": step})
    return c


def aggregate(results: list[dict]) -> dict:
    gp = sum(x["summary"]["gross_profit_legs"] for x in results)
    gl = sum(x["summary"]["gross_loss_legs"] for x in results)
    nb = sum(x["summary"]["n_baskets"] for x in results)
    nl = sum(x["summary"]["n_legs"] for x in results)
    return {
        "n_baskets": nb, "n_legs": nl,
        "legs_per_basket": round(nl / nb, 3) if nb else 0.0,
        "net_usd": round(sum(x["summary"]["net_usd"] for x in results), 2),
        "pf_legs": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
        "worst_floating_open": round(min(x["summary"]["worst_floating_open"] for x in results), 2),
        "n_gt48h": sum(x["summary"]["n_gt48h"] for x in results),
        "max_basket_hold_h": round(max(x["summary"]["max_basket_hold_h"] for x in results), 2),
        "wr_leg_pct": round(100 * sum(x["summary"]["wr_leg_pct"] * x["summary"]["n_legs"]
                                      for x in results) / nl, 2) if nl else 0.0,
    }


def run_grid(months: list[str], tag: str):
    db = data_by_month()
    combos = [(g, s) for g in V7_CONFIG["gates"] for s in V7_CONFIG["step_grid_pips"]]
    cache_p = OUT / f"{tag}.json"
    raw = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {}
    for g, s in combos:
        key = f"{g}__{s}"
        if key in raw:
            continue
        cfg = cfg_for(s, g)
        raw[key] = {}
        for ym in months:
            rows, mid = db[ym]
            gate = make_gate(mid, g)
            raw[key][ym] = {}
            for arm in V7_CONFIG["arms"]:
                raw[key][ym][arm] = run_v4_basket_engine(
                    rows, arm=arm, lot=V7_CONFIG["lot"], cfg=cfg, pattern_gate=gate)
            print(key, ym, "A", raw[key][ym]["A"]["summary"]["net_usd"],
                  "B", raw[key][ym]["B"]["summary"]["net_usd"], flush=True)
        cache_p.write_text(json.dumps(raw), encoding="utf-8")
    return raw


def is_select(raw):
    scores = []
    for key, bym in raw.items():
        a = aggregate([bym[m]["A"] for m in V7_CONFIG["is_months"]])
        b = aggregate([bym[m]["B"] for m in V7_CONFIG["is_months"]])
        scores.append((score_of(a, b), key, a, b))
    scores.sort(reverse=True)
    for sc, key, a, b in scores:
        print(f"IS {key:22s} score={sc:.4f} A depth={a['legs_per_basket']:.2f} "
              f"net={a['net_usd']:+.2f} PF={a['pf_legs']:.2f} float={a['worst_floating_open']:.2f} "
              f"| B depth={b['legs_per_basket']:.2f} net={b['net_usd']:+.2f} "
              f"PF={b['pf_legs']:.2f} float={b['worst_floating_open']:.2f}")
    (OUT / "is_scores.json").write_text(json.dumps(
        [{"key": k, "score": sc, "A": a, "B": b} for sc, k, a, b in scores]), encoding="utf-8")
    return scores[0][1]


def baseline(db):
    out = {m: {} for m in MONTHS}
    for ym in MONTHS:
        rows, _ = db[ym]
        for arm in V7_CONFIG["arms"]:
            out[ym][arm] = run_v3_48h_segments(rows, arm=arm, lot=V7_CONFIG["lot"])
    return out


def oos_eval(raw, selected_key):
    db = data_by_month()
    base = baseline(db)
    (OUT / "baseline.json").write_text(json.dumps({m: {a: {"summary": r["summary"],
        "monthly": r["monthly"]} for a, r in d.items()} for m, d in base.items()}), encoding="utf-8")
    oos = V7_CONFIG["oos_months"]
    rows_out = {}
    for key in ["BASELINE", selected_key]:
        if key == "BASELINE":
            agg = {arm: aggregate([base[m][arm] for m in oos]) for arm in V7_CONFIG["arms"]}
            per = {m: {arm: base[m][arm]["summary"] for arm in V7_CONFIG["arms"]} for m in oos}
        else:
            agg = {arm: aggregate([raw[key][m][arm] for m in oos]) for arm in V7_CONFIG["arms"]}
            per = {m: {arm: raw[key][m][arm]["summary"] for arm in V7_CONFIG["arms"]} for m in oos}
        rows_out[key] = {"agg": agg, "per_month": per}
    ba = rows_out["BASELINE"]["agg"]
    sa = rows_out[selected_key]["agg"]
    pc = V7_CONFIG["pass_criteria"]
    checks = {
        "pf_both_arms": all(sa[a]["pf_legs"] >= pc["oos_min_pf_both_arms"] for a in V7_CONFIG["arms"]),
        "no_gt48h_every_oos_month": all(
            rows_out[selected_key]["per_month"][m][a]["n_gt48h"] == 0
            for m in oos for a in V7_CONFIG["arms"]),
        "net_positive_every_oos_month": all(
            rows_out[selected_key]["per_month"][m][a]["net_usd"] > 0
            for m in oos for a in V7_CONFIG["arms"]),
        "float_ceiling": all(sa[a]["worst_floating_open"] >= pc["oos_min_worst_floating_open"]
                             for a in V7_CONFIG["arms"]),
        "depth_gain_20pct": all(
            sa[a]["legs_per_basket"] >= ba[a]["legs_per_basket"] * (1 + pc["min_depth_gain_vs_v3_pct"] / 100)
            for a in V7_CONFIG["arms"]),
    }
    checks["PASS"] = all(checks.values())
    (OUT / "oos_result.json").write_text(json.dumps(
        {"hash": HASH_V7, "selected": selected_key, "checks": checks, "rows": rows_out}), encoding="utf-8")
    print("SELECTED", selected_key, "CHECKS", json.dumps(checks))


def report():
    d = json.loads((OUT / "oos_result.json").read_text(encoding="utf-8"))
    print("hash", d["hash"], "selected", d["selected"], "PASS", d["checks"]["PASS"])
    for key, v in d["rows"].items():
        for arm in ("A", "B"):
            a = v["agg"][arm]
            print(f"{key:22s} {arm} depth={a['legs_per_basket']:.3f} net={a['net_usd']:+.2f} "
                  f"PF={a['pf_legs']:.2f} float={a['worst_floating_open']:.2f} >48h={a['n_gt48h']}")
    # full monthly CSV (all 12 configs + baseline, all months, both arms)
    raw = json.loads((OUT / "is.json").read_text(encoding="utf-8"))
    base = json.loads((OUT / "baseline.json").read_text(encoding="utf-8"))
    flat = []
    for m in MONTHS:
        for arm in V7_CONFIG["arms"]:
            s = base[m][arm]["summary"]
            flat.append({"config": "BASELINE", "month": m, "arm": arm,
                         "net_usd": s["net_usd"], "n_legs": s["n_legs"],
                         "n_baskets": s["n_baskets"], "legs_per_basket": s["legs_per_basket"],
                         "pf_legs": s["pf_legs"], "worst_floating_open": s["worst_floating_open"],
                         "n_gt48h": s["n_gt48h"]})
    for key, bym in raw.items():
        for m in MONTHS:
            for arm in V7_CONFIG["arms"]:
                s = bym[m][arm]["summary"]
                flat.append({"config": key, "month": m, "arm": arm,
                             "net_usd": s["net_usd"], "n_legs": s["n_legs"],
                             "n_baskets": s["n_baskets"], "legs_per_basket": s["legs_per_basket"],
                             "pf_legs": s["pf_legs"], "worst_floating_open": s["worst_floating_open"],
                             "n_gt48h": s["n_gt48h"]})
    with (OUT / "monthly_all.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(flat[0].keys()))
        w.writeheader()
        w.writerows(flat)
    print("WROTE", OUT / "monthly_all.csv", len(flat), "rows")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "report"
    if mode == "is":
        sel = is_select(run_grid(V7_CONFIG["is_months"], "is"))
        print("IS_WINNER", sel)
    elif mode == "oos":
        sel = sys.argv[2] if len(sys.argv) > 2 else json.loads(
            (OUT / "is_scores.json").read_text(encoding="utf-8"))[0]["key"]
        oos_eval(json.loads((OUT / "is.json").read_text(encoding="utf-8")), sel)
    elif mode == "oos_all":
        sel = json.loads((OUT / "is_scores.json").read_text(encoding="utf-8"))[0]["key"]
        raw = run_grid(V7_CONFIG["oos_months"], "oos")
        oos_eval(raw, sel)
        oos = V7_CONFIG["oos_months"]
        summary = []
        for key, bym in raw.items():
            a = aggregate([bym[m]["A"] for m in oos])
            b = aggregate([bym[m]["B"] for m in oos])
            summary.append({"key": key, "A": a, "B": b, "score": score_of(a, b)})
            print(f"OOS {key:22s} A depth={a['legs_per_basket']:.2f} net={a['net_usd']:+.2f} "
                  f"PF={a['pf_legs']:.2f} float={a['worst_floating_open']:.2f} >48h={a['n_gt48h']} "
                  f"| B depth={b['legs_per_basket']:.2f} net={b['net_usd']:+.2f} "
                  f"PF={b['pf_legs']:.2f} float={b['worst_floating_open']:.2f} >48h={b['n_gt48h']}")
        (OUT / "oos_all_scores.json").write_text(json.dumps(summary), encoding="utf-8")
    elif mode == "report":
        report()
