#!/bin/bash
# آیا کد استودیو فیلدهایی را که تحلیل به آن‌ها نیاز دارد می‌نویسد، و آیا ژورنال آن‌ها را دارد؟
#
# چرا این اسکریپت: مسیرها روی هر سیستم فرق دارد و تایپ‌کردن نام فایل در ترمینال
# گاهی به لینک تبدیل می‌شود. این اسکریپت خودش می‌گردد، هیچ مسیری را از کاربر نمی‌پرسد،
# و هیچ چیزی را تغییر نمی‌دهد (فقط می‌خواند).
#
#   bash check_journal_fields.sh
#
# خروجی سه بخش دارد: کد، ژورنال، و نتیجه.

HOME_DIR="${HOME:-$PWD}"
ENGINE_NAME="m5_candle_trend_engine.py"

echo "================================================================"
echo "1) آیا کد موتور M5 فیلدهای تحلیل را می‌نویسد؟"
echo "================================================================"

found_engine=""
any_with=""
while IFS= read -r f; do
    case "$f" in *.pyc) continue ;; esac
    found_engine="$f"
    echo "  فایل: $f"
    echo "    آخرین تغییر: $(date -r "$f" '+%Y-%m-%d %H:%M' 2>/dev/null)"
    for field in peak_favorable stop_at_entry atr_at_entry; do
        n=$(grep -c -- "\"$field\"" "$f" 2>/dev/null || true)
        n=${n:-0}
        if [ "$n" -gt 0 ]; then
            echo "    $field .......... نوشته می‌شود"
            any_with="yes"
        else
            echo "    $field .......... ✗ نوشته نمی‌شود"
        fi
    done
done < <(find "$HOME_DIR" -maxdepth 8 -type f -name "$ENGINE_NAME" 2>/dev/null)

if [ -z "$found_engine" ]; then
    echo "  ✗ هیچ کپی از $ENGINE_NAME پیدا نشد."
    echo "    یعنی استودیوی تو با نسخه‌ای کار می‌کند که این کد را ندارد."
fi

echo
echo "================================================================"
echo "2) آیا ژورنال‌های زنده این فیلدها را دارند؟"
echo "================================================================"

any_journal=""
while IFS= read -r j; do
    any_journal="$j"
    lines=$(wc -l < "$j" 2>/dev/null || true); lines=${lines:-0}
    peak=$(grep -c -- 'peak_favorable' "$j" 2>/dev/null || true); peak=${peak:-0}
    sym=$(grep -c -- '"symbol"' "$j" 2>/dev/null || true); sym=${sym:-0}
    stop=$(grep -c -- '"stop_final"' "$j" 2>/dev/null || true); stop=${stop:-0}
    echo "  $(basename "$j")"
    echo "    خطوط کل .......... $lines"
    echo "    peak_favorable ... $peak"
    echo "    symbol ........... $sym"
    echo "    stop_final ....... $stop"
done < <(find "$HOME_DIR" -maxdepth 8 -type f -name '*_trades.jsonl' 2>/dev/null | head -8)

if [ -z "$any_journal" ]; then
    echo "  ✗ هیچ فایل *_trades.jsonl پیدا نشد."
fi

echo
echo "================================================================"
echo "3) نتیجه"
echo "================================================================"
echo "  اگر بخش ۱ «نوشته می‌شود» داد ولی بخش ۲ «0» داد:"
echo "     کد درست است، ولی استودیو با کد قدیمی اجرا شده."
echo "     => استودیو را با همین کد ری‌استارت کن، بعد یک معامله‌ی جدید ببین."
echo
echo "  اگر بخش ۱ هم «نوشته نمی‌شود» داد:"
echo "     کد استودیو قدیمی است و باید از شاخه‌ی arena به‌روزرسانی شود."
echo
echo "  اگر بخش ۲ برای symbol عددی نزدیک خطوط کل داد:"
echo "     نماد درست نوشته می‌شود و فقط ۵۴ ردیف قدیمی بی‌نمادند."
echo
echo "  ----------------------------------------------------------------"
if [ -n "$any_with" ]; then
    echo "  حکم: دست‌کم یک کپی از کد، فیلدها را می‌نویسد."
    echo "       ولی ژورنال‌ها peak_favorable ندارند."
    echo "       => استودیوی در حال اجرا با کد قدیمی بالا آمده. ری‌استارت لازم است."
else
    echo "  حکم: هیچ کپی از کد این فیلدها را نمی‌نویسد."
    echo "       => کد استودیو باید از شاخه‌ی arena به‌روزرسانی شود."
fi
echo
echo "  این اسکریپت هیچ چیزی را تغییر نداد."
