#!/usr/bin/env bash
# Compile TradeMCPFile.mq5 inside a Wine prefix, correctly and visibly.
#
# What went wrong the first two times
# -----------------------------------
# 1. `cd ~/trade-mcp` -- that path was on my machine, not his. No repo, no
#    script. He never needed the repo: the .mq5 is already in his Experts
#    folder.
# 2. `wine MetaEditor64.exe /compile:"/media/.../TradeMCPFile.mq5"` -- a unix
#    path handed to a Windows binary. MetaEditor does not resolve it; it exits
#    with nothing built and no error, which reads as "compiled fine" until you
#    go looking for the .ex5. Wine maps the host root to Z:, so the argument
#    has to be Z:\media\... and the backslashes have to survive the shell.
#
# This does the mapping itself and then proves the result: it checks that the
# .ex5 is newer than the .mq5 it was built from, rather than trusting wine's
# exit status, which is 0 even when nothing happened.
set -uo pipefail

say()  { printf '  %s\n' "$*"; }
warn() { printf '  !! %s\n' "$*" >&2; }
die()  { warn "$*"; exit 2; }

# ------------------------------------------------------------------- find prefix
P="${1:-}"
if [ -z "$P" ]; then
  for cand in \
    "/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5" \
    "$HOME/.wine/drive_c/Program Files/MetaTrader 5" ; do
    [ -d "$cand/MQL5/Experts" ] && { P="$cand"; break; }
  done
fi
[ -n "$P" ] && [ -d "$P/MQL5/Experts" ] || die "not a MetaTrader data folder: '${P:-<none found>}'"

TERMINAL="$(cd "$P" && pwd)"
# Walk up until we find the prefix, i.e. the directory that contains drive_c.
WINEPREFIX_DIR=""
d="$TERMINAL"
for _ in 1 2 3 4 5 6; do
  d="$(dirname "$d")"
  [ -d "$d/drive_c" ] && { WINEPREFIX_DIR="$d"; break; }
  [ "$d" = "/" ] && break
done
[ -n "$WINEPREFIX_DIR" ] || die "cannot find the wine prefix (a folder containing drive_c) above: $TERMINAL"
say "terminal : $TERMINAL"
say "prefix   : $WINEPREFIX_DIR"

EDITOR="$TERMINAL/MetaEditor64.exe"
[ -f "$EDITOR" ] || EDITOR="$TERMINAL/MetaEditor.exe"
[ -f "$EDITOR" ] || die "MetaEditor not found in $TERMINAL (looked for MetaEditor64.exe and MetaEditor.exe)"
say "editor   : $EDITOR"

SRC="$TERMINAL/MQL5/Experts/TradeMCPFile.mq5"
[ -f "$SRC" ] || die "source missing: $SRC -- copy TradeMCPFile.mq5 there first"
say "source   : $SRC ($(wc -c <"$SRC") bytes)"

EX5="$TERMINAL/MQL5/Experts/TradeMCPFile.ex5"
BEFORE=0
[ -f "$EX5" ] && BEFORE=$(stat -c %Y "$EX5")

# ------------------------------------------------------- unix path -> Z:\ path
# Wine maps / to Z:. Backslashes are passed literally inside single quotes.
to_win() {
  printf 'Z:%s' "$1" | sed 's|/|\\|g'
}
WSRC="$(to_win "$SRC")"
WLOG="$(to_win "$TERMINAL/MQL5/Experts/TradeMCPFile.build.log")"
say "as wine  : $WSRC"

command -v wine >/dev/null 2>&1 || die "wine not on PATH"

# --------------------------------------------------------------------- compile
# No /log: MetaEditor's /log switch writes beside the source, and older builds
# abort entirely when the path in it cannot be created. The .ex5 is the evidence.
say "compiling ..."
WINEPREFIX="$WINEPREFIX_DIR" wine "$EDITOR" "/compile:$WSRC" >/dev/null 2>&1
RC=$?

echo
if [ ! -f "$EX5" ]; then
  warn "no .ex5 was produced (wine exit $RC)"
  warn "This is the same silent failure as before: MetaEditor ran, built nothing,"
  warn "and did not complain. Compile in the GUI instead -- F4 in the terminal,"
  warn "open Experts\\TradeMCPFile.mq5, press F7. That path reports errors on screen."
  exit 4
fi

AFTER=$(stat -c %Y "$EX5")
if [ "$AFTER" -le "$BEFORE" ]; then
  warn "TradeMCPFile.ex5 exists but is OLDER than the source -- it is a leftover,"
  warn "not the output of this run. Compile in the GUI (F4, F7)."
  ls -la --time-style=long-iso "$SRC" "$EX5"
  exit 4
fi

say "OK  $EX5"
say "    built $(date -u -d "@$AFTER" +'%Y-%m-%d %H:%M:%SZ'), $(wc -c <"$EX5") bytes"
echo
say "Next, in MetaTrader:"
say "  1. Navigator -> Expert Advisors -> drag TradeMCPFile onto any chart"
say "  2. tick 'Allow Algo Trading' in the dialog -> OK"
say "  3. the Algo Trading button on the toolbar must be green"
say "  4. check the heartbeat:"
say "     ls -la \"$TERMINAL/MQL5/Files/trade-mcp/status.json\""
