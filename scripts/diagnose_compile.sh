#!/usr/bin/env bash
# چرا .ex5 بازنویسی نمی‌شود؟ دلیلش را پیدا کن، حدس نزن.
#
# سه علت ممکن است و هر کدام نشانهٔ خودش را دارد:
#   1. EA روی چارت است و فایل را قفل کرده   -> ea_connected=True ولی ex5 قدیمی
#   2. کد خطای کامپایل دارد                  -> لاگ MetaEditor می‌گوید کدام خط
#   3. مسیر درست نیست                        -> تاریخ فایل اصلاً تکان نمی‌خورد
set -uo pipefail
say()  { printf '  %s\n' "$*"; }
warn() { printf '  !! %s\n' "$*" >&2; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
P="${1:-/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5}"
EXPERTS="$P/MQL5/Experts"
EX5="$EXPERTS/TradeMCPFile.ex5"
MQ5="$EXPERTS/TradeMCPFile.mq5"

echo "== فایل‌ها =="
[ -f "$MQ5" ] && say "mq5 : $(stat -c '%s bytes  %y' "$MQ5")" || warn "mq5 نیست"
[ -f "$EX5" ] && say "ex5 : $(stat -c '%s bytes  %y' "$EX5")" || say "ex5 : وجود ندارد"
echo

echo "== آیا EA همین حالا اجراست؟ =="
PY="$REPO/.venv/bin/python"; [ -x "$PY" ] || PY="python3"
STATUS="$P/MQL5/Files/trade-mcp/status.json"
A=$("$PY" - "$STATUS" <<'EOF'
import json, sys, time, os
p = sys.argv[1]
try:
    d = json.load(open(p))
    print(int(time.time() - float(d.get("updated_at") or 0)))
except Exception:
    print(-1)
EOF
)
if [ "$A" -ge 0 ] && [ "$A" -le 5 ]; then
    say "بله — status.json مال $A ثانیه پیش است. EA در حال اجراست."
    say "⇒ فایل .ex5 باز نگه داشته شده. MetaEditor نمی‌تواند بازنویسی‌اش کند."
    echo
    say "این کار را بکن:"
    say "  ۱. در متاتریدر، روی چارت راست‌کلیک کن -> Expert Advisors -> Remove"
    say "  ۲. دکمهٔ Algo Trading را خاموش کن (یا چارت را ببند)"
    say "  ۳. این اسکریپت را دوباره بزن"
    echo
    LOCKED=1
  else
    say "status.json کهنه است ($A ثانیه). EA احتمالاً روی چارت نیست."
    LOCKED=0
fi
echo

echo "== کامپایل با لاگ =="
if [ "$LOCKED" = "1" ]; then
  say "رد شد — اول EA را از چارت بردار، بعد دوباره بزن."
  exit 3
fi

EDITOR="$P/MetaEditor64.exe"; [ -f "$EDITOR" ] || EDITOR="$P/MetaEditor.exe"
[ -f "$EDITOR" ] || { warn "MetaEditor پیدا نشد در $P"; exit 2; }
PFX=""; d="$P"
for _ in 1 2 3 4 5 6; do d="$(dirname "$d")"; [ -d "$d/drive_c" ] && { PFX="$d"; break; }; [ "$d" = "/" ] && break; done
[ -n "$PFX" ] || { warn "wine prefix پیدا نشد"; exit 2; }

BEFORE=0
[ -f "$EX5" ] && BEFORE=$(stat -c %Y "$EX5")

W="Z:$(printf '%s' "$MQ5" | sed 's|/|\\|g')"
LOG="$EXPERTS/compile.log"
rm -f "$LOG"
say "اجرا: wine MetaEditor /compile"
WINEPREFIX="$PFX" wine "$EDITOR" "/compile:$W" "/log:$LOG" >/dev/null 2>&1
RC=$?
sleep 1

echo
if [ -f "$LOG" ]; then
  echo "== لاگ MetaEditor =="
  sed 's/^/  /' "$LOG" | head -40
  echo
  if grep -qiE "error|خطا" "$LOG"; then
    warn "کد خطا دارد. خط‌های بالا را بفرست."
    exit 4
  fi
else
  say "لاگ نوشته نشد (بعضی بیلدها /log را نمی‌پذیرند)"
fi

if [ -f "$EX5" ] && [ "$(stat -c %Y "$EX5")" -gt "$BEFORE" ]; then
  say "ex5 الان: $(stat -c '%s bytes  %y' "$EX5")"
  say "⇒ کامپایل شد. حالا EA را دوباره روی چارت بینداز و probe-ticks بزن."
else
  warn "هنوز ex5 نیست (wine exit $RC)."
  say "باید در خود MetaEditor کامپایل کنی: F4 -> Experts\\TradeMCPFile.mq5 -> F7"
  say "و متن تب Errors را بفرستی."
  exit 4
fi
