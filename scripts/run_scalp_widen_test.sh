#!/usr/bin/env bash
# نسخهٔ تست: همان پنل اسکالپ، ولی موتور با قاعدهٔ «باز شدن فاصله» (۸ کندل، ۱٫۵ دلار، SL=۲، min_gap=0) اجرا می‌شود.
# پنل دست‌نخورده نشان می‌دهد؛ مقادیر اجباری از SCALP_FORCE_JSON می‌آیند. پورت ۸۷۶۹، جدا از نسخهٔ اصلی.
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8769}"
DIR="${JUNE_DIR:-$HOME/xau_1s_data/XAUUSD_june}"
if command -v fuser >/dev/null 2>&1; then fuser -k "${PORT}/tcp" 2>/dev/null || true; fi
sleep 1
PYTHON=".venv/bin/python"; [ -x "$PYTHON" ] || PYTHON="python3"
export SCALP_FORCE_JSON='{"entry_mode":"widen","widen_bars":8,"widen_abs":1.5,"widen_atr":0.0,"min_gap_atr":0.0,"tangle_atr":0.0,"cross_lookback":0,"retreat_frac":0.0,"sl_atr":2.0}'
echo "Interpreter: $PYTHON · port $PORT · داده: $DIR · force: $SCALP_FORCE_JSON"
exec "$PYTHON" scripts/candle_replay_studio.py --host 0.0.0.0 --port "$PORT" --symbol XAUUSD_duka --tick-dir "$DIR" --max-ticks 10000000 "$@"
