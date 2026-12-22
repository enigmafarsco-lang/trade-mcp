#!/usr/bin/env python3
"""Global optimization of the user's CFAR-tab motor (vc-jooon4 family).

The saved coefficients may sit in a local minimum of the PF landscape.
This builds the cost function around the saved setting and searches the
whole bounded parameter box with Differential Evolution (pure python,
2 workers), seeded with the user's own vc-jooon4 / vc-jooon35 points.

Fitness (PF-first, anti-degenerate): pooled PF capped at 8 over the fit
months, scaled down when fewer than 25 trades, tiny net tie-break.
Stage 1: fit on Sep+Oct 2026 (time-boxed). Stage 2: top candidates
re-scored on Jul+Aug+Sep+Oct. Stage 3: winner + baselines tested on
Nov+Dec (never fitted).

Run:
  .venv/bin/python scripts/shape_global_opt.py --seconds 1100
"""
from __future__ import annotations

import argparse
import json
import pickle
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

FIT1 = ["/tmp/sep_ticks.pkl", "/tmp/2026-10-ticks.pkl"]
FIT2_EXTRA = ["/tmp/2026-07-ticks.pkl", "/tmp/2026-08-ticks.pkl"]
TEST = ["/tmp/2026-11-ticks.pkl", "/tmp/2026-12-ticks.pkl"]

# (name, lo, hi, is_int) -- bounds around the saved concept, wide enough
# that the saved point is interior, not a wall.
BOUNDS = [
    ("ma1", 300, 1400, True),
    ("ma2", 2000, 8000, True),
    ("dir_lb", 1, 20, True),
    ("exit_lb", 40, 400, True),
    ("ma4", 8, 80, True),
    ("gs_lb", 60, 400, True),
    ("gs_thr", 400, 3000, False),
    ("gs4_lb", 8, 250, True),
    ("gs4_thr", 80, 2000, False),
    ("gs_on", 0, 1, True),
    ("gs_acc", 0, 1, True),
    ("gs4_on", 0, 1, True),
    ("gate_mode", 0, 2, True),   # 0 none, 1 align, 2 oppose
    ("exit_mode", 0, 1, True),   # 0 xflip, 1 gradflip
]
NAMES = [b[0] for b in BOUNDS]

ROWS = []  # per-month row lists, set by worker initializer


_CACHE = {}


def _load_rows(paths):
    out = []
    for p in paths:
        if p not in _CACHE:
            ticks = pickle.loads(Path(p).read_bytes())
            _CACHE[p] = [(float(t.ts), float(t.bid), float(t.ask)) for t in ticks]
        out.append(_CACHE[p])
    return out


def decode(vec):
    p = {}
    for v, (name, lo, hi, is_int) in zip(vec, BOUNDS):
        x = lo + min(1.0, max(0.0, v)) * (hi - lo)
        p[name] = int(round(x)) if is_int else round(float(x), 3)
    return p


def encode(params):
    vec = []
    for name, lo, hi, is_int in BOUNDS:
        v = float(params.get(name, (lo + hi) / 2))
        vec.append(min(1.0, max(0.0, (v - lo) / (hi - lo))))
    return vec


def to_motor_params(p):
    return {
        "ma1": p["ma1"], "ma2": p["ma2"], "dir_lb": p["dir_lb"],
        "exit_lb": p["exit_lb"], "ma4": p["ma4"],
        "gs_thr_on": bool(p["gs_on"]), "gs_acc": bool(p["gs_acc"]),
        "gs_thr": p["gs_thr"], "gs_lb": p["gs_lb"], "gs_avg": 4, "gs_sum": 1000,
        "gs4_thr": p["gs4_thr"] if p["gs4_on"] else None,
        "gs4_lb": p["gs4_lb"], "gs4_avg": 4, "gs4_sum": 1000,
        "align": p["gate_mode"] == 1, "oppose": p["gate_mode"] == 2,
        "exit_mode": "gradflip" if p["exit_mode"] == 1 else "xflip",
        "lot": 0.1,
    }


def fitness_of(trades):
    pnls = [float(t["net_usd"]) for t in trades]
    n = len(pnls)
    gp = sum(x for x in pnls if x > 0)
    gl = -sum(x for x in pnls if x < 0)
    pf = 8.0 if gl == 0 and gp > 0 else (gp / gl if gl > 0 else 0.0)
    fit = min(pf, 8.0)
    if n < 25:
        fit *= 0.3 + 0.7 * n / 25.0
    return fit + sum(pnls) * 1e-7, n, (round(pf, 3) if gl > 0 else "inf"), round(sum(pnls), 2)


def _init_worker(paths):
    global ROWS
    ROWS = _load_rows(paths)


def _eval_vec(vec):
    from trade_mcp.motors import run_motors

    p = decode(vec)
    mp = to_motor_params(p)
    trades = []
    for rows in ROWS:
        m = run_motors(rows, [{"id": "g", "name": "g", "type": "cfar_user",
                               "enabled": True, "priority": 1, "params": mp}])[0]
        trades.extend(m["trades"])
    fit, n, pf, net = fitness_of(trades)
    return fit, {"params": p, "n": n, "pf": pf, "net": net, "fitness": fit}


def eval_on_paths(vec, paths):
    from trade_mcp.motors import run_motors

    p = decode(vec)
    mp = to_motor_params(p)
    trades = []
    for rows in _load_rows(paths):
        m = run_motors(rows, [{"id": "g", "name": "g", "type": "cfar_user",
                               "enabled": True, "priority": 1, "params": mp}])[0]
        trades.extend(m["trades"])
    fit, n, pf, net = fitness_of(trades)
    return {"params": p, "n": n, "pf": pf, "net": net, "fitness": fit,
            "trades": trades}


SEED_POINTS = [
    # vc-jooon4 verbatim (gs_lb = ma3_grad_lookback)
    {"ma1": 850, "ma2": 5000, "dir_lb": 4, "exit_lb": 200, "ma4": 20,
     "gs_lb": 200, "gs_thr": 1300, "gs4_lb": 20, "gs4_thr": 250,
     "gs_on": 1, "gs_acc": 1, "gs4_on": 1, "gate_mode": 0, "exit_mode": 0},
    # vc-jooon35 verbatim
    {"ma1": 700, "ma2": 5000, "dir_lb": 4, "exit_lb": 200, "ma4": 20,
     "gs_lb": 200, "gs_thr": 1300, "gs4_lb": 100, "gs4_thr": 1500,
     "gs_on": 0, "gs_acc": 0, "gs4_on": 1, "gate_mode": 1, "exit_mode": 0},
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=1100)
    ap.add_argument("--pop", type=int, default=18)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    dim = len(BOUNDS)
    pop = [encode(s) for s in SEED_POINTS]
    while len(pop) < args.pop:
        pop.append([rng.random() for _ in range(dim)])
    pop = pop[:args.pop]

    import multiprocessing as mp

    ctx = mp.get_context("fork")
    deadline = time.time() + args.seconds
    history = []
    with ctx.Pool(args.workers, initializer=_init_worker, initargs=(FIT1,)) as pool:
        fits = [f for f, _ in pool.map(_eval_vec, pop)]
        gen = 0
        while time.time() < deadline:
            gen += 1
            trials = []
            for i in range(len(pop)):
                a, b, c = rng.sample([j for j in range(len(pop)) if j != i], 3)
                F = 0.5 + 0.4 * rng.random()
                j0 = rng.randrange(dim)
                trial = list(pop[i])
                for j in range(dim):
                    if j == j0 or rng.random() < 0.9:
                        trial[j] = min(1.0, max(0.0, pop[a][j] + F * (pop[b][j] - pop[c][j])))
                trials.append(trial)
            t0 = time.time()
            tfits = [f for f, _ in pool.map(_eval_vec, trials)]
            for i in range(len(pop)):
                if tfits[i] > fits[i]:
                    pop[i], fits[i] = trials[i], tfits[i]
            best_i = max(range(len(pop)), key=lambda i: fits[i])
            rec = {"gen": gen, "best_fitness": fits[best_i],
                   "params": decode(pop[best_i]), "seconds_left": round(deadline - time.time())}
            history.append(rec)
            Path("/tmp/global_opt_stage1.json").write_text(
                json.dumps({"history": history, "pop_fits": fits,
                            "pop": [decode(v) for v in pop]}, ensure_ascii=False, indent=1))
            print(f"[gen {gen}] best={fits[best_i]:.4f} "
                  f"params={rec['params']} ({time.time()-t0:.0f}s/gen)", flush=True)
            if time.time() > deadline:
                break
        order = sorted(range(len(pop)), key=lambda i: -fits[i])
        top_vecs = [pop[i] for i in order[:12]]
    print("stage1 done, rescoring top-12 on Jul-Oct ...", flush=True)
    stage2 = []
    for i, v in enumerate(top_vecs):
        r = eval_on_paths(v, FIT2_EXTRA + FIT1)
        r.pop("trades", None)
        stage2.append(r)
        print(f"  cand{i}: Jul-Oct n={r['n']} PF={r['pf']} net={r['net']} fit={r['fitness']:.4f}", flush=True)
    stage2.sort(key=lambda r: -r["fitness"])
    winner = stage2[0]
    print("stage3: test Nov+Dec ...", flush=True)
    test_out = {}
    for label, params in [("winner", winner["params"])] + \
            [(f"seed{i}", SEED_POINTS[i]) for i in range(len(SEED_POINTS))]:
        vec = encode(params)
        if label == "winner":
            vec = encode(winner["params"])
        r = eval_on_paths(vec, TEST)
        test_out[label] = {"params": r["params"], "n": r["n"], "pf": r["pf"], "net": r["net"]}
        print(f"  {label}: Nov-Dec n={r['n']} PF={r['pf']} net={r['net']}", flush=True)
    result = {"winner_params": winner["params"], "winner_fit_JulOct": winner,
              "stage2": stage2, "test_NovDec": test_out,
              "stage1_history": history}
    Path("/tmp/global_opt_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print("wrote /tmp/global_opt_result.json")
    print("WINNER:", json.dumps(winner["params"], ensure_ascii=False))


if __name__ == "__main__":
    main()
