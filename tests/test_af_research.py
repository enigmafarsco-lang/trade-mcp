"""Adaptive-filter research scripts: fills, causality, gradients and controls.

The positive control plants a momentum pattern in synthetic ticks and checks
that the same pipelines that run on gold do find it (and find nothing in a
pure random walk).  Needs numpy and scipy.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import af_common as afc  # noqa: E402
import af_direct as ad  # noqa: E402
import af_filter_engines as fe  # noqa: E402
import af_motor_fit as mf  # noqa: E402


def synthetic(n=200_000, momentum=True, seed=1, spread=0.3):
    """Random walk, optionally with a slowly varying drift (predictable momentum)."""
    rng = np.random.default_rng(seed)
    noise = 0.12 * rng.standard_normal(n)
    if momentum:
        shock = 0.004 * rng.standard_normal(n)
        drift = np.empty(n)
        v = 0.0
        for i, e in enumerate(shock.tolist()):
            v = 0.995 * v + e
            drift[i] = v
        noise = noise + drift
    mid = 2000.0 + np.cumsum(noise)
    ts = 1_700_006_400 + np.arange(n) * 1.0 + 3600.0 * (np.arange(n) // 80_000)   # two session gaps
    return afc.make_month("syn", ts, mid - spread / 2, mid + spread / 2)


def test_fills_use_executable_prices_and_gaps():
    ts = np.arange(400.0)
    mid = np.full(400, 100.0)
    mid[205:] = 90.0                                     # price jumps through the stop
    m = afc.make_month("f", ts, mid - 0.25, mid + 0.25)
    tr = afc.simulate(m, np.array([199]), np.array([1]), sl=1.0, max_hold=100)[0]
    assert tr["entry"] == pytest.approx(100.25)          # buys at the ask of the next tick
    assert tr["exit"] == pytest.approx(89.75)            # sells at the jumped bid, not at the stop
    assert tr["pnl"] == pytest.approx(-10.5)


def test_fit_split_is_day_based():
    ts = np.arange(10) * 86400.0 + 100
    m = afc.make_month("d", ts, ts * 0 + 1, ts * 0 + 1.1)
    assert afc.fit_split(m, 0.7) == 7


@pytest.mark.parametrize("family", ["cross", "breakout", "snapback", "speed"])
def test_motor_features_are_causal_and_gradient_is_exact(family):
    full = synthetic(40_000)
    cut = 30_000
    a = mf.Data.__new__(mf.Data)
    b = mf.Data.__new__(mf.Data)
    for d, m in ((a, full), (b, afc.make_month("c", full.ts[:cut], full.bid[:cut], full.ask[:cut]))):
        dm = np.diff(m.mid, prepend=m.mid[0])
        dm[1:][np.diff(m.ts) > afc.GAP_S] = 0.0
        d.month, d.mid, d.adm = m, m.mid[0] + np.cumsum(dm), np.abs(dm)
        d.sigma, d.fit_stop = afc.tick_volatility(m), afc.fit_split(m, 1.0)
    theta = dict(mf.FAMILIES[family]["init"])
    idx = np.arange(5000, cut, 100)
    full_s, grads = mf.score_and_grad(family, a, theta, idx)
    cut_s, _ = mf.score_and_grad(family, b, theta, idx, want_grad=False)
    assert np.allclose(full_s, cut_s)
    for name in theta:                                  # numeric check of d score / d parameter
        up, dn = dict(theta), dict(theta)
        up[name] += 1e-4                                 # mid ~2000: smaller steps drown in round-off
        dn[name] -= 1e-4
        num = (mf.score_and_grad(family, a, up, idx, False)[0]
               - mf.score_and_grad(family, a, dn, idx, False)[0]) / 2e-4
        assert np.allclose(num, grads[name], rtol=1e-4, atol=1e-6), name


def test_filter_features_are_causal():
    full = synthetic(60_000)
    cut = 45_000
    a = fe.Prep(full)
    b = fe.Prep(afc.make_month("c", full.ts[:cut], full.bid[:cut], full.ask[:cut]))
    common = np.intersect1d(a.idx, b.idx)
    ra, rb = np.searchsorted(a.idx, common), np.searchsorted(b.idx, common)
    for length in fe.LENGTHS:
        fa, fb = a.features(length), b.features(length)
        for key in ("odd", "even", "pos", "center", "unit", "strength"):
            assert np.allclose(fa[key][ra], fb[key][rb]), (length, key)


def _dir_filter(prep: fe.Prep, test: fe.Prep, length=100, n=1000):
    rng = np.random.default_rng(0)
    x, t, sc, _used = fe.training_set(prep, "dir", length, n, rng)
    w = fe.fit_logistic(x, t, bias=False)
    rows = np.arange(len(test.idx))
    score = fe.raw_score("dir", fe.design(test.features(length), "dir", rows, sc), w)
    s, truth = fe.prediction_sample(test, "dir", length, score, 0, None)
    train_rows = np.arange(len(prep.idx))
    train_score = fe.raw_score("dir", fe.design(prep.features(length), "dir", train_rows, sc), w)
    cfg = fe.tune_engine(prep, "dir", length, train_rows, train_score)
    trades = fe.run_engine(test, "dir", length, rows, score, cfg)
    return fe.auc(s, truth), afc.stats(trades)


def test_filter_finds_planted_momentum_but_nothing_in_a_random_walk():
    auc, st = _dir_filter(fe.Prep(synthetic(seed=1)), fe.Prep(synthetic(seed=2)))
    assert auc > 0.6 and st["pf"] > 1.3 and st["net"] > 0
    auc0, st0 = _dir_filter(fe.Prep(synthetic(seed=1, momentum=False)),
                            fe.Prep(synthetic(seed=2, momentum=False)))
    assert 0.45 < auc0 < 0.55 and st0["pf"] < 1.0


def test_motor_training_finds_planted_momentum():
    def data(seed):
        m = synthetic(150_000, seed=seed)
        d = mf.Data.__new__(mf.Data)
        dm = np.diff(m.mid, prepend=m.mid[0])
        dm[1:][np.diff(m.ts) > afc.GAP_S] = 0.0
        d.month, d.mid, d.adm = m, m.mid[0] + np.cumsum(dm), np.abs(dm)
        d.sigma, d.fit_stop = afc.tick_volatility(m), afc.fit_split(m, 1.0)
        return d

    train, unseen = data(1), data(2)
    idx = np.arange(5000, len(train.month) - 4000, 10)
    g_long, g_short = mf.label_outcomes(train, idx, "speed")
    ok = ~(np.isnan(g_long) | np.isnan(g_short))
    theta, hist = mf.train("speed", train, idx[ok], g_long[ok], g_short[ok], iters=60)
    assert hist[-1]["pf_soft"] > hist[0]["pf_soft"]
    ent, side = mf.level_entries(mf.full_score("speed", unseen, theta), 0.5)
    st = afc.stats(mf.run_entries(unseen, ent, side, mf.exits_for(unseen, 1500, 1.5, 3.0, None)))
    assert st["pf"] > 1.2 and st["net"] > 0


def test_direct_event_gradient_is_exact():
    rng = np.random.default_rng(0)
    n, d = 300, 7
    x = rng.standard_normal((n, d))
    o_plus, o_minus = rng.standard_normal(n), rng.standard_normal(n)
    w = rng.standard_normal(d)
    _loss, grad, _diag = ad.event_loss_grad(w, x, o_plus, o_minus, lam=0.05)
    eps = 1e-6
    num = np.zeros(d)
    for j in range(d):
        wp, wm = w.copy(), w.copy()
        wp[j] += eps
        wm[j] -= eps
        num[j] = (ad.event_loss_grad(wp, x, o_plus, o_minus, 0.05)[0]
                  - ad.event_loss_grad(wm, x, o_plus, o_minus, 0.05)[0]) / (2 * eps)
    assert np.max(np.abs(num - grad)) < 1e-6


def test_direct_training_finds_planted_edge():
    """Outcomes that reward following x[:,0]: direct training must find it."""
    rng = np.random.default_rng(1)
    n, d = 4000, 6
    x = rng.standard_normal((n, d))
    o_plus = 2.0 * x[:, 0] + 0.3 * rng.standard_normal(n)
    o_minus = -2.0 * x[:, 0] + 0.3 * rng.standard_normal(n)
    w, diag = ad.fit_event(x, o_plus, o_minus, lam=0.0)
    assert diag["sharpe_trade"] > 0.2
    assert w[0] > 0
