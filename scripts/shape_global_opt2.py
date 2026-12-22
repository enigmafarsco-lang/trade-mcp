#!/usr/bin/env python3
"""Round 2: global search with a consistency cost function.

Round 1 (shape_global_opt.py) maximized pooled PF on Jul-Oct and found
PF-4.25 regions that collapsed on Nov-Dec (PF 0.51): a global minimum in
parameter space, a local one in time. The user's saved vc-jooon4 point was
more month-consistent (worst fit month PF 1.249) than every DE candidate.

This round's fitness = 0.6 * worst-month PF (capped 6) + 0.4 * pooled PF
(capped 6), scaled by trade count, fit on Jul-Oct segmented per month.
Seeds: user's vc4, round-1 winner cand1, cand2. Test Nov-Dec untouched
until the final report eval.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from shape_global_opt import BOUNDS, SEED_POINTS, decode, encode, to_motor_params  # noqa: E402

FIT_MONTHS = ["/tmp/2026-07-ticks.pkl", "/tmp/2026-08-ticks.pkl",
              "/tmp/sep_ticks.pkl", "/tmp/2026-10-ticks.pkl"]
TEST_MONTHS = ["/tmp/2026-11-ticks.pkl", "/tmp/2026-12-ticks.pkl"]
ROWS = []


def _init_worker(paths):
    global ROWS
    from shape_global_opt import _load_rows

    ROWS = _load_rows(paths)


def _pf_cap(pnls, cap=6.0):
    gp = sum(x for x in pnls if x > 0)
    gl = -sum(x for x in pnls if x < 0)
    if gl == 0:
        return cap if gp > 0 else 0.0
    return min(gp / gl, cap)


def _eval_vec(vec):
    from trade_mcp.motors import run_motors

    mp = to_motor_params(decode(vec))
    per_month, pooled = [], []
    for rows in ROWS:
        m = run_motors(rows, [{"id": "g", "name": "g", "type": "cfar_user",
                               "enabled": True, "priority": 1, "params": mp}])[0]
        pnls = [float(t["net_usd"]) for t in m["trades"]]
        per_month.append(_pf_cap(pnls))
        pooled.extend(pnls)
    fit = 0.6 * min(per_month) + 0.4 * _pf_cap(pooled)
    if len(pooled) < 40:
        fit *= 0.3 + 0.7 * len(pooled) / 40.0
    fit += sum(pooled) * 1e-7
    return fit, {"params": decode(vec), "per_month_pf": [round(x, 3) for x in per_month],
                 "pooled_n": len(pooled), "pooled_net": round(sum(pooled), 2)}


def eval_paths(vec, paths):
    from shape_global_opt import _load_rows
    from trade_mcp.motors import run_motors, summarize

    mp = to_motor_params(decode(vec))
    per, trades = {}, []
    for p in paths:
        rows = _load_rows([p])[0]
        m = run_motors(rows, [{"id": "g", "name": "g", "type": "cfar_user",
                               "enabled": True, "priority": 1, "params": mp}])[0]
        per[Path(p).stem] = m["summary"]
        trades.extend(m["trades"])
    return {"params": decode(vec), "per_month": per, "pooled": summarize(trades)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=900)
    ap.add_argument("--pop", type=int, default=18)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    r1 = json.loads(Path("/tmp/global_opt_result.json").read_text())
    seeds = [SEED_POINTS[0], r1["stage2"][1]["params"], r1["stage2"][0]["params"],
             r1["stage2"][3]["params"]]
    pop = [encode(s) for s in seeds]
    while len(pop) < args.pop:
        pop.append([rng.random() for _ in range(len(BOUNDS))])
    pop = pop[:args.pop]

    import multiprocessing as mp

    ctx = mp.get_context("fork")
    deadline = time.time() + args.seconds
    history = []
    with ctx.Pool(args.workers, initializer=_init_worker, initargs=(FIT_MONTHS,)) as pool:
        fits = [f for f, _ in pool.map(_eval_vec, pop)]
        gen = 0
        while time.time() < deadline:
            gen += 1
            trials = []
            for i in range(len(pop)):
                a, b, c = rng.sample([j for j in range(len(pop)) if j != i], 3)
                F = 0.5 + 0.4 * rng.random()
                j0 = rng.randrange(len(BOUNDS))
                trial = list(pop[i])
                for j in range(len(BOUNDS)):
                    if j == j0 or rng.random() < 0.9:
                        trial[j] = min(1.0, max(0.0, pop[a][j] + F * (pop[b][j] - pop[c][j])))
                trials.append(trial)
            t0 = time.time()
            tfits = [f for f, _ in pool.map(_eval_vec, trials)]
            for i in range(len(pop)):
                if tfits[i] > fits[i]:
                    pop[i], fits[i] = trials[i], tfits[i]
            bi = max(range(len(pop)), key=lambda i: fits[i])
            rec = {"gen": gen, "best": fits[bi], "params": decode(pop[bi])}
            history.append(rec)
            Path("/tmp/global_opt2_stage.json").write_text(json.dumps(
                {"history": history, "pop": [decode(v) for v in pop], "fits": fits},
                ensure_ascii=False, indent=1))
            print(f"[gen {gen}] best={fits[bi]:.4f} params={rec['params']} ({time.time()-t0:.0f}s/gen)", flush=True)
        order = sorted(range(len(pop)), key=lambda i: -fits[i])
        top = [pop[i] for i in order[:6]]
    print("stage2 done; evaluating top-6 + seeds on test Nov-Dec ...", flush=True)
    out = {"top_test": []}
    for i, v in enumerate(top):
        r = eval_paths(v, TEST_MONTHS)
        out["top_test"].append(r)
        print(f"  top{i}: test pooled {r['pooled']} params={r['params']}", flush=True)
    r = eval_paths(encode(SEED_POINTS[0]), TEST_MONTHS)
    out["seed_vc4_test"] = r
    print(f"  seed_vc4 test pooled {r['pooled']}", flush=True)
    out["winner_params"] = decode(top[0])
    out["history"] = history
    Path("/tmp/global_opt2_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("WINNER2:", json.dumps(out["winner_params"], ensure_ascii=False))
    print("wrote /tmp/global_opt2_result.json")


if __name__ == "__main__":
    main()
