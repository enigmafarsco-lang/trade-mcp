#!/usr/bin/env python3
"""Export MT5 tick history to per-day JSONL through the native MCP bridge.

The terminal exposes ``get_chart_ticks_history`` with ``data_available_from``
(2025-01-02 on the current Alpari terminal). This script pages that tool and
writes UTC-second ticks, so ``replay_recorded_ticks.py`` can replay months of
real ticks on Linux without the Windows ``MetaTrader5`` package.

    PYTHONPATH=src python3 scripts/export_bridge_ticks.py \
        --symbols NAS100_i "MICRON TECH CFD_i" CRUDEF7_i \
        --from 2026-06-01 --to 2026-12-10 \
        --out-dir data_ticks --resolution 1

Output: ``data_ticks/<SYMBOL>/<SYMBOL>_<YYYY-MM-DD>.jsonl.gz`` with
``{"ts": <utc seconds>, "bid": ..., "ask": ...}``, one row per second (the last
tick of that second). ``--resolution 0`` writes every raw tick instead.
Resumable: a ``.done`` marker is written after each completed day.
"""
from __future__ import annotations

import argparse
import gzip
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.bridge.native import NativeBridge, chart_clock_from_info  # noqa: E402
from trade_mcp.config import Config, load_dotenv  # noqa: E402

TOKEN_FILE = Path.home() / ".config" / "trade-mcp" / "mcp_token"


def _clipboard() -> str:
    for binary, cmd in (("wl-paste", ["wl-paste", "-n"]),
                        ("xclip", ["xclip", "-selection", "clipboard", "-o"]),
                        ("xsel", ["xsel", "--clipboard", "--output"])):
        if shutil.which(binary):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
                if out.stdout.strip():
                    return out.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
    try:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        try:
            return str(root.clipboard_get()).strip()
        finally:
            root.destroy()
    except Exception:  # noqa: BLE001
        return ""


def _token(explicit: str) -> str:
    if explicit:
        return explicit
    try:
        saved = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    except OSError:
        pass
    for path in (ROOT / ".env", Path.home() / "trade-mcp-live" / ".env"):
        load_dotenv(path)
    cfg = Config.from_env()
    if cfg.mcp_token:
        return cfg.mcp_token
    print("کلید MCP را در MT5 (Tools > Options > MCP) کپی کن، بعد Enter بزن...", flush=True)
    input()
    token = _clipboard()
    if not token:
        raise SystemExit("کلیپ‌بورد خالی است؛ --token بده.")
    return token


def _safe(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _parse_ms(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _utc_epoch(dt: datetime, offset: int | None) -> float:
    if dt.tzinfo is not None:
        return dt.timestamp()
    # MT5 history is broker wall-clock; subtract the verified server offset.
    return dt.replace(tzinfo=timezone.utc).timestamp() - (offset or 0)


def _fetch_day(
    bridge: NativeBridge,
    clock,
    symbol: str,
    day: datetime,
    offset: int | None,
    limit: int,
    resolution: int,
    out_path: Path,
) -> int:
    start = day.strftime("%Y-%m-%dT%H:%M:%S")
    end = (day + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S")
    cursor = start
    written = 0
    last_sec: int | None = None
    last_bid = last_ask = 0.0
    handle = gzip.open(out_path, "wt", encoding="utf-8")

    def flush() -> None:
        nonlocal written
        if last_sec is not None and last_bid > 0 and last_ask >= last_bid:
            handle.write(json.dumps({"ts": last_sec, "bid": last_bid, "ask": last_ask},
                                    separators=(",", ":")) + "\n")
            written += 1

    try:
        while cursor < end:
            raw = bridge.call(
                "get_chart_ticks_history",
                {"symbol": symbol, "datetime_from": cursor, "datetime_to": end, "limit": limit},
            )
            rows = (raw.get("history") or []) if isinstance(raw, dict) else []
            if not rows:
                break
            for row in rows:
                dt = _parse_ms(row.get("time_ms"))
                if dt is None:
                    continue
                bid = float(row.get("bid") or 0.0)
                ask = float(row.get("ask") or 0.0)
                if bid <= 0 or ask < bid:
                    continue
                ts = _utc_epoch(dt, offset)
                sec = int(ts)
                if resolution <= 0:
                    handle.write(json.dumps({"ts": round(ts, 3), "bid": bid, "ask": ask},
                                            separators=(",", ":")) + "\n")
                    written += 1
                    continue
                if sec != last_sec:
                    flush()
                    last_sec, last_bid, last_ask = sec, bid, ask
                else:
                    last_bid, last_ask = bid, ask
            last_dt = _parse_ms(rows[-1].get("time_ms"))
            if last_dt is None:
                break
            nxt = last_dt + timedelta(milliseconds=1)
            new_cursor = nxt.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
            if new_cursor <= cursor:
                break
            cursor = new_cursor
        flush()
    finally:
        handle.close()
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="")
    parser.add_argument("--token", default="")
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--from", dest="dt_from", default="2026-06-01")
    parser.add_argument("--to", dest="dt_to", default="2026-12-10")
    parser.add_argument("--out-dir", default="data_ticks")
    parser.add_argument("--limit", type=int, default=100000)
    parser.add_argument("--resolution", type=int, default=1,
                        help="1 = one row per second (last tick); 0 = every raw tick")
    parser.add_argument("--resume", action="store_true", default=True)
    args = parser.parse_args(argv)

    for path in (ROOT / ".env", Path.home() / "trade-mcp-live" / ".env"):
        load_dotenv(path)
    cfg = Config.from_env()
    url = args.url or cfg.mcp_url
    token = _token(args.token)
    bridge = NativeBridge(url=url, token=token, default_symbol=args.symbols[0], timeout=60.0)
    try:
        clock = chart_clock_from_info(bridge.call("get_time_information"))
        offset = clock.wall_minus_utc
        print(f"server wall_minus_utc={offset}s  url={url}")
        day = datetime.strptime(args.dt_from, "%Y-%m-%d")
        end = datetime.strptime(args.dt_to, "%Y-%m-%d")
        while day < end:
            for symbol in args.symbols:
                folder = Path(args.out_dir).expanduser() / _safe(symbol)
                folder.mkdir(parents=True, exist_ok=True)
                name = f"{_safe(symbol)}_{day:%Y-%m-%d}.jsonl.gz"
                out_path = folder / name
                done = folder / f"{name}.done"
                if args.resume and done.exists() and out_path.exists():
                    continue
                try:
                    written = _fetch_day(bridge, clock, symbol,
                                         day.replace(tzinfo=None), offset,
                                         max(1, min(args.limit, 100000)),
                                         args.resolution, out_path)
                except Exception as exc:  # noqa: BLE001 - keep other days going
                    print(f"[ERROR] {symbol} {day:%Y-%m-%d}: {type(exc).__name__}: {exc}", flush=True)
                    continue
                if written:
                    done.write_text(str(written), encoding="utf-8")
                print(f"{symbol:22s} {day:%Y-%m-%d}  rows={written}", flush=True)
            day += timedelta(days=1)
    finally:
        bridge.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
