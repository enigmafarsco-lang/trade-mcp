"""Convolution features: causal Gaussian filters, templates, matched response."""
from __future__ import annotations

import importlib.util
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_conv():
    spec = importlib.util.spec_from_file_location(
        "shape_conv_test", ROOT / "scripts" / "shape_conv_motors.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_trailing_boxcar_is_causal():
    scm = _load_conv()
    x = [float(i) for i in range(50)]
    y = scm.trailing_boxcar(x, 5)
    assert y[4] == 2.0 and y[9] == 7.0
    # changing the future must not change the past outputs
    x2 = x[:20] + [999.0] * 30
    y2 = scm.trailing_boxcar(x2, 5)
    assert y2[:20] == y[:20]


def test_gaussian_ma_smooths_impulse():
    scm = _load_conv()
    x = [0.0] * 100
    x[50] = 100.0
    g = scm.gaussian_ma(x, 5)
    assert abs(sum(g) - 100.0) < 1.0          # mass preserved (approx)
    peak = max(range(100), key=lambda i: g[i])
    assert 50 <= peak <= 58                    # causal trailing kernel peaks at/after impulse
    assert g[peak] > g[peak + 15]              # decays after the peak


def test_matched_filter_detects_ramp_template():
    scm = _load_conv()
    dec = [100.0 + 0.5 * i for i in range(200)] + [200.0 - 0.5 * i for i in range(200)]
    built = scm.build_templates(dec, [100], 72)
    assert built is not None
    tpl, nex = built
    assert nex == 1 and len(tpl) == 72
    resp = scm.matched_response(dec, tpl)
    # response at the end of the up-ramp template window matches itself
    assert resp[100 + 36] > 0.9
    # and on the down-ramp it is strongly negative (template is directional)
    assert resp[300] < -0.3


def test_sine_template_power_iteration_runs():
    scm = _load_conv()
    dec = []
    for i in range(3000):
        dec.append(100 + 2 * math.sin(2 * math.pi * i / 36))
    centers = list(range(100, 2900, 100))
    built = scm.sine_template(dec, centers, 72)
    assert built is not None
    tpl, nex = built
    assert nex >= 5 and len(tpl) == 72
    nor = math.sqrt(sum(t * t for t in tpl))
    assert abs(nor - 1.0) < 1e-9
