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
  5. the clipboard (only for the token, and only if it looks like a key),
  6. an interactive prompt, when the caller allows it -- the recommended path, because a
     key typed on a command line lands in the shell history and in `ps`.

Every candidate is checked before it is used. The terminal's MCP server takes the key in
an HTTP header, and HTTP headers are latin-1: a clipboard holding a Persian sentence is
not a key, and passing it through fails with "'latin-1' codec can't encode characters"
instead of "unauthorised". That error cost an evening, so it is now impossible.
"""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOKEN_FILE = Path.home() / ".config" / "trade-mcp" / "mcp_token"
DEFAULT_URL = "http://127.0.0.1:22346/mcp"


def looks_like_token(value: str) -> bool:
    """A key is short, printable ASCII with no spaces. Nothing else can go in a header."""
    text = (value or "").strip()
    if not 8 <= len(text) <= 200:
        return False
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in text):
        return False
    return True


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


def token_with_source(explicit: str = "", *, allow_clipboard: bool = True,
                      allow_prompt: bool = False) -> tuple[str, str]:
    """The key and where it came from -- so a wrong source is visible, not guessed."""
    if explicit and looks_like_token(explicit):
        return explicit.strip(), "--token"
    for label, candidate in (("$MCP_TOKEN", os.environ.get("MCP_TOKEN")),
                             (".env", _env_files().get("MCP_TOKEN"))):
        if candidate and looks_like_token(candidate):
            return candidate.strip(), label
    try:
        saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if looks_like_token(saved):
            return saved, str(TOKEN_FILE)
    except OSError:
        pass
    clipped = _clipboard() if allow_clipboard else ""
    if looks_like_token(clipped):
        return clipped, "clipboard"
    if allow_prompt:
        typed = prompt_for_token()
        if typed:
            return typed, "prompt"
    return "", ""


def save_token(token: str) -> str:
    """Write the key once, owner-readable only, so no run depends on the clipboard again."""
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token + "\n", encoding="utf-8")
    try:
        TOKEN_FILE.chmod(0o600)
    except OSError:
        pass
    return str(TOKEN_FILE)


def prompt_for_token(*, save: bool = True) -> str:
    """Ask for the key in the terminal, so it can be pasted instead of typed into a command line.

    A key pasted into the command line ends up in the shell history and in `ps`; a key saved
    in a file has to be written correctly once. Asking here is the only path that is neither:
    the terminal echoes nothing, and the value is validated before it goes anywhere near an
    HTTP header.
    """
    if not sys.stdin.isatty():
        return ""
    print("کلید MCP را از ترمینال بردارید (Tools > Options > MCP) و همان‌جا Paste کنید؛ "
          "در صفحه نمایش داده نمی‌شود.")
    for attempt in range(3):
        try:
            value = getpass.getpass("MCP key> ").strip().strip("'\"`")
        except (EOFError, KeyboardInterrupt):
            print("\nبی‌خیال شد.")
            return ""
        if looks_like_token(value):
            if save:
                try:
                    answer = input("ذخیره در ~/.config/trade-mcp/mcp_token؟ [Y/n] ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    answer = ""
                if answer in ("", "y", "yes", "بله", "ب"):
                    print(f"[i] saved to {save_token(value)}")
            return value
        print(f"  این کلید نیست (تلاش {attempt + 1}/۳): باید ASCII چاپ‌شدنی و ۸ تا ۲۰۰ کاراکتر باشد. "
              f"طول دریافتی {len(value)}.")
    return ""


def resolve_token(explicit: str = "", *, allow_clipboard: bool = True,
                  allow_prompt: bool = False) -> str:
    return token_with_source(explicit, allow_clipboard=allow_clipboard,
                             allow_prompt=allow_prompt)[0]
