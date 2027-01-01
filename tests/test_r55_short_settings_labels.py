# -*- coding: utf-8 -*-
"""R55 — برچسب ستینگ فقط «نامِ کوتاه» است، توضیح جدا (hover + کلیک).

قاعدهٔ کاربر:
    برچسبِ دیده‌شده: «۱۷ · برگشت رنگ «واقعی»»
    توضیح:            «فقط وقتی دو خط از هم جدا باشند (نه بوسهٔ خطوط)»
و این برای **همهٔ** ستینگ‌های موتور اسکالپ، نه بخشی از آن‌ها.

همچنین: زدن کلید «تکی» یا «سبدی» باید ستینگ همان مدل معاملات را در پنل بنشاند،
یعنی هر تب بستهٔ کاملِ خودش (بلوک مشترک + بلوک موتور سبد) را نگه دارد.
"""
import os
import re

HTML_PATH = os.path.join(os.path.dirname(__file__), "..", "src", "trade_mcp", "web", "candle_replay.html")
with open(HTML_PATH, encoding="utf-8") as fh:
    HTML = fh.read()

A = HTML.index('id="paneScalp"')
B = HTML.index('<section id="scalpWs"')
PANE = HTML[A:B]

PAIR = re.compile(r'<span([^>]*)>((?:(?!</span>).)*?)</span>\s*<(?P<tag>input|select)\b[^>]*id="(?P<id>[^"]+)"[^>]*>', re.S)
PAIRS = [(m.group("id"), m.group(1), re.sub(r"<[^>]+>", "", m.group(2)).strip()) for m in PAIR.finditer(PANE)]
TIPS = dict((m.group("id"), m.group(1)) for m in re.finditer(
    r'<span([^>]*data-tip="[^"]*"[^>]*)>\s*(?:(?!</span>).)*?</span>\s*<(?:input|select)\b[^>]*id="([^"]+)"', PANE, re.S)
) if False else None


def _tip(attrs):
    m = re.search(r'data-tip="([^"]*)"', attrs)
    return m.group(1) if m else ""


def test_build_is_r56():
    assert "const PAGE_BUILD='R62';" in HTML


def test_the_whole_settings_pane_is_covered_by_short_labels():
    # ۲۷۲ کنترل در پنل ستینگ؛ همه باید برچسب داشته باشند و تقریباً همه توضیح جدا
    assert len(PAIRS) >= 265, len(PAIRS)
    with_tip = [p for p in PAIRS if _tip(p[1])]
    assert len(with_tip) >= 215, len(with_tip)
    # آن‌هایی که توضیح جدا ندارند باید برچسبِ خودشان همین‌قدر کوتاه باشد (نه جملهٔ توضیحی)
    long_without_tip = [(p[0], p[2]) for p in PAIRS if not _tip(p[1]) and len(re.sub(r"\s+", " ", p[2])) > 26]
    assert not long_without_tip, long_without_tip


def test_no_label_carries_its_own_explanation():
    """هیچ برچسبی «— توضیح»، «= …» یا «… خاموش» را در خودش ندارد — این‌ها در data-tip هستند."""
    bad = []
    for eid, attrs, title in PAIRS:
        plain = re.sub(r"\s+", " ", title)
        if "—" in plain or "–" in plain:
            bad.append((eid, plain))
        elif " = " in plain or "خاموش" in plain:
            bad.append((eid, plain))
    assert not bad, bad[:10]


def test_labels_are_short():
    long = [(eid, t) for eid, a, t in PAIRS if len(re.sub(r"\s+", " ", t)) > 58]
    assert not long, long


def test_the_users_own_example_is_wired_the_way_he_asked():
    """۱۷ · برگشت رنگ «واقعی» در برچسب، توضیحش در data-tip."""
    m = re.search(r'<span([^>]*)>([^<]*)</span>\s*<input id="scExitColourGap"', PANE)
    assert m, "scExitColourGap label missing"
    assert "برگشت رنگ «واقعی»" in m.group(2)
    assert "نه بوسهٔ خطوط" in _tip(m.group(1))
    assert "دو خط از هم جدا" in _tip(m.group(1))


def test_rr_target_label_is_not_cut_at_the_colon():
    m = re.search(r'<span([^>]*)>([^<]*)</span>\s*<input id="scExitTarget"', PANE)
    assert m, "scExitTarget label missing"
    assert re.sub(r"\s+", " ", m.group(2)).strip().endswith("هدف R:R"), m.group(2)
    assert "نسبت سود/ریسک" in _tip(m.group(1))


def test_lot_label_keeps_its_live_value_element():
    m = re.search(r'<span([^>]*data-tip="[^"]*"[^>]*)>(.*?)</span>\s*<input id="scLot"', PANE, re.S)
    assert m, "scLot label missing"
    assert 'id="scLotUsd"' in m.group(2), "نمایشِ زندهٔ ارزش هر ۱ دلار از برچسب حذف شده"
    assert "حجم لات" in m.group(2)
    assert HTML.count("scLotUsd") >= 2, "ارتباط زندهٔ مقدار با لات در JS قطع شده"


def test_help_popup_prefers_the_tip_text_and_hover_shows_it():
    help_src = HTML[HTML.index("function scHelpInit(){"):HTML.index("function scWireTabs(){")]
    assert "host.dataset.tip" in help_src
    # تیپ بلند بر دیکشنری مقدم است (متنِ خودِ کاربر)
    assert "tip.length>=12" in help_src
    # هاور روی خودِ برچسب هم توضیح را نشان می‌دهد، نه فقط دکمهٔ «؟»
    assert "host.onmouseenter" in help_src
    assert "#paneScalp span[data-tip]" in HTML


def test_every_tab_keeps_its_own_full_settings_bundle():
    """تکی = ستینگ تکی، سبدی = ستینگ سبدی؛ هر کدام هم بلوک مشترک هم بلوک موتور سبد."""
    assert "function scCfgParts(v)" in HTML
    snap = HTML[HTML.index("function scSnapCfg()"):HTML.index("function scCfgEnsure()")]
    assert "shared:" in snap and "basket:" in snap
    load = HTML[HTML.index("function scCfgLoad("):HTML.index("function scCfgLoad(") + 400]
    assert "basket:p.basket" in load  # بلوک سبد هم با سوییچ تب برمی‌گردد
    run = HTML[HTML.index("function scRun("):HTML.index("function scRun(") + 3200]
    assert "_pb=scCfgParts(_c.basket)" in run
    # تبِ فعال با DOM همین لحظه اجرا می‌شود (نه عکس‌برداری کهنه)، تبِ دیگر با بستهٔ خودش
    assert "try{scCfgStore()}catch(e){}" in run
    assert "_basketMode?(_ps.shared||_now):_now" in run
    assert "_basketMode?basketPayload():(_pb.basket||basketPayload())" in run
