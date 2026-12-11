#!/usr/bin/env python3
"""Launch the All-Weather V5 Live Trading Studio Web App.

Run on your machine:
  python3 scripts/run_trading_studio.py --open

Then open http://127.0.0.1:8795 in your browser to watch:
  - Gold (XAUUSD_i) MT5 Demo Live balance, tickets, orders, and Profit/Loss
  - All 12 other symbols live V5 paper trading & tick log recording
  - Click-to-inspect live tick price charts, time-period Profit/Loss breakdown,
    live activity feed, and 1-click Preflight / Start / Stop controls.
"""

from __future__ import annotations

import argparse
import signal
import sys
import webbrowser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.studio_app import (  # noqa: E402
    StudioDataReader,
    autostart_champion,
    create_studio_server,
    studio_build_label,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="All-Weather V5 Live Trading Studio Web App")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1; use 0.0.0.0 for LAN/preview)")
    parser.add_argument("--port", type=int, default=8795, help="HTTP port (default 8795)")
    parser.add_argument("--open", action="store_true", help="Automatically open Studio in your web browser")
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Monitor-only mode (disables Start/Stop/Preflight control buttons)",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="Print one-shot full Studio status report to stdout and exit",
    )
    parser.add_argument(
        "--start-champion",
        action="store_true",
        help="Auto-start the CHAMPION gold worker once the TradeMCPFile EA "
             "is connected (boot autostart; respects the trader STOP file)",
    )
    parser.add_argument(
        "--champion-dry-run",
        action="store_true",
        help="With --start-champion: run the champion in dry-run (shadow) mode",
    )
    parser.add_argument(
        "--champion-wait",
        type=float,
        default=1800.0,
        help="Seconds to wait for the EA when auto-starting CHAMPION (default 1800)",
    )
    args = parser.parse_args(argv)

    if args.report:
        print(StudioDataReader(ROOT).build_text_report())
        return 0

    server, _, supervisor = create_studio_server(
        root=ROOT,
        host=args.host,
        port=args.port,
        read_only=args.read_only,
    )

    def _shutdown(_sig: int, _frame: Any) -> None:
        print("\n[STUDIO] Shutting down...", flush=True)
        supervisor.stop_all()
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
    mode_lbl = "READ-ONLY MONITOR" if args.read_only else "LIVE CONTROLS ENABLED (LOCALHOST)"
    print("=" * 68, flush=True)
    print(f" ALL-WEATHER V5 TRADING STUDIO  |  {mode_lbl}", flush=True)
    print(f" BUILD: {studio_build_label(ROOT)}  (backend+frontend from this checkout)", flush=True)
    print(f" URL: {url}", flush=True)
    print(" Press Ctrl+C to stop.", flush=True)
    print("=" * 68, flush=True)

    if args.open:
        webbrowser.open(url)

    if args.start_champion:
        if args.read_only:
            print("[STUDIO] --start-champion ignored in read-only mode.", flush=True)
        else:
            import threading

            threading.Thread(
                target=autostart_champion,
                args=(supervisor, ROOT),
                kwargs={
                    "dry_run": bool(args.champion_dry_run),
                    "wait_seconds": float(args.champion_wait),
                },
                daemon=True,
            ).start()
            print("[STUDIO] CHAMPION autostart armed: it starts as soon as "
                  "the TradeMCPFile EA is connected.", flush=True)

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        supervisor.stop_all()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
