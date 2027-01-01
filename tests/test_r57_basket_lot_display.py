# -*- coding: utf-8 -*-
"""R57 — «این حجمِ بزرگ از کجا می‌آید؟»: هر لات در سبد از نردبانِ لایه‌ها می‌آید
و ستون «حجم» جدول، **جمع لایه‌ها** است؛ لاتِ تب تکی در سبد هیچ نقشی ندارد.

قبلاً بالای جدول نوشته بود «لات پایه ۰٫۰۱۰» (لاتِ تب تکی) در حالی که لایه‌ها ۰٫۰۷ و
۰٫۰۶ و … بودند ⇒ عدد ۰٫۱۳/۰٫۱۸ بی‌توضیح می‌ماند. الان خودِ نردبان و حسابش نوشته می‌شود.
"""
import os

import pytest

from trade_mcp import scalp_basket as sb
from trade_mcp import scalp_motor as sm

HTML_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "trade_mcp", "web", "candle_replay.html")
with open(HTML_PATH, encoding="utf-8") as fh:
    HTML = fh.read()


def _bars(n, price=2000.0):
    return [sm.Bar(ts=1_700_000_000 + 120 * i, open=price, high=price + 1, low=price - 1,
                   close=price, spread=0.34) for i in range(n)]


def test_ladder_gives_the_leg_lots_not_the_single_lot():
    n = 12
    run = {"signals": [1] + [0] * (n - 1), "colour": [1] * n,
           "ema_fast": [2000.0] * n, "ema_slow": [1999.0] * n, "atr": [1.0] * n, "trades": []}
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "measured"})
    b = sb.BasketOpts(exit_mode="slope", slope_guard=100.0, close_on_colour=False,
                      close_on_avg_drop=False, close_on_last_negative=False,
                      add_every=2, max_legs=3)
    bk = sb.run_basket(_bars(n), o, b, run=run)["baskets"][0]
    assert [lg["lot"] for lg in bk["legs"]] == [0.07, 0.06, 0.05]     # نردبان، نه لاتِ ۰٫۰۱
    assert bk["lots_total"] == pytest.approx(0.18)                    # همان ۰٫۱۸ جدول
    assert bk["legs"][0]["lot"] != o.lot                              # لات تب تکی بی‌اثر است


def test_ladder_is_editable_and_repeats_the_last_step():
    b = sb.parse_basket({"lots": "0.02,0.01"})
    assert [b.lot_at(i) for i in range(4)] == [0.02, 0.01, 0.01, 0.01]
    b2 = sb.parse_basket({"lots": "0.01"})
    assert [b2.lot_at(i) for i in range(3)] == [0.01, 0.01, 0.01]


def test_fixed_basket_uses_one_lot_for_every_layer():
    n = 12
    run = {"signals": [1] + [0] * (n - 1), "colour": [1] * n,
           "ema_fast": [2000.0] * n, "ema_slow": [1999.0] * n, "atr": [1.0] * n, "trades": []}
    o = sm.parse_opts({"seconds": 120, "lot": 0.01, "spread_mode": "measured"})
    b = sb.BasketOpts(lots=(0.01,), exit_mode="slope", slope_guard=100.0, close_on_colour=False,
                      close_on_avg_drop=False, close_on_last_negative=False, add_every=2, max_legs=3)
    bk = sb.run_basket(_bars(n), o, b, run=run)["baskets"][0]
    assert [lg["lot"] for lg in bk["legs"]] == [0.01, 0.01, 0.01]


def test_result_summary_does_not_recompute_the_leg_ladder():
    i = HTML.index("function scBkRender(bk){")
    seg = HTML[i:HTML.index("/* R53:", i)]
    assert "نردبان لایه‌ها" not in seg
    assert "لات تب تکی" not in seg
    # The editable ladder preview remains in settings, not in realized output.
    preview = HTML[HTML.index("function scBkLotPreview()"):HTML.index("function scDefaultSingle()")]
    assert "جمع ۳ لایه" in preview and "جمع ۷ لایه" in preview


def test_closed_basket_table_has_no_leg_or_spread_columns():
    i = HTML.index("function scBkRender(bk){")
    seg = HTML[i:HTML.index("/* R53:", i)]
    header = seg[seg.index("<th>#</th>"):seg.index("</tr></thead>")]
    assert "<th>#</th><th>ورود</th><th>جهت</th><th>خروج</th><th>خالص</th>" in header
    assert "حجم (جمع لایه‌ها)" not in header
    assert "اسپرد" not in header and "دلیل" not in header and "لایه" not in header


def test_live_ladder_preview_exists_and_is_wired():
    assert 'id="scBkLotPreview"' in HTML
    assert "function scBkLotPreview()" in HTML
    assert "['scBkLots','scBkFixedOn','scBkFixedLot']" in HTML
    prev = HTML[HTML.index("function scBkLotPreview()"):HTML.index("function scBkLotPreview()") + 1600]
    assert "جمع ۳ لایه" in prev and "جمع ۷ لایه" in prev
    assert "ستون «حجم» جدول همین جمع است" in prev
    assert "scBkLotPreview()" in HTML[HTML.index("function scBkApplyDom("):HTML.index("function scBkApplyDom(") + 400]


def test_ladder_field_tip_points_at_the_table_column():
    i = HTML.index('id="scBkLots"')
    seg = HTML[max(0, i - 600):i]
    assert "ستون «حجم» جدول سبد" in seg
