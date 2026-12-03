#!/usr/bin/env bash
# Run the stored-tape study from one Git object. No installation, worker, terminal or network.
set -euo pipefail
umask 077
repo=$(git rev-parse --show-toplevel)
rev=$(git -C "$repo" rev-parse --verify "${RESEARCH_REV:-HEAD}^{commit}")
logs=${OWNER_LOGS_DIR:-"$HOME/trade-mcp-live/logs"}
[[ -d "$logs" ]] || { printf 'Missing historical logs: %s\n' "$logs" >&2; exit 2; }
logs=$(realpath -e -- "$logs")
tmp=$(realpath -e -- "${TMPDIR:-/tmp}")
[[ $logs != / && "$tmp/" != "$logs/"* && "$tmp/" != "$repo/"* ]] || { echo 'Choose scratch outside logs and checkout.' >&2; exit 2; }
work=$(mktemp -d "$tmp/native-red-protocol.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
git -C "$repo" archive "$rev" src/trade_mcp scripts | tar -xf - -C "$work"
unset TRADE_MCP_GOLD_M5_ATR_LEN TRADE_MCP_GOLD_M5_COUNTER_STREAK
printf 'Stored quotes only | revision=%s | orders=0\n' "$rev" >&2
TMPDIR="$tmp" RESEARCH_REV="$rev" python3 -I -S -B "$work/scripts/offline_native_red_replay.py" "$@" --logs-dir "$logs"
