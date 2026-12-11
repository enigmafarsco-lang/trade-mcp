#!/usr/bin/env bash
# The whole update ritual, in the only order that works:
#
#   1. stop the Studio            scripts/stop_studio.sh   (frees the port,
#                                  drops the parent of every auto-started engine)
#   2. stop the engines           scripts/stop_engines.sh  (STOP file: each engine
#                                  flattens only ITS OWN positions, logs, exits)
#   3. download the new code      git pull --ff-only origin <branch>
#   4. start the Studio again     scripts/restart_studio.sh (EA check + open)
#
# Steps 1-2 cannot be swapped with 3: pulling while they run is what produced
# "the Studio opens with the old code" and engines still writing to the old tree.
#
#   bash scripts/restart_all.sh            # asks once, then runs all four
#   bash scripts/restart_all.sh --yes      # no question (login/autostart use)
#   bash scripts/restart_all.sh --dry-run  # only print what would run
#   SKIP_ENGINES=1   bash scripts/restart_all.sh   # keep the engines running
#   SKIP_PULL=1      bash scripts/restart_all.sh   # no network (PULL=0)
#   OPEN=0           bash scripts/restart_all.sh   # do not open the browser
#
# Engines are NOT started again by this script: starting them is always a
# deliberate click in the Studio (or scripts/boot_champions.sh), never a side
# effect of an update.
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
BRANCH="${STUDIO_BRANCH:-arena/9bbc2e2a-trade-mcp}"
say() { printf '%s\n' "$*"; }
run() { say "    \$ $*"; "$@"; }

ASSUME_YES=0
DRY=0
for a in "$@"; do
  case "$a" in
    --yes|-y) ASSUME_YES=1 ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,28p' "${BASH_SOURCE[0]}" | sed -n 's/^# \{0,1\}//p'; exit 0 ;;
    *) say "unknown option: $a (try --help)"; exit 2 ;;
  esac
done

# Report the two things that make an update look broken before touching anything.
say "plan:"
say "  1. stop Studio      scripts/stop_studio.sh"
if [ "${SKIP_ENGINES:-0}" = "1" ]; then
  say "  2. stop engines     SKIPPED (SKIP_ENGINES=1) - they will be flattened by"
  say "                      hand or kept running against the old code"
else
  say "  2. stop engines     scripts/stop_engines.sh (STOP -> flatten own -> exit)"
fi
if [ "${SKIP_PULL:-0}" = "1" ]; then
  say "  3. download code    SKIPPED (SKIP_PULL=1)"
else
  say "  3. download code    git pull --ff-only origin $BRANCH"
fi
say "  4. start Studio     scripts/restart_studio.sh (PULL=0, EA + clock check)"
say ""
# Same default MQL5/Files directory the Studio uses, exported before the state
# report so "engines: ..." and the started Studio agree (and the engines can
# actually find the EA instead of failing with "TRADE_MCP_FILES_DIR is not set").
[ -n "${TRADE_MCP_FILES_DIR:-}${FILES_DIR:-}" ] || \
  export TRADE_MCP_FILES_DIR="/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files"
. "$REPO/scripts/lib_procs.sh"
eng_state=none; any_matching_python champions_live_trader && eng_state=RUNNING
st_state=none; any_matching_python run_trading_studio.py && st_state=RUNNING
say "engines: $eng_state | studio: $st_state" \
    "| branch: $(git rev-parse --abbrev-ref HEAD) @ $(git log -1 --format='%h')"

if [ "$DRY" = "1" ]; then say ""; say "--dry-run: nothing executed"; exit 0; fi

if [ "$ASSUME_YES" != "1" ]; then
  printf 'Continue? engines get their positions closed by their own STOP logic [y/N] '
  read -r ans || ans=""
  case "$ans" in y|Y|yes|YES) : ;; *) say "aborted - nothing was changed"; exit 1 ;; esac
fi

say ""
say "=== 1/4 stop the Studio"
run bash "$REPO/scripts/stop_studio.sh" || { say "Studio did not stop - fix that first (FORCE=1)"; exit 1; }

say ""
if [ "${SKIP_ENGINES:-0}" = "1" ]; then
  say "=== 2/4 stop the engines: SKIPPED"
else
  say "=== 2/4 stop the engines"
  bash "$REPO/scripts/stop_engines.sh" || { say "An engine did not exit - see the lines above. You can re-run with FORCE=1, or stop it by hand."; exit 1; }
fi

say ""
if [ "${SKIP_PULL:-0}" = "1" ]; then
  say "=== 3/4 download the new code: SKIPPED (SKIP_PULL=1)"
else
  say "=== 3/4 download the new code"
  cur="$(git rev-parse --abbrev-ref HEAD)"
  if [ "$cur" != "$BRANCH" ]; then
    say "    WARNING: checkout is on '$cur', not '$BRANCH'."
    say "             run: git checkout $BRANCH && git pull --ff-only origin $BRANCH"
  fi
  before="$(git log -1 --format='%h %s')"
  if git pull --ff-only --no-rebase origin "$BRANCH" 2>&1 | sed 's/^/    /'; then
    after="$(git log -1 --format='%h %s')"
    say "    was: $before"
    say "    now: $after"
    [ "$before" = "$after" ] && say "    (nothing new)"
  else
    say "    WARNING: pull failed (offline or local edits). The code on disk is used:"
    say "             $before"
  fi
fi

say ""
say "=== 4/4 start the Studio"
# exec replaces this shell, but python modules already imported by the probes
# above (from the pre-pull tree) would be inherited: re-import from disk so the
# running Studio is the code that was just pulled, not a cached copy.
export PYTHONDONTWRITEBYTECODE=1
PULL=0 exec bash "$REPO/scripts/restart_studio.sh"
