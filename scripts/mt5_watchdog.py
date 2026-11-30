#!/usr/bin/env python3
"""MT5 terminal watchdog: relaunch the MetaTrader 5 terminal automatically when it dies.

Observed symptom (2026-11-30): the MT5 terminal (Wine prefix on /media/joshua/Linux)
closes by itself sometime near the morning; nothing else notices, so the Gold MT5
Demo worker silently stops receiving quotes/fills until someone restarts MT5.

This watchdog:
  * checks every --interval seconds whether the terminal is healthy,
  * after --fail-after consecutive failed checks (default 3 x 60s = ~3 minutes),
    relaunches MT5 via --launch-cmd (detached, shell),
  * waits --wait-healthy seconds for health to return,
  * guards against crash-loops: at most --max-relaunches per UTC day and
    --cooldown seconds between launches,
  * writes a status file (--status-file, JSON) and appends to --log-file,
  * NEVER sends orders, NEVER modifies/closes positions, NEVER restarts Studio,
    NEVER touches the MT5 config/profile directories.

Health check (first match wins):
  1. --health-cmd "..."   shell command, exit 0 == healthy  (most general)
  2. --health-http URL    JSON-RPC POST initialize (Native-MCP terminals)
  3. default: pgrep -f terminal64.exe   (Wine shows wine64 ... terminal64.exe)

Designed for the current install:
  WINEPREFIX="/media/joshua/Linux/Trade/MT5/prefix" wine "C:\\Program Files\\MetaTrader 5\\terminal64.exe"

Read-only with respect to trading. Re-launching the terminal does NOT lose open
positions (they live server-side); it does require MT5 to come back online on its
own (saved login + AutoTrading state). If --health-* keeps failing after a
relaunch, the terminal needs a human (login expired / EA not attached / algo
trading off) — the status file will say exactly that (state=failed).

Examples:
  # one-shot check (cron-friendly): check now, act if down, exit
  python3 scripts/mt5_watchdog.py --once

  # background daemon
  nohup python3 scripts/mt5_watchdog.py >> logs/mt5_watchdog.out 2>&1 &

  # dry-run: never actually launch; only log what would happen
  python3 scripts/mt5_watchdog.py --once --dry-run --health-cmd "exit 1" --fail-after 1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PREFIX = "/media/joshua/Linux/Trade/MT5/prefix"
WIN_TERM = r"C:\Program Files\MetaTrader 5\terminal64.exe"


def _now() -> float:
    return time.time()


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _log(log_path: Path | None, msg: str) -> None:
    line = f"{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}Z {msg}"
    print(line, flush=True)
    if log_path:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass


def _load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def health_ok(args) -> tuple[bool, str]:
    try:
        if args.health_cmd:
            r = subprocess.run(args.health_cmd, shell=True, timeout=30,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return (r.returncode == 0, f"health-cmd rc={r.returncode}")
        if args.health_http:
            import urllib.request
            payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}).encode()
            req = urllib.request.Request(args.health_http, data=payload,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read().decode("utf-8", "replace")
            return (resp.status == 200 and '"error"' not in body, f"http {resp.status}")
        r = subprocess.run(["pgrep", "-f", args.pgrep_pattern],
                           capture_output=True, timeout=10)
        return (r.returncode == 0, "terminal64.exe running" if r.returncode == 0 else "terminal64.exe NOT running")
    except FileNotFoundError:
        return (False, "pgrep missing — install procps or use --health-cmd/--health-http")
    except Exception as exc:  # noqa: BLE001 — any probe error means "unknown", treated as down
        return (False, f"probe error: {exc}")


def main() -> int:
    ap = argparse.ArgumentParser(description="MT5 terminal watchdog (relaunch-only, no orders).")
    ap.add_argument("--interval", type=float, default=60.0, help="seconds between checks (default 60)")
    ap.add_argument("--fail-after", type=int, default=3, help="consecutive failed checks before relaunch (default 3)")
    ap.add_argument("--launch-cmd", default="", help="command to relaunch MT5 (default: wine + WINEPREFIX on /media/joshua/Linux)")
    ap.add_argument("--wine-prefix", default=DEFAULT_PREFIX)
    ap.add_argument("--health-cmd", default="", help="custom shell health check (exit 0 = healthy)")
    ap.add_argument("--health-http", default="", help="Native-MCP initialize probe URL (e.g. http://127.0.0.1:22346/mcp)")
    ap.add_argument("--pgrep-pattern", default=r"terminal64\.exe")
    ap.add_argument("--wait-healthy", type=float, default=300.0, help="seconds to wait for health after relaunch (default 300)")
    ap.add_argument("--cooldown", type=float, default=600.0, help="min seconds between relaunches (default 600)")
    ap.add_argument("--max-relaunches", type=int, default=3, help="max relaunches per UTC day (default 3)")
    ap.add_argument("--state-file", type=Path, default=Path("logs/mt5_watchdog_state.json"))
    ap.add_argument("--status-file", type=Path, default=Path("logs/mt5_watchdog_status.json"))
    ap.add_argument("--log-file", type=Path, default=Path("logs/mt5_watchdog.log"))
    ap.add_argument("--once", action="store_true", help="check once, act if needed, exit (cron mode)")
    ap.add_argument("--dry-run", action="store_true", help="never launch; only log what would happen")
    args = ap.parse_args()

    launch_cmd = args.launch_cmd.strip() or (
        f'WINEPREFIX="{args.wine_prefix}" wine "{WIN_TERM}"'
    )

    state = _load_state(args.state_file)
    if state.get("day") != _today():
        state = {"day": _today(), "relaunches": 0, "consecutive_failures": state.get("consecutive_failures", 0)}
    state.setdefault("relaunches", 0)
    state.setdefault("consecutive_failures", 0)
    state.setdefault("total_relaunches", 0)

    def write_status(status: str, detail: str) -> None:
        status_doc = {
            "ts_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "state": status,          # ok | down | relaunched | failed | guard_hold | dry_run
            "detail": detail,
            "consecutive_failures": state["consecutive_failures"],
            "relaunches_today": state["relaunches"],
            "max_relaunches_per_day": args.max_relaunches,
            "launch_cmd": launch_cmd,
        }
        try:
            args.status_file.parent.mkdir(parents=True, exist_ok=True)
            args.status_file.write_text(json.dumps(status_doc, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def attempt_relaunch(reason: str) -> str:
        if state["relaunches"] >= args.max_relaunches:
            return f"guard_hold: {state['relaunches']}/{args.max_relaunches} relaunches used today ({reason})"
        last = _load_state(args.state_file).get("last_launch_ts", 0)
        if _now() - float(last or 0) < args.cooldown:
            return f"guard_hold: cooldown {int(args.cooldown)}s since last launch ({reason})"
        if args.dry_run:
            return f"dry_run: would run: {launch_cmd} ({reason})"
        _log(args.log_file, f"MT5 DOWN ({reason}) — relaunching: {launch_cmd}")
        try:
            log_fh = None
            if args.log_file:
                args.log_file.parent.mkdir(parents=True, exist_ok=True)
                log_fh = args.log_file.open("a", encoding="utf-8")
            subprocess.Popen(launch_cmd, shell=True, stdin=subprocess.DEVNULL,
                             stdout=log_fh or subprocess.DEVNULL, stderr=subprocess.STDOUT,
                             start_new_session=True)
        except OSError as exc:
            return f"failed: launch error: {exc}"
        state["relaunches"] += 1
        state["total_relaunches"] = state.get("total_relaunches", 0) + 1
        state["last_launch_ts"] = _now()
        _save_state(args.state_file, state)
        # wait for health to come back
        deadline = _now() + args.wait_healthy
        while _now() < deadline:
            time.sleep(5.0)
            ok, _ = health_ok(args)
            if ok:
                return f"relaunched: healthy after ~{int(_now() - state['last_launch_ts'])}s"
        return "failed: still unhealthy after relaunch — needs a human (login/AutoTrading/EA)"

    _log(args.log_file, f"watchdog start | mode={'once' if args.once else 'loop'} interval={args.interval}s "
                        f"fail-after={args.fail_after} max/day={args.max_relaunches} dry_run={args.dry_run}")
    while True:
        ok, how = health_ok(args)
        if ok:
            if state["consecutive_failures"]:
                _log(args.log_file, f"MT5 healthy again ({how})")
            state["consecutive_failures"] = 0
            _save_state(args.state_file, state)
            write_status("ok", how)
        else:
            state["consecutive_failures"] += 1
            _save_state(args.state_file, state)
            _log(args.log_file, f"health FAIL #{state['consecutive_failures']} ({how})")
            if state["consecutive_failures"] >= args.fail_after:
                result = attempt_relaunch(how)
                _log(args.log_file, f"relaunch result: {result}")
                if result.startswith(("relaunched", "failed", "guard_hold", "dry_run")):
                    write_status(result.split(":", 1)[0], result)
                    if result.startswith("relaunched"):
                        state["consecutive_failures"] = 0
                        _save_state(args.state_file, state)
                        write_status("ok", result)
            else:
                write_status("down", how)
        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
