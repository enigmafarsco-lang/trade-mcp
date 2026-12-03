#!/bin/bash
# یک‌بار برای همیشه: پکیج نصب‌شده را از venv حذف کن و مسیر را مستقیم قفل کن.
#
# چرا مراحل قبلی شکست خوردند:
#   - .pth نوشتیم، ولی __editable__*.pth که pip ساخته بود هم به sys.path اضافه
#     می‌شد و مسیر SATA را جلوتر می‌گذاشت.
#   - symlink نبود، پس ریشه‌ی مشکل نصب ثبت‌شده‌ی pip بود، نه فایل‌های پروژه.
#
# این اسکریپت:
#   1) پکیج نصب‌شده را با pip حذف می‌کند (فقط از venv، نه از هیچ پوشه‌ی کدی)
#   2) یک .pth ساده به src محلی می‌نویسد
#   3) تایید می‌کند که import از پوشه‌ی زنده می‌آید
#
#   bash point_venv_at_live.sh
#
# قابل برگشت: نام بسته در ابتدا چاپ می‌شود؛ با «pip install -e .» برمی‌گردد.

set -u

LIVE="${HOME}/trade-mcp-live"
VENV="${LIVE}/.venv"
PY="$VENV/bin/python"

echo "================================================================"
echo "0) بررسی"
echo "================================================================"
[ -f "$LIVE/src/trade_mcp/m5_candle_trend_engine.py" ] || { echo "  ✗ کد محلی نیست"; exit 1; }
n=$(grep -c -- '"peak_favorable"' "$LIVE/src/trade_mcp/m5_candle_trend_engine.py" 2>/dev/null || true)
echo "  peak_favorable در کد محلی = ${n:-0}"
[ "${n:-0}" -eq 0 ] && { echo "  ✗ کد محلی هم ندارد. متوقف شد."; exit 2; }

SP=$("$PY" -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
echo "  site-packages: $SP"
PKG=$(ls "$SP" | grep -iE "^trade_mcp-.*dist-info$" | head -1)
echo "  بسته‌ی نصب‌شده: ${PKG:-<هیچ>}"

echo
echo "================================================================"
echo "1) حذف نصب قبلی (فقط از venv)"
echo "================================================================"
"$PY" -m pip uninstall -y trade-mcp 2>&1 | tail -3
# هر بازمانده‌ای که می‌تواند سایه بیندازد را جابه‌جا کن (پاک نمی‌کنیم)
STAMP=$(date +%H%M%S)
for leftover in "$SP"/__editable__*trade*mcp*.pth "$SP"/trade_mcp "$SP"/trade_mcp-*.dist-info; do
    [ -e "$leftover" ] || continue
    mv "$leftover" "${leftover}.moved-${STAMP}" 2>/dev/null && echo "  جابه‌جا شد: $(basename "$leftover") -> .moved-${STAMP}"
done

echo
echo "================================================================"
echo "2) نوشتن مسیر مستقیم"
echo "================================================================"
PTH="$SP/aaa_trade_mcp_live_src.pth"
printf '%s\n' "$LIVE/src" > "$PTH"
echo "  $PTH"
echo "  محتوا: $(cat "$PTH")"

echo
echo "================================================================"
echo "3) تایید"
echo "================================================================"
"$PY" - <<'PY'
import inspect
import trade_mcp
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E
path = trade_mcp.__file__ or list(getattr(trade_mcp, "__path__", ["?"]))[0]
print("  مسیر import:", path)
body = inspect.getsource(E._close_basket)
ok = True
for f in ("peak_favorable", "stop_at_entry", "atr_at_entry"):
    hit = ('"' + f + '"') in body
    print(f"    {f:18s} {'✓ هست' if hit else '✗ نیست'}")
    ok = ok and hit
inside = "trade-mcp-live" in path
print()
if ok and inside:
    print("  ✓✓ موفق — کد محلی import می‌شود. راننده را بالا بیاور.")
    raise SystemExit(0)
if ok and not inside:
    print("  ⚠ کد درست است ولی مسیر هنوز جای دیگری است:", path)
    print("     یعنی هنوز یک .pth یا PYTHONPATH دیگر برنده می‌شود.")
    print("     این را بفرست:  env | grep -i python")
    raise SystemExit(1)
print("  ✗ کد هنوز قدیمی است.")
raise SystemExit(1)
PY
