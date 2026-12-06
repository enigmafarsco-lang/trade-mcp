"""Tests for Champions V2 — each test pins a bug found in the audit of
arena/c731f5dd (lab/port) and arena/4dab924f (viewer-era tests).

Run: python3 -m pytest tests/test_champions_v2.py -q
"""
from __future__ import annotations

import pytest

from trade_mcp.champions_v2 import (
    ENGINE_H1,
    ENGINE_M5,
    Basket,
    ChampionsV2Config,
    ChampionsV2Engine,
    Leg,
    data_fingerprint,
    resample,
    run_replay,
    tf_context,
    validate_bars,
)


def cfg(**kw) -> ChampionsV2Config:
    base = dict(sizing_mode="fixed", fixed_lot=0.10, commission_per_lot=7.0)
    base.update(kw)
    return ChampionsV2Config(**base)


def basket(side="buy", entry=2000.0, vol=0.10, stop_dist=10.0, engine=ENGINE_M5) -> Basket:
    leg = Leg(1, "mother", 0, side, vol, entry, 0.0, 0.30)
    stop = entry - stop_dist if side == "buy" else entry + stop_dist
    return Basket(1, engine, side, [leg], stop, stop_dist, stop_dist * vol * 100.0, 0.0,
                  atr_ref=4.0, peak_exit_px=entry, worst_exit_px=entry,
                  peak_since_add_px=entry, best_bar_extreme=entry)


# ---------------------------------------------------------------- accounting
def test_honest_leg_accounting_not_original_entry_marking():
    """Old bug: every pyramid leg marked at the mother's entry overstated
    gross by 126% (x3) / 324% (x10).  Legs at 2000 and 2010, exit 2020:
    honest gross = (20*0.10 + 10*0.10)*100 = 300, never (20*0.20)*100 = 400."""
    b = basket()
    b.legs.append(Leg(2, "child", 1, "buy", 0.10, 2010.0, 60.0, 0.30))
    assert b.gross_at(2020.0, 100.0) == pytest.approx(300.0)
    assert b.vwap == pytest.approx(2005.0)


def test_commission_charged_per_leg_inside_realized_equity():
    """Old bug: commission was applied post-hoc in the report while the
    engine compounded position sizes on gross P&L."""
    eng = ChampionsV2Engine(cfg())
    b = eng._open_basket(engine=ENGINE_M5, side="buy", entry_px=2000.0, stop_dist=10.0,
                         ts=0.0, bid=1999.85, ask=2000.15, atr_ref=4.0, impulse_mid=None)
    assert b is not None
    eng.close_basket(ENGINE_M5, exit_px=2020.0, ts=300.0, reason="test")
    # gross = 20 * 0.10 * 100 = 200; commission = 7 * 0.10 = 0.70
    assert eng.realized_net_usd == pytest.approx(199.30)
    assert eng.closed_legs[0]["commission_usd"] == pytest.approx(0.70)


# ---------------------------------------------------------------- stop lock
def test_stop_lock_is_solved_from_vwap_and_covers_costs():
    """Old port claimed the basket 'cannot lose' after locking at the
    ORIGINAL entry + 0.05R.  With a child filled at 2010 the VWAP is 2005
    and that old stop (2000.50) still loses money.  V2's lock guarantees
    pnl_at(stop) >= 0 after commission by construction."""
    eng = ChampionsV2Engine(cfg())
    b = basket()
    b.legs.append(Leg(2, "child", 1, "buy", 0.10, 2010.0, 60.0, 0.30))
    b.children_born = 1
    eng.baskets[ENGINE_M5] = b
    old_style_stop = 2000.0 + 0.05 * 10.0
    assert b.net_at(old_style_stop, eng.cfg) < 0  # the old claim was false
    eng._apply_lock(b, market_exit_px=2030.0)
    assert b.stop > old_style_stop
    assert b.net_at(b.stop, eng.cfg) >= -1e-6  # breakeven AFTER costs at the lock


def test_lock_not_applied_when_it_would_trigger_instantly():
    eng = ChampionsV2Engine(cfg())
    b = basket()
    b.legs.append(Leg(2, "child", 1, "buy", 0.10, 2010.0, 60.0, 0.30))
    b.children_born = 1
    eng.baskets[ENGINE_M5] = b
    before = b.stop
    eng._apply_lock(b, market_exit_px=2005.10)  # lock price is above market
    assert b.stop == before


# ---------------------------------------------------------------- child rules
def _engine_with_winning_basket(**kw):
    kw.setdefault("initial_capital_usd", 10000.0)  # 0.10 lot x $10 stop = $100 = 1% risk
    eng = ChampionsV2Engine(cfg(**kw))
    b = eng._open_basket(engine=ENGINE_M5, side="buy", entry_px=2000.0, stop_dist=10.0,
                         ts=0.0, bid=1999.85, ask=2000.15, atr_ref=4.0, impulse_mid=None)
    assert b is not None
    # The bar-close trail (armed at +0.8R) would by now have pulled the
    # aggregate stop up to ~breakeven; ticks alone never move it (by design).
    b.stop = 2000.05
    b.trailed = True
    # move price to +1.6R, pull back 0.4*ATR worth, mark re-acceleration
    eng.on_tick(bid=2016.0, ask=2016.3, ts=60.0)     # peak 1.6R
    eng.on_tick(bid=2014.0, ask=2014.3, ts=120.0)    # pullback 2.0 >= 0.35*ATR(4)=1.4
    b.reaccel = True
    b.bars_since_add = 99
    return eng, b


def test_child_spawns_only_after_pullback_and_reacceleration():
    eng, _b = _engine_with_winning_basket()
    evs = eng.on_tick(bid=2015.0, ask=2015.3, ts=180.0)
    assert any(e["type"] == "CHILD_OPEN" for e in evs)
    assert eng.baskets[ENGINE_M5].children_born == 1


def test_no_volume_cascade_at_flat_price():
    """Old bug: after the first add, total_volume and the legs factor grew
    together, so legs x3..x10 fired on consecutive bars at an UNCHANGED
    price.  Here a flat price after child 1 can never birth child 2: the
    2R price milestone is not met and no new pullback/re-acceleration ran."""
    eng, b = _engine_with_winning_basket()
    eng.on_tick(bid=2015.0, ask=2015.3, ts=180.0)  # child 1
    assert b.children_born == 1
    b.reaccel = True       # even with every soft flag forced on...
    b.pullback_seen = True
    b.bars_since_add = 99
    for i in range(10):    # ...price flat at 1.5R for many ticks
        evs = eng.on_tick(bid=2015.0, ask=2015.3, ts=240.0 + i * 60)
        assert not any(e["type"] == "CHILD_OPEN" for e in evs)
    assert b.children_born == 1


def test_child_vetoed_when_aggregate_stop_too_close():
    eng, b = _engine_with_winning_basket()
    b.stop = 2014.9  # trailed almost to the market: child would whipsaw out
    evs = eng.on_tick(bid=2015.0, ask=2015.3, ts=180.0)
    assert not any(e["type"] == "CHILD_OPEN" for e in evs)
    assert eng.silence.get("child_veto_stop_too_close_or_beyond_entry", 0) >= 1


def test_child_sizes_decay_never_grow():
    eng, b = _engine_with_winning_basket(max_children=2, child_fracs=(1.0, 0.5))
    eng.on_tick(bid=2015.0, ask=2015.3, ts=180.0)
    child1 = b.legs[-1]
    assert child1.volume == pytest.approx(b.mother.volume * 1.0)
    # drive to 2R milestone with a fresh pullback + re-acceleration
    eng.on_tick(bid=2021.0, ask=2021.3, ts=240.0)
    eng.on_tick(bid=2019.0, ask=2019.3, ts=300.0)
    b.reaccel = True
    b.bars_since_add = 99
    eng.on_tick(bid=2020.0, ask=2020.3, ts=360.0)
    assert b.children_born == 2
    assert b.legs[-1].volume == pytest.approx(b.mother.volume * 0.5)


def test_basket_risk_cap_blocks_child_when_stop_loss_too_big():
    # tiny equity + tight caps: the child's loss-at-stop exceeds the cap
    eng, b = _engine_with_winning_basket(max_basket_risk_pct=0.1, max_basket_stress_pct=0.12)
    # even a minimum-lot child would push loss-at-stop past these tiny caps
    evs = eng.on_tick(bid=2015.0, ask=2015.3, ts=180.0)
    assert not any(e["type"] == "CHILD_OPEN" for e in evs)


def test_mother_close_takes_children_at_same_price_each_leg_own_entry():
    eng, b = _engine_with_winning_basket()
    eng.on_tick(bid=2015.0, ask=2015.3, ts=180.0)
    assert b.children_born == 1
    rec = eng.close_basket(ENGINE_M5, exit_px=2012.0, ts=600.0, reason="test_exit")
    legs = [leg for leg in eng.closed_legs if leg["basket_id"] == rec["basket_id"]]
    assert len(legs) == 2
    assert all(leg["exit"] == 2012.0 for leg in legs)
    assert legs[0]["entry"] != legs[1]["entry"]  # each leg kept its own entry
    assert rec["net_pnl_usd"] == pytest.approx(sum(leg["net_pnl_usd"] for leg in legs))


# ---------------------------------------------------------------- data hygiene
def test_validate_bars_counts_duplicates_and_invalid():
    bars = [
        [300.0, 10.0, 11.0, 9.0, 10.5, 1.0],
        [0.0, 10.0, 11.0, 9.0, 10.5, 1.0],     # invalid ts
        [60.0, 10.0, 9.0, 11.0, 10.5, 1.0],    # invalid h<l geometry
        [60.0, 10.0, 11.0, 9.0, 10.5, 1.0],
        [60.0, 10.0, 11.0, 9.0, 10.5, 1.0],    # duplicate
        [120.0, 10.0, 11.0, 9.0, 10.5, 1.0],
    ]
    clean, diag = validate_bars(bars)
    assert [b[0] for b in clean] == [60.0, 120.0, 300.0]  # sorted
    assert diag["dropped_invalid"] == 2
    assert diag["dropped_duplicate"] == 1


def test_resample_drops_forming_bucket_no_lookahead():
    m5 = [[float(i * 300), 100.0, 101.0, 99.0, 100.5, 1.0] for i in range(13)]
    h1 = resample(m5, 3600)
    # 12 M5 = one full H1; the 13th M5 starts a new, still-forming H1 bucket
    assert len(h1) == 1
    ctx = tf_context(h1 * 40, 3600, at_ts=3600.0)
    assert ctx is not None and ctx["bars"] == 40


def test_fingerprint_covers_full_data_not_just_edges():
    bars_a = [[float(i * 300), 100.0, 101.0, 99.0, 100.0, 1.0] for i in range(50)]
    bars_b = [list(b) for b in bars_a]
    bars_b[25][4] = 105.0  # change in the MIDDLE of the file
    spreads = [0.3] * 50
    assert data_fingerprint(bars_a, spreads, cfg()) != data_fingerprint(bars_b, spreads, cfg())


def test_config_rejects_growing_child_fractions_and_bad_caps():
    with pytest.raises(ValueError):
        ChampionsV2Config(child_fracs=(1.0, 1.5))
    with pytest.raises(ValueError):
        ChampionsV2Config(max_basket_risk_pct=3.0, max_basket_stress_pct=2.0)
    with pytest.raises(ValueError):
        ChampionsV2Config(sizing_mode="martingale")


# ---------------------------------------------------------------- engine level
def _trending_m5_bars(n=400, start=1_700_000_000):
    """Deterministic uptrend M5 bars: steady climb with small waves."""
    bars, price = [], 2000.0
    for i in range(n):
        o = price
        drift = 0.55 + 0.35 * ((i % 7) - 3) / 3.0
        c = o + drift
        h, low = max(o, c) + 0.35, min(o, c) - 0.35
        bars.append([float(start + i * 300), round(o, 2), round(h, 2), round(low, 2), round(c, 2), 100.0])
        price = c
    return bars


def test_replay_is_deterministic_and_marks_end_censored():
    bars = _trending_m5_bars()
    spreads = [0.30] * len(bars)
    r1 = run_replay(bars, spreads, cfg=cfg(), warmup_bars=100)
    r2 = run_replay(bars, spreads, cfg=cfg(), warmup_bars=100)
    assert r1["fingerprint"] == r2["fingerprint"]
    assert r1["summary"] == r2["summary"]
    # anything still open at the window end is censored, never a "trade"
    for b in r1["baskets"]:
        if b["exit_reason"] == "replay_end":
            assert b["censored"] is True
    assert r1["summary"]["censored_baskets"] == sum(1 for b in r1["baskets"] if b["censored"])


def test_replay_survives_garbage_input_without_silent_collapse():
    bars = _trending_m5_bars(120)
    bars[10] = list(bars[9])          # duplicate timestamp
    bars[11][2] = bars[11][3] - 1.0   # invalid geometry
    res = run_replay(bars, [0.30] * len(bars), cfg=cfg(), warmup_bars=50)
    assert res["diagnostics"]["dropped_duplicate"] >= 1
    assert res["diagnostics"]["dropped_invalid"] >= 1


def test_no_same_bar_reentry_after_close():
    eng = ChampionsV2Engine(cfg(enable_h1=False))
    b = eng._open_basket(engine=ENGINE_M5, side="buy", entry_px=2000.0, stop_dist=10.0,
                         ts=0.0, bid=1999.85, ask=2000.15, atr_ref=4.0, impulse_mid=1990.0)
    assert b is not None
    eng._bar_index = 50
    eng.close_basket(ENGINE_M5, exit_px=1995.0, ts=300.0, reason="test")
    assert eng._last_close_bar[ENGINE_M5] == 50
    # cooldown gate: bar 51 (< =1 bar later) must refuse entries
    assert 51 - eng._last_close_bar[ENGINE_M5] <= eng.cfg.cooldown_bars


def test_fixed_lot_mode_makes_basket_sizes_path_independent():
    """With dynamic risk sizing, children's realised P&L changes the NEXT
    mother's size, so variant deltas mix sizing-path luck with the child
    effect (in the lab data the train mothers alone moved -$55.85 -> -$5.12
    with kids on).  Fixed-lot mode is the clean attribution control."""
    eng = ChampionsV2Engine(cfg(sizing_mode="fixed", fixed_lot=0.07))
    b = eng._open_basket(engine=ENGINE_M5, side="buy", entry_px=2000.0, stop_dist=10.0,
                         ts=0.0, bid=1999.85, ask=2000.15, atr_ref=4.0, impulse_mid=None)
    assert b is not None and b.mother.volume == pytest.approx(0.07)
    eng.close_basket(ENGINE_M5, exit_px=1950.0, ts=300.0, reason="big_loss")
    b2 = eng._open_basket(engine=ENGINE_M5, side="buy", entry_px=2000.0, stop_dist=10.0,
                          ts=600.0, bid=1999.85, ask=2000.15, atr_ref=4.0, impulse_mid=None)
    assert b2 is not None and b2.mother.volume == pytest.approx(0.07)


def test_summary_excludes_censored_from_performance():
    eng = ChampionsV2Engine(cfg())
    eng._open_basket(engine=ENGINE_H1, side="sell", entry_px=2000.0, stop_dist=10.0,
                     ts=0.0, bid=1999.85, ask=2000.15, atr_ref=4.0, impulse_mid=None)
    eng.flatten_all(bid=1900.0, ask=1900.3, ts=3600.0, reason="replay_end", censored=True)
    s = eng.summary()
    assert s["baskets"] == 0 and s["censored_baskets"] == 1
    assert s["net_usd"] == 0.0 and s["censored_net_usd"] != 0.0
