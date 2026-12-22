"""Can these pipelines find an edge when one exists?

Synthetic ticks = random walk + a slowly varying drift of chosen strength, with
gold-like noise and spread.  The Part B direction filter is trained on one
series and traded on another with the same settings as on real data.

  .venv/bin/python scripts/af_power_check.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import af_common as afc  # noqa: E402
import af_filter_engines as fe  # noqa: E402

NOISE, SPREAD, RHO = 0.2, 0.5, 0.995      # per tick, USD


def synthetic(shock: float, seed: int, n: int = 1_000_000) -> afc.Month:
    rng = np.random.default_rng(seed)
    noise = NOISE * rng.standard_normal(n)
    drift = np.empty(n)
    v = 0.0
    for i, e in enumerate((shock * rng.standard_normal(n)).tolist()):
        v = RHO * v + e
        drift[i] = v
    mid = 4000.0 + np.cumsum(noise + drift)
    ts = 1_700_006_400 + np.arange(n) * 1.0 + 3600.0 * (np.arange(n) // 80_000)
    return afc.make_month("syn", ts, mid - SPREAD / 2, mid + SPREAD / 2)


def run(shock: float, length: int, size: int = 5000) -> tuple[float, dict]:
    train, test = fe.Prep(synthetic(shock, 1)), fe.Prep(synthetic(shock, 2))
    x, t, sc, _ = fe.training_set(train, "dir", length, size, np.random.default_rng(0))
    w = fe.fit_logistic(x, t, bias=False)
    tr_rows, te_rows = np.arange(len(train.idx)), np.arange(len(test.idx))
    tr_score = fe.raw_score("dir", fe.design(train.features(length), "dir", tr_rows, sc), w)
    te_score = fe.raw_score("dir", fe.design(test.features(length), "dir", te_rows, sc), w)
    cfg = fe.tune_engine(train, "dir", length, tr_rows, tr_score)
    score, truth = fe.prediction_sample(test, "dir", length, te_score, 0, None)
    return fe.auc(score, truth), afc.stats(fe.run_engine(test, "dir", length, te_rows, te_score, cfg))


def main() -> int:
    print("drift/noise  L     AUC    PF     trades")
    for shock in (0.0, 0.0004, 0.0008, 0.0015):
        for length in (100, 1000):
            auc, st = run(shock, length)
            ratio = shock / np.sqrt(1 - RHO ** 2) / NOISE
            print(f"{100 * ratio:9.1f}%  {length:4d}  {auc:.3f}  {st['pf']:5.2f}  {st['n']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
