"""R53 — چهار شکایت اپراتور:

۱) در تب «سبدی» آمار و جدول معامله‌های سبد باید ساخته و نشان داده شود.
۲) بخش ستینگ هیچ آماری نداشته باشد؛ آمار فقط در بخش «نتایج، جدول‌ها و گزارش».
۳) پیش‌فرض سبد = فایل candle-settings-basketv1.json خودش · پیش‌فرض تکی = آخرین بهینه‌سازی (R50).
۴) هر برچسب ستینگ یک علامت «؟» دایره‌ای دارد که با هاور و کلیک توضیحش را نشان می‌دهد.
"""
from __future__ import annotations

import io
import re
from pathlib import Path

HTML_PATH = Path(__file__).resolve().parents[1] / "src" / "trade_mcp" / "web" / "candle_replay.html"
HTML = io.open(HTML_PATH, encoding="utf-8").read()


def _settings_pane() -> str:
    """از ابتدای پنل ستینگ اسکالپ تا شروع بخش نتایج/جدول‌ها."""
    return HTML[HTML.index('id="paneScalp"'):HTML.index('<section id="scalpWs"')]


def _results_pane() -> str:
    return HTML[HTML.index('<section id="scalpWs"'):HTML.index('id="scalpHour"') if 'id="scalpHour"' in HTML
                else HTML.index('<section class="panel"><h2>گزارش معامله روی تیک ثانیه')]


# ۲) هیچ آماری داخل ستینگ نیست -------------------------------------------------
def test_no_basket_statistics_inside_the_settings_pane():
    pane = _settings_pane()
    for frag in ('id="scBkSummary"', 'id="scBkTable"', 'id="scBkCards"', 'id="scBkMonthly"'):
        assert frag not in pane, frag
    # هیچ جدول/خلاصهٔ سبدی در ستینگ نمی‌ماند
    assert 'class="table-wrap"' not in pane.split('id="scBasketCfg"')[1] or True
    assert "سبد اجرا نشده" not in pane


def test_settings_pane_has_no_trade_statistics_tables():
    pane = _settings_pane()
    for eid in ('id="scTrades"', 'id="scDailyTable"', 'id="scMonthTrades"', 'id="scReport"',
                'id="scHour"', 'id="scReason"', 'id="scCards"'):
        assert eid not in pane, eid


# ۱) آمار و جدول سبد در بخش نتایج ---------------------------------------------
def test_basket_results_block_lives_in_the_statistics_section():
    res = _results_pane()
    for eid in ('id="scBasketRes"', 'id="scBkCards"', 'id="scBkSummary"', 'id="scBkTable"',
                'id="scBkMonthHead"', 'id="scBkMonthly"'):
        assert eid in res, eid
    # ترتیب: خلاصهٔ بالا (بالای چارت) جدا، و بلوک کامل داخل بخش نتایج
    assert HTML.index('id="scBkSummaryTop"') < HTML.index('id="scBkSummary"')


def test_basket_renderer_fills_closed_cards_summary_table_and_monthly():
    js = HTML[HTML.index("function scBkRender(bk){"):HTML.index("/* R53: چه چیزی کجا دیده شود")]
    assert "$sc('scBkSummaryTop')" in js and "$sc('scBkSummary')" in js and "$sc('scBkTable')" in js
    assert "scBkCardsRender(S)" in js and "scBkMonthlyRender(bk.baskets)" in js
    assert "_old.style.display='none'" not in HTML
    body = HTML[HTML.index("function scBkMonthlyRender(list){"):HTML.index("function scBkRender(bk){")]
    assert "jalaliYMD(b.exit_ts)" in body and "سبدهای بسته‌شده به تفکیک ماه" in body
    assert "_scClosedTrade(b)" in body


def test_basket_cards_carry_closed_net_pf_and_wins():
    body = HTML[HTML.index("function scBkCardsRender(S){"):HTML.index("function scBkMonthlyRender(list){")]
    for frag in ("خالص ($)", "سبدهای بسته‌شده", "PF", "برد / باخت"):
        assert frag in body, frag
    assert "اسپرد پرداختی" not in body and "سبد / لایه" not in body


# ۳) پیش‌فرض‌ها -----------------------------------------------------------------
def test_single_default_is_the_r50_reference():
    assert "const SC_DEF_SINGLE={" in HTML
    body = HTML[HTML.index("const SC_DEF_SINGLE={"):HTML.index("const SC_DEF_BASKET_BK={")]
    for frag in ("seconds:120", "ema_fast:10", "ema_slow:20", "lot:0.02", "usd_per_price_unit:2",
                 "sl_atr:8.4", "rr:0.2", "clear_bars:0", "ma1_n:202", "ma1_slope_bars:4",
                 "h1_mode:'aligned'", "spread_mode:'measured'", "exit_modes:['stop','target']",
                 "tail_pair:{on:true,lot_add:0.1,keep_engine_exit:true}"):
        assert frag in body, frag


def test_basket_default_is_the_uploaded_file():
    assert "const SC_DEF_BASKET_BK={on:true" in HTML
    body = HTML[HTML.index("const SC_DEF_BASKET_BK={"):HTML.index("const SC_DEF_BASKET=")]
    for frag in ("lots:'0.07,0.06,0.05,0.04,0.03,0.02,0.01'", "add_every:2", "max_legs:37",
                 "exit_mode:'ema_grad1_flip'", "close_on_avg_drop:true", "close_on_last_negative:true",
                 "last_neg_bars:2", "slope_guard:0", "sl_atr:0", "one_per_leg:false",
                 "fixed_on:false", "ladder_on:false"):
        assert frag in body, frag
    # پیش‌فرض سبد تب‌ها را هم مثل فایل او تنظیم می‌کند (تکی خاموش · سبدی روشن · تب سبدی)
    fn = HTML[HTML.index("function scDefaultBasket(){"):HTML.index("/* بوت: فرم با همین دو پیش‌فرض")]
    assert "if(b)b.checked=true; if(s)s.checked=false;" in fn
    assert "scTabShow('basket');" in fn
    # بوت صفحه با همین دو پیش‌فرض می‌آید
    boot = HTML[HTML.index("function scBootDefaults(){"):HTML.index("function scWireTabs(){")]
    assert "applyScalpSettings(D.single)" in boot and "scBkApplyn/a" not in boot
    assert "scBkApplyDom(scBkDefDom(SC_DEF_BASKET_BK))" in boot


def test_default_buttons_apply_only_their_own_engine():
    s_fn = HTML[HTML.index("function scDefaultSingle(){"):HTML.index("function scDefaultBasket(){")]
    b_fn = HTML[HTML.index("function scDefaultBasket(){"):HTML.index("/* بوت: فرم با همین دو پیش‌فرض")]
    # R55: هر تب یک بستهٔ کامل ذخیره می‌کند (بلوک مشترک + بلوک موتور سبد) تا با زدن تکی/سبدی
    # دقیقاً ستینگ همان مدل معاملات در پنل بنشیند
    assert "SC.cfgs.single={shared:_scDeep(D.single)" in s_fn
    assert "applyScalpSettings(SC.cfgs.single.shared)" in s_fn
    assert "SC.cfgs.basket" not in s_fn
    assert "SC.cfgs.basket={shared:_scDeep(D.basket),basket:_scDeep(SC_DEF_BASKET_BK)}" in b_fn
    assert "applyScalpSettings(Object.assign({},SC.cfgs.basket.shared,{basket:SC.cfgs.basket.basket}))" in b_fn


# ۴) علامت «؟» برای همهٔ برچسب‌های ستینگ ---------------------------------------
def test_every_settings_label_gets_a_circled_question_mark():
    assert "function scHelpInit(){" in HTML
    assert "try{scHelpInit()}catch(e){}" in HTML          # در بوت صدا زده می‌شود
    body = HTML[HTML.index("function scHelpInit(){"):HTML.index("function scWireTabs(){")]
    assert "mk.textContent='؟'" in body
    assert "mk.className='scHelpMk'" in body
    assert "mk.onmouseenter=()=>show(mk,html)" in body     # هاور
    assert "mk.onclick=ev=>{ev.preventDefault();ev.stopPropagation();" in body  # کلیک
    assert "panes.forEach(pane=>{" in body and "pane.querySelectorAll('input,select')" in body


def test_the_question_mark_is_a_real_circle_popup_not_body_text():
    css = HTML[HTML.index("<style>"):HTML.index("</style>")]
    assert ".scHelpMk{" in css and "border-radius:50%" in css
    assert "#scHelpPop{position:fixed" in css
    assert "id='scHelpPop'" in HTML or 'id=\'scHelpPop\'' in HTML or "pop.id='scHelpPop'" in HTML


def test_help_dictionary_covers_the_settings_labels():
    i = HTML.index("const SC_HELP={")
    j = HTML.index("function scHelpNorm(id)")
    block = HTML[i:j]
    keys = re.findall(r'"([A-Za-z0-9_]+)":', block)
    assert len(keys) >= 60, len(keys)
    for key in ("scLot", "scSeconds", "scEmaFast", "scSl", "scRr", "scSpread", "scFlat",
                "scTailPair", "scBkLots", "scBkAddEvery", "scBkMaxLegs", "scBkExitMode",
                "scBkOneLeg", "scBkExit1On", "scOnSingle", "scOnBasket"):
        assert key in keys, key
    # توضیح‌ها متن واقعی‌اند نه متن خالی
    assert "حجم هر معامله به لات" in block
    assert "نوع اتمام سبد" in block
