#!/usr/bin/env bash
# Daily backup of live-trading state to a separate directory (default: ~/trade-mcp-backups/<UTC-date>/).
# Read-only with respect to the source. Never sends orders, never touches MT5.
# Usage: bash scripts/backup_live_reports.sh [DEST_ROOT] [SOURCE_ROOT]
set -euo pipefail

SRC="${2:-$HOME/trade-mcp-live}"
DEST_ROOT="${1:-$HOME/trade-mcp-backups}"
STAMP=$(date -u +%Y-%m-%dT%H%M%SZ)
DEST="$DEST_ROOT/$STAMP"
mkdir -p "$DEST/logs/studio_state" "$DEST/reports/paper_live" "$DEST/logs_journals"

copy() { # copy $1 -> $2, tolerate missing files
  [ -f "$1" ] && cp --preserve=timestamps "$1" "$2" 2>/dev/null || echo "  skip (unreadable/missing): $1"
}

for f in "$SRC"/logs/studio_state/*.json; do copy "$f" "$DEST/logs/studio_state/"; done
for f in "$SRC"/reports/paper_live/*.json; do copy "$f" "$DEST/reports/paper_live/"; done
for f in "$SRC"/logs/*_trades.jsonl "$SRC"/logs/*_orders.jsonl; do copy "$f" "$DEST/logs_journals/"; done

echo "Backup written to: $DEST"
find "$DEST" -type f | wc -l
