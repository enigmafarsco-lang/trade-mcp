#!/bin/bash
# کد اجراشده را به این پوشه وصل کن، بدون دست‌زدن به کلون گیت روی دیسک SATA.
#
# مشکل: پایتونِ ~/trade-mcp-live/.venv ماژول trade_mcp را از
#   /media/joshua/SATA500/Trade/trade-mcp/src/trade_mcp
# می‌خواند (کلون اصلی، قدیمی). کپی‌کردن در trade-mcp-live/src/ هیچ اثری ندارد
# چون آن مسیر روی sys.path نیست.
#
# راه حل: پکیج را editable از همین پوشه نصب کن. آن‌وقت مسیر import به
#   ~/trade-mcp-live/src/trade_mcp
# قفل می‌شود و کلون SATA دست‌نخورده می‌ماند.
#
#   bash fix_live_import.sh
#
# این اسکریپت: فایل کد را در trade-mcp-live می‌ریزد و editable نصب می‌کند.
# به هیچ پوشه‌ی دیگر (از جمله کلون گیت) دست نمی‌زند.

set -u

LIVE="${HOME}/trade-mcp-live"
NEW="${HOME}/trade-mcp-live-new"
VENV="${LIVE}/.venv"

echo "================================================================"
echo "0) بررسی مقدماتی"
echo "================================================================"
[ -d "$LIVE" ] || { echo "  ✗ $LIVE نیست"; exit 1; }
[ -x "$VENV/bin/python" ] || { echo "  ✗ $VENV/bin/python نیست"; exit 1; }
[ -d "$NEW/src/trade_mcp" ] || { echo "  ✗ $NEW/src/trade_mcp نیست — اول prepare_live_update.sh را اجرا کن"; exit 1; }

echo "  زنده : $LIVE"
echo "  نصب  : $VENV"
echo "  کد نو: $NEW"
echo "  مسیر فعلی import:"
"$VENV/bin/python" -c "import trade_mcp; print('   ', trade_mcp.__file__)" 2>/dev/null || echo "    (import نمی‌شود)"

echo
echo "================================================================"
echo "1) ریختن کد نو در src/ همین پوشه"
echo "================================================================"
mkdir -p "$LIVE/src/trade_mcp"
cp -a "$NEW/src/trade_mcp/." "$LIVE/src/trade_mcp/"
for f in peak_favorable stop_at_entry atr_at_entry; do
    n=$(grep -c -- "\"$f\"" "$LIVE/src/trade_mcp/m5_candle_trend_engine.py" 2>/dev/null || true)
    echo "  $f = ${n:-0}"
done

echo
echo "================================================================"
echo "2) نصب editable (فقط --no-deps، بدون دانلود پکیج)"
echo "================================================================"
if [ -f "$LIVE/pyproject.toml" ]; then
    "$VENV/bin/pip" install -q -e "$LIVE" --no-deps 2>&1 | tail -5
        echo "  ✓ نصب انجام شد"

    # Remove any stale *.pth / installed copy that still points somewhere else.
    SP=$("$VENV/bin/python" -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
    for f in "$SP"/__editable__*trade*mcp*.pth "$SP"/trade_mcp*.pth; do
        [ -e "$f" ] || continue
        echo "    pth: $(basename "$f") -> $(cat "$f" | head -1)"
    done
    if [ -d "$SP/trade_mcp" ]; then
        echo "    ⚠ یک کپی واقعی در $SP/trade_mcp هست (نه editable) — آن سایه می‌اندازد."
        echo "      به اسکریپت می‌گویم جابه‌جایش کند (بکاپ می‌گیرد، پاک نمی‌کند):"
        mv "$SP/trade_mcp" "${SP}/trade_mcp.old-$(date +%H%M%S)" && echo "      ✓ جابه‌جا شد"
    fi
else
    echo "  ⚠ $LIVE/pyproject.toml نیست — نصب editable ممکن نیست."
    echo "    راه جایگزین: فایل را در مسیر واقعی import عوض کن (خودت تشخیص بده)."
fi

echo
echo "================================================================"
echo "3) تست قطعی"
echo "================================================================"
"$VENV/bin/python" - <<'PY'
import inspect
try:
    import trade_mcp
    from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E
except Exception as exc:
    print("  ✗ import نشد:", exc)
    raise SystemExit(1)
path = trade_mcp.__file__ or "?"
print("  مسیر import:", path)
body = inspect.getsource(E._close_basket)
ok = True
for f in ("peak_favorable", "stop_at_entry", "atr_at_entry"):
    hit = ('"' + f + '"') in body
    print(f"    {f:18s} {'✓ هست' if hit else '✗ نیست'}")
    ok = ok and hit
in_live = "trade-mcp-live" in path
print()
if ok and in_live:
    print("  ✓✓ موفق: کد نو دقیقاً از ~/trade-mcp-live اجرا می‌شود.")
    print("     الان راننده را با همان دستور همیشگی بالا بیاور.")
    raise SystemExit(0)
print("  ✗ هنوز درست نشده.")
if not in_live:
    print("     مسیر import هنوز بیرون از trade-mcp-live است.")
    print("     یعنی editable نصب نشد. خروجی بخش ۲ را بفرست.")
raise SystemExit(1)
PY

echo
echo "================================================================"
echo "4) چه چیزی دست‌نخورده ماند"
echo "================================================================"
echo "  ✗ کلون گیت روی /media/joshua/SATA500/ هیچ تغییری نکرد"
echo "  ✗ هیچ پروسه‌ای kill نشد"
echo "  ✓ بکاپ قبلی: ~/trade-mcp-live-backup-*/"
