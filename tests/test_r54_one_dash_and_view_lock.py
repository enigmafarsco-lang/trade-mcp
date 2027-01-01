"""R54 — دو ایراد اپراتور:

۱) «برای یک معامله دو خط خط‌چین روی چارت کندلی کشیده می‌شود» — باید یک خط باشد.
۲) «با تغییر هیچ ستینگی زوم نمودار تیک ثانیه نباید عوض شود» — نما فقط با خودِ کاربر عوض می‌شود.
"""
from __future__ import annotations

import re
from pathlib import Path

HTML = (Path(__file__).resolve().parents[1] / "src/trade_mcp/web/candle_replay.html").read_text(encoding="utf-8")


def _fn(name: str) -> str:
    """بدنهٔ یک تابع را از «function name(» تا تابع بعدی برمی‌گرداند."""
    i = HTML.index("function " + name + "(")
    rest = HTML[i:]
    nxt = rest.find("\nfunction ")
    return rest[:nxt] if nxt > 0 else rest


# ------------------------------------------------------------------ ۱) یک خط برای هر معامله
def test_trade_connector_is_drawn_once_in_the_candle_chart_only() -> None:
    sm = _fn("scTradeMarks")
    assert "moveTo(px,py)" not in sm, "خط ورود→خروج نباید در overlay هم کشیده شود"
    assert "const _seen=new Set();" not in sm
    body = _fn("draw")
    assert "ctx.moveTo(entryX,entryY);ctx.lineTo(exitX,exitY);ctx.stroke();" in body
    # همان خط در حلقهٔ معامله‌ها یک‌بار است؛ نسخهٔ دوم فقط برای «معاملهٔ فرزندِ انتخاب‌شده» است
    assert HTML.count("ctx.moveTo(entryX,entryY);ctx.lineTo(exitX,exitY);ctx.stroke();") == 2
    child = HTML[HTML.index("if(selectedChildTrade>=0&&childTrades"):]
    child = child[:child.index("const pd=selectionDrag")]
    assert "ctx.moveTo(entryX,entryY);ctx.lineTo(exitX,exitY);ctx.stroke();" in child
    # و شمارش تک‌نسخه‌سازی در همان حلقه
    assert "const _drawnTrades=new Set();" in body
    assert "if(_drawnTrades.has(_tk))continue;_drawnTrades.add(_tk);" in body


def test_overlay_does_not_draw_legs_or_duplicate_basket_connectors() -> None:
    sm = _fn("scTradeMarks")
    assert "for(const lg of legs){" not in sm
    assert "ctx.moveTo(x0,y(b.entry));ctx.lineTo(x1,y(b.exit_px));ctx.stroke();" not in sm
    assert "window.__basketLegs" not in HTML
    # The single connector remains in the main draw path.
    assert "ctx.moveTo(entryX,entryY);ctx.lineTo(exitX,exitY);ctx.stroke();" in HTML


# ------------------------------------------------ ۲) قفل نمای نمودار تیک/سرعت
def test_view_lock_api_exists_and_is_applied_before_every_paint() -> None:
    assert "let scViewLock=null;" in HTML
    for fn in ("scLockViews", "scLockFromNow", "scUnlockViews"):
        assert "function " + fn + "(" in HTML, fn
    tick = _fn("drawTickChart")
    assert tick.index("scLockViews();") < tick.index("const v=tickView||")
    speed = _fn("drawSpeedChart")
    assert "scLockViews();" in speed


def test_only_user_actions_may_change_the_tick_view() -> None:
    # نقطه‌های مجازِ نوشتن روی tickView
    allowed = {"scLockViews", "scLockFromNow", "setV", "subInteract", "syncZoomAll",
               "zoomTickChartTo", "drawSubCharts", "scRun"}
    for m in re.finditer(r"\btickView\s*=(?!=)", HTML):
        head = HTML[:m.start()]
        fns = re.findall(r"function\s+([A-Za-z_$][\w$]*)\s*\(", head)
        owner = fns[-1] if fns else "?"
        assert owner in allowed, f"نوشتن روی tickView از داخل {owner} مجاز نیست"
    # reset ها فقط از مسیرهای صریح کاربر
    assert "if(!keepViews){scUnlockViews();tickView=null;" in HTML
    assert "$('resetSubZoom').onclick=()=>{scUnlockViews();" in HTML
    assert "scUnlockViews();                       // R54: انتخاب بازهٔ تازه" in HTML
    assert HTML.count("tickView=null") == 2          # تعریف + ریست صریح


def test_every_user_zoom_and_pan_locks_the_view() -> None:
    assert "setV=v=>{if(which==='tick')tickView=v;else speedView=v;scLockFromNow();};" in HTML
    assert "tickView=zoomT(tickView);speedView=zoomT(speedView);scLockFromNow();" in HTML
    z = _fn("zoomTickChartTo")
    assert "tickView={a:a,b:b,lo:lo-padP,hi:hi+padP};" in z and "scLockFromNow();" in z


def test_settings_run_path_cannot_reset_the_tick_view() -> None:
    sync = _fn("scTickSync")
    assert sync.index("scLockViews();") < sync.index("if(tickView)")
    # مسیر اجرای خودکار ستینگ‌ها (scAutoRun → scRun) هیچ reset مستقیمی ندارد
    run = _fn("scRun")
    assert "tickView=null" not in run
    assert "_zoomLock.tv?Object.assign({},_zoomLock.tv):tickView" in run
    autorun = HTML[HTML.index("const scAutoRun="):HTML.index("const scAutoRun=") + 200]
    assert "scRun()" in autorun and "tickView" not in autorun
