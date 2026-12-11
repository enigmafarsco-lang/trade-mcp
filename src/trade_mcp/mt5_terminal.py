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
