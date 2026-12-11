"""Read-only Gold deal cash flow, distinct from strategy waves and account equity.

All XAUUSD_i executions on the selected USD demo account (including manual),
not bot attribution. Entry fees and partial exits are cash postings, not wins.
Never share a client, lock, or error path with the order/quote loop.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .aw_demo_executor import assert_demo_account
from .bridge.native import (
    NativeBridge,
    chart_clock_from_info,
    deal_side,
    deal_ticket,
    financial,
    find,
)
from .config import Config, load_dotenv

GOLD = "XAUUSD_i"
LIMIT = 10000


def read_broker_day(bridge: NativeBridge, login: str, server: str, now: datetime) -> dict[str, Any]:
    def verify() -> None:
        account = bridge.request("account_info")  # fresh on the native adapter
        assert_demo_account(account)
        if (
            str(account.get("login")) != login
            or account.get("server") != server
            or account.get("currency") != "USD"
            or account.get("account_money_verified") is False
        ):
            raise ValueError("demo account/currency does not match")

    verify()
    clock = chart_clock_from_info(bridge.call("get_time_information"))
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # Native versions differ in whether their range inputs are terminal labels
    # or UTC. Cover either interpretation, then filter by the verified instant.
    raw = bridge.call(
        "get_trading_history_orders",
        {
            "datetime_from": (start - timedelta(hours=14)).strftime("%Y-%m-%dT%H:%M:%S"),
            "datetime_to": (now + timedelta(hours=14)).strftime("%Y-%m-%dT%H:%M:%S"),
            "include_deals": True,
            "include_orders": False,
            "limit": LIMIT,
        },
    )
    verify()  # a terminal account switch during a slow read invalidates it
    rows = raw.get("deals") if isinstance(raw, dict) else None
    if (
        not isinstance(rows, list)
        or len(rows) >= LIMIT
        or raw.get("has_more")
        or raw.get("truncated")
        or raw.get("error")
        or raw.get("ok") is False
        or int(raw.get("total_deals", len(rows))) != len(rows)
    ):
        raise ValueError("missing or incomplete native deal list")
    postings, seen = [], set()
    net_complete = True
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid broker deal")
        sym = find(row, "symbol", "name", depth=0)
        if not sym and deal_side(row) in {"buy", "sell", "unknown"}:
            raise ValueError("unidentified execution")
        ticket = deal_ticket(row)
        if ticket in seen:
            raise ValueError("duplicate deal ticket")
        seen.add(ticket)
        if sym != GOLD:
            continue
        _, ts = clock.history_times(find(row, "time", "datetime", "deal_time", "time_msc", depth=0))
        if ts is None:
            raise ValueError("deal UTC unverified")
        if not start.timestamp() <= ts <= now.timestamp():
            continue
        side = deal_side(row)
        costs = [financial(find(row, k, depth=0)) for k in ("profit", "commission", "swap", "fee")]
        if None in costs or side not in {"buy", "sell"}:
            net_complete = False
        postings.append(
            {
                "symbol": GOLD,
                "venue": "MT5 DEMO",
                "deal": str(ticket),
                "side": side.upper(),
                "ts": ts,
                "closed_utc": datetime.fromtimestamp(ts, timezone.utc).isoformat(
                    timespec="seconds"
                ),
                "exit": financial(find(row, "price")),
                "volume": financial(find(row, "volume")),
                "pnl_usd": round(sum(costs), 2) if None not in costs else None,
            }
        )
    postings.sort(key=lambda r: (r["ts"], int(r["deal"])))
    return {
        "status": "verified" if net_complete else "incomplete",
        "day_utc": start.date().isoformat(),
        "as_of_utc": now.isoformat(timespec="seconds"),
        "deals": len(postings),
        "net_usd": round(sum(r["pnl_usd"] for r in postings), 2) if net_complete else None,
        "rows": postings if net_complete else [],
    }


def read_broker_day_from_file(files_dir: str | Path, symbol: str, now: datetime,
                              *, timeout: float = 10.0) -> dict[str, Any]:
    """Same day totals as :func:`read_broker_day`, over the TradeMCPFile EA.

    The native MCP adapter (``NativeBridge``) is not present on a Wine setup
    whose terminal exposes no MCP server; the Studio's only channel there is
    the file bridge. Until now that made the Gold line read
    ``Deals today UTC: unavailable`` while the EA was answering every ping
    (2026-12-11 report) - the numbers were there, just not on this path.

    ``DEAL_TIME`` is broker *server* time, so the UTC day window is widened by
    the measured offset and filtered on UTC afterwards.
    """
    from . import champion_ledger as cl
    from .broker_clock import probe_ea

    ea = probe_ea(files_dir, ping_timeout=min(timeout, 5.0))
    offset = ea.get("server_offset_seconds") or 0
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    raw = cl._bridge_request(str(files_dir), "history_deals", timeout,
                             date_from=int(start.timestamp()) - abs(offset) - 3600,
                             date_to=int(now.timestamp()) + abs(offset) + 3600)
    rows = raw if isinstance(raw, list) else (raw or {}).get("deals") or []
    postings, net_complete = [], True
    for row in rows:
        if not isinstance(row, dict) or str(row.get("symbol") or "") != symbol:
            continue
        ts = int(row.get("time") or 0) - offset          # server epoch -> UTC
        if not start.timestamp() <= ts <= now.timestamp():
            continue
        side = str(row.get("type") or "unknown").lower()
        costs = [row.get(k) for k in ("profit", "commission", "swap")]
        if any(v is None for v in costs) or side not in {"buy", "sell"}:
            net_complete = False
        postings.append({
            "symbol": symbol,
            "venue": "MT5 DEMO",
            "deal": str(row.get("ticket")),
            "side": side.upper(),
            "ts": ts,
            "closed_utc": datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds"),
            "exit": row.get("price"),
            "volume": row.get("volume"),
            "pnl_usd": round(sum(float(v or 0.0) for v in costs), 2) if net_complete else None,
        })
    postings.sort(key=lambda r: (r["ts"], r["deal"]))
    return {
        "status": "verified" if net_complete else "incomplete",
        "day_utc": start.date().isoformat(),
        "as_of_utc": now.isoformat(timespec="seconds"),
        "deals": len(postings),
        "net_usd": round(sum(r["pnl_usd"] or 0.0 for r in postings), 2) if net_complete else None,
        "rows": postings if net_complete else [],
        "server_offset_label": cl.offset_label(offset),
        "source": "file-bridge",
    }


class BrokerDayHistory:
    """One bounded asynchronous query per minute; never reuse a different account/day/session."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()
        self._key = None
        self._result: dict[str, Any] = {}
        self._until = 0.0
        self._busy = False

    def get(self, session: str, login: str, server: str, now: datetime) -> dict[str, Any]:
        key = (session, login, server, now.date())
        with self._lock:
            if self._key == key and time.monotonic() < self._until:
                return self._result
            if not self._busy:
                self._busy = True
                threading.Thread(
                    target=self._refresh, args=(key, now), daemon=True, name="studio-demo-deals"
                ).start()
            return {"status": "loading", "net_usd": None, "deals": None}

    def _refresh(self, key: tuple, now: datetime) -> None:
        bridge = None
        try:
            load_dotenv(self.root / ".env")
            cfg = Config.from_env()
            if urlparse(cfg.mcp_url).hostname not in ("127.0.0.1", "localhost", "::1"):
                raise ValueError("not a local demo terminal")
            bridge = NativeBridge(
                url=cfg.mcp_url, token=cfg.mcp_token, timeout=6.0, default_symbol=GOLD
            )
            result = read_broker_day(bridge, key[1], key[2], now)
        except Exception as exc:
            result = {
                "status": "unavailable",
                "reason": type(exc).__name__,
                "net_usd": None,
                "deals": None,
            }
            # No native MCP adapter (the usual Wine case): ask the file EA,
            # which is the same terminal the champion engines trade through.
            try:
                from .broker_clock import resolve_files_dir

                files_dir = resolve_files_dir(self.root)
                if files_dir:
                    fallback = read_broker_day_from_file(files_dir, GOLD, now)
                    fallback["native_reason"] = result["reason"]
                    result = fallback
            except Exception as exc2:  # noqa: BLE001
                result["file_fallback"] = f"{type(exc2).__name__}: {exc2}"
        finally:
            try:
                if bridge is not None:
                    bridge.close()
            finally:
                with self._lock:
                    self._key, self._result = key, result
                    self._until, self._busy = time.monotonic() + 60, False
