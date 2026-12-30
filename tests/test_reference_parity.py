"""قفلِ برابری با مرجع `arena/a0242b7b-trade-mcp` (کامیت `fb1dd9c`).

این شاخه فقط باید در دو چیز با مرجع فرق کند:
  ۱) پنجرهٔ ذخیره/بازیابی ستینگ (فایل‌گشتی داخلی، اندپوینت‌های `/api/settings/*`)
  ۲) زوم این/اوت هم‌زمانِ چارت (خواستهٔ کاربر) + نگهبانِ زوم عمودی

هر تغییر ناخواسته در **موتور** یا **تنظیمات** (پارامترها، پیش‌فرض‌ها، تابع‌های
جمع‌آوری/اعمال ستینگ و اجرای موتور) این تست را قرمز می‌کند.

اگر عمداً چیزی را عوض کردید و مطمئنید مرجع هم باید همان شود، مقدارهای ثابت
`ENGINE_SHA256` / `FUNC_DIGESTS` / `CONTROL_FINGERPRINT` را به‌روزرسانی کنید و در
پیام کامیت دلیلش را بنویسید. بازتولید اعداد مرجع:
`bash scripts/check_parity_with_reference.sh`
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "src/trade_mcp/web/candle_replay.html").read_text(encoding="utf-8")
ENGINE = (ROOT / "src/trade_mcp/scalp_motor.py").read_bytes()

# --- مقادیر مرجع (شاخهٔ arena/a0242b7b-trade-mcp @ fb1dd9c) -----------------
ENGINE_SHA256 = "0c63c0b1b7b71344077d584e7758becc8eff4a37d5f2d1c1cd423cdb6c6c5d24"

# تابع‌هایی که ستینگ را می‌خوانند/اعمال می‌کنند یا موتور را اجرا و رندر می‌کنند
FUNC_DIGESTS = {
    "scRun": "b83d49a8bb86f655",
    "scTickSync": "a5d6365c96ecc6c7",
    "scRender": "25c2b6a1e59acb9b",
    "bindUI": "0485db9c47f462ef",
    "applySettings": "fee6ba7319233c47",
    "settings": "5f2e540d9ca90a4f",
    "drawSubCharts": "d46de886c1dd64ab",
    "scalpToCandleChart": "8e43c6412f465858",
    "scSelectTrade": "659a49cd50c6936c",
}

# اثر انگشتِ «شناسه|نوع|type|value|checked» همهٔ کنترل‌های فرم، به‌ترتیب مرتب،
# بدون سه فیلد پنجرهٔ ستینگ (setPath/setName/setAllFiles) — یعنی دقیقاً همان ۲۸۷ کنترل مرجع.
CONTROL_FINGERPRINT_REFERENCE = "94f84eee8faceaeaa5b104d4cb80ada82ac69be167fa037b44ffa76c98c33b1b"
REFERENCE_CONTROL_COUNT = 287
SETTINGS_DIALOG_CONTROLS = {"setPath", "setName", "setAllFiles"}

# اثر انگشتِ کل کنترل‌ها (مرجع + استثناهای مجاز) برای اینکه هیچ کنترل/پیش‌فرض دیگری عوض نشود.
CONTROL_FINGERPRINT_FULL = "a4132d30584ee07eedd0f26352f19071e6704f5dea5af8a37b0768e232ead60a"


def _function_body(source: str, name: str) -> str:
    match = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", source)
    assert match, f"تابع {name} پیدا نشد"
    start = source.index("{", match.end() - 1)
    depth = 0
    for index in range(start, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[match.start():index + 1]
    raise AssertionError(f"بدنهٔ تابع {name} بسته نشد")


def _controls(source: str) -> list[str]:
    items = []
    for match in re.finditer(r"<(input|select|textarea)\b([^>]*)>", source):
        tag, attrs = match.group(1), match.group(2)
        ident = re.search(r'id="([^"]+)"', attrs)
        if not ident:
            continue
        kind = re.search(r'type="([^"]*)"', attrs)
        value = re.search(r'value="([^"]*)"', attrs)
        items.append("|".join([
            ident.group(1),
            tag,
            kind.group(1) if kind else "",
            value.group(1) if value else "",
            "c" if "checked" in attrs else "",
        ]))
    return sorted(items)


def _fingerprint(items: list[str]) -> str:
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode()).hexdigest()


def test_engine_file_is_identical_to_reference():
    digest = hashlib.sha256(ENGINE).hexdigest()
    assert digest == ENGINE_SHA256, (
        "موتور اسکالپ (scalp_motor.py) با مرجع arena/a0242b7b فرق کرده است؛ "
        f"digest فعلی {digest}"
    )


def test_settings_and_engine_functions_are_identical_to_reference():
    for name, expected in FUNC_DIGESTS.items():
        digest = hashlib.sha256(_function_body(HTML, name).encode()).hexdigest()[:16]
        assert digest == expected, (
            f"تابع {name} (ستینگ/موتور) با مرجع فرق کرده است: {digest} ≠ {expected}"
        )


def test_reference_form_controls_and_defaults_are_untouched():
    controls = [item for item in _controls(HTML) if item.split("|", 1)[0] not in SETTINGS_DIALOG_CONTROLS]
    assert len(controls) == REFERENCE_CONTROL_COUNT, (
        f"تعداد کنترل‌های مرجع عوض شده: {len(controls)} ≠ {REFERENCE_CONTROL_COUNT}"
    )
    assert _fingerprint(controls) == CONTROL_FINGERPRINT_REFERENCE, (
        "شناسه یا پیش‌فرض یکی از فیلدهای فرم (تنظیمات) با مرجع فرق کرده است"
    )


def test_full_control_set_matches_pinned_snapshot():
    digest = _fingerprint(_controls(HTML))
    assert digest == CONTROL_FINGERPRINT_FULL, (
        "مجموعهٔ کنترل‌های فرم عوض شده (کنترل اضافه/حذف یا تغییر پیش‌فرض). "
        f"digest فعلی {digest}"
    )
