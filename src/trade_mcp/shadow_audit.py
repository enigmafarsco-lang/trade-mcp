"""Audit of the last N hours: which mothers stayed shadow-only, and why.

The user's question (2026-12-11) had three parts, and each one needs data:

1. "Why were some trades only shadow?" — a mother becomes shadow-only when a
   filter refuses it (bad hour of the session, 3-loss chain cooldown, spread)
   or when the order never reached the broker (no ticket). The audit names the
   filter per mother.
2. "Was the session/broker clock wrong, so the trade never started?" — the
   engine's session bucket is computed from the host UTC clock, and the bar/tick
   times come from the EA. This module compares the host clock with the EA's own
   UTC stamp and with the newest M1 bar it serves, and re-runs the bad-hour test
   on shifted log times: if the verdict does not change under ±1h/±2h, no clock
   correction would have allowed that trade.
3. "Was there any other trade?" — MT5 deal history for every champion magic, so
   the broker answers it, not the log.

Read-only: nothing here sends an order.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from trade_mcp import broker_clock as bc
from trade_mcp import champion_ledger as cl

ENGINE_DIRS = {
    "XAUUSD_i": ("live_state", 770101, 770102),
    "BRN_i": ("live_state_brent", 770201, 770202),
    "BITCOIN_i": ("live_state_btc", 770301, 770302),
    "ETHEREUM_i": ("live_state_eth", 770401, 770402),
}
TEHRAN = ZoneInfo("Asia/Tehran")


def _lines_since(path: Path, since: datetime) -> list[str]:
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    kept = []
    for ln in raw:
        if not ln.startswith("["):
            continue
        stamp = cl._parse_ts(ln[1:21].split("]")[0])
        if stamp is not None and stamp >= since:
            kept.append(ln)
    return kept


def _clock_cross_check(files_dir: str, symbol: str) -> dict[str, Any]:
    out: dict[str, Any] = {"host_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    try:
        hello = bc.read_status(files_dir) if files_dir else {}
    except Exception:                                     # noqa: BLE001
        hello = {}
    ea_epoch = hello.get("utc_epoch")
    if ea_epoch:
        now_ts = datetime.now(timezone.utc).timestamp()
        skew = now_ts - float(ea_epoch)
        out["ea_utc"] = datetime.fromtimestamp(float(ea_epoch), tz=timezone.utc).isoformat(timespec="seconds")
        out["host_minus_ea_seconds"] = round(skew, 1)
        out["agrees"] = abs(skew) <= 5
    # Only ask the bridge when the EA is actually alive: a 6 s timeout per
    # symbol x 4 symbols made the audit look hung when MT5 was closed.
    if files_dir and hello.get("updated_at"):
        try:
            rows = cl._bridge_request(files_dir, "rates", timeout=3.0, symbol=symbol,
                                      timeframe="M1", count=3) or []
            bars = (rows.get("rates") if isinstance(rows, dict) else rows) or []
            if bars:
                bar = max(bars, key=lambda r: float(r.get("time") or 0))
                bar_ts = float(bar.get("time") or 0)
                now_ts = datetime.now(timezone.utc).timestamp()
                out["last_m1_bar_utc"] = datetime.fromtimestamp(bar_ts, tz=timezone.utc).isoformat(timespec="seconds")
                out["last_bar_age_minutes"] = round((now_ts - bar_ts) / 60.0, 1)
                out["bar_clock_ok"] = abs(now_ts - bar_ts) <= 900
        except Exception as exc:                          # noqa: BLE001
            out["bars_reason"] = str(exc)
    return out


def _deals(files_dir: str, since: datetime) -> dict[str, Any]:
    if not files_dir:
        return {"status": "unavailable", "reason": "no MQL5/Files directory"}
    offset = None
    try:
        hello = bc.read_status(files_dir) or {}
        if hello.get("updated_at"):
            offset = (bc.probe_ea(files_dir, ping_timeout=2.5) or {}).get("server_offset_seconds")
    except Exception:                                     # noqa: BLE001
        offset = None
    start = int(since.timestamp()) - 86400
    try:
        raw = cl._bridge_request(files_dir, "history_deals", timeout=8.0,
                                 start=start, count=500) or []
    except Exception as exc:                              # noqa: BLE001
        return {"status": "unavailable", "reason": str(exc), "rows": []}
    rows: list[dict[str, Any]] = []
    for d in raw:
        magic = d.get("magic")
        try:
            if magic is not None and int(magic) not in cl.CHAMPION_MAGICS:
                continue
        except (TypeError, ValueError):
            continue
        entry = str(d.get("entry") if d.get("entry") is not None else "").strip().lower()
        if entry in ("0", "in", "deal_entry_in"):
            continue                                      # only round-trips
        server_epoch = float(d.get("time") or 0) + (int(offset) if offset else 0)
        ts = datetime.fromtimestamp(server_epoch, tz=timezone.utc)
        if ts < since:
            continue
        rows.append({
            "symbol": d.get("symbol"), "ticket": d.get("ticket"), "magic": magic,
            "profit": round(float(d.get("profit") or 0) + float(d.get("commission") or 0)
                            + float(d.get("swap") or 0), 2),
            "closed_utc": ts.isoformat(timespec="seconds"),
            "closed_tehran": ts.astimezone(TEHRAN).isoformat(timespec="seconds"),
        })
    per_symbol: dict[str, dict[str, Any]] = {}
    for r in rows:
        s = per_symbol.setdefault(str(r["symbol"]), {"deals": 0, "net_usd": 0.0})
        s["deals"] += 1
        s["net_usd"] = round(s["net_usd"] + r["profit"], 2)
    return {"status": "verified", "offset_label": cl.offset_label(offset),
            "rows": rows, "per_symbol": per_symbol}


def shadow_audit(root: Path, *, hours: float = 24.0, symbol: str = "ALL",
                 files_dir: str = "", symbols: list[str] | None = None) -> dict[str, Any]:
    """Everything needed to answer "shadow? clock? any other trade?" for the window."""
    root = Path(root)
    since = datetime.now(timezone.utc).timestamp() - max(1.0, float(hours)) * 3600.0
    since_dt = datetime.fromtimestamp(since, tz=timezone.utc)
    wanted = symbols or list(ENGINE_DIRS)
    if symbol and symbol.upper() != "ALL":
        wanted = [s for s in wanted if s.upper() == symbol.upper()]

    engines: dict[str, Any] = {}
    for sym in wanted:
        sub, mother, child = ENGINE_DIRS[sym]
        base = root / "champions-offline" / sub
        lines = _lines_since(base / "trader.log", since_dt)
        audit = cl.audit_log_lines(lines, sym, shifts_hours=(1, 2, -1, -2))
        layout: dict[str, Any] = {}
        try:
            import json
            layout = json.loads((base / "layout.json").read_text())
        except Exception:                                 # noqa: BLE001
            layout = {}
        state: dict[str, Any] = {}
        try:
            import json
            state = json.loads((base / "state.json").read_text())
        except Exception:                                 # noqa: BLE001
            state = {}
        # real orders that the broker still/again holds are visible in the log
        orders = [ln for ln in lines if "OPEN " in ln and "ticket=" in ln]
        engines[sym] = {
            "state_dir": sub, "magics": [mother, child], "log_lines": len(lines),
            "orders_seen_in_log": len(orders),
            "bad_buckets": layout.get("bad_buckets") or {},
            "loss_streak": state.get("loss_streak"),
            "triggers": (state.get("triggers") or [])[-5:],
            **audit,
        }
        engines[sym]["clock"] = _clock_cross_check(files_dir, sym)

    return {
        "ok": True,
        "hours": hours,
        "since_utc": since_dt.isoformat(timespec="seconds"),
        "symbol": symbol,
        "engines": engines,
        "deals": _deals(files_dir, since_dt) if files_dir else
                 {"status": "unavailable", "reason": "no MQL5/Files directory", "rows": []},
        "now": bc.time_row(datetime.now(timezone.utc).timestamp(),
                           server_offset=(bc.probe_ea(files_dir).get("server_offset_seconds")
                                          if files_dir else None)),
    }
