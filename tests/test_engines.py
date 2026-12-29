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
