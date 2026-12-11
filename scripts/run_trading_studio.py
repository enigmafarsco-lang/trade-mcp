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
import contextlib
import os
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.studio_app import (  # noqa: E402
    StudioDataReader,
    autostart_engines,
    autostart_watchdog,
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
        help="Deprecated alias of --start-engines.",
    )
    parser.add_argument(
        "--start-engines",
        action="store_true",
        help="Auto-start the four champion engines once the TradeMCPFile EA is "
             "connected (a STOP file keeps that symbol stopped).",
    )
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        help="Open the Studio without starting the engines (they stay as they are).",
    )
    parser.add_argument(
        "--no-watchdog",
        action="store_true",
        help="Do not restart an engine that dies after boot.",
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

    shutdown_done = threading.Event()

    def _shutdown(_sig: int, _frame: Any) -> None:
        # Bounded: the installer gives 10 s, and waiting 5 s per child engine
        # made the Studio look hung and aborted the update (2026-12-11).
        print("\n[STUDIO] Shutting down... (children get 4 s, nothing is closed)",
              flush=True)
        if shutdown_done.is_set():
            print("[STUDIO] second stop request: leaving now", flush=True)
            os._exit(0)
        shutdown_done.set()
        with contextlib.suppress(Exception):
            supervisor.stop_all(timeout=4.0)
        # NOT server.shutdown() here. It sets a flag and then WAITS for
        # serve_forever() to return — but serve_forever() runs on this very
        # thread, which is sitting inside the handler. Self-deadlock, caught in
        # the act 2026-12-11: a faulthandler dump showed the handler parked in
        # socketserver.shutdown -> threading.wait while stop_studio.sh counted
        # down to STILL RUNNING. Leaving the process is enough: the socket dies
        # with it, and stop_all() has already dealt with the children.
        _hard_exit()

    def _hard_exit() -> None:
        """Leave even if a daemon thread is still sitting in a blocking call.

        Proven failure (2026-12-11): stop_studio.sh sent SIGTERM, the log
        printed "Shutting down... (children get 4 s, nothing is closed)", the
        child engines were gone — and the process stayed in select() until the
        10 s grace expired and stop_studio.sh printed STILL RUNNING. Waiting for
        the interpreter to fall off the end is not a contract. Nothing is
        closed here: stop_all() already ran, the engines keep their positions.
        """
        print("[STUDIO] stopped without closing any position (SL/TP stay on the broker)",
              flush=True)
        os._exit(0)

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

    # Opening the Studio must leave the engines running, not ask for a click.
    # Default is ON (a STOP file still wins); --no-autostart is the escape hatch.
    want_engines = not args.no_autostart
    if args.read_only:
        want_engines = False
    def _autostart_loop() -> None:
        """Never give up: if the engines are not up, try again a minute later.

        A daemon thread that dies silently looks exactly like "the autostart is
        broken" — the user waited 60 s and saw nothing. Every attempt is logged,
        and the loop keeps the Studio's report (egAutoPill) up to date.
        """
        while True:
            try:
                res = autostart_engines(
                    supervisor, ROOT,
                    dry_run=bool(args.champion_dry_run),
                    wait_seconds=float(args.champion_wait),
                )
            except Exception as exc:  # noqa: BLE001 - never die silently
                print(f"[STUDIO][autostart] error: {exc}", flush=True)
                res = {"ok": False}
            st = supervisor.status().get("workers") or {}
            up = sum(1 for w in ("gold_demo", "brent_demo", "btc_demo", "eth_demo")
                     if (st.get(w) or {}).get("running"))
            if res.get("ok") and up == 4:
                print("[STUDIO][autostart] all four engines are up", flush=True)
                return
            print(f"[STUDIO][autostart] {up}/4 up -> retrying in 60 s", flush=True)
            time.sleep(60.0)

    if want_engines:
        threading.Thread(target=_autostart_loop, daemon=True).start()
        print("[STUDIO] engine autostart armed: the four champion engines start "
              "as soon as the TradeMCPFile EA answers (STOP file respected).",
              flush=True)
        if not args.no_watchdog:
            threading.Thread(
                target=autostart_watchdog,
                args=(supervisor, ROOT),
                kwargs={"dry_run": bool(args.champion_dry_run)},
                daemon=True,
            ).start()

    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        with contextlib.suppress(Exception):
            supervisor.stop_all(timeout=3.0)
        with contextlib.suppress(Exception):
            server.server_close()
        _hard_exit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
