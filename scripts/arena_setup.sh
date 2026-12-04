#!/usr/bin/env bash
# One command: make ~/arena-agent, clone this branch into it, install, run tests.
# Then hand it your real trades.csv.
set -euo pipefail

DIR="${HOME}/arena-agent"
BRANCH="arena/0128583f-trade-mcp"
REPO="https://github.com/enigmafarsco-lang/trade-mcp.git"

echo "== 1. folder =="
mkdir -p "$DIR"
cd "$DIR"
echo "   $DIR"

echo "== 2. code =="
if [ -d repo/.git ]; then
  cd repo && git pull --ff-only --quiet
else
  git clone -q -b "$BRANCH" "$REPO" repo
  cd repo
fi
echo "   $(git rev-parse --short HEAD)  $(git log -1 --format=%s)"

echo "== 3. python =="
[ -d .venv ] || python3 -m venv .venv
./.venv/bin/pip install -q -e . 
./.venv/bin/pip install -q pytest
echo "   $(./.venv/bin/python -V)"

echo "== 4. tests =="
./.venv/bin/python -m pytest 2>&1 | tail -2

echo "== 5. commands =="
./.venv/bin/trade-mcp --help 2>&1 | grep -m1 -o '{[a-z,-]*}'

echo
echo "== 6. your data =="
if [ -f "$HOME/lat-audit/trades/trades.csv" ]; then
  cp "$HOME/lat-audit/trades/trades.csv" "$DIR/trades.csv"
  echo "   copied your trades.csv here"
  echo
  echo "   next:"
  echo "     cd $DIR/repo"
  echo "     ./.venv/bin/python scripts/trade_audit.py --csv $DIR/trades.csv"
else
  echo "   no ~/lat-audit/trades/trades.csv found"
  echo "   copy it in, then:"
  echo "     ./.venv/bin/python scripts/trade_audit.py --csv $DIR/trades.csv"
fi
