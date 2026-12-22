"""Part C -- direct training of the position on traded, net-of-spread PnL.

Correction of Part B: there the filter was trained on barrier-hit *labels*
(logistic loss, costs ignored) and only afterwards turned into trades.  The
DMN/RRL idea (Wood et al. 2019; Moody & Saffell 2001) is to train the
position itself on PnL.  We tried it literally first -- u = tanh(x.w) held
continuously, batch-Sharpe of per-10-tick net returns -- and on the Sep fit
period it converges (from every init) to a *negative* net Sharpe: at this
horizon the continuous position cannot pay the half-spread per unit of
turnover, and the surrogate also mismatches the event engine (threshold
entries, SL/TP exits) used for evaluation.

So Part C trains the same u = tanh(x.w) directly on the PnL of the trades
the engine would actually take:

  * sample rows every L/2 ticks inside the fit period (nearly non-overlapping),
  * precompute both outcomes per row with af_common.outcomes (long and short,
    SL = 1 x sigma*sqrt(L), TP = 2 x sigma*sqrt(L), hold = L ticks, real fills),
  * pnl_t(w) = |u_t| * (long outcome if u_t >= 0 else short outcome),
  * maximise Sharpe(pnl) - lambda * mean|delta u| - ridge*||w||^2
    with the exact analytic gradient (the outcome switch at u=0 is a kink;
    subgradients are fine in practice), multi-restart L-BFGS.

Evaluation is unchanged from Part B: entries when |u| newly exceeds a
threshold, exits tuned on the fit period only (threshold x SL x TP x hold,
by t-statistic), real fills via af_common.simulate, unseen = last 30% of the
training month plus every other month; random control with identical exits.

  .venv/bin/python scripts/af_direct.py --out-json docs/results/af_direct.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

sys.path.insert(0, str(Path(__file__).resolve().parent))
import af_common as afc  # noqa: E402
import af_filter_engines as afe  # noqa: E402

MONTHS = [f"2026-{m:02d}" for m in range(1, 13)]
TRAIN_MONTHS = MONTHS[:-1]
LENGTHS = (1000, 5000)
LAMBDAS = (0.0, 0.01)
THR_GRID = (0.3, 0.5, 0.7)
RIDGE = 1e-4
FLOOR_FRAC = 0.01   # only de-singularises w=0; Sharpe stays ~scale-free
OUT_SL, OUT_TP = 1.0, 2.0
MIN_TRADES = 20


# ------------------------------------------------------------------ direct loss
def event_loss_grad(w, x, o_plus, o_minus, lam: float = 0.0, ridge: float = RIDGE):
    """Loss = -Sharpe(pnl) + lam*mean|du| + ridge*||w||^2 and its gradient.

    pnl_t = |u_t| * q_t, q_t = o_plus_t if u_t >= 0 else o_minus_t,
    u = tanh(x.w).  o_* are already net of spread (executable fills).
    Returns (loss, grad, diagnostics).
    """
    u = np.tanh(x @ w)
    pos = u >= 0
    q = np.where(pos, o_plus, o_minus)
    pnl = np.abs(u) * q
    mu = float(pnl.mean())
    cen = pnl - mu
    var = float(np.mean(cen * cen))
    var_eff = var + FLOOR_FRAC ** 2 * float(o_plus.std()) ** 2
    sd_eff = float(np.sqrt(var_eff))
    deriv = 1.0 - u * u
    dpnl = np.where(pos, o_plus, -o_minus)          # d pnl / d u (a.e.)
    dnet = dpnl[:, None] * (deriv[:, None] * x)
    dmu = dnet.mean(0)
    dvar = 2.0 * (cen[:, None] * dnet).mean(0)
    dsharpe = (dmu * sd_eff - mu * dvar / (2.0 * sd_eff)) / var_eff
    du = u - np.concatenate(([0.0], u[:-1]))
    s = np.sign(du)
    dturn = s[:, None] * (deriv[:, None] * x)
    dturn[1:] -= s[1:, None] * (deriv[:-1, None] * x[:-1])
    loss = -mu / sd_eff + lam * float(np.abs(du).mean()) + ridge * float(w @ w)
    grad = -dsharpe + lam * dturn.mean(0) + 2.0 * ridge * w
    diag = {"sharpe_trade": round(mu / (np.sqrt(var) + 1e-12), 5),
            "mean_pnl_trade": round(mu, 5),
            "mean_turnover": round(float(np.abs(du).mean()), 5),
            "n_samples": int(len(u))}
    return loss, grad, diag


def fit_event(x, o_plus, o_minus, lam: float = 0.0) -> tuple[np.ndarray, dict]:
    """Multi-restart L-BFGS (Sharpe is scale-free: init scale matters)."""
    best = None
    for seed, scale in ((1, 0.05), (2, 0.2), (3, 0.5)):
        rng = np.random.default_rng(seed)
        w0 = scale * rng.standard_normal(x.shape[1])

        def cost(w):
            loss, grad, _ = event_loss_grad(w, x, o_plus, o_minus, lam)
            return loss, grad

        res = minimize(cost, w0, jac=True, method="L-BFGS-B", options={"maxiter": 200})
        if best is None or res.fun < best[0]:
            best = (float(res.fun), res.x, int(res.nit))
    _loss, _grad, diag = event_loss_grad(best[1], x, o_plus, o_minus, lam)
    diag["nit"] = best[2]
    return best[1], diag


# ------------------------------------------------------------------ training data
def training_arrays_event(prep: afe.Prep, length: int):
    """Nearly non-overlapping fit rows with both executable trade outcomes."""
    f = prep.features(length)
    fit_rows = np.nonzero(prep.idx < prep.fit_stop)[0]
    sc = afe.scaling(f, fit_rows)
    stride = max(1, length // (2 * afe.STEP))
    rows = fit_rows[::stride]
    rows = rows[prep.idx[rows] + length < prep.fit_stop]   # outcome window inside fit
    unit = f["unit"][rows]
    o_plus, o_minus = afc.outcomes(prep.month, prep.idx[rows],
                                   OUT_SL * unit, OUT_TP * unit, length)
    keep = ~np.isnan(o_plus) & ~np.isnan(o_minus)
    x = afe.design(f, "dir", rows, sc)
    return x[keep], o_plus[keep], o_minus[keep], sc


# ------------------------------------------------------------------ engine tuning
def tune_direct(prep: afe.Prep, length: int, rows: np.ndarray, score: np.ndarray) -> dict:
    best = None
    for thr, sl, tp, hold in itertools.product(THR_GRID, afe.SL_GRID, (1.0, None), afe.HOLD_GRID):
        cfg = {"thr": thr, "sl": sl, "tp": tp, "hold": hold}
        st = afc.stats(afe.run_engine(prep, "dir", length, rows, score, cfg, stop=prep.fit_stop))
        if st["n"] >= MIN_TRADES and (best is None or st["t"] > best[0]):
            best = (st["t"], cfg)
    return best[1] if best else {"thr": 0.7, "sl": 1.0, "tp": 2.0, "hold": 1}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--months", nargs="*", default=MONTHS)
    ap.add_argument("--train-months", nargs="*", default=TRAIN_MONTHS)
    ap.add_argument("--lengths", nargs="*", type=int, default=list(LENGTHS))
    ap.add_argument("--lambdas", nargs="*", type=float, default=list(LAMBDAS))
    ap.add_argument("--random-reps", type=int, default=20)
    ap.add_argument("--out-json", default="docs/results/af_direct.json")
    args = ap.parse_args(argv)
    t0 = time.time()
    preps = {k: afe.Prep(k) for k in args.months}
    results = []
    for length in args.lengths:
        design_cache: dict[str, tuple] = {}
        for key in args.months:
            prep = preps[key]
            design_cache[key] = (prep.features(length), np.arange(len(prep.idx)))
        for train_key in args.train_months:
            prep = preps[train_key]
            x, o_plus, o_minus, sc = training_arrays_event(prep, length)
            for lam in args.lambdas:
                t1 = time.time()
                w, diag = fit_event(x, o_plus, o_minus, lam)
                rows_all = design_cache[train_key][1]
                score_tr = np.tanh(afe.design(design_cache[train_key][0], "dir", rows_all, sc) @ w)
                cfg = tune_direct(prep, length, rows_all, score_tr)
                periods: dict = {}
                parts = []
                pooled: list[dict] = []
                for key in args.months:
                    p = preps[key]
                    f_all, rows_p = design_cache[key]
                    score = np.tanh(afe.design(f_all, "dir", rows_p, sc) @ w)
                    if key == train_key:
                        periods["fit"] = afe.summarise(
                            afe.run_engine(p, "dir", length, rows_p, score, cfg, stop=p.fit_stop))
                        tr = afe.run_engine(p, "dir", length, rows_p, score, cfg, start=p.fit_stop)
                        periods["same_month_unseen"] = afe.summarise(tr)
                        parts.append((p, p.fit_stop, None, [t["side"] for t in tr]))
                    else:
                        tr = afe.run_engine(p, "dir", length, rows_p, score, cfg)
                        periods[key] = afe.summarise(tr)
                        parts.append((p, 0, None, [t["side"] for t in tr]))
                    pooled += tr
                real_pf = afc.stats(pooled)["pf"]
                ctrl = afe.random_control(parts, "dir", length, cfg, real_pf, reps=args.random_reps)
                lo, hi = afc.pf_bootstrap(pooled)
                rec = {"model": "direct", "L": length, "lam": lam, "train": train_key,
                       "cfg": cfg, "weights": [round(float(v), 6) for v in w],
                       "train_diag": diag, "periods": periods,
                       "oos": {"stats": afe.summarise(pooled), "random": ctrl, "pf_ci95": [lo, hi]}}
                results.append(rec)
                o = rec["oos"]
                print(f"[direct] L={length} lam={lam} train={train_key} cfg={cfg} "
                      f"OOS PF={o['stats']['pf']} (n={o['stats']['n']}, rand {ctrl['median_pf']}, "
                      f"p={ctrl['p_value']})  {time.time() - t1:.0f}s", flush=True)
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(
        {"config": {"months": args.months, "train_months": args.train_months,
                    "lengths": list(args.lengths), "lambdas": list(args.lambdas),
                    "thr_grid": list(THR_GRID), "ridge": RIDGE,
                    "outcome_sl_tp": [OUT_SL, OUT_TP],
                    "note": "u=tanh(x.w) trained on Sharpe of executable event-trade PnL (nearly non-overlapping fit rows), turnover penalty lambda"},
         "results": results}, indent=1))
    print(f"[done] {len(results)} engines in {time.time() - t0:.0f}s -> {args.out_json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
