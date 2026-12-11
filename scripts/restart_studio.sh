#!/usr/bin/env bash
# Start (or restart) the All-Weather V5 Studio from this checkout.
#
# It does what used to be typed by hand, in one go:
#   1. stop a Studio that is still running (an old build keeps the port and
#      the browser then shows the previous version — "studio opens with old
#      code" is almost always this),
#   2. git pull --ff-only this branch (never mixes a dirty tree silently),
#   3. report the EA version in MQL5/Experts and warn when it is older than
#      the repo's TradeMCPFile.mq5 (the broker-clock fields need 1.02),
#   4. start the Studio, wait until http://127.0.0.1:$PORT/ answers, print the
#      build label and the URL.
#
# Usage:
#   bash scripts/restart_studio.sh                 # pull + start
#   PULL=0 bash scripts/restart_studio.sh          # start only (used by
#                                                  # restart_all.sh, which
#                                                  # already pulled)
#   STUDIO_PORT=8796 bash scripts/restart_studio.sh
#   START_MT5=1 STAT=...                           # see scripts/boot_champions.sh
#
# Engines are NOT started here: the Studio starts them from its own buttons
# (or use scripts/boot_champions.sh for the login autostart path).
#
# This is step 4 of the update ritual. The full ordered sequence — stop the
# Studio, stop the engines, pull, then start — is scripts/restart_all.sh.
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${STUDIO_PORT:-8795}"
BRANCH="${STUDIO_BRANCH:-arena/9bbc2e2a-trade-mcp}"
LOGFILE="$REPO/boot.log"
PY="${STUDIO_PYTHON:-$REPO/.venv/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"

cd "$REPO" || exit 1
# shellcheck source=scripts/lib_procs.sh
. "$REPO/scripts/lib_procs.sh"
say() { printf '%s\n' "$*"; }

# Open the Studio and *report* whether an opener existed. webbrowser.open()
# inside the Studio fails silently on a machine with no default browser, which
# looked like "the page does not open".
open_url() {
  url="$1"
  if [ -n "${BROWSER:-}" ] && command -v "${BROWSER%% *}" >/dev/null 2>&1; then
    ($BROWSER "$url" >/dev/null 2>&1 &) ; say "[studio] opened with \$BROWSER"
  elif command -v xdg-open >/dev/null 2>&1; then
    if xdg-open "$url" >/dev/null 2>&1; then say "[studio] opened with xdg-open"
    else say "[studio] xdg-open found but failed -> open $url by hand"; fi
  elif command -v gio >/dev/null 2>&1; then
    if gio open "$url" >/dev/null 2>&1; then say "[studio] opened with gio open"
    else say "[studio] gio open failed -> open $url by hand"; fi
  elif command -v sensible-browser >/dev/null 2>&1; then
    (sensible-browser "$url" >/dev/null 2>&1 &) ; say "[studio] opened with sensible-browser"
  else
    say "[studio] no browser opener here (no \$BROWSER, xdg-open, gio,"
    say "         sensible-browser). Open this URL yourself: $url"
  fi
}

# ---------------------------------------------------------------- 1. stop ---
# Only a real python process is stopped: `pkill -f run_trading_studio.py` also
# matches the terminal that happens to mention the name.
if any_matching_python "run_trading_studio.py"; then
  say "[studio] stopping the running Studio (it would keep port $PORT with old code)"
  if stop_matching_python "run_trading_studio.py" 10 1; then
    say "[studio] old Studio stopped"
  else
    say "[studio] WARNING: the old Studio did not stop; port $PORT may stay busy"
  fi
else
  say "[studio] no running Studio found"
fi

port_busy() {
  command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -q ":$PORT "
}

# The socket can outlive the process for a moment (TIME_WAIT / slow close);
# starting on the same port too early is what made restarts look flaky.
if port_busy; then
  say "[studio] waiting for port $PORT to be released..."
  for _ in $(seq 1 30); do
    port_busy || break
    sleep 0.5
  done
fi

# ---------------------------------------------- 2. branch check and pull ----
current="$(git rev-parse --abbrev-ref HEAD)"
if [ "$current" != "$BRANCH" ]; then
  say "[studio] WARNING: this checkout is on '$current' but the Studio you are"
  say "         starting comes from '$BRANCH'."
  say "         switch with:  git checkout $BRANCH && git pull --ff-only origin $BRANCH"
  tracked="$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null || echo none)"
  [ "$tracked" != "origin/$current" ] && \
    say "         (upstream of this branch is '$tracked' - that is why a plain"
  [ "$tracked" != "origin/$current" ] && \
    say "          'git pull' can say success without fetching what you expect)"
fi
if [ "${PULL:-1}" = "1" ]; then
  # Pull the branch this script was shipped in, not whatever upstream the
  # local branch happens to track (a stale tracking ref made "git pull" claim
  # success while fetching an unrelated branch).
  say "[studio] git pull --ff-only origin $BRANCH"
  if git pull --ff-only --no-rebase origin "$BRANCH" 2>&1 | sed 's/^/    /'; then
    :
  else
    say "[studio] WARNING: pull failed (offline or local edits). Starting the"
    say "         code that is already on disk: $(git log -1 --format='%h %s')"
  fi
else
  say "[studio] PULL=0 -> using the local checkout as is"
fi
say "[studio] build: $(git log -1 --format='%h %s')"
[ -n "$(git status --porcelain 2>/dev/null)" ] && \
  say "[studio] note: the working tree has uncommitted changes (they are used)"

# ------------------------------------------------------------ 3. EA check ---
FD="${TRADE_MCP_FILES_DIR:-${FILES_DIR:-}}"
if [ -z "$FD" ]; then
  FD="/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/MetaTrader 5/MQL5/Files"
fi
EXPERTS="$(dirname "$FD")/Experts"
export TRADE_MCP_FILES_DIR="$FD"

# The terminal reads its own MQL5 folder, not this checkout: copying the sources
# there and saying whether the .ex5 is stale is part of starting, not a to-do
# list for the operator (2026-12-11: the Scripts copy was 2 inputs behind).
# shellcheck source=scripts/lib_mt5_deploy.sh
. "$REPO/scripts/lib_mt5_deploy.sh"
mql5_deploy_all "$FD" 2>/dev/null || true

repo_ver="$(grep -m1 '#define EA_VERSION' "$REPO/mt5-connector/TradeMCPFile.mq5" 2>/dev/null | cut -d'"' -f2)"
ea_ver=""
if [ -f "$EXPERTS/TradeMCPFile.mq5" ]; then
  ea_ver="$(grep -m1 '#define EA_VERSION' "$EXPERTS/TradeMCPFile.mq5" | cut -d'"' -f2)"
fi
if [ -z "$ea_ver" ]; then
  say "[studio] WARNING: no TradeMCPFile.mq5 in $EXPERTS"
  say "         copy it:  cp $REPO/mt5-connector/TradeMCPFile.mq5 \"$EXPERTS/\"  then F7 in MetaEditor"
elif [ "$ea_ver" != "$repo_ver" ]; then
  say "[studio] WARNING: EA on disk is $ea_ver but this build needs $repo_ver"
  say "         copy it:  cp $REPO/mt5-connector/TradeMCPFile.mq5 \"$EXPERTS/\"  then F7 + re-attach"
else
  say "[studio] EA source in Experts: $ea_ver (ok)"
fi
if [ -f "$FD/trade-mcp/status.json" ]; then
  ea_live="$(grep -o '"version":"[^"]*"' "$FD/trade-mcp/status.json" 2>/dev/null | head -1 | cut -d'"' -f4)"
  ea_alive="$(grep -o '"alive":[a-z]*' "$FD/trade-mcp/status.json" 2>/dev/null | head -1 | cut -d: -f2)"
  say "[studio] EA heartbeat: version=${ea_live:-?} alive=${ea_alive:-?}"
  [ "${ea_live:-}" = "$repo_ver" ] || say "[studio] WARNING: the EA attached to the chart is not $repo_ver -> re-attach after F7"
else
  say "[studio] WARNING: no EA heartbeat yet ($FD/trade-mcp/status.json)"
  say "         MT5 open, TradeMCPFile on a chart, Algo Trading ON"
fi

# --------------------------------------------------------------- 4. start ---
if port_busy; then
  say "[studio] WARNING: port $PORT is still in use by another process:"
  ss -ltnp 2>/dev/null | grep ":$PORT " | sed 's/^/    /'
  say "         stop it or run with STUDIO_PORT=8796"
  exit 1
fi

OPEN_FLAG=""
[ "${OPEN:-1}" = "1" ] && OPEN_FLAG="--open"

say "[studio] starting: $PY scripts/run_trading_studio.py --port $PORT${OPEN_FLAG:+ --open}"
# shellcheck disable=SC2086
nohup "$PY" "$REPO/scripts/run_trading_studio.py" --port "$PORT" $OPEN_FLAG >>"$LOGFILE" 2>&1 &
STUDIO_PID=$!
say "[studio] pid $STUDIO_PID, log: $LOGFILE"

ok=0
for _ in $(seq 1 60); do
  if ! kill -0 "$STUDIO_PID" 2>/dev/null; then break; fi
  if "$PY" - "$PORT" <<'PY' 2>/dev/null
import sys, urllib.request
port = sys.argv[1]
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/broker-clock", timeout=2) as r:
        sys.exit(0 if r.status == 200 else 1)
except Exception:
    sys.exit(1)
PY
  then ok=1; break; fi
  sleep 0.5
done

if [ "$ok" = "1" ]; then
  say "[studio] UP: http://127.0.0.1:$PORT   (tab: Logs & Clocks for the three clocks)"
  # Engines: this script starts the Studio, and the Studio starts the engines
  # by itself (as soon as the EA answers). Report that, so nobody has to click.
  say "[studio] engines: the Studio starts all four by itself once the EA answers"
  say "         (a STOP file keeps a symbol stopped; --no-autostart turns it off)"
  # The server binds every interface; print the URLs that actually answer, so
  # a host name that does not resolve is never the reason "it does not open".
  "$PY" - "$PORT" "$FD" <<'PYEOF' 2>/dev/null | sed 's/^/    /'
import json, socket, sys

port = sys.argv[1]
# The server code was just pulled/updated by this script; python had already
# loaded src/trade_mcp when the script started (lib_procs/broker_clock helpers),
# so a stale module would answer this check and the Studio would then run the
# OLD code — the exact "new version does not apply" problem. Drop those modules
# so the probes below use what is on disk right now.
for name in [m for m in list(sys.modules) if m == "trade_mcp" or m.startswith("trade_mcp.")]:
    del sys.modules[name]
import importlib, urllib.request
try:
    import trade_mcp.broker_clock as _bc  # noqa: F401  (re-imported from disk)
except Exception:
    pass


addrs = {"127.0.0.1"}
try:
    out = __import__("subprocess").run(["hostname", "-I"], capture_output=True, text=True).stdout
    addrs |= {a for a in out.split() if a}
except Exception:
    pass
for host in sorted(addrs):
    sock = socket.socket()
    sock.settimeout(1.5)
    ok = sock.connect_ex((host, int(port))) == 0
    sock.close()
    print(("open  " if ok else "closed") + f"  http://{host}:{port}")
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/broker-clock", timeout=3) as r:
        clock = json.load(r)
    ea = clock.get("ea") or {}
    print(f"EA: {'connected ' + str(ea.get('ea_version') or '') if ea.get('ea_connected') else 'not answering -> ' + str(ea.get('reason') or '')}")
    now = clock.get("now") or {}
    print(f"clocks: UTC {now.get('utc')} | تهران {now.get('tehran')} | بروکر {now.get('srv') or 'نامعلوم'} {now.get('srv_label')}")
except Exception as exc:
    print(f"broker-clock check failed: {exc}")
PYEOF
  if [ -z "$OPEN_FLAG" ]; then
    say "[studio] browser not opened (OPEN=0); open the URL above yourself."
  else
    open_url "http://127.0.0.1:$PORT"
  fi
  say "[studio] stop it later with: bash scripts/stop_studio.sh"
  exit 0
fi

say "[studio] FAILED to come up; last 25 log lines:"
tail -25 "$LOGFILE" | sed 's/^/    /'
exit 1
