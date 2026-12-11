#!/usr/bin/env bash
# Stage 2 of the update ritual: stop the four champion engines the safe way.
#
# A STOP file makes the engine log what it still holds and exit on its own.
# It does NOT close anything: closing an open trade is a human decision, and
# the broker-side SL/TP keep protecting the position while the engine is down.
# (Until 2026-12-11 a stop closed the open position — ETHEREUM_i 414139519 was
# flattened by the stop itself, and then the stop could not be undone.)
#
#   bash scripts/stop_engines.sh
#
# Recovery only (not part of the normal update): if an engine refuses to exit,
#   FORCE=1 bash scripts/stop_engines.sh   # SIGKILL leftovers, does NOT flatten
#
# Run it BEFORE git pull / before starting anything again. The STOP files are
# removed after a confirmed exit, otherwise the next engine start would exit
# immediately ("STOP file found -> exit WITHOUT closing").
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

say "stopping the champion engines (STOP file -> keep positions, exit)"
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
  # An engine started by an older checkout, or killed mid-flight, leaves its
  # STOP file behind. The next start then refuses to run and the screen shows
  # "0/4" with no reason — the Studio is gated on a file nobody remembers
  # writing (2026-12-11). Nothing is running, so a STOP file protects nothing.
  stale=0
  for d in "${DIRS[@]}"; do
    if [ -f "$d/STOP" ]; then
      rm -f "$d/STOP"
      say "      $d/STOP was left over from an earlier stop and would have blocked the next start -> removed"
      stale=$((stale + 1))
    fi
  done
  [ "$stale" = "0" ] || say "      (nothing was running, so no trade was touched)"
  say "      no champions_live_trader process is running"
  exit 0
fi

say "      waiting up to ${WAIT}s for the engines to log what they hold and exit..."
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
  say "      It is probably still finishing a broker round-trip. Nothing was killed."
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
