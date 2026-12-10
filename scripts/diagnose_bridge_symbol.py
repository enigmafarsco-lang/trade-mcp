#!/usr/bin/env python3
"""Linux-side MT5 diagnostic through the terminal's built-in MCP server.

No Windows Python, no MetaTrader5 pip package. The live app already talks to
``http://127.0.0.1:22346/mcp``; this script uses the same bridge.

    # what history/tick tools does this terminal expose?
    PYTHONPATH=src python3 scripts/diagnose_bridge_symbol.py --list-tools

    # find CRUDEF7, show whether it is in Market Watch, add it, probe M1 history
    PYTHONPATH=src python3 scripts/diagnose_bridge_symbol.py --pattern CRUDE --select

    # M1 availability for a specific range (default: June 2026)
    PYTHONPATH=src python3 scripts/diagnose_bridge_symbol.py --symbol NAS100_i \
        --from 2026-06-01 --to 2026-06-15
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.bridge.native import DEFAULT_URL, NativeBridge, records  # noqa: E402
from trade_mcp.config import Config, load_dotenv  # noqa: E402
from trade_mcp.mcpclient import McpHttpClient  # noqa: E402


def _load_env() -> Config:
    """The live repo's .env holds MCP_TOKEN; load it before Config.from_env()."""
    for candidate in (
        ROOT / ".env",
        Path.home() / "trade-mcp-live" / ".env",
        Path.home() / "trade-mcp" / ".env",
    ):
        load_dotenv(candidate)
    return Config.from_env()


def _clipboard_text() -> str:
    """Read the Linux clipboard (X11 or Wayland) without extra dependencies."""
    commands = (
        ("wl-paste", ["wl-paste", "-n"]),
        ("xclip", ["xclip", "-selection", "clipboard", "-o"]),
        ("xsel", ["xsel", "--clipboard", "--output"]),
    )
    for binary, cmd in commands:
        if shutil.which(binary) is None:
            continue
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            text = (out.stdout or "").strip()
            if text:
                return text
        except (OSError, subprocess.SubprocessError):
            continue
    try:  # tkinter ships with python3-tk on most desktops
        import tkinter  # noqa: PLC0415

        root = tkinter.Tk()
        root.withdraw()
        try:
            return str(root.clipboard_get()).strip()
        finally:
            root.destroy()
    except Exception:  # noqa: BLE001
        return ""


TOKEN_FILE = Path.home() / ".config" / "trade-mcp" / "mcp_token"


def _saved_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _save_token(token: str) -> None:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token.strip() + "\n", encoding="utf-8")
    TOKEN_FILE.chmod(0o600)
    print(f"کلید در {TOKEN_FILE} ذخیره شد (فقط خواندنی برای خودت).", flush=True)


def _resolve_token(explicit: str, cfg_token: str, *, wait_for_copy: bool, save: bool = False) -> str:
    token = (explicit or cfg_token or _saved_token() or "").strip()
    if token:
        return token
    if not wait_for_copy:
        raise SystemExit(
            "MCP_TOKEN is empty. Pass --token, or run without --no-wait to read the clipboard."
        )
    print(
        "کلید MCP خالی است.\n"
        "در MT5 برو به Tools > Options > MCP، کلید را با دکمهٔ Copy کپی کن،\n"
        "بعد برگرد به این ترمینال و Enter بزن. منتظر می‌مانم...",
        flush=True,
    )
    try:
        input()
    except EOFError:
        raise SystemExit("stdin بسته است؛ کلید را با --token بده.") from None
    token = _clipboard_text()
    if not token:
        raise SystemExit(
            "کلیپ‌بورد خالی بود. یکی از xclip / xsel / wl-paste را نصب کن،\n"
            "یا کلید را مستقیم بده: --token \"...\""
        )
    print(f"کلید از کلیپ‌بورد خوانده شد ({len(token)} کاراکتر).", flush=True)
    if save:
        _save_token(token)
    return token


def _client(url: str, token: str) -> McpHttpClient:
    if not token:
        raise SystemExit(
            "MCP_TOKEN is empty. Put it in ~/trade-mcp-live/.env (MCP_TOKEN=...) "
            "or pass --token. The key is in MT5: Tools > Options > MCP."
        )
    return McpHttpClient(url=url, token=token, timeout=15.0).connect()


def _schema(url: str, token: str, name: str) -> None:
    client = _client(url, token)
    for tool in client.list_tools():
        if str(tool.get("name")) == name:
            print(json.dumps(tool.get("inputSchema") or tool.get("input_schema") or {}, indent=2, ensure_ascii=False))
            return
    raise SystemExit(f"tool {name!r} not found")


def _list_tools(url: str, token: str) -> None:
    client = _client(url, token)
    tools = client.list_tools()
    print(f"{len(tools)} tools on {url}\n")
    for tool in tools:
        name = str(tool.get("name") or "")
        desc = str(tool.get("description") or "").replace("\n", " ")[:110]
        low = (name + " " + desc).lower()
        mark = "  <-- history/tick" if any(k in low for k in ("tick", "history", "rates", "candle")) else ""
        print(f"  {name:38s} {desc}{mark}")


def _symbols(bridge: NativeBridge, pattern: str) -> None:
    rows = bridge._cmd_symbols_list(pattern=pattern, limit=500)
    print(f"symbols matching {pattern!r}: {len(rows)}")
    for row in rows:
        print(f"  {row.get('symbol'):28s} visible={row.get('visible')} select={row.get('select')} "
              f"digits={row.get('digits')} contract={row.get('contract_size')}")


def _m1_range(bridge: NativeBridge, symbol: str, dt_from: str, dt_to: str) -> None:
    raw = bridge.call(
        "get_chart_history",
        {
            "symbol": symbol,
            "period": "M1",
            "datetime_from": f"{dt_from}T00:00:00",
            "datetime_to": f"{dt_to}T00:00:00",
            "limit": 20000,
        },
    )
    rows = records(raw, "candles", "rates", "bars", "history", "data")
    print(f"M1 {symbol} {dt_from}..{dt_to}: {len(rows)} rows")
    if rows:
        print(f"  first: {rows[0]}")
        print(f"  last : {rows[-1]}")


def _tick_probe(bridge: NativeBridge, symbol: str, dt_from: str, dt_to: str) -> None:
    """Try the common native tool names; print whatever the terminal supports."""
    tried = 0
    for name in ("get_chart_ticks_history", "get_ticks", "get_tick_history", "get_history_ticks"):
        try:
            raw = bridge.call(
                name,
                {
                    "symbol": symbol,
                    "datetime_from": f"{dt_from}T00:00:00",
                    "datetime_to": f"{dt_to}T00:00:00",
                    "limit": 5000,
                },
            )
        except Exception as exc:  # noqa: BLE001 - diagnostic only
            print(f"  {name}: {type(exc).__name__}: {exc}")
            continue
        tried += 1
        rows = records(raw, "ticks", "data", "history")
        print(f"  {name}: keys={list(raw)[:8] if isinstance(raw, dict) else type(raw).__name__} "
              f"ticks={len(rows)}")
        if isinstance(raw, dict):
            print(f"    ok={raw.get('ok')}  period={raw.get('period')}  "
                  f"data_available_from={raw.get('data_available_from')}")
            history = raw.get("history")
            if isinstance(history, list):
                print(f"    history: list len={len(history)}")
                for row in history[:2]:
                    print(f"      {row}")
            elif isinstance(history, dict):
                print(f"    history: dict keys={list(history)[:10]}")
                print(f"      {json.dumps(history, ensure_ascii=False)[:900]}")
            elif history is not None:
                print(f"    history: {type(history).__name__} {str(history)[:300]}")
        if rows:
            print(f"    first={rows[0]}")
            print(f"    last ={rows[-1]}")
    if not tried:
        print("  no tick-history tool answered; this terminal exposes chart history only")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="", help="default: MCP_URL from .env")
    parser.add_argument("--token", default="", help="default: MCP_TOKEN from .env")
    parser.add_argument("--no-wait", action="store_true",
                        help="never prompt for the clipboard (for non-interactive runs)")
    parser.add_argument("--save-token", action="store_true",
                        help="cache the clipboard key in ~/.config/trade-mcp/mcp_token (0600)")
    parser.add_argument("--list-tools", action="store_true")
    parser.add_argument("--schema", default="", help="print the input schema of one tool")
    parser.add_argument("--pattern", default="", help="substring, e.g. CRUDE")
    parser.add_argument("--symbol", default="", help="exact symbol")
    parser.add_argument("--select", action="store_true", help="add the symbol to Market Watch")
    parser.add_argument("--from", dest="dt_from", default="2026-06-01")
    parser.add_argument("--to", dest="dt_to", default="2026-06-15")
    parser.add_argument("--ticks", action="store_true", help="also probe tick-history tools")
    args = parser.parse_args(argv)

    cfg = _load_env()
    url = args.url or cfg.mcp_url or DEFAULT_URL
    token = _resolve_token(args.token, cfg.mcp_token, wait_for_copy=not args.no_wait, save=args.save_token)
    if args.list_tools:
        _list_tools(url, token)
        return 0
    if args.schema:
        _schema(url, token, args.schema)
        return 0

    bridge = NativeBridge(url=url, token=token, default_symbol=args.symbol or "NAS100_i")
    try:
        if args.pattern:
            _symbols(bridge, args.pattern)
        if not args.symbol:
            return 0
        try:
            info = bridge._cmd_symbol_info(symbol=args.symbol)
            print(f"\n{args.symbol}: in Market Watch")
            for key in ("symbol", "description", "visible", "select", "digits", "contract_size",
                        "volume_min", "volume_step"):
                print(f"  {key:16s} = {info.get(key)}")
        except Exception as exc:  # noqa: BLE001
            print(f"\n{args.symbol}: not in Market Watch ({exc})")
            if args.select:
                print("  selecting:", bridge._cmd_symbol_select(symbol=args.symbol, enable=True))
                info = bridge._cmd_symbol_info(symbol=args.symbol)
                print(f"  now visible={info.get('visible')} select={info.get('select')}")
        _m1_range(bridge, args.symbol, args.dt_from, args.dt_to)
        if args.ticks:
            _tick_probe(bridge, args.symbol, args.dt_from, args.dt_to)
    finally:
        bridge.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
