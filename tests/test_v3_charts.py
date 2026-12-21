"""v3 charts: asymmetric CFAR edges, Kalman velocity, CUSUM, streak (synthetic ticks)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _load_atlas():
    spec = importlib.util.spec_from_file_location(
        "shape_atlas_v3_test", ROOT / "scripts" / "shape_atlas.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _ramp_ticks(n_up=20000, n_dn=10000):
    ticks, p = [], 4000.0
    for i in range(n_up + n_dn):
        p += 0.02 if i < n_up else -0.03
        ticks.append(SimpleNamespace(ts=1790812800 + i, bid=p - 0.15, ask=p + 0.15))
    return ticks


def test_v3_features_present_and_directional():
    sa = _load_atlas()
    M = sa.month_features(_ramp_ticks(), None)
    for name in ("cf3_edge_up100", "cf3_edge_dn100", "cf3_edge_up1000", "cf3_edge_dn1000",
                 "cf3_noise_ratio", "cf3_snr100", "cf3_cusum1000", "cf3_med_dev",
                 "cf3_kf_vel_f", "cf3_kf_vel_s", "cf3_kf_resid_z",
                 "cf3_edge_age_up", "cf3_edge_age_dn", "cf3_streak"):
        assert name in M["feats"], name
    # up-ramp midsection: up-edge near its cap, down-edge ~0
    j_up = 1500
    assert M["feats"]["cf3_edge_up1000"][j_up] > 0.5
    assert (M["feats"]["cf3_edge_dn1000"][j_up] or 0) < 0.05
    # down-ramp: opposite, and Kalman fast velocity is negative
    j_dn = 2500
    assert M["feats"]["cf3_edge_dn1000"][j_dn] > 0.5
    assert M["feats"]["cf3_kf_vel_f"][j_dn] < 0
    # CUSUM saturates positive on the up ramp; streak counts the run
    assert M["feats"]["cf3_cusum1000"][j_up] > 5
    assert M["feats"]["cf3_streak"][j_up] > 100
