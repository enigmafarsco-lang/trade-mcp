#!/bin/bash
# آیا راننده زنده است و ردیف سالم جمع می‌کند؟  یک خط.
#
#   bash am_I_alive.sh
#
# فقط می‌خواند. ORDERS=0.

set -u
LIVE="${HOME}/trade-mcp-live"
LOG="$LIVE/logs/multi_symbol_aw_v5_trades.jsonl"

echo "== راننده =="
if ps -eo cmd | grep -E "daytrade_(multi_symbol|gold_demo)_live" | grep -v grep >/dev/null; then
    ps -eo etime,cmd | grep -E "daytrade_(multi_symbol|gold_demo)_live" | grep -v grep | sed 's/^/  /'
else
    echo "  ✗ هیچ راننده‌ای زنده نیست."
fi

echo
echo "== لاگ =="
if [ -f "$LOG" ]; then
    echo "  آخرین نوشتن: $(date -r "$LOG" '+%H:%M:%S')   (الان $(date '+%H:%M:%S'))"
else
    echo "  ✗ لاگ نیست: $LOG"
fi

echo
echo "== ردیف سالم =="
LOG="$LOG" python3 - <<'PY'
import json, os, pathlib
p = pathlib.Path(os.environ["LOG"])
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
    if not isinstance(r, dict) or r.get("event") not in (None, "TRADE_CLOSED"):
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
    print(f"  ~{need - clean} ردیف مانده ≈ {(need-clean)/4.2:.1f} ساعت دیگر (با ۴.۲ معامله در ساعت)")
PY
