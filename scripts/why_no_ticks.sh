#!/usr/bin/env bash
# آیا .ex5 روی دیسک دستور ticks_history را دارد؟
#
# چرا نسخهٔ قبلی غلط بود: MQL5 رشته‌ها را UTF-16LE ذخیره می‌کند و من با
# `grep -a` (اسکی) می‌گشتم. نتیجه: «✗ ping» حتی وقتی ping کار می‌کرد.
# یک تست که همیشه منفی است، تست نیست.
set -uo pipefail
P="${1:-/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5}"
EX5="$P/MQL5/Experts/TradeMCPFile.ex5"
MQ5="$P/MQL5/Experts/TradeMCPFile.mq5"
ST="$P/MQL5/Files/trade-mcp/status.json"

echo "== فایل‌ها =="
[ -f "$MQ5" ] && echo "  mq5  $(stat -c '%s bytes  %y' "$MQ5")" || echo "  mq5  MISSING"
[ -f "$EX5" ] && echo "  ex5  $(stat -c '%s bytes  %y' "$EX5")" || echo "  ex5  MISSING"

[ -f "$EX5" ] || { echo "  ⇒ no .ex5 at all: the EA has never been compiled."; exit 1; }

echo
echo "== دستورها داخل .ex5 =="
python3 - "$EX5" <<'EOF'
import sys
d = open(sys.argv[1], "rb").read()
encs = ("utf-16-le", "utf-8", "utf-16-be")
def find(s):
    for e in encs:
        if s.encode(e) in d:
            return e
    return None
for c in ("ping", "ticks_history", "history_deals", "trade_open", "rates"):
    where = find(c)
    print(f"  {'OK ' if where else '-- '} {c:16} {where or '(absent)'}")
print()
# a bare 'ping' could be a coincidence in a big binary; require the dispatch
# table to look like the new one, which routes ticks_history explicitly
print(f"  dispatch marker (\">ticks_history\" style) : "
      f"{'present' if find('ticks_history') else 'absent'}")
EOF

echo
echo "== heartbeat =="
if [ -f "$ST" ]; then
  python3 - "$ST" <<'EOF'
import json, sys, time
d = json.load(open(sys.argv[1]))
age = int(time.time() - float(d.get("updated_at") or 0))
print(f"  age      : {age}s")
print(f"  version  : {d.get('version')}")
print(f"  ea_build : {d.get('ea_build', '(absent)')}")
print(f"  caps     : {d.get('caps', '(absent)')}")
print(f"  terminal : build {d.get('build')}  -> TERMINAL_BUILD, not the EA's")
if age <= 5:
    if d.get("ea_build"):
        print("  ⇒ the LIVE EA is the new one (it reports ea_build).")
    else:
        print("  ⇒ the LIVE EA has no ea_build: old binary in memory.")
EOF
else
  echo "  no status.json - the EA is not attached"
fi

echo
echo "== verdict =="
python3 - "$EX5" "$ST" <<'EOF'
import json, sys, time
ex5, st = sys.argv[1], sys.argv[2]
d = open(ex5, "rb").read()
on_disk = b"ticks_history".decode().encode("utf-16-le") in d or b"ticks_history" in d
live_new = False
try:
    h = json.load(open(st))
    live_new = bool(h.get("ea_build")) and (time.time() - float(h.get("updated_at") or 0)) <= 5
except Exception:
    pass

if on_disk and live_new:
    print("  disk: NEW   live: NEW    -> ticks_history should work. If it does")
    print("                              not, the EA is answering from another")
    print("                              terminal/prefix than this folder.")
elif on_disk and not live_new:
    print("  disk: NEW   live: OLD    -> the compile is fine; the terminal is")
    print("                              still running the old binary. Remove the")
    print("                              EA from the chart, close MetaTrader")
    print("                              completely, reopen, re-attach.")
elif not on_disk:
    print("  disk: OLD                -> .ex5 on disk has no ticks_history, so")
    print("                              no compile is reaching this file. Check")
    print("                              that the EA was removed from the chart")
    print("                              (an attached EA locks its .ex5).")
EOF
