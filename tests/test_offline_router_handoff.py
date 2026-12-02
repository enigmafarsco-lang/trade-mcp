"""Mechanism tests, NOT market data. Exercise the real V5 routers on invented quotes."""

import pytest

from trade_mcp.all_weather_paper import AllWeatherPaperSuite
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine, build_m5_pullback_config
from trade_mcp.multi_symbol_aw_v4 import NormalizedAllWeatherV5

T = 1609502400.0


@pytest.fixture(params=["normalized-paper", "gold-shadow"])
def hybrid(request):
    if request.param == "gold-shadow":
        r = AllWeatherPaperSuite(wave_model="v5_m5_pullback")
        return r, r.m5_trend_engine, r.calm_engine
    r = NormalizedAllWeatherV5(
        "TOY", price_scale=1, usd_per_price_unit=100, wave_model="v5_m5_pullback"
    )
    return r, r.m5_engine, r.suite.calm_engine


@pytest.mark.parametrize("continues", [False, True], ids=["flat-after-stop", "fresh-impulse"])
def test_sibling_needs_a_signal_but_not_the_closed_m5_engines_cooldown(hybrid, continues):
    router, m5, _ = hybrid

    def tick(sec, bid):
        return router.on_tick(ts=T + sec, bid=bid, ask=bid + 0.30, m1_context={})

    for i in range(35):
        assert not tick(i, 3600)
    # Set up only the initial L1 with the production sizer. No injected entry
    # signals, pending orders, shortened cooldowns or forced exits after this.
    m5._atr = 1.75
    assert m5._open_position(
        ts=T + 34, bid=3600, ask=3600.30, side="sell", sl_dist=2.8, trigger="fixture"
    )
    closes, opens = [], []
    for i in range(1, 86):
        sec = 34 + i
        for ev in tick(sec, 3600 + 0.22 * min(i, 30 if continues else 12)):
            if ev["type"] == "CLOSE_ALL":
                closes.append((sec, ev["engine"], ev["wave"]["exit_reason"]))
            elif ev["type"] == "OPEN_L1":
                opens.append((sec, ev["engine"], ev["side"]))
    assert closes == [(46, "M5_EMA_PULLBACK_PRO", "hard_sl")]
    assert m5.cooldown_until == T + 46 + 180
    assert opens == ([(57, "VSNAP6_24H", "buy")] if continues else [])


@pytest.mark.parametrize("side", ["buy", "sell"])
@pytest.mark.parametrize("armed", [False, True], ids=["below-be-arm", "gap-through-locked-stop"])
def test_native_green_to_realized_loss_is_possible_on_both_sides(side, armed):
    e = M5CandleTrendEngine(cfg=build_m5_pullback_config())
    e._atr = 1.0
    entry = 100.1 if side == "buy" else 100.0
    sign = 1 if side == "buy" else -1
    assert e._open_position(ts=T, bid=100, ask=100.1, side=side, sl_dist=1.6, trigger="fixture")

    def observe(i, gain):
        # gain is the favorable movement at the *executable* mark, not the mid.
        mark = entry + sign * gain
        bid = mark if side == "buy" else mark - 0.1
        return e.on_tick(ts=T + i, bid=bid, ask=bid + 0.1)

    events = observe(1, 1.6 if armed else 1.0)
    assert bool(events) == armed and e.basket["stop_locked"] == armed
    if armed:
        assert e.basket["stop"] == pytest.approx(entry + sign * 0.2)
    wave = observe(2, -2.0)[0]["wave"]
    assert wave["exit_reason"] == ("trail_sl" if armed else "hard_sl")
    assert wave["exit_price"] == pytest.approx(entry - sign * 2.0) and wave["net_pnl_usd"] < 0


def test_zscore_uses_bar_cooldown_not_a_universal_symbol_mutex(hybrid):
    router, m5, z = hybrid
    # Causal toy seed: oscillation, then stretch and turn. Use the real
    # closed-M1 Z-score signal, NOT a stub that returns OPEN unconditionally.
    closes = [3600.0 + (0.55 if i % 2 else -0.55) for i in range(59)] + [3604.2]
    bars = [[T + (i - 60) * 60, p, p + 0.3, p - 0.3, p, 1] for i, p in enumerate(closes)]
    router.seed_m1_bars(bars, server_now_ts=T, spread=0.1)

    def tick(i, bid):
        return router.on_tick(ts=T + i, bid=bid, ask=bid + 0.1, m1_context={})

    assert not tick(0, 3603.8)
    assert m5._open_position(
        ts=T, bid=3603.8, ask=3603.9, sl_dist=3.2, side="buy", trigger="fixture"
    )
    for i in range(1, 60):
        tick(i, 3603.8)
    evs = tick(60, 3603.8)
    assert [(e["engine"], e["side"]) for e in evs if e["type"] == "OPEN_L1"] == [
        ("ZSCORE_MR_24H", "sell")
    ]
    assert m5.basket and z.basket
    stop = z.basket["stop"]
    tick(61, 3603.2)
    assert z.unrealized_pnl_usd(3603.2, 3603.3) > 0 and not z.basket["be_armed"]
    for i, bid in enumerate((3604.2, 3605.2, 3606.2, stop), start=62):
        evs = tick(i, bid)
    wave = next(
        e["wave"] for e in evs if e["type"] == "CLOSE_ALL" and e["engine"] == "ZSCORE_MR_24H"
    )
    assert wave["exit_reason"] == "hard_stop_loss" and wave["net_pnl_usd"] < 0
    assert z.cooldown_bars_left == z.cfg.loss_cooldown_bars == 6
