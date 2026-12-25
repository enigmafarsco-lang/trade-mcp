#!/usr/bin/env python3
"""Shadow validation — machinery check ONLY, NOT a forward test (§ runbook step 1).

Five pre-registered assertions:
  1. reproduce_ArmB_GS_unfiltered : PF 2.44 / +$22,849 (±2%)
  2. reproduce_ArmB_Amir          : PF 2.56 / +$81,765 (±2%)
  3. determinism                  : two consecutive runs -> identical curve hash
  4. crash_recovery               : mid-test kill -> journal replay = identical state
  5. no_future_leak               : perturb future bars -> decisions before t0 unchanged

Any failure => STOP; no paper forward test may start.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import forward_test_harness as h

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent


def rel_err(actual: float, target: float) -> float:
    return abs(actual - target) / abs(target)


def check_reproduction(feed: dict[str, Any], dataset: str,
                       target_pf: float, target_net: float) -> dict[str, Any]:
    r = h.run(feed, "B", gate_mode="none", governance_enabled=False)
    e_pf, e_net = rel_err(r["pf_legs"], target_pf), rel_err(r["net"], target_net)
    return {
        "pass": bool(e_pf <= 0.02 and e_net <= 0.02),
        "measured": {"pf_legs": r["pf_legs"], "net": r["net"],
                     "n_closed_legs": r["n_closed_legs"],
                     "pf_basket": r["pf"], "governance": "disabled (published backtest)"},
        "target": {"pf_legs": target_pf, "net": target_net, "tolerance": "±2%"},
        "rel_err": {"pf_legs": round(e_pf, 4), "net": round(e_net, 4)},
        "note": ("Leg-level PF matches published trade-level PF; basket-level PF differs "
                 "due to aggregation. M1 bid/ask (1.5-pip spread) limit touch differs "
                 "from published M1 mid-price close."),
    }


def check_determinism(feed: dict[str, Any]) -> dict[str, Any]:
    r1a = h.run(feed, "A")
    r1b = h.run(feed, "B")
    r2a = h.run(feed, "A")
    r2b = h.run(feed, "B")
    ok = (r1a["curve_hash"] == r2a["curve_hash"]
          and r1b["curve_hash"] == r2b["curve_hash"])
    return {"pass": bool(ok),
            "arm_A_hash": r1a["curve_hash"], "arm_B_hash": r1b["curve_hash"],
            "repeat_A_hash": r2a["curve_hash"], "repeat_B_hash": r2b["curve_hash"]}


def check_crash_recovery(feed: dict[str, Any]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        outdir = Path(td)
        rep = h.run(feed, "B", outdir=outdir, kill_after_baskets=50)
        journal = h.Ledger(outdir / "journal_B.jsonl")
        ok = (journal.curve_hash() == rep["curve_hash"]
              and journal.n_baskets == rep["baskets"]
              and journal.n_legs == rep["n_closed_legs"]
              and round(journal.pf(), 2) == rep["pf"]
              and round(journal.pf_legs(), 2) == rep["pf_legs"]
              and round(journal.closed_pnl, 2) == rep["net"])
        return {"pass": bool(ok),
                "verdict": rep["verdict"], "n_baskets": rep["baskets"],
                "net": rep["net"], "pf": rep["pf"], "curve_hash": rep["curve_hash"],
                "journal_replay": {"net": round(journal.closed_pnl, 2),
                                   "pf": round(journal.pf(), 2),
                                   "pf_legs": round(journal.pf_legs(), 2),
                                   "n_baskets": journal.n_baskets,
                                   "curve_hash": journal.curve_hash()}}


def check_no_future_leak(feed: dict[str, Any]) -> dict[str, Any]:
    t0 = int(feed["m1_ts"][len(feed["m1_ts"]) // 2])
    base = h.run(feed, "B", outdir=None)
    _, j_base = h.run(feed, "B", outdir=None, return_ledger=True)
    _, j_pert = h.run(feed, "B", outdir=None, perturb_from_s=t0, return_ledger=True)
    pre_base = [e for e in j_base.events
                if "time_s" in e and int(e["time_s"]) < t0]
    pre_pert = [e for e in j_pert.events
                if "time_s" in e and int(e["time_s"]) < t0]
    # Also compare the equity prefix before t0 using basket_close event timestamps
    bc_base = [e["pnl"] for e in j_base.events
               if e.get("t") == "basket_close" and "time_s" in e and e["time_s"] < t0]
    bc_pert = [e["pnl"] for e in j_pert.events
               if e.get("t") == "basket_close" and "time_s" in e and e["time_s"] < t0]
    ok = pre_base == pre_pert and bc_base == bc_pert and len(pre_base) > 100
    return {"pass": bool(ok), "perturb_from_s": t0,
            "events_before_t0": len(pre_base),
            "basket_closes_before_t0": len(bc_base),
            "base_curve_hash": base["curve_hash"]}


def main() -> int:
    h.fc.verify_lock(h.PREREG_HASH_FILE)
    feed_gs = h.load_shadow_feed(DATA_DIR, "gs")
    feed_amir = h.load_shadow_feed(DATA_DIR, "amir")
    results = {
        "config_hash": h.HASH,
        "mode": "SHADOW_VALIDATION_ONLY_NOT_FORWARD_TEST",
        "assertions": {
            "reproduce_ArmB_GS_unfiltered": check_reproduction(
                feed_gs, "gs", 2.44, 22849.17),
            "reproduce_ArmB_Amir": check_reproduction(
                feed_amir, "amir", 2.56, 81764.90),
            "determinism": check_determinism(feed_gs),
            "crash_recovery": check_crash_recovery(feed_gs),
            "no_future_leak": check_no_future_leak(feed_gs),
        },
    }
    results["all_passed"] = all(a["pass"] for a in results["assertions"].values())
    results["verdict"] = ("SHADOW_OK_PAPER_MAY_START" if results["all_passed"]
                          else "STOP_SHADOW_FAILED_NO_PAPER")
    (HERE / "shadow_validation.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    for name, a in results["assertions"].items():
        print(f"[{'PASS' if a['pass'] else 'FAIL'}] {name}: "
              f"{json.dumps({k: v for k, v in a.items() if k != 'note'}, ensure_ascii=False)}")
    print("[VERDICT]", results["verdict"])
    return 0 if results["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
