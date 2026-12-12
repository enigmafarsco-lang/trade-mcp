#!/usr/bin/env bash
# Shared process helpers for the stop/restart scripts. Sourced, not executed.
#
# Why this exists: `pgrep -f champions_live_trader` and `pkill -f
# run_trading_studio.py` also match any SHELL whose command line merely
# mentions the name — including the terminal that launched the script (killing
# it kills your session) and the `bash -l -c "...pkill -f ..."` wrapper. So a
# PID is only accepted when argv[0] is a python interpreter.

# pids_matching_python <pattern> -> one PID per line
pids_matching_python() {
  pattern="$1"
  for p in $(pgrep -f "$pattern" 2>/dev/null); do
    [ "$p" = "$$" ] && continue
    [ "$p" = "$PPID" ] && continue
    # The process can exit between pgrep and this read (a restart reaps old
    # workers), and `tr: /proc/NNNN/cmdline: No such file or directory` in the
    # operator's output looks like a failure of the script rather than a
    # process that simply went away. 2>/dev/null is not enough: bash reports a
    # missing redirection target itself, so test the file first.
    [ -r "/proc/$p/cmdline" ] || continue
    first="$(tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null | head -n 1)"
    case "$first" in
      *python*|python*) printf '%s\n' "$p" ;;
    esac
  done
}

# any_matching_python <pattern> -> 0 when at least one real engine/studio runs
any_matching_python() {
  [ -n "$(pids_matching_python "$1")" ]
}

# stop_matching_python <pattern> <grace_seconds> <hard:0|1>
# TERM, wait for the grace period, SIGKILL only when asked. Returns 0 when
# nothing is left, 1 when processes are still alive.
# why_alive <pid>: one line on what a process is doing right now — so "still
# alive" is never a mystery (2026-12-11: the Studio was waiting on its engines).
why_alive() {
  local p="$1" st="" wchan="" cmd=""
  st="$(sed 's/.*) //' "/proc/$p/stat" 2>/dev/null | cut -d' ' -f1)"
  wchan="$(cat "/proc/$p/wchan" 2>/dev/null)"
  cmd="$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-90)"
  if [ -n "$wchan" ]; then
    printf '%s  state=%s  waiting-on=%s  cmd=%s\n' "$p" "${st:-?}" "$wchan" "$cmd"
  else
    printf '%s  state=%s  cmd=%s\n' "$p" "${st:-?}" "$cmd"
  fi
}

stop_matching_python() {
  pattern="$1"
  grace="${2:-10}"
  hard="${3:-0}"
  pids="$(pids_matching_python "$pattern" | tr '\n' ' ')"
  [ -z "${pids// /}" ] && return 0
  # shellcheck disable=SC2086
  kill $pids 2>/dev/null
  i=0
  while [ "$i" -lt "$((grace * 2))" ]; do
    any_matching_python "$pattern" || return 0
    sleep 0.5
    i=$((i + 1))
  done
  if [ "$hard" = "1" ]; then
    pids="$(pids_matching_python "$pattern" | tr '\n' ' ')"
    # shellcheck disable=SC2086
    [ -n "${pids// /}" ] && kill -9 $pids 2>/dev/null
    sleep 1
  fi
  any_matching_python "$pattern" && return 1
  return 0
}
