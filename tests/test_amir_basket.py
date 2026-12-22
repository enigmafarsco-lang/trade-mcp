"""Tests for the amir basket-grid method (research/amir_trades). Offline, no MT5."""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research" / "amir_trades"
if str(RESEARCH) not in sys.path:
    sys.path.insert(0, str(RESEARCH))

from basket_strategy import (  # noqa: E402
    BasketParams, calibrate_from_csv, lot_for_entry, simulate, simulate_quotes, summarize,
)
from load_trades import group_baskets, load_positions  # noqa: E402

CSV = RESEARCH / "ReportHistory-amir.csv"


def _buy_once(i, p):
    return "buy" if i == 0 else None


def test_lot_doubles_per_level_and_respects_entries_per_level():
    p = BasketParams(base_lot=0.01, multiplier=2.0, entries_per_level=1)
    assert [lot_for_entry(n, p) for n in range(4)] == [0.01, 0.02, 0.04, 0.08]
    p2 = BasketParams(base_lot=0.01, multiplier=2.0, entries_per_level=2)
    assert [lot_for_entry(n, p2) for n in range(4)] == [0.01, 0.01, 0.02, 0.02]


def test_buy_adds_on_step_and_closes_at_weighted_target():
    # entry 100.00 (0.01). drop 5 -> add at 95.00 (0.02). wavg = 96.6667.
    # target = wavg + 5 = 101.6667 -> price rises through it and the basket closes.
    path = [100.0, 99.0, 95.0, 96.0, 101.7]
    p = BasketParams(base_lot=0.01, step=5.0, target=5.0, multiplier=2.0)
    res = simulate(path, _buy_once, p)
    assert len(res) == 1
    r = res[0]
    assert r.closed and r.entries == 2 and r.max_lot == 0.02
    # closes at the crossing tick (101.7), not at the exact target level
    expected = (101.7 - 100.0) * 0.01 * 100 + (101.7 - 95.0) * 0.02 * 100
    assert r.pnl == pytest.approx(expected, rel=1e-9)
    assert r.pnl > 0


def test_no_stop_loss_basket_stays_open_through_deep_drawdown():
    path = [100.0] + [100.0 - 5.0 * k for k in range(1, 40)]  # keeps falling forever
    res = simulate(path, _buy_once, BasketParams(max_levels=9))
    assert len(res) == 1 and not res[0].closed
    assert res[0].entries == 9          # adds stop at max_levels
    assert res[0].pnl < 0 and res[0].max_floating_loss == res[0].pnl


def test_max_levels_caps_entries():
    path = [100.0] + [100.0 - 5.0 * k for k in range(1, 30)]
    res = simulate(path, _buy_once, BasketParams(max_levels=3))
    assert res[0].entries == 3


def test_sell_basket_mirrors_buy():
    path = [100.0, 101.0, 105.0, 104.0, 98.0]  # sell at 100, adds at 105, target below wavg
    res = simulate(path, lambda i, p: "sell" if i == 0 else None,
                   BasketParams(step=5.0, target=5.0))
    assert res[0].closed and res[0].side == "sell" and res[0].pnl > 0


def test_one_basket_at_a_time_then_new_basket_after_close():
    path = [100.0, 105.5, 106.0, 110.0]
    calls = []

    def sig(i, p):
        calls.append(i)
        return "buy"

    res = simulate(path, sig, BasketParams(step=5.0, target=5.0))
    # first basket opens at index 0 and closes at 105.5 (>= 100+5); the signal fires
    # again on that same tick, so a new basket opens at index 1 (slot freed first)
    assert res[0].closed and res[0].open_index == 0
    assert res[1].open_index == 1


def test_one_per_side_allows_hedged_baskets():
    # buy opens at 100; sell opens at 101 on the same path while buy is still open.
    path = [100.0, 101.0, 99.0]
    sig = lambda i, b, a: {0: "buy", 1: "sell"}.get(i)
    res = simulate_quotes([(p, p) for p in path], lambda i, b, a: sig(i, b, a),
                          BasketParams(step=5.0, target=5.0), one_per_side=True)
    sides = sorted(r.side for r in res)
    assert sides == ["buy", "sell"]


def test_invalid_params_rejected():
    with pytest.raises(ValueError):
        simulate([1.0, 2.0], _buy_once, BasketParams(step=0))
    with pytest.raises(ValueError):
        simulate([1.0, 2.0], _buy_once, BasketParams(max_levels=0))


def test_summary_counts_open_and_closed():
    path = [100.0, 95.0, 101.0, 90.0]
    res = simulate(path, _buy_once, BasketParams(step=5.0, target=5.0))
    s = summarize(res)
    assert s["baskets"] == len(res) and s["closed"] + s["open_at_end"] == s["baskets"]


# ---- checks against the real broker history --------------------------------

@pytest.mark.skipif(not CSV.exists(), reason="amir CSV not present")
def test_real_csv_contract_size_and_basket_pnl_formula():
    pos = load_positions(CSV)
    assert len(pos) == 3156
    assert all(p.sl == 0 for p in pos)  # no stop loss in the real account
    for members in group_baskets(pos).values():
        reported = sum(p.profit for p in members)
        formula = sum((1 if p.side == "buy" else -1) * (p.close_price - p.open_price)
                      * p.volume * 100 for p in members)
        assert abs(reported - formula) < 0.1


@pytest.mark.skipif(not CSV.exists(), reason="amir CSV not present")
def test_calibration_matches_default_params():
    c = calibrate_from_csv(CSV)
    d = BasketParams()
    assert c["step_median"] == pytest.approx(d.step, abs=0.01)
    assert c["multiplier_median"] == pytest.approx(d.multiplier)
    assert c["target_median"] == pytest.approx(d.target, abs=0.1)
    assert c["max_levels"] == d.max_levels


def test_cap_exit_closes_at_market_when_cap_reached():
    # buy at 100, adds at 95 and 90 (max_levels=3, cap_exit on). Next step-down at 85 is
    # the cap: the basket closes at market (bid 85) instead of adding.
    path = [100.0, 95.0, 90.0, 85.0, 84.0]
    res = simulate(path, _buy_once,
                   BasketParams(step=5.0, target=5.0, max_levels=3, cap_exit=True))
    assert len(res) == 1 and res[0].closed and res[0].exit_reason == "cap"
    assert res[0].entries == 3 and res[0].close_index == 3
    assert res[0].pnl < 0


def test_no_cap_exit_holds_at_cap():
    path = [100.0, 95.0, 90.0, 85.0, 84.0]
    res = simulate(path, _buy_once, BasketParams(step=5.0, target=5.0, max_levels=3))
    assert len(res) == 1 and not res[0].closed and res[0].exit_reason == "open"


def test_broker_offset_is_dst_aware():
    import calendar
    import sys
    from datetime import datetime
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research" / "amir_trades"))
    from load_trades import broker_to_utc_epoch
    for dt, off in [(datetime(2026, 9, 15, 12), 3), (datetime(2026, 10, 30, 12), 3),
                    (datetime(2026, 11, 2, 12), 2), (datetime(2026, 12, 10, 12), 2)]:
        assert calendar.timegm(dt.timetuple()) - broker_to_utc_epoch(dt) == off * 3600


def test_profit_factor_counts_open_losing_basket():
    from basket_strategy import BasketResult, full_stats
    res = [BasketResult(side="buy", open_index=0, close_index=1, entries=1, max_lot=0.01,
                        total_lot=0.01, pnl=100.0, max_floating_loss=0.0, closed=True, exit_reason="target"),
           BasketResult(side="sell", open_index=2, close_index=2, entries=1, max_lot=0.01,
                        total_lot=0.01, pnl=-300.0, max_floating_loss=-300.0, closed=False, exit_reason="")]
    st = full_stats(res)
    assert st["profit_factor_closed_only"] == float("inf")
    assert st["profit_factor"] == round(100 / 300, 3)
