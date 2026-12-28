#!/usr/bin/env bash
# Run Candle Replay Studio (Spike motor tab) on port 8766 with the
# Nov+Dec 2026 Alpari ticks committed under history/.
#
#   bash scripts/run_spike_studio.sh            # port 8766 (default)
#   PORT=8765 bash scripts/run_spike_studio.sh  # another port
#   bash scripts/run_spike_studio.sh --tick-dir history/2026-06  # extra args appended
#
# Browser (same machine): http://127.0.0.1:8766  ->  tab «موتور اسپایک»
# Note: --symbol all is required here: history/*/ticks.csv.gz has no symbol
# in its filename/folder, so the studio discovers 0 files with XAUUSD_i.
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8766}"

# Close whatever listens on $PORT (a previous studio), if anything.
if command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" 2>/dev/null || true
elif command -v ss >/dev/null 2>&1; then
  for pid in $(ss -ltnp 2>/dev/null | grep ":${PORT} " | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u); do
    kill "$pid" 2>/dev/null || true
  done
fi
sleep 1

# Interpreter: $PYTHON if you set it, else the repo virtualenv (fastest), else
# python3. numpy only speeds the basket tab up; without it the tab still works
# through the pure-python fallback.
if [ -z "${PYTHON:-}" ]; then
  if [ -x .venv/bin/python ]; then PYTHON=".venv/bin/python"; else PYTHON="python3"; fi
fi
echo "Interpreter: $PYTHON · port $PORT"

exec "$PYTHON" scripts/candle_replay_studio.py --host 0.0.0.0 --port "$PORT" \
  --symbol all \
  --tick-dir history/2026-11 \
  --tick-dir history/2026-12 \
  --max-ticks 10000000 "$@"
