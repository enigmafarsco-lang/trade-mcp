#!/usr/bin/env python3
"""Shadow Validation v2.0 — 5 assertions with frozen ±3% tolerance."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import forward_test_harness as h1
import forward_test_harness_v2 as h2
import frozen_config_v2 as fc2

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent


def check_reproduction(feed: dict[str, Any], label: str,
                       target_pf: float, target_net: float) -> dict[str, Any]:
    r = h2.run_v2(feed, "B", gate_mode="none", governance_enabled=False)
    tol = fc2.FROZEN_V2["shadow"]["tolerance"]
    pf_err = abs(r["pf_legs"] - target_pf) / target_pf
    net_err = abs(r["net"] - target_net) / target_net
    return {
        "pass": bool(pf_err <= tol and net_err <= tol),
        "measured": {"pf_legs": r["pf_legs"], "net": r["net"],
                     "n_closed_legs": r["n_closed_legs"],
                     "pf_basket": r["pf_basket"]},
        "target": {"pf": target_pf, "net": target_net},
        "rel_err": {"pf": round(pf_err, 4), "net": round(net_err, 4)},
        "tolerance": tol,
    }


def check_determinism(feed: dict[str, Any]) -> dict[str, Any]:
    r1a, r1b = h2.run_v2(feed, "A"), h2.run_v2(feed, "B")
    r2a, r2b = h2.run_v2(feed, "A"), h2.run_v2(feed, "B")
    ok = (r1a["curve_hash"] == r2a["curve_hash"]
          and r1b["curve_hash"] == r2b["curve_hash"])
    return {"pass": bool(ok), "arm_A_hash": r1a["curve_hash"],
            "arm_B_hash": r1b["curve_hash"]}


def check_crash_recovery(feed: dict[str, Any]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as td:
        outdir = Path(td)
        rep = h2.run_v2(feed, "B", outdir=outdir, kill_after_baskets=50)
        journal = h2.LedgerV2(outdir / "journal_B.jsonl")
        ok = (journal.curve_hash() == rep["curve_hash"]
              and journal.n_baskets == rep["n_baskets"]
              and abs(journal.pf_legs() - rep["pf_legs"]) <= 0.01
              and round(journal.closed_pnl, 2) == rep["net"])
        return {"pass": bool(ok), "n_baskets": rep["n_baskets"],
                "net": rep["net"], "pf_legs": rep["pf_legs"],
                "curve_hash": rep["curve_hash"],
                "journal_replay_hash": journal.curve_hash()}


def check_no_future_leak(feed: dict[str, Any]) -> dict[str, Any]:
    t0 = int(feed["m1_ts"][len(feed["m1_ts"]) // 2])
    _, j_base = h2.run_v2(feed, "B", return_ledger=True)
    _, j_pert = h2.run_v2(feed, "B", perturb_from_s=t0, return_ledger=True)
    pre_base = [e for e in j_base.events if "time_s" in e and int(e["time_s"]) < t0]
    pre_pert = [e for e in j_pert.events if "time_s" in e and int(e["time_s"]) < t0]
    bc_base = [e["pnl"] for e in j_base.events
               if e.get("t") == "basket_close" and "time_s" in e and e["time_s"] < t0]
    bc_pert = [e["pnl"] for e in j_pert.events
               if e.get("t") == "basket_close" and "time_s" in e and e["time_s"] < t0]
    return {"pass": bool(pre_base == pre_pert and bc_base == bc_pert and len(pre_base) > 100),
            "perturb_from_s": t0, "events_before_t0": len(pre_base),
            "basket_closes_before_t0": len(bc_base)}


def main() -> int:
    fc2.verify_lock_v2(auto_create=False)
    feed_gs = h1.load_shadow_feed(DATA_DIR, "gs")
    feed_amir = h1.load_shadow_feed(DATA_DIR, "amir")
    targets = fc2.FROZEN_V2["shadow"]["targets"]
    assertions = {
        "reproduce_ArmB_GS": check_reproduction(
            feed_gs, "gs", targets["ArmB_GS"]["pf"], targets["ArmB_GS"]["net"]),
        "reproduce_ArmB_Amir": check_reproduction(
            feed_amir, "amir", targets["ArmB_Amir"]["pf"], targets["ArmB_Amir"]["net"]),
        "determinism": check_determinism(feed_gs),
        "crash_recovery": check_crash_recovery(feed_gs),
        "no_future_leak": check_no_future_leak(feed_gs),
    }
    all_pass = all(a["pass"] for a in assertions.values())
    rep = {
        "version": "2.0", "config_hash": fc2.HASH_V2,
        "mode": "SHADOW_VALIDATION_ONLY_NOT_FORWARD_TEST",
        "n_assertions": len(assertions), "n_passed": sum(a["pass"] for a in assertions.values()),
        "assertions": assertions, "all_passed": bool(all_pass),
        "verdict": "SHADOW_V2_5_OF_5_PASSED" if all_pass else "STOP_SHADOW_V2_FAILED",
    }
    (HERE / "shadow_validation_v2.json").write_text(
        json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for name, a in assertions.items():
        print(f"[{'PASS' if a['pass'] else 'FAIL'}] {name}: {json.dumps(a)}")
    print("[VERDICT]", rep["verdict"])
    return 0 if all_pass else 1


if __name__ == "__main__":
    sys.exit(main())
