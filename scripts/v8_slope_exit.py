#!/usr/bin/env python3
"""V8-SLOPE-EXIT pre-registered experiment on own 1s data (ORDERS=0).

Usage: python3 scripts/v8_slope_exit.py is|oos|sens|report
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

from forward_test.frozen_config_v8_slope_exit import HASH_V8, V8_CONFIG  # noqa: E402
from forward_test.v4_basket_engine import run_v4_basket_engine  # noqa: E402
from scripts.v6_conditional_experiment import score_of  # noqa: E402
from trade_mcp.v3_48h_engine import run_v3_48h_segments  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v8_slope_exit"
OUT.mkdir(exist_ok=True)
MONTHS = V8_CONFIG["months"]
IS = V8_CONFIG["is_months"]
OOS = V8_CONFIG["oos_months"]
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


def make_gate(mid: np.ndarray, gate_name: str):
    th = V8_CONFIG["gates"][gate_name]["steep_pips_per_s"]

    def gate(i: int, side: str) -> bool:
        return i >= 300 and abs((mid[i] - mid[i - 300]) / 300 / 0.1) >= th

    return gate


def cfg_for(step: int, key: str) -> dict:
    c = dict(V8_CONFIG["fixed"])
    c.update({"id": f"V8_{key}_S{step}", "step_pips": step})
    return c


def aggregate(results: list[dict]) -> dict:
    gp = sum(x["summary"]["gross_profit_legs"] for x in results)
    gl = sum(x["summary"]["gross_loss_legs"] for x in results)
    nb = sum(x["summary"]["n_baskets"] for x in results)
    nl = sum(x["summary"]["n_legs"] for x in results)
    cr: dict[str, int] = {}
    for x in results:
        for k, v in x["close_reasons"].items():
            cr[k] = cr.get(k, 0) + int(v)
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
        "close_reasons": cr,
    }


def run_grid(months: list[str], tag: str, combos: list[tuple[str, str, int, dict | None]]):
    db = data_by_month()
    cache_p = OUT / f"{tag}.json"
    raw = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {}
    for gate_name, key, step, policy in combos:
        k = f"{gate_name}__{key}__S{step}"
        if k in raw:
            continue
        cfg = cfg_for(step, key)
        raw[k] = {"gate": gate_name, "exit": key, "step": step}
        for ym in months:
            rows, mid = db[ym]
            gate = make_gate(mid, gate_name)
            raw[k][ym] = {}
            for arm in V8_CONFIG["arms"]:
                raw[k][ym][arm] = run_v4_basket_engine(
                    rows, arm=arm, lot=V8_CONFIG["lot"], cfg=cfg,
                    pattern_gate=gate, exit_policy=policy)
            print(k, ym, "A", raw[k][ym]["A"]["summary"]["net_usd"],
                  "B", raw[k][ym]["B"]["summary"]["net_usd"], flush=True)
        cache_p.write_text(json.dumps(raw), encoding="utf-8")
    return raw


def baseline(db):
    out = {m: {} for m in MONTHS}
    for ym in MONTHS:
        rows, _ = db[ym]
        for arm in V8_CONFIG["arms"]:
            out[ym][arm] = run_v3_48h_segments(rows, arm=arm, lot=V8_CONFIG["lot"])
    return out


def scores_table(raw, months, tag):
    scores = []
    for key, bym in raw.items():
        if not isinstance(bym.get(months[0]), dict):
            continue
        a = aggregate([bym[m]["A"] for m in months])
        b = aggregate([bym[m]["B"] for m in months])
        scores.append({"key": key, "score": score_of(a, b), "A": a, "B": b})
    scores.sort(key=lambda r: r["score"], reverse=True)
    for r in scores:
        a, b = r["A"], r["B"]
        print(f"{tag} {r['key']:28s} score={r['score']:.4f} "
              f"A depth={a['legs_per_basket']:.2f} net={a['net_usd']:+.2f} PF={a['pf_legs']:.2f} "
              f"float={a['worst_floating_open']:.2f} | B depth={b['legs_per_basket']:.2f} "
              f"net={b['net_usd']:+.2f} PF={b['pf_legs']:.2f} float={b['worst_floating_open']:.2f}")
    (OUT / f"{tag}_scores.json").write_text(json.dumps(scores), encoding="utf-8")
    return scores


def pass_check(raw, selected, base):
    pc = V8_CONFIG["pass_criteria"]
    agg = {arm: aggregate([raw[selected][m][arm] for m in OOS]) for arm in V8_CONFIG["arms"]}
    base_agg = {arm: aggregate([base[m][arm] for m in OOS]) for arm in V8_CONFIG["arms"]}
    checks = {
        "pf_both_arms": all(agg[a]["pf_legs"] >= pc["oos_min_pf_both_arms"] for a in V8_CONFIG["arms"]),
        "net_positive_every_oos_month": all(raw[selected][m][a]["summary"]["net_usd"] > 0
                                            for m in OOS for a in V8_CONFIG["arms"]),
        "no_gt48h_every_oos_month": all(raw[selected][m][a]["summary"]["n_gt48h"] == 0
                                        for m in OOS for a in V8_CONFIG["arms"]),
        "float_ceiling": all(agg[a]["worst_floating_open"] >= pc["oos_min_worst_floating_open"]
                             for a in V8_CONFIG["arms"]),
        "depth_gain_20pct": all(
            agg[a]["legs_per_basket"] >= base_agg[a]["legs_per_basket"]
            * (1 + pc["min_depth_gain_vs_v3_pct"] / 100) for a in V8_CONFIG["arms"]),
    }
    checks["PASS"] = all(checks.values())
    return {"hash": HASH_V8, "selected": selected, "checks": checks,
            "selected_agg": agg, "baseline_agg": base_agg}


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "report"
    combos = [("STEEP", v["key"], 2, v["policy"]) for v in V8_CONFIG["exit_grid"]]
    if mode == "is":
        raw = run_grid(IS, "is", combos)
        scores_table(raw, IS, "is")
    elif mode == "oos":
        sel = scores_table(json.loads((OUT / "is.json").read_text(encoding="utf-8")), IS, "is")[0]["key"]
        raw = run_grid(OOS, "oos", combos)
        scores_table(raw, OOS, "oos")
        base = baseline(data_by_month())
        (OUT / "baseline.json").write_text(json.dumps(
            {m: {a: {"summary": r["summary"], "close_reasons": dict(r["close_reasons"])}
                 for a, r in d.items()} for m, d in base.items()}), encoding="utf-8")
        verdict = pass_check(raw, sel, base)
        (OUT / "verdict.json").write_text(json.dumps(verdict), encoding="utf-8")
        print("SELECTED", sel, "CHECKS", json.dumps(verdict["checks"]))
    elif mode == "sens":
        sel = scores_table(json.loads((OUT / "is.json").read_text(encoding="utf-8")), IS, "is")[0]["key"]
        pol = next(v["policy"] for v in V8_CONFIG["exit_grid"] if v["key"] == sel.split("__")[1])
        s_combos = [("STEEP_STRICT", sel.split("__")[1], step, pol)
                    for step in V8_CONFIG["sensitivity_steps"]]
        s_combos.append(("STEEP", sel.split("__")[1], 3, pol))
        raw = run_grid(MONTHS, "sens", s_combos)
        base = baseline(data_by_month())
        for g in ("STEEP_STRICT", "STEEP"):
            for step in V8_CONFIG["sensitivity_steps"]:
                k = f"{g}__{sel.split('__')[1]}__S{step}"
                if k not in raw:
                    continue
                a = aggregate([raw[k][m]["A"] for m in OOS])
                b = aggregate([raw[k][m]["B"] for m in OOS])
                print(f"SENS {k:28s} OOS A depth={a['legs_per_basket']:.2f} net={a['net_usd']:+.2f} "
                      f"PF={a['pf_legs']:.2f} float={a['worst_floating_open']:.2f} | "
                      f"B depth={b['legs_per_basket']:.2f} net={b['net_usd']:+.2f} "
                      f"PF={b['pf_legs']:.2f} float={b['worst_floating_open']:.2f}")
    elif mode == "report":
        v = json.loads((OUT / "verdict.json").read_text(encoding="utf-8"))
        print("hash", v["hash"], "selected", v["selected"], "PASS", v["checks"]["PASS"])
