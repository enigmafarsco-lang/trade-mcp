"""Time-frequency features: resonator spectrum, autocorr, Haar, cluster scoring."""
from __future__ import annotations

import importlib.util
import math
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_freq():
    spec = importlib.util.spec_from_file_location(
        "shape_freq_test", ROOT / "scripts" / "shape_freq_motors.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_spectrum_sine_vs_noise():
    sfm = _load_freq()
    sine = [4000 + 3 * math.sin(2 * math.pi * i / 40) for i in range(4000)]
    f, _ = sfm.spectral_series(sine, step_ticks=10)
    random.seed(1)
    noise = [4000 + random.gauss(0, 0.5) for i in range(4000)]
    fn, _ = sfm.spectral_series(noise, step_ticks=10)
    j = 3000
    # 40-sample period at 10 ticks/sample -> 400 ticks; nearest bin gives 450
    assert 350 <= f["sp_dom_period"][j] <= 550
    assert f["sp_conc"][j] > fn["sp_conc"][j] + 0.1
    assert f["sp_entropy"][j] < fn["sp_entropy"][j] - 0.15


def test_autocorr_and_haar_signs():
    sfm = _load_freq()
    sine = [4000 + 3 * math.sin(2 * math.pi * i / 40) for i in range(4000)]
    _, r = sfm.spectral_series(sine, step_ticks=10)
    ah = sfm.autocorr_haar(sine, r, step_ticks=10)
    # lag 100 ticks = 10 samples = quarter period -> autocorrelation ~0
    assert abs(ah["sp_ac100"][3500]) < 0.35
    ramp = [4000 + 0.05 * i for i in range(4000)]
    _, rr = sfm.spectral_series(ramp, step_ticks=10)
    ah2 = sfm.autocorr_haar(ramp, rr, step_ticks=10)
    assert ah2["sp_haar1000"][3500] > 2.0


def test_cluster_scores_purity():
    sfm = _load_freq()
    rows, vecs = [], []
    for i in range(60):
        shape = "UP_TREND" if i < 30 else "DOWN_TREND"
        rows.append({"shape": shape, "out": {"FAIL": i >= 30}})
        vecs.append([0.0, 0.0] if i < 30 else [10.0, 10.0])
    sc = sfm.cluster_scores(rows, vecs, k=2)
    assert sc["purity"] == 1.0
    assert sc["fail_spread"] == 1.0
