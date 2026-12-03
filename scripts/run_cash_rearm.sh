#!/usr/bin/env bash
# Read-only recorder replay from the owner's existing Git checkout; no pip or services.
set -euo pipefail
umask 077
program=offline_cash_rearm
extra=()
if [[ ${1:-} == --overlap ]]; then
    shift
    program=offline_same_symbol_overlap
    extra+=("scripts/$program.py")
fi
repo=$(git rev-parse --show-toplevel)
rev=$(git -C "$repo" rev-parse --verify "${RESEARCH_REV:-HEAD}^{commit}")
logs=$(realpath -e -- "${OWNER_LOGS_DIR:-$HOME/trade-mcp-live/logs}")
tmp=$(realpath -e -- "${TMPDIR:-/tmp}")
[[ "$logs" != / && "$tmp/" != "$logs/"* && "$tmp/" != "$repo/"* ]] || { echo 'Choose a scratch parent outside the logs and checkout.' >&2; exit 2; }
work=$(mktemp -d "$tmp/cash-protocol.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
git -C "$repo" archive "$rev" src/trade_mcp scripts/inspect_owner_logs.py "${extra[@]}" \
    scripts/offline_{cash_rearm,owner_regimes,m5_turn_ladder,m1_basket_audit}.py | tar -xf - -C "$work"
printf 'Offline %s %s; verified receipts only; no orders.\n' "$program" "$rev" >&2
TMPDIR="$tmp" RESEARCH_REV="$rev" python3 -I -S -B "$work/scripts/$program.py" "$@" --logs-dir "$logs"
