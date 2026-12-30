#!/usr/bin/env bash
# موتور اسکالپ EMA10/EMA20 — Candle Replay Studio روی پورت 8767.
#
#   bash scripts/run_scalp_studio.sh              # پورت 8767
#   PORT=8766 bash scripts/run_scalp_studio.sh     # پورت دیگر
#
# دادهٔ پیش‌فرض: ۶ ماه تیک یک‌ثانیه‌ای XAUUSD (Dukascopy, UTC) در data/duka_1s/XAUUSD_duka
# (ژوئیه تا دسامبر ۲۰۲۶ — با `python3 scripts/prepare_xau_1s.py --from 2026-07-01 --to 2026-12-27 \
#  --out-dir data/duka_1s` ساخته می‌شود؛ ۱۵۳ روز، ~۸٫۹ میلیون quote).
# اگر آن پوشه خالی/نبود، همان مسیر قدیمی: تیک‌های Alpari در history/2026-11 + history/2026-12.
#
# مرورگر: http://127.0.0.1:8767  ->  تب «موتور اسکالپ» (به‌صورت پیش‌فرض فعال)
#   DUKA_DIR=/path/to/XAUUSD_duka bash scripts/run_scalp_studio.sh   # پوشهٔ تیک دیگر
#   MAX_TICKS=6000000 bash scripts/run_scalp_studio.sh               # سقف حافظهٔ کمتر (سبک‌تر)
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8767}"
DUKA_DIR="${DUKA_DIR:-data/duka_1s/XAUUSD_duka}"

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

if compgen -G "${DUKA_DIR}/*.jsonl.gz" >/dev/null 2>&1; then
  # ۸٫۹ میلیون تیک شش‌ماهه؛ بارگذاری اول ~۲٫۵ دقیقه (کش باینری بعدی ~۲۰ ثانیه)، رم اوج ~۲٫۴ گیگ.
  echo "داده: ۶ ماه تیک یک‌ثانیه‌ای Dukascopy (XAUUSD, UTC) · $DUKA_DIR"
  exec "$PYTHON" scripts/candle_replay_studio.py --host 0.0.0.0 --port "$PORT" \
    --symbol XAUUSD_duka \
    --tick-dir "$DUKA_DIR" \
    --max-ticks "${MAX_TICKS:-12000000}" "$@"
else
  # --symbol all لازم است: history/*/ticks.csv.gz نام نماد ندارد.
  echo "داده: Alpari history/2026-11 + history/2026-12 (پوشهٔ شش‌ماههٔ $DUKA_DIR پیدا نشد)"
  exec "$PYTHON" scripts/candle_replay_studio.py --host 0.0.0.0 --port "$PORT" \
    --symbol all \
    --tick-dir history/2026-11 \
    --tick-dir history/2026-12 \
    --max-ticks "${MAX_TICKS:-10000000}" "$@"
fi
