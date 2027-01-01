"""Spike motor tab: pane placement, spike settings, and tick-chart isolation.

When the «موتور اسپایک» tab is active, the tick chart
(«نمودار تیک (mid قیمت) · بازهٔ انتخاب‌شده زوم») must show only:
the mid tick line, MA1 (with the spike tab's averaging window) and the
average gradient of MA1 (with the spike tab's gradient/averaging points).
Lines from other tabs/motors must not be drawn in spike mode.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html").read_text(encoding="utf-8")


def test_spike_tab_button_right_after_tick_trade_tab():
    trades_btn = HTML.index('data-tab="paneTrades">معامله روی تیک')
    spike_btn = HTML.index('data-tab="paneSpike">موتور اسپایک')
    speed_btn = HTML.index('data-tab="paneSpeed">معاملات سرعتی')
    assert trades_btn < spike_btn < speed_btn


def test_spike_pane_has_cross_like_settings():
    # ستینگ‌های MA/گرادیان تیک حالا در تب «موتور اسکالپ» هستند؛ تب اسپایک فقط یادداشت و قفل دارد
    pane = HTML[HTML.index('<div id="paneSpike"'):HTML.index('<div id="paneSame"')]
    assert 'id="ctEnabledSpk"' in pane and "disabled" in pane
    scalp = HTML[HTML.index('<div id="paneScalp"'):HTML.index('<div id="paneTrades"')]
    assert 'id="maNSpk"' in scalp  # MA1 averaging window
    assert 'id="ctDirNSpk"' in scalp  # gradient lookback points (G)
    assert 'id="gradAvgNSpk"' in scalp  # averaging points for average MA1 gradient
    # R55: برچسب کوتاه است و توضیحِ داخل پرانتز در data-tip نشسته
    assert "پنجرهٔ MA1" in scalp and 'data-tip="' in scalp
    # R42: چک‌باکس «فعال‌سازی موتور اسکالپ» حذف شد؛ فعال/غیرفعال با تیک تب‌های «تکی»/«سبدی» است
    assert "فعال‌سازی موتور اسکالپ" not in scalp
    assert 'id="scOnSingle"' in scalp and 'id="scOnBasket"' in scalp


def test_tick_toolbar_keeps_only_ma1_ma2_and_gradient_average_toggles():
    bar = HTML[HTML.index('<span id="pickMeta">'):HTML.index('<div id="staleNote"')]
    # kept: MA1, MA2, average gradient of MA1 and of MA2
    for kept in ("ma1Show", "ma2Show", "gradAvgShow", "gradAvg2Show"):
        assert f'id="{kept}"' in bar
    assert "نمایش متوسط گرادیان MA1" in bar
    assert "نمایش متوسط گرادیان MA2" in bar
    # removed from the toolbar: MA3, CFAR1, CFAR2, absolute average gradient
    for removed in ("ma3Show", "cfarShow", "cfar2Show", "gradAbsShow"):
        assert f'id="{removed}"' not in HTML
    assert "> MA3<" not in bar and "CFAR1" not in bar and "CFAR2" not in bar
    assert "قدرمطلق میانگین گرادیان MA1" not in bar
    # no unguarded references remain that would throw on the missing elements
    assert "$('cfarShow').onchange" not in HTML
    assert "if($('ma3Show'))$('ma3Show').checked=s.ma3_show!==false;" in HTML
    assert "if($('gradAbsShow'))$('gradAbsShow').checked=s.grad_abs_show===true;" in HTML
    # toggles redraw the tick chart in spike mode (input + onchange listeners)
    assert "'gradAvg2Show'" in HTML
    assert "['tickLineShow','ma1Show','ma2Show','gradAvg2Show','tkMa1Show','tkMa2Show']" in HTML
    # «MA1 تیک / MA2 تیک» جدا از EMA10/EMA20 است تا هیچ‌وقت با خطوط EMA اشتباه نشود
    assert 'id="tkMa1Show"' in HTML and 'id="tkMa2Show"' in HTML
    assert "> EMA10</label>" in HTML and "> EMA20</label>" in HTML
    # gradient lines/scales/legends are gated independently per checkbox, so
    # hiding MA1 average gradient does not hide MA2's (and vice versa)
    assert "if((showGa||showGa2)&&gaAx){const yga=gaAx.yga;if(showGa){" in HTML
    assert "if(showGa)drawGradScale(GRAD_SCALE1_X,gv1.zoom,'#ff4fa3');" in HTML
    assert "if(showGa2&&isFinite(glo2))drawGradScale(GRAD_SCALE2_X,gv2.zoom,'#4ade80')" in HTML
    assert "if(spikeMode&&showSpkMa1)legendLine('#6b9cff'" in HTML
    assert "if(spikeMode&&showSpkMa2)legendLine('#c792ea'" in HTML
    assert "if(spikeMode&&showGa2)legendLine('#4ade80'" in HTML


def test_spike_studio_launcher_kills_port_8766_and_loads_nov_dec():
    launcher = (ROOT / "scripts" / "run_spike_studio.sh").read_text(encoding="utf-8")
    assert 'PORT="${PORT:-8766}"' in launcher
    assert 'fuser -k "${PORT}/tcp"' in launcher
    assert "--symbol all" in launcher
    assert "--tick-dir history/2026-11" in launcher
    assert "--tick-dir history/2026-12" in launcher
    assert "--max-ticks 10000000" in launcher
    assert "scripts/candle_replay_studio.py" in launcher


def test_spike_chart_dashed_lines_and_gradient_scroller():
    # two full-width dashed horizontal lines, draggable with the mouse
    assert "let gradViews={ma1:{off:0,zoom:1},ma2:{off:0,zoom:1}};let gradView=gradViews.ma1;" in HTML
    # lines are anchored to the LEFT (average-gradient) axis, not price:
    # values are gradient units, drawn via gaAx.yga, labelled with fmtAvg
    assert "if(spikeMode&&!spikeHLines)spikeHLines=[(showGa?amax:amax2)*0.55,-(showGa?amax:amax2)*0.55];" in HTML
    # dashed lines ride the visible gradient scale: MA1's when shown, else MA2's
    assert "if(spikeMode&&(showGa||showGa2)&&spikeHLines&&gaAx){" in HTML
    assert "const yy=(showGa?gaAx.yga:(gaAx.yga2||gaAx.yga))(pv);" in HTML
    assert "x.fillText((pv>=0?'+':'')+fmtAvg(pv),L+6,yy-5)" in HTML
    assert "x.setLineDash([8,6])" in HTML
    assert "x.strokeStyle=i===0?'#facc15':'#fb923c'" in HTML
    assert "x.moveTo(L,yy);x.lineTo(L+pw,yy)" in HTML  # across the whole plot
    assert "spikeLineDrag=bi;redraw();return" in HTML  # mousedown grab (<=7px)
    # mousemove drag converts the pixel back through the gradient scale (m0.ga)
    assert "spikeHLines[spikeLineDrag]=_R*((m0.T+_ph/2-yy)/Math.max(1,_ph/2))-m0.ga.off;" in HTML
    assert "pv.toFixed(2)" not in HTML.split("spikeHLines.forEach((pv,i)=>{const yy=(showGa?gaAx.yga:(gaAx.yga2||gaAx.yga))(pv);")[1].split("});")[0]
    # two independent left gradient scales (pink MA1, green MA2) instead of
    # one shared scroller: each series is normalised by its OWN amax so a
    # small series next to a big one stays readable
    assert "const amax2=spikeMode?(isFinite(glo2)?Math.max(Math.abs(glo2),Math.abs(ghi2))||1:1):amax;" in HTML
    assert "gaAx={yga,amax,yga2,amax2};" in HTML
    assert "yy=(gaAx.yga2||yga)(vv);" in HTML  # MA2 gradient on its own scale
    assert "drawGradScale(GRAD_SCALE1_X,gv1.zoom,'#ff4fa3')" in HTML
    assert "drawGradScale(GRAD_SCALE2_X,gv2.zoom,'#4ade80')" in HTML
    assert "const hy=gradZoomY(zoom,trT,trB);" in HTML  # handle position = zoom level
    assert "x.fillStyle='#ff4fa3';for(let k=0;k<=4;k++)" in HTML  # MA1 scale numbers
    assert "x.fillStyle='#4ade80';for(let k=0;k<=4;k++)" in HTML  # MA2 scale numbers
    assert "x.fillText(fmtAvg(vv),GRAD_LAB1_X,yga(vv)+3)" in HTML
    assert "x.fillText(fmtAvg(vv2),GRAD_LAB2_X,yga2(vv2)+3)" in HTML
    assert "const gaLabCol=spikeMode?'#ffb020':'#ff8c1a';" in HTML  # non-spike axis numbers/title
    # drag a scale handle up = zoom in, down = zoom out (absolute slider),
    # wheel over a scale zone zooms that series only
    assert "gradDrag={which:px<GRAD_ZONE1?'ma1':'ma2',y0:py}" in HTML
    assert "gradViews[gradDrag.which].zoom=gradZoomAtY(py,m0.T+18,m0.pb-18)" in HTML
    assert "_wv.zoom=Math.max(GRAD_ZMIN,Math.min(GRAD_ZMAX,_wv.zoom*(e.deltaY>0?0.85:1.18)))" in HTML
    assert "gradViews[_wpx<GRAD_ZONE1?'ma1':'ma2']" in HTML
    assert "spikeMode?T+ph/2-(((v+gv1.off)/(amax*1.1*gv1.zoom))*(ph/2)):" in HTML
    assert "spikeMode?T+ph/2-(((v+gv2.off)/(amax2*1.1*gv2.zoom))*(ph/2)):yga(v)" in HTML
    # average-gradient line is pink in spike mode
    assert "x.strokeStyle=spikeMode?'#ff4fa3':'#ff8c1a';x.lineWidth=1.8" in HTML
    assert "legendLine(spikeMode?'#ff4fa3':'#ff8c1a',spikeMode?'متوسط گرادیان MA1 اسپایک" in HTML
    # double-click on a scale resets only that scale; new selection resets both
    assert "px<GRAD_ZONE2_END){const _gw=px<GRAD_ZONE1?'ma1':'ma2';gradViews[_gw].off=0;gradViews[_gw].zoom=1;drawTickChart();return}" in HTML
    assert "gradViews={ma1:{off:0,zoom:1},ma2:{off:0,zoom:1}};gradView=gradViews.ma1}" in HTML
    assert "spikeMode?136:" in HTML  # wider left margin fits both scales + labels


def test_spike_engine_is_off_and_hidden_in_scalp_mode():
    """تب‌های موتورهای دیگر (از جمله اسپایک) در حالت اسکالپ پنهان و خاموش‌اند."""
    assert 'body.scalp-mode .tabs .tab-btn[data-tab]:not([data-tab="paneScalp"]):not([data-tab="paneHelp"]){display:none}' in HTML
    assert "body.scalp-mode .tab-pane:not(#paneScalp):not(#paneHelp){display:none!important}" in HTML
    pane = HTML[HTML.index('<div id="paneSpike"'):HTML.index('<div id="paneSame"')]
    assert 'id="ctEnabledSpk"' in pane and "disabled" in pane


def test_tick_chart_in_scalp_mode_draws_the_scalp_ema_lines():
    """نمودار تیک ثانیه در حالت اسکالپ همان EMA10/EMA20 کندل‌های M2 را می‌کشد (خط پله‌ای)."""
    assert "function scalpTickOverlay(ind)" in HTML
    assert "stepLine(ef,'#ff3b3b',2.2)" in HTML and "stepLine(es,'#3b82f6',2.2)" in HTML
    assert "drawTickChart=function(ind){_dtc.apply(this,arguments);try{scalpTickOverlay(ind)}catch(e){}}" in HTML
    # کل دیتاست (که قبلاً تا ۵۰۰ هزار quote می‌آمد) در حالت اسکالپ بارگذاری نمی‌شود
    assert "if(document.body.classList.contains('scalp-mode'))return;" in HTML
    assert "if(!pickQuotes.length&&Number(s.ticks)>0&&!document.body.classList.contains('scalp-mode'))autoLoadTicks();" in HTML


def test_tick_chart_is_not_a_post_run_diagnostic_path():
    """نمودار M2 نتایج را عوض نمی‌کند؛ sync تیک بعد از اجرا فراخوانی نمی‌شود."""
    assert "async function scTickSync(focus)" in HTML
    assert "id=\"scTickMin\"" in HTML
    assert "drawSubCharts(pickQuotes,true);" in HTML
    run = HTML[HTML.index("async function scRun("):HTML.index("function scPPU()")]
    assert "scTickSync(" not in run
    assert "function scSelectedTrade()" in HTML
def test_spike_ma2_gradient_survives_ma1_hidden_and_dashed_switch_to_ma2_scale():
    # regression: the outer gradient block must run for MA2 alone, otherwise
    # unchecking MA1 average gradient also hid MA2's line (and reset-zoom
    # appeared dead because every redraw skipped the same block)
    assert "if(showVar||showSd||showGa||showMa4||showGa2){" in HTML
    assert "if((showGa||showGa2)&&gaAx){const yga=gaAx.yga;if(showGa){" in HTML
    # dashed lines move to the MA2 scale when MA1 average gradient is hidden:
    # anchor conversion preserves their pixel position across the switch
    assert "spikeDashAnchor=null" in HTML
    assert "const _da=showGa?'ma1':(showGa2?'ma2':null);" in HTML
    assert "spikeDashAnchor=_da" in HTML
    assert "_dA.amax*_dA.zoom*((_v+_sA.off)/Math.max(1e-12,_sA.amax*_sA.zoom))-_dA.off" in HTML
    # interaction map (grab/drag/cursor) follows the same active anchor
    assert "tickMap.ga=spikeMode&&gaAx?(showGa?{amax:gaAx.amax,off:gradViews.ma1.off,zoom:gradViews.ma1.zoom}:(showGa2?{amax:gaAx.amax2,off:gradViews.ma2.off,zoom:gradViews.ma2.zoom}:null)):null" in HTML
    # both gradients hidden -> no dashed lines, no active anchor
    assert "if(spikeMode&&(showGa||showGa2)&&spikeHLines&&gaAx){" in HTML


def test_spike_settings_are_collected_and_applied():
    assert "function collectSpike(){" in HTML
    assert "core.spike_settings=collectSpike();" in HTML
    assert "const spk=s.spike_settings||null;" in HTML
    for field_id in ("maNSpk", "ctDirNSpk", "gradAvgNSpk", "ctEnabledSpk"):
        assert f"'{field_id}'" in HTML  # redraw-on-input listener list
    # switching any control tab redraws the tick chart (spike mode depends on it)
    assert "if(pickedData&&pickQuotes.length)drawTickChart();\n}});" in HTML


def test_scalp_panel_sends_absolute_gap_thresholds():
    """پنل باید آستانه‌های دلاریِ ثابت بفرستد؛ قبلاً 0.5×ATR / 0.25×ATR بود و گیت در بازار آرام کوچک می‌شد."""
    payload = HTML[HTML.index("function settingsPayload()"):HTML.index("function settingsPayload()") + 4500]
    assert "gap_abs:num('scGapAbs',0.6)" in payload
    assert "gap_atr:num('scGapAtr',0)" in payload
    assert "min_gap_abs:num('scMinGapAbs',0.5)" in payload
    assert 'id="scGapAbs" type="number" min="0" step="0.1" value="0.6"' in HTML
    assert 'id="scMinGapAbs" type="number" min="0" step="0.1" value="0.5"' in HTML
    assert 'id="scGapAtr" type="number" min="0" step="0.05" value="0"' in HTML
    assert 'id="scMinGap" type="number" min="0" step="0.05" value="0"' in HTML


def test_scalp_gap_hover_explains_each_candle():
    """تولتیپ کندل باید فاصله، آستانه، کف و دلیل ورود/عدم‌ورود همان کندل را نشان دهد."""
    start = HTML.index("function scalpGapHover(")
    hover = HTML[start:HTML.index("function scalpTickOverlay(")]
    # تولتیپ باید میانگین/آستانه/کف را از EMAهای همین نمودار حساب کند تا با پنجرهٔ کهنه «—» نشود
    for needle in ("meanGap", "avgN", "clearNeed", "maxDist", "scVerdict", "دلیل موتور:", "آستانهٔ مسلح‌شدن:",
                   "کف فاصله:", "ctx.direction='rtl'"):
        assert needle in hover, needle
    # حکمِ هر کندل باید از خود موتور خوانده شود؛ جملهٔ مبهم قبلی نباید برگردد
    verdict = HTML[HTML.index("function scVerdict("):HTML.index("function scalpGapHover(")]
    assert "C.block_keys" in verdict and "Array.isArray(C.reason)" in verdict and "leg_done" in verdict
    assert "اگر ورود نیامده چون" not in HTML
    assert "at(d.gap_smooth)" not in hover and "at(d.arm_thr)" not in hover and "at(d.floor)" not in hover
    reason_fn = HTML[HTML.index("function scReasonFa("):HTML.index("function scReasonFa(") + 900]
    for code in ("not_armed", "gap_falling", "gap_small", "tangled", "leg_done", "cut_lines",
                 "no_pullback", "signal"):
        assert code in reason_fn, code


def test_trade_button_runs_the_scalp_engine_in_scalp_mode():
    """باگ: دکمهٔ «معامله» در حالت اسکالپ قفل و بی‌اثر بود، در حالی که خودِ راهنما می‌گفت «برای اجرا معامله را بزن»."""
    lock = HTML[HTML.index("const LOCK_BTNS="):HTML.index("const LOCK_BTNS=") + 300]
    names = lock.split("];", 1)[0]
    assert "'run'" not in names, "دکمهٔ معامله نباید در فهرست قفل باشد"
    handler = HTML[HTML.index("$('run').onclick="):HTML.index("$('run').onclick=") + 400]
    assert "scalp-mode" in handler and "window.scalpRun(" in handler
    assert "window.scalpRun=" in HTML and "scRun()" in HTML
    # این هندلر در بلاک اسکریپت دیگری است و به SC دسترسی ندارد
    assert "SC.pos=" not in handler
    assert "runBtn.textContent='اجرای موتور اسکالپ'" in HTML


def test_pullback_condition_is_a_switch_and_off_by_default():
    """کاربر گفت: اگر ورود معیوب به‌خاطر شرط پولبک است، فعلاً خاموشش کن."""
    tag = HTML[HTML.index('id="scPull"'):HTML.index('id="scPull"') + 90]
    assert "type=\"checkbox\"" in tag and "checked" not in tag
    payload = HTML[HTML.index("function settingsPayload()"):HTML.index("function settingsPayload()") + 4500]
    assert "require_pullback:Boolean(sVal('scPull'))" in payload
    assert 'id="scMaxDist"' in HTML and "max_dist_abs:num('scMaxDist',0)" in payload
    reason_fn = HTML[HTML.index("function scReasonFa("):HTML.index("function scReasonFa(") + 1200]
    assert "no_close" in reason_fn and "far_from_line" in reason_fn


def test_workspace_shows_the_real_data_range_of_the_run():
    """تاریخ‌ها باید از خود تیک‌ها بیایند تا معلوم باشد «۱۲» از کجا آمده."""
    assert 'id="scDataRange"' in HTML and 'id="dataRangeLine"' in HTML
    sc = HTML[HTML.index("async function scRun("):HTML.index("function scRender(")]
    assert "j.data.from" in sc and "j.data.to" in sc
    hist = HTML[HTML.index("async function loadHistorySelection("):HTML.index("$('historyLoad').onclick")]
    assert "mismatched_parts" in hist and "بازهٔ واقعی تیک‌ها" in hist
    assert "_utcShort" in HTML


def test_loading_new_data_invalidates_the_old_scalp_run():
    """باگ: بعد از بارگذاری دادهٔ جدید، نتیجه و مارکرهای IN/OUT اجرای قبلی روی نمودار می‌ماند و تولتیپ خالی می‌شود."""
    assert "window.scalpInvalidate=scalpInvalidate" in HTML
    hist = HTML[HTML.index("async function loadHistorySelection("):HTML.index("$('historyLoad').onclick")]
    assert "scalpInvalidate" in hist
    inv = HTML[HTML.index("function scalpInvalidate("):HTML.index("function bindUI(")]
    assert "SC.data=null" in inv and "scRun(" in inv
    assert "chartTrades=[]" in inv

def test_scalp_tables_sit_under_the_chart_and_scroll():
    """جداول نتیجه باید بعد از نمودار بیایند و هرکدام اسکرول خودشان را داشته باشند."""
    assert HTML.index('id="chartSec"') < HTML.index('id="scalpWs"')
    assert "#scalpWs .table-wrap{max-height:min(46vh,420px);overflow:auto" in HTML
    assert "#scalpWs #scTrades{max-height:20vh" in HTML
    assert "#chartSec #pickTrades .table-wrap{max-height:20vh" in HTML
    assert "#selectionTrades{max-height:20vh" in HTML
    assert "#scalpWs thead th{position:sticky;top:0" in HTML


def test_rerun_keeps_the_user_zoom_and_autotuns_on_parameter_change():
    """دکمهٔ اجرا نباید زوم را به پیش‌فرض برگرداند و هر تغییر پارامتر باید خودش اجرا کند."""
    js = HTML[HTML.index("function scalpToCandleChart("):HTML.index("function scalpOverlay(")]
    assert "sameSeries" in js and "jump||!sameSeries" in js
    assert "scalpToCandleChart(d,{jump:!!(extra&&extra.focusTrade!=null)})" in HTML
    assert "scAutoRun" in HTML and "addEventListener('change',scAutoRun)" in HTML
    assert 'id="scDataRange"' in HTML
    assert 'id="scParams"' not in HTML and "پارامترهای همین اجرا" not in HTML
    assert 'id="scOneLeg" type="checkbox">' in HTML  # «یک معامله در هر پای رنگی» خاموش است

def test_scalp_mode_hides_the_old_engine_numbers():
    """نوار وضعیت و خلاصهٔ موتور قدیمی (نماد: نامشخص / سود چندمیلیونی) نباید کنار نتایج اسکالپ بماند."""
    assert "body.scalp-mode #status{display:none!important}" in HTML
    js = HTML[HTML.index("function scRender("):HTML.index("function renderCards(")]
    # R61: نوار فقط یک بلوک آمار از معاملات بسته‌شده است (بدون تفکیک موتور/زوج دم)
    assert "$('summaryStrip')" in js and "آمار معاملات بسته‌شده" in js

def test_scalp_panel_offers_seven_exit_rules():
    for el in ("scExitColour", "scExitClose", "scExitStop",
               "scExitTickG1Flip", "scExitTickG2Flip", "scExitTickG1Sign", "scExitTickCross",
               "scExitEmaG1Flip", "scExitEmaG2Flip", "scExitEmaG1Sign", "scExitEmaCross",
               "scExitEma1Turn", "scExitEma2Turn", "scExitTickM1Turn", "scExitTickM2Turn"):
        assert f'id="{el}"' in HTML, el
    payload = HTML[HTML.index("function settingsPayload()"):HTML.index("function settingsPayload()") + 4500]
    assert "exit_modes:[" in payload and "tick_grad1_flip" in payload and "ema_grad1_flip" in payload
    assert "tick_ma1_n:num('maNSpk',20)" in payload and "tick_ma2_n:num('ma2NSpk',1000)" in payload
    assert "m.length?m:['stop']" not in payload  # فقط سوییچ‌های تیک‌خورده شرط خروج‌اند
    assert "EXIT_FA" in HTML



def test_scalp_run_never_resets_the_tick_chart_zoom():
    """R52: «هیچ ستینگی زوم هیچ نموداری را عوض نمی‌کند» — تضمین سخت‌گیرانه‌تر از قبل.

    در scTickSync هیچ جابه‌جایی/تغییر مقیاسِ tickView نداریم (نه `covers`، نه `_span`)، و بازهٔ
    درخواست اگر لازم باشد بزرگ می‌شود تا زوم کاربر کامل بیاید. علاوه بر آن scRun وضعیت زوم هر دو
    نمودار را قبل از اجرا ذخیره و در پایان (اگر ناوبری معامله نبوده) برمی‌گرداند.
    """
    body = HTML[HTML.index("async function scTickSync"):HTML.index("async function scTickSync") + 2600]
    assert "drawSubCharts(pickQuotes,true)" in body, "بازکشیدن اسکالپ نباید ویو را صفر کند"
    assert "drawSubCharts(pickQuotes);" not in body
    assert "covers" not in body and "_span" not in body, "هیچ جابه‌جایی‌ای در زوم نباید باشد"
    assert "a=Math.min(a,tickView.a-" in body and "b=Math.max(b,tickView.b+" in body
    run = HTML[HTML.index("async function scRun"):HTML.index("async function scRun") + 1200]
    assert "_zoomLock" in run
    assert "tickView=_zoomLock.tv" in HTML and "view.ylo=_zoomLock.vy0" in HTML


def test_save_and_restore_carry_the_scalp_settings():
    """ذخیره/بازیابی باید ستینگ همین موتور اسکالپ را ببرد و برگرداند."""
    assert "function applyScalpSettings" in HTML
    assert "window.scalpApi" in HTML and "scalpSnapshot()" in HTML
    assert "restoreSettingsFromText" in HTML
    assert "settingsStampName" in HTML
    assert "/api/settings/save-dialog" in HTML and "/api/settings/open-dialog" in HTML


def test_save_and_restore_are_the_native_save_open_windows():
    """فقط متد استاندارد save/open سیستم؛ هیچ پنجرهٔ اختراعیِ داخلی."""
    assert "$('saveSettings').onclick=systemDialogSave;" in HTML
    assert "$('restoreSettings').onclick=systemDialogOpen;" in HTML
    save_fn = HTML[HTML.index("async function systemDialogSave()"):HTML.index("async function systemDialogOpen()")]
    assert "/api/settings/save-dialog" in save_fn and "settingsBundle()" in save_fn
    open_fn = HTML[HTML.index("async function systemDialogOpen()"):HTML.index("$('saveSettings').onclick")]
    assert "/api/settings/open-dialog" in open_fn and "restoreSettingsFromText" in open_fn
    # علت شکست پنجره هم نمایش داده می‌شود، ولی هیچ پنل جایگزینی ساخته نمی‌شود
    assert "j.detail||j.error" in save_fn and "j.detail||j.error" in open_fn
    for invented in ('id="fileModal"', "fmOpen(", "fmDoSave(", "fmList", "restoreFile"):
        assert invented not in HTML, f"پنجرهٔ دست‌ساز باید حذف شده باشد: {invented}"


def test_page_reports_which_build_and_dialog_tool_it_runs():
    """تا معلوم شود همین کدِ تازه در حال اجراست و پنجرهٔ سیستم در دسترس هست یا نه."""
    assert "/api/version" in HTML and 'id="buildNote"' in HTML
    assert "loadBuildNote" in HTML


def _js_block(html: str, start_marker: str) -> str:
    """تابع را با شمارش آکولاد از HTML برمی‌دارد (برای اجرای واقعی در node)."""
    i = html.index(start_marker)
    depth, j = 0, i
    while True:
        if html[j] == "{":
            depth += 1
        elif html[j] == "}":
            depth -= 1
            if depth == 0:
                return html[i:j + 1]
        j += 1


def test_settings_bundle_never_calls_into_the_scalp_closure_directly():
    """باگ واقعی: «scalpOn is not defined» — پنل ستینگ در اسکریپت دیگری است و به کلوزر اسکالپ دسترسی ندارد."""
    assert "window.scalpApi={" in HTML
    assert "api.payload" in HTML and "window.scalpApi" in HTML
    bundle = _js_block(HTML, "function settingsBundle(){")
    assert "scalpOn(" not in bundle and "settingsPayload(" not in bundle
    assert "scalpSnapshot()" in bundle


def test_settings_bundle_runs_in_node_with_and_without_the_scalp_bridge(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("node not installed")
    js = """
const window = {};
const document = {getElementById: () => ({checked: false, value: ''})};
const $ = (id) => document.getElementById(id);
let settingsImpl = () => ({timeframe: 'M1'});
const settings = () => settingsImpl();
const collectSpeed = () => ({s: 1}); const collectSame = () => ({m: 1});
const collectCross = () => ({c: 1}); const collectCfar = () => ({f: 1});
""" + _js_block(HTML, "function scalpSnapshot(){") + "\n" + _js_block(HTML, "function settingsBundle(){") + """
const a = settingsBundle();
console.log(JSON.stringify({case: 'no-bridge', scalp: a.scalp, on: a.scalp_enabled, tf: a.settings.timeframe}));
window.scalpApi = {on: () => true, payload: () => ({tick_ma1_n: 860, exit_modes: ['stop']})};
const b = settingsBundle();
console.log(JSON.stringify({case: 'bridge', scalp: b.scalp, on: b.scalp_enabled}));
window.scalpApi = {on: () => { throw new Error('boom'); }, payload: () => { throw new Error('boom'); }};
const c = settingsBundle();
console.log(JSON.stringify({case: 'broken-bridge', scalp: c.scalp, on: c.scalp_enabled}));
settingsImpl = () => { throw new Error('آستانهٔ شروع معامله باید بزرگتر از صفر باشد'); };
const d = settingsBundle();
console.log(JSON.stringify({case: 'core-invalid', scalp: d.scalp, err: d.settings._error ? 1 : 0}));
"""
    path = tmp_path / "bundle.js"
    path.write_text(js, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    rows = [json.loads(line) for line in out.stdout.strip().splitlines()]
    assert rows[0]["case"] == "no-bridge" and rows[0]["scalp"] is None and rows[0]["tf"] == "M1"
    assert rows[1]["on"] is True and rows[1]["scalp"]["tick_ma1_n"] == 860
    assert rows[2]["scalp"] is None and rows[2]["on"] is False
    assert rows[3]["err"] == 1, "خرابی ستینگ تب‌های دیگر نباید ذخیرهٔ اسکالپ را بشکند"


def test_loading_a_saved_file_really_puts_the_scalp_values_back(tmp_path):
    """باگ واقعی: بعد از بارگذاری، «حداکثر فاصله» روی ۸ نمی‌رفت (restoreSettingsFromText حذف شده بود)."""
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("node not installed")
    harness = """
const fields = {};
const document = {getElementById: id => fields[id] || (fields[id] = {id, value: '', checked: false, type: 'text'})};
const window = {};
const $ = id => document.getElementById(id);
const applySettings = () => {};            // تب‌های دیگر
const applyMotors = () => {};
const refreshStaleNote = () => {};
""" + _js_block(HTML, "function applyScalpSettings(sc){") + "\n" \
    + _js_block(HTML, "function restoreSettingsBundle(data){") + """
['scExitColour','scExitClose','scExitStop','scExitTickG1Flip','scExitTickG2Flip','scExitTickG1Sign',
 'scExitTickCross','scExitEmaG1Flip','scExitEmaG2Flip','scExitEmaG1Sign','scExitEmaCross',
 'scExitEma1Turn','scExitEma2Turn','scExitTickM1Turn','scExitTickM2Turn',
 'scPull','scOneLeg','scGapUp','scRoll'].forEach(id => { fields[id] = {id, checked: false, type: 'checkbox'}; });
fields['scExitStop'].checked = true;      // از قبل تیک‌خورده: باید ریست شود اگر در فایل نیست

const saved = {"saved_at": 1, "app": "candle-replay-studio", "engine": "scalp", "scalp_enabled": true,
  "scalp": {"seconds": 60, "ema_fast": 10, "ema_slow": 20, "gap_abs": 0.6, "min_gap_abs": 0.5,
            "max_dist_abs": 8, "clear_bars": 3, "sl_atr": 6, "sl_abs": 0, "rr": 2,
            "require_pullback": false, "one_per_leg": false, "gap_avg_bars": 5, "gap_above_avg": false,
            "tick_ma1_n": 860, "tick_ma2_n": 2500, "tick_g1_n": 4, "tick_g1_avg_n": 50,
            "tick_g2_n": 4, "tick_g2_avg_n": 1000, "spread_mode": "fixed", "flat_spread": 0.25,
            "block_rollover": "off", "exit_modes": ["colour", "stop"]},
  "settings": {"timeframe": "M1"}};
const ok = restoreSettingsBundle(saved);
console.log(JSON.stringify({ok,
  maxDist: fields['scMaxDist'] && fields['scMaxDist'].value,
  clear: fields['scClear'] && fields['scClear'].value,
  gapAbs: fields['scGapAbs'] && fields['scGapAbs'].value,
  ma1: fields['maNSpk'] && fields['maNSpk'].value,
  ma2: fields['ma2NSpk'] && fields['ma2NSpk'].value,
  colour: fields['scExitColour'].checked, stop: fields['scExitStop'].checked,
  close: fields['scExitClose'].checked, turns: fields['scExitEma1Turn'].checked}));
// فایل قدیمیِ بدون بلوک اسکالپ نباید چیزی را خراب کند
const okOld = restoreSettingsBundle({"saved_at": 1, "settings": {"timeframe": "M1"}});
console.log(JSON.stringify({old: okOld}));
"""
    path = tmp_path / "restore.js"
    path.write_text(harness, encoding="utf-8")
    out = subprocess.run(["node", str(path)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    first, second = [json.loads(x) for x in out.stdout.strip().splitlines()]
    assert first["ok"] is True
    assert first["maxDist"] == "8", "«حداکثر فاصله» باید از فایل برگردد"
    assert first["clear"] == "3" and first["gapAbs"] == "0.6"
    assert first["ma1"] == "860" and first["ma2"] == "2500"
    assert first["colour"] is True and first["stop"] is True
    assert first["turns"] is False, "سوییچ‌هایی که در فایل نیستند باید خاموش شوند"
    assert second["old"] is False, "فایل قدیمی باید صریحاً «بلوک اسکالپ ندارد» گزارش شود"


def test_restore_helper_exists_and_is_used_by_the_open_button():
    assert "async function restoreSettingsFromText(" in HTML
    open_fn = HTML[HTML.index("async function systemDialogOpen()"):HTML.index("async function loadBuildNote()")]
    assert "restoreSettingsFromText(JSON.stringify(j.settings),j.path)" in open_fn


def test_panel_has_the_target_and_real_colour_exit_switches():
    for eid in ('id="scExitTarget"', 'id="scExitColourGap"', 'id="scColorMinAtr"'):
        assert eid in HTML
    assert 'id="scExitTarget" type="checkbox"' in HTML, "هدف هست ولی پیش‌فرض خاموش است (R38)"
    assert "scExitTarget:'target'" in HTML and "scExitColourGap:'colour_gap'" in HTML
    assert "colour_min_atr:num('scColorMinAtr',0.5)" in HTML
    assert "put('scColorMinAtr',sc.colour_min_atr)" in HTML
    assert "هدف R:R خودش سوییچ ۱۶ است" in HTML

def test_chart_dates_are_persian_jalali_not_iso_slices():
    """تاریخ محور نمودار و جدول‌ها باید شمسی باشد؛ نه MM-DD میلادی."""
    assert "function jalaliYMD(" in HTML and "function utcFA(" in HTML and "function utcFAShort(" in HTML
    assert "Intl.DateTimeFormat('en-u-ca-persian'" in HTML
    # برچسب محور X از مبدل شمسی می‌آید و از لبهٔ چپ/راست بیرون نمی‌زند
    assert "utcFAShort(chartBars[i][0])" in HTML
    assert "utc(chartBars[i][0]).slice(5,16)" not in HTML
    assert "Math.max(L,Math.min(W-R-68,x(i)-30))" in HTML
    # بازهٔ داده، تولتیپ کندل و جدول معامله‌ها هم شمسی
    assert "const _utcShort=ts=>utcFA(ts)" in HTML
    assert "utcFA(c[0],true)" in HTML
    assert "<th>ورود (شمسی)</th>" in HTML
    assert "(زمان خام)" not in HTML
    # ابزار شمسی واقعاً خروجی درست می‌دهد (با پایتون شبیه‌سازی نشده؛ فقط وجود منطق ارقام فارسی)
    assert "_faNum(" in HTML and "۰۱۲۳۴۵۶۷۸۹" in HTML


def test_scalp_diagnostic_download_and_skip_output_are_removed():
    """خروجی تشخیص و شمارش سیگنال‌های ردشده بخشی از نتایج بسته‌شده نیست."""
    assert 'id="scDiag"' not in HTML and "دانلود تشخیص" not in HTML
    assert "function scDiagDownload(" not in HTML
    assert 'id="scSkip"' not in HTML and "function scSkipText(" not in HTML
    assert "پارامترهای همین اجرا" not in HTML


def test_h1_filter_switch_exists_in_scalp_panel():
    """سوییچ «فیلتر H1 / F1» + انتخاب جهت (هم‌جهت/خلاف جهت) + EMA و شیب."""
    for eid in ('id="scH1"', 'id="scH1Mode"', 'id="scH1Ema"', 'id="scH1Slope"'):
        assert eid in HTML, eid
    assert 'فیلتر H1 / F1' in HTML
    assert "h1_filter:Boolean(sVal('scH1'))" in HTML
    assert "h1_mode:String(sVal('scH1Mode')||'aligned')" in HTML
    assert "put('scH1',sc.h1_filter);put('scH1Mode',sc.h1_mode)" in HTML
    # تولتیپ هم وضعیت H1 همان کندل را نشان می‌دهد
    assert "فیلتر H1/F1:" in HTML and "scH1Fa(" in HTML


def test_ma1_filter_switch_exists_in_scalp_panel():
    """سوییچ «فیلتر MA1» + پنجره (۲۰۰۰–۶۰۰۰) + شیب، و توضیح وضعیت MA1 در تولتیپ."""
    for eid in ('id="scMa1"', 'id="scMa1N"', 'id="scMa1Slope"'):
        assert eid in HTML, eid
    assert 'فیلتر MA1 (خط تیک)' in HTML
    assert "ma1_filter:Boolean(sVal('scMa1'))" in HTML
    assert "ma1_n:num('scMa1N',2000)" in HTML
    assert "put('scMa1',sc.ma1_filter);put('scMa1N',sc.ma1_n)" in HTML
    assert "فیلتر MA1:" in HTML and "ma1_counter" in HTML


def test_reference_commit_exit_switches_exist_in_scalp_panel():
    """R44 (دستور کارفرما): کل بخش «شرط‌های خروج/بستن کامیت مرجع» (FSTOP · TIME_CAP · WEEKEND_FLATTEN) حذف شد."""
    for eid in ('id="scFstopR"', 'id="scFstopUsd"', 'id="scHoldMin"',
                'id="scFriFlat"', 'id="scFriHour"'):
        assert eid not in HTML, eid
    assert "fstop_r:num('scFstopR'" not in HTML
    assert "max_hold_min:num('scHoldMin'" not in HTML
    assert "put('scFstopR'" not in HTML
    # R41 (دستور کارفرما): «ترمز برگشت» از پنل حذف شد
    assert 'id="scExitBrake"' not in HTML and 'id="scBrakeSec"' not in HTML
    assert 'id="scBrakeMinBars"' not in HTML


def test_dollar_target_and_profit_ladder_switches_exist_in_scalp_panel():
    """«حد سود دلاری ۱$…۱۰$» و «نردبان پله‌ای افت سود» در پنل واقعی‌اند و به موتور وصل‌اند."""
    for eid in ('id="scTpUsd"', 'id="scTpLadderStep"', 'id="scTpLadderAvg"'):
        assert eid in HTML, eid
    assert "tp_usd:num('scTpUsd',0)" in HTML
    assert "tp_ladder_step:num('scTpLadderStep',0)" in HTML
    assert "tp_ladder_avg_bars:num('scTpLadderAvg',1)" in HTML
    assert "put('scTpUsd',sc.tp_usd)" in HTML
    assert "حد سود دلاری" in HTML and "نردبان پله‌ای" in HTML


def test_reentry_lock_switch_exists_in_scalp_panel():
    """سوییچ «قفل ورود مجدد» + حداقل فاصله، و دلیل ورود ممنوع در تولتیپ."""
    for eid in ('id="scReentryLock"', 'id="scReentryWait"'):
        assert eid in HTML, eid
    assert "reentry_lock:Boolean(sVal('scReentryLock'))" in HTML
    assert "reentry_wait_bars:num('scReentryWait',0)" in HTML
    assert "put('scReentryLock',sc.reentry_lock)" in HTML
    assert "قفل ورود مجدد" in HTML and "reentry_lock" in HTML


def test_scalp_panel_has_lot_size_and_three_dollar_preset():
    """«حجم لات» باید در پنل تنظیمشدنی باشد و هدف ۳$ یک انتخاب سریع داشته باشد."""
    assert 'id="scLot" type="number" min="0.01" max="100" step="0.01" value="0.02"' in HTML
    assert 'id="scLotUsd"' in HTML
    payload = HTML[HTML.index("function settingsPayload()"):HTML.index("function settingsPayload()") + 4500]
    assert "lot:num('scLot',0.01)" in payload
    assert 'data-tpusd="3"' in HTML and 'data-tpusd="1"' in HTML and 'data-tpusd="20"' in HTML
    assert "scSyncLot" in HTML and "sc-tp-preset" in HTML
    assert 'id="scUsdPerUnit" type="number" min="0.01" step="0.01" value="1" readonly' in HTML


def test_r34_operator_defaults_are_baked_into_the_panel():
    """R50: پیش‌فرض پنل همان ستینگ اندازه‌گیری‌شدهٔ مرجع است — پاک=۰ (R50)،
    تقاطع=۶، درهم‌تنیدگی=۷، «آن عدد»=۰.۶، کف فاصله=۰.۵، H1/MA1 روشن."""
    for frag in ('id="scClear" type="number" min="0" step="1" value="0"',
                 'id="scCrossLb" type="number" min="0" step="1" value="6"',
                 'id="scReentryWait" type="number" min="0" max="500" step="1" value="0"',
                 'id="scTangleLb" type="number" min="2" step="1" value="7"',
                 'id="scGapAbs" type="number" min="0" step="0.1" value="0.6"',
                 'id="scMinGapAbs" type="number" min="0" step="0.1" value="0.5"'):
        assert frag in HTML, frag
    h1 = HTML[HTML.index('id="scH1"'):HTML.index('id="scH1"') + 60]
    ma1 = HTML[HTML.index('id="scMa1"'):HTML.index('id="scMa1"') + 60]
    assert "checked" in h1 and "checked" in ma1
    payload = HTML[HTML.index("function settingsPayload()"):HTML.index("function settingsPayload()") + 4500]
    assert "clear_bars:num('scClear',2)" in payload
    assert "cross_lookback:num('scCrossLb',2)" in payload
    assert "tangle_lookback:num('scTangleLb',12)" in payload


def test_r34_stepped_basket_panel_defaults():
    """R53: نردبان ۰.۰۷→۰.۰۱ از فایل خودِ اپراتور، سقف ۳۷ لایه، نوع اتمام سبد و گارد ۱."""
    assert 'id="scBkLots" type="text" value="0.07,0.06,0.05,0.04,0.03,0.02,0.01"' in HTML
    assert 'id="scBkMaxLegs" type="number" min="0" max="500" step="1" value="37"' in HTML
    assert 'id="scBkExitMode"' in HTML and 'value="ema_grad1_flip" selected' in HTML and 'value="colour"' in HTML
    assert 'id="scBkExit2Guard" type="number" min="0" max="100" step="0.05" value="1"' in HTML
    js = HTML[HTML.index("function basketPayload()"):HTML.index("function basketPayload()") + 1400]
    assert "exit_mode:String(sVal('scBkExitMode')||'slope')" in js
    assert "slope_guard:x2?num('scBkExit2Guard',1):0" in js
    assert "close_on_colour:String(sVal('scBkExitMode')||'slope')==='colour'" in js
    assert "max_legs:Math.max(0,num('scBkMaxLegs',0))" in js
    assert "one_per_leg:chk('scBkOneLeg')" in js


def test_r35_panel_entry_settings_are_the_operators_saved_run():
    """تنظیم‌های ورود همان ستینگ مرجع کارفرماست و خروج پیش‌فرض = حد ضرر + هدف (R50)."""
    checked = lambda eid: 'checked' in HTML[HTML.index(f'id="{eid}"'):HTML.index(f'id="{eid}"') + 60]
    assert not checked('scExitColour') and checked('scExitStop') and checked('scExitTarget')
    for eid in ('scExitClose', 'scExitColourGap', 'scExitEmaCross',
                'scExitEma1Turn', 'scExitEma2Turn', 'scExitTickG1Flip', 'scExitTickG2Flip',
                'scExitTickG1Sign', 'scExitTickM1Turn', 'scExitTickM2Turn', 'scExitTickCross',
                'scExitEmaG1Flip', 'scExitEmaG2Flip'):
        assert not checked(eid), eid
    assert not checked('scExitEmaG1Sign'), "R50: خروج پیش‌فرض حد ضرر + هدف است، نه برگشت علامت گرادیان"
    assert 'id="scRr" type="number" min="0.1" step="0.1" value="0.2"' in HTML
    assert 'id="scSl" type="number" min="0.05" step="0.05" value="8.4"' in HTML
    assert 'id="scTangle" type="number" min="0" step="0.01" value="0.1"' in HTML
    assert 'id="scCrossLb" type="number" min="0" step="1" value="6"' in HTML
    assert 'id="scGapAvg" type="number" min="1" step="1" value="5"' in HTML
    assert checked('scGapUp') and checked('scRoll') and not checked('scReentryLock')
    assert not checked('scOneLeg') and not checked('scTickExits')   # R44: scFriFlat حذف شد
    assert '<option value="measured" selected>' in HTML
    assert '<option value="120" selected>' in HTML
    assert '<option value="fast" selected>' in HTML


def test_r38_default_basket_exit_is_the_best_measured_rule():
    """R53#3: پیش‌فرض سبد دقیقاً فایل candle-settings-basketv1.json خودِ اپراتور است
    (هر ۲ کندل · سقف ۳۷ لایه · flip گرادیان EMA10 · خروج ۱ روشن · افت میانگین روشن · بدون گارد · بدون حد ضرر).
    """
    assert 'value="ema_grad1_flip" selected' in HTML
    assert 'id="scBkExit2Guard" type="number" min="0" max="100" step="0.05" value="1"' in HTML
    assert 'id="scBkSlAtr" type="number" min="0" max="50" step="0.5" value="0"' in HTML
    assert 'id="scBkMaxLegs" type="number" min="0" max="500" step="1" value="37"' in HTML
    assert 'id="scBkAddEvery" type="number" min="1" max="100" step="1" value="2"' in HTML
    avg = HTML[HTML.index('id="scBkAvgDrop"'):HTML.index('id="scBkAvgDrop"') + 70]
    assert "checked" in avg                      # فایل او: close_on_avg_drop = true
    ex1 = HTML[HTML.index('id="scBkExit1On"'):HTML.index('id="scBkExit1On"') + 45]
    assert "checked" in ex1                      # فایل او: close_on_last_negative = true
    one = HTML[HTML.index('id="scBkOneLeg"'):HTML.index('id="scBkOneLeg"') + 45]
    assert "checked" not in one                  # فایل او: one_per_leg = false
    src = HTML[HTML.index('id="scBkSrc"'):HTML.index('id="scBkSrc"') + 200]
    assert 'value="ema10"' in src and 'value="ema10" selected' in src
    assert "const SC_DEF_BASKET_BK={on:true" in HTML
    for frag in ("add_every:2", "max_legs:37", "close_on_avg_drop:true",
                 "close_on_last_negative:true", "slope_guard:0", "one_per_leg:false"):
        assert frag in HTML, frag


def test_r37_basket_exit_select_offers_the_operators_own_eight_modes():
    """نوع اتمام سبد باید هر هشت گزینه را با شماره‌های خودِ اپراتور داشته باشد."""
    sel = HTML[HTML.index('id="scBkExitMode"'):HTML.index('id="scBkExitMode"') + 1400]
    for v in ("colour", "slope", "ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign",
              "ema_cross", "ema1_turn", "ema2_turn"):
        assert f'value="{v}"' in sel, v
    for num in ("۸ ·", "۹ ·", "۱۰ ·", "۱۱ ·", "۱۲ ·", "۱۳ ·"):
        assert num in sel, num
    assert 'value="ema_grad1_flip" selected' in sel


def test_r37_closed_trades_are_drawn_once_on_the_candle_chart():
    """هر معاملهٔ بسته و هر سبدِ بسته یک ردیف چارت دارد؛ لایهٔ جداگانه رسم نمی‌شود."""
    assert "function scTradeMarks(x,y,s,n,L,T,pw,ph)" in HTML
    assert "scTradeMarks(x,y,s,n,L,T,pw,ph);" in HTML
    assert "for(const lg of legs){" not in HTML
    assert "ctx.moveTo(entryX,entryY);ctx.lineTo(exitX,exitY);ctx.stroke();" in HTML
    assert "window.__basketLegs" not in HTML


def test_r37_closed_basket_rows_reach_the_chart_and_complete_table():
    """نوار مینی و جدول کامل از سبدهای بسته می‌آیند، نه از ردیف‌های لایه."""
    assert "chartTrades=chartTrades.concat(extra);" not in HTML
    assert "window.__basketMarks=[]" in HTML
    assert "(window.__basketMarks||[]).forEach" in HTML
    assert "const rows=closed.map" in HTML
    assert "(b.legs||[]).forEach((lg,k)=>{" not in HTML


def test_r38_defaults_are_the_best_measured_exits():
    """پیش‌فرض اپ = سودده‌ترین ترکیب اندازه‌گیری‌شده. از R50 این ترکیب «حد ضرر + هدف» است
    (ستینگ مرجع کارفرما)، نه قاعدهٔ ۱۰ که R38 انتخاب کرده بود."""
    checked = lambda eid: 'checked' in HTML[HTML.index(f'id="{eid}"'):HTML.index(f'id="{eid}"') + 60]
    assert checked('scExitStop') and checked('scExitTarget')
    for eid in ('scExitColour', 'scExitEmaG1Sign', 'scExitClose', 'scExitEmaCross',
                'scExitEmaG1Flip', 'scExitEmaG2Flip', 'scExitEma1Turn', 'scExitEma2Turn'):
        assert not checked(eid), eid
    js = HTML[HTML.index("function settingsPayload()"):HTML.index("function settingsPayload()") + 4500]
    assert "exit_modes:['scExitColour'" in js
    sel = HTML[HTML.index('id="scBkExitMode"'):HTML.index('id="scBkExitMode"') + 1400]
    assert 'value="ema_grad1_flip" selected' in sel


def test_tables_do_not_hide_rows():
    """R39: جدول سبد و جدول معاملات هیچ ردیفی را بی‌خبر حذف نمی‌کنند."""
    assert "slice(0,120)" not in HTML
    assert "۱۲۰ سبد اول" not in HTML
    assert "v.trades.slice(0,2000)" not in HTML
    # جدول سبد: پیش‌فرض همه، و دکمهٔ «همه را نشان بده» برای اجراهای بزرگ
    assert "_cap=" not in HTML and "scBkShowAll" not in HTML
    assert "همهٔ ${_faNum(closed.length)} سبد بسته نشان داده شد." in HTML
    # جدول معاملات: بدون سقف، با شمارش کامل
    assert "SC.tradeRows=rows" in HTML
    assert "items=rows.map((t,idx)=>({t,idx})).filter(it=>_scClosedTrade(it.t)).reverse()" in HTML


def test_basket_table_omits_reason_and_market_gap_output():
    """جدول فقط سبدهای بسته و خالص آنها را نشان می‌دهد."""
    assert "bkExitName(b.reason)" not in HTML
    assert "شکاف بازار" not in HTML
    assert "${_faNum(_gapH)} ساعت" not in HTML


def test_app_has_two_tabs_with_enable_switches_and_default_buttons():
    """R41: پنل دو تب دارد — «تکی» و «سبدی» — هر کدام تیک فعال/غیرفعال و دکمهٔ کوچک اعمال پیش‌فرض."""
    for eid in ('id="scTabSingle"', 'id="scTabBasket"', 'id="scOnSingle"', 'id="scOnBasket"',
                'id="scDefSingle"', 'id="scDefBasket"', 'id="scPaneSingle"', 'id="scPaneBasket"',
                'id="scSharedCfg"', 'id="scBasketCfg"'):
        assert eid in HTML, eid
    assert 'اعمال پیش‌فرض تکی' in HTML and 'اعمال پیش‌فرض سبدی' in HTML
    assert 'function scTabShow(' in HTML and 'function scWireTabs(' in HTML
    assert "bp.appendChild(sh)" in HTML          # تنظیمات ورود/خروج داخل تبی که باز است می‌آید
    assert "const PAGE_BUILD='R62';" in HTML
    assert "SC.dataTab" in HTML and "dataMatches" in HTML


def test_basket_summary_is_on_top_and_exits_have_real_checkboxes():
    """R41: خلاصهٔ سبد بالای صفحه (زیر نوار خلاصهٔ موتور) و خروج ۱/۲ با تیک واقعی."""
    assert 'id="scBkSummaryTop"' in HTML
    assert HTML.index('id="scBkSummaryTop"') < HTML.index('id="chart"')
    assert 'id="scBkExit1On" type="checkbox"' in HTML
    assert 'id="scBkExit2On" type="checkbox" checked' not in HTML   # R52: گارد شیب پیش‌فرض خاموش
    assert 'id="scBkOneLeg" type="checkbox" checked' not in HTML     # R53: فایل او one_per_leg=false
    assert 'id="scBkFixedOn" type="checkbox"' in HTML
    assert 'id="scBkLadOn" type="checkbox"' in HTML
    assert 'id="scBkOn" type="checkbox" checked' in HTML
    assert "close_on_last_negative:x1" in HTML
    js = HTML[HTML.index("function basketPayload()"):HTML.index("function basketPayload()") + 1400]
    assert "close_on_last_negative:x1" in js and "slope_guard:x2?num('scBkExit2Guard',1):0" in js


def test_tables_do_not_hide_rows():
    """R39: جدول سبد و جدول معاملات هیچ ردیفی را بی‌خبر حذف نمی‌کنند."""
    assert "slice(0,120)" not in HTML
    assert "۱۲۰ سبد اول" not in HTML
    assert "v.trades.slice(0,2000)" not in HTML
    # جدول سبد: پیش‌فرض همه، و دکمهٔ «همه را نشان بده» برای اجراهای بزرگ
    assert "_cap=" not in HTML and "scBkShowAll" not in HTML
    assert "همهٔ ${_faNum(closed.length)} سبد بسته نشان داده شد." in HTML
    # جدول معاملات: بدون سقف، با شمارش کامل
    assert "SC.tradeRows=rows" in HTML
    assert "items=rows.map((t,idx)=>({t,idx})).filter(it=>_scClosedTrade(it.t)).reverse()" in HTML


def test_basket_table_omits_reason_and_market_gap_output():
    """جدول فقط سبدهای بسته و خالص آنها را نشان می‌دهد."""
    assert "bkExitName(b.reason)" not in HTML
    assert "شکاف بازار" not in HTML
    assert "${_faNum(_gapH)} ساعت" not in HTML


def test_app_has_two_tabs_with_enable_switches_and_default_buttons():
    """R41: پنل دو تب دارد — «تکی» و «سبدی» — هر کدام تیک فعال/غیرفعال و دکمهٔ کوچک اعمال پیش‌فرض."""
    for eid in ('id="scTabSingle"', 'id="scTabBasket"', 'id="scOnSingle"', 'id="scOnBasket"',
                'id="scDefSingle"', 'id="scDefBasket"', 'id="scPaneSingle"', 'id="scPaneBasket"',
                'id="scSharedCfg"', 'id="scBasketCfg"'):
        assert eid in HTML, eid
    assert 'اعمال پیش‌فرض تکی' in HTML and 'اعمال پیش‌فرض سبدی' in HTML
    assert 'function scTabShow(' in HTML and 'function scWireTabs(' in HTML
    assert "bp.appendChild(sh)" in HTML          # تنظیمات ورود/خروج داخل تبی که باز است می‌آید
    assert "const PAGE_BUILD='R62';" in HTML
    assert "SC.dataTab" in HTML and "dataMatches" in HTML


def test_basket_summary_is_on_top_and_exits_have_real_checkboxes():
    """R41: خلاصهٔ سبد بالای صفحه (زیر نوار خلاصهٔ موتور) و خروج ۱/۲ با تیک واقعی."""
    assert 'id="scBkSummaryTop"' in HTML
    assert HTML.index('id="scBkSummaryTop"') < HTML.index('id="chart"')
    assert 'id="scBkExit1On" type="checkbox"' in HTML
    assert 'id="scBkExit2On" type="checkbox" checked' not in HTML   # R52: گارد شیب پیش‌فرض خاموش
    assert 'id="scBkOneLeg" type="checkbox" checked' not in HTML     # R53: فایل او one_per_leg=false
    assert 'id="scBkFixedOn" type="checkbox"' in HTML
    assert 'id="scBkLadOn" type="checkbox"' in HTML
    assert 'id="scBkOn" type="checkbox" checked' in HTML
    assert "close_on_last_negative:x1" in HTML
    js = HTML[HTML.index("function basketPayload()"):HTML.index("function basketPayload()") + 1400]
    assert "close_on_last_negative:x1" in js and "slope_guard:x2?num('scBkExit2Guard',1):0" in js


def test_tables_do_not_hide_rows():
    """R39: جدول سبد و جدول معاملات هیچ ردیفی را بی‌خبر حذف نمی‌کنند."""
    assert "slice(0,120)" not in HTML
    assert "۱۲۰ سبد اول" not in HTML
    assert "v.trades.slice(0,2000)" not in HTML
    # جدول سبد: پیش‌فرض همه، و دکمهٔ «همه را نشان بده» برای اجراهای بزرگ
    assert "_cap=" not in HTML and "scBkShowAll" not in HTML
    assert "همهٔ ${_faNum(closed.length)} سبد بسته نشان داده شد." in HTML
    # جدول معاملات: بدون سقف، با شمارش کامل
    assert "SC.tradeRows=rows" in HTML
    assert "items=rows.map((t,idx)=>({t,idx})).filter(it=>_scClosedTrade(it.t)).reverse()" in HTML


def test_basket_table_omits_reason_and_market_gap_output():
    """جدول فقط سبدهای بسته و خالص آنها را نشان می‌دهد."""
    assert "bkExitName(b.reason)" not in HTML
    assert "شکاف بازار" not in HTML
    assert "${_faNum(_gapH)} ساعت" not in HTML


def test_hover_toggle_draws_on_chart_and_never_writes_under_it():
    """R42: اطلاعات هاور فقط کادر شناور روی خودِ نمودار است و با تیک «هاور روی نمودار» خاموش می‌شود."""
    assert 'id="hoverOn"' in HTML
    assert 'id="scHoverInfo"' not in HTML          # جعبهٔ زیر نمودار حذف شد
    assert "if(window.__hoverOn!==false && hover)" in HTML
    assert "ctx.rect(_bx,_by,_w,_h)" in HTML       # کادر شناور روی نمودار
    assert "window.__hoverOn" in HTML


def test_tab_reruns_ignore_stale_responses():
    assert "scTabShow('single',true)" in HTML and "scTabShow('basket',true)" in HTML
    run = HTML[HTML.index("async function scRun("):HTML.index("function scPPU()")]
    assert "const _request=SC.n;" in run
    assert run.count("_request!==SC.n") >= 2
    assert "_basketMode!==(scActiveTab==='basket')" in run


def test_single_and_basket_switches_are_independent():
    """R42: تکی و سبدی مستقل‌اند؛ سبدی تنها هم کار می‌کند و «فعال‌سازی موتور» با تکی قفل نشده است."""
    assert 'id="scEnabled"' not in HTML
    assert "const scSingleOn=()=>" in HTML and "const scBasketOn=()=>" in HTML
    assert "const _activeBasket=scActiveTab==='basket';" in HTML
    assert "if(_activeBasket?!scBasketOn():!scSingleOn())" in HTML
    js = HTML[HTML.index("function basketPayload()"):HTML.index("function basketPayload()") + 1400]
    assert "const on=scBasketOn()&&chk('scBkOn')" in js
    assert "fixed_on:fixed, fixed_lot:num('scBkFixedLot',0.07)" in js
    assert "ladder_on:chk('scBkLadOn'), ladder_step:num('scBkLadStep',1)" in js


def test_save_and_restore_cover_every_scalp_and_basket_field():
    """R42: ذخیره/بازیابی باید همهٔ ستینگ‌ها را ببرد و بیاورد — از جمله سبد، خروج ۱/۲، سبد ثابت/پله‌ای و تیک تب‌ها."""
    assert "basket:(typeof api.basket==='function'?api.basket():null)" in HTML
    assert "tabs:(typeof api.tabs==='function'?api.tabs():null)" in HTML
    assert "scalp_basket:sc.basket,scalp_tabs:sc.tabs" in HTML
    assert "function scApplyBasketPayload(b)" in HTML
    assert "put('scBkExit1On',b.close_on_last_negative)" in HTML
    assert "put('scBkExit2Guard'," in HTML
    assert "api.applyTabs(sc.tabs||{single:sc.tab_single,basket:sc.tab_basket})" in HTML
    assert "applyBasket:(b)=>scApplyBasketPayload(b)" in HTML


def test_only_enabled_mode_results_are_shown():
    """R53: تب فعال تعیین می‌کند چه چیزی دیده شود — «سبدی» ⇒ آمار و جدول سبد، «تکی» ⇒ جدول‌های موتور تکی."""
    assert 'id="scEngineRes"' in HTML and 'id="scEngineOff"' in HTML and 'id="scBasketRes"' in HTML
    i = HTML.index("function scResShow(){")
    js = HTML[i:i + 900]
    assert "const bOn=scBasketOn(), sOn=scSingleOn(), act=(scActiveTab==='basket')?'basket':'single';" in js
    assert "if(bk)bk.style.display=showBk?'':'none';" in js
    assert "if(sg)sg.style.display=showSg?'':'none';" in js
    assert "if(ms)ms.style.display=showSg?'':'none';" in js
    assert "if(bt)bt.style.display=showBk?'':'none';" in js
    assert "try{scResShow()}catch(e){}" in HTML
    assert "آمار معاملات بسته‌شده" in HTML
    assert "<b>سبدهای بسته‌شده</b>" in HTML
    assert 'id="scReason"' not in HTML


def test_ctrl_wheel_zooms_the_chart_under_the_pointer():
    """R43: چرخ+Ctrl روی نمودار تیک، خودِ نمودار تیک را زوم می‌کند نه کندلی؛ و syncZoomAll هر دو بوم را می‌کشد."""
    assert "if(cv===$('tickChart')||cv===$('speedChart')||cv===$('indChart')){" in HTML
    assert "setV({...v2,a:t0-(t0-v2.a)*f,b:t0+(v2.b-t0)*f});" in HTML
    assert "if(typeof drawTickChart==='function'){drawTickChart();drawTickChart(true)}" in HTML


# ---------------------------------------------------------------- R44: زوج دم + ستون لات
def _tp_bars(prices):
    from trade_mcp.scalp_motor import Bar
    return [Bar(ts=1_800_000_000 + i * 120, open=p, high=p, low=p, close=p, spread=0.0)
            for i, p in enumerate(prices)]


def test_tail_pair_opens_opposite_with_previous_lot_plus_delta():
    """در تقاطع، اگر آخرین معامله در ضرر باشد: معاملهٔ عکس با لات = لات قبلی + ۰٫۰۱۵."""
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    prices = [100, 100, 95, 90, 85, 70]
    bars = _tp_bars(prices)
    trades = [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
               "exit_ts": bars[3].ts, "lot": 0.05}]
    res = {"colour": [1, 1, -1, -1, 1, -1], "trades": trades,
           "ema_fast": [None] * 6, "ema_slow": [None] * 6}
    out = tail_pair(bars, res, ScalpOpts())
    assert out["summary"]["pairs"] == 1
    pair = out["pairs"][0]
    base, hedge = pair["legs"]
    assert base["side"] == "long" and base["lot"] == pytest.approx(0.05)
    assert hedge["side"] == "short"
    assert hedge["lot"] == pytest.approx(0.065)          # ۰٫۰۵ + ۰٫۰۱۵
    assert pair["entry_ts"] == bars[2].ts                # در لحظهٔ تقاطع


def test_tail_pair_closes_only_on_next_cross_with_positive_sum():
    """تقاطع میانی با مجموع منفی زوج را نمی‌بندد؛ تقاطع بعدی با مجموع مثبت می‌بندد."""
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    prices = [100, 100, 95, 90, 85, 70]
    bars = _tp_bars(prices)
    res = {"colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6,
           "trades": [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
                       "exit_ts": bars[3].ts, "lot": 0.05}]}
    pair = tail_pair(bars, res, ScalpOpts())["pairs"][0]
    # تقاطع کندل ۴ (قیمت ۸۵): مجموع = −۱۰ ⇒ باز می‌ماند؛ کندل ۵ (قیمت ۷۰): مجموع = +۱۲٫۵ ⇒ بسته
    assert pair["exit_ts"] == bars[5].ts
    assert pair["reason"] == "pair_profit"
    assert pair["usd"] == pytest.approx(12.5, abs=0.5)


def test_tail_pair_has_no_other_exit_rule():
    """هیچ استاپ/هدف/زمانی برای زوج اعمال نمی‌شود: با قیمت‌های دور از سود، زوج تا پایان داده باز می‌ماند."""
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    prices = [100, 100, 99, 98, 97, 96]
    bars = _tp_bars(prices)
    res = {"colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6,
           "trades": [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
                       "exit_ts": bars[5].ts, "lot": 0.05}]}
    out = tail_pair(bars, res, ScalpOpts())
    assert out["summary"]["pairs"] == 1
    assert out["pairs"][0]["reason"] == "open_end"


def test_tail_pair_ui_is_in_single_chart_section_with_checkbox():
    assert "زوج دم" in HTML
    assert 'id="scTailPair" type="checkbox"' in HTML
    assert 'id="scTailLotAdd"' in HTML
    assert 'id="scTailLotAdd" type="number" min="0.001" max="1" step="0.001" value="0.1"' in HTML
    # پیلود اجرا آن را می‌فرستد
    assert "tail_pair:{on:Boolean(sVal('scTailPair'))" in HTML
    # R62: پنل جداگانهٔ «زوج دم» در ناحیهٔ نتایج حذف شد — سوئیچ می‌ماند، هیچ آمار/جدول جداگانه‌ای نه
    assert 'id="scTailWrap"' not in HTML and "scTailRender" not in HTML


def test_every_trade_table_has_lot_column():
    assert "<th>لات</th>" in HTML                    # جدول معاملات موتور
    assert "<th>لات</th>" in HTML
    assert "t.lot==null?'—':fmt(t.lot,3)" in HTML    # جدول انتخاب معاملات/سبدی چارت
    assert '"lot": round(float(t.get("lot") or opts.lot), 3)' in (
        ROOT / "src" / "trade_mcp" / "scalp_motor.py").read_text(encoding="utf-8")


def test_reference_commit_exit_conditions_block_is_gone():
    for token in ("V8-SLOPE-EXIT", "V3-48H-CAP", "V10-PRO-LADDER",
                  'id="scFstopR"', 'id="scHoldMin"', 'id="scFriFlat"'):
        assert token not in HTML, token
    assert "حجم معامله (لات) و ارزش هر واحد قیمت" in HTML


def test_results_are_money_first_not_points():
    """R44 (دستور کارفرما): سود خالص دلاری در نوار/کارت‌ها/جدول‌ها، نه «امتیاز»."""
    assert "function usdNum(" in HTML and "function usdTxt(" in HTML and "function scPPU(" in HTML
    assert "['خالص ($)'" in HTML                          # کارت اصلی
    assert "'سود ($)','امتیاز','کندل'" in HTML   # ستون‌های جدول معاملات (SC_TRADE_HEAD)
    head = HTML[HTML.index("const SC_TRADE_HEAD="):HTML.index("function scTradeCells")]
    assert "'دلیل'" not in head
    assert "'خالص ($)'" in HTML and "pn(scGroupUsd(h))" in HTML     # جدول ساعت
    assert "d.by_reason.map" not in HTML           # جدول دلیل/سمت حذف شد


def test_tail_pair_toggle_reruns_and_never_stays_silent():
    # تیک‌زدن «زوج دم» خودش اجرا را تازه می‌کند (سوئیچ فعال است، ولی هیچ آمار جداگانه‌ای ندارد)
    assert "tpChk.onchange=()=>{" in HTML and "if(SC.data&&!scTickBusy){scRun({});return}" in HTML
    # R62: هیچ تفکیک «موتور + زوج دم» و هیچ پنل/پیام مربوط به آن در نتایج نیست
    assert "موتور + ${_faNum(s0.tail_pair_trades)} لگ زوج دم" not in HTML
    assert "scTailWrap" not in HTML and "هیچ زوجی" not in HTML
    assert "آمار معاملات بسته‌شده" in HTML


def test_tail_pair_is_merged_into_the_main_total():
    """R44c: «زوج دم» معاملهٔ جدا نیست — لگ‌هایش در همان فهرست و همان جمع کل می‌آیند."""
    from trade_mcp import scalp_motor as sm
    import inspect
    src = inspect.getsource(sm.merge_tail_pairs)
    assert 'merged.sort(' in src and 'summary = summarize(merged, ppu=ppu)' in src
    assert '"engine_trades"' in src and '"tail_pair_trades"' in src
    body = inspect.getsource(sm.run_payload)
    assert 'merged = merge_tail_pairs(res, tp_pair, opts, keep_engine_exit=_keep)' in body
    assert 'view = merged or' in body and '"summary": view["summary"]' in body
    assert '"trades": closed_trades' in body and 'view["trades"][-5000:]' not in body
    assert '_full_chart(bars, res_view, opts, tick_feat)' in body
    assert '"engine_summary": run["summary"]' in body


def test_unclosed_tail_pairs_are_not_booked_in_the_month_total():
    """R44d: زوجی که تا پایان داده بسته نشده، در جمع حساب نمی‌شود (نه زیانِ ساختگی آخر ماه)."""
    from trade_mcp.scalp_motor import ScalpOpts, merge_tail_pairs
    trades = [{"points": 1.0, "lot": 0.05, "exit": 1.0, "exit_ts": 2, "entry_ts": 1,
               "side": "long", "entry": 0.0, "r": 0.1, "bars": 3, "hour_utc": 1, "reason": "target"}]
    res = {"trades": trades, "leg": [0]}
    closed = {"pairs": [{"bar": 1, "reason": "pair_profit", "usd": 50.0,
                         "legs": [{"role": "اصل", "trade_index": 0, "lot": 0.05,
                                   "exit": 2.0, "exit_ts": 9},
                                  {"role": "زوج", "side": "short", "entry": 2.0, "exit": 1.0,
                                   "entry_ts": 5, "exit_ts": 9, "lot": 0.065, "usd": 65.0}]}]}
    opened = {"pairs": [{"bar": 1, "reason": "open_end", "usd": -900.0,
                         "legs": [{"role": "اصل", "trade_index": 0, "lot": 0.05, "exit": 2.0, "exit_ts": 9},
                                  {"role": "زوج", "side": "short", "entry": 2.0, "exit": 1.0,
                                   "entry_ts": 5, "exit_ts": 9, "lot": 0.065, "usd": -900.0}]}]}
    o = ScalpOpts(lot=0.05)
    m_open = merge_tail_pairs(res, opened, o)
    assert m_open["summary"]["trades"] == 1                 # لگ زوج اضافه نشد
    assert m_open["summary"]["tail_pairs_open"] == 1
    assert m_open["trades"][0]["points"] == 1.0              # معاملهٔ اصل دست‌نخورده
    m_closed = merge_tail_pairs(res, closed, o)
    assert m_closed["summary"]["trades"] == 2
    assert m_closed["summary"]["tail_pairs_closed"] == 1


def test_lot_setting_is_at_the_top_of_the_panel_and_visible():
    """R44e: تنظیم لات هر معامله باید همان اول پنل دیده شود (کارفرما پیدایش نمی‌کرد)."""
    lot_title = HTML.index("۱) حجم معامله (لات) و ارزش هر واحد قیمت")
    engine_title = HTML.index("موتور اسکالپ EMA10 / EMA20 · رنگ‌بندی M2")
    assert lot_title < engine_title                       # بالای پنل، قبل از گروه موتور
    assert 'id="scLot" type="number"' in HTML             # فیلد لات
    assert 'id="scUsdPerUnit"' in HTML and "readonly" in HTML[HTML.index('id="scUsdPerUnit"'):HTML.index('id="scUsdPerUnit"') + 200]
    # لات در تنظیمات باقی می‌ماند، اما نوار نتایج فقط آمار بسته‌شده را نشان می‌دهد.
    assert "function scPPU()" in HTML
    assert "لات هر معامله ${fmt((d.settings||{}).lot,2)}" not in HTML
    assert "['لات هر معامله'" not in HTML and "['ارزش هر واحد قیمت ($)'" not in HTML


def test_trade_table_has_no_role_column():
    """R62: ستون «نقش» (موتور / اصل زوج دم / زوج دم) از جدول حذف شد — هر ردیف فقط خود معامله است."""
    assert "'سمت','نقش','لات'" not in HTML
    assert "t.tail_pair_role==='اصل'" not in HTML
    assert "t.tail_pair_role==='زوج'" not in HTML
    assert "اختلاف لات زوج ${fmt(tp.lot_add,3)}" not in HTML


def test_hedge_lot_is_base_lot_plus_the_configured_gap():
    """اختلاف ۰٫۱ با لات ۰٫۰۵ ⇒ لات زوج ۰٫۱۵ — همان چیزی که در جدول دیده می‌شود."""
    from trade_mcp.scalp_motor import ScalpOpts, tail_pair
    prices = [100, 100, 95, 90, 85, 70]
    bars = _tp_bars(prices)
    res = {"colour": [1, 1, -1, -1, 1, -1], "ema_fast": [None] * 6, "ema_slow": [None] * 6,
           "trades": [{"side": "long", "entry": 100.0, "entry_ts": bars[0].ts,
                       "exit_ts": bars[3].ts, "lot": 0.05}]}
    out = tail_pair(bars, res, ScalpOpts(lot=0.05), lot_add=0.1)
    hedge = out["pairs"][0]["legs"][1]
    assert hedge["lot"] == pytest.approx(0.15)
    assert out["lot_add"] == pytest.approx(0.1)


def test_pair_lot_gap_field_is_visible_and_has_no_rr_link():
    """اختلاف لات زوج دم یک فیلد قابل‌تنظیم است، نه یک ثابت پنهان، و به R:R ربطی ندارد."""
    assert 'id="scTailLotAdd" type="number"' in HTML
    assert "put('scTailLotAdd',sc.tail_pair&&sc.tail_pair.lot_add)" in HTML
    assert "lot_add:num('scTailLotAdd',0.015)" in HTML
    # R55: برچسب کوتاه شد («اختلاف لات زوج با لات قبلی») و توضیح در div.subtle زیرِ خودِ فیلد است
    assert '>اختلاف لات زوج با لات قبلی</span>' in HTML
    i = HTML.index('id="scTailLotAdd"')
    seg = HTML[i:i + 1800]
    assert '۰٫۱۵' in seg and 'ربطی به R:R ندارد' in seg
