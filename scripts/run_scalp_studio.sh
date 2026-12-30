#!/usr/bin/env bash
# موتور اسکالپ EMA10/EMA20 — Candle Replay Studio روی پورت 8767 با تیک‌های Nov+Dec 2026 داخل history/.
#
#   bash scripts/run_scalp_studio.sh              # پورت 8767
#   PORT=8766 bash scripts/run_scalp_studio.sh     # پورت دیگر
#
# مرورگر (همان ماشین): http://127.0.0.1:8767  ->  تب «موتور اسکالپ» (به‌صورت پیش‌فرض فعال)
# --symbol all لازم است: history/*/ticks.csv.gz نام نماد ندارد.
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8767}"

if command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" 2>/dev/null || true
elif command -v ss >/dev/null 2>&1; then
  for pid in $(ss -ltnp 2>/dev/null | grep ":${PORT} " | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u); do
    kill "$pid" 2>/dev/null || true
  done
fi
sleep 1

if [ -z "${PYTHON:-}" ]; then
  if [ -x .venv/bin/python ]; then PYTHON=".venv/bin/python"; else PYTHON="python3"; fi
fi
echo "Interpreter: $PYTHON · port $PORT"

exec "$PYTHON" scripts/candle_replay_studio.py --host 0.0.0.0 --port "$PORT" \
  --symbol all \
  --tick-dir history/2026-11 \
  --tick-dir history/2026-12 \
  --max-ticks 10000000 "$@"
