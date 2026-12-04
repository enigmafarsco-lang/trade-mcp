#!/bin/bash
# قبل از ری‌استارت راننده: آیا کد نو واقعاً سالم است؟
#
#   bash scripts/preflight_restart.sh
#
# چرا: همگام‌سازی ۱۰۹ فایل را روی کد در حال اجرا نوشت. اگر حتی یکی از
# آن‌ها با موتور زنده نخواند، ری‌استارت یعنی راننده بالا نمی‌آید — و تو
# دو ساعت فرصت نداری. این اسکریپت هیچ چیزی را ری‌استارت نمی‌کند.

set -u
LIVE="${HOME}/trade-mcp-live"
VENV="$LIVE/.venv"
FAIL=0

echo "================================================================"
echo "PREFLIGHT  —  آیا کد نو بالا می‌آید؟"
echo "================================================================"

if [ ! -x "$VENV/bin/python" ]; then
    echo "  ✗ $VENV/bin/python نیست. متوقف شد."
    exit 1
fi

echo
echo "1) ایمپورت"
echo "---------------------------------------------------------------"
if "$VENV/bin/python" -c "import sys; sys.path.insert(0,'$LIVE/src'); import trade_mcp; print('  ✓ trade_mcp:', trade_mcp.__file__)" 2>&1; then
    :
else
    echo "  ✗ ایمپورت شکست خورد."
    FAIL=1
fi

echo
echo "2) موتور"
echo "---------------------------------------------------------------"
"$VENV/bin/python" - <<'PY' || FAIL=1
import sys, os
sys.path.insert(0, os.path.join(os.environ["HOME"], "trade-mcp-live", "src"))
try:
    from trade_mcp.m5_candle_trend_engine import M5CandleTrendEngine
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS
    print(f"  ✓ M5CandleTrendEngine  ({len(DEFAULT_ALPARI_SPECS)} نماد)")
except Exception as e:
    print(f"  ✗ {type(e).__name__}: {e}")
    raise SystemExit(1)
PY

echo
echo "3) پرچم --exclude در راننده"
echo "---------------------------------------------------------------"
D="$LIVE/scripts/daytrade_multi_symbol_live.py"
if [ ! -f "$D" ]; then
    echo "  ✗ فایل راننده نیست: $D"
    FAIL=1
elif "$VENV/bin/python" "$D" --help 2>&1 | grep -q -- "--exclude"; then
    echo "  ✓ --exclude در --help هست"
else
    echo "  ✗ --exclude در --help نیست — کد راننده قدیمی است."
    FAIL=1
fi

echo
echo "4) ری‌استارت‌کننده"
echo "---------------------------------------------------------------"
R="$LIVE/scripts/restart_live_drivers.sh"
N=$(grep -c "exclude" "$R" 2>/dev/null || echo 0)
if [ "${N:-0}" -gt 0 ]; then
    echo "  ✓ restart_live_drivers.sh شامل exclude است ($N بار)"
else
    echo "  ✗ restart_live_drivers.sh پرچم را ندارد."
    FAIL=1
fi

echo
echo "5) بارگذاری کامل راننده (بدون اجرا)"
echo "---------------------------------------------------------------"
"$VENV/bin/python" - <<PY || FAIL=1
import sys, os, importlib.util
sys.path.insert(0, os.path.join(os.environ["HOME"], "trade-mcp-live", "src"))
path = "$D"
spec = importlib.util.spec_from_file_location("drv", path)
m = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(m)
    print("  ✓ فایل راننده کامل بارگذاری شد (هیچ چیز اجرا نشد)")
except SystemExit:
    print("  ✓ فایل راننده بارگذاری شد (خودش exit کرد — طبیعی)")
except Exception as e:
    print(f"  ✗ {type(e).__name__}: {e}")
    raise SystemExit(1)
PY

echo
echo "================================================================"
if [ "$FAIL" -eq 0 ]; then
    echo "  ✓ همه‌چیز سالم است. ری‌استارت امن است."
    echo
    echo "  bash scripts/restart_live_drivers.sh --stop"
    echo "  bash scripts/restart_live_drivers.sh --exclude AUDJPY_i US30_i"
else
    echo "  ✗ چیزی شکست خورد. ری‌استارت نکن."
    echo
    LAST=$(ls -1d "${HOME}"/trade-mcp-live-backup-* 2>/dev/null | tail -1)
    if [ -n "${LAST:-}" ]; then
        echo "  آخرین بکاپ: $LAST"
        echo "  برگرد به بکاپ:"
        echo "      cp -a $LAST/scripts/* ~/trade-mcp-live/scripts/"
        echo "      cp -a $LAST/src/*     ~/trade-mcp-live/src/"
    else
        echo "  ⚠ هیچ بکاپی پیدا نشد."
    fi
    echo "  راننده‌ی در حال اجرا هنوز کد قدیمی را در حافظه دارد و سالم است."
fi
echo "================================================================"
exit "$FAIL"
