#!/bin/bash
# چه کسی قفل multi_paper و gold_demo را گرفته، و آیا واقعاً زنده است؟
#
# چرا لازم است: قفل این پروژه flock است، نه یک فایل نشانه. پاک‌کردن فایل قفل
# هیچ کاری نمی‌کند و حتی مضر است (پروسه‌ی زنده قفلش را از دست می‌دهد).
# این اسکریپت پروسه‌های واقعی را نشان می‌دهد و تست می‌کند آیا قفل آزاد است یا نه.
#
#   bash check_live_lock.sh
#
# فقط می‌خواند. هیچ پروسه‌ای را نمی‌کشد و هیچ فایلی را پاک نمی‌کند.

LIVE="${HOME}/trade-mcp-live"

echo "================================================================"
echo "1) پروسه‌های زنده‌ی مرتبط"
echo "================================================================"
found=0
for pat in daytrade_multi_symbol_live daytrade_gold_demo_live run_trading_studio; do
    echo "  الگو: $pat"
    out=$(pgrep -af "$pat" 2>/dev/null | grep -v "pgrep -af")
    if [ -n "$out" ]; then
        echo "$out" | sed 's/^/    /'
        found=1
    else
        echo "    (هیچ)"
    fi
done
[ "$found" -eq 0 ] && echo "  => هیچ پروسه‌ای از این سه پیدا نشد."

echo
echo "================================================================"
echo "2) آیا قفل واقعاً گرفته شده؟"
echo "================================================================"
for name in multi_paper gold_demo; do
    lock="$LIVE/logs/studio_state/$name.lock"
    if [ ! -f "$lock" ]; then
        echo "  $name: فایل قفل وجود ندارد (یعنی آزاد)"
        continue
    fi
    echo "  $name: $lock"
    echo "    اندازه: $(wc -c < "$lock") بایت   |   محتوا: $(head -c 40 "$lock" 2>/dev/null | tr -d '\0' | tr -c '[:print:]' ' ')"
    if command -v fuser >/dev/null 2>&1; then
        holders=$(fuser "$lock" 2>/dev/null)
        if [ -n "$holders" ]; then
            echo "    ★ در حال استفاده توسط PID:$holders"
        else
            echo "    آزاد است (هیچ پروسه‌ای باز نگه نداشته)"
        fi
    else
        echo "    (fuser نصب نیست؛ از بخش ۱ استفاده کن)"
    fi
done

echo
echo "================================================================"
echo "3) تست واقعی: می‌توان قفل را گرفت؟"
echo "================================================================"
if command -v flock >/dev/null 2>&1; then
    for name in multi_paper gold_demo; do
        lock="$LIVE/logs/studio_state/$name.lock"
        [ -f "$lock" ] || { echo "  $name: آزاد (فایل نیست)"; continue; }
        if flock -n "$lock" -c true 2>/dev/null; then
            echo "  $name: ★ آزاد است — هر پروسه‌ای که نشان می‌دهد مرده/زامبی است"
        else
            echo "  $name: گرفته شده — یک پروسه واقعاً زنده است"
        fi
    done
else
    echo "  (flock نصب نیست)"
fi

echo
echo "================================================================"
echo "4) قدم بعد"
echo "================================================================"
echo "  اگر گفت «گرفته شده» و در بخش ۱ پروسه‌ای پیدا شد:"
echo "     اول همان پروسه را ببند (Ctrl+C در ترمینالش، یا kill <PID>)."
echo "     منتظر نمان تا flock خودش آزاد شود — با SIGKILL آزاد نمی‌شود."
echo
echo "  اگر گفت «آزاد است» ولی راننده باز هم BLOCKED داد:"
echo "     پروسه‌ی دیگری (مثلاً استودیو) آن را گرفته و خودش را در ps نشان نمی‌دهد."
echo "     خروجی بخش ۱ را با PIDها بفرست."
echo
echo "  ⚠ فایل قفل را پاک نکن. این قفل flock است؛ حذف فایل کمکی نمی‌کند."
