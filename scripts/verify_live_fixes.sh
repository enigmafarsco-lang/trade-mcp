#!/bin/bash
# آیا هر دو اصلاح واقعاً در درخت زنده نشسته‌اند؟
#
#   bash verify_live_fixes.sh
#
# سه چیز را چک می‌کند:
#   ۱) فایل روی دیسک فیلدها را دارد
#   ۲) کدی که پایتون واقعاً import می‌کند هم دارد (نه یک نسخه‌ی دیگر)
#   ۳) یک معامله‌ی مصنوعی می‌سازد و می‌بیند stop_initial در ردیف خروجی می‌آید
#
# فقط می‌خواند. چیزی را تغییر نمی‌دهد.

set -u

LIVE="${HOME}/trade-mcp-live"
PY="$LIVE/.venv/bin/python"

echo "================================================================"
echo "0) مسیرها"
echo "================================================================"
[ -x "$PY" ] || { echo "  ✗ venv نیست: $PY"; exit 1; }
ENG="$LIVE/src/trade_mcp/m5_candle_trend_engine.py"
DRV="$LIVE/scripts/daytrade_multi_symbol_live.py"
for f in "$ENG" "$DRV"; do
    if [ -f "$f" ]; then
        echo "  ✓ $(basename "$f")  ($(date -r "$f" '+%Y-%m-%d %H:%M'))"
    else
        echo "  ✗ نیست: $f"
    fi
done

echo
echo "================================================================"
echo "1) فایل روی دیسک"
echo "================================================================"
n_eng=$(grep -c "stop_initial" "$ENG" 2>/dev/null || true)
n_drv=$(grep -c "eof_seg" "$DRV" 2>/dev/null || true)
echo "  stop_initial در موتور : ${n_eng:-0}  (باید ۲ باشد)"
echo "  eof_seg     در راننده : ${n_drv:-0}  (باید ≥۱ باشد)"

echo
echo "================================================================"
echo "2) کدی که پایتون واقعاً می‌خواند"
echo "================================================================"
LIVE_SRC="$LIVE/src" "$PY" - <<'PY'
import inspect, os
import trade_mcp
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E

path = os.path.realpath(trade_mcp.__file__ or "")
want = os.path.realpath(os.environ["LIVE_SRC"])
inside = path.startswith(want + os.sep)
print("  import:", path)
print("  زیر trade-mcp-live:", "✓" if inside else "✗")

src_close = inspect.getsource(E._close_basket)
src_open = inspect.getsource(E._open_position)
print("  stop_initial در _close_basket:", "✓" if "stop_initial" in src_close else "✗")
print("  stop_initial در _open_position:", "✓" if "stop_initial" in src_open else "✗")
raise SystemExit(0 if (inside and "stop_initial" in src_close) else 1)
PY
RC=$?

echo
echo "================================================================"
echo "3) آزمون واقعی: یک معامله بساز و ببین ردیف چه دارد"
echo "================================================================"
"$PY" - <<'PY'
import os
os.environ.pop("TRADE_MCP_SL_MIN_ATR", None)
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine, build_m5_pullback_config

cfg = build_m5_pullback_config(symbol="XAUUSD_i")
eng = M5CandleTrendEngine(cfg=cfg)
eng._atr = 4.0
eng._open_position(ts=1000.0, bid=3699.8, ask=3700.0, side="buy", sl_dist=1.6 * 4.0, trigger="VERIFY")
eng.close_open(2000.0, 3705.0, 3705.2, reason="verify_test")

rec = eng.trades_closed[-1]
init = rec.get("stop_initial")
at_close = rec.get("stop_at_entry")
print(f"  stop_initial   : {init}")
print(f"  stop_at_entry  : {at_close}")
print(f"  avr_entry      : {rec.get('avg_entry')}")
print(f"  peak_favorable : {rec.get('peak_favorable')}")
ok = init is not None and abs(float(init) - 3693.6) < 0.05
print()
if ok:
    print(f"  ✓✓ درست — stop_initial = استاپی که گذاشته شد (3693.60)")
else:
    print(f"  ✗ stop_initial نیامد یا غلط است")
raise SystemExit(0 if ok else 1)
PY
RC2=$?

echo
echo "================================================================"
echo "4) حکم"
echo "================================================================"
if [ "$RC" -eq 0 ] && [ "$RC2" -eq 0 ] && [ "${n_eng:-0}" -ge 2 ] && [ "${n_drv:-0}" -ge 1 ]; then
    echo "  ✓✓ هر دو اصلاح سر جایشان هستند."
    echo
    echo "  حالا راننده‌ها را بالا بیاور:"
    echo "    cd ~/trade-mcp-live"
    echo "    .venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record"
    echo
    echo "  و در ترمینال دوم:"
    echo "    cd ~/trade-mcp-live"
    echo "    .venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo"
    echo
    echo "  خروج با Ctrl+C دیگر پوزیشن باز را نمی‌خورد:"
    echo "    با دلیل eof_seg ردیف می‌شود و در لاگ می‌نشیند."
else
    echo "  ✗ چیزی سر جایش نیست."
    echo "    خروجی بالا را بفرست. اگر بخش ۲ گفت مسیر بیرون از trade-mcp-live است،"
    echo "    دوباره point_venv_at_live.sh را بزن."
fi
echo
echo "  هیچ چیزی تغییر نکرد."
