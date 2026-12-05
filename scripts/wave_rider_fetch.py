"""صفحه‌بندی get_chart_history — مشترک بین wave_rider و fetch_tf."""
from __future__ import annotations
import time
from typing import Any


def fetch_page(feed: Any, period: str, start, end, limit: int = 1450,
               retries: int = 2) -> list[list[float]]:
    from datetime import datetime
    from daytrade_mt5_readonly_check import Blocked, compact_bars
    from trade_mcp.mcpclient import McpError
    for attempt in range(retries + 1):
        try:
            data = feed._call("get_chart_history", {
                "symbol": feed.symbol,
                "period": period,
                "datetime_from": start.isoformat(timespec="seconds"),
                "datetime_to": end.isoformat(timespec="seconds"),
                "limit": int(limit),
            })
            bars, _ = compact_bars(data)
            return bars
        except Blocked as exc:
            if getattr(exc, "reason", "") in ("empty_data", "insufficient_history",
                                              "tool_error", "invalid_data"):
                return []
            raise
        except McpError:
            if attempt >= retries:
                return []
            time.sleep(0.3 * (attempt + 1))
    return []
