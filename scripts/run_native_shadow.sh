#!/usr/bin/env bash
# Fresh read-only capture or strictly offline readout; never launch/replace a trading worker.
set -euo pipefail
umask 077
case "${1:-}" in
  capture) program=capture_native_shadow ;;
  read) program=read_native_shadow ;;
  *) echo 'Usage: run_native_shadow.sh capture [--minutes N ...] | read --fee-per-lot N [--pairs]' >&2; exit 2 ;;
esac
shift
repo=$(git rev-parse --show-toplevel)
rev=$(git -C "$repo" rev-parse --verify "${RESEARCH_REV:-HEAD}^{commit}")
tmp=$(realpath -e -- "${TMPDIR:-/tmp}")
data=$(realpath -m -- "${NATIVE_SHADOW_DIR:-$HOME/.local/share/trade-mcp/native-shadow-v1}")
[[ "$tmp/" != "$repo/"* && "$data/" != "$repo/"* && $data != / ]] || { echo 'Use private storage outside the checkout.' >&2; exit 2; }
work=$(mktemp -d "$tmp/native-protocol.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
git -C "$repo" archive "$rev" src/trade_mcp scripts reports/paper_live/alpari_wave_symbols_scan.json | tar -xf - -C "$work"
args=("$@")
if [[ $program == capture_native_shadow ]]; then
    args+=(--env-file "${NATIVE_SHADOW_ENV_FILE:-$repo/.env}")
fi
printf '%s | revision=%s | traces=%s | orders=0\n' "$program" "$rev" "$data" >&2
RESEARCH_REV="$rev" python3 -I -S -B "$work/scripts/$program.py" "${args[@]}" --dir "$data"
