#!/usr/bin/env bash
# Stage 1 of the update ritual: stop the Studio, nothing else.
#
# Order matters and it is fixed (see scripts/restart_all.sh):
#   1. stop the Studio        <- this file
#   2. stop the engines       <- scripts/stop_engines.sh (STOP file, keeps positions, exit)
#   3. download the new code  <- git pull --ff-only
#   4. start the Studio again <- scripts/restart_studio.sh
#
# The Studio must die first: it holds the port and it is the parent of any
# engine it started itself, so pulling "under" it produced the classic
# "studio opens with the old code" and half-stopped engines.
#
#   bash scripts/stop_studio.sh
#   STUDIO_PORT=8796 bash scripts/stop_studio.sh
#   FORCE=1 bash scripts/stop_studio.sh      # SIGKILL after 10 s
set -u
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/lib_procs.sh
. "$REPO/scripts/lib_procs.sh"
PORT="${STUDIO_PORT:-8795}"
PATTERN="${STUDIO_PATTERN:-run_trading_studio.py}"
say() { printf '%s\n' "$*"; }

say "stopping the Studio"
if any_matching_python "$PATTERN"; then
  say "      found: $(for p in $(pids_matching_python "$PATTERN"); do tr '\0' ' ' < "/proc/$p/cmdline" | cut -c1-120; echo; done | tr '\n' ' ')"
  if stop_matching_python "$PATTERN" 10 "${FORCE:-0}"; then
    say "      Studio stopped"
  else
    say "      WARNING: still alive after 10 s. What it is waiting on:"
    for p in $(pids_matching_python "$PATTERN"); do
      why_alive "$p" | sed 's/^/        /'
    done
    say "      the Studio log says (last 3 lines):"
    tail -n 3 "${STUDIO_LOG:-$REPO/boot.log}" 2>/dev/null | sed 's/^/        /'
    if tail -n 3 "${STUDIO_LOG:-$REPO/boot.log}" 2>/dev/null | grep -q "Shutting down"; then
      say "      It already printed 'Shutting down...' and is still here: that is the"
      say "      old-build deadlock in server.shutdown() (fixed: the launcher now"
      say "      returns immediately). Either update and re-run, or:"
    else
      say "      It is still stopping its child engines, or an old build is in place."
    fi
    say "      FORCE=1 bash scripts/stop_studio.sh SIGKILLs it; engines and their"
    say "      positions are untouched (they keep SL/TP on the broker)."
    say "      Studio is STILL RUNNING"
    exit 1
  fi
else
  say "      no Studio was running"
fi

# The socket can outlive the process for a moment; the next start on the same
# port then fails with "Address already in use".
port_busy() { command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":$PORT "; }
if port_busy; then
  say "      waiting for port $PORT to be released..."
  for _ in $(seq 1 30); do port_busy || break; sleep 0.5; done
  if port_busy; then
    say "      WARNING: port $PORT is still taken by:"
    ss -ltnp 2>/dev/null | grep ":$PORT " | sed 's/^/        /'
  else
    say "      port $PORT free"
  fi
else
  say "      port $PORT free"
fi
exit 0
