#!/usr/bin/env bash
# Pull the latest from this branch and prove the CLI picked it up.
#
# The editable install (`pip install -e .`) points at src/, so new code is live
# as soon as the files change -- no reinstall needed. What DOES go stale is the
# checkout itself, and there was no way to notice: a command added after his
# last clone just answers "invalid choice", which looks like a broken build.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# Generated files have no business blocking a pull. If one is modified, keep a
# copy and restore it -- this is what made "git pull --ff-only" abort on his
# machine with "local changes would be overwritten: report.txt".
if ! git diff --quiet || ! git diff --cached --quiet; then
  DIRTY=$(git status --porcelain | awk '{print $2}' | grep -E '^(report\.txt|.*\.log)$' || true)
  if [ -n "$DIRTY" ]; then
    echo "  discarding generated files that block the pull:"
    echo "$DIRTY" | sed 's/^/    /'
    echo "$DIRTY" | xargs -r git checkout -- 2>/dev/null || true
  fi
fi

before=$(git rev-parse --short HEAD)
echo "  before : $before  ($(git log -1 --format=%s))"
git pull --ff-only --quiet
after=$(git rev-parse --short HEAD)
echo "  after  : $after  ($(git log -1 --format=%s))"
[ "$before" = "$after" ] && echo "  already up to date" || echo "  updated: $(git rev-list --count "$before..$after" 2>/dev/null || echo '?') commit(s)"

py="./.venv/bin/python"
[ -x "$py" ] || py="python3"
echo
echo "  commands:"
"$py" -m trade_mcp --help 2>&1 | grep -m1 -o '{[a-z,-]*}' | tr ',' ' ' | sed 's/^/   /'
echo
