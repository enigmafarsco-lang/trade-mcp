#!/usr/bin/env bash
# Put the NEW TradeMCPFile.mq5 (with ticks_history) into MT5, then prove it.
#
# His EA answers ping but not ticks_history: the compiled .ex5 in his terminal
# came from the 41136-byte source, which predates the command. Copying the new
# source is the whole fix; the trap is that MetaEditor keeps the old .ex5 if the
# compile fails, so "it compiled" is not the same as "it changed". This checks
# the .ex5 timestamp AND then asks the EA whether it knows the command.
set -uo pipefail

say()  { printf '  %s\n' "$*"; }
warn() { printf '  !! %s\n' "$*" >&2; }
die()  { warn "$*"; exit 2; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$REPO/mt5-connector/TradeMCPFile.mq5"
[ -f "$SRC" ] || die "missing $SRC"

# ---------------------------------------------------------------- locate MT5
P="${1:-}"
if [ -z "$P" ]; then
  for c in \
    "/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5" \
    "$HOME/.wine/drive_c/Program Files/MetaTrader 5" ; do
    [ -d "$c/MQL5/Experts" ] && { P="$c"; break; }
  done
fi
[ -n "$P" ] || die "pass the MetaTrader folder that contains MQL5/"
[ -d "$P/MQL5/Experts" ] || die "no MQL5/Experts in: $P"

EXPERTS="$P/MQL5/Experts"
DST="$EXPERTS/TradeMCPFile.mq5"
EX5="$EXPERTS/TradeMCPFile.ex5"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"

say "terminal : $P"
say "source   : $SRC ($(wc -c <"$SRC") bytes)"
say "target   : $DST"

# ---------------------------------------------------------------- is it new?
if grep -q "ticks_history" "$SRC"; then
  say "check    : source has ticks_history"
else
  die "the source in this repo has no ticks_history -- wrong checkout?"
fi

# ---------------------------------------------------------------- copy it in
if [ -f "$DST" ] && cmp -s "$SRC" "$DST"; then
  say "copy     : already identical, nothing to do"
else
  [ -f "$DST" ] && cp -p "$DST" "$DST.bak-$STAMP" && say "backup   : TradeMCPFile.mq5.bak-$STAMP"
  cp "$SRC" "$DST" || die "copy failed"
  say "copy     : done"
fi
# ------------------------------------------------- is the old one still running?
# An attached EA has its .ex5 mapped, so MetaEditor cannot overwrite it. The
# compile then "fails" with no message and the old binary keeps serving
# requests -- which looks exactly like "you copied the wrong file".
STATUS="$P/MQL5/Files/trade-mcp/status.json"
AGE="-1"
if [ -f "$STATUS" ]; then
  AGE=$(python3 - "$STATUS" <<'EOF' 2>/dev/null || echo -1
import json, sys, time
try:
    d = json.load(open(sys.argv[1]))
    print(int(time.time() - float(d.get("updated_at") or 0)))
except Exception:
    print(-1)
EOF
)
fi
if [ "$AGE" -ge 0 ] && [ "$AGE" -le 5 ]; then
  echo
  warn "the EA is RUNNING (status.json is ${AGE}s old)."
  warn "Its .ex5 is open, so it cannot be replaced -- that is why the compile"
  warn "does nothing and reports nothing."
  echo
  say "do this, in this order:"
  say "  1. MetaTrader: right-click the chart -> Expert Advisors -> Remove"
  say "  2. run this script again"
  say "  3. drag TradeMCPFile back onto the chart when it finishes"
  exit 3
fi

BEFORE=0
[ -f "$EX5" ] && BEFORE=$(stat -c %Y "$EX5")
EDITOR=""
for c in "$P/MetaEditor64.exe" "$P/MetaEditor.exe" ; do
  [ -f "$c" ] && { EDITOR="$c"; break; }
done
[ -n "$EDITOR" ] || die "MetaEditor not found in $P"

PFX=""
d="$P"
for _ in 1 2 3 4 5 6; do
  d="$(dirname "$d")"
  [ -d "$d/drive_c" ] && { PFX="$d"; break; }
  [ "$d" = "/" ] && break
done
[ -n "$PFX" ] || die "cannot find the wine prefix (folder holding drive_c)"

W="Z:$(printf '%s' "$DST" | sed 's|/|\\|g')"
say "compile  : $EDITOR"
say "as wine  : $W"

command -v wine >/dev/null 2>&1 || die "wine not on PATH"
WINEPREFIX="$PFX" wine "$EDITOR" "/compile:$W" >/dev/null 2>&1
echo

if [ ! -f "$EX5" ]; then
  warn "no .ex5 produced. Compile by hand: MetaTrader -> F4 -> open"
  warn "Experts\\TradeMCPFile.mq5 -> F7. Then run this script again."
  exit 4
fi
AFTER=$(stat -c %Y "$EX5")
if [ "$AFTER" -le "$BEFORE" ]; then
  warn ".ex5 is older than it was before -- MetaEditor did not rebuild it."
  warn "The compile probably failed. Open MetaEditor (F4), press F7, read the"
  warn "Errors tab, and send me what it says."
  exit 4
fi
say "built    : TradeMCPFile.ex5  ($(wc -c <"$EX5") bytes, $(date -u -d "@$AFTER" +%H:%M:%SZ))"

# ---------------------------------------------------------------- prove it
echo
say "now the important part -- asking the EA itself:"
PY="$REPO/.venv/bin/python"
[ -x "$PY" ] || PY="python3"
"$PY" -m trade_mcp probe-ticks --symbol "${2:-XAUUSD_i}" --minutes 5 2>&1 | sed 's/^/  /'
