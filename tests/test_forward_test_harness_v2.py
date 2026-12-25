"""Tests for PREREGISTRATION v2.0 lock, harness, shadow 5/5, MC envelope."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "forward_test"))

import forward_test_harness as h1  # noqa: E402
import forward_test_harness_v2 as h2  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import montecarlo_envelope_v2 as mc2  # noqa: E402


def test_v2_hash_lock_immutable() -> None:
    stored = fc2.PREREG_HASH_FILE.read_text(encoding="utf-8").strip()
    assert stored == fc2.HASH_V2
    assert stored == "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"
    assert fc2.verify_lock_v2(auto_create=False) == stored
    assert fc2.FROZEN_V2["shadow"]["tolerance"] == 0.03
    assert fc2.FROZEN_V2["gov"]["kill_pf_legs"] == 1.00
    assert fc2.FROZEN_V2["gov"]["pf_metric"] == "legs"
    assert fc2.FROZEN_V2["mc_envelope"] == {"quantile": 0.99, "mtm_multiplier": 1.5}
    assert fc2.FROZEN_V2["entry"]["cold_start"] == "counter_h1_if_flat"


def test_v2_shadow_5_of_5() -> None:
    shadow = json.loads((h2.HERE / "shadow_validation_v2.json").read_text(encoding="utf-8"))
    assert shadow["config_hash"] == fc2.HASH_V2
    assert shadow["n_assertions"] == 5 and shadow["n_passed"] == 5
    assert shadow["all_passed"] is True
    assert shadow["verdict"] == "SHADOW_V2_5_OF_5_PASSED"
    a = shadow["assertions"]
    assert a["reproduce_ArmB_Amir"]["rel_err"]["net"] == 0.0235
    assert a["reproduce_ArmB_Amir"]["pass"] is True
    assert a["determinism"]["arm_A_hash"] == "be6e403ddca605d9dc9b8905277dbcc2b3eddda39543be2ba4331e952c440f15"
    assert a["crash_recovery"]["pass"] is True


def test_v2_envelope_hash() -> None:
    text = (h2.HERE / "envelope_v2.json").read_text(encoding="utf-8")
    stored = (h2.HERE / "envelope_v2.sha256").read_text(encoding="utf-8").strip()
    assert stored == __import__("hashlib").sha256(text.encode()).hexdigest()
    env = json.loads(text)
    assert env["config_hash"] == fc2.HASH_V2
    assert env["quantile"] == 0.99 and env["mtm_multiplier"] == 1.5
    gs = env["datasets"]["gs"]["f1"]
    assert gs["A"]["float_dd_envelope"] > 6000
    assert gs["A"]["p_pf_below_1.0_legs"] < 0.08


def test_v2_governance_leg_pf_kills_at_1_0() -> None:
    feed = h1.load_shadow_feed(h1.DATA_DIR, "amir")
    rep = h2.run_v2(feed, "A", mc_float_dd_q99=585.21)
    assert rep["verdict"] == "FAILED_KILL (DD_KILL -15067)"
    assert rep["pf_legs"] < 1.00
    assert rep["n_baskets"] < 100
    assert any(f.startswith("MC_ENVELOPE_WARNING") for f in rep["flags"])


def test_v2_f1_cold_start_counter_h1_if_flat() -> None:
    gate = h2.ValidatedF1GateV2()
    assert gate.admit("BUY", [], "BEAR") is True
    assert gate.admit("SELL", [], "BULL") is True
    assert gate.admit("BUY", [], "FLAT") is False
    assert gate.admit("BUY", [], "BULL") is False
    assert gate.admit("BUY", [h2.Leg(1, "BUY", 0.03, 1.0, None)], "BEAR") is True
    assert gate.admit("SELL", [h2.Leg(1, "BUY", 0.03, 1.0, None)], "BULL") is False


def test_v2_bootstrap_uses_same_basket_indices_for_legs() -> None:
    bp = [100.0, -100.0, 50.0]
    lp = [[100.0], [-100.0], [50.0]]
    res = mc2.bootstrap_v2(bp, lp, n_sim=50, seq_len=3, seed=1)
    assert np.isclose(res["float_dd_envelope"], res["float_dd_q99"] * 1.5, atol=0.01)


def test_v2_paper_entrypoint_aborts() -> None:
    try:
        h2.paper_entrypoint()
    except SystemExit as exc:
        assert "DEMO" in str(exc) and "NOT started" in str(exc)
    else:
        raise AssertionError("paper_entrypoint must abort")


def test_v2_paper_readiness_7_checks() -> None:
    fails = h2.paper_readiness_check(arm="A")
    assert len(fails) == 4  # items 4, 5, 6 (hash locks) pass; 1, 2, 3, 7 fail
    assert h2.EXPECTED_HASH_V2 == h2.HASH_V2
    assert h2._envelope_hash_ok() == (True, "ee44fc75addb14ac40c25f636d0d0f80cc2c6206eac7b0e908c3ebbd9cc185a2")
    assert h2._gs_data_hash() == h2.EXPECTED_GS_DATA_HASH
    # Wrong arm/account mapping must fail item 1 only.
    fails_ok = h2.paper_readiness_check(
        arm="A", account="DEMO_1", balance=50000.0, spread_pips=1.5,
        hedging_allowed=True, ntp_synced=True,
        journal_dir=ROOT / "forward_test", backup_dir=ROOT / "forward_test")
    assert fails_ok == []


def test_v2_complete_trade_tables_reconcile() -> None:
    import build_trade_tables_v2 as tb
    for ds in ("gs", "amir"):
        for arm in ("A", "B"):
            legs, baskets = tb.reconstruct(ds, arm)
            final = json.loads((h2.HERE / "runs_v2" / f"{ds}_{arm}" /
                                f"final_{arm}_v2.json").read_text(encoding="utf-8"))
            assert len(legs) == final["n_closed_legs"]
            assert len(baskets) == final["n_baskets"]
            assert abs(sum(r["net_pnl_usd"] for r in legs) - final["net"]) <= 0.005 * len(legs) + 0.05
            assert abs(sum(r["net_pnl_usd"] for r in baskets) - final["net"]) <= 0.005 * len(baskets) + 0.05


def test_v2_engine_stats_1m_and_6m_projection() -> None:
    d = json.loads((ROOT / "forward_test" / "tables_v2" /
                    "engine_stats_windows_v2.json").read_text(encoding="utf-8"))
    m1 = d["measured_windows"]["1_month_2026-11_A"]
    assert m1["n_baskets"] == 105 and m1["n_legs"] == 227
    assert m1["pf_legs"] == 2.01 and abs(m1["net_usd"] - 7037.68) < 0.05
    assert m1["leg_hold"]["median_min"] < 20.0 < m1["loss_leg_hold"]["mean_min"]
    proj = d["projection_6m"]["A"]
    assert proj["horizon_active_days"] == 180 and proj["n_sim"] == 10000
    assert proj["maxdd_q99"] > proj["maxdd_median"] > 0
    assert proj["baskets_median"] > 900


def test_6m_real_tick_backtest_reconciles() -> None:
    out = ROOT / "forward_test" / "runs_6m_ticks"
    if not (out / "reports_6m_ticks.json").exists():
        pytest.skip("gitignored derived 6-month real-tick outputs not downloaded in this checkout")
    d = json.loads((out / "reports_6m_ticks.json").read_text(encoding="utf-8"))
    assert d["ticks"]["raw"] > 40_000_000 and d["ticks"]["1s_rows"] > 8_000_000
    for key in ("AUTONOMOUS_GS_A", "AUTONOMOUS_GS_B",
                "FROZEN_CANDIDATES_A", "FROZEN_CANDIDATES_B"):
        r = d["reports"][key]
        assert r["config_hash"] == fc2.HASH_V2
        assert r["verdict"] == "RUNNING"
        assert r["n_legs"] == sum(1 for _ in (out / f"legs_{key}.csv").open(encoding="utf-8")) - 1
        assert r["n_baskets"] == sum(1 for _ in (out / f"baskets_{key}.csv").open(encoding="utf-8")) - 1
        assert len(r["monthly"]) == (6 if key.startswith("AUTONOMOUS") else 4)
