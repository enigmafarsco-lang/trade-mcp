#!/bin/bash
# مسیر import را با نوشتن مستقیم فایل .pth قطعی کن — بدون pip، بدون سم‌لینک.
#
# چرا: pip نصب editable را از مسیر واقعی سم‌لینک انجام داد و .pth را به کلون SATA
# نوشت. به‌جای جنگیدن با pip، همان یک فایل .pth را با مسیر درست بازنویسی می‌کنیم.
# پایتون فایل‌های .pth داخل site-packages را در هر اجرا می‌خواند و مسیرها را به
# sys.path اضافه می‌کند؛ هیچ نصبی لازم نیست.
#
#   bash force_live_path.sh
#
# قابل برگشت: نسخه‌ی قبلی .pth در کنارش با پسوند .backup نگه داشته می‌شود.

set -u

LIVE="${HOME}/trade-mcp-live"
VENV="${LIVE}/.venv"

echo "================================================================"
echo "0) بررسی"
echo "================================================================"
[ -x "$VENV/bin/python" ] || { echo "  ✗ venv نیست"; exit 1; }
[ -f "$LIVE/src/trade_mcp/m5_candle_trend_engine.py" ] || { echo "  ✗ src/trade_mcp نیست"; exit 1; }
n=$(grep -c -- '"peak_favorable"' "$LIVE/src/trade_mcp/m5_candle_trend_engine.py" 2>/dev/null || true)
echo "  peak_favorable در src محلی = ${n:-0}"
if [ "${n:-0}" -eq 0 ]; then
    echo "  ✗ فایل محلی هم فیلد را ندارد. اول fix_live_import.sh را بزن. متوقف شد."
    exit 2
fi

SP=$("$VENV/bin/python" -c "import sysconfig;print(sysconfig.get_paths()['purelib'])")
echo "  site-packages: $SP"

echo
echo "================================================================"
echo "1) پشتیبان‌گرفتن از .pthهای موجود"
echo "================================================================"
STAMP=$(date +%H%M%S)
for f in "$SP"/__editable__*trade*mcp*.pth "$SP"/*trade*mcp*.pth; do
    [ -e "$f" ] || continue
    cp -a "$f" "${f}.backup-${STAMP}"
    echo "  ✓ $(basename "$f")  ->  $(basename "${f}.backup-${STAMP}")"
done

echo
echo "================================================================"
echo "2) نو‌شتن .pth با مسیر درست"
echo "================================================================"
TARGET="$SP/zzz_live_trade_mcp_src.pth"
printf '%s\n' "$LIVE/src" > "$TARGET"
echo "  نوشتم: $TARGET"
echo "  محتوا: $(cat "$TARGET")"

# اگر یک کپی واقعی نصب‌شده وجود دارد، باید جابه‌جا شود، وگرنه بر .pth اولویت دارد.
if [ -d "$SP/trade_mcp" ]; then
    echo "  ⚠ یک کپی واقعی در $SP/trade_mcp هست — جابه‌جا می‌کنم (پاک نمی‌کنم)"
    mv "$SP/trade_mcp" "${SP}/trade_mcp.old-${STAMP}" && echo "    ✓ -> trade_mcp.old-${STAMP}"
fi

echo
echo "================================================================"
echo "3) تست قطعی"
echo "================================================================"
"$VENV/bin/python" - <<'PY'
import inspect
import trade_mcp
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E

path = trade_mcp.__file__ or (list(getattr(trade_mcp, "__path__", []) or ["?"])[0])
print("  مسیر import:", path)
body = inspect.getsource(E._close_basket)
ok = True
for name in ("peak_favorable", "stop_at_entry", "atr_at_entry"):
    hit = ('"' + name + '"') in body
    print(f"    {name:18s} {'✓ هست' if hit else '✗ نیست'}")
    ok = ok and hit
print()
if ok:
    print("  ✓✓ موفق — این همان کدی است که باید اجرا شود.")
    print("     الان راننده را بالا بیاور و بعد از اولین کلوز تست کن:")
    print('     tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl | grep -c peak_favorable')
else:
    print("  ✗ هنوز نه. خروجی بالا را بفرست.")
    raise SystemExit(1)
PY

echo
echo "================================================================"
echo "4) اگر خواستی برگردانی"
echo "================================================================"
echo "  rm $TARGET"
echo "  و فایل‌های .backup-$STAMP را به نام اصلی برگردان."
