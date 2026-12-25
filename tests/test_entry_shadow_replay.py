"""Offline tests for causal entry-side Shadow Replay and walk-forward filters."""

from __future__ import annotations

from pathlib import Path

import amir_stop_loss_auditor as audit
import entry_shadow_replay as esr
import numpy as np
import pandas as pd
import pytest

DATA_DIR = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def features():
    trades, _ = audit.load_real_data(DATA_DIR)
    m1 = audit.load_m1_charts(DATA_DIR).sort_values("minute_ts").reset_index(drop=True)
    return esr.build_entry_features(trades, m1), m1


def test_no_filter_baseline_reproduced(features):
    df, _ = features
    m = esr._metrics(df)
    assert len(df) == 3156
    assert m["net_usd"] == pytest.approx(53066.16, abs=0.5)
    assert m["pf"] == pytest.approx(1.91, abs=0.01)
    assert m["wr_pct"] == pytest.approx(68.9, abs=0.1)
    assert m["maxdd_usd"] == pytest.approx(-7108.0, abs=0.5)


def test_causality_future_candles_cannot_change_entry_features(features):
    """Mutate every M1 candle AFTER trade 0's entry; its features must be identical."""
    df, m1 = features
    entry_s = int(audit.to_epoch_s(df["entry_time"].iloc[[0]])[0])
    i0 = int(np.searchsorted(m1["time"].to_numpy(dtype=np.int64), entry_s, side="right"))
    mutated = m1.copy()
    for col in ("open", "high", "low", "close"):
        mutated.loc[i0:, col] = mutated.loc[i0:, col].to_numpy() + 500.0
    trades, _ = audit.load_real_data(DATA_DIR)
    df2 = esr.build_entry_features(trades, mutated)
    feat_cols = [c for c in df.columns if c not in ("ticket", "entry_time", "direction", "month", "session", "amir_net",
                                                    "mfe_pips", "mae_pips", "hold_min", "pnl_per_min", "win")]
    pd.testing.assert_frame_equal(df[feat_cols].iloc[[0]].reset_index(drop=True),
                                  df2[feat_cols].iloc[[0]].reset_index(drop=True))


def test_outcome_columns_excluded_from_manifest():
    assert set(esr.MANIFEST["outcome_columns_excluded_from_features"]) <= {
        "amir_net", "win", "mfe_pips", "mae_pips", "hold_min", "pnl_per_min"
    }
    assert "bar_close <= entry_time" in esr.MANIFEST["causality"]


def test_f1_filter_passes_all_acceptance_criteria(features):
    """Causal 2-feature filter: counter-H1 AND crowded same-direction pyramid."""
    df, _ = features
    th = esr._fit_thresholds(df.loc[df["month"] == "2026.09"], "F1_counter_crowded")
    out = esr._evaluate_model(df, "F1_counter_crowded", th, audit.aggregate_mtf(features[1], 5), features[1])
    m = esr._metrics(out)
    assert 1000 < m["n"] < 2000
    assert m["net_usd"] > 53066.16
    assert m["pf"] > 1.91
    assert m["expectancy_usd"] > 16.81
    assert m["maxdd_usd"] >= -7108.0
    for mo in ("2026.09", "2026.10", "2026.11", "2026.12"):
        assert esr._metrics(out.loc[out["month"] == mo])["pf"] > 1.0


def test_rejected_filters_are_honestly_negative(features):
    """A_regime (H1 trend) and D_exposure (cap pyramid) both destroy Amir's edge."""
    df, m1 = features
    m5 = audit.aggregate_mtf(m1, 5)
    for model in ("A_regime", "D_exposure"):
        th = esr._fit_thresholds(df.loc[df["month"] == "2026.09"], model)
        out = esr._evaluate_model(df, model, th, m5, m1)
        m = esr._metrics(out)
        assert m["net_usd"] < 53066.16
        assert m["pf"] < 1.91


def test_timing_counterfactuals_are_selection_sensitive(features):
    """E2 limit-pullback has PF>3 but only ~6% fills; E1 assumes exit-time invariance."""
    df, m1 = features
    m5 = audit.aggregate_mtf(m1, 5)
    th = esr._fit_thresholds(df.loc[df["month"] == "2026.09"], "E2_limit_pullback")
    out = esr._evaluate_model(df, "E2_limit_pullback", th, m5, m1)
    assert out["accepted"].sum() < 300
    assert esr._metrics(out)["net_usd"] < 53066.16
