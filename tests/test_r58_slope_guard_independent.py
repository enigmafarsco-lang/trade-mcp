# -*- coding: utf-8 -*-
"""R58 — «خروج ۲ · گارد شیب» در سبد مستقل از «نوع اتمام» کار می‌کند.

قبل: `slope_guard` فقط وقتی اثر داشت که `exit_mode == "slope"` بود؛ ولی در پنل
«خروج ۲ فعال» و «گارد شیب ($ در هر کندل)» کنار «خروج ۱» به‌عنوان یک کلید مستقل نشان
داده می‌شد. با نوع اتمام «۸ · برگشت شیب گرادیان متوسط EMA10» تیک‌زدنش هیچ کاری نمی‌کرد.
"""
import os

import pytest

from trade_mcp import scalp_basket as sb
from trade_mcp import scalp_motor as sm

HTML_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "trade_mcp", "web", "candle_replay.html")
with open(HTML_PATH, encoding="utf-8") as fh:
    HTML = fh.read()


def _bars(n=10, price=2000.0):
    return [sm.Bar(ts=1_700_000_000 + 120 * i, open=price, high=price + 1, low=price - 1,
                   close=price, spread=0.0) for i in range(n)]


def _run(n=10, drop=1.0):
    """سیگنال خرید در کندل ۰؛ EF هر کندل `drop` دلار نزول می‌کند (شیب منفی برای خرید)."""
    return {"signals": [1] + [0] * (n - 1), "colour": [1] * n,
            "ema_fast": [2010.0 - drop * i for i in range(n)],
            "ema_slow": [1999.0] * n, "atr": [1.0] * n, "trades": []}


def _basket(**kw):
    base = dict(exit_mode="colour", close_on_colour=False, close_on_avg_drop=False,
                close_on_last_negative=False, slope_src="ema10", slope_bars=1,
                add_every=2, max_legs=3)
    base.update(kw)
    return sb.BasketOpts(**base)


def test_guard_closes_the_basket_even_when_exit_mode_is_not_slope():
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "flat", "flat_spread": 0.0})
    res = sb.run_basket(_bars(), o, _basket(slope_guard=0.5), run=_run())
    bk = res["baskets"][0]
    assert bk["reason"] == "slope_guard", bk["reason"]
    assert bk["exit_index"] <= 3, bk["exit_index"]        # زود بسته می‌شود


def test_guard_off_means_no_slope_exit():
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "flat", "flat_spread": 0.0})
    res = sb.run_basket(_bars(), o, _basket(slope_guard=0.0), run=_run())
    bk = res["baskets"][0]
    assert bk["reason"] != "slope_guard"
    assert bk["n_legs"] == 3                              # نردبان تا سقف ۳ لایه


def test_zero_slope_never_closes():
    """شیب صفر «بستن» نیست — قاعدهٔ خودِ کاربر."""
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "flat", "flat_spread": 0.0})
    res = sb.run_basket(_bars(), o, _basket(slope_guard=0.01), run=_run(drop=0.0))
    assert res["baskets"][0]["reason"] != "slope_guard"


def test_slope_exit_mode_behaviour_unchanged():
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "flat", "flat_spread": 0.0})
    res = sb.run_basket(_bars(), o, _basket(exit_mode="slope", slope_guard=0.5), run=_run())
    assert res["baskets"][0]["reason"] == "slope_guard"


def test_bigger_guard_closes_later_than_smaller_guard():
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "flat", "flat_spread": 0.0})
    tight = sb.run_basket(_bars(), o, _basket(slope_guard=0.5), run=_run())["baskets"][0]
    loose = sb.run_basket(_bars(), o, _basket(slope_guard=5.0), run=_run())["baskets"][0]
    assert loose["reason"] != "slope_guard" and tight["reason"] == "slope_guard"


def test_panel_says_the_guard_is_independent_and_dims_it_until_enabled():
    i = HTML.index('id="scBkExit2Guard"')
    assert "disabled" in HTML[i:i + 200]
    tip_zone = HTML[max(0, i - 700):i]
    assert "با هر «نوع اتمام» کار می‌کند" in tip_zone
    chk = HTML.index('id="scBkExit2On"')
    assert "مستقل از «نوع اتمام»" in HTML[max(0, chk - 600):chk]
    assert "_x2g.disabled=!_x2.checked" in HTML
