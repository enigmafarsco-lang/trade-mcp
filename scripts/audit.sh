#!/usr/bin/env bash
# Shadow / clock / other-trades audit of the last hours (read-only).
#
#   bash scripts/audit.sh            # 24 hours, all four engines
#   bash scripts/audit.sh 6          # last 6 hours
#   bash scripts/audit.sh 24 BITCOIN_i
#
# Short name on purpose: the long python path used to arrive in the terminal
# mangled by chat auto-linking (the filename came out wrapped in brackets and a
# URL), and the shell then looked for a file with brackets in its name.
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"
HOURS="${1:-24}"
SYMBOL="${2:-ALL}"
exec "$PY" "$REPO/champions-offline/scripts/champions_audit.py" \
  --hours "$HOURS" --symbol "$SYMBOL"
