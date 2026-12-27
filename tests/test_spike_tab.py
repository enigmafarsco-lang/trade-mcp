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
    pane = HTML[HTML.index('<div id="paneSpike"'):HTML.index('<div id="paneSame"')]
    assert 'id="ctEnabledSpk"' in pane
    assert 'id="maNSpk"' in pane  # MA1 averaging window
    assert 'id="ctDirNSpk"' in pane  # gradient lookback points (G)
    assert 'id="gradAvgNSpk"' in pane  # averaging points for average MA1 gradient
    assert "پنجرهٔ MA1 (میانگیرگیری)" in pane
    assert "فعال‌سازی موتور اسپایک" in pane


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
    # tick mid and average gradient are forced on, MA1 drawn from spike window
    assert "const showTickLine=spikeMode?true:" in HTML
    assert "const showGa=spikeMode?true:" in HTML
    assert "if(spikeMode){x.strokeStyle='#6b9cff'" in HTML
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
    assert "let spikeHLines=null,spikeLineDrag=null,gradDrag=null,gradView={off:0,zoom:1};" in HTML
    # lines are anchored to the LEFT (average-gradient) axis, not price:
    # values are gradient units, drawn via gaAx.yga, labelled with fmtAvg
    assert "if(spikeMode&&!spikeHLines)spikeHLines=[amax*0.55,-amax*0.55];" in HTML
    assert "if(spikeMode&&spikeHLines&&gaAx){" in HTML
    assert "const yy=gaAx.yga(pv);" in HTML
    assert "x.fillText((pv>=0?'+':'')+fmtAvg(pv),L+6,yy-5)" in HTML
    assert "x.setLineDash([8,6])" in HTML
    assert "x.strokeStyle=i===0?'#facc15':'#fb923c'" in HTML
    assert "x.moveTo(L,yy);x.lineTo(L+pw,yy)" in HTML  # across the whole plot
    assert "spikeLineDrag=bi;redraw();return" in HTML  # mousedown grab (<=7px)
    # mousemove drag converts the pixel back through the gradient scale (m0.ga)
    assert "spikeHLines[spikeLineDrag]=_R*((m0.T+_ph/2-yy)/Math.max(1,_ph/2))-m0.ga.off;" in HTML
    assert "pv.toFixed(2)" not in HTML.split("spikeHLines.forEach((pv,i)=>{const yy=gaAx.yga(pv)")[1].split("});")[0]
    # left gradient-axis scroller: yellow track, orange handle, labels yellow-orange
    assert "x.strokeStyle='#facc15';x.lineWidth=4;x.beginPath();x.moveTo(9,trT);x.lineTo(9,trB)" in HTML
    assert "x.fillStyle='#ff8c1a';x.strokeStyle='#7c2d12'" in HTML  # handle
    assert "const gaLabCol=spikeMode?'#ffb020':'#ff8c1a';" in HTML  # scale numbers
    assert "gradDrag={y0:py,off0:gradView.off}" in HTML  # drag scroller up/down
    assert "gradView.off=gradDrag.off0+(gradDrag.y0-py)" in HTML
    assert "gradView.zoom=Math.max(0.15,Math.min(12,gradView.zoom*(e.deltaY>0?0.85:1.18)))" in HTML
    assert "spikeMode?T+ph/2-(((v+gradView.off)/(amax*1.1*gradView.zoom))*(ph/2)):" in HTML
    # average-gradient line is pink in spike mode
    assert "x.strokeStyle=spikeMode?'#ff4fa3':'#ff8c1a';x.lineWidth=1.8" in HTML
    assert "legendLine(spikeMode?'#ff4fa3':'#ff8c1a',spikeMode?'متوسط گرادیان MA1 اسپایک" in HTML
    # double-click on the scroller resets the gradient axis; new selection resets both
    assert "px<26){gradView={off:0,zoom:1};drawTickChart();return}" in HTML
    assert "spikeHLines=null;spikeLineDrag=null;gradDrag=null;gradView={off:0,zoom:1}" in HTML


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
    # shared left gradient scale covers both gradient series
    assert "if(spikeMode&&ga2Arr[i]!=null){const vv2=ga2Arr[i];" in HTML
    # chart lines in spike mode: MA2 purple, its average gradient green
    assert "if(spikeMode){x.strokeStyle='#c792ea'" in HTML
    assert "if(spikeMode){x.strokeStyle='#4ade80';x.lineWidth=1.8;" in HTML
    assert "MA2 اسپایک ('+spkMa2N+" in HTML
    assert "متوسط گرادیان MA2 اسپایک ('+spkGa2W+" in HTML
    # settings saved/loaded like MA1's
    assert "ma2_period:mn2,ma2_direction_lookback_ticks:gn2,ma2_grad_avg_n:ga2" in HTML
    assert "if(spk.ma2_period!=null)$('ma2NSpk').value=String(spk.ma2_period);" in HTML
    # spike MA2 is drawn (only other tabs' MA2 is suppressed); shared left
    # gradient axis is labelled for both MA1 and MA2 average gradients
    assert "MA2 تب‌های دیگر، MA3، MA4" in pane
    assert "واحدِ متوسط گرادیان MA1/MA2 اسپایک (ΔMA در " in HTML


def test_spike_settings_are_collected_and_applied():
    assert "function collectSpike(){" in HTML
    assert "core.spike_settings=collectSpike();" in HTML
    assert "const spk=s.spike_settings||null;" in HTML
    for field_id in ("maNSpk", "ctDirNSpk", "gradAvgNSpk", "ctEnabledSpk"):
        assert f"'{field_id}'" in HTML  # redraw-on-input listener list
    # switching any control tab redraws the tick chart (spike mode depends on it)
    assert "if(pickedData&&pickQuotes.length)drawTickChart();\n}});" in HTML
