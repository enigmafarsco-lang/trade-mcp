#!/usr/bin/env bash
# بازرسی برابری این شاخه با شاخهٔ مرجع (پیش‌فرض: arena/a0242b7b-trade-mcp @ fb1dd9c)
#
#   bash scripts/check_parity_with_reference.sh
#   REF=origin/arena/0c39abab-trade-mcp bash scripts/check_parity_with_reference.sh
#
# قاعده: موتور (scalp_motor.py) و تنظیمات (فیلدها، پیش‌فرض‌ها و تابع‌های ستینگ/اجرا)
# باید بیت‌به‌بیت همان مرجع باشند. تنها استثناها:
#   - پنجرهٔ ذخیره/بازیابی ستینگ (setPath / setName / setAllFiles + اندپوینت‌های /api/settings/*)
#   - زوم این/اوت هم‌زمانِ چارت (zoomIn / zoomOut / zoomFit / zoomInfo) و نگهبان زوم عمودی
set -u
cd "$(dirname "$0")/.." || exit 1
REF="${REF:-origin/arena/a0242b7b-trade-mcp}"
REF_SHA_EXPECTED="${REF_SHA_EXPECTED:-fb1dd9c}"

if ! git rev-parse --verify -q "$REF" >/dev/null; then
  echo "مرجع $REF در مخزن نیست؛ در حال گرفتن از origin…"
  git fetch -q origin "${REF#origin/}" || { echo "دریافت $REF ناموفق بود"; exit 2; }
fi
REF_SHA=$(git rev-parse --short "$REF")
echo "مرجع: $REF ($REF_SHA)  |  شاخهٔ فعلی: $(git rev-parse --abbrev-ref HEAD) ($(git rev-parse --short HEAD))"
if [ "$REF_SHA" != "$REF_SHA_EXPECTED" ]; then
  echo "هشدار: مرجع همان $REF_SHA_EXPECTED نیست (الان $REF_SHA) — تست‌های parity روی fb1dd9c قفل شده‌اند."
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
git show "$REF:src/trade_mcp/web/candle_replay.html" > "$TMP/ref.html"
git show "$REF:src/trade_mcp/scalp_motor.py" > "$TMP/ref_engine.py"

echo
echo "— فایل‌های تغییرکردهٔ src/ و scripts/ نسبت به مرجع —"
git diff --stat "$REF" HEAD -- src scripts | tail -20

echo
"$(command -v python3)" - "$TMP/ref.html" "$TMP/ref_engine.py" <<'PY'
import hashlib, json, re, sys
from pathlib import Path

ref_html = Path(sys.argv[1]).read_text(encoding="utf-8")
ref_engine = Path(sys.argv[2]).read_bytes()
cur_html = Path("src/trade_mcp/web/candle_replay.html").read_text(encoding="utf-8")
cur_engine = Path("src/trade_mcp/scalp_motor.py").read_bytes()

# استثناهای مجاز
ALLOWED_DIFF_FUNCS = {"draw", "resize", "scalpOverlay", "toggleCtFieldsSpk"}
SETTINGS_DIALOG_CONTROLS = {"setPath", "setName", "setAllFiles"}
ZOOM_CONTROLS = {"zoomIn", "zoomOut", "zoomFit", "zoomInfo"}
PARITY_FUNCS = ["scRun", "scTickSync", "scRender", "bindUI", "applySettings",
                "settings", "drawSubCharts", "scalpToCandleChart", "scSelectTrade"]


def body(src, name):
    m = re.search(r"(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", src)
    if not m:
        return None
    i = src.index("{", m.end() - 1)
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start():j + 1]
    return None


def func_names(src):
    return {m.group(1) for m in re.finditer(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", src)}


def controls(src):
    out = []
    for m in re.finditer(r"<(input|select|textarea)\b([^>]*)>", src):
        tag, attrs = m.group(1), m.group(2)
        ident = re.search(r'id="([^"]+)"', attrs)
        if not ident:
            continue
        kind = re.search(r'type="([^"]*)"', attrs)
        val = re.search(r'value="([^"]*)"', attrs)
        out.append("|".join([ident.group(1), tag, kind.group(1) if kind else "",
                             val.group(1) if val else "", "c" if "checked" in attrs else ""]))
    return sorted(out)


problems = []

# ۱) موتور
if hashlib.sha256(ref_engine).hexdigest() == hashlib.sha256(cur_engine).hexdigest():
    print("✓ موتور scalp_motor.py: بیت‌به‌بیت یکسان")
else:
    problems.append("scalp_motor.py با مرجع فرق دارد")
    print("✗ موتور scalp_motor.py فرق دارد")

# ۲) تابع‌های ستینگ/اجرا
for name in PARITY_FUNCS:
    a, b = body(ref_html, name), body(cur_html, name)
    if a is None or b is None:
        problems.append(f"تابع {name} در یکی از دو نسخه نیست")
        print(f"✗ {name}: در یکی از دو نسخه نیست")
    elif a == b:
        print(f"✓ تابع {name}: یکسان")
    else:
        problems.append(f"تابع {name} فرق دارد")
        print(f"✗ تابع {name}: فرق دارد")

# ۳) تابع‌های دیگر: هر تفاوتی باید در فهرست استثناها باشد
diff_funcs = [n for n in sorted(func_names(ref_html) & func_names(cur_html))
              if body(ref_html, n) != body(cur_html, n)]
unexpected = [n for n in diff_funcs if n not in ALLOWED_DIFF_FUNCS]
print(("✓" if not unexpected else "✗") + " سایر تابع‌های مشترک: "
      + (", ".join(diff_funcs) if diff_funcs else "بدون تفاوت")
      + ("" if not unexpected else f"  ← غیرمجاز: {unexpected}"))
if unexpected:
    problems.append(f"تفاوت غیرمجاز در تابع‌های {unexpected}")

# ۴) کنترل‌های فرم (شناسه + پیش‌فرض)
ref_controls, cur_controls = controls(ref_html), controls(cur_html)
ref_ids = {c.split("|", 1)[0] for c in ref_controls}
cur_ids = {c.split("|", 1)[0] for c in cur_controls}
added = sorted(cur_ids - ref_ids - SETTINGS_DIALOG_CONTROLS - ZOOM_CONTROLS)
removed = sorted(ref_ids - cur_ids)
changed = [c for c in cur_controls
           if c.split("|", 1)[0] in ref_ids and c not in ref_controls]
if not added and not removed and not changed:
    print(f"✓ فیلدهای فرم: هر {len(ref_controls)} کنترل مرجع ({len(ref_ids)} شناسهٔ یکتا) با همان پیش‌فرض‌ها")
else:
    print(f"✗ فیلدهای فرم: اضافه={added} حذف={removed} تغییرپیش‌فرض={changed}")
    problems.append("کنترل‌های فرم با مرجع فرق دارند")

extras = sorted(cur_ids - ref_ids)
if extras:
    print(f"  استثناهای مجاز (پنجرهٔ ستینگ/زوم): {extras}")

print()
if problems:
    print("نتیجه: ✗ برابری کامل نیست —", "; ".join(problems))
    sys.exit(1)
print("نتیجه: ✓ موتور و تنظیمات دقیقاً همان مرجع است (فقط ذخیره/بازیابی ستینگ و زوم هم‌زمان اضافه شده‌اند)")
PY
STATUS=$?
echo
if [ $STATUS -ne 0 ]; then
  echo "اگر این تفاوت‌ها عمدی‌اند، مقادیر ثابت tests/test_reference_parity.py را به‌روزرسانی کنید."
fi
exit $STATUS
