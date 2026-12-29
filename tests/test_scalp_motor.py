from __future__ import annotations

import json
import random

from trade_mcp import scalp_motor as sm
from trade_mcp.candle_replay import Tick


def _bars(closes, *, spread=0.0, start=1_800_000_000, step=120, wick=0.3):
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        hi = max(o, c) + wick
        lo = min(o, c) - wick
        out.append(sm.Bar(start + i * step, o, hi, lo, c, spread))
        prev = c
    return out


def test_build_bars_drops_last_partial_bucket():
    ticks = [Tick(ts=1000.0 + k * 10, bid=100 + k, ask=100.5 + k) for k in range(30)]
    bars = sm.build_bars(ticks, 120)
    # 300 s of ticks fall into buckets 960/1080/1200; the last one is partial and dropped
    assert [b.ts for b in bars] == [960, 1080]
    # bucket 960 holds ticks with ts < 1080 (k = 0..7): bid 100 → 107
    assert bars[0].open == 100 and bars[0].close == 107 and bars[0].high == 107
    assert abs(bars[0].spread - 0.5) < 1e-9


def test_ema_and_gradient_basics():
    assert sm.ema([1.0, 2.0, 3.0], 5) == [None, None, None]
    g = sm.gradient([1.0, 2.0, 4.0, 7.0], 2)
    assert g == [None, None, 3.0, 5.0]
    avg = sm.rolling([None, 1.0, 2.0, 3.0], 2, "avg")
    assert avg == [None, None, 1.5, 2.5]
    assert sm.rolling([1.0, 2.0, 3.0], 2, "sum") == [None, 3.0, 5.0]


def test_signal_side_follows_colour_rule():
    # noisy uptrend: pullbacks touch the slow EMA and some close back above both lines
    rnd = random.Random(11)
    closes = [100.0]
    for _ in range(400):
        closes.append(closes[-1] + rnd.uniform(-0.6, 0.75))
    bars = _bars(closes, wick=0.3)
    res = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, tangle_atr=0.0, block_rollover=False))
    longs = [i for i, s in enumerate(res["signals"]) if s > 0]
    shorts = [i for i, s in enumerate(res["signals"]) if s < 0]
    assert longs and shorts, "a noisy random walk should produce signals on both sides"
    for i in longs:  # رنگ‌بندی: خرید فقط وقتی EMA10 بالای EMA20
        assert res["colour"][i] == 1
    for i in shorts:  # فروش فقط وقتی EMA10 زیر EMA20
        assert res["colour"][i] == -1


def test_no_trade_when_lines_are_tangled():
    rnd = random.Random(1)
    closes = [100 + rnd.uniform(-0.05, 0.05) for _ in range(200)]  # flat chop → EMAs interwoven
    bars = _bars(closes, wick=0.05)
    res = sm.run_scalp(bars, sm.ScalpOpts(seconds=120, tangle_atr=0.5, tangle_lookback=10, block_rollover=False))
    assert res["trades"] == []


def test_signals_use_closed_bars_only():
    rnd = random.Random(7)
    closes = [100.0]
    for _ in range(300):
        closes.append(closes[-1] + rnd.uniform(-0.4, 0.45))
    bars = _bars(closes, spread=0.3)
    o = sm.ScalpOpts(seconds=120, block_rollover=False)
    full = sm.run_scalp(bars, o)
    cut = 180
    part = sm.run_scalp(bars[:cut], o)
    assert part["signals"][:cut - 1] == full["signals"][:cut - 1]


def test_stop_wins_when_both_levels_touch_in_one_bar():
    # long entered at bar 1 open=100 (spread 0), ATR≈1 → sl≈99, tp≈102; bar 2 spans both
    bars = [
        sm.Bar(0, 100, 100.5, 99.5, 100, 0.0),
        sm.Bar(120, 100, 100.6, 99.8, 100.2, 0.0),
        sm.Bar(240, 100, 103, 98, 100, 0.0),
    ]
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=2.0, block_rollover=False, exit_mode="none")
    trades = sm._simulate(bars, 1.0, 1, 1, o, [False] * 3, [False] * 3)
    assert trades["reason"] == "stop"
    assert trades["points"] == -1.0 and trades["r"] == -1.0


def test_short_entry_and_exit_use_ask_on_close():
    # entry 100 (bid). risk 1 → stop 101 (ask), target 99 (ask) → bid-space: stop 100.6, target 98.6
    bars = [sm.Bar(i * 120, 100, 100.4, 99.6, 100, 0.4) for i in range(5)]
    bars[2] = sm.Bar(240, 100, 100.2, 98.5, 98.6, 0.4)  # low 98.5 reaches the target; high 100.2 does not hit the stop
    o = sm.ScalpOpts(seconds=120, sl_atr=1.0, rr=1.0, block_rollover=False, spread_mode="measured")
    t = sm._simulate(bars, 1.0, -1, 1, o, [False] * 5, [False] * 5)
    assert t is not None and t["side"] == "short"
    assert t["entry"] == 100.0  # sold at bid
    assert t["reason"] == "target" and t["exit_index"] == 2
    assert t["exit"] == 99.0  # closed at ask = bid 98.6 + spread 0.4
    assert t["points"] == 1.0 and t["r"] == 1.0


def test_rollover_entries_are_blocked():
    # 21:30 UTC bar must not be an entry
    day = 1_800_000_000 - (1_800_000_000 % 86400)
    ts0 = day + 21 * 3600 + 1800
    assert sm._in_rollover(ts0)
    assert not sm._in_rollover(day + 12 * 3600)


def test_run_payload_window_cache_and_json():
    rnd = random.Random(3)
    ticks = []
    t = 1_800_000_000.0
    mid = 3000.0
    for _ in range(40_000):
        mid += rnd.uniform(-0.15, 0.16)
        t += rnd.uniform(0.2, 1.5)
        ticks.append(Tick(ts=t, bid=mid, ask=mid + 0.25))
    cache: dict = {}
    r = sm.run_payload(ticks, {"count": 200}, cache)
    json.dumps(r)  # must be valid JSON (no inf/NaN)
    assert r["ok"] and r["engine"] == "scalp_ema_colour"
    assert r["window"]["count"] == 200 and r["window"]["end"] == r["window"]["total"]
    assert len(r["bars"]) == len(r["ema_fast"]) == len(r["avg_slow"]) == 200
    assert len(r["trades"]) == r["summary"]["trades"]
    n_cached = len(cache)
    r2 = sm.run_payload(ticks, {"count": 200, "start": 0}, cache)
    assert r2["window"]["start"] == 0 and len(cache) == n_cached  # same engine run reused
    r3 = sm.run_payload(ticks, {"count": 200, "rr": 3.0}, cache)  # different settings → new run
    assert r3["settings"]["rr"] == 3.0


def test_bad_settings_are_rejected():
    for bad in ({"seconds": 1}, {"exit_mode": "x"}, {"touch_mode": "mid"}, {"rr": "abc"}):
        try:
            sm.run_payload([Tick(1.0, 1.0, 1.1)], bad, {})
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def test_scalp_payload_carries_full_chart_for_candle_panel():
    rnd = random.Random(5)
    ticks = []
    t = 1_800_000_000.0
    mid = 3000.0
    for _ in range(12_000):
        mid += rnd.uniform(-0.15, 0.16)
        t += rnd.uniform(0.2, 1.5)
        ticks.append(Tick(ts=t, bid=mid, ask=mid + 0.25))
    r = sm.run_payload(ticks, {"count": 100}, {})
    c = r["chart"]
    json.dumps(c)
    assert len(c["bars"]) == r["data"]["bars"] == len(c["ema_fast"]) == len(c["ema_slow"])
    assert len(c["trades"]) == r["summary"]["trades"]
    for tr in c["trades"]:
        assert tr["side"] in ("buy", "sell") and tr["candle_ts"] == tr["entry_ts"]
    html = open(__file__.replace("tests/test_scalp_motor.py", "src/trade_mcp/web/candle_replay.html"), encoding="utf-8").read()
    assert "paneScalp" in html and 'id="chartSec"' in html and "scalpOverlay" in html
