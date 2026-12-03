"""Controls must pass. Strict expected failures track business invariants, not a contract to keep a bug."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import probe_native_stop_start as p  # noqa: E402


def test_chronological_m5_control_and_inputs_to_freeze_and_stop_probes():
    assert p.clock_roll(False)["bars_held"] == 1 and not p.clock_roll(False)["violated"]
    for paper in (True, False):
        r = p.reseed(paper)
        assert r["warm_before"] >= 21 and r["reopen"] == 1 and r["direct_seed_control"] >= 21
    assert all(not p.partial_stop(s)["ordinary_accepted"] for s in ("buy", "sell"))


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="reopen clears M5 but history seed latch is stale; see stop/start audit",
)
@pytest.mark.parametrize("paper", [True, False])
def test_new_epoch_with_sufficient_closed_history_should_be_reseeded(paper):
    assert not p.reseed(paper)["violated"]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="a backwards M5 boundary is counted as another closed candle",
)
def test_reanchoring_chart_clock_must_not_duplicate_an_m5():
    assert not p.clock_roll(True)["violated"]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="forced partial stop update can widen a tighter tracked SL",
)
@pytest.mark.parametrize("side", ["buy", "sell"])
def test_stale_partial_event_must_not_loosen_the_runner_stop(side):
    assert not p.partial_stop(side)["violated"]


@pytest.mark.parametrize("paper", [True, False])
def test_zscore_really_triggers_on_control_and_protective_exit_survives_teleport(paper):
    control = p.safety_block(paper, False)
    guarded = p.safety_block(paper, True)
    assert control["opens"] == [[60, "ZSCORE_MR_24H", "sell"]] and control["teleports"] == 0
    assert control["following_stop_reasons"] == ["hard_stop_loss"]
    assert guarded["teleports"] == 2 and guarded["blocked_until_s"] == 101


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Z-score has no cooldown_until; native signal opens inside the real teleport block",
)
@pytest.mark.parametrize("paper", [True, False])
def test_global_bad_tick_gate_blocks_new_zscore_risk_but_not_its_stop(paper):
    assert not p.safety_block(paper, True)["violated"]


def test_gold_suite_control_reports_marked_dd_separately_from_closed_dd():
    c = p.equity_drawdown(False)
    assert c["observed_drop"] == 2 and c["closed_dd"] == 0 and not c["violated"]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="PAPER inherits base-suite equity DD despite auxiliary M5 floating loss",
)
def test_auxiliary_open_loss_must_be_in_equity_drawdown():
    assert not p.equity_drawdown(True)["violated"]


def test_same_process_lot_budget_control_and_prior_owned_position_visible_at_preflight():
    r = p.restart_lot_cap()
    assert r["before"] == r["after_offer_same_process"] == r["lot_cap"]
    assert r["existing_seen_by_preflight"] == 1 and r["checkpoint_had_ticket"]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="fresh hedging executor sees the old bot ticket but excludes it from the across-bot lot cap",
)
def test_starting_a_new_worker_must_not_regrant_already_used_gross_lot_budget():
    assert not p.restart_lot_cap()["violated"]
