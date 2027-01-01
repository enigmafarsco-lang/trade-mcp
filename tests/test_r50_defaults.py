"""R50 — پیش‌فرض‌های فرم اسکالپ باید همان ستینگ اندازه‌گیری‌شدهٔ مرجع باشند.

باگ اصلی: HTML پیش‌فرض‌های قدیمی (sl 6، rr 2، lot 0.01، ma1/h1 خاموش، خروج = برگشت
علامت گرادیان، زوج دم خاموش، clear_bars 2) را داشت و چون صفحه هیچ چیزی را در
localStorage نگه نمی‌دارد، هر بار باز شدن اپ اجرایی می‌داد که با هیچ‌کدام از
جدول‌های اندازه‌گیری‌شده یکی نبود. این تست همان نگاشت `settingsPayload()` در
مرورگر را در پایتون تکرار می‌کند و مقدار هر فیلد را با فایل مرجع مقایسه می‌کند.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "src" / "trade_mcp" / "web" / "candle_replay.html"
REF_DEFAULTS = ROOT / "docs" / "reference" / "form-defaults-r50.json"
REF_USER = ROOT / "docs" / "reference" / "candle-settings-2026-12-31-194145.json"

_EXIT_IDS = {
    "scExitColour": "colour",
    "scExitClose": "close",
    "scExitStop": "stop",
    "scExitTickG1Flip": "tick_grad1_flip",
    "scExitTickG2Flip": "tick_grad2_flip",
    "scExitTickG1Sign": "tick_grad1_sign",
    "scExitTickCross": "tick_ma_cross",
    "scExitEmaG1Flip": "ema_grad1_flip",
    "scExitEmaG2Flip": "ema_grad2_flip",
    "scExitEmaG1Sign": "ema_grad1_sign",
    "scExitEmaCross": "ema_cross",
    "scExitEma1Turn": "ema1_turn",
    "scExitEma2Turn": "ema2_turn",
    "scExitTickM1Turn": "tick_ma1_turn",
    "scExitTickM2Turn": "tick_ma2_turn",
    "scExitTarget": "target",
    "scExitColourGap": "colour_gap",
}


def _form_fields(html: str) -> dict[str, object]:
    """id → مقدار پیش‌فرض (checkbox ⇒ bool، select ⇒ گزینهٔ selected، input ⇒ value)."""
    fields: dict[str, object] = {}
    for m in re.finditer(r'<input id="(sc[A-Za-z0-9]+|maNSpk|ma2NSpk|ctDirNSpk|ctDirN2Spk|gradAvgNSpk|gradAvgN2Spk)"([^>]*)>', html):
        ident, attrs = m.group(1), m.group(2)
        if 'type="checkbox"' in attrs:
            fields[ident] = "checked" in attrs.replace('type="checkbox"', "")
            continue
        v = re.search(r'value="([^"]*)"', attrs)
        fields[ident] = v.group(1) if v else ""
    for m in re.finditer(r'<select id="(sc[A-Za-z0-9]+)">(.*?)</select>', html, re.S):
        ident, body = m.group(1), m.group(2)
        chosen = None
        for opt in re.finditer(r'<option value="([^"]*)"([^>]*)>', body):
            if "selected" in opt.group(2):
                chosen = opt.group(1)
                break
        if chosen is None:
            first = re.search(r'<option value="([^"]*)"', body)
            chosen = first.group(1) if first else ""
        fields[ident] = chosen
    return fields


def form_default_payload(html: str) -> dict[str, object]:
    """همان `settingsPayload()` صفحه، فقط در پایتون."""
    f = _form_fields(html)

    def sval(ident: str):
        return f.get(ident)

    def num(ident: str, default: float) -> float:
        try:
            return float(str(f.get(ident)))
        except (TypeError, ValueError):
            return default

    lot = max(0.01, num("scLot", 0.01))
    # scSyncLot در صفحه: usd_per_price_unit = lot × 100 (فیلد readonly است)
    usd = round(lot * 100 * 100) / 100
    return {
        "seconds": int(num("scSeconds", 120)),
        "ema_fast": num("scEmaFast", 10),
        "ema_slow": num("scEmaSlow", 20),
        "touch_mode": sval("scTouch"),
        "pullbacks_needed": num("scPb", 1),
        "tangle_atr": num("scTangle", 0.1),
        "tangle_lookback": num("scTangleLb", 12),
        "min_gap_atr": num("scMinGap", 0),
        "cross_lookback": num("scCrossLb", 2),
        "entry_mode": sval("scEntry"),
        "gap_abs": num("scGapAbs", 0.6),
        "gap_atr": num("scGapAtr", 0),
        "min_gap_abs": num("scMinGapAbs", 0.5),
        "require_pullback": bool(sval("scPull")),
        "max_dist_abs": num("scMaxDist", 0),
        "ma1_filter": bool(sval("scMa1")),
        "ma1_n": num("scMa1N", 2000),
        "ma1_slope_bars": num("scMa1Slope", 1),
        "h1_filter": bool(sval("scH1")),
        "h1_mode": str(sval("scH1Mode") or "aligned"),
        "h1_ema": num("scH1Ema", 20),
        "h1_slope_bars": num("scH1Slope", 3),
        "one_per_leg": bool(sval("scOneLeg")),
        "gap_avg_bars": num("scGapAvg", 5),
        "gap_above_avg": bool(sval("scGapUp")),
        "gap_rising": False,
        "clear_bars": num("scClear", 2),
        "sl_atr": num("scSl", 6),
        "sl_abs": num("scSlAbs", 0),
        "rr": num("scRr", 2),
        "exit_mode": "colour",
        "lot": lot,
        "usd_per_price_unit": usd,
        "tp_usd": num("scTpUsd", 0),
        "tp_ladder_step": num("scTpLadderStep", 0),
        "tp_ladder_avg_bars": num("scTpLadderAvg", 1),
        "tick_exits": bool(sval("scTickExits")),
        "tp_net_usd": num("scTpNetUsd", 0),
        "tp_move_usd": num("scTpMoveUsd", 0),
        "commission_usd": num("scCommission", 0),
        "reentry_lock": bool(sval("scReentryLock")),
        "reentry_wait_bars": num("scReentryWait", 0),
        "exit_modes": [k for i, k in _EXIT_IDS.items() if sval(i)],
        "tick_ma1_n": num("maNSpk", 20),
        "tick_g1_n": num("ctDirNSpk", 4),
        "tick_g1_avg_n": num("gradAvgNSpk", 50),
        "tick_ma2_n": num("ma2NSpk", 1000),
        "tick_g2_n": num("ctDirN2Spk", 4),
        "tick_g2_avg_n": num("gradAvgN2Spk", 1000),
        "colour_min_atr": num("scColorMinAtr", 0.5),
        "spread_mode": sval("scSpread"),
        "flat_spread": num("scFlat", 0.25),
        "block_rollover": bool(sval("scRoll")),
        "tail_pair": {
            "on": bool(sval("scTailPair")),
            "lot_add": num("scTailLotAdd", 0.015),
            "keep_engine_exit": True if sval("scTailKeepExit") is None else bool(sval("scTailKeepExit")),
        },
        "grad_n": num("ctDirNSpk", 4),
        "grad_avg_n": num("gradAvgNSpk", 50),
        "grad_sum_n": num("gradAvgNSpk", 50),
    }


def _norm(v):
    """۹ و ۹.۰ در JSON یکی‌اند؛ مقایسه را عددی/ساختاری یکدست می‌کند."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    return v


@pytest.fixture(scope="module")
def payload() -> dict[str, object]:
    return form_default_payload(HTML.read_text(encoding="utf-8"))


def test_form_defaults_match_measured_reference(payload):
    """هر فیلدی که فرم به سرور می‌فرستد باید همان مقدار فایل مرجع R50 باشد."""
    ref = json.loads(REF_DEFAULTS.read_text(encoding="utf-8"))["scalp"]
    diffs = {
        k: (payload.get(k), ref.get(k))
        for k in ref
        if k in payload and _norm(payload[k]) != _norm(ref[k])
    }
    assert not diffs, f"پیش‌فرض فرم با ستینگ مرجع یکی نیست: {diffs}"
    missing = [k for k in ref if k not in payload]
    assert not missing, f"این کلیدها اصلاً در فرم نیستند: {missing}"


def test_reference_only_differs_from_user_file_in_clear_bars():
    """فایل مرجع کارفرما دست‌نخورده می‌ماند؛ تنها تصمیم R50 = clear_bars ۴ → ۰."""
    user = json.loads(REF_USER.read_text(encoding="utf-8"))["scalp"]
    app = json.loads(REF_DEFAULTS.read_text(encoding="utf-8"))["scalp"]
    assert user["clear_bars"] == 4 and app["clear_bars"] == 0
    # فایل کارفرما پیش از R49 ذخیره شده و keep_engine_exit ندارد ⇒ پیش‌فرضش True است
    user = json.loads(json.dumps(user))
    user["tail_pair"].setdefault("keep_engine_exit", True)
    diff = {k for k in user if _norm(user[k]) != _norm(app[k])}
    assert diff == {"clear_bars"}, diff


def test_form_default_run_equals_reference_run():
    """اجرای پیلود استخراج‌شده از فرم = اجرای همان پیلود فایل مرجع (روی کندل مصنوعی)."""
    from trade_mcp import scalp_motor as sm

    payload = form_default_payload(HTML.read_text(encoding="utf-8"))
    ref = json.loads(REF_DEFAULTS.read_text(encoding="utf-8"))["scalp"]
    assert _norm(payload) == _norm({k: ref[k] for k in payload})
    # اطمینان از اینکه پیلود واقعاً اجرا می‌شود و parse_opts آن را می‌پذیرد
    opts = sm.parse_opts(payload)
    assert opts.clear_bars == 0 and opts.ma1_filter and opts.h1_filter
    assert list(opts.exit_modes) == ["stop", "target"]
    assert payload["tail_pair"] == {"on": True, "lot_add": 0.1, "keep_engine_exit": True}


def test_default_single_button_restores_measured_exits():
    """دکمهٔ «پیش‌فرض تکی» نباید به ترکیب قدیمی R38 (فقط برگشت علامت گرادیان) برگردد."""
    html = HTML.read_text(encoding="utf-8")
    m = re.search(r"const SC_R38=\{(.*?)\};", html, re.S)
    assert m, "SC_R38 پیدا نشد"
    body = m.group(1)
    assert "scExitStop" in body and "scExitTarget" in body
    assert "scExitEmaG1Sign" not in body
    assert re.search(r"el\.checked=SC_R38\.exits\.includes\(el\.id\)", html)


def test_page_build_stamp_matches_engine_build():
    """مهر نسخهٔ صفحه باید با مهر موتور یکی باشد، وگرنه هشدار قرمز «سرور از این کد نیست» می‌آید."""
    from trade_mcp import scalp_motor as sm

    html = HTML.read_text(encoding="utf-8")
    m = re.search(r"const PAGE_BUILD='([^']+)';", html)
    assert m and m.group(1) == sm.BUILD, (m and m.group(1), sm.BUILD)
