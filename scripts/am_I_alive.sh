#!/bin/bash
# آیا راننده زنده است و ردیف سالم جمع می‌کند؟  یک خط.
#
#   bash am_I_alive.sh
#
# فقط می‌خواند.

set -u
LIVE="${HOME}/trade-mcp-live"
LOG="$LIVE/logs/multi_symbol_aw_v5_trades.jsonl"

echo "== راننده =="
ps -eo etime,cmd | grep -E "daytrade_(multi_symbol|gold_demo)_live" | grep -v grep | sed 's/^/  /' || true
if ! ps -eo cmd | grep -qE "daytrade_(multi_symbol|gold_demo)_live"; then
    echo "  ✗ هیچ راننده‌ای زنده نیست."
fi

echo
echo "== لاگ =="
if [ -f "$LOG" ]; then
    echo "  آخرین نوشتن: $(date -r "$LOG" '+%H:%M:%S')   (الان $(date '+%H:%M:%S'))"
    echo "  حجم: $(du -h "$LOG" | cut -f1)"
else
    echo "  ✗ لاگ نیست: $LOG"
fi

echo
echo "== ردیف سالم =="
python3 - "$LOG" <<'PY'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1])
if not p.exists():
    raise SystemExit(0)
clean = legacy = 0
for line in p.open(encoding="utf-8", errors="replace"):
    line = line.strip()
    if not line or line.startswith("#"):
        continue
    try:
        r = json.loads(line)
    except Exception:
        continue
    if not isinstance(r, dict):
        continue
    if r.get("event") not in (None, "TRADE_CLOSED"):
        continue
    if r.get("stop_initial") is not None:
        clean += 1
    elif r.get("avg_entry") is not None:
        legacy += 1
need = 30
print(f"  سالم (stop_initial): {clean}   قدیمی: {legacy}")
if clean >= need:
    print(f"  ✓✓ به {need} رسید — تحلیل پهنای استاپ حالا معنی دارد.")
else:
    rate = 4.2
    print(f"  ~{need - clean} ردیف مانده ≈ {(need-clean)/rate:.1f} ساعت دیگر")
PY
