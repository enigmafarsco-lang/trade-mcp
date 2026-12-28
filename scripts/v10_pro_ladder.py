#!/usr/bin/env python3
"""V10-PRO-LADDER pre-registered experiment on own 1s data (ORDERS=0).

Usage: python3 scripts/v10_pro_ladder.py is|oos|report
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from forward_test.frozen_config_v10_pro_ladder import HASH_V10, V10_CONFIG  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402
from scripts.v6_conditional_experiment import score_of  # noqa: E402
from trade_mcp.v3_48h_engine import run_v3_48h_segments  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v10_pro"
OUT.mkdir(exist_ok=True)
MONTHS = V10_CONFIG["months"]
IS = V10_CONFIG["is_months"]
OOS = V10_CONFIG["oos_months"]
DATA = ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz"


def month_bounds(ym: str) -> tuple[int, int]:
    d = datetime.strptime(ym, "%Y-%m").replace(tzinfo=timezone.utc)
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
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


def make_gate(mid: np.ndarray, gate_name: str | None):
    if gate_name in (None, "NONE"):
        return None
    g = V10_CONFIG["gates"][gate_name]
    th = float(g["steep_pips_per_s"])
    nb = g["no_brake_ratio"]

    def gate(i: int, side: str) -> bool:
        if i < 300:
            return False
        sign = 1.0 if side == "BUY" else -1.0
        if sign * (mid[i] - mid[i - 300]) / 300 / 0.1 < th:
            return False
        if nb is None:
            return True
        return sign * (mid[i] - mid[i - 60]) / 60 / 0.1 >= nb * sign * (mid[i - 60] - mid[i - 300]) / 240 / 0.1

    return gate


def combos():
    out = [(d, g, s) for d in ("PRO",)
           for g in V10_CONFIG["gates"] for s in V10_CONFIG["step_grid_pips"]]
    out.extend(V10_CONFIG["controls"])
    return out


def cfg_for(direction: str, step: int, gate_name: str) -> dict:
    c = dict(V10_CONFIG["fixed"])
    c.update({"id": f"V10_{direction}_{gate_name}_S{step}", "step_pips": step,
              "ladder_direction": direction})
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
    cache_p = OUT / f"{tag}.json"
    raw = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {}
    for d, g, s in combos():
        k = f"{d}__{g}__S{s}"
        if k in raw:
            continue
        cfg = cfg_for(d, s, g)
        raw[k] = {}
        for ym in months:
            rows, mid = db[ym]
            gate = make_gate(mid, g)
            raw[k][ym] = {}
            for arm in V10_CONFIG["arms"]:
                raw[k][ym][arm] = run_v4_basket_engine(
                    rows, arm=arm, lot=V10_CONFIG["lot"], cfg=cfg,
                    pattern_gate=gate, exit_policy=V10_CONFIG["exit_policy"])
            print(k, ym, "A", raw[k][ym]["A"]["summary"]["net_usd"],
                  "B", raw[k][ym]["B"]["summary"]["net_usd"], flush=True)
        cache_p.write_text(json.dumps(raw), encoding="utf-8")
    return raw


def scores_table(raw, months, tag):
    scores = []
    for k, bym in raw.items():
        if not isinstance(bym.get(months[0]), dict):
            continue
        a = aggregate([bym[m]["A"] for m in months])
        b = aggregate([bym[m]["B"] for m in months])
        scores.append({"key": k, "score": score_of(a, b), "A": a, "B": b})
    scores.sort(key=lambda r: r["score"], reverse=True)
    for r in scores:
        a, b = r["A"], r["B"]
        print(f"{tag} {r['key']:34s} score={r['score']:.4f} "
              f"A depth={a['legs_per_basket']:.2f} net={a['net_usd']:+.2f} PF={a['pf_legs']:.2f} "
              f"float={a['worst_floating_open']:.2f} | B depth={b['legs_per_basket']:.2f} "
              f"net={b['net_usd']:+.2f} PF={b['pf_legs']:.2f} float={b['worst_floating_open']:.2f}")
    (OUT / f"{tag}_scores.json").write_text(json.dumps(scores), encoding="utf-8")
    return scores


def baseline(db):
    out = {m: {} for m in MONTHS}
    for ym in MONTHS:
        rows, _ = db[ym]
        for arm in V10_CONFIG["arms"]:
            out[ym][arm] = run_v3_48h_segments(rows, arm=arm, lot=V10_CONFIG["lot"])
    return out


def verdict_for(raw, sel, base):
    pc = V10_CONFIG["pass_criteria"]
    agg = {arm: aggregate([raw[sel][m][arm] for m in OOS]) for arm in V10_CONFIG["arms"]}
    b_agg = {arm: aggregate([base[m][arm] for m in OOS]) for arm in V10_CONFIG["arms"]}
    checks = {
        "pf_both_arms": all(agg[a]["pf_legs"] >= pc["oos_min_pf_both_arms"] for a in V10_CONFIG["arms"]),
        "net_positive_every_oos_month": all(raw[sel][m][a]["summary"]["net_usd"] > 0
                                            for m in OOS for a in V10_CONFIG["arms"]),
        "no_gt48h_every_oos_month": all(raw[sel][m][a]["summary"]["n_gt48h"] == 0
                                        for m in OOS for a in V10_CONFIG["arms"]),
        "float_ceiling": all(agg[a]["worst_floating_open"] >= pc["oos_min_worst_floating_open"]
                             for a in V10_CONFIG["arms"]),
        "depth_gain_20pct": all(
            agg[a]["legs_per_basket"] >= b_agg[a]["legs_per_basket"]
            * (1 + pc["min_depth_gain_vs_v3_pct"] / 100) for a in V10_CONFIG["arms"]),
    }
    checks["PASS"] = all(checks.values())
    return {"hash": HASH_V10, "selected": sel, "checks": checks,
            "selected_agg": agg, "baseline_agg": b_agg}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "report"
    if mode == "is":
        scores_table(run_grid(IS, "is"), IS, "is")
    elif mode == "oos":
        sel = scores_table(json.loads((OUT / "is.json").read_text(encoding="utf-8")), IS, "is")[0]["key"]
        raw = run_grid(OOS, "oos")
        scores_table(raw, OOS, "oos")
        base = baseline(data_by_month())
        (OUT / "baseline.json").write_text(json.dumps(
            {m: {a: {"summary": r["summary"]} for a, r in d.items()} for m, d in base.items()}),
            encoding="utf-8")
        v = verdict_for(raw, sel, base)
        (OUT / "verdict.json").write_text(json.dumps(v), encoding="utf-8")
        print("SELECTED", sel, "CHECKS", json.dumps(v["checks"]))
    elif mode == "report":
        v = json.loads((OUT / "verdict.json").read_text(encoding="utf-8"))
        print("hash", v["hash"], "selected", v["selected"], "PASS", v["checks"]["PASS"])
