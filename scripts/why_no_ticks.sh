#!/usr/bin/env bash
# یک سؤال، یک جواب: آیا .ex5 روی دیسک دستور ticks_history را دارد؟
#
# چون رشته‌های دستور در فایل .ex5 ذخیره می‌شوند، می‌توان بدون اجرا فهمید.
# اگر رشته هست -> باینری جدید است، مشکل جای دیگری است.
# اگر نیست      -> باینری قدیمی است، هر چه هم که کامپایل کنی این عوض نمی‌شود.
set -uo pipefail
P="${1:-/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5}"
EX5="$P/MQL5/Experts/TradeMCPFile.ex5"
MQ5="$P/MQL5/Experts/TradeMCPFile.mq5"
ST="$P/MQL5/Files/trade-mcp/status.json"

echo "== فایل‌ها =="
[ -f "$MQ5" ] && echo "  mq5  $(stat -c '%s بـایت، %y' "$MQ5")" || echo "  mq5  نیست"
[ -f "$EX5" ] && echo "  ex5  $(stat -c '%s بـایت، %y' "$EX5")" || echo "  ex5  نیست"

if [ ! -f "$EX5" ]; then
  echo "  ⇒ اصلاً ex5 ندارد. یعنی EA هرگز کامپایل نشده."
  exit 1
fi

echo
echo "== دستورهای داخل .ex5 =="
for c in ping ticks_history history_deals trade_open; do
  if grep -aq "$c" "$EX5"; then
    echo "  ✓ $c"
  else
    echo "  ✗ $c"
  fi
done

echo
echo "== آیا EA در حال اجراست؟ =="
if [ -f "$ST" ]; then
  python3 - "$ST" <<'EOF'
import json,sys,time
d=json.load(open(sys.argv[1]))
age=int(time.time()-float(d.get("updated_at") or 0))
print(f"  status.json مال {age} ثانیه پیش")
print(f"  version={d.get('version')}  ea_build={d.get('ea_build','(هیچ)')}")
print(f"  caps={d.get('caps','(هیچ)')}")
if age<=5:
    if d.get("caps"):
        print("  ⇒ EA زنده است و لیست دستورها را گزارش می‌کند (بالا).")
    else:
        print("  ⇒ EA زنده است ولی caps ندارد — یعنی باینری قدیمی در حافظه.")
        print("    chart -> Remove، سپس متاتریدر را کامل ببند و باز کن.")
EOF
else
  echo "  status.json نیست — EA روی چارت نیست"
fi

echo
if grep -aq "ticks_history" "$EX5"; then
  echo "⇒ نتیجه: .ex5 دستور را دارد. مشکل کامپایل نیست."
  echo "  اگر probe-ticks باز هم unknown_command می‌دهد، نسخهٔ در حال اجرا"
  echo "  با فایل روی دیسک یکی نیست: EA را Remove کن و متاتریدر را ببند/باز کن."
else
  echo "⇒ نتیجه: .ex5 دستور را ندارد. هر چه کامپایل کنی این فایل عوض نشده."
  echo "  دلیل معمولش: EA روی چارت است و فایل باز است."
  echo "  ۱. chart -> right-click -> Expert Advisors -> Remove"
  echo "  ۲. MetaTrader -> File -> Close"
  echo "  ۳. bash scripts/install_new_ea.sh"
  echo "  ۴. این اسکریپت را دوباره بزن — باید ✓ ticks_history ببینی"
fi
