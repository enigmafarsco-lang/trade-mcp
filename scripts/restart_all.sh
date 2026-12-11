#!/usr/bin/env bash
# One command, one path, no options:
#
#   cd ~/trade-mcp && bash scripts/restart_all.sh
#
# What it always does, in this order:
#
#   1. download   git pull --ff-only origin <branch>   (latest code on disk first)
#   2. stop       the old Studio, then the four engines (STOP file: each engine
#                 keeps its positions (SL/TP stay on the
#                 broker), logs them, exits)
#   3. deploy     the repo's MQL5 files into the MT5 data folder (a git pull
#                 does NOT do this: the terminal reads its own MQL5 folder, not
#                 this checkout) and say whether the .ex5 is newer than the .mq5
#   4. start      the Studio from the new code, which starts all four engines
#                 by itself as soon as the TradeMCPFile EA answers
#
# There is nothing to choose: no flags, no switches, no questions. If the
# download fails (offline, or local edits in the way) the script stops before
# touching the running Studio, so you never lose a working session for nothing.
#
# Started by hand, by a desktop shortcut or at login — always the same result.
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
BRANCH="arena/9bbc2e2a-trade-mcp"
say() { printf '%s\n' "$*"; }

if [ "$#" -gt 0 ]; then
  say "[1/4] note: this script takes no options — running the full update anyway"
fi

# Keep the Studio's MQL5/Files directory visible to the engines it will start.
[ -n "${TRADE_MCP_FILES_DIR:-}${FILES_DIR:-}" ] || \
  export TRADE_MCP_FILES_DIR="/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files"

# shellcheck source=scripts/lib_procs.sh
. "$REPO/scripts/lib_procs.sh"

# ------------------------------------------------------- 1. download the code
say ""
say "=== 1/4 download the latest code"
say "    branch: $BRANCH   (current: $(git rev-parse --abbrev-ref HEAD) @ $(git log -1 --format='%h %s'))"
cur="$(git rev-parse --abbrev-ref HEAD)"
if [ "$cur" != "$BRANCH" ]; then
  say "    note: this checkout is on '$cur'; pulling '$BRANCH' into it would mix"
  say "          two lines of work. Switch first, then run this again:"
  say "          git checkout $BRANCH"
  exit 1
fi
if ! git pull --ff-only --no-rebase origin "$BRANCH" 2>&1 | sed 's/^/    /'; then
  say "    DOWNLOAD FAILED — nothing was stopped, your Studio and engines keep running."
  say "    Usually: no network, or local edits that block a fast-forward."
  git status --short | head -5 | sed 's/^/      /'
  exit 1
fi
say "    now on: $(git log -1 --format='%h %s')"

# ------------------------------------------------------ 2. stop what is running
say ""
say "=== 2/4 stop the old Studio and the engines"
bash "$REPO/scripts/stop_studio.sh" || {
  say ""
  say "    The old Studio is still holding port 8795, so it would keep serving the"
  say "    OLD code. Its process id(s):"
  for p in $(pids_matching_python "${STUDIO_PATTERN:-run_trading_studio.py}"); do
    why_alive "$p" | sed 's/^/      /'
  done
  say ""
  say "    Usually it is busy stopping its own child engines (that is bounded now)."
  say "    Wait a few seconds and run the same command again — it is safe to repeat:"
  say "      bash scripts/restart_all"
  say "    Nothing was killed and no position was closed."
  exit 1
}
bash "$REPO/scripts/stop_engines.sh" || {
  say "    an engine did not exit — see the lines above (nothing was killed)."
  say "    run: FORCE=1 bash scripts/stop_engines.sh"
  exit 1
}

# ------------------------------------------------- 3. put the MQL5 files in MT5
say ""
say "=== 3/4 put the MT5 scripts where MetaTrader looks"
. "$REPO/scripts/lib_mt5_deploy.sh"
mql5_deploy_all "$TRADE_MCP_FILES_DIR"

# --------------------------------------------------- 4. start the new version
say ""
say "=== 4/4 start the Studio (it starts the four engines by itself)"
export PYTHONDONTWRITEBYTECODE=1
PULL=0 exec bash "$REPO/scripts/restart_studio.sh"
