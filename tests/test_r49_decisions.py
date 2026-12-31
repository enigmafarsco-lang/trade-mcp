"""سه تصمیم کارفرما در R49.

۱) نگاه به آینده باید حذف شود: هیچ فیلتری از low/high کندلِ ورود استفاده نکند.
۲) فرار جمعه در برابر حد ضرر: هر ترتیبی که بیشتر می‌دهد — اندازه‌گیری روی دادهٔ واقعی یکسان بود،
   پس ترتیب صادقانه (حد ضرر اول) پیش‌فرض شد.
۳) زوج دم: خروج واقعی موتور حفظ شود (روی دادهٔ ۰۶+۰۷ بیشتر می‌دهد و حسابداری صادق است).
"""

from __future__ import annotations

from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src/trade_mcp/scalp_motor.py"
HTML = (Path(__file__).resolve().parents[1] / "src/trade_mcp/web/candle_replay.html").read_text(encoding="utf-8")


def test_no_entry_filter_reads_the_entry_candle_high_low() -> None:
    code = SRC.read_text(encoding="utf-8")
    assert "nb.low <= ns" not in code and "nb.high >= ns" not in code
    assert "entry_cut = False" in code
    assert "entry_cut_removed" in code


def test_friday_flatten_defaults_to_after_stop() -> None:
    from trade_mcp.scalp_motor import ScalpOpts, parse_opts
    assert ScalpOpts().fri_flat_after_stop is True
    assert parse_opts({}).fri_flat_after_stop is True
    assert parse_opts({"fri_flat_after_stop": "false"}).fri_flat_after_stop is False


def test_friday_flatten_still_closes_when_no_stop_is_hit() -> None:
    """با روشن‌بودن پنجرهٔ جمعه، حتی اگر استاپ لمس نشود، معامله در آن پنجره بسته می‌شود."""
    from trade_mcp.scalp_motor import Bar, ScalpOpts, _simulate
    # پنجشنبه ۲۳:۵۹ UTC شروع، کندل بعدی جمعه ۲۰:۰۱ در پنجرهٔ flatten (ساعت ۲۰)
    import datetime as dt
    t0 = int(dt.datetime(2026, 6, 4, 23, 58, tzinfo=dt.timezone.utc).timestamp())
    prices = [100, 100, 100, 100, 100, 100, 100, 100]
    bars = [Bar(ts=t0 + i * 120, open=p, high=p + 0.1, low=p - 0.1, close=p, spread=0.1)
            for i, p in enumerate(prices)]
    # جمعه ساعت ۲۰:۰۱ = ts
    fri_ts = int(dt.datetime(2026, 6, 5, 20, 1, tzinfo=dt.timezone.utc).timestamp())
    bars.append(Bar(ts=fri_ts, open=100, high=100.2, low=99.8, close=100, spread=0.1))
    o = ScalpOpts(seconds=120, exit_modes=("colour",), fri_flat_hour=20)
    n = len(bars)
    ex = [False] * n
    t = _simulate(bars, 5.0, 1, 1, o, ex, ex, None, None, use_stop=True, use_target=False)
    assert t is not None and t["reason"] == "fri_flat"


def _trade(i: int, entry_ts: int, exit_ts: int, points: float, r: float) -> dict:
    return {"side": "long", "entry": 100.0, "exit": 90.0, "entry_ts": entry_ts, "exit_ts": exit_ts,
            "points": points, "lot": 0.02, "r": r, "bars": 3, "reason": "stop", "hour_utc": 8,
            "entry_index": 0, "exit_index": 3, "gap_at_signal": None, "gap_atr_at_signal": None,
            "dist_at_signal": None, "dist_entry": None, "dist_atr_entry": None, "bars_from_cross": 1,
            "clear_bars_at_signal": 1, "clear_bars_at_entry": 1, "h1_dir": 1, "ma1_dir": 1,
            "leg": 1, "reentry_locked": False, "sl": 95.0, "tp": None, "signal_ts": entry_ts}


def test_keep_engine_exit_leaves_the_first_leg_untouched():
    from trade_mcp.scalp_motor import Bar, ScalpOpts, merge_tail_pairs, tail_pair
    prices = [100, 100, 95, 90, 85, 70]
    bars = [Bar(ts=1_800_000_000 + i * 120, open=p, high=p, low=p, close=p, spread=0.0)
            for i, p in enumerate(prices)]
    trades = [_trade(0, bars[0].ts, bars[3].ts, -10.0, 1.25)]
    res = {"trades": trades, "leg": [1] * 6, "colour": [1, 1, -1, -1, 1, -1],
           "ema_fast": [None] * 6, "ema_slow": [None] * 6}
    opts = ScalpOpts(lot=0.02, usd_per_price_unit=2.0)
    tp = tail_pair(bars, res, opts)
    kept = merge_tail_pairs(res, tp, opts, keep_engine_exit=True)
    rew = merge_tail_pairs(res, tp, opts, keep_engine_exit=False)

    base_kept = [t for t in kept["trades"] if t.get("tail_pair_role") == "اصل"][0]
    assert base_kept["exit_ts"] == bars[3].ts        # خروج واقعی موتور دست‌نخورده
    assert base_kept.get("reason") == "stop"
    assert base_kept["r"] == 1.25 and base_kept["points"] == -10.0

    base_rew = [t for t in rew["trades"] if t.get("tail_pair_role") == "اصل"][0]
    assert base_rew["exit_ts"] != bars[3].ts        # حالت قبلی: خروج بازنویسی می‌شد
    assert base_rew["reason"] == "tail_pair"

    hedge = [t for t in kept["trades"] if t.get("tail_pair_role") == "زوج"][0]
    assert hedge["lot"] == pytest.approx(0.035)      # ۰٫۰۲ + ۰٫۰۱۵
    # جمع «حفظ خروج» = موتور واقعی + فقط لگ دوم
    assert kept["summary"]["net_points"] == pytest.approx(-10.0 + hedge["points"])


def test_payload_default_keeps_engine_exit():
    import inspect
    from trade_mcp import scalp_motor as sm
    src = inspect.getsource(sm.run_payload)
    assert 'keep_engine_exit", True' in src


def test_ui_exposes_the_keep_exit_switch_and_does_not_claim_entry_candle_filter():
    assert 'id="scTailKeepExit" type="checkbox" checked' in HTML
    assert "keep_engine_exit:(sVal('scTailKeepExit')" in HTML
    assert "put('scTailKeepExit',sc.tail_pair&&sc.tail_pair.keep_engine_exit)" in HTML
    assert "نگاه به آینده داشت حذف شد" in HTML
