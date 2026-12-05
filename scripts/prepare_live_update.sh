#!/bin/bash
# آماده‌سازی آپدیت کد زنده، بدون لمس کردن پوشه‌ی گیت.
#
# وضعیتی که این اسکریپت حل می‌کند:
#   ~/trade-mcp-live/  کد قدیمی است (peak_favorable نمی‌نویسد) و استودیو از آن اجرا می‌شود.
#   ~/lat-audit/       کد جدید است ولی فقط برای تحلیل استفاده می‌شد.
#
# این اسکریپت:
#   1) نسخه‌ی زنده را در یک پوشه‌ی امن بکاپ می‌گیرد (فقط src/، بدون logs/)
#   2) کد جدید را در یک پوشه‌ی کنارِ زنده می‌ریزد (trade-mcp-live-new)
#   3) تفاوت‌ها را نشان می‌دهد
#   4) هیچ فایلی را در محل زنده جایگزین نمی‌کند و هیچ پروسه‌ای را نمی‌کشد
#
#   bash prepare_live_update.sh
#
# مرحله‌ی جایگزینی را خودت انجام می‌دهی، وقتی خروجی را دیدی.

set -u

COMMIT="a1ded8f619e0b8a31e752a03eb932911a13bd89e"   # هش کامل الزامی است (codeload هش کوتاه را قبول نمی‌کند)
LIVE="${HOME}/trade-mcp-live"
NEW="${HOME}/trade-mcp-live-new"
BAK="${HOME}/trade-mcp-live-backup-$(date +%Y%m%d-%H%M)"

echo "================================================================"
echo "0) بررسی وضعیت"
echo "================================================================"

if [ ! -d "$LIVE" ]; then
    echo "  ✗ $LIVE پیدا نشد. اسکریپت متوقف شد (هیچ چیزی تغییر نکرد)."
    exit 1
fi
echo "  زنده  : $LIVE"
if [ -d "$LIVE/.git" ]; then
    echo "  ⚠ توجه: $LIVE یک مخزن گیت است."
    echo "    این اسکریپت به آن دست نمی‌زند. اگر می‌خواهی از git استفاده کنی،"
    echo "    این اسکریپت را اجرا نکن و پیام بده تا راه git را بدهم."
    exit 2
fi
echo "  نسخه‌ی فیلدها در کد زنده:"
for f in peak_favorable stop_at_entry atr_at_entry; do
    n=$(grep -c -- "\"$f\"" "$LIVE/src/trade_mcp/m5_candle_trend_engine.py" 2>/dev/null || true)
    echo "    $f = ${n:-0}"
done

echo
echo "================================================================"
echo "1) بکاپ کد زنده (فقط src/ و scripts/، بدون logs)"
echo "================================================================"
mkdir -p "$BAK"
for d in src scripts; do
    if [ -d "$LIVE/$d" ]; then
        cp -a "$LIVE/$d" "$BAK/" && echo "  ✓ $d  ->  $BAK/$d"
    fi
done
echo "  بکاپ: $BAK"
echo "  (logs و دیتابیس دست نخوردند)"

echo
echo "================================================================"
echo "2) دانلود کد جدید در پوشه‌ی کنار"
echo "================================================================"
rm -rf "$NEW"
mkdir -p "$NEW"
TMPTGZ=$(mktemp)
HTTP=$(curl -sSL -o "$TMPTGZ" -w "%{http_code}" \
  "https://codeload.github.com/enigmafarsco-lang/trade-mcp/tar.gz/${COMMIT}")
SZ=$(wc -c < "$TMPTGZ" 2>/dev/null || echo 0)
echo "  دانلود: HTTP $HTTP, ${SZ} بایت"
if [ "$HTTP" != "200" ] || [ "$SZ" -lt 100000 ]; then
    echo "  ✗ دانلود ناموفق بود. اسکریپت متوقف شد. هیچ چیزی در محل زنده تغییر نکرد."
    echo "    بکاپ سالم است: $BAK"
    rm -f "$TMPTGZ"
    exit 3
fi
if ! tar -xzf "$TMPTGZ" -C "$NEW" --strip-components=1 --wildcards '*/src/trade_mcp/*' '*/scripts/*.py' 2>/dev/null; then
    echo "  ✗ باز کردن آرشیو ناموفق بود. متوقف شد."
    rm -f "$TMPTGZ"
    exit 4
fi
rm -f "$TMPTGZ"
echo "  ✓ $NEW پر شد"
FAIL=0
for f in peak_favorable stop_at_entry atr_at_entry; do
    n=$(grep -c -- "\"$f\"" "$NEW/src/trade_mcp/m5_candle_trend_engine.py" 2>/dev/null || true)
    n=${n:-0}
    echo "    $f = $n"
    [ "$n" -eq 0 ] && FAIL=1
done
if [ "$FAIL" -eq 1 ]; then
    echo "  ✗ کد دانلودشده فیلدها را ندارد. این نسخه را روی زنده نریز. متوقف شد."
    exit 5
fi
echo "  ✓ کد دانلودشده هر سه فیلد را دارد"

echo
echo "================================================================"
echo "3) تفاوت‌ها: چه فایل‌هایی عوض می‌شوند"
echo "================================================================"
diff -rq "$LIVE/src/trade_mcp" "$NEW/src/trade_mcp" 2>/dev/null | head -30
echo "  ..."
echo "  تعداد فایل‌های متفاوت: $(diff -rq "$LIVE/src/trade_mcp" "$NEW/src/trade_mcp" 2>/dev/null | wc -l)"

echo
echo "================================================================"
echo "4) چه کاری انجام نشد"
echo "================================================================"
echo "  ✗ هیچ فایلی در $LIVE جایگزین نشد"
echo "  ✗ هیچ پروسه‌ای kill نشد (استودیو و دو راننده هنوز کار می‌کنند)"
echo
echo "  قدم بعد، دستی و با تصمیم خودت:"
echo "    1. استودیو و هر دو راننده را متوقف کن"
echo "    2. cp -a $NEW/src/trade_mcp/. $LIVE/src/trade_mcp/"
echo "    3. دوباره اجرا کن"
echo "    4. یک معامله‌ی جدید ببین: باید peak_favorable داشته باشد"
echo
echo "  اگر چیزی خراب شد: بکاپ در $BAK است، با همان cp برش گردان."
