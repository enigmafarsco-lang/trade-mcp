#!/usr/bin/env bash
# Boot entry point (login autostart): optionally start MT5, then start the
# All-Weather V5 Studio with the CHAMPION gold worker auto-start armed.
# The Studio waits for the TradeMCPFile EA itself and opens a closed terminal
# (trade_mcp.mt5_terminal), so MT5 may take its time — or be reopened by the app.  Install: copy scripts/champions-studio-autostart.desktop into
# ~/.config/autostart/ (see that file).  Everything is overridable by env:
#   TRADE_MCP_FILES_DIR, START_MT5=0, MT5_EXE, WINEPREFIX, BOOT_DELAY
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export TRADE_MCP_FILES_DIR="${TRADE_MCP_FILES_DIR:-/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files}"

# No terminal at login -> log to boot.log; in a terminal keep stdout live.
if [ ! -t 1 ]; then
  exec >>"$REPO/boot.log" 2>&1
fi
echo "=== boot $(date -Is) repo=$REPO"
echo "    files=$TRADE_MCP_FILES_DIR"

if [ "${START_MT5:-1}" = "1" ]; then
  MT5_EXE="${MT5_EXE:-/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/terminal64.exe}"
  export WINEPREFIX="${WINEPREFIX:-/media/joshua/Linux/Trade/MT5/prefix}"
  if [ -f "$MT5_EXE" ] && ! pgrep -f terminal64.exe >/dev/null 2>&1; then
    echo "    starting MT5: $MT5_EXE"
    nohup wine "$MT5_EXE" >/dev/null 2>&1 &
  elif [ ! -f "$MT5_EXE" ]; then
    echo "    MT5 exe not found at $MT5_EXE -> set MT5_EXE; the Studio also opens"
    echo "         the terminal by itself (trade_mcp.mt5_terminal) once it is running."
  else
    echo "    MT5 already running (not started twice)."
  fi
fi

# Give MT5 a head start; the Studio's autostart keeps waiting for the EA
# for up to 30 minutes anyway.
sleep "${BOOT_DELAY:-20}"

cd "$REPO" || exit 1
exec python3 scripts/run_trading_studio.py --open
