#!/usr/bin/env python3
"""Monte Carlo expectation envelope for PREREGISTRATION v1.0 (§5 falsifiability).

1. Replay each historical basket under Arm A / Arm B (M1 causal path, no governance).
2. Bootstrap 10,000 sequences of 100 baskets (with replacement).
3. Report Net / PF / MaxDD median + 95% CI and conservative floating DD 97.5%
   envelope. Write forward_test/envelope.json + envelope.sha256.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

import forward_test_harness as h
import numpy as np

HERE = Path(__file__).resolve().parent
DATA_DIR = HERE.parent
N_BOOT = 10_000
N_BASKETS = 100
SEED = 20250911


def basket_pnl_and_float(feed: dict[str, Any], arm: str, gate_mode: str) -> dict[str, Any]:
    """Basket-level P&L and standalone worst floating loss for one arm/gate."""
    rep, ledger = h.run(feed, arm, gate_mode=gate_mode, governance_enabled=False,
                        return_ledger=True)
    recs = ledger.basket_records
    pnl = np.array([r["pnl"] for r in recs], dtype=float)
    float_min = np.array([r["worst_float"] for r in recs], dtype=float)
    leg_pnls = [np.array(r["leg_pnls"], dtype=float) for r in recs]
    assert len(recs) == rep["baskets"]
    assert abs(float(pnl.sum()) - float(rep["net"])) < 0.05
    return {"pnl": pnl, "float_min": float_min, "leg_pnls": leg_pnls,
            "n_baskets": int(len(pnl)),
            "n_legs": int(rep["n_closed_legs"]), "net_history": float(rep["net"]),
            "pf_legs_history": float(rep["pf_legs"]),
            "pf_basket_history": float(rep["pf"]),
            "maxdd_history": float(rep["maxdd_closed"]),
            "worst_float_history": float(rep["worst_floating_open_pnl_usd"]),
            "max_float_dd_history": float(rep["max_floating_dd_usd"]),
            "n_exit_limit": sum(r["why"] == "LIMIT_ARM" for r in recs),
            "n_exit_natural": sum(r["why"] == "Natural_Exit" for r in recs)}


def bootstrap_envelope(pnl: np.ndarray, float_min: np.ndarray,
                       leg_pnls: list[np.ndarray], rng: np.random.Generator) -> dict[str, Any]:
    """10,000 x 100-basket bootstrap; PF shown at basket AND leg granularity."""
    n = len(pnl)
    nets = np.empty(N_BOOT)
    pfs = np.empty(N_BOOT)
    pfs_legs = np.empty(N_BOOT)
    maxdds = np.empty(N_BOOT)
    float_dds = np.empty(N_BOOT)  # conservative: sum of concurrent worst floats
    for b in range(N_BOOT):
        j = rng.integers(0, n, size=N_BASKETS)
        p = pnl[j]
        nets[b] = p.sum()
        wins, losses = float(p[p > 0].sum()), float(-p[p <= 0].sum())
        pfs[b] = wins / losses if losses > 0 else 99.0
        lp = np.concatenate([leg_pnls[k] for k in j])
        lw, ll = float(lp[lp > 0].sum()), float(-lp[lp <= 0].sum())
        pfs_legs[b] = lw / ll if ll > 0 else 99.0
        eq = np.cumsum(p)
        maxdds[b] = float((eq - np.maximum.accumulate(eq)).min())
        float_dds[b] = float(float_min[j].sum())
    return {
        "net": {"median": round(float(np.median(nets)), 2),
                "ci95": [round(float(np.quantile(nets, 0.025)), 2),
                         round(float(np.quantile(nets, 0.975)), 2)]},
        "pf_basket": {"median": round(float(np.median(pfs)), 2),
                      "ci95": [round(float(np.quantile(pfs, 0.025)), 2),
                               round(float(np.quantile(pfs, 0.975)), 2)]},
        "pf_legs": {"median": round(float(np.median(pfs_legs)), 2),
                    "ci95": [round(float(np.quantile(pfs_legs, 0.025)), 2),
                             round(float(np.quantile(pfs_legs, 0.975)), 2)]},
        "maxdd": {"median": round(float(np.median(maxdds)), 2),
                  "ci95": [round(float(np.quantile(maxdds, 0.025)), 2),
                           round(float(np.quantile(maxdds, 0.975)), 2)]},
        "float_dd_q975": round(float(np.quantile(float_dds, 0.975)), 2),
        "float_dd_median": round(float(np.median(float_dds)), 2),
        "kill_pf_1_30_leg_quantile": round(float(np.mean(pfs_legs < 1.30)), 4),
        "kill_pf_1_30_basket_quantile": round(float(np.mean(pfs < 1.30)), 4),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Monte Carlo expectation envelope")
    ap.add_argument("--data-dir", type=Path, default=DATA_DIR)
    ap.add_argument("--out-dir", type=Path, default=HERE)
    ap.add_argument("--n-boot", type=int, default=N_BOOT)
    args = ap.parse_args()
    h.fc.verify_lock(h.PREREG_HASH_FILE)
    out: dict[str, Any] = {
        "n_boot": args.n_boot, "n_baskets_per_seq": N_BASKETS, "seed": SEED,
        "config_hash": h.HASH, "definition": {
            "bootstrap": "10,000 x 100 baskets with replacement from historical basket P&L",
            "float_dd": "97.5% quantile of bootstrapped sum of 100 standalone per-basket worst floating losses (proxy, NOT an upper bound on concurrent MtM DD)",
            "pf": "pf_legs = gross wins/losses over closed legs (comparable to published PF ~2.4); pf_basket = over closed baskets (governance literal, unstable at high basket WR)",
            "governance": "disabled for historical expectation (falsifiability §5)",
        },
        "datasets": {},
    }
    for dataset in ("gs", "amir"):
        feed = h.load_shadow_feed(args.data_dir, dataset)
        out["datasets"][dataset] = {}
        for gate in ("f1", "none"):
            out["datasets"][dataset][gate] = {}
            for arm in ("A", "B"):
                m = basket_pnl_and_float(feed, arm, gate)
                env = bootstrap_envelope(m["pnl"], m["float_min"], m["leg_pnls"],
                                         np.random.default_rng(SEED))
                env.update({k: m[k] for k in
                            ("n_baskets", "n_legs", "net_history",
                             "pf_legs_history", "pf_basket_history",
                             "maxdd_history", "worst_float_history",
                             "max_float_dd_history", "n_exit_limit",
                             "n_exit_natural")})
                env.pop("leg_pnls", None)
                out["datasets"][dataset][gate][arm] = env
                print(f"{dataset:4s} gate={gate:4s} arm={arm}: "
                      f"hist {m['net_history']:.2f} / PF_legs {m['pf_legs_history']:.2f} | "
                      f"MC PF_legs {env['pf_legs']['median']} CI95 {env['pf_legs']['ci95']} | "
                      f"Net {env['net']['median']} CI95 {env['net']['ci95']} | "
                      f"floatDD_q975 {env['float_dd_q975']}")
    text = json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    (args.out_dir / "envelope.json").write_text(text, encoding="utf-8")
    (args.out_dir / "envelope.sha256").write_text(
        hashlib.sha256(text.encode()).hexdigest() + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
