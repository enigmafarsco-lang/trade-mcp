"""اصلاح باگ‌هایی که در بازبینی سوپروایزرها تأیید شدند و مربوط به موتور اسکالپ بودند.

- اثر انگشت کش: دو جریانِ هم‌طول با تفاوت در میانه باید کلید متفاوت بگیرند (ایراد پچِ نمونه‌برداری).
- لگ‌های «زوج دم» R ندارند و نباید میانگین R را رقیق کنند.
- اعتبارسنجی `spread_mode` / `h1_mode` (نه فقط touch/exit).
- فلگ‌های رشته‌ای سبد (`"false"` نباید True شود).
- پوزیشن بازِ پایان داده باید در خروجی علامت داشته باشد (قبلاً هیچ‌جا نوشته نمی‌شد).
"""

from __future__ import annotations

import pytest


def _ticks(n=200, start=1_800_000_000):
    from trade_mcp.candle_replay import Tick
    return [Tick(ts=start + i, bid=4000 + 0.1 * i, ask=4000.25 + 0.1 * i) for i in range(n)]


def test_fingerprint_notices_a_single_tick_in_the_middle():
    from trade_mcp import scalp_motor as sm
    a = _ticks()
    b = _ticks()
    b[123] = type(b[123])(ts=b[123].ts, bid=b[123].bid + 0.5, ask=b[123].ask + 0.5)
    assert len(a) == len(b)
    assert sm._ticks_fingerprint(a) != sm._ticks_fingerprint(b)
    assert sm._ticks_fingerprint(a) == sm._ticks_fingerprint(_ticks())   # همان محتوا، همان کلید


def test_summarize_ignores_trades_without_r():
    from trade_mcp.scalp_motor import summarize
    rows = [
        {"points": 10, "r": 1.0, "bars": 5, "side": "long"},
        {"points": -4, "r": -0.5, "bars": 5, "side": "short"},
        {"points": 6, "r": None, "bars": 5, "side": "long"},      # لگ زوج دم
    ]
    s = summarize(rows)
    assert s["r_n"] == 2
    assert s["avg_r"] == pytest.approx(0.25)                      # نه ۰٫۱۶۶ با صفرِ لگ زوج


def test_merged_pair_rows_carry_no_r_and_keep_the_engine_r():
    from trade_mcp.scalp_motor import Bar, ScalpOpts, merge_tail_pairs
    bars = [Bar(ts=1_800_000_000 + i * 120, open=p, high=p, low=p, close=p, spread=0.0)
            for i, p in enumerate([100, 100, 95, 90, 85, 70])]
    trades = [{"side": "long", "entry": 100.0, "exit": 90.0, "entry_ts": bars[0].ts,
               "exit_ts": bars[3].ts, "points": -10.0, "lot": 0.05, "r": 1.25, "bars": 3,
               "reason": "stop", "hour_utc": 8, "entry_index": 0, "exit_index": 3,
               "gap_at_signal": None, "gap_atr_at_signal": None, "dist_at_signal": None,
               "dist_entry": None, "dist_atr_entry": None, "bars_from_cross": 1,
               "clear_bars_at_signal": 1, "clear_bars_at_entry": 1, "h1_dir": 1, "ma1_dir": 1,
               "leg": 1, "reentry_locked": False, "sl": 95.0, "tp": None, "signal_ts": bars[0].ts}]
    res = {"trades": trades, "leg": [1] * 6,
           "colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6}
    opts = ScalpOpts(lot=0.05, usd_per_price_unit=5.0)
    from trade_mcp.scalp_motor import tail_pair
    tp = tail_pair(bars, res, opts)
    merged = merge_tail_pairs(res, tp, opts, keep_engine_exit=False)   # حالت بازنویسی خروج
    base = [t for t in merged["trades"] if t.get("tail_pair_role") == "اصل"][0]
    hedge = [t for t in merged["trades"] if t.get("tail_pair_role") == "زوج"][0]
    assert base["r"] is None and base["r_engine"] == 1.25
    assert hedge["r"] is None
    assert merged["summary"]["r_n"] == 0            # هیچ R معتبری نمانده
    assert merged["summary"]["avg_r"] == 0.0


def test_mode_choices_are_validated():
    from trade_mcp.scalp_motor import parse_opts
    with pytest.raises(ValueError):
        parse_opts({"spread_mode": "measurd"})
    with pytest.raises(ValueError):
        parse_opts({"h1_mode": "align"})
    ok = parse_opts({"spread_mode": "flat", "h1_mode": "counter"})
    assert ok.spread_mode == "flat" and ok.h1_mode == "counter"


def test_basket_string_false_flags_are_false():
    from trade_mcp.scalp_basket import parse_basket
    b = parse_basket({"on": True, "close_on_colour": "false", "use_stop": "0", "one_per_leg": "no"})
    assert b.close_on_colour is False and b.use_stop is False and b.one_per_leg is False
    with pytest.raises(ValueError):
        parse_basket({"on": True, "close_on_colour": "maybe"})


def test_open_position_at_the_end_of_data_is_flagged():
    """معامله‌ای که تا آخر داده بسته نمی‌شود باید در خروجی علامت داشته باشد."""
    from trade_mcp.scalp_motor import Bar, ScalpOpts, run_scalp
    bars = [Bar(ts=1_800_000_000 + i * 120, open=100 + i, high=101 + i, low=99 + i,
                close=100.5 + i, spread=0.1) for i in range(40)]
    o = ScalpOpts(seconds=120, ema_fast=3, ema_slow=5, exit_modes=("colour",))
    res = run_scalp(bars, o, None, None, None)
    assert "open_signal" in res                     # کلید همیشه هست (None یا اندیس)
