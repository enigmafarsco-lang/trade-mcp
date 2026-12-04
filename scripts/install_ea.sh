#!/usr/bin/env bash
# Install the file-transport EA into a MetaTrader 5 install, wherever it lives.
#
# Why this exists
# ---------------
# The install sheet said "copy it into MQL5/Experts and press F7". That assumes
# you know which prefix is live and that MetaEditor compiles cleanly on your
# build. On his machine the prefix is on /media, not in ~/.wine, and the folder
# holds .mq5 files with no .ex5 beside them -- written, never compiled. So this
# script finds the prefix itself, backs up anything it overwrites, and tells you
# exactly where the file went and whether a compiler was available.
#
# It never touches the terminal while it is running: writing a new .mq5 beside
# the old one is inert until MetaEditor builds it. No orders. ORDERS=0.
set -uo pipefail

SRC_MQ5="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/mt5-connector/TradeMCPFile.mq5"
EA_NAME="TradeMCPFile"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

say()  { printf '  %s\n' "$*"; }
warn() { printf '  !! %s\n' "$*" >&2; }

[ -f "$SRC_MQ5" ] || { warn "source not found: $SRC_MQ5"; exit 2; }

# An explicit argument wins over discovery. Accept either the prefix root (the
# folder that contains MQL5) or the MQL5 folder itself, because both are what
# people paste.
USE=""
if [ $# -ge 1 ]; then
  arg="${1%/}"
  if   [ -d "$arg/MQL5/Experts" ]; then USE="$arg/MQL5"
  elif [ -d "$arg/Experts" ];      then USE="$arg"
  else warn "no MQL5/Experts under: $arg"; exit 2; fi
fi

# ---------------------------------------------------------------- find prefixes
# A usable prefix is any MQL5/Experts directory that already has this EA in it,
# or failing that, any MetaTrader data folder. Prefer the one that already has
# our EA: that is the install the user is actually working in.
pick="$USE"
ALL_FILES=()
if [ -z "$pick" ]; then
  mapfile -t ALL_FILES < <(
    for root in "$HOME/.wine" /media /mnt /opt /run/media; do
      [ -d "$root" ] || continue
      find "$root" -maxdepth 8 -type d -path '*/MQL5/Files' 2>/dev/null
    done | sort -u
  )

  [ "${#ALL_FILES[@]}" -gt 0 ] || {
    warn "no MQL5/Files directory found under ~/.wine, /media, /mnt, /opt, /run/media"
    warn "pass it by hand: $0 '/path/to/prefix'  (the folder that holds MQL5)"
    exit 2
  }

  for f in "${ALL_FILES[@]}"; do
    if [ -f "$(dirname "$f")/Experts/${EA_NAME}.mq5" ]; then pick="$(dirname "$f")"; fi
  done
  if [ -z "$pick" ] && [ "${#ALL_FILES[@]}" -eq 1 ]; then
    pick="$(dirname "${ALL_FILES[0]}")"
  fi
fi

if [ -z "$pick" ]; then
  warn "several MetaTrader installs found and none already holds ${EA_NAME}.mq5:"
  for f in "${ALL_FILES[@]}"; do say "  $(dirname "$f")"; done
  warn "re-run with the one you use:"; warn "  $0 '$(dirname "${ALL_FILES[0]}")'"
  exit 2
fi

EXPERTS="$pick/Experts"
[ -d "$EXPERTS" ] || { warn "no Experts folder in $pick"; exit 2; }

echo "  prefix : $pick"
echo "  target : $EXPERTS/${EA_NAME}.mq5"

# ------------------------------------------------------------------- copy safely
if [ -f "$EXPERTS/${EA_NAME}.mq5" ] && cmp -s "$SRC_MQ5" "$EXPERTS/${EA_NAME}.mq5"; then
  say "already identical - nothing copied"
else
  if [ -f "$EXPERTS/${EA_NAME}.mq5" ]; then
    cp -p "$EXPERTS/${EA_NAME}.mq5" "$EXPERTS/${EA_NAME}.mq5.bak-$STAMP"
    say "old file backed up: ${EA_NAME}.mq5.bak-$STAMP"
  fi
  cp "$SRC_MQ5" "$EXPERTS/${EA_NAME}.mq5" || { warn "copy failed"; exit 3; }
  say "copied ($(wc -c <"$EXPERTS/${EA_NAME}.mq5") bytes)"
fi

# ------------------------------------------------------------------ try to build
# MetaEditor is a Windows binary inside the prefix. It is the only thing that can
# turn our .mq5 into the .ex5 the terminal will load, so try the usual locations.
EDITOR=""
for c in \
  "$pick/MetaEditor64.exe" \
  "$pick/MetaEditor.exe" \
  "$(dirname "$pick")/MetaEditor64.exe" \
  "$(dirname "$pick")/MetaEditor.exe" ; do
  [ -f "$c" ] && { EDITOR="$c"; break; }
done
[ -z "$EDITOR" ] && command -v metaeditor64 >/dev/null 2>&1 && EDITOR="$(command -v metaeditor64)"
[ -z "$EDITOR" ] && command -v metaeditor >/dev/null 2>&1 && EDITOR="$(command -v metaeditor)"
[ -z "$EDITOR" ] && command -v wine >/dev/null 2>&1 && \
  EDITOR="$(command -v wine) $(dirname "$pick")/MetaEditor64.exe"

echo
if [ -z "$EDITOR" ]; then
  warn "MetaEditor not found - the copy is done, but nothing was compiled."
  say "Compile it by hand: open MetaEditor (F4 in the terminal), open"
  say "Experts\\${EA_NAME}.mq5, press F7. An .ex5 must appear beside it."
  exit 0
fi

say "compiling with: $EDITOR"
LOG="$EXPERTS/${EA_NAME}.build.log"
# /compile /log are MetaEditor's own switches; /inc points at the MQL5 root so
# relative includes resolve the same way the terminal resolves them.
"$EDITOR" /compile:"$EXPERTS/${EA_NAME}.mq5" /log:"$LOG" /inc:"$pick" >/dev/null 2>&1
rc=$?
echo
if [ -f "$EXPERTS/${EA_NAME}.ex5" ]; then
  say "OK - built $EXPERTS/${EA_NAME}.ex5 ($(wc -c <"$EXPERTS/${EA_NAME}.ex5") bytes)"
  say "Next: in MetaTrader, drag ${EA_NAME} from Navigator onto any chart,"
  say "tick 'Allow Algo Trading', and press the Algo Trading button so it is green."
  [ -f "$LOG" ] && grep -iE "error|warning" "$LOG" | head -20
  exit 0
fi

warn "MetaEditor ran (exit $rc) but no .ex5 appeared."
say "The tail of its log, if any:"
[ -f "$LOG" ] && tail -20 "$LOG"
say "Send that output - it names the exact line that did not compile."
exit 4
