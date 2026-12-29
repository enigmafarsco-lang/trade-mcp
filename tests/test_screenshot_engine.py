from trade_mcp.engines import Bar
from trade_mcp.screenshot_engine import (
    Plan,
    ScreenOpts,
    atr,
    build_plan,
    ema,
    run_screen_engine,
    simulate,
)

START = 1786964400  # 2026-08-17 11:00 UTC, outside rollover for the short test sequences
ROLLOVER = 1786998400  # 21:00 UTC


def bars_from_closes(closes, start=START, wick=0.2, opens=None):
    out = []
    for i, c in enumerate(closes):
        o = opens[i] if opens else (closes[i - 1] if i else c)
        out.append(Bar(start + 60 * i, o, max(o, c) + wick, min(o, c) - wick, c))
    return out


def base(**kw):
    # old tests describe next-open fills and colour exits explicitly; the defaults are stop entry and EMA20 exit
    d = dict(tf="M1", spread_model="flat", flat_spread=0.0, block_rollover=False, macro_ema=0, entry_mode="next_open", exit_mode="colour")
    d.update(kw)
    return ScreenOpts(**d)


def test_ema_and_atr_basic():
    e = ema([1, 2, 3, 4, 5], 3)
    assert e[:2] == [None, None] and e[2] == 2.0
    bars = bars_from_closes([10, 11, 12, 13])
    a = atr(bars, 2)
    assert a[0] is None and a[1] is not None


def test_color_pullback_long_fills_next_open_and_matches_colour():
    closes = [100 + 0.5 * i for i in range(80)]
    bars = bars_from_closes(closes)
    es = ema(closes, 20)
    ef = ema(closes, 10)
    d = 60
    # the candle dips to the slow EMA and closes back above both lines with a bullish body
    bars[d] = Bar(bars[d].ts, closes[d] - 0.2, closes[d] + 0.2, es[d] - 0.01, closes[d])
    o = base(engine="color_pullback", tangle_atr=0.0, macro_ema=0)
    tf_bars, a, plan = build_plan(bars, o)
    assert plan.sig[d] == 1
    assert ef[d] > es[d]
    trades = simulate(tf_bars, a, plan, o)
    t = next(t for t in trades if t.sig_ts == bars[d].ts)
    assert t.entry == tf_bars[d + 1].open  # no look-ahead: fill at next bar open, flat zero spread
    assert t.side == "long"


def test_interwoven_lines_block_every_signal():
    closes = [100 + 0.5 * i for i in range(80)]
    bars = bars_from_closes(closes)
    es = ema(closes, 20)
    d = 60
    bars[d] = Bar(bars[d].ts, closes[d] - 0.2, closes[d] + 0.2, es[d] - 0.01, closes[d])
    o_ok = base(engine="color_pullback", tangle_atr=0.0)
    o_tangled = base(engine="color_pullback", tangle_atr=1e9)  # everything counts as interwoven
    assert build_plan(bars, o_ok)[2].sig[d] == 1
    assert all(s == 0 for s in build_plan(bars, o_tangled)[2].sig)


def test_colour_exit_closes_long_at_next_open():
    # uptrend (long entry forced at bar 60), then a fall that flips EMA10 below EMA20
    closes = [100 + 0.5 * i for i in range(60)] + [125 - 2.0 * k for k in range(1, 15)]
    bars = bars_from_closes(closes)
    o = base(engine="color_pullback", tangle_atr=0.0, sl_atr=50.0, rr=50.0)
    tf_bars, a, plan = build_plan(bars, o)
    first_flip = next(i for i in range(60, len(closes)) if plan.ex_long[i])
    forced = Plan(sig=[1 if i == 60 else 0 for i in range(len(bars))], ex_long=plan.ex_long, ex_short=plan.ex_short)
    res = simulate(tf_bars, a, forced, o)
    assert len(res) == 1 and res[0].reason == "signal_exit"
    assert res[0].exit_ts == tf_bars[first_flip + 1].ts  # filled at the next bar's open


def test_vwap_cross_short_once_and_exit_on_close_above_both():
    closes = [100.0] * 30 + [99.0] * 30 + [110.0] * 5
    bars = bars_from_closes(closes)
    o = base(engine="vwap_cross", sl_atr=100.0, rr=100.0)
    tf_bars, a, plan = build_plan(bars, o)
    shorts = [i for i, s in enumerate(plan.sig) if s == -1]
    assert shorts == [30]  # first close below VWAP and EMA only, not repeated
    assert any(plan.ex_short[i] for i in range(60, len(closes)))
    res = run_screen_engine(bars, o)
    assert len(res.trades) == 1 and res.trades[0].side == "short"
    assert res.trades[0].reason == "signal_exit"


def test_structure_breakout_fires_only_after_pivot_is_confirmed():
    closes = [100, 100.5, 101, 103, 101.5, 101, 100.5, 104]
    bars = bars_from_closes(closes)
    o = base(engine="structure_bo", pivot_k=3, bo_entry="break", atr_period=2)
    plan = build_plan(bars, o)[2]
    # pivot high at index 3 is only known after bar 6 closes; the breakout is bar 7
    assert all(plan.sig[i] == 0 for i in range(0, 7))
    assert plan.sig[7] == 1


def test_breakeven_moves_stop_and_prevents_loss():
    tf = bars_from_closes([100, 100, 100, 100], wick=0.0, opens=[100, 100, 100, 100])
    tf[1] = Bar(tf[1].ts, 100.0, 101.1, 100.0, 101.0)  # +1.1 (> 1R) then stop would be at 99
    tf[2] = Bar(tf[2].ts, 100.5, 100.6, 99.5, 100.0)  # dips to 99.5: stopped at 100 with BE, not at 99
    plan = Plan(sig=[1, 0, 0, 0], ex_long=[False] * 4, ex_short=[False] * 4)
    a = [1.0] * 4
    with_be = simulate(tf, a, plan, base(sl_atr=1.0, rr=2.0, be_r=1.0))
    no_be = simulate(tf, a, plan, base(sl_atr=1.0, rr=2.0, be_r=None))
    assert len(with_be) == 1 and with_be[0].reason == "breakeven" and abs(with_be[0].pnl) < 1e-9
    assert no_be == []  # without BE the trade is still open at the end of the test data


def test_rollover_entries_are_blocked():
    tf = [Bar(ROLLOVER + 60 * i, 100, 100.2, 99.8, 100) for i in range(5)]
    tf[2] = Bar(tf[2].ts, 100, 101.0, 99.9, 100.9)  # hits the 1R target
    plan = Plan(sig=[1, 0, 0, 0, 0], ex_long=[False] * 5, ex_short=[False] * 5)
    assert simulate(tf, [1.0] * 5, plan, base(block_rollover=True)) == []
    assert len(simulate(tf, [1.0] * 5, plan, base(block_rollover=False, sl_atr=0.5, rr=1.0))) == 1


def test_macro_filter_blocks_until_warm_up_done():
    closes = [100 + 0.5 * i for i in range(80)]
    bars = bars_from_closes(closes)
    es = ema(closes, 20)
    d = 60
    bars[d] = Bar(bars[d].ts, closes[d] - 0.2, closes[d] + 0.2, es[d] - 0.01, closes[d])
    assert build_plan(bars, base(engine="color_pullback", tangle_atr=0.0, macro_ema=0))[2].sig[d] == 1
    assert build_plan(bars, base(engine="color_pullback", tangle_atr=0.0, macro_ema=500))[2].sig[d] == 0


def test_all_engines_run_on_m2_bars():
    closes = [100 + 0.3 * i + (1.5 if i % 7 == 0 else -0.8 if i % 5 == 0 else 0) for i in range(400)]
    bars = bars_from_closes(closes)
    for eng in ("color_pullback", "vwap_cross", "structure_bo"):
        res = run_screen_engine(bars, ScreenOpts(engine=eng, tf="M2", macro_ema=0, spread_model="flat", flat_spread=0.25))
        assert res.timeframe == "M2"
        for t in res.trades:
            assert t.entry > 0 and t.reason in {"stop", "target", "breakeven", "signal_exit"}


def test_high2_enters_only_on_second_pullback():
    closes = [100 + 0.5 * i for i in range(80)]
    bars = bars_from_closes(closes)
    es = ema(closes, 20)
    first, second = 60, 65
    for d in (first, second):
        bars[d] = Bar(bars[d].ts, closes[d] - 0.2, closes[d] + 0.2, es[d] - 0.01, closes[d])
    one = build_plan(bars, base(engine="color_pullback", tangle_atr=0.0, high2=False))[2]
    two = build_plan(bars, base(engine="color_pullback", tangle_atr=0.0, high2=True))[2]
    assert one.sig[first] == 1
    assert two.sig[first] == 0 and two.sig[second] == 1


def test_stop_entry_fills_at_trigger_not_at_open():
    tf = [Bar(START + 60 * i, 100, 100.2, 99.8, 100) for i in range(4)]
    tf[1] = Bar(tf[1].ts, 100.0, 100.9, 99.9, 100.6)  # trades through 100.5
    tf[2] = Bar(tf[2].ts, 100.6, 101.2, 100.5, 101.1)  # target 101.5 not hit; keep open-only check
    plan2 = Plan(sig=[1, 0, 0, 0], ex_long=[False] * 4, ex_short=[False] * 4, trigger=[100.5, None, None, None], tp_override=[101.0, None, None, None])
    t2 = simulate(tf, [1.0] * 4, plan2, base(sl_atr=1.0, rr=1.0))
    assert len(t2) == 1 and t2[0].entry == 100.5 and t2[0].reason == "target" and abs(t2[0].pnl - 0.5) < 1e-9


def test_stop_entry_is_cancelled_if_not_reached():
    tf = [Bar(START + 60 * i, 100, 100.2, 99.8, 100) for i in range(6)]  # never reaches 100.5
    plan = Plan(sig=[1] + [0] * 5, ex_long=[False] * 6, ex_short=[False] * 6, trigger=[100.5] + [None] * 5, tp_override=[None] * 6)
    assert simulate(tf, [1.0] * 6, plan, base(stop_valid_bars=2)) == []


def test_measured_move_target_is_used_only_when_beyond_entry():
    tf = [Bar(START + 60 * i, 100, 100.2, 99.8, 100) for i in range(4)]
    tf[1] = Bar(tf[1].ts, 100.0, 111.0, 99.9, 110.5)  # reaches 110 and 111
    plan = Plan(sig=[1, 0, 0, 0], ex_long=[False] * 4, ex_short=[False] * 4, trigger=[None] * 4, tp_override=[110.0, None, None, None])
    t = simulate(tf, [1.0] * 4, plan, base(sl_atr=1.0, rr=2.0))
    assert len(t) == 1 and t[0].reason == "target" and abs(t[0].exit - 110.0) < 1e-9
    behind = Plan(sig=[1, 0, 0, 0], ex_long=[False] * 4, ex_short=[False] * 4, trigger=[None] * 4, tp_override=[99.0, None, None, None])
    t2 = simulate(tf, [1.0] * 4, behind, base(sl_atr=1.0, rr=2.0))
    assert len(t2) == 1 and abs(t2[0].exit - 102.0) < 1e-9  # falls back to rr=2 (entry 100 + 2 x 1.0)


def test_ioi_trigger_is_inside_bar_high():
    closes = [100 + 0.5 * i for i in range(60)]
    bars = bars_from_closes(closes)
    d = 50  # inside bar; d-1 outside bar; d-2 base bar
    base_b, outside, inside = bars[d - 2], bars[d - 1], bars[d]
    bars[d - 2] = Bar(base_b.ts, base_b.open, 110.0, 105.0, base_b.close)
    bars[d - 1] = Bar(outside.ts, outside.open, 112.0, 104.0, outside.close)
    bars[d] = Bar(inside.ts, inside.open, 111.0, 106.0, inside.close)
    plan = build_plan(bars, base(engine="structure_bo", bo_entry="retest", use_ioi=True, pivot_k=3, atr_period=14, entry_mode="stop"))[2]
    assert plan.sig[d] == 1 and abs(plan.trigger[d] - 111.05) < 1e-9  # stop 0.05 above the inside bar high
    off = build_plan(bars, base(engine="structure_bo", bo_entry="retest", use_ioi=False, pivot_k=3, atr_period=14, entry_mode="next_open"))[2]
    assert off.trigger[d] is None  # the inside-bar stop trigger is only set when use_ioi is on


def test_defaults_are_next_open_entry_and_colour_exit():
    o = ScreenOpts()
    assert o.entry_mode == "next_open" and o.exit_mode == "colour"


def test_structure_colour_exit_closes_at_next_open_when_colour_flips():
    closes = [100 + 0.5 * i for i in range(60)] + [125 - 2.0 * k for k in range(1, 15)]
    bars = bars_from_closes(closes)
    o = base(engine="structure_bo", exit_mode="colour", bo_entry="retest", use_ioi=False, use_db=False, use_wedge=False, atr_period=14)
    plan = build_plan(bars, o)[2]
    assert any(plan.ex_long[i] for i in range(60, len(closes)))  # colour flips down during the fall
    assert not any(plan.ex_long[i] for i in range(0, 60))  # no exit during the uptrend


def _db_closes():
    # low 1 at idx 10 (98.0), low 2 at idx 15 (98.1); the pattern is confirmed at idx 18 (k=3)
    key = {0: 100.0, 10: 98.0, 13: 100.0, 15: 98.1, 18: 99.5, 19: 99.2, 20: 99.9}
    ks = sorted(key)
    out = []
    for i in range(21):
        lo = max(k for k in ks if k <= i)
        hi = min(k for k in ks if k >= i)
        out.append(key[lo] if lo == hi else key[lo] + (key[hi] - key[lo]) * (i - lo) / (hi - lo))
    return out


def test_double_bottom_stop_one_point_above_first_bull_bar_after_second_low():
    closes = _db_closes()
    bars = bars_from_closes(closes)
    kw = dict(engine="structure_bo", bo_entry="retest", use_ioi=False, use_mm=False, use_wedge=False, pivot_k=3, atr_period=14)
    plan = build_plan(bars, base(entry_mode="stop", **kw))[2]
    assert all(plan.sig[i] == 0 for i in range(0, 18))  # nothing before the second low is confirmed
    assert plan.sig[18] == 1 and abs(plan.trigger[18] - (bars[18].high + 1.0)) < 1e-9
    off = build_plan(bars, base(entry_mode="stop", use_db=False, **kw))[2]
    assert off.sig[18] == 0


def _wedge_closes():
    # three pushes down: lows 100 -> 99 -> 98.5 with shrinking legs (5.4, 4.4, 1.4); bull bar at 33 after the 3rd low.
    key = {0: 100.0, 5: 105.0, 10: 100.0, 15: 103.0, 20: 99.0, 25: 99.5, 30: 98.5, 34: 99.5}
    ks = sorted(key)
    out = []
    for i in range(35):
        lo = max(k for k in ks if k <= i)
        hi = min(k for k in ks if k >= i)
        out.append(key[lo] if lo == hi else key[lo] + (key[hi] - key[lo]) * (i - lo) / (hi - lo))
    return out


def test_three_push_wedge_arms_stop_after_third_low():
    bars = bars_from_closes(_wedge_closes())
    kw = dict(engine="structure_bo", bo_entry="retest", use_ioi=False, use_mm=False, use_db=False, pivot_k=3, atr_period=14)
    plan = build_plan(bars, base(entry_mode="stop", use_bch=False, **kw))[2]
    assert plan.sig[33] == 1 and abs(plan.trigger[33] - (bars[33].high + 1.0)) < 1e-9
    off = build_plan(bars, base(entry_mode="stop", use_bch=False, use_wedge=False, **kw))[2]
    assert off.sig[33] == 0
    # with BCH on: the later breakdown (bar 29, level 98.8) fails when bar 33 closes back above it, so the channel is over
    # and the reversal is allowed. (The blocking branch of BCH is not covered by a dedicated unit test yet.)
    with_bch = build_plan(bars, base(entry_mode="stop", use_bch=True, **kw))[2]
    assert with_bch.sig[33] == 1
