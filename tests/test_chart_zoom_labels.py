"""زوم و برچسبِ چارت‌ها (R45).

- Ctrl+چرخ ماوس فقط همان چارتِ زیر موس را زوم می‌کند (نه چارت کندل را با تیک با هم).
- همهٔ سری‌های یک چارت (کندل + EMA آبی + EMA قرمز) با همان زوم مشترک جابه‌جا می‌شوند.
- زوم عمودی در هر دو چارت (کندلی و تیک) کار می‌کند.
- یک معامله فقط یک خط می‌گیرد و برچسب‌های سود/زیان روی هم نوشته نمی‌شوند.
"""

from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "src/trade_mcp/web/candle_replay.html").read_text(encoding="utf-8")


def test_ctrl_wheel_on_tick_does_not_zoom_the_candle_chart() -> None:
    assert "syncZoomAll(f);return" not in HTML
    # در هندلر نوارهای تیک، بعد از شاخهٔ Ctrl هیچ فراخوانی هم‌زمان‌ساز باقی نمانده
    i = HTML.index("cv.addEventListener('wheel'")
    seg = HTML[i:i + 2600]
    assert "syncZoomAll" not in seg
    assert "// هیچ چارت دیگری با Ctrl زوم نمی‌شود" in seg


def test_candle_chart_has_its_own_ctrl_and_vertical_zoom() -> None:
    i = HTML.index("// ---- چارت کندلی: زوم مخصوصِ همین چارت")
    seg = HTML[i:i + 2400]
    assert "e.ctrlKey||e.metaKey" in seg and "view.count=nw" in seg          # زوم زمانی همین چارت
    assert "view.ylo=atPrice-(atPrice-cur.lo)*f" in seg                     # زوم عمودی همین چارت
    assert "view.ylo=view.yhi=null" in seg                                  # برگشت به مقیاس خودکار
    # زوم عمودی برای چارت تیک هم هست (بدون Ctrl)
    assert "setV({...vy,lo:cy+(vy.lo-cy)*f,hi:cy+(vy.hi-cy)*f})" in HTML


def test_vertical_zoom_is_applied_in_the_candle_paint() -> None:
    assert "if(Number.isFinite(view.ylo)&&Number.isFinite(view.yhi)&&view.yhi>view.ylo){lo=view.ylo;hi=view.yhi}" in HTML


def test_one_line_per_trade_and_no_overlapping_labels() -> None:
    # R54: هر معامله فقط یک خط خط‌چین — تک‌نسخه در draw() (با نگاشت زمانی) و بدون تکرار در overlay
    assert "const _drawnTrades=new Set();" in HTML
    assert "if(_drawnTrades.has(_tk))continue;_drawnTrades.add(_tk);" in HTML
    sm = HTML[HTML.index("function scTradeMarks("):]
    sm = sm[:sm.index("\nfunction ")]
    assert "const _seen=new Set();" not in sm, "overlay نباید نسخهٔ دوم خط ورود→خروج را بکشد"
    assert "moveTo(px,py)" not in sm
    assert "const _tseen=new Set();" in HTML
    assert "function labFits(ctx,x,y,text,align)" in HTML
    assert "function _labReset(){_labBoxes=[]}" in HTML
    # برچسب‌های دلاری تیک فقط در صورت جای خالی کشیده می‌شوند و اول انتخاب‌شده
    assert "_labQueue" in HTML and "ctx._selLab" in HTML
    assert "if(labFits(x,_l[0],_l[1],_l[2],'center'))x.fillText(_l[2],_l[0],_l[1])" in HTML
