# -*- coding: utf-8 -*-
"""R56 — در معاملات سبدی، معاملهٔ تازه (لایهٔ جدید) فقط تا وقتی باز می‌شود که
خط آبی (EMA20) و خط قرمز (EMA10) تقاطع نکرده باشند.

قاعدهٔ کاربر: «توی معاملات سبدی تا وقتی باید معاملهٔ جدید باز بشه که دو خط آبی و قرمز
تقاطع نداشته باشند، نه اینکه همین‌طوری بری معامله باز کنه.»

یعنی نردبان سبد (`add_every`) بی‌قید نردبان بالا نمی‌رود: از اولین تقاطع EMA10/EMA20 در طول
سبد، هیچ لایهٔ تازه‌ای اضافه نمی‌شود (سبدِ باز با قاعدهٔ خروج خودش بسته می‌شود).
"""
import os

from trade_mcp import scalp_basket as sb
from trade_mcp import scalp_motor as sm

HTML_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "trade_mcp", "web", "candle_replay.html")
with open(HTML_PATH, encoding="utf-8") as fh:
    HTML = fh.read()


def _bars(n=12):
    return [sm.Bar(ts=1_700_000_000 + 120 * i, open=2000.0 + i, high=2001.0 + i,
                   low=1999.0 + i, close=2000.5 + i, spread=0.34) for i in range(n)]


def _run(n=12, flip=4):
    """سیگنال خرید در کندل ۰؛ رنگ تا کندل flip−۱ صعودی و بعد نزولی (تقاطع)."""
    colour = [1] * flip + [-1] * (n - flip)
    sig = [0] * n
    sig[0] = 1
    return {"signals": sig, "colour": colour,
            "ema_fast": [2000.0 + i for i in range(n)],
            "ema_slow": [1999.5 + i for i in range(n)],
            "atr": [1.0] * n}


def _run_basket(until_cross, n=12, flip=4):
    bars, run = _bars(n), _run(n, flip)
    o = sm.parse_opts({})
    b = sb.BasketOpts(exit_mode="slope", slope_guard=100.0, close_on_colour=False,
                      close_on_avg_drop=False, close_on_last_negative=False,
                      add_every=2, max_legs=0, legs_until_cross=until_cross)
    return sb.run_basket(bars, o, b, run=run)


def test_no_new_leg_after_the_two_lines_cross():
    res = _run_basket(True)
    bk = res["baskets"][0]
    assert bk["crossed"] is True
    # ورود در کندل ۱ و تنها یک لایهٔ تازه در کندل ۳؛ تقاطع در کندل ۴ ⇒ بعد از آن هیچ لایه‌ای
    ent = bk["entry_index"]
    cross = 4
    assert [lg["bar"] for lg in bk["legs"]] == [ent, ent + 2], [lg["bar"] for lg in bk["legs"]]
    assert all(lg["bar"] < cross for lg in bk["legs"])
    assert bk["n_legs"] == 2
    # شمارش لایه‌هایی که فقط به‌خاطر تقاطع باز نشدند (برای نمایش در جدول سبد)
    assert res["blocked_by_cross"] >= 1
    assert sb.basket_summary(res)["blocked_by_cross"] == res["blocked_by_cross"]


def test_old_behaviour_is_still_available_when_the_guard_is_off():
    res = _run_basket(False)
    bk = res["baskets"][0]
    assert bk["crossed"] is True                    # تقاطع رخ داده…
    assert bk["n_legs"] > 2                          # …ولی لایه‌ها بدون توجه به آن اضافه شده‌اند
    assert any(lg["bar"] >= 4 for lg in bk["legs"])
    assert res["blocked_by_cross"] == 0        # قید خاموش ⇒ هیچ لایه‌ای با تقاطع بسته نشده


def test_guard_default_is_on_and_parsed_from_the_app_payload():
    assert sb.BasketOpts().legs_until_cross is True
    assert sb.parse_basket({}).legs_until_cross is True
    assert sb.parse_basket({"legs_until_cross": False}).legs_until_cross is False
    assert sb.parse_basket({"legs_until_cross": "false"}).legs_until_cross is False
    assert sb.parse_basket({"legs_until_cross": "on"}).legs_until_cross is True
    # گزینه در کلید کش/مقایسه هم هست تا دو تنظیم مختلف با هم قاطی نشوند
    assert "legs_until_cross" in sb.BasketOpts().key()


def test_no_cross_means_the_ladder_still_steps_normally():
    res = _run_basket(True, n=12, flip=12)          # هیچ تقاطعی در طول سبد نیست
    bk = res["baskets"][0]
    assert bk["crossed"] is False
    assert bk["n_legs"] == 6, bk["n_legs"]           # ۱ + ۵ لایهٔ هر ۲ کندل روی ۱۱ کندل


def test_engine_docstring_states_the_rule():
    doc = sb.__doc__ or ""
    assert "تقاطع" in doc and "legs_until_cross" in doc
    assert "بدون هیچ پیش‌شرطی" not in doc


def test_settings_pane_has_the_switch_and_sends_it():
    assert 'id="scBkNoCrossOn" type="checkbox" checked' in HTML
    assert "legs_until_cross:chk('scBkNoCrossOn')" in HTML
    assert "scBkNoCrossOn:v.no_cross!==false" in HTML        # پیش‌فرض سبد = روشن
    assert "legs_until_cross" in HTML and "scBkNoCrossOn" in HTML.split("const SC_HELP")[1]
    assert "لایهٔ تازه فقط تا تقاطع نشدن دو خط" in HTML
    # Diagnostic counters stay in the engine payload, not in closed-only UI output.
    result = HTML[HTML.index("function scBkRender(bk){"):HTML.index("/* R53:", HTML.index("function scBkRender(bk){"))]
    assert "blocked_by_cross" not in result
