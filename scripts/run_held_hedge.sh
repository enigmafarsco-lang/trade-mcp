#!/usr/bin/env bash
# Execute only the specified offline programs from a verified git object, never the live checkout.
set -euo pipefail
umask 077
repo=$(git rev-parse --show-toplevel)
rev=$(git -C "$repo" rev-parse --verify "${RESEARCH_REV:-HEAD}^{commit}")
tmp=$(realpath -e -- "${TMPDIR:-/tmp}")
args=("$@")
program=offline_held_hedge
if [[ ${1:-} == --probes ]]; then
    shift; args=("$@"); program=probe_native_stop_start
else
    logs=$(realpath -e -- "${OWNER_LOGS_DIR:-$HOME/trade-mcp-live/logs}")
    [[ $logs != / && "$tmp/" != "$logs/"* ]] || { echo 'Choose scratch outside logs.' >&2; exit 2; }
    args+=(--logs-dir "$logs")
fi
[[ "$tmp/" != "$repo/"* ]] || { echo 'Choose scratch outside the checkout.' >&2; exit 2; }
work=$(mktemp -d "$tmp/held-protocol.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
git -C "$repo" archive "$rev" src/trade_mcp scripts | tar -xf - -C "$work"
printf 'Offline %s %s; no orders.\n' "$program" "$rev" >&2
unset TRADE_MCP_GOLD_M5_COUNTER_STREAK TRADE_MCP_GOLD_M5_ATR_LEN
TMPDIR="$tmp" RESEARCH_REV="$rev" python3 -I -S -B "$work/scripts/$program.py" "${args[@]}"
