"""MT5 chart coordinates and actual UTC are different time domains.

Keep the historical engine/replay contract: naive server labels encoded as if
UTC; explicitly zoned server clocks encoded as instants. Never consult host TZ.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

CHART_TIME = "mt5_chart"


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M"):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    return None


def to_epoch(value: Any) -> int:
    """Legacy wire encoding: seconds, milliseconds or an ISO/broker date string."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        number = int(value)
        return number // 1000 if number > 100_000_000_000 else number
    text = str(value).strip()
    if re.fullmatch(r"\d+", text):
        return to_epoch(int(text))
    dt = parse_timestamp(text)
    if dt is None:
        return 0
    return int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp())


@dataclass(frozen=True)
class ChartClock:
    server: datetime | None
    wall_minus_utc: int | None

    @classmethod
    def from_wire(cls, server: Any, utc: Any) -> ChartClock:
        dt = parse_timestamp(server)
        offset = dt.utcoffset() if dt is not None else None
        if offset is not None:
            return cls(dt, int(offset.total_seconds()))
        # Only a paired, timezone-like delta is useful. local_time and the
        # workstation's timezone are NOT evidence of the broker's offset.
        gmt = parse_timestamp(utc)
        if dt is not None and gmt is not None and gmt.utcoffset() is not None:
            delta = to_epoch(server) - to_epoch(utc)
            rounded = round(delta / 900) * 900
            if abs(delta) <= 14 * 3600 and abs(delta - rounded) <= 2:
                return cls(dt, rounded)
        return cls(dt, None)

    def history_times(self, raw: Any) -> tuple[int | None, int | None]:
        """(engine/chart coordinate, UTC instant); None means conversion unverified."""
        stamp = to_epoch(raw)
        if stamp <= 0:
            return None, None
        dt = parse_timestamp(raw)
        zoned = dt is not None and dt.utcoffset() is not None
        engine_uses_utc = self.server is not None and self.server.utcoffset() is not None
        offset = self.wall_minus_utc
        if zoned:
            chart = stamp if engine_uses_utc else (stamp + offset if offset is not None else None)
            return chart, stamp
        utc = stamp - offset if offset is not None else None
        return (utc if engine_uses_utc else stamp), utc


def tick_clocks(chart_ts: float) -> dict[str, Any]:
    # Receipt/write time is not a verified exchange execution timestamp.
    return {
        "ts": round(chart_ts, 3),
        "ts_basis": CHART_TIME,
        "received_ts_utc": round(time.time(), 3),
    }
