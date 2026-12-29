import pathlib

import pytest

from trade_mcp.engines import (
    ENGINES,
    Bar,
    backtest,
    load_m1_csv,
    resample,
    signals,
)

DATA = pathlib.Path(__file__).resolve().parents[1] / "datasets" / "3month.csv"


def _m1(n: int, start: int = 1_700_000_000 // 60 * 60, price=lambda i: 2000.0 + i * 0.1):
    out = []
    for i in range(n):
        p = price(i)
        out.append(Bar(start + i * 60, p, p + 0.3, p - 0.3, p + 0.05))
    return out


def test_resample_m5_aggregates_ohlc():
    m1 = [
        Bar(0, 10, 12, 9, 11),
        Bar(60, 11, 15, 10, 14),
        Bar(120, 14, 14, 8, 9),
        Bar(180, 9, 9.5, 7, 8),
        Bar(240, 8, 8.2, 7.5, 7.8),
        Bar(300, 7.8, 9, 7, 8.5),  # next 5-min bucket
    ]
    m5 = resample(m1, "M5")
    assert len(m5) == 2
    assert m5[0] == Bar(0, 10, 15, 7, 7.8)
    assert m5[1].ts == 300 and m5[1].open == 7.8


def test_resample_rejects_unknown_tf():
    with pytest.raises(ValueError):
        resample(_m1(3), "M7")


def test_signals_are_causal():
    """Changing future bars must never change an earlier signal."""
    base = _m1(400, price=lambda i: 2000 + (i % 37) * 0.4 + i * 0.05)
    changed = base[:300] + [Bar(b.ts, b.open + 50, b.high + 50, b.low + 50, b.close - 80) for b in base[300:]]
    for eng in ENGINES:
        a = signals(base, eng)
        b = signals(changed, eng)
        assert a[:300] == b[:300], eng


def test_fill_at_next_open_and_stop_beats_target_in_same_bar(monkeypatch):
    import trade_mcp.engines as eng

    bars = [
        Bar(0, 100, 100, 100, 100),
        Bar(60, 100, 101, 99, 100),   # signal bar (index 1)
        Bar(120, 102, 103, 101, 102),  # fill here at open 102
        Bar(180, 102, 110, 90, 100),   # both stop (99) and target (~108) touched -> stop first
    ]
    # ATR is constant 1.0 at every bar so sl = 102 - 1.5 = 100.5 ... use explicit atr via patch
    monkeypatch.setattr(eng.ind, "atr", lambda h, lo, c, p: [1.0] * len(c))
    monkeypatch.setattr(eng, "signals", lambda b, e, **k: [0, 1, 0, 0])
    res = eng.backtest(bars, "momentum", "M1", spread=0.0, sl_atr=1.5, rr=2.0)
    assert len(res.trades) == 1
    t = res.trades[0]
    assert t.side == "long"
    assert t.entry == 102.0          # next bar open, not the signal bar close
    assert t.reason == "stop"
    assert t.exit == pytest.approx(102.0 - 1.5)
    assert t.pnl == pytest.approx(-1.5)


def test_real_csv_loads_and_matches_audit():
    if not DATA.exists():
        pytest.skip("datasets/3month.csv not present")
    bars = load_m1_csv(DATA)
    assert len(bars) == 107999
    assert bars[0].ts == 1786964400 and bars[-1].ts == 1796393880
    assert bars[0].open == 4395.63 and bars[0].close == 4395.34
    assert all(bars[i].ts < bars[i + 1].ts for i in range(len(bars) - 1))
    assert all(b.low <= min(b.open, b.close) and b.high >= max(b.open, b.close) for b in bars[:5000])


def test_backtest_runs_all_engines_on_real_data():
    if not DATA.exists():
        pytest.skip("datasets/3month.csv not present")
    bars = load_m1_csv(DATA)[:20000]
    for eng in ENGINES:
        s = backtest(bars, eng, "M5").summary()
        assert s["trades"] >= 0
        assert 0.0 <= s["win_rate"] <= 100.0


def test_default_options_match_plain_backtest():
    from trade_mcp.engines import Options

    bars = _m1(3000, price=lambda i: 2000 + (i % 53) * 0.3 + i * 0.02)
    for eng in ENGINES:
        a = backtest(bars, eng, "M5")
        b = backtest(bars, eng, "M5", opts=Options())
        assert [t.pnl for t in a.trades] == [t.pnl for t in b.trades], eng


def test_stretch_filter_zero_blocks_vwap_signals():
    from trade_mcp.engines import Options

    bars = _m1(4000, price=lambda i: 2000 + (i % 61) * 0.5 + i * 0.03)
    base = backtest(bars, "vwap_ema", "M5")
    none = backtest(bars, "vwap_ema", "M5", opts=Options(max_vwap_stretch_atr=0.0))
    assert len(none.trades) == 0
    assert len(base.trades) >= 0


def test_time_stop_caps_trade_duration():
    from trade_mcp.engines import Options

    if not DATA.exists():
        pytest.skip("datasets/3month.csv not present")
    bars = load_m1_csv(DATA)[:30000]
    res = backtest(bars, "rsi2", "M5", opts=Options(rsi2_exit="time", time_stop_bars=3))
    from trade_mcp.engines import resample

    tf = resample(bars, "M5")
    index = {b.ts: k for k, b in enumerate(tf)}
    assert res.trades
    for t in res.trades:
        # count bars, not seconds: the data has weekend gaps
        assert index[t.exit_ts] - index[t.entry_ts] <= 3


def test_sig_override_drives_trades():
    bars = _m1(2000, price=lambda i: 2000 + (i % 41) * 0.4 + i * 0.05)
    from trade_mcp.engines import resample

    n = len(resample(bars, "M5"))
    assert backtest(bars, "momentum", "M5", sig_override=[0] * n).trades == []
    sig = [0] * n
    sig[30] = 1  # ATR(14) is undefined before bar 14
    res = backtest(bars, "momentum", "M5", sig_override=sig)
    assert len(res.trades) == 1 and res.trades[0].side == "long"


def test_mtf_visibility_never_uses_incomplete_htf_bar():
    from trade_mcp.engines import htf_visible_index, resample

    # two hours of M1 bars starting at a 15-minute boundary
    base = 1_700_000_100 // 900 * 900
    m1 = _m1(180, start=base)
    m5 = resample(m1, "M5")
    m15 = resample(m1, "M15")
    idx = htf_visible_index(m5, "M15", m15)
    for b, k in zip(m5, idx, strict=True):
        if k >= 0:
            assert m15[k].ts + 900 <= b.ts
    # M5 bar at 12:05 must see the 11:45 M15 bar, not the 12:00 one (still open)
    t1205 = base + 300
    assert t1205 % 900 == 300
    one_bar = [Bar(t1205, 1, 1, 1, 1)]
    htf = [Bar(base - 900, 1, 1, 1, 1), Bar(base, 1, 1, 1, 1)]  # 11:45 closed at 12:00; 12:00 still open
    k = htf_visible_index(one_bar, "M15", htf)[0]
    assert k == 0 and htf[k].ts == base - 900


def test_rollover_block_skips_signals_in_window():
    from trade_mcp.engines import in_rollover

    assert in_rollover(1_700_000_000 // 86400 * 86400 + 21 * 3600 + 10 * 60)
    assert not in_rollover(1_700_000_000 // 86400 * 86400 + 12 * 3600)


def test_vwap_anchor_changes_session_reset():
    from trade_mcp.engines import _daily_vwap

    day0 = 1_700_006_400 // 86400 * 86400  # 00:00 UTC
    # price varies by hour so VWAP depends on where the session starts
    bars = [Bar(day0 + k * 300, 0, 0, 0, 10 + (k // 12) * 1.0) for k in range(0, 24 * 12 * 2)]
    v0 = _daily_vwap(bars, 0)
    v22 = _daily_vwap(bars, 22)
    i_2300 = 23 * 12  # 23:00 UTC, inside the 22:00 session but after the 00:00 reset
    assert v0[i_2300] != v22[i_2300]
    b22 = bars[22 * 12]
    assert v22[22 * 12] == pytest.approx((b22.high + b22.low + b22.close) / 3.0)  # fresh session


def _flat_bars(n: int, price: float = 100.0):
    from trade_mcp.engines import Bar

    return [Bar(ts=1_800_000_000 + 60 * i, open=price, high=price + 0.5, low=price - 0.5, close=price) for i in range(n)]


def test_breakeven_locks_risk_free_exit(monkeypatch):
    """Long at 100 (ATR 1, sl 1.5 -> stop 98.5, target 103). Bar 31 reaches 101.6 (+1.07R), bar 32 dips to 98.4.

    With breakeven_r=1.0 the stop moves to entry+spread=100.25 after bar 31, so bar 32 exits at 100.25:
    gross 0.25, pnl 0.00 after the 0.25 spread. Without breakeven the same bar stops at 98.5 (pnl -1.75).
    """
    from trade_mcp.engines import Options, backtest

    bars = _flat_bars(40)
    bars[31] = bars[31].__class__(ts=bars[31].ts, open=100.0, high=101.6, low=100.0, close=101.0)
    bars[32] = bars[32].__class__(ts=bars[32].ts, open=101.0, high=101.0, low=98.4, close=98.6)
    n = len(bars)
    sig = [0] * n
    sig[29] = 1  # signal at bar 29, entry at bar 30 open
    r_plain = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                       opts=Options(spread_model="flat"))
    r_be = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                    opts=Options(spread_model="flat", breakeven_r=1.0))
    assert len(r_plain.trades) == 1 and len(r_be.trades) == 1
    t_plain, t_be = r_plain.trades[0], r_be.trades[0]
    assert t_plain.reason == "stop" and abs(t_plain.pnl - (-1.75)) < 1e-6
    assert t_be.reason == "stop_managed" and abs(t_be.pnl - 0.0) < 1e-6
    assert t_be.sl == 98.5  # diagnostics keep the initial stop


def test_breakeven_never_fires_on_same_bar_as_trigger():
    """The bar that reaches +1R must not also move the stop for that bar (no intrabar lookahead)."""
    from trade_mcp.engines import Options, backtest

    bars = _flat_bars(40)
    # bar 30 (entry bar) spikes to +1.6 and then falls to 98.4 in the same bar: stop 98.5 is hit on this bar
    bars[30] = bars[30].__class__(ts=bars[30].ts, open=100.0, high=101.6, low=98.4, close=99.0)
    n = len(bars)
    sig = [0] * n
    sig[29] = 1
    r = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                 opts=Options(spread_model="flat", breakeven_r=1.0))
    assert r.trades[0].reason == "stop"
    assert abs(r.trades[0].pnl - (-1.75)) < 1e-6


def test_body_filter_uses_measured_spread_not_zero():
    """Under spread_model='measured' the body filter must use the bar's spread, not the (ignored) flat arg."""
    from trade_mcp.engines import Options, backtest

    bars = _flat_bars(40)
    bars[29] = bars[29].__class__(ts=bars[29].ts, open=100.0, high=100.2, low=99.9, close=100.1)  # body 0.1
    sig = [0] * len(bars)
    sig[29] = 1
    r_zero = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.0, sig_override=sig,
                      opts=Options(spread_model="measured", min_body_spread=1.5))
    assert len(r_zero.trades) == 0  # body 0.1 < 1.5 * ~0.6 measured spread: blocked


def test_trailing_stop_follows_best_price_and_never_loosens():
    """Long at 100, ATR 1, sl 1.5 (stop 98.5), target 103. Trail 1 ATR after +1R.

    bar 30: high 101.6 -> trail stop 100.6 applies from bar 31.
    bar 31: high 102.9 -> trail stop 101.9 applies from bar 32 (still below target 103).
    bar 32: low 101.8 <= 101.9 -> exit at 101.9, gross 1.9, pnl 1.65 after 0.25 spread.
    """
    from trade_mcp.engines import Bar, Options, backtest

    bars = _flat_bars(40)
    bars[30] = Bar(ts=bars[30].ts, open=100.0, high=101.6, low=100.0, close=101.0)
    bars[31] = Bar(ts=bars[31].ts, open=101.0, high=102.9, low=102.5, close=102.7)
    bars[32] = Bar(ts=bars[32].ts, open=102.7, high=102.0, low=101.8, close=101.9)
    sig = [0] * len(bars)
    sig[29] = 1
    r = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                 opts=Options(spread_model="flat", trail_atr=1.0, trail_start_r=1.0))
    t = r.trades[0]
    assert t.reason == "stop_managed"
    assert abs(t.exit - 101.9) < 1e-6
    assert abs(t.pnl - 1.65) < 1e-6
    assert t.sl == 98.5  # initial stop is preserved for diagnostics


def test_be_cooldown_blocks_same_direction_after_breakeven_exit(monkeypatch):
    """Trade 1 (sig 29) hits breakeven at bar 32. Trade 2 (sig 33) stops out at bar 34 (-1.75).
    Trade 3 (sig 45) is after the cooldown window. Cooldown of 6 bars must block sig 33 only.
    """
    from trade_mcp.engines import Bar, Options, backtest

    bars = _flat_bars(60)
    bars[31] = Bar(ts=bars[31].ts, open=100.0, high=101.6, low=100.0, close=101.0)
    bars[32] = Bar(ts=bars[32].ts, open=101.0, high=101.0, low=98.4, close=98.6)
    bars[34] = Bar(ts=bars[34].ts, open=100.0, high=100.5, low=98.0, close=98.2)
    sig = [0] * len(bars)
    sig[29] = 1
    sig[33] = 1
    sig[45] = 1
    base = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                    opts=Options(spread_model="flat", breakeven_r=1.0))
    cooled = backtest(bars, "momentum", "M1", sl_atr=1.5, rr=2.0, spread=0.25, sig_override=sig,
                      opts=Options(spread_model="flat", breakeven_r=1.0, be_cooldown_bars=6))
    assert len(base.trades) == 3
    assert len(cooled.trades) == 2
    assert cooled.trades[1].entry_ts == bars[46].ts
    assert cooled.trades[0].reason == "stop_managed"
