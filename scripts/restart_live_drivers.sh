#!/bin/bash
# راننده‌ها را با کد درست از نو بالا بیاور.
#
# چرا لازم است: راننده‌ای که در ترمینال باز است، کد را در حافظه دارد. عوض‌کردن
# فایل روی دیسک چیزی را در پروسه‌ی در حال اجرا تغییر نمی‌دهد. تا راننده بسته و
# باز نشود، معامله‌های جدید هم peak_favorable ندارند.
#
#   bash restart_live_drivers.sh           # فقط نشان بده چه چیزی در حال اجراست
#   bash restart_live_drivers.sh --stop    # آن‌ها را ببند (بعد خودت بالا بیاور)

set -u

LIVE="${HOME}/trade-mcp-live"
VENV="$LIVE/.venv"
LOG="$LIVE/logs"

echo "================================================================"
echo "1) کد درست است؟"
echo "================================================================"
if ! LIVE_SRC="$LIVE/src" "$VENV/bin/python" - <<'PY'
import inspect, os, trade_mcp
from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine as E
p = os.path.realpath(trade_mcp.__file__ or "")
want = os.path.realpath(os.environ["LIVE_SRC"])
inside = p.startswith(want + os.sep)
ok = inside and ('"peak_favorable"') in inspect.getsource(E._close_basket)
print("  import:", p)
print("  باید زیر", want, "باشد →", "درست" if inside else "نه")
print("  فیلدها →", "هست" if ok else "نیست")
raise SystemExit(0 if ok else 1)
PY
then
    echo "  ✗ کد هنوز درست نیست. اول point_venv_at_live.sh. متوقف شد."
    exit 1
fi

echo
echo "================================================================"
echo "2) چه راننده‌ای در حال اجراست؟"
echo "================================================================"
PIDS=$(pgrep -f 'daytrade_(multi_symbol|gold_demo)_live\.py' 2>/dev/null || true)
if [ -z "${PIDS}" ]; then
    echo "  هیچ راننده‌ای در حال اجرا نیست."
else
    for p in $PIDS; do
        started=$(ps -o lstart= -p "$p" 2>/dev/null || echo "?")
        cmd=$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-90)
        echo "  PID $p  شروع: $started"
        echo "      $cmd"
    done
    echo
    echo "  ★ این پروسه‌ها کد قدیمی را در حافظه دارند (شروع‌شده قبل از تعمیر)."
fi

echo
echo "================================================================"
echo "3) آخرین ردیف لاگ"
echo "================================================================"
F="$LOG/multi_symbol_aw_v5_trades.jsonl"
if [ -f "$F" ]; then
    total=$(wc -l < "$F")
    has=$(grep -c 'peak_favorable' "$F" 2>/dev/null || true)
    echo "  کل ردیف‌ها: $total"
    echo "  ردیف‌های دارای peak_favorable: ${has:-0}"
    if [ "${has:-0}" -eq 0 ]; then
        echo "  → هیچ ردیفی فیلد را ندارد (هنوز چیزی با کد نو بسته نشده)"
    fi
else
    echo "  فایل لاگ نیست: $F"
fi

echo
echo "================================================================"
echo "4) اقدام"
echo "================================================================"
if [ "${1:-}" = "--stop" ]; then
    if [ -z "${PIDS}" ]; then
        echo "  چیزی برای بستن نیست."
    else
        for p in $PIDS; do
            kill "$p" 2>/dev/null && echo "  بستم PID $p"
        done
        sleep 2
        LEFT=$(pgrep -f 'daytrade_(multi_symbol|gold_demo)_live\.py' 2>/dev/null || true)
        if [ -n "${LEFT}" ]; then
            echo "  ⚠ باز هم زنده: $LEFT — با kill -9 نزن مگر خودت بخواهی؛"
            echo "    ممکن است وسط یک معامله باشد و ردیف ناقص بنویسد."
        else
            echo "  ✓ همه بسته شدند."
        fi
    fi
    echo
    echo "  حالا این دو را در دو ترمینال جدا اجرا کن:"
else
    echo "  برای بستن آن‌ها:  bash $0 --stop"
    echo "  یا خودت در ترمینالشان Ctrl+C بزن."
fi

cat <<'EOF'

  ── ترمینال ۱: چند-نمادی ──
  cd ~/trade-mcp-live
  .venv/bin/python scripts/daytrade_multi_symbol_live.py --preset all --model v5_m5_pullback --record

  ── ترمینال ۲: طلا ──
  cd ~/trade-mcp-live
  .venv/bin/python scripts/daytrade_gold_demo_live.py --risk-mult 1 --model v5_m5_pullback --record --execute-demo

  بعد از ~۱۶ دقیقه، اولین کلوز:
  tail -1 ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl | grep -c peak_favorable
EOF

echo
echo "  هیچ پروسه‌ای بدون گفتن --stop بسته نمی‌شود."
