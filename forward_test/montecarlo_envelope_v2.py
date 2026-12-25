#!/usr/bin/env python3
"""Monte Carlo Envelope v2.0 — q99 x 1.5 float-DD envelope, 10,000 x 100 baskets."""

from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path
from typing import Any

import forward_test_harness as h1
import forward_test_harness_v2 as h2
import frozen_config_v2 as fc2

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent
N_SIM = 10_000
SEQ_LEN = 100
SEED = 42


def bootstrap_v2(basket_pnls: list[float], leg_pnls: list[list[float]],
                 n_sim: int = N_SIM, seq_len: int = SEQ_LEN,
                 seed: int = SEED) -> dict[str, Any]:
    rng = random.Random(seed)
    q = fc2.FROZEN_V2["mc_envelope"]["quantile"]
    mult = fc2.FROZEN_V2["mc_envelope"]["mtm_multiplier"]
    nets: list[float] = []
    pfs_basket: list[float] = []
    pfs_legs: list[float] = []
    maxdds: list[float] = []
    n = len(basket_pnls)
    for _ in range(n_sim):
        idx = rng.choices(range(n), k=seq_len)
        seq = [basket_pnls[k] for k in idx]
        net = float(sum(seq))
        gp = float(sum(x for x in seq if x > 0))
        gl = abs(float(sum(x for x in seq if x < 0)))
        pfs_basket.append(gp / gl if gl > 0 else 99.0)
        lp = [x for k in idx for x in leg_pnls[k]]
        lg = abs(float(sum(x for x in lp if x < 0)))
        pfs_legs.append(float(sum(x for x in lp if x > 0)) / lg if lg > 0 else 99.0)
        peak, dd, running = 0.0, 0.0, 0.0
        for x in seq:
            running += x
            peak = max(peak, running)
            dd = max(dd, peak - running)
        nets.append(net)
        maxdds.append(dd)
    nets.sort()
    pfs_basket.sort()
    pfs_legs.sort()
    maxdds.sort()

    def pct(arr: list[float], p: float) -> float:
        return float(arr[min(len(arr) - 1, int(p * len(arr)))])

    q99_dd = pct(maxdds, q)
    return {
        "n_sim": n_sim, "seq_len": seq_len, "seed": seed,
        "net_median": round(pct(nets, 0.50), 2),
        "net_ci95": [round(pct(nets, 0.025), 2), round(pct(nets, 0.975), 2)],
        "pf_basket_median": round(pct(pfs_basket, 0.50), 2),
        "pf_basket_ci95": [round(pct(pfs_basket, 0.025), 2), round(pct(pfs_basket, 0.975), 2)],
        "pf_legs_median": round(pct(pfs_legs, 0.50), 2),
        "pf_legs_ci95": [round(pct(pfs_legs, 0.025), 2), round(pct(pfs_legs, 0.975), 2)],
        "maxdd_median": round(pct(maxdds, 0.50), 2),
        "maxdd_ci95": [round(pct(maxdds, 0.025), 2), round(pct(maxdds, 0.975), 2)],
        "float_dd_q99": round(q99_dd, 2),
        "float_dd_envelope": round(q99_dd * mult, 2),  # magnitude; sign applied by governance
        "p_pf_below_1.0_legs": round(sum(1 for p in pfs_legs if p < 1.0) / n_sim, 4),
        "p_pf_below_1.3_legs": round(sum(1 for p in pfs_legs if p < 1.3) / n_sim, 4),
        "p_pf_below_1.0_basket": round(sum(1 for p in pfs_basket if p < 1.0) / n_sim, 4),
    }


def main() -> int:
    fc2.verify_lock_v2(auto_create=False)
    out: dict[str, Any] = {
        "version": "2.0", "config_hash": fc2.HASH_V2,
        "n_sim": N_SIM, "seq_len": SEQ_LEN, "seed": SEED,
        "quantile": fc2.FROZEN_V2["mc_envelope"]["quantile"],
        "mtm_multiplier": fc2.FROZEN_V2["mc_envelope"]["mtm_multiplier"],
        "definition": ("10,000 x 100-basket bootstrap of historical basket P&L "
                       "(governance disabled). float_dd_q99 = q99 of |closed-equity MaxDD|; "
                       "envelope = q99 x 1.5. NOTE: this is derived from CLOSED-equity "
                       "MaxDD, not from simultaneous floating MtM."),
        "datasets": {},
    }
    for dataset in ("gs", "amir"):
        feed = h1.load_shadow_feed(DATA_DIR, dataset)
        out["datasets"][dataset] = {}
        for gate in ("f1", "none"):
            out["datasets"][dataset][gate] = {}
            for arm in ("A", "B"):
                rep, ledger = h2.run_v2(
                    feed, arm, gate_mode=gate, governance_enabled=False,
                    return_ledger=True)
                recs = ledger.basket_records
                bp = [r["pnl"] for r in recs]
                lp = [r["leg_pnls"] for r in recs]
                env = bootstrap_v2(bp, lp)
                env.update({
                    "net_history": rep["net"], "pf_legs_history": rep["pf_legs"],
                    "maxdd_history": rep["maxdd_closed"],
                    "worst_floating_open_pnl_usd": rep["worst_floating_open_pnl_usd"],
                    "max_floating_dd_usd": rep["max_floating_dd_usd"],
                    "n_baskets": rep["n_baskets"],
                })
                out["datasets"][dataset][gate][arm] = env
                print(f"{dataset:4s} {gate:4s} {arm}: hist {rep['net']:.2f}/PF_legs {rep['pf_legs']:.2f} | "
                      f"MC PF_legs {env['pf_legs_median']}{env['pf_legs_ci95']} | "
                      f"q99*1.5={env['float_dd_envelope']} | "
                      f"P(PFlegs<1.0)={env['p_pf_below_1.0_legs']:.1%} | "
                      f"real floatDD={rep['max_floating_dd_usd']}")
    text = json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    (HERE / "envelope_v2.json").write_text(text, encoding="utf-8")
    (HERE / "envelope_v2.sha256").write_text(
        hashlib.sha256(text.encode()).hexdigest() + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
