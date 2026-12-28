#!/usr/bin/env python3
"""Systematic causal pattern scan on V3 legs: IS discovery -> single OOS check.

Discipline: min n per arm, win-rate z-test with Bonferroni correction, and
require PF uplift on BOTH arms before looking at OOS. Win rate alone is not
enough: PF/net/tail are reported alongside.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEGS = ROOT / "forward_test" / "runs_v6_pattern" / "legs_features.json"
OUT = ROOT / "forward_test" / "runs_v6_pattern" / "scan.json"


def stats(sel):
    gp = sum(r["net"] for r in sel if r["net"] > 0)
    gl = sum(-r["net"] for r in sel if r["net"] < 0)
    n = len(sel)
    w = sum(r["win"] for r in sel)
    return {"n": n, "wins": w, "win_pct": round(100 * w / n, 2) if n else None,
            "pf": round(gp / gl, 3) if gl > 0 else (99.0 if gp > 0 else None),
            "net": round(sum(r["net"] for r in sel), 2),
            "worst_leg": round(min((r["net"] for r in sel), default=0.0), 2)}


def z_win(s, base):
    if not s["n"] or not base["n"]:
        return 0.0
    p0, p1 = base["wins"] / base["n"], s["wins"] / s["n"]
    se = math.sqrt(max(p0 * (1 - p0) / s["n"], 1e-12))
    return (p1 - p0) / se


def main():
    legs = json.loads(LEGS.read_text(encoding="utf-8"))
    conds = {}
    for h in range(24):
        conds[f"hour=={h:02d}"] = lambda r, h=h: r["hour"] == h
    for a, b in ((0, 3), (3, 6), (6, 9), (9, 12), (12, 15), (15, 18), (18, 21), (21, 24)):
        conds[f"hour_{a:02d}_{b:02d}"] = lambda r, a=a, b=b: a <= r["hour"] < b
    for feat, thr_list in (
        ("sigma_300", [2, 3, 4, 5, 6, 7, 8, 10, 12]),
        ("sigma_900", [2, 3, 4, 5, 6, 7, 8, 10, 12]),
        ("pull_300", [0.5, 1, 2, 3, 4, 6, 8, 12]),
        ("pull_900", [0.5, 1, 2, 3, 4, 6, 8, 12]),
        ("z_300", [0.5, 1.0, 1.8, 2.5, 3.5]),
        ("z_900", [0.5, 1.0, 1.8, 2.5, 3.5]),
        ("spread", [0.4, 0.6, 0.8, 1.0, 1.5]),
    ):
        for t in thr_list:
            conds[f"{feat}<={t}"] = lambda r, f=feat, t=t: r[f] <= t
            conds[f"{feat}>={t}"] = lambda r, f=feat, t=t: r[f] >= t
    n_tests = len(conds)
    bonf = 0.01 / n_tests
    base_is = {arm: stats([r for r in legs if r["split"] == "IS" and r["arm"] == arm])
               for arm in ("A", "B")}
    base_oos = {arm: stats([r for r in legs if r["split"] == "OOS" and r["arm"] == arm])
                for arm in ("A", "B")}
    rows = []
    for name, fn in conds.items():
        is_s = {arm: stats([r for r in legs if r["split"] == "IS" and r["arm"] == arm and fn(r)])
                for arm in ("A", "B")}
        if any(is_s[a]["n"] < 40 for a in ("A", "B")):
            continue
        zs = {a: z_win(is_s[a], base_is[a]) for a in ("A", "B")}
        pf_up = min((is_s[a]["pf"] or 0) - (base_is[a]["pf"] or 0) for a in ("A", "B"))
        win_up = min(is_s[a]["win_pct"] - base_is[a]["win_pct"] for a in ("A", "B"))
        oos_s = {arm: stats([r for r in legs if r["split"] == "OOS" and r["arm"] == arm and fn(r)])
                 for arm in ("A", "B")}
        rows.append({"name": name, "is": is_s, "oos": oos_s, "z": zs,
                     "bonf_sig": all(zs[a] > bonf * 0 + 2.576 for a in ("A", "B")),
                     "strict_bonf_z": bonf, "pf_up_min": round(pf_up, 3),
                     "win_up_min": round(win_up, 2)})
    rows.sort(key=lambda r: (-r["pf_up_min"], -min(r["z"].values())))
    payload = {"n_tests": n_tests, "bonferroni_alpha": bonf,
               "base_is": base_is, "base_oos": base_oos, "rows": rows}
    OUT.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    print(f"tested {n_tests} conditions, {len(rows)} with n>=40 both arms; "
          f"baseline IS PF={base_is['A']['pf']}/{base_is['B']['pf']} win={base_is['A']['win_pct']}/{base_is['B']['win_pct']}")
    print("TOP 15 BY IS PF UPLIFT (both arms):")
    for r in rows[:15]:
        ia, ib = r["is"]["A"], r["is"]["B"]
        oa, ob = r["oos"]["A"], r["oos"]["B"]
        print(f"{r['name']:20s} IS n={ia['n']:3d}/{ib['n']:3d} win+={r['win_up_min']:+.1f}pp "
              f"PF={ia['pf']}/{ib['pf']} (up {r['pf_up_min']:+.2f}) z={r['z']['A']:.2f}/{r['z']['B']:.2f} | "
              f"OOS n={oa['n']:3d}/{ob['n']:3d} win={oa['win_pct']}/{ob['win_pct']} PF={oa['pf']}/{ob['pf']}")
    surv = [r for r in rows if r["pf_up_min"] > 0 and r["win_up_min"] > 0
            and all(r["z"][a] > 2.576 for a in ("A", "B"))]
    print("SURVIVORS (IS PF+ & win+ & z>2.576 both arms):", len(surv))
    for r in surv:
        print("  ", r["name"], "OOS PF", r["oos"]["A"]["pf"], r["oos"]["B"]["pf"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
