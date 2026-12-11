#!/usr/bin/env python3
"""Find the real symbol names on the running Alpari terminal.

`export_bridge_ticks.py` cannot invent names: ask for `DXY_i` or `AAPL_i` and the bridge
answers "symbol not found", because the terminal calls them something else. This prints
what the terminal actually has, so the export command can be written once and right.

    PYTHONPATH=src python3 scripts/bridge_symbols.py --pattern DXY --pattern USDX \
        --pattern AAPL --pattern GOLD --pattern EUR

Every pattern is matched against both the symbol name and its description. Without a
pattern the whole Market Watch is printed, which is usually the fastest way to see the
naming convention (indices end in `_i`, stocks usually do not).

Read-only: it lists symbols and never opens, closes or modifies a position.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.bridge.native import NativeBridge  # noqa: E402
from _bridge_env import resolve_url, token_with_source  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="", help="default: $MCP_URL, .env, then the local bridge")
    p.add_argument("--token", default="",
                   help="default: $MCP_TOKEN, then ~/.config/trade-mcp/mcp_token")
    p.add_argument("--pattern", action="append", default=[],
                   help="substring to look for in the symbol name or its description")
    p.add_argument("--limit", type=int, default=5000)
    p.add_argument("--add", action="append", default=[],
                   help="add this exact symbol to Market Watch (needed before it can be exported)")
    args = p.parse_args(argv)

    url = resolve_url(args.url)
    token, source = token_with_source(args.token)
    if not token:
        print("no API key found. Copy it from the terminal (Tools > Options > MCP) and save it "
              "once:\n"
              "  mkdir -p ~/.config/trade-mcp && printf '%s' '<KEY>' > ~/.config/trade-mcp/mcp_token\n"
              "or pass --token <KEY>. Anything that is not printable ASCII is rejected, because "
              "the key travels in an HTTP header (latin-1) and a pasted sentence would fail there.")
        return 2
    print(f"[i] key from {source} · bridge {url}")
    bridge = NativeBridge(url=url, token=token, timeout=60.0)
    try:
        if args.add:
            for name in args.add:
                try:
                    bridge.request("symbol_select", symbol=name, enable=True)
                    print(f"[+] {name}: added to Market Watch")
                except Exception as exc:                      # noqa: BLE001 - report and go on
                    print(f"[!] {name}: {exc}")

        try:
            rows = bridge.request("symbols_list", pattern="", limit=args.limit)
        except Exception as exc:                              # noqa: BLE001
            print(f"could not list symbols: {exc}")
            return 1
        if not isinstance(rows, list):
            print(f"unexpected answer: {rows!r}")
            return 1

        needles = [n.upper() for n in args.pattern]
        hits = []
        for row in rows:
            name = str(row.get("symbol") or row.get("name") or "")
            desc = str(row.get("description") or "")
            if not needles or any(n in name.upper() or n in desc.upper() for n in needles):
                hits.append((name, desc, row.get("digits"), row.get("spread"), row.get("point")))

        if not hits:
            print(f"no symbol matched {args.pattern} — run without --pattern to see the list")
            return 0

        print(f"\n{len(hits)} symbol(s) on the terminal (of {len(rows)} listed)\n")
        print("| نماد | توضیح | رقم اعشار | اسپرد | اندازهٔ تیک |")
        print("|---|---|---|---|---|")
        for name, desc, digits, spread, point in sorted(hits):
            print(f"| `{name}` | {desc} | {digits if digits is not None else '—'} "
                  f"| {spread if spread is not None else '—'} | {point if point is not None else '—'} |")
        print("\n> نام دقیق را از ستون اول بردارید و مستقیم به `--symbols` بدهید.")
        return 0
    finally:
        close = getattr(bridge, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":
    raise SystemExit(main())
