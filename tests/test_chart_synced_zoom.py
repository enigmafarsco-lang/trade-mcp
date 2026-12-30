"""زوم این/اوت چارت کندلی باید هر سه نمودار را با هم زوم کند (کندل + تیک + سرعت/اندیکاتور)
و زوم عمودیِ قیمت نباید هرگز چارت را به‌هم‌ریخته (کِشیده و بی‌استفاده) بگذارد."""
from pathlib import Path

HTML = Path(__file__).resolve().parents[1].joinpath(
    "src/trade_mcp/web/candle_replay.html").read_text(encoding="utf-8")


def test_zoom_controls_exist_inside_the_chart_frame():
    assert 'id="zoomIn"' in HTML
    assert 'id="zoomOut"' in HTML
    assert 'id="zoomFit"' in HTML
    assert 'id="zoomInfo"' in HTML
    # کنترل‌ها در نوار بالای همان بخش چارت‌اند (نه روی کندل‌ها و نه جای دیگری از اپ)
    section = HTML.split('<section class="panel" id="chartSec">', 1)[1].split('<div class="chart-wrap">', 1)[0]
    assert 'id="zoomIn"' in section and 'id="zoomOut"' in section and 'id="zoomFit"' in section
    assert 'زوم' in section


def test_one_zoom_drives_candle_tick_and_speed_windows():
    body = HTML.split("async function zoomAllCharts(f,frac){", 1)[1].split("function resetSubChartZoom(", 1)[0]
    assert "view.count=newN" in body           # کندل
    assert "applySubChartsWindow(" in body     # نمودار تیک و اندیکاتور
    assert "oldSpan*f" in body                 # همان ضریب زوم برای نمودارهای پایین
    # پنجرهٔ نمودارهای پایین با همان لنگر زمانیِ زوم کندل به‌روز می‌شود
    assert "const anchorSub=insideCursor?anchorTs:(cur.a+cur.b)/2;" in body


def test_sub_chart_window_sets_tick_and_speed_views_and_redraws_all():
    body = HTML.split("function applySubChartsWindow(a,b){", 1)[1].split("async function ensureQuotesWindow", 1)[0]
    assert "tickView={a:a,b:b,lo:lo,hi:hi}" in body
    assert "speedView={a:a,b:b,lo:sLo,hi:sHi}" in body
    assert "drawTickChart();drawTickChart(true);drawSpeedChart();" in body


def test_mouse_wheel_on_candle_chart_zooms_all_charts_not_only_candles():
    wheel = HTML.split("canvas.addEventListener('wheel'", 1)[1][:2600]
    assert "zoomAllCharts(_f,_fr)" in wheel


def test_fit_button_and_last_data_button_reset_all_charts():
    body = HTML.split("function resetAllChartZoom(){", 1)[1].split("function syncCandleChartToWindow", 1)[0]
    assert "view.vLo=null;view.vHi=null;" in body
    assert "resetSubChartZoom();" in body
    # دکمهٔ «آخر داده» هم زوم نمودارهای پایین را پاک می‌کند
    assert "if(typeof resetSubChartZoom==='function')resetSubChartZoom()" in HTML


def test_vertical_price_zoom_is_bounded_so_candles_cannot_look_wrecked():
    # زوم عمودی فقط «زوم این» است: بازهٔ محور هرگز از بازهٔ خودکار بزرگ‌تر نمی‌شود
    # (یعنی هیچ‌وقت کندل‌ها به گوشهٔ چارت رانده نمی‌شوند) و حداکثر ۴ برابر زوم این می‌شود.
    assert "if(_vs>=_as*0.25&&_vs<=_as*1.06){lo=view.vLo;hi=view.vHi}else{view.vLo=null;view.vHi=null}" in HTML
    assert "if(!(_newSpan>=_autoSpan*0.25&&_newSpan<=_autoSpan*1.02)){return}" in HTML


def test_price_scale_is_robust_against_outlier_bars():
    # بازهٔ خودکار از صدک‌های ۰٫۲٪/۹۹٫۸٪ ساخته می‌شود و برای هر (start,count) کش می‌شود
    assert "function chartBarsScale(s,n){" in HTML
    assert "let lo=q(lows,0.002),hi=q(highs,0.998);" in HTML
    assert "const _sc=chartBarsScale(s,n);let lo=_sc.lo,hi=_sc.hi;" in HTML
    # خطوط روی کندل (اورلی اسکالپ) هم باید از همان مقیاس استفاده کنند وگرنه از کندل جدا می‌افتند
    assert "const _osc=chartBarsScale(s,n);let lo=_osc.lo,hi=_osc.hi;" in HTML


def test_dense_candles_are_downsampled_per_pixel_column():
    # زیر ۱٫۲۵ پیکسل برای هر کندل، هر ستون پیکسل یک کندل تجمیعی می‌شود (بدون دیوارِ رنگی)
    assert "if(slot<1.25){const cols=new Map();" in HTML
    assert "for(const [px,g] of cols){ctx.strokeStyle=g.col;" in HTML


def test_candles_are_clipped_to_the_plot_area():
    assert "ctx.save();ctx.beginPath();ctx.rect(L,T,pw,ph);ctx.clip();" in HTML


def test_data_seams_are_discreet_not_bright_full_height_lines():
    # درزهای داده (شکاف بین فایل‌های روزانه) دیگر خطِ قرمزِ ضخیم تمام‌قد نیستند
    assert "ctx.strokeStyle='rgba(255,45,61,.28)'" in HTML
    assert "ctx.strokeStyle='#ff2d3d'" not in HTML


def test_resize_uses_live_device_pixel_ratio():
    assert "const _d=Math.max(1,window.devicePixelRatio||1);" in HTML
    assert "ctx.setTransform(_d,0,0,_d,0,0);" in HTML


def test_keyboard_zoom_shortcuts():
    assert "if(e.key==='+'||e.key==='='){e.preventDefault();zoomAllCharts(0.8)}" in HTML
    assert "else if(e.key==='-')" not in HTML  # از الگوی '-'||'_' استفاده شده
    assert "else if(e.key==='-'||e.key==='_'){e.preventDefault();zoomAllCharts(1.25)}" in HTML
