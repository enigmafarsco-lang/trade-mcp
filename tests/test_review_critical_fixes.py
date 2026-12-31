"""اصلاح سه یافتهٔ بازبینی که روی کد فعلی تأیید شد (R46).

۱) B-1 — «زوج دم» روی معامله‌ای باز می‌شد که تا آن تقاطع **بسته** شده بود؛ یعنی خروج واقعیِ
   یک معاملهٔ تمام‌شده بازنویسی می‌شد. حالا فقط معاملهٔ هنوز-باز لگ «اصل» می‌شود.
۲) feat_key تیک‌فیچر، `seconds` را در کلید نداشت ⇒ با عوض‌کردن تایم‌فریم، فیچر کهنه برمی‌گشت.
۳) `bool("false") == True` — فلگ‌های API با رشتهٔ «false» روشن می‌شدند.
"""

from __future__ import annotations

import pytest


def _bars(prices):
    from trade_mcp.scalp_motor import Bar
    return [Bar(ts=1_800_000_000 + i * 120, open=p, high=p, low=p, close=p, spread=0.0)
            for i, p in enumerate(prices)]


def test_hedge_is_not_opened_against_an_already_closed_trade():
    """B-1: معاملهٔ موتور در کندل ۳ بسته شده؛ تقاطع کندل ۲ برای آن دیر است؟ نه — اینجا معامله
    بعد از تقاطع بسته می‌شود (باز است) ⇒ زوج مجاز است."""
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    prices = [100, 100, 95, 90, 85, 70]
    bars = _bars(prices)
    res = {"colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6,
           "trades": [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
                       "exit_ts": bars[3].ts, "lot": 0.05}]}
    assert tail_pair(bars, res, ScalpOpts())["summary"]["pairs"] == 1


def test_no_pair_when_the_last_trade_closed_before_the_cross():
    """B-1 (اصل باگ): معامله در کندل ۱ بسته شده و تقاطع کندل ۲ است ⇒ هیچ زوجی نباید باز شود."""
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    prices = [100, 100, 95, 90, 85, 70]
    bars = _bars(prices)
    res = {"colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6,
           "trades": [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
                       "exit_ts": bars[1].ts, "lot": 0.05}]}       # خروج ۱ < تقاطع ۲
    out = tail_pair(bars, res, ScalpOpts())
    assert out["summary"]["pairs"] == 0 and out["pairs"] == []
    assert out["summary"]["usd"] == 0


def test_trade_without_exit_ts_is_not_paired():
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    bars = _bars([100, 100, 95, 90, 85, 70])
    res = {"colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6,
           "trades": [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts, "exit_ts": None, "lot": 0.05}]}
    assert tail_pair(bars, res, ScalpOpts())["summary"]["pairs"] == 0


def _ticks(n=4000):
    from trade_mcp.candle_replay import Tick
    out = []
    p = 4000.0
    for i in range(n):
        p += 0.35 * ((-1) ** (i // 37)) + 0.02 * (i % 7)
        out.append(Tick(ts=1_800_000_000 + i, bid=p, ask=p + 0.25))
    return out


def _payload(**kw):
    base = {"exit_modes": ["tick_ma1_turn", "stop", "target"],
            "ema_fast": 10, "ema_slow": 20, "touch_mode": "fast",
            "tick_ma1_n": 20, "tick_g1_n": 4, "tick_g1_avg_n": 50,
            "tick_ma2_n": 50, "tick_g2_n": 4, "tick_g2_avg_n": 50,
            "tick_exits": False, "basket": {"on": False}}
    base.update(kw)
    return base


def test_tick_feature_cache_respects_the_candle_timeframe():
    """با کشِ گرم، تغییر seconds نباید نتیجهٔ کهنه بدهد (feat_key باید seconds داشته باشد)."""
    from trade_mcp import scalp_motor as sm
    ticks = _ticks()
    cache: dict = {}
    a = sm.run_payload(ticks, _payload(seconds=120), cache)
    warm = sm.run_payload(ticks, _payload(seconds=60), cache)      # همان کش
    cold = sm.run_payload(ticks, _payload(seconds=60), {})          # کش تازه
    assert warm["summary"]["trades"] == cold["summary"]["trades"]
    assert warm["summary"]["net_points"] == pytest.approx(cold["summary"]["net_points"], abs=1e-9)
    assert a["summary"]["trades"] >= 0
    kinds = [k[0] for k in cache]
    assert kinds.count("tickfeat") == 2      # دو seconds ⇒ دو کلید (قبلاً یکی بود)


def test_cache_keys_carry_a_tick_fingerprint_not_only_id():
    from trade_mcp import scalp_motor as sm
    from trade_mcp.candle_replay import Tick
    ticks = [Tick(ts=1_800_000_000 + i, bid=4000 + i * 0.1, ask=4000.25 + i * 0.1) for i in range(10)]
    fp = sm._ticks_fingerprint(ticks)
    assert fp[0] == 10 and fp[1] == 1_800_000_000.0 and fp[2] == 1_800_000_009.0
    assert sm._ticks_fingerprint([])[0] == 0
    cache: dict = {}
    sm.run_payload(_ticks(), _payload(seconds=120), cache)
    assert all(len(k) >= 3 and k[0] in ("bars", "tickfeat", "run") for k in cache)


def test_string_false_flags_are_false():
    from trade_mcp.scalp_motor import parse_opts
    off = parse_opts({"tick_exits": "false", "ma1_filter": "false", "one_per_leg": "0",
                      "h1_filter": "no", "reentry_lock": "off"})
    assert off.tick_exits is False and off.ma1_filter is False
    assert off.one_per_leg is False and off.h1_filter is False and off.reentry_lock is False
    on = parse_opts({"tick_exits": "true", "ma1_filter": 1})
    assert on.tick_exits is True and on.ma1_filter is True
    with pytest.raises(ValueError):
        parse_opts({"tick_exits": "maybe"})
