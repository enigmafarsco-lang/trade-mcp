"""Causal, local-data paper replay for XAUUSD and other quote streams.

This module is deliberately separate from the broker bridge and from OpenCode.
It accepts an already downloaded tick or M1 file, exposes only the prefix that
was available at a decision cutoff, and consumes later records only after the
decision has been recorded.  It never sends an order and never fabricates a
quote, spread, timestamp, or contract conversion.

The replay is an experiment harness, not evidence of live profitability.  Tick
input can produce quote-based outcomes.  M1 input is supported for context and
for a clearly-labelled OHLC approximation; a candle that touches both
protective levels is marked ambiguous rather than resolved by an invented
intrabar ordering.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

UTC = timezone.utc
TICK = "tick"
M1 = "m1"
MODES = {TICK, M1}


class ReplayDataError(ValueError):
    """Raised when local market data is missing, malformed, or out of order."""


class DecisionError(ValueError):
    """Raised when a model decision cannot be simulated without guessing."""


def _finite(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or value is None:
        raise ReplayDataError(f"{field_name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ReplayDataError(f"{field_name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ReplayDataError(f"{field_name} must be a finite number")
    return number


def _positive(value: Any, field_name: str) -> float:
    number = _finite(value, field_name)
    if number <= 0:
        raise ReplayDataError(f"{field_name} must be greater than zero")
    return number


def _optional_number(value: Any, field_name: str) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    return _finite(value, field_name)


_OFFSET_RE = re.compile(r"^[+-](?:[01]\d|2[0-3]):[0-5]\d$")


def _naive_timezone(value: str) -> timezone | ZoneInfo:
    """Resolve a caller-supplied basis for naive broker wall-clock labels."""
    basis = str(value).strip()
    if not basis or basis.lower() == "reject":
        raise ReplayDataError(
            "naive timestamp requires --naive-timezone; the column name is not a timezone contract"
        )
    if basis.lower() in {"utc", "z", "+00:00"}:
        return UTC
    if _OFFSET_RE.fullmatch(basis):
        sign = 1 if basis[0] == "+" else -1
        hours, minutes = (int(part) for part in basis[1:].split(":"))
        return timezone(sign * timedelta(hours=hours, minutes=minutes))
    try:
        return ZoneInfo(basis)
    except ZoneInfoNotFoundError as exc:
        raise ReplayDataError(
            f"unknown naive timestamp timezone {basis!r}; use UTC, an offset such as +02:00, or an IANA zone"
        ) from exc


def _parse_text_datetime(text: str, field_name: str) -> datetime:
    normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        # MetaTrader/Alpari exports commonly use a broker-wall-clock date
        # such as 2026.01.02 07:00.  Parsing the shape is safe; assigning its
        # timezone is deliberately left to _timestamp's explicit contract.
        for fmt in (
            "%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
            "%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
            "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
            "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M",
            "%Y%m%d %H%M%S", "%Y%m%d %H%M",
        ):
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
    raise ReplayDataError(f"invalid {field_name} timestamp")


def _timestamp(
    value: Any, *, field_name: str, milliseconds: bool = False,
    naive_time_basis: str = "reject",
) -> datetime:
    """Parse a timestamp without consulting the workstation timezone.

    Numeric ``time``/``ts`` fields are epoch seconds, while ``time_ms`` and
    ``time_msc`` are epoch milliseconds.  Text without an offset is a broker
    wall-clock label and is rejected unless the caller supplies its verified
    timezone.  A header such as ``time_utc`` is not treated as proof by itself.
    """
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, bool) or value is None:
        raise ReplayDataError(f"{field_name} is required")
    elif isinstance(value, (int, float)):
        number = _finite(value, field_name)
        if milliseconds:
            number /= 1000.0
        result = datetime.fromtimestamp(number, tz=UTC)
    else:
        text = str(value).strip()
        if not text:
            raise ReplayDataError(f"{field_name} is required")
        # Numeric strings retain the same explicit unit as their field name.
        try:
            number = float(text)
        except ValueError:
            number = None
        if number is not None and math.isfinite(number):
            if milliseconds:
                number /= 1000.0
            result = datetime.fromtimestamp(number, tz=UTC)
        else:
            result = _parse_text_datetime(text, field_name)
    if result.tzinfo is None or result.utcoffset() is None:
        if naive_time_basis == "reject":
            raise ReplayDataError(
                f"{field_name} timestamp must include a timezone or an explicit UTC basis"
            )
        tz = _naive_timezone(naive_time_basis)
        # ZoneInfo can have an ambiguous or nonexistent local wall-clock time.
        # Refuse both rather than choosing fold=0 or silently shifting it.
        candidates = []
        for fold in (0, 1):
            candidate = result.replace(tzinfo=tz, fold=fold)
            round_trip = candidate.astimezone(UTC).astimezone(tz).replace(tzinfo=None)
            if round_trip == result:
                candidates.append(candidate)
        if not candidates:
            raise ReplayDataError(f"{field_name} timestamp is nonexistent in {naive_time_basis}")
        if len({candidate.astimezone(UTC) for candidate in candidates}) > 1:
            raise ReplayDataError(f"{field_name} timestamp is ambiguous in {naive_time_basis}")
        result = candidates[0]
    return result.astimezone(UTC)


def _normalize_name(value: Any) -> str:
    text = str(value).replace("\ufeff", "").strip().strip('<>\"\' ').lower()
    return "".join(char for char in text if char not in " _-.")


def _value(row: Mapping[str, Any], *names: str) -> tuple[Any, str | None]:
    lowered = {_normalize_name(key): value for key, value in row.items()}
    for name in names:
        key = _normalize_name(name)
        if key in lowered and lowered[key] not in (None, ""):
            return lowered[key], name
    return None, None


def _row_timestamp(row: Mapping[str, Any], *, naive_time_basis: str = "reject") -> datetime:
    value, key = _value(row, "time_ms", "time_msc", "timestamp_ms", "ts_ms")
    if key:
        return _timestamp(value, field_name=key, milliseconds=True, naive_time_basis=naive_time_basis)
    value, key = _value(row, "time_utc")
    if key:
        return _timestamp(value, field_name=key, naive_time_basis=naive_time_basis)
    date_value, date_key = _value(row, "date", "day")
    time_value, time_key = _value(row, "time", "clock")
    if date_key and time_key and not isinstance(date_value, (int, float)):
        return _timestamp(
            f"{date_value} {time_value}", field_name=f"{date_key}+{time_key}",
            naive_time_basis=naive_time_basis,
        )
    value, key = _value(row, "timestamp", "datetime", "date", "time", "ts")
    if key:
        return _timestamp(value, field_name=key, naive_time_basis=naive_time_basis)
    raise ReplayDataError(
        "each row requires time_ms, time_msc, time_utc, timestamp, time, or ts"
    )


def _read_rows(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path).expanduser()
    if not source.is_file():
        raise ReplayDataError(f"data file does not exist: {source}")
    if source.stat().st_size > 512 * 1024 * 1024:
        raise ReplayDataError("data file exceeds the 512 MiB safety limit")

    raw = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            raw = source.read_text(encoding=encoding, errors="strict")
            break
        except UnicodeDecodeError:
            continue
    if raw is None:
        raise ReplayDataError("file encoding is not supported")
    if source.suffix.lower() in {".csv", ".txt"}:
        lines = [line for line in raw.splitlines() if line.strip()]
        if not lines:
            raise ReplayDataError("CSV file is empty")

        def delimiter_for(line: str) -> str:
            return "\t" if "\t" in line else ";" if ";" in line else ","

        def is_header(values: Sequence[str]) -> bool:
            names = {_normalize_name(value) for value in values}
            time_fields = {
                "time", "timeutc", "timems", "timemsc", "timestampms", "tsms",
                "timestamp", "datetime", "date", "day", "ts",
            }
            price_fields = {"open", "high", "low", "close", "bid", "ask"}
            return bool(names & time_fields) and bool(names & price_fields)

        # Ignore a bounded textual preamble only when a real price/time header
        # is found. If there is no header, all rows remain candidate data.
        header_index: int | None = None
        delimiter = delimiter_for(lines[0])
        for index, line in enumerate(lines[:30]):
            candidate_delimiter = delimiter_for(line)
            candidate = next(csv.reader([line], delimiter=candidate_delimiter))
            if is_header(candidate):
                header_index, delimiter = index, candidate_delimiter
                break
        table = list(csv.reader(lines[header_index:] if header_index is not None else lines,
                                delimiter=delimiter))
        if not table:
            raise ReplayDataError("CSV file has no usable rows")
        if header_index is not None:
            header = table[0]
            normalized_header = [_normalize_name(value) for value in header]
            if normalized_header == ["ts", "datetime", "open", "high", "low", "close", ""]:
                # The attached three-month export has a split display
                # datetime: ts,date,time,open,high,low,close, while its header
                # contains only the unsplit `datetime` label. The numeric `ts`
                # is the authoritative epoch-second timestamp; date/time here
                # are display columns and are not assigned a guessed timezone.
                rows = []
                for line_number, values in enumerate(table[1:], 2):
                    if len(values) != 7:
                        raise ReplayDataError(
                            f"split-datetime CSV row {line_number} must have seven columns"
                        )
                    rows.append({
                        "ts": values[0], "open": values[3], "high": values[4],
                        "low": values[5], "close": values[6],
                    })
                if not rows:
                    raise ReplayDataError("CSV file has a header but no data rows")
                return rows
            rows = [dict(zip(header, values, strict=False)) for values in table[1:]]
            if not rows:
                raise ReplayDataError("CSV file has a header but no data rows")
            return rows

        def number(value: str) -> float | None:
            try:
                result = float(value.strip())
            except (TypeError, ValueError):
                return None
            return result if math.isfinite(result) else None

        def clock_label(value: str) -> bool:
            return bool(re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?", value.strip()))

        # Headerless exports seen in the Gold branches include either
        # timestamp,open,high,low,close[,volume],
        # date,time,open,high,low,close[,volume], or
        # epoch,iso,open,high,low,close[,volume].
        rows = []
        for line_number, values in enumerate(table, 1):
            if len(values) >= 6 and (
                number(values[0]) is None and clock_label(values[1])
                and all(number(value) is not None for value in values[2:6])
            ):
                rows.append({
                    "timestamp": f"{values[0]} {values[1]}",
                    "open": values[2], "high": values[3], "low": values[4],
                    "close": values[5], "volume": values[6] if len(values) > 6 else None,
                })
            elif len(values) >= 7 and all(number(value) is not None for value in values[2:6]):
                rows.append({
                    "timestamp": values[0], "open": values[2], "high": values[3],
                    "low": values[4], "close": values[5], "volume": values[6],
                })
            elif len(values) >= 5:
                rows.append({
                    "timestamp": values[0], "open": values[1], "high": values[2],
                    "low": values[3], "close": values[4],
                    "volume": values[5] if len(values) > 5 else None,
                })
            else:
                raise ReplayDataError(f"headerless CSV row {line_number} has too few columns")
        return rows

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        rows = []
        for line_number, line in enumerate(raw.splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ReplayDataError(f"invalid JSON on line {line_number}") from exc
            if not isinstance(item, dict):
                raise ReplayDataError(f"JSONL line {line_number} is not an object") from None
            rows.append(item)
        if not rows:
            raise ReplayDataError("file is neither a JSON array/object nor JSONL") from None
        return rows

    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = None
        for key in ("rows", "rates", "ticks", "bars", "data"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                rows = candidate
                break
        if rows is None:
            # A one-line JSONL segment is also valid JSON as a single object.
            # Accept it only when it has a recognizable market-row field; do
            # not reinterpret arbitrary metadata objects as one observation.
            names = {_normalize_name(key) for key in payload}
            if names & {
                "timems", "timemsc", "timestampms", "tsms", "timestamp",
                "datetime", "date", "time", "timeutc", "ts", "bid", "ask",
                "open", "high", "low", "close",
            }:
                rows = [payload]
            else:
                raise ReplayDataError("JSON object must contain rows, rates, ticks, bars, data, or one market row")
    else:
        raise ReplayDataError("JSON root must be an array or an object containing rows")
    if not rows or any(not isinstance(row, dict) for row in rows):
        raise ReplayDataError("data contains no usable object rows")
    return rows


@dataclass(frozen=True, slots=True)
class MarketRecord:
    """One immutable local observation.

    For ticks, ``timestamp`` is the quote time and bid/ask are actual observed
    sides.  For M1, ``timestamp`` is the bar start and OHLC are actual bar
    fields; bid/ask are optional and are used only when explicitly present.
    """

    timestamp: datetime
    mode: Literal["tick", "m1"]
    source_index: int
    bid: float | None = None
    ask: float | None = None
    bar_open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    spread: float | None = None

    @property
    def end_timestamp(self) -> datetime:
        return self.timestamp if self.mode == TICK else self.timestamp + timedelta(minutes=1)

    def public(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "timestamp": self.timestamp.isoformat(),
            "mode": self.mode,
            "source_index": self.source_index,
        }
        if self.mode == TICK:
            result.update({"bid": self.bid, "ask": self.ask})
        else:
            result.update({
                "open": self.bar_open,
                "high": self.high,
                "low": self.low,
                "close": self.close,
            })
            if self.bid is not None and self.ask is not None:
                result.update({"bid": self.bid, "ask": self.ask})
            if self.spread is not None:
                result["spread"] = self.spread
        return result


def parse_records(
    rows: Iterable[Mapping[str, Any]], mode: str = "auto", *,
    naive_time_basis: str = "reject",
) -> list[MarketRecord]:
    """Parse strict tick or M1 rows without sorting, filling, or deduplicating."""
    if not isinstance(naive_time_basis, str) or not naive_time_basis.strip():
        raise ReplayDataError("naive_time_basis must be reject or an explicit timezone")
    selected = str(mode).strip().lower()
    if selected not in {"auto", *MODES}:
        raise ReplayDataError("mode must be auto, tick, or m1")

    records: list[MarketRecord] = []
    previous: datetime | None = None
    detected: str | None = None
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise ReplayDataError(f"row {index} is not an object")
        timestamp = _row_timestamp(row, naive_time_basis=naive_time_basis)
        bid_value, _ = _value(row, "bid", "bid_price")
        ask_value, _ = _value(row, "ask", "ask_price")
        o_value, _ = _value(row, "open", "o")
        h_value, _ = _value(row, "high", "h")
        l_value, _ = _value(row, "low", "l")
        c_value, _ = _value(row, "close", "c")
        has_quote = bid_value is not None and ask_value is not None
        has_ohlc = all(value is not None for value in (o_value, h_value, l_value, c_value))
        if selected == "auto":
            current = TICK if has_quote and not has_ohlc else M1 if has_ohlc else None
        else:
            current = selected
        if current is None:
            raise ReplayDataError(
                f"row {index} must contain bid/ask for tick data or open/high/low/close for M1"
            )
        if detected is not None and current != detected:
            raise ReplayDataError("mixed tick and M1 rows are not supported")
        detected = current
        if previous is not None and timestamp <= previous:
            raise ReplayDataError(
                "rows must be strictly increasing; the loader never sorts or deduplicates"
            )
        previous = timestamp

        if current == TICK:
            if not has_quote:
                raise ReplayDataError(f"row {index} is missing bid/ask")
            bid = _positive(bid_value, f"row {index} bid")
            ask = _positive(ask_value, f"row {index} ask")
            if ask < bid:
                raise ReplayDataError(f"row {index} has ask below bid")
            records.append(MarketRecord(timestamp, TICK, index, bid=bid, ask=ask))
            continue

        if not has_ohlc:
            raise ReplayDataError(f"row {index} is missing complete OHLC")
        if timestamp.second or timestamp.microsecond:
            raise ReplayDataError(f"row {index} M1 timestamp must be on a minute boundary")
        bar_open = _positive(o_value, f"row {index} open")
        high = _positive(h_value, f"row {index} high")
        low = _positive(l_value, f"row {index} low")
        close = _positive(c_value, f"row {index} close")
        if high < max(bar_open, close) or low > min(bar_open, close) or low > high:
            raise ReplayDataError(f"row {index} has inconsistent OHLC")
        spread_value, _ = _value(row, "spread", "spread_points")
        spread = _optional_number(spread_value, f"row {index} spread")
        if spread is not None and spread < 0:
            raise ReplayDataError(f"row {index} spread cannot be negative")
        # These optional sides are accepted only as recorded.  No side is
        # reconstructed from OHLC or from the spread column.
        bid = _optional_number(bid_value, f"row {index} bid")
        ask = _optional_number(ask_value, f"row {index} ask")
        if (bid is None) != (ask is None):
            raise ReplayDataError(f"row {index} must provide both bid and ask or neither")
        if bid is not None and (bid <= 0 or ask is None or ask < bid):
            raise ReplayDataError(f"row {index} has invalid optional bid/ask")
        records.append(MarketRecord(
            timestamp, M1, index, bid=bid, ask=ask, bar_open=bar_open,
            high=high, low=low, close=close, spread=spread,
        ))

    if not records:
        raise ReplayDataError("at least one market row is required")
    return records


def load_records(
    path: str | Path, mode: str = "auto", *, naive_time_basis: str = "reject",
    file_pattern: str = "*.jsonl",
) -> list[MarketRecord]:
    """Load one local file or an explicitly-patterned directory of tick files.

    ``naive_time_basis`` is a caller-supplied timezone such as ``+02:00`` or
    ``Europe/Helsinki``; its default rejects broker wall-clock labels. Directory
    segments are ordered by their first timestamp and must not overlap. Empty
    files are ignored; non-empty malformed or overlapping files fail closed
    rather than being silently repaired.
    """
    source = Path(path).expanduser()
    if source.is_dir():
        paths = sorted(source.glob(file_pattern))
        if not paths:
            raise ReplayDataError(f"no files match {file_pattern!r} in {source}")
        segments: list[list[MarketRecord]] = []
        for child in paths:
            if not child.is_file() or child.stat().st_size == 0:
                continue
            segment = parse_records(
                _read_rows(child), mode=mode, naive_time_basis=naive_time_basis,
            )
            if segment:
                segments.append(segment)
        if not segments:
            raise ReplayDataError(f"matching files in {source} are empty")
        segments.sort(key=lambda segment: segment[0].timestamp)
        segment_mode = segments[0][0].mode
        if any(segment[0].mode != segment_mode for segment in segments):
            raise ReplayDataError("data directory mixes tick and M1 files")
        merged: list[MarketRecord] = []
        for segment in segments:
            if merged and segment[0].timestamp <= merged[-1].timestamp:
                raise ReplayDataError(
                    "tick directory contains overlapping or duplicate time ranges; "
                    "no rows were deduplicated"
                )
            offset = len(merged)
            merged.extend(
                MarketRecord(
                    record.timestamp, record.mode, offset + index,
                    bid=record.bid, ask=record.ask, bar_open=record.bar_open,
                    high=record.high, low=record.low, close=record.close,
                    spread=record.spread,
                )
                for index, record in enumerate(segment)
            )
        return merged
    return parse_records(
        _read_rows(source), mode=mode, naive_time_basis=naive_time_basis,
    )


@dataclass(frozen=True, slots=True)
class ReplayConfig:
    """Boundaries for the causal walk-forward experiment."""

    symbol: str = "XAUUSD"
    context_timeframes_minutes: tuple[int, ...] = (5, 15, 60, 180)
    context_lookback_minutes: int = 180
    warmup_minutes: int = 180
    decision_interval_seconds: int = 60
    entry_wait_seconds: int = 300
    default_horizon_seconds: int = 900
    max_horizon_seconds: int = 3 * 60 * 60
    max_cycles: int = 10_000
    default_volume: float = 1.0
    cash_multiplier: float | None = None
    max_risk_percent: float = 2.0

    def __post_init__(self) -> None:
        if not self.symbol or len(self.symbol) > 64:
            raise ValueError("symbol must be a non-empty short label")
        if not self.context_timeframes_minutes:
            raise ValueError("at least one context timeframe is required")
        if any(type(value) is not int or value <= 0 for value in self.context_timeframes_minutes):
            raise ValueError("context timeframes must be positive integers")
        if type(self.context_lookback_minutes) is not int or self.context_lookback_minutes <= 0:
            raise ValueError("context lookback must be positive")
        if type(self.warmup_minutes) is not int or self.warmup_minutes <= 0:
            raise ValueError("warmup must be positive")
        for name in ("decision_interval_seconds", "entry_wait_seconds", "default_horizon_seconds"):
            if type(getattr(self, name)) is not int or getattr(self, name) <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.max_horizon_seconds) is not int or self.max_horizon_seconds <= 0:
            raise ValueError("max horizon must be positive")
        if self.default_horizon_seconds > self.max_horizon_seconds:
            raise ValueError("default horizon cannot exceed max horizon")
        if type(self.max_cycles) is not int or not 1 <= self.max_cycles <= 100_000:
            raise ValueError("max_cycles must be between 1 and 100000")
        _positive(self.default_volume, "default_volume")
        if self.cash_multiplier is not None:
            _positive(self.cash_multiplier, "cash_multiplier")
        if isinstance(self.max_risk_percent, bool) or not math.isfinite(float(self.max_risk_percent)):
            raise ValueError("max_risk_percent must be finite")
        if not 0 < float(self.max_risk_percent) <= 100:
            raise ValueError("max_risk_percent must be between zero and 100")


@dataclass(frozen=True, slots=True)
class TradeDecision:
    """A model decision recorded before any post-cutoff observation is used."""

    action: Literal["buy", "sell", "wait"]
    stop_loss: float | None = None
    take_profit: float | None = None
    risk_percent: float | None = None
    horizon_seconds: int | None = None
    volume: float = 1.0
    multiplier: float | None = None
    skill_version: str = "unversioned"
    rationale: str = ""
    source: str = "current_model"

    def public(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "risk_percent": self.risk_percent,
            "horizon_seconds": self.horizon_seconds,
            "volume": self.volume,
            "multiplier": self.multiplier,
            "skill_version": self.skill_version,
            "rationale": self.rationale,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class DecisionContext:
    """Only-prefix input handed to a decision callback."""

    cycle_index: int
    symbol: str
    mode: Literal["tick", "m1"]
    as_of: datetime
    context_start: datetime
    latest_available: dict[str, Any] | None
    windows: Mapping[str, Mapping[str, Any]]
    observed_market_gaps: Mapping[str, Any]
    prior_cycles: tuple[Mapping[str, Any], ...]

    def public(self) -> dict[str, Any]:
        return {
            "cycle_index": self.cycle_index,
            "symbol": self.symbol,
            "mode": self.mode,
            "as_of": self.as_of.isoformat(),
            "context_start": self.context_start.isoformat(),
            "latest_available": self.latest_available,
            "windows": self.windows,
            # No-row intervals are exposed as observations from the prefix; no
            # missing candles are filled and no broker calendar is invented.
            "observed_market_gaps": self.observed_market_gaps,
            # These are outcomes already known before this decision.  They are
            # intentionally not market rows from after ``as_of``.
            "prior_cycles": list(self.prior_cycles),
            "causal_contract": {
                "market_rows_allowed": "timestamp_at_or_before_as_of_only",
                "future_rows_allowed": False,
                "entry_is_decided_after_this_callback": True,
                "open_position_is_paper_only": True,
            },
        }


DecisionFn = Callable[[DecisionContext], Mapping[str, Any] | TradeDecision]


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _floor_time(value: datetime, minutes: int) -> datetime:
    seconds = int(value.timestamp())
    bucket = minutes * 60
    return datetime.fromtimestamp(seconds - seconds % bucket, tz=UTC)


def _gap_kind(previous: MarketRecord, current: MarketRecord) -> str:
    previous_day = previous.timestamp.weekday()
    current_day = current.timestamp.weekday()
    if previous_day == 4 and current_day == 6:
        return "observed_weekend_closure_pattern"
    if previous.timestamp.date() == current.timestamp.date() and previous_day < 5:
        return "observed_same_day_session_break_pattern"
    return "observed_multi_day_or_unclassified_gap"


def _observed_gap_between(
    previous: MarketRecord, current: MarketRecord,
) -> dict[str, Any] | None:
    if previous.mode != M1 or current.mode != M1:
        return None
    seconds = (current.timestamp - previous.timestamp).total_seconds()
    if seconds <= 60:
        return None
    return {
        "from": _iso(previous.timestamp),
        "to": _iso(current.timestamp),
        "gap_seconds": seconds,
        "kind": _gap_kind(previous, current),
    }


def market_gap_audit(
    records: Sequence[MarketRecord], *,
    start: datetime | None = None, end: datetime | None = None,
) -> dict[str, Any]:
    """Describe observed M1 no-row intervals without filling or calendar guessing.

    A Friday-to-Sunday interval is labelled as an observed weekend pattern and
    a same-day interval as an observed session-break pattern.  These labels are
    evidence from the file, not a claim that every Alpari symbol follows the
    same schedule; broker session metadata can refine them later.
    """
    if not records or records[0].mode != M1:
        return {
            "mode": records[0].mode if records else None,
            "expected_step_seconds": 60,
            "observed_gap_count": 0,
            "weekend_pattern_count": 0,
            "same_day_break_pattern_count": 0,
            "unclassified_gap_count": 0,
            "max_gap_seconds": 0.0,
            "gaps": [],
        }
    gaps: list[dict[str, Any]] = []
    for previous, current in zip(records[:-1], records[1:], strict=True):
        if start is not None and current.timestamp < start:
            continue
        if end is not None and current.timestamp > end:
            break
        gap = _observed_gap_between(previous, current)
        if gap is not None:
            gaps.append(gap)
    counts = {
        "observed_weekend_closure_pattern": sum(
            gap["kind"] == "observed_weekend_closure_pattern" for gap in gaps
        ),
        "observed_same_day_session_break_pattern": sum(
            gap["kind"] == "observed_same_day_session_break_pattern" for gap in gaps
        ),
    }
    return {
        "mode": M1,
        "expected_step_seconds": 60,
        "observed_gap_count": len(gaps),
        "weekend_pattern_count": counts["observed_weekend_closure_pattern"],
        "same_day_break_pattern_count": counts["observed_same_day_session_break_pattern"],
        "unclassified_gap_count": len(gaps) - sum(counts.values()),
        "max_gap_seconds": max((gap["gap_seconds"] for gap in gaps), default=0.0),
        "gaps": gaps,
    }


def _bar_from_group(
    rows: Sequence[MarketRecord], start: datetime, period_minutes: int,
    *, complete: bool,
) -> dict[str, Any]:
    end = start + timedelta(minutes=period_minutes)
    if rows[0].mode == TICK:
        bids = [row.bid for row in rows if row.bid is not None]
        asks = [row.ask for row in rows if row.ask is not None]
        assert bids and asks  # parser guarantees this for tick records
        result: dict[str, Any] = {
            "start": _iso(start),
            "end": _iso(end),
            "open": bids[0],
            "high": max(bids),
            "low": min(bids),
            "close": bids[-1],
            "ask_open": asks[0],
            "ask_high": max(asks),
            "ask_low": min(asks),
            "ask_close": asks[-1],
            "source_rows": len(rows),
            "first_observed": _iso(rows[0].timestamp),
            "last_observed": _iso(rows[-1].timestamp),
            "observed_seconds": (rows[-1].timestamp - rows[0].timestamp).total_seconds(),
            "time_bucket_closed": True,
            "feed_completeness_verified": False,
            "complete": complete,
        }
        spreads = [ask - bid for bid, ask in zip(bids, asks, strict=True)]
        result["spread_open"] = spreads[0]
        result["spread_min"] = min(spreads)
        result["spread_max"] = max(spreads)
        return result

    opens = [row.bar_open for row in rows if row.bar_open is not None]
    highs = [row.high for row in rows if row.high is not None]
    lows = [row.low for row in rows if row.low is not None]
    closes = [row.close for row in rows if row.close is not None]
    assert opens and highs and lows and closes  # parser guarantees OHLC for M1
    result = {
        "start": _iso(start),
        "end": _iso(end),
        "open": opens[0],
        "high": max(highs),
        "low": min(lows),
        "close": closes[-1],
        "source_rows": len(rows),
        "time_bucket_closed": True,
        "feed_completeness_verified": complete,
        "complete": complete,
        "pricing_basis": "m1_ohlc_context",
    }
    optional_quotes = [(row.bid, row.ask) for row in rows if row.bid is not None and row.ask is not None]
    if optional_quotes:
        result["first_bid"] = optional_quotes[0][0]
        result["first_ask"] = optional_quotes[0][1]
    return result


def _resampled_context_bars(
    records: Sequence[MarketRecord], cutoff: datetime, period_minutes: int,
    lookback_minutes: int,
) -> tuple[list[dict[str, Any]], int]:
    start_limit = cutoff - timedelta(minutes=lookback_minutes)
    eligible = [
        row for row in records
        if row.timestamp >= start_limit
        and (row.timestamp <= cutoff if row.mode == TICK else row.end_timestamp <= cutoff)
    ]
    grouped: dict[datetime, list[MarketRecord]] = defaultdict(list)
    for row in eligible:
        start = _floor_time(row.timestamp, period_minutes)
        end = start + timedelta(minutes=period_minutes)
        if start >= start_limit and end <= cutoff:
            grouped[start].append(row)

    incomplete = 0
    output: list[dict[str, Any]] = []
    for start in sorted(grouped):
        group = grouped[start]
        complete = True
        if group[0].mode == M1:
            expected = [start + timedelta(minutes=offset) for offset in range(0, period_minutes, 1)]
            actual = [row.timestamp for row in group]
            complete = actual == expected
            if not complete:
                incomplete += 1
                # Do not turn a partial M1 bucket into a supposedly closed
                # context candle.  The raw rows remain in the source audit.
                continue
        output.append(_bar_from_group(group, start, period_minutes, complete=complete))
    return output, incomplete


def _window_payload(bars: list[dict[str, Any]], incomplete: int) -> dict[str, Any]:
    if not bars:
        return {
            "bars": [],
            "bar_count": 0,
            "incomplete_buckets_excluded": incomplete,
            "stats": None,
        }
    first = bars[0]
    last = bars[-1]
    net = float(last["close"]) - float(first["open"])
    high = max(float(bar["high"]) for bar in bars)
    low = min(float(bar["low"]) for bar in bars)
    if net > 0:
        direction = "up"
    elif net < 0:
        direction = "down"
    else:
        direction = "flat"
    return {
        "bars": bars,
        "bar_count": len(bars),
        "incomplete_buckets_excluded": incomplete,
        "stats": {
            "direction": direction,
            "net_change": net,
            "high": high,
            "low": low,
            "range": high - low,
            "first_bar_start": first["start"],
            "last_bar_end": last["end"],
        },
    }


def _latest_available(records: Sequence[MarketRecord], cutoff: datetime) -> dict[str, Any] | None:
    if records[0].mode == TICK:
        eligible = [row for row in records if row.timestamp <= cutoff]
    else:
        eligible = [row for row in records if row.end_timestamp <= cutoff]
    if not eligible:
        return None
    return eligible[-1].public()


def build_context(
    records: Sequence[MarketRecord], cutoff: datetime, *, cycle_index: int = 1,
    prior_cycles: Sequence[Mapping[str, Any]] = (), config: ReplayConfig | None = None,
) -> DecisionContext:
    """Build model input from a prefix ending at ``cutoff`` only."""
    if not records:
        raise ReplayDataError("cannot build context without records")
    cfg = config or ReplayConfig()
    if cutoff < records[0].timestamp:
        raise ReplayDataError("cutoff precedes the first local observation")
    if any(row.mode != records[0].mode for row in records):
        raise ReplayDataError("context records must have one data mode")
    windows: dict[str, Mapping[str, Any]] = {}
    for minutes in cfg.context_timeframes_minutes:
        bars, incomplete = _resampled_context_bars(
            records, cutoff, minutes, cfg.context_lookback_minutes,
        )
        windows[f"{minutes}m"] = _window_payload(bars, incomplete)
    return DecisionContext(
        cycle_index=cycle_index,
        symbol=cfg.symbol,
        mode=records[0].mode,
        as_of=cutoff,
        context_start=cutoff - timedelta(minutes=cfg.context_lookback_minutes),
        latest_available=_latest_available(records, cutoff),
        windows=windows,
        observed_market_gaps=market_gap_audit(
            records,
            start=cutoff - timedelta(minutes=cfg.context_lookback_minutes),
            end=cutoff,
        ),
        prior_cycles=tuple(dict(item) for item in prior_cycles),
    )


def _parse_text(value: Any, field_name: str, limit: int) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if len(text) > limit:
        raise DecisionError(f"{field_name} exceeds {limit} characters")
    return text


def parse_decision(
    raw: Mapping[str, Any] | TradeDecision, *, config: ReplayConfig,
) -> TradeDecision:
    """Validate a model answer; entry price is intentionally not a field."""
    if isinstance(raw, TradeDecision):
        decision = raw
    else:
        if not isinstance(raw, Mapping):
            raise DecisionError("decision must be an object")
        if "entry" in raw or "entry_price" in raw:
            raise DecisionError("entry price is observed after the decision; do not supply one")
        action = str(raw.get("action", "")).strip().lower()
        if action not in {"buy", "sell", "wait"}:
            raise DecisionError("action must be buy, sell, or wait")
        stop = _optional_number(raw.get("stop_loss"), "stop_loss")
        target = _optional_number(raw.get("take_profit"), "take_profit")
        risk = _optional_number(raw.get("risk_percent"), "risk_percent")
        if risk is not None and not 0 < risk <= config.max_risk_percent:
            raise DecisionError("risk_percent exceeds the paper research cap")
        horizon_raw = raw.get("horizon_seconds", config.default_horizon_seconds)
        if isinstance(horizon_raw, bool):
            raise DecisionError("horizon_seconds must be an integer")
        try:
            horizon = int(horizon_raw)
        except (TypeError, ValueError) as exc:
            raise DecisionError("horizon_seconds must be an integer") from exc
        if horizon <= 0 or horizon > config.max_horizon_seconds:
            raise DecisionError("horizon_seconds is outside the configured research bound")
        volume = _positive(raw.get("volume", config.default_volume), "volume")
        multiplier = _optional_number(raw.get("multiplier"), "multiplier")
        if multiplier is None:
            multiplier = config.cash_multiplier
        if multiplier is not None and multiplier <= 0:
            raise DecisionError("multiplier must be greater than zero")
        decision = TradeDecision(
            action=action, stop_loss=stop, take_profit=target, risk_percent=risk,
            horizon_seconds=horizon, volume=volume, multiplier=multiplier,
            skill_version=_parse_text(raw.get("skill_version", "unversioned"), "skill_version", 64)
            or "unversioned",
            rationale=_parse_text(raw.get("rationale", ""), "rationale", 1000),
            source=_parse_text(raw.get("source", "current_model"), "source", 64)
            or "current_model",
        )

    if decision.action not in {"buy", "sell", "wait"}:
        raise DecisionError("action must be buy, sell, or wait")
    if decision.source.lower() in {"opencode", "open_code", "opencode-session"}:
        raise DecisionError("OpenCode is outside the offline causal replay scope")
    if len(decision.skill_version) > 64 or len(decision.rationale) > 1000:
        raise DecisionError("decision text exceeds the configured length limit")
    if decision.risk_percent is not None and not (
        math.isfinite(float(decision.risk_percent))
        and 0 < float(decision.risk_percent) <= config.max_risk_percent
    ):
        raise DecisionError("risk_percent exceeds the paper research cap")
    if decision.action == "wait":
        return decision
    if decision.stop_loss is None or decision.take_profit is None:
        raise DecisionError("buy/sell decisions require stop_loss and take_profit")
    if not math.isfinite(float(decision.stop_loss)) or not math.isfinite(float(decision.take_profit)):
        raise DecisionError("stop_loss and take_profit must be finite")
    if decision.horizon_seconds is None or isinstance(decision.horizon_seconds, bool):
        raise DecisionError("a trade decision requires a finite horizon")
    if type(decision.horizon_seconds) is not int or not (
        0 < decision.horizon_seconds <= config.max_horizon_seconds
    ):
        raise DecisionError("horizon_seconds is outside the configured research bound")
    if not math.isfinite(float(decision.volume)) or decision.volume <= 0:
        raise DecisionError("volume must be greater than zero")
    if decision.multiplier is not None and (
        not math.isfinite(float(decision.multiplier)) or decision.multiplier <= 0
    ):
        raise DecisionError("multiplier must be greater than zero")
    return decision


def _entry_observation(row: MarketRecord, action: str) -> tuple[float, str]:
    if row.mode == TICK:
        assert row.bid is not None and row.ask is not None
        return (row.ask if action == "buy" else row.bid), "next_observed_tick_ask_bid"
    if row.bid is not None and row.ask is not None:
        return (row.ask if action == "buy" else row.bid), "next_m1_observed_bid_ask"
    assert row.bar_open is not None
    return row.bar_open, "next_m1_bar_open_no_bid_ask"


def _protective_side_is_valid(action: str, entry: float, stop: float, target: float) -> bool:
    return stop < entry < target if action == "buy" else target < entry < stop


def _pnl(entry: float, exit_price: float, decision: TradeDecision) -> tuple[float, float | None]:
    sign = 1.0 if decision.action == "buy" else -1.0
    price_units = (exit_price - entry) * sign * decision.volume
    multiplier = decision.multiplier
    cash = price_units * multiplier if multiplier is not None else None
    return price_units, cash


def _result_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: result.get(key)
        for key in (
            "cycle_index", "decision_cutoff", "status", "outcome", "action",
            "skill_version", "entry_timestamp", "exit_timestamp", "price_pnl", "cash_pnl",
        )
    }


def _simulate_tick(
    records: Sequence[MarketRecord], entry_index: int, decision: TradeDecision,
    entry: float, horizon_end: datetime,
) -> dict[str, Any]:
    assert decision.stop_loss is not None and decision.take_profit is not None
    observed = 0
    for row in records[entry_index + 1:]:
        observed += 1
        assert row.bid is not None and row.ask is not None
        mark = row.bid if decision.action == "buy" else row.ask
        # If the first quote at/after the horizon is late, its exact path before
        # the quote is unknown.  Time exit wins over a guessed protective order.
        if row.timestamp >= horizon_end:
            price_pnl, cash_pnl = _pnl(entry, mark, decision)
            return {
                "status": "closed", "outcome": "time_exit_observed_quote",
                "exit_timestamp": _iso(row.timestamp), "exit_price": mark,
                "exit_reason": "horizon_at_or_before_next_observed_quote",
                "exit_basis": "observed_bid_ask", "future_rows_observed": observed,
                "price_pnl": price_pnl, "cash_pnl": cash_pnl,
            }
        hit_stop = mark <= decision.stop_loss if decision.action == "buy" else mark >= decision.stop_loss
        hit_target = mark >= decision.take_profit if decision.action == "buy" else mark <= decision.take_profit
        if hit_stop or hit_target:
            reason = "stop_loss" if hit_stop else "take_profit"
            price_pnl, cash_pnl = _pnl(entry, mark, decision)
            return {
                "status": "closed", "outcome": "loss" if reason == "stop_loss" else "win",
                "exit_timestamp": _iso(row.timestamp), "exit_price": mark,
                "exit_reason": reason, "exit_basis": "observed_bid_ask",
                "future_rows_observed": observed, "price_pnl": price_pnl, "cash_pnl": cash_pnl,
            }
    return {
        "status": "unresolved", "outcome": "censored_no_later_quote",
        "future_rows_observed": observed, "price_pnl": None, "cash_pnl": None,
    }


def _simulate_m1(
    records: Sequence[MarketRecord], entry_index: int, decision: TradeDecision,
    entry: float, horizon_end: datetime,
) -> dict[str, Any]:
    assert decision.stop_loss is not None and decision.take_profit is not None
    observed = 0
    previous = records[entry_index]

    def attach_gap(result: dict[str, Any], gap: dict[str, Any] | None) -> dict[str, Any]:
        if gap is not None:
            result["market_gap_before_observation"] = gap
        return result

    for row in records[entry_index + 1:]:
        observed += 1
        assert row.bar_open is not None and row.high is not None
        assert row.low is not None and row.close is not None
        gap = _observed_gap_between(previous, row)
        # A complete M1 candle that straddles the exact horizon does not tell us
        # whether a level was reached before or after that horizon.  Do not use
        # the candle's future half to manufacture an exit ordering.
        if row.timestamp < horizon_end <= row.end_timestamp:
            return attach_gap({
                "status": "unresolved", "outcome": "horizon_inside_unobservable_m1_bar",
                "exit_timestamp": _iso(row.end_timestamp), "future_rows_observed": observed,
                "price_pnl": None, "cash_pnl": None,
                "exit_basis": "m1_ohlc_cannot_locate_horizon_intrabar",
            }, gap)
        if row.timestamp >= horizon_end:
            if gap is not None:
                # There was no observable price at the horizon.  A close from
                # the reopening bar would be a made-up time fill, so censor it.
                return attach_gap({
                    "status": "unresolved", "outcome": "horizon_after_observed_market_gap",
                    "future_rows_observed": observed, "price_pnl": None, "cash_pnl": None,
                    "exit_basis": "m1_no_observation_across_market_gap",
                }, gap)
            price_pnl, cash_pnl = _pnl(entry, row.close, decision)
            return {
                "status": "closed", "outcome": "time_exit_m1_close",
                "exit_timestamp": _iso(row.end_timestamp), "exit_price": row.close,
                "exit_reason": "horizon_reached_after_completed_m1_bar",
                "exit_basis": "m1_close_after_horizon", "future_rows_observed": observed,
                "price_pnl": price_pnl, "cash_pnl": cash_pnl,
                "price_quality": "bar_bound_not_intrabar_quote",
            }
        gap_stop = gap is not None and (
            row.bar_open <= decision.stop_loss if decision.action == "buy"
            else row.bar_open >= decision.stop_loss
        )
        gap_target = gap is not None and (
            row.bar_open >= decision.take_profit if decision.action == "buy"
            else row.bar_open <= decision.take_profit
        )
        if gap_stop or gap_target:
            return attach_gap({
                "status": "unresolved", "outcome": "gap_through_protective_level",
                "exit_timestamp": _iso(row.timestamp), "future_rows_observed": observed,
                "price_pnl": None, "cash_pnl": None,
                "exit_basis": "m1_gap_open_crossed_level_without_fill_quote",
            }, gap)
        hit_stop = row.low <= decision.stop_loss if decision.action == "buy" else row.high >= decision.stop_loss
        hit_target = row.high >= decision.take_profit if decision.action == "buy" else row.low <= decision.take_profit
        if hit_stop and hit_target:
            return attach_gap({
                "status": "unresolved", "outcome": "ambiguous_intrabar_path",
                "exit_timestamp": _iso(row.end_timestamp), "future_rows_observed": observed,
                "price_pnl": None, "cash_pnl": None,
                "exit_basis": "m1_ohlc_cannot_order_both_levels",
            }, gap)
        if hit_stop or hit_target:
            reason = "stop_loss" if hit_stop else "take_profit"
            level = decision.stop_loss if hit_stop else decision.take_profit
            price_pnl, cash_pnl = _pnl(entry, level, decision)
            return attach_gap({
                "status": "closed", "outcome": "loss" if reason == "stop_loss" else "win",
                "exit_timestamp": _iso(row.end_timestamp), "exit_price": level,
                "exit_reason": reason, "exit_basis": "decision_level_confirmed_by_m1_ohlc",
                "future_rows_observed": observed, "price_pnl": price_pnl, "cash_pnl": cash_pnl,
                "price_quality": "bar_bound_not_intrabar_quote",
            }, gap)
        previous = row
    return {
        "status": "unresolved", "outcome": "censored_no_later_m1_bar",
        "future_rows_observed": observed, "price_pnl": None, "cash_pnl": None,
    }


def _entry_and_outcome(
    records: Sequence[MarketRecord], cutoff: datetime, decision: TradeDecision,
    config: ReplayConfig,
) -> dict[str, Any]:
    if decision.action == "wait":
        return {"status": "wait", "outcome": "not_traded", "future_rows_observed": 0}
    future_start = 0
    while future_start < len(records):
        row = records[future_start]
        eligible = row.timestamp > cutoff if row.mode == TICK else row.timestamp >= cutoff
        if eligible:
            break
        future_start += 1
    deadline = cutoff + timedelta(seconds=config.entry_wait_seconds)
    entry_index = None
    for index in range(future_start, len(records)):
        if records[index].timestamp > deadline:
            break
        entry_index = index
        break
    if entry_index is None:
        result: dict[str, Any] = {
            "status": "unresolved", "outcome": "entry_not_observed_within_wait_window",
            "future_rows_observed": 0,
        }
        if records[0].mode == M1 and future_start < len(records) and future_start > 0:
            gap = _observed_gap_between(records[future_start - 1], records[future_start])
            if gap is not None:
                result["market_gap_before_entry"] = gap
        return result

    row = records[entry_index]
    entry, entry_basis = _entry_observation(row, decision.action)
    assert decision.stop_loss is not None and decision.take_profit is not None
    if not _protective_side_is_valid(decision.action, entry, decision.stop_loss, decision.take_profit):
        return {
            "status": "rejected", "outcome": "levels_invalid_at_observed_entry",
            "entry_timestamp": _iso(row.timestamp), "entry_price": entry,
            "entry_basis": entry_basis, "future_rows_observed": 1,
            "reason": "decision levels were not on the protective side of the actual next entry",
        }
    horizon = decision.horizon_seconds or config.default_horizon_seconds
    horizon_end = row.timestamp + timedelta(seconds=horizon)
    result = (
        _simulate_tick(records, entry_index, decision, entry, horizon_end)
        if row.mode == TICK else _simulate_m1(records, entry_index, decision, entry, horizon_end)
    )
    result.update({
        "entry_timestamp": _iso(row.timestamp), "entry_price": entry,
        "entry_basis": entry_basis,
    })
    if row.mode == M1 and entry_index > 0:
        gap = _observed_gap_between(records[entry_index - 1], row)
        if gap is not None:
            result["market_gap_before_entry"] = gap
    return result


def _candidate_cutoffs(records: Sequence[MarketRecord], config: ReplayConfig) -> list[datetime]:
    first = records[0].timestamp + timedelta(minutes=config.warmup_minutes)
    output: list[datetime] = []
    next_allowed = first
    for row in records:
        cutoff = row.timestamp if row.mode == TICK else row.end_timestamp
        if cutoff < next_allowed:
            continue
        output.append(cutoff)
        next_allowed = cutoff + timedelta(seconds=config.decision_interval_seconds)
    return output


def _advance_after(cutoffs: Sequence[datetime], index: int, timestamp: datetime) -> int:
    while index < len(cutoffs) and cutoffs[index] <= timestamp:
        index += 1
    return index


def _summary(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    closed = [result for result in results if result.get("status") == "closed"]
    realized = [result for result in closed if result.get("price_pnl") is not None]
    wins = [result for result in realized if float(result["price_pnl"]) > 0]
    losses = [result for result in realized if float(result["price_pnl"]) < 0]
    cash_values = [result["cash_pnl"] for result in realized if result.get("cash_pnl") is not None]
    by_skill: dict[str, dict[str, Any]] = {}
    for result in results:
        skill = str(result.get("skill_version") or "unversioned")
        bucket = by_skill.setdefault(skill, {"cycles": 0, "closed": 0, "wins": 0, "losses": 0, "price_pnl": 0.0})
        bucket["cycles"] += 1
        if result.get("status") == "closed":
            bucket["closed"] += 1
        if result.get("outcome") == "win":
            bucket["wins"] += 1
        if result.get("outcome") == "loss":
            bucket["losses"] += 1
        if result.get("price_pnl") is not None:
            bucket["price_pnl"] += float(result["price_pnl"])
    return {
        "cycles": len(results),
        "decisions_wait": sum(result.get("status") == "wait" for result in results),
        "decisions_rejected": sum(result.get("status") == "rejected" for result in results),
        "trades_closed": len(closed),
        "trades_unresolved_or_censored": sum(result.get("status") == "unresolved" for result in results),
        "wins": len(wins),
        "losses": len(losses),
        "flat_or_non_directional": len(realized) - len(wins) - len(losses),
        "win_rate_on_realized": len(wins) / len(realized) if realized else None,
        "price_pnl_units": sum(float(result["price_pnl"]) for result in realized),
        "cash_pnl_available": sum(float(value) for value in cash_values) if cash_values else None,
        "cash_pnl_observations": len(cash_values),
        "by_skill_version": by_skill,
        "profitability_proven": False,
        "statistical_validation_performed": False,
    }


def _fingerprint(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def context_fingerprint(context: DecisionContext) -> str:
    """Stable hash for binding an externally recorded decision to its prefix."""
    return _fingerprint(context.public())


def records_fingerprint(records: Sequence[MarketRecord]) -> str:
    """Fingerprint the exact ordered local input, including all quote fields."""
    payload = {"rows": [record.public() for record in records]}
    return _fingerprint(payload)


@dataclass(slots=True)
class CausalPaperSession:
    """A turn-by-turn paper session controlled by the current model.

    ``next_context`` is the only method that exposes market context.  The
    caller then invokes ``record_decision`` with the model's answer.  This is
    useful when the decision-maker is the current conversational model rather
    than an offline batch file: no future context needs to be pre-generated.
    """

    records: Sequence[MarketRecord]
    config: ReplayConfig = field(default_factory=ReplayConfig)
    cursor: int = 0
    results: list[dict[str, Any]] = field(default_factory=list)
    prior_cycles: list[dict[str, Any]] = field(default_factory=list)
    pending: dict[str, Any] | None = None
    finished: bool = False
    _cutoffs: list[datetime] = field(init=False, repr=False)
    input_sha256: str = field(init=False)

    def __post_init__(self) -> None:
        if not self.records:
            raise ReplayDataError("at least one record is required")
        mode = self.records[0].mode
        if mode not in MODES or any(row.mode != mode for row in self.records):
            raise ReplayDataError("records must use one mode")
        self._cutoffs = _candidate_cutoffs(self.records, self.config)
        self.input_sha256 = records_fingerprint(self.records)

    def _context_for_pending(self) -> DecisionContext:
        if not self.pending:
            raise DecisionError("there is no pending context; call next_context first")
        cutoff = datetime.fromisoformat(str(self.pending["decision_cutoff"]))
        context = build_context(
            self.records, cutoff, cycle_index=int(self.pending["cycle_index"]),
            prior_cycles=self.prior_cycles, config=self.config,
        )
        if context_fingerprint(context) != self.pending["context_sha256"]:
            raise ReplayDataError("pending context no longer matches the local input")
        return context

    def next_context(self) -> DecisionContext | None:
        """Return one new prefix context, or ``None`` when the session is done."""
        if self.pending:
            raise DecisionError("record the pending decision before requesting another context")
        if self.finished or self.cursor >= len(self._cutoffs) or len(self.results) >= self.config.max_cycles:
            self.finished = True
            return None
        cutoff = self._cutoffs[self.cursor]
        context = build_context(
            self.records, cutoff, cycle_index=len(self.results) + 1,
            prior_cycles=self.prior_cycles, config=self.config,
        )
        self.pending = {
            "cursor": self.cursor,
            "cycle_index": len(self.results) + 1,
            "decision_cutoff": _iso(cutoff),
            "context_sha256": context_fingerprint(context),
        }
        return context

    def record_decision(self, raw: Mapping[str, Any] | TradeDecision) -> dict[str, Any]:
        """Record one model answer, consume its allowed future, and return outcome."""
        context = self._context_for_pending()
        cutoff = context.as_of
        input_hash = self.pending["context_sha256"] if self.pending else context_fingerprint(context)
        try:
            decision = parse_decision(raw, config=self.config)
        except (DecisionError, ValueError, TypeError) as exc:
            result = {
                "cycle_index": context.cycle_index,
                "decision_cutoff": _iso(cutoff),
                "status": "rejected", "outcome": "invalid_model_decision",
                "action": None, "skill_version": "unversioned", "decision": None,
                "decision_context_sha256": input_hash,
                "decision_context_last_timestamp": context.latest_available.get("timestamp")
                if context.latest_available else None,
                "reason": str(exc), "future_rows_observed": 0,
            }
            self._finish_cycle(result, cutoff)
            return result

        result: dict[str, Any] = {
            "cycle_index": context.cycle_index,
            "decision_cutoff": _iso(cutoff),
            "status": "wait" if decision.action == "wait" else "pending",
            "outcome": "not_traded" if decision.action == "wait" else "decision_recorded",
            "action": decision.action,
            "skill_version": decision.skill_version,
            "decision": decision.public(),
            "decision_context_sha256": input_hash,
            "decision_context_last_timestamp": context.latest_available.get("timestamp")
            if context.latest_available else None,
            "decision_input_contract": "prefix_at_or_before_cutoff_only",
        }
        if decision.action == "wait":
            result["future_rows_observed"] = 0
            self._finish_cycle(result, cutoff)
            return result

        result.update(_entry_and_outcome(self.records, cutoff, decision, self.config))
        self._finish_cycle(result, cutoff)
        return result

    def _finish_cycle(self, result: dict[str, Any], cutoff: datetime) -> None:
        self.results.append(result)
        self.prior_cycles.append(_result_summary(result))
        latest_time = cutoff
        for key in ("exit_timestamp", "entry_timestamp"):
            value = result.get(key)
            if value:
                latest_time = max(latest_time, datetime.fromisoformat(value))
        pending_cursor = int(self.pending["cursor"]) if self.pending else self.cursor
        self.cursor = _advance_after(self._cutoffs, pending_cursor + 1, latest_time)
        self.pending = None
        if result.get("status") == "unresolved" and result.get("entry_timestamp"):
            self.finished = True
        if self.cursor >= len(self._cutoffs) or len(self.results) >= self.config.max_cycles:
            self.finished = True

    def state(self) -> dict[str, Any]:
        """Return a JSON-safe state file payload; market rows are not copied."""
        return {
            "schema": "causal-paper-session/v1",
            "input_sha256": self.input_sha256,
            "symbol": self.config.symbol,
            "mode": self.records[0].mode,
            "cursor": self.cursor,
            "results": self.results,
            "prior_cycles": self.prior_cycles,
            "pending": self.pending,
            "finished": self.finished,
            "config": {
                "context_timeframes_minutes": list(self.config.context_timeframes_minutes),
                "context_lookback_minutes": self.config.context_lookback_minutes,
                "warmup_minutes": self.config.warmup_minutes,
                "decision_interval_seconds": self.config.decision_interval_seconds,
                "entry_wait_seconds": self.config.entry_wait_seconds,
                "default_horizon_seconds": self.config.default_horizon_seconds,
                "max_horizon_seconds": self.config.max_horizon_seconds,
                "max_cycles": self.config.max_cycles,
                "default_volume": self.config.default_volume,
                "cash_multiplier": self.config.cash_multiplier,
                "max_risk_percent": self.config.max_risk_percent,
            },
        }

    @classmethod
    def from_state(
        cls, records: Sequence[MarketRecord], state: Mapping[str, Any],
    ) -> CausalPaperSession:
        if state.get("schema") != "causal-paper-session/v1":
            raise ReplayDataError("unsupported paper session state schema")
        config_data = dict(state.get("config") or {})
        config_data["symbol"] = str(state.get("symbol") or "XAUUSD")
        if "context_timeframes_minutes" in config_data:
            config_data["context_timeframes_minutes"] = tuple(config_data["context_timeframes_minutes"])
        session = cls(records, ReplayConfig(**config_data))
        if state.get("input_sha256") != session.input_sha256:
            raise ReplayDataError("local input changed since the paper session was created")
        if state.get("mode") != records[0].mode:
            raise ReplayDataError("paper session mode does not match local input")
        session.cursor = int(state.get("cursor", 0))
        session.results = [dict(item) for item in state.get("results", [])]
        session.prior_cycles = [dict(item) for item in state.get("prior_cycles", [])]
        session.pending = dict(state["pending"]) if state.get("pending") else None
        session.finished = bool(state.get("finished", False))
        if session.cursor < 0 or session.cursor > len(session._cutoffs):
            raise ReplayDataError("invalid paper session cursor")
        return session


def run_causal_replay(
    records: Sequence[MarketRecord], decision_fn: DecisionFn, *, config: ReplayConfig | None = None,
) -> dict[str, Any]:
    """Walk local records chronologically with a no-lookahead decision boundary.

    ``decision_fn`` receives a context whose market rows end at ``as_of``.  The
    replay finds the next observed entry only after that callback returns and
    reads later records only to close that paper position.  The next decision
    cannot occur until the preceding paper position has closed or been censored.
    """
    cfg = config or ReplayConfig()
    if not records:
        raise ReplayDataError("at least one record is required")
    mode = records[0].mode
    if mode not in MODES or any(row.mode != mode for row in records):
        raise ReplayDataError("records must use one mode")
    cutoffs = _candidate_cutoffs(records, cfg)
    results: list[dict[str, Any]] = []
    prior_cycles: list[dict[str, Any]] = []
    cursor = 0
    while cursor < len(cutoffs) and len(results) < cfg.max_cycles:
        cutoff = cutoffs[cursor]
        context = build_context(
            records, cutoff, cycle_index=len(results) + 1,
            prior_cycles=prior_cycles, config=cfg,
        )
        input_hash = context_fingerprint(context)
        try:
            raw = decision_fn(context)
            decision = parse_decision(raw, config=cfg)
        except (DecisionError, ValueError, TypeError) as exc:
            result = {
                "cycle_index": len(results) + 1,
                "decision_cutoff": _iso(cutoff),
                "status": "rejected", "outcome": "invalid_model_decision",
                "action": None, "skill_version": "unversioned",
                "decision": None, "decision_context_sha256": input_hash,
                "decision_context_last_timestamp": context.latest_available.get("timestamp")
                if context.latest_available else None,
                "reason": str(exc), "future_rows_observed": 0,
            }
            results.append(result)
            prior_cycles.append(_result_summary(result))
            cursor += 1
            continue

        result = {
            "cycle_index": len(results) + 1,
            "decision_cutoff": _iso(cutoff),
            "status": "wait" if decision.action == "wait" else "pending",
            "outcome": "not_traded" if decision.action == "wait" else "decision_recorded",
            "action": decision.action,
            "skill_version": decision.skill_version,
            "decision": decision.public(),
            "decision_context_sha256": input_hash,
            "decision_context_last_timestamp": context.latest_available.get("timestamp")
            if context.latest_available else None,
            "decision_input_contract": "prefix_at_or_before_cutoff_only",
        }
        if decision.action == "wait":
            result["future_rows_observed"] = 0
            results.append(result)
            prior_cycles.append(_result_summary(result))
            cursor += 1
            continue

        simulated = _entry_and_outcome(records, cutoff, decision, cfg)
        result.update(simulated)
        results.append(result)
        prior_cycles.append(_result_summary(result))
        latest_time = cutoff
        for key in ("exit_timestamp", "entry_timestamp"):
            value = result.get(key)
            if value:
                latest_time = max(latest_time, datetime.fromisoformat(value))
        cursor = _advance_after(cutoffs, cursor + 1, latest_time)
        # An unresolved position cannot be replaced by another paper position.
        # Stop at the first censoring/ambiguity boundary and report it honestly.
        if result.get("status") == "unresolved" and result.get("entry_timestamp"):
            break

    source_start = records[0].timestamp
    source_end = records[-1].end_timestamp
    gaps = [
        (records[index].timestamp - records[index - 1].timestamp).total_seconds()
        for index in range(1, len(records))
    ]
    report = {
        "schema": "causal-local-paper-replay/v1",
        "symbol": cfg.symbol,
        "source": {
            "mode": mode,
            "rows": len(records),
            "input_sha256": records_fingerprint(records),
            "first_timestamp": _iso(source_start),
            "last_timestamp": _iso(source_end),
            "max_input_gap_seconds": max(gaps) if gaps else 0.0,
            "strictly_ordered": True,
            "sorted_or_deduplicated": False,
            "synthetic_rows_generated_by_replay": False,
            "input_provenance_verified": False,
            "spread_guessed": False,
            "bid_ask_guessed": False,
            "timestamp_guessed": False,
            "market_gap_audit": market_gap_audit(records),
        },
        "protocol": {
            "context_timeframes_minutes": list(cfg.context_timeframes_minutes),
            "context_lookback_minutes": cfg.context_lookback_minutes,
            "warmup_minutes": cfg.warmup_minutes,
            "decision_interval_seconds": cfg.decision_interval_seconds,
            "entry_rule": "first observed record strictly after cutoff for ticks; first M1 bar starting at/after cutoff",
            "position_rule": "one paper position; next decision only after its outcome or censoring",
            "future_hidden_during_decision": True,
            "future_read_after_decision_only": True,
            "m1_session_rule": "only observed bars are tradable; observed no-row intervals are never filled",
            "live_orders": False,
            "execution_authorized": False,
        },
        "cycles": results,
        "summary": _summary(results),
        "limitations": [
            "This is a local paper experiment, not a live execution or profitability proof.",
            "Tick outcomes use the next observed bid/ask and can miss events between quotes.",
            "M1 outcomes are bar-bound; both levels touched in one candle are unresolved.",
            "Observed daily/weekend no-row intervals are surfaced; no missing M1 bars are filled.",
            "An M1 gap-through level or horizon across a no-row interval is unresolved rather than filled at a guessed price.",
            "No commission, swap, slippage, margin, or historical contract conversion is invented.",
            "Cash PnL is reported only when a multiplier is explicitly supplied by the decision or config.",
            "A decision callback must not retain or inspect the full dataset outside its context argument.",
        ],
        "profitability_proven": False,
        "execution_authorized": False,
    }
    return report


def write_report(path: str | Path, report: Mapping[str, Any]) -> Path:
    """Write a JSON report atomically; callers should place it under ignored logs/."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(target)
    return target


__all__ = [
    "DecisionContext", "DecisionError", "MarketRecord", "ReplayConfig", "ReplayDataError",
    "CausalPaperSession", "TradeDecision", "build_context", "context_fingerprint",
    "load_records", "market_gap_audit", "parse_decision", "parse_records", "records_fingerprint",
    "run_causal_replay", "write_report",
]
