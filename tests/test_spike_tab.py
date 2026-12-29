"""Spike motor tab: pane placement, spike settings, and tick-chart isolation.

When the «موتور اسپایک» tab is active, the tick chart
(«نمودار تیک (mid قیمت) · بازهٔ انتخاب‌شده زوم») must show only:
the mid tick line, MA1 (with the spike tab's averaging window) and the
average gradient of MA1 (with the spike tab's gradient/averaging points).
Lines from other tabs/motors must not be drawn in spike mode.
"""
from __future__ import annotations

from pathlib import Path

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
    assert "پنجرهٔ MA1 (میانگیرگیری)" in scalp
    assert "فعال‌سازی موتور اسکالپ" in scalp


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
    assert "['tickLineShow','ma1Show','ma2Show','gradAvg2Show']" in HTML
    # gradient lines/scales/legends are gated independently per checkbox, so
    # hiding MA1 average gradient does not hide MA2's (and vice versa)
    assert "if((showGa||showGa2)&&gaAx){const yga=gaAx.yga;if(showGa){" in HTML
    assert "if(showGa)drawGradScale(GRAD_SCALE1_X,gv1.zoom,'#ff4fa3');" in HTML
    assert "if(showGa2&&isFinite(glo2))drawGradScale(GRAD_SCALE2_X,gv2.zoom,'#4ade80')" in HTML
    assert "if(spikeMode&&showSpkMa1)legendLine('#6b9cff'" in HTML
    assert "if(spikeMode&&showSpkMa2)legendLine('#c792ea'" in HTML
    assert "if(spikeMode&&showGa2)legendLine('#4ade80'" in HTML


def test_spike_mode_isolates_tick_chart():
    assert "const spikeMode=!ind&&Boolean($('paneSpike')&&$('paneSpike').classList.contains('active'))" in HTML
    # spike params come from the spike pane, not dv() cross/cfar fields
    assert "spkMaN=Math.max(1,Number(($('maNSpk')" in HTML
    assert "spkGN=Math.max(1,Number(($('ctDirNSpk')" in HTML
    assert "spkGaW=Math.max(1,Number(($('gradAvgNSpk')" in HTML
    # everything else is forced off in spike mode
    assert "const showCf=spikeMode?false:" in HTML
    assert "showMa1=spikeMode?false:" in HTML
    assert "showMa2=spikeMode?false:" in HTML
    assert "showMa3=spikeMode?false:" in HTML
    assert "showGaAbs=spikeMode?false:" in HTML
    assert "const showMa4=!spikeMode&&!ind&&" in HTML
    assert "const secSets=spikeMode?[]:" in HTML
    assert "if(!spikeMode&&chartTrades&&chartTrades.length){" in HTML
    assert "if(!spikeMode&&childTrades&&childTrades.length){" in HTML
    # tick mid / MA1 / MA2 / average gradients honour their toolbar checkboxes
    # (no forced-on in spike mode any more), drawn from spike windows
    assert "const showTickLine=ind?true:Boolean($('tickLineShow')&&$('tickLineShow').checked);" in HTML
    assert "const showGa=Boolean($('gradAvgShow')&&$('gradAvgShow').checked)" in HTML
    assert "showSpkMa1=spikeMode?Boolean($('ma1Show')&&$('ma1Show').checked):false" in HTML
    assert "showSpkMa2=spikeMode?Boolean($('ma2Show')&&$('ma2Show').checked):false" in HTML
    assert "showGa2=spikeMode?Boolean($('gradAvg2Show')&&$('gradAvg2Show').checked):false" in HTML
    assert "if(spikeMode&&showSpkMa1){x.strokeStyle='#6b9cff'" in HTML
    assert "MA1 اسپایک (" in HTML
    assert "متوسط گرادیان MA1 اسپایک (" in HTML
    # gradient series uses spike MA window / gradient points / averaging points
    assert "const _mn=spikeMode?spkMaN:" in HTML
    assert "_gn=spikeMode?spkGN:" in HTML
    assert "const gaW=spikeMode?spkGaW:" in HTML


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


def test_spike_ma2_mirrors_ma1_settings_and_charts():
    pane = HTML[HTML.index('<div id="paneSpike"'):HTML.index('<div id="paneSame"')]
    for field_id in ("ma2NSpk", "ctDirN2Spk", "gradAvgN2Spk"):
        assert f'id="{field_id}"' in pane  # same three settings as MA1
        assert f"'{field_id}'" in HTML  # redraw-on-input listener
    assert "پنجرهٔ MA2 (میانگیرگیری)" in pane
    assert "تعداد نقاط برای گرادیان‌گیری MA2 (G)" in pane
    assert "تعداد نقاط میانگیری (متوسط گرادیان MA2)" in pane
    # params + series computation from the spike pane's own fields
    assert "spkMa2N=Math.max(1,Number(($('ma2NSpk')" in HTML
    assert "spkG2N=Math.max(1,Number(($('ctDirN2Spk')" in HTML
    assert "spkGa2W=Math.max(1,Number(($('gradAvgN2Spk')" in HTML
    assert "const ma2Arr=new Array(mids.length).fill(null),ga2Arr=new Array(mids.length).fill(null);" in HTML
    assert "if(i-_rs2>=_mn2-1)ma2Arr[i]=ra2/_mn2;" in HTML
    assert "ga2Arr[i]=rr/spkGa2W" in HTML
    # each gradient series has its OWN left scale range (no shared amax)
    assert "if(spikeMode&&ga2Arr[i]!=null){const vv2=ga2Arr[i];if(vv2<glo2)glo2=vv2;if(vv2>ghi2)ghi2=vv2}" in HTML
    # chart lines in spike mode: MA2 purple, its average gradient green
    assert "if(spikeMode&&showSpkMa2){x.strokeStyle='#c792ea'" in HTML
    assert "if(spikeMode&&showGa2){x.strokeStyle='#4ade80';x.lineWidth=1.8;" in HTML
    assert "MA2 اسپایک ('+spkMa2N+" in HTML
    assert "متوسط گرادیان MA2 اسپایک ('+spkGa2W+" in HTML
    # settings saved/loaded like MA1's
    assert "ma2_period:mn2,ma2_direction_lookback_ticks:gn2,ma2_grad_avg_n:ga2" in HTML
    assert "if(spk.ma2_period!=null)$('ma2NSpk').value=String(spk.ma2_period);" in HTML
    # spike MA2 is drawn (only other tabs' MA2 is suppressed); the two left
    # gradient scales are independent (pink MA1 scale beside green MA2 scale)
    assert "MA2 تب‌های دیگر، MA3، MA4" in pane
    assert "واحدِ متوسط گرادیان MA1/MA2 اسپایک (ΔMA در " in HTML


def test_spike_gradient_scale_sliders_map_up_zoom_in_down_zoom_out():
    # scale layout constants: MA1 rail/labels, MA2 rail/labels, hit zones
    assert "GRAD_SCALE1_X=10,GRAD_SCALE2_X=70,GRAD_LAB1_X=50,GRAD_LAB2_X=112" in HTML
    assert "GRAD_ZONE1=56,GRAD_ZONE2_END=122" in HTML
    # log-slider mapping between handle Y and zoom (top=max zoom, bottom=min)
    assert "function gradZoomY(zoom,trT,trB)" in HTML
    assert "function gradZoomAtY(py,trT,trB)" in HTML
    assert "return GRAD_ZMAX*Math.pow(GRAD_ZMIN/GRAD_ZMAX,f)" in HTML
    # mousedown on either scale zone grabs that scale and jumps its zoom
    assert "gradViews[gradDrag.which].zoom=gradZoomAtY(py,m.T+18,m.pb-18);drawTickChart();return" in HTML
    # cursor shows resize affordance over both scale zones
    assert "const onScr=px<GRAD_ZONE2_END&&py>=m0.T&&py<=m0.pb;" in HTML
    # pane help describes the two independent scales
    pane = HTML[HTML.index('<div id="paneSpike"'):HTML.index('<div id="paneSame"')]
    assert "دو اسکیل (درجه‌بندی) کنار هم" in pane
    assert "هر کدام مقیاس و زوم مستقل خودش را دارد" in pane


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
