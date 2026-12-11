#!/usr/bin/env bash
# Stage 2 of the update ritual: stop the four champion engines the safe way.
#
# A STOP file makes the engine flatten ONLY its own positions, log it, and
# exit on its own. Nothing is killed, nothing of yours is touched, and no new
# order is sent. Only if the engine is still alive after STOP_WAIT seconds
# does this script offer (never performs by default) a hard kill.
#
#   bash scripts/stop_engines.sh
#   KEEP_STOP=1 bash scripts/stop_engines.sh   # leave the STOP files in place
#   STOP_WAIT=120 bash scripts/stop_engines.sh # wait longer for the flatten
#   FORCE=1 bash scripts/stop_engines.sh       # SIGKILL the leftovers
#
# Run it BEFORE git pull / before starting anything again. The STOP files are
# removed after a confirmed exit, otherwise the next engine start would exit
# immediately ("STOP file found -> flatten & exit").
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1
# shellcheck source=scripts/lib_procs.sh
. "$REPO/scripts/lib_procs.sh"
WAIT="${STOP_WAIT:-90}"
say() { printf '%s\n' "$*"; }

# state dir -> symbol (keep in sync with champions-offline/scripts/champions_live_trader.py --state-dir)
DIRS=()
for d in live_state live_state_brent live_state_btc live_state_eth; do
  [ -d "champions-offline/$d" ] && DIRS+=("champions-offline/$d")
done

say "stopping the champion engines (STOP file -> flatten own positions -> exit)"
if [ ${#DIRS[@]} -eq 0 ]; then
  say "      no engine state directories under champions-offline/ -> nothing to stop"
  exit 0
fi

running=0
any_matching_python champions_live_trader && running=1

for d in "${DIRS[@]}"; do
  if [ "$running" = "1" ]; then
    : >"$d/STOP"
    say "      $d/STOP written"
  else
    say "      $d: engine not running, no STOP file needed"
  fi
done

if [ "$running" = "0" ]; then
  say "      no champions_live_trader process is running"
  exit 0
fi

say "      waiting up to ${WAIT}s for the engines to close their own positions..."
n=0
while any_matching_python champions_live_trader; do
  n=$((n + 1))
  [ "$n" -ge "$WAIT" ] && break
  sleep 1
done

if any_matching_python champions_live_trader; then
  say "      WARNING: still running after ${WAIT}s:"
  for p in $(pids_matching_python champions_live_trader); do
    tr '\0' ' ' < "/proc/$p/cmdline" | cut -c1-150 | sed 's/^/        /'; echo
  done
  say "      It may be waiting on the broker to fill a close. Nothing was killed."
  if [ "${FORCE:-0}" = "1" ]; then
    say "      FORCE=1 -> SIGKILL (positions are NOT flattened by this!)"
    stop_matching_python champions_live_trader 2 1
  else
    say "      check the logs below, then re-run or use FORCE=1"
  fi
else
  say "      all engines exited by themselves"
fi

for d in "${DIRS[@]}"; do
  say "      --- $d/trader.log (last 4 lines)"
  tail -n 4 "$d/trader.log" 2>/dev/null | sed 's/^/        /'
done

if any_matching_python champions_live_trader; then
  exit 1
fi

if [ "${KEEP_STOP:-0}" = "1" ]; then
  say "      KEEP_STOP=1 -> STOP files left in place (the next start will exit at once)"
else
  rm -f champions-offline/live_state*/STOP
  say "      STOP files removed (required before the next start)"
fi
exit 0
