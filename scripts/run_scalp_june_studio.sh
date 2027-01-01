#!/usr/bin/env bash
# موتور اسکالپ روی داده‌های ژوئن ۲۰۲۶ (Dukascopy یک‌ثانیه‌ای، ۲۶ روز کاری) — همان تنظیم منتخب ژوئن.
# پیش از اجرا: پوشهٔ روزهای ژوئن را بساز (فایل‌ها بیرون از مخزن هستند):
#   mkdir -p ~/xau_1s_data/XAUUSD_june && ln -sf ~/xau_1s_data/XAUUSD_duka/XAUUSD_duka_2026-06-*.jsonl.gz ~/xau_1s_data/XAUUSD_june/
#   bash scripts/run_scalp_june_studio.sh      # پورت 8767
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8767}"
DIR="${JUNE_DIR:-$HOME/xau_1s_data/XAUUSD_june}"
if command -v fuser >/dev/null 2>&1; then fuser -k "${PORT}/tcp" 2>/dev/null || true; fi
sleep 1
if [ -z "${PYTHON:-}" ]; then
  if [ -x .venv/bin/python ]; then PYTHON=".venv/bin/python"; else PYTHON="python3"; fi
fi
echo "Interpreter: $PYTHON · port $PORT · داده: $DIR"
exec "$PYTHON" scripts/candle_replay_studio.py --host 0.0.0.0 --port "$PORT" \
  --symbol XAUUSD_duka --tick-dir "$DIR" --max-ticks 10000000 "$@"
