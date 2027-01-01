#!/usr/bin/env bash
# Candle Replay Studio for the scalp engine.
#
# Default: use the May 2026 Dukascopy tick set when it is available, and load
# only those days (not the other months in the same source folder).
#   bash scripts/run_scalp_studio.sh              # port 8767
#   PORT=8769 bash scripts/run_scalp_studio.sh    # another port
#   NOV_DEC=1 bash scripts/run_scalp_studio.sh    # legacy Nov+Dec history data
#
# MAY_SOURCE_DIR can point at a folder containing XAUUSD_duka_2026-05-*.jsonl.gz.
# The May files are exposed through temporary symlinks; source data is not changed.
set -u
cd "$(dirname "$0")/.." || exit 1
PORT="${PORT:-8767}"
SYMBOL="all"
MAX_TICKS=10000000
TICK_DIRS=(history/2026-11 history/2026-12)

# Prefer an explicit source, then the standard local May/source folders.  The
# find fallback also supports a laptop layout where the daily files are elsewhere
# below the home directory.  No files are downloaded or synthesized here.
may_source() {
  if [ -n "${MAY_SOURCE_DIR:-}" ]; then
    printf '%s\n' "$MAY_SOURCE_DIR"
    return 0
  fi
  local candidate one
  for candidate in \
    "$HOME/may_1s_data" \
    "$HOME/xau_1s_data/XAUUSD_duka" \
    "$HOME/xau_1s_data/XAUUSD_may"; do
    if [ -d "$candidate" ]; then
      local files=("$candidate"/XAUUSD_duka_2026-05-*.jsonl.gz)
      if [ -e "${files[0]}" ]; then
        printf '%s\n' "$candidate"
        return 0
      fi
    fi
  done
  one=$(find -L /home -maxdepth 6 \
    -name 'XAUUSD_duka_2026-05-01.jsonl.gz' -print -quit 2>/dev/null)
  if [ -n "$one" ]; then
    dirname "$one"
    return 0
  fi
  return 1
}

if [ "${NOV_DEC:-0}" != "1" ]; then
  if ! MAY_SOURCE=$(may_source); then
    echo "May 2026 Dukascopy tick data was not found under /home." >&2
    echo "Set MAY_SOURCE_DIR to the folder containing the May files, or use NOV_DEC=1 for legacy Nov+Dec data." >&2
    exit 1
  fi
  MAY_SOURCE=$(cd "$MAY_SOURCE" 2>/dev/null && pwd) || {
    echo "May tick folder is not readable: $MAY_SOURCE" >&2
    exit 1
  }
  shopt -s nullglob
  may_files=("$MAY_SOURCE"/XAUUSD_duka_2026-05-*.jsonl.gz)
  if [ "${#may_files[@]}" -ne 26 ]; then
    echo "Expected 26 May 2026 Dukascopy tick files in $MAY_SOURCE; found ${#may_files[@]}." >&2
    echo "Set NOV_DEC=1 to use the legacy Nov+Dec data instead." >&2
    exit 1
  fi
  MAY_DIR=$(mktemp -d)
  for f in "${may_files[@]}"; do
    if [ ! -f "$f" ]; then
      echo "May tick file is not readable: $f" >&2
      exit 1
    fi
    ln -s "$f" "$MAY_DIR/$(basename "$f")"
  done
  SYMBOL="XAUUSD_duka"
  MAX_TICKS=20000000
  TICK_DIRS=("$MAY_DIR")
  echo "May 2026 data: $MAY_SOURCE · 26 files · read-only replay"
fi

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

args=(--host 0.0.0.0 --port "$PORT" --symbol "$SYMBOL" --max-ticks "$MAX_TICKS")
for dir in "${TICK_DIRS[@]}"; do
  args+=(--tick-dir "$dir")
done
exec "$PYTHON" scripts/candle_replay_studio.py "${args[@]}" "$@"
