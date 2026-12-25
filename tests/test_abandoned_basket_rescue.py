"""Offline tests for AbandonedBasketRescue module and its real-tick evaluation."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "forward_test"))

import abandoned_basket_rescue as abr  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402

T0 = datetime(2026, 11, 15, tzinfo=timezone.utc)


def _basket(*, direction: str = "SELL", age_h: float = 50.0,
            pnl_pips: float = -120.0) -> abr.BasketSnapshot:
    return abr.BasketSnapshot(
        direction=direction, vwap=4000.0, current_price=4012.0,
        total_volume=0.06, n_legs=6,
        open_time=T0 - timedelta(hours=age_h), floating_pnl_pips=pnl_pips)


def test_rescue_requires_all_three_conditions() -> None:
    r = abr.AbandonedBasketRescue()
    strong_bull = abr.H4Context(gradient=3.0, atr_pips=20.0)

    close, why = r.should_close(_basket(), strong_bull, T0)
    assert close and why.startswith("ABANDONED_BASKET_CLOSE")

    # 1) too young
    ok, why = r.should_close(_basket(age_h=3.0), strong_bull, T0)
    assert not ok and why.startswith("TOO_YOUNG")
    # 2) not deep enough
    ok, why = r.should_close(_basket(pnl_pips=-50.0), strong_bull, T0)
    assert not ok and why.startswith("NOT_DEEP_ENOUGH")
    # 3) H4 neutral or same direction as basket
    ok, why = r.should_close(_basket(), abr.H4Context(gradient=0.0, atr_pips=20.0), T0)
    assert not ok and why.startswith("H4_NOT_AGAINST")
    ok, why = r.should_close(_basket(), abr.H4Context(gradient=-3.0, atr_pips=20.0), T0)
    assert not ok and why.startswith("H4_NOT_AGAINST")
    # BUY basket vs strong bear H4
    ok, why = r.should_close(_basket(direction="BUY"),
                             abr.H4Context(gradient=-3.0, atr_pips=20.0), T0)
    assert ok and why.startswith("ABANDONED_BASKET_CLOSE")


def test_rescue_matches_all_five_proposal_examples() -> None:
    r = abr.AbandonedBasketRescue()
    cases = [
        ("SELL", 3.0, -50.0, 0.0, False),
        ("SELL", 24.0, -80.0, -3.0, False),
        ("SELL", 50.0, -120.0, 3.0, True),
        ("SELL", 72.0, -60.0, 0.0, False),
        ("BUY", 30.0, 20.0, 0.0, False),
    ]
    for direction, age_h, pips, grad, expected in cases:
        got, _ = r.should_close(_basket(direction=direction, age_h=age_h, pnl_pips=pips),
                                abr.H4Context(gradient=grad, atr_pips=0.0), T0)
        assert got is expected
    orders = r.evaluate_all([_basket(), _basket(age_h=2.0)],
                            abr.H4Context(gradient=3.0, atr_pips=0.0), T0)
    assert len(orders) == 1 and orders[0]["action"] == "CLOSE_BASKET"


def test_rescue_real_tick_evaluation_reconciles_and_lock_untouched() -> None:
    assert fc2.HASH_V2 == "a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa"
    d = json.loads((ROOT / "forward_test" / "runs_rescue_ticks"
                    / "reports_rescue_ticks.json").read_text(encoding="utf-8"))
    assert d["rescue_params"]["min_age_hours"] == 48.0
    assert d["rescue_params"]["abandonment_pips"] == 100.0
    assert d["rescue_params"]["gradient_threshold"] == 2.0
    r = d["results"]
    assert len(r) == 12
    for stream in ("AUTONOMOUS_GS", "FROZEN_CANDIDATES", "AMIR_SEP"):
        for arm in ("A", "B"):
            b, x = r[f"{stream}_{arm}_BASELINE"], r[f"{stream}_{arm}_RESCUE"]
            assert sum(b["close_reasons"].values()) == b["n_baskets"]
            assert sum(x["close_reasons"].values()) == x["n_baskets"]
            if stream == "AUTONOMOUS_GS":
                assert x["close_reasons"]["ABANDONED_RESCUE"] == 6
                assert x["net"] < b["net"] and x["pf_legs"] < b["pf_legs"]
            else:
                assert x == b  # rescue never fires on frozen / Amir streams
