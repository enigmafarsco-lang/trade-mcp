"""فید تیک فقط-خواندنی، با فهرست مجاز خودش.

`ReadOnlyNativeFeed` عمداً فقط ۴ ابزار دارد و `get_chart_ticks_history`
جزوشان نیست. این فید همان گاردها را دارد ولی یک ابزار مجاز است —
و فقط یکی:

    get_chart_ticks_history

نه سفارش، نه تغییر، نه چیز دیگر. `unsafe_operation_excluded` برای هر
نامی غیر از این یکی.

دور زدن گارد نیست؛ **مجوز برای یک خواندن اضافه** است، با همان
loopback-only و همان NoRedirect.
"""
from __future__ import annotations

from typing import Any

from daytrade_m1_paper_window import NoRedirect, build_opener, ProxyHandler
from daytrade_mt5_readonly_check import Blocked, local_terminal_url
from trade_mcp.mcpclient import McpHttpClient

ALLOWED_TICK_TOOLS = frozenset({"get_chart_ticks_history"})


class ReadOnlyTickFeed:
    """فقط get_chart_ticks_history. هیچ چیز دیگر."""

    def __init__(self, url: str, token: str, symbol: str, timeout: float = 60.0):
        if not local_terminal_url(url) or not token:
            raise Blocked("client_unavailable")
        self.symbol = symbol
        self.client = McpHttpClient(url, token, timeout=timeout)
        self.client._opener = build_opener(ProxyHandler({}), NoRedirect())
        self.tool_calls: dict[str, int] = {k: 0 for k in ALLOWED_TICK_TOOLS}

    def _call(self, name: str, args: dict[str, Any]) -> Any:
        if name not in ALLOWED_TICK_TOOLS:
            raise Blocked("unsafe_operation_excluded")
        self.tool_calls[name] += 1
        res = self.client.call_tool(name, args)
        body = McpHttpClient.structured_content(res)
        if not isinstance(res, dict) or res.get("isError"):
            raise Blocked("tool_error")
        if isinstance(body, dict) and (body.get("ok") is False or bool(body.get("error"))):
            raise Blocked("tool_error")
        if not isinstance(body, (dict, list)):
            raise Blocked("invalid_data")
        return body

    def ticks(self, start, end, limit: int = 200000) -> list[dict[str, Any]]:
        raw = self._call("get_chart_ticks_history", {
            "symbol": self.symbol,
            "datetime_from": start.isoformat(timespec="seconds"),
            "datetime_to": end.isoformat(timespec="seconds"),
            "limit": int(limit),
        })
        return extract_ticks(raw)


def extract_ticks(raw: Any) -> list[dict[str, Any]]:
    """لیست تیک را از هر شکلی که ابزار می‌دهد بیرون بکش."""
    if isinstance(raw, list):
        return [t for t in raw if isinstance(t, dict)]
    if isinstance(raw, dict):
        for k in ("ticks", "data", "items", "result", "history", "rows"):
            v = raw.get(k)
            if isinstance(v, list):
                return [t for t in v if isinstance(t, dict)]
            if isinstance(v, dict):
                for k2 in ("ticks", "data", "items", "rows"):
                    v2 = v.get(k2)
                    if isinstance(v2, list):
                        return [t for t in v2 if isinstance(t, dict)]
    return []


def tick_time(t: dict[str, Any]) -> float | None:
    """زمان تیک به epoch ثانیه، هر شکلی که باشد."""
    from datetime import datetime
    for k in ("time", "timestamp", "datetime", "time_msc"):
        v = t.get(k)
        if v is None:
            continue
        if isinstance(v, (int, float)):
            v = float(v)
            return v / 1000.0 if v > 1e11 else v
        if isinstance(v, str):
            try:
                return datetime.fromisoformat(v.replace("Z", "")).timestamp()
            except Exception:
                continue
    return None


def tick_price(t: dict[str, Any]) -> tuple[float, float] | None:
    """(bid, ask) یا (mid, mid) اگر bid/ask نبود."""
    b = t.get("bid")
    a = t.get("ask")
    try:
        if b is not None and a is not None:
            bf, af = float(b), float(a)
            if bf > 0 and af > 0:
                return bf, af
        if b is not None:
            bf = float(b)
            return (bf, bf) if bf > 0 else None
        for k in ("price", "last", "mid"):
            if t.get(k) is not None:
                pf = float(t[k])
                return (pf, pf) if pf > 0 else None
    except (TypeError, ValueError):
        return None
    return None
