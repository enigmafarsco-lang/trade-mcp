#!/usr/bin/env bash
# Offline only. Archive exactly the requested code from the owner's existing Git checkout.
set -euo pipefail
umask 077
case "${1:-}" in
  --plan|--run) [[ $# == 1 ]] || { echo 'Specify just --plan or --run.' >&2; exit 2; } ;;
  *) echo 'Usage: run_t2_holdout.sh --plan | --run' >&2; exit 2 ;;
esac
repo=$(git rev-parse --show-toplevel)
rev=$(git -C "$repo" rev-parse --verify "${RESEARCH_REV:-HEAD}^{commit}")
logs=${OWNER_LOGS_DIR:-"$HOME/trade-mcp-live/logs"}
# Use a separate private scratch area, never the input/checkout as a temp directory.
tmp=$(realpath -e -- "${TMPDIR:-/tmp}")
if [[ $1 == --run ]]; then
    input=$(realpath -m -- "$logs")
    [[ "$input" != / && "$tmp/" != "$input/"* ]] || { echo 'Scratch must be outside the logs directory.' >&2; exit 2; }
fi
[[ "$tmp/" != "$repo/"* ]] || { echo 'Scratch must be outside the checkout.' >&2; exit 2; }
work=$(mktemp -d "$tmp/t2-protocol.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
git -C "$repo" archive "$rev" src/trade_mcp scripts/inspect_owner_logs.py \
    scripts/offline_{t2_holdout,owner_regimes,m5_turn_ladder,m1_basket_audit}.py \
    reports/research/owner-handoffs/2026-12-02-c1df09b49223e399/model-summary.jsonl \
    reports/research/20261202-t2-forward-plan.json | tar -xf - -C "$work"
cmd=(python3 -I -S -B "$work/scripts/offline_t2_holdout.py")
"${cmd[@]}" --plan >"$work/current-plan.json"
cmp "$work/current-plan.json" "$work/reports/research/20261202-t2-forward-plan.json"
printf 'Pinned offline protocol %s; no orders.\n' "$rev" >&2
if [[ $1 == --plan ]]; then cat "$work/current-plan.json"; else TMPDIR="$tmp" "${cmd[@]}" --logs-dir "$logs"; fi
