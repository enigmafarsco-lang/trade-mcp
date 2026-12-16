"""Open MetaTrader when it is not running — and say whether it worked.

The engines can only trade while the TradeMCPFile EA answers, and the EA only
answers while the terminal is open. When the operator closes MT5 for a coffee,
every engine waits (correctly: no orders into the void), but nothing brought the
terminal back, so the app sat there "connected 4/4, no orders" until a human
noticed (2026-12-11).

This module is deliberately tiny: find the terminal, start it under the right
runtime (wine for a Windows install inside a prefix, direct otherwise), and
report the one line the user needs. It never kills a terminal that is already
running, and it never starts a second one.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

DEFAULT_TERMINAL = ("/media/joshua/Linux/Trade/MT5/prefix/drive_c/Program Files/"
                    "MetaTrader 5/terminal64.exe")


def _wine_binary() -> str:
    return (os.environ.get("MT5_WINE") or shutil.which("wine")
            or shutil.which("wine64") or "")


def _prefix_of(path: str) -> str:
    """The WINEPREFIX owning a .../drive_c/... path, or '' for a native binary."""
    marker = "/drive_c/"
    if marker not in path:
        return ""
    return path.split(marker, 1)[0]


def terminal_path() -> str:
    """Where the terminal is, or '' when this build cannot see one."""
    for env_name in ("MT5_EXE", "MT5_TERMINAL"):
        value = (os.environ.get(env_name) or "").strip()
        if value:
            return value
    if Path(DEFAULT_TERMINAL).is_file():
        return DEFAULT_TERMINAL
    # A native Linux install keeps terminal64.exe (or terminal) elsewhere.
    for name in ("terminal64.exe", "terminal"):
        found = shutil.which(name)
        if found:
            return found
    for base in (Path.home() / ".local" / "share", Path("/opt")):
        for hit in base.glob("**/MetaTrader*/**/terminal64.exe"):
            return str(hit)
    return ""


def running() -> bool:
    """Is a terminal process alive? (pgrep; a wrong answer here costs a start.)"""
    for pat in ("terminal64.exe", "terminal.exe"):
        proc = shutil.which("pgrep")
        if not proc:
            return False
        try:
            res = subprocess.run([proc, "-f", pat], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        if res.returncode == 0 and res.stdout.strip():
            return True
    return False


def processes() -> list[dict[str, Any]]:
    """Every terminal process with its pid, read from ``pgrep -af``.

    Killing is done by these explicit pids, never with a blind ``pkill -f``: a
    pattern that matches a shell's own command line once took the user's editor
    down (2026-12-12).
    """
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    proc = shutil.which("pgrep")
    if not proc:
        return out
    for pat in ("terminal64.exe", "terminal.exe"):
        try:
            res = subprocess.run([proc, "-af", pat], capture_output=True,
                                 text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in (res.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            pid_s, _, argv = line.partition(" ")
            try:
                pid = int(pid_s)
            except ValueError:
                continue
            # Never match the caller or the shell that launched it: a command
            # line that merely contains the pattern is not the terminal.
            if pid in seen or pid == os.getpid() or pid == os.getppid():
                continue
            seen.add(pid)
            out.append({"pid": pid, "cmdline": argv.strip(), "pattern": pat})
    return out


def restart_terminal(*, wait: float = 15.0) -> dict[str, Any]:
    """Restart the terminal by pid, then open it and report what happened.

    A terminal that is *running but not connected to the broker* makes every
    engine freeze silently: the EA still answers ``tick`` with the last quote, so
    no request fails, no bar is built, no order is sent, and the Studio shows
    "4/4 RUNNING, 0 trades" for hours (2026-12-15: ``terminal_connected: False``,
    last tick 10:13Z, engine started 12:35Z). Restarting the terminal is the
    only thing that rebuilds the broker link; the EA re-attaches to its chart
    and the engines pick it up by themselves.

    The verdict names what was killed, what survived, and what the start attempt
    said — "restart failed" with no reason is not an answer.
    """
    procs = processes()
    killed: list[dict[str, Any]] = []
    for p in procs:
        try:
            os.kill(int(p["pid"]), 15)              # SIGTERM: MT5 saves its state
            killed.append({**p, "signal": "TERM"})
        except OSError as exc:
            killed.append({**p, "error": str(exc)})
    deadline = time.monotonic() + max(1.0, wait)
    while time.monotonic() < deadline and processes():
        time.sleep(0.5)
    left = processes()
    for p in left:
        try:
            os.kill(int(p["pid"]), 9)
            killed.append({**p, "signal": "KILL"})
        except OSError:
            pass
    if left:
        time.sleep(1.0)
    started = open_terminal(wait=False)
    ok = bool(started.get("started") or started.get("already_running"))
    return {
        "ok": ok,
        "killed": killed,
        "still_running_before_start": left,
        "start": started,
        "reason": (started.get("reason") or "") if ok else
                  (started.get("reason") or "the terminal did not come back after "
                   "the restart — check wine/WINEPREFIX and the exe path"),
    }


def open_terminal(*, wait: bool = False) -> dict[str, Any]:
    """Start the terminal if it is not running. Idempotent and honest."""
    path = terminal_path()
    if not path:
        return {"ok": False, "started": False,
                "reason": "no MetaTrader terminal found (set MT5_EXE to terminal64.exe)"}
    if running():
        return {"ok": True, "started": False, "already_running": True, "exe": path,
                "reason": "MetaTrader is already running"}
    prefix = _prefix_of(path)
    if prefix:
        wine = _wine_binary()
        if not wine:
            return {"ok": False, "started": False,
                    "reason": "the terminal is a Windows .exe inside a prefix and wine "
                              "is not on PATH (set MT5_WINE)"}
        cmd = [wine, path]
        env = dict(os.environ, WINEPREFIX=os.environ.get("MT5_WINEPREFIX") or prefix)
    else:
        cmd = [path]
        env = dict(os.environ)
    try:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return {"ok": False, "started": False, "reason": f"could not start {path}: {exc}"}
    return {"ok": True, "started": True, "pid": proc.pid, "exe": path,
            "reason": f"started MetaTrader ({path}) — the EA answers inside a few "
                      f"seconds and the engines pick it up by themselves"}
