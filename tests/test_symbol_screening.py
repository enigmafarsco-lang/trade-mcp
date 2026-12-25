"""Tests for the downloaded-data cross-symbol screening kit (diagnostic only)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "symbol_screen"
pytestmark = pytest.mark.skipif(
    not (DATA / "manifest.json").exists(),
    reason="downloaded M1 data (data/symbol_screen) not present in this clone",
)

from scripts.symbol_screening import (  # noqa: E402
    CANDIDATES,
    PIP_GOLD,
    h1_table,
    load,
    usd_per_pip_for,
)


def test_download_provenance_and_r_gold():
    man = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
    assert man["server"] == "Exness-MT5Trial17"
    assert set(CANDIDATES).issubset(man["symbols"])
    gold, meta = load("XAUUSD", DATA)
    assert meta["bars"] == 100000
    h1 = h1_table(gold, PIP_GOLD, 1.0)
    atr_med_pips = float(h1["atr14"].median()) / PIP_GOLD
    r_gold = 50.0 / atr_med_pips
    assert 160.0 < atr_med_pips < 170.0
    assert abs(r_gold - 0.3042) < 0.001


def test_usd_per_pip_from_downloaded_data():
    syms = ["XAUUSD", "NZDUSD", "GBPUSD"] + CANDIDATES
    dfs, metas = {}, {}
    for s in syms:
        dfs[s], metas[s] = load(s, DATA)
    assert usd_per_pip_for("EURUSD", metas, dfs) == 10.0
    assert usd_per_pip_for("GBPUSD", metas, dfs) == 10.0
    assert usd_per_pip_for("AUDUSD", metas, dfs) == 10.0
    assert 12.0 < usd_per_pip_for("EURGBP", metas, dfs) < 15.0
    assert 5.0 < usd_per_pip_for("AUDNZD", metas, dfs) < 7.0
    assert 6.5 < usd_per_pip_for("USDCAD", metas, dfs) < 8.0
    assert usd_per_pip_for("XAUUSD", metas, dfs) == 10.0


def test_screening_report_all_reject_under_preregistered_criteria():
    rep = json.loads((DATA / "screening_report.json").read_text(encoding="utf-8"))
    assert rep["source"].startswith("github:")
    assert rep["split"] == "2026-10-01"
    assert set(rep["symbols"]) == set(CANDIDATES)
    for _sym, row in rep["symbols"].items():
        for phase in ("train", "test"):
            w = row[phase]
            assert w["n_baskets"] > 0
            assert w["pf_legs"] > 0
            assert w["worst_float_usd"] <= 0
            assert w["dd_kills"] == 0       # -$15K inert at 0.01 lot on FX
        assert row["verdict"] == "REJECT"
        assert pd.Timestamp(rep["split"]).year == 2026


def test_all_forex_report_and_robustness():
    all_rep = DATA / "screening_report_all.json"
    rob_rep = DATA / "robustness_report.json"
    if not all_rep.exists() or not rob_rep.exists():
        pytest.skip("run symbol_screening.py --all --robust first")
    rep = json.loads(all_rep.read_text(encoding="utf-8"))
    assert rep["scope"] == "all_forex"
    assert len(rep["symbols"]) == 28
    passes = sorted(s for s, v in rep["symbols"].items() if v["verdict"] == "PASS")
    assert passes == ["GBPNZD", "USDJPY"]
    rob = json.loads(rob_rep.read_text(encoding="utf-8"))
    for sym in passes:
        assert rob["symbols"][sym]["test_halves"]["late"]["pf"] < 1.5
        assert sum(1 for v in rob["symbols"][sym]["splits"].values() if v["pass"]) <= 2
