#!/usr/bin/env python3
"""Where the native bridge keeps its URL and API key -- one place, so scripts stop guessing.

The terminal's MCP server rejects an unauthenticated call with HTTP 401 and an empty body,
which looks like a network failure but is really a missing key. `export_bridge_ticks.py`
already knew how to find it (`~/.config/trade-mcp/mcp_token`, then `.env`, then the
clipboard); every other script that called the bridge without that lookup failed with 401.

Resolution order, first hit wins:
  1. an explicit value on the command line,
  2. $MCP_TOKEN / $MCP_URL,
  3. ~/.config/trade-mcp/mcp_token (the file the export script writes),
  4. .env in the repo root, then ~/trade-mcp-live/.env,
  5. the clipboard (only for the token, and only if a clipboard tool exists).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN_FILE = Path.home() / ".config" / "trade-mcp" / "mcp_token"
DEFAULT_URL = "http://127.0.0.1:22346/mcp"


def _dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def _env_files() -> dict[str, str]:
    merged: dict[str, str] = {}
    for path in (ROOT / ".env", Path.home() / "trade-mcp-live" / ".env"):
        merged.update(_dotenv(path))
    return merged


def _clipboard() -> str:
    for binary, cmd in (("wl-paste", ["wl-paste", "-n"]),
                        ("xclip", ["xclip", "-selection", "clipboard", "-o"]),
                        ("xsel", ["xsel", "--clipboard", "--output"])):
        if shutil.which(binary):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                continue
            if out.stdout.strip():
                return out.stdout.strip()
    return ""


def resolve_url(explicit: str = "") -> str:
    if explicit:
        return explicit
    for candidate in (os.environ.get("MCP_URL"), _env_files().get("MCP_URL")):
        if candidate:
            return candidate.strip()
    return DEFAULT_URL


def resolve_token(explicit: str = "", *, allow_clipboard: bool = True) -> str:
    if explicit:
        return explicit
    for candidate in (os.environ.get("MCP_TOKEN"), _env_files().get("MCP_TOKEN")):
        if candidate:
            return candidate.strip()
    try:
        saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass
    return _clipboard() if allow_clipboard else ""
