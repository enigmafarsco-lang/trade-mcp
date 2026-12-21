"""Read-only Alpari tick replay for one-candle body-entry experiments.

Ticks are required for a causal intrabar entry/stop replay. OHLC-only files are
intentionally rejected for backtesting because they do not reveal intrabar order.
"""
from __future__ import annotations

import csv
import gzip
import os
import hashlib
import io
import itertools
import json
import math
import re
from bisect import bisect_right
import time
import zlib
from array import array
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

TIMEFRAMES = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800}
MAX_LOCAL_TICKS = 2_000_000


class TickLimitExceededError(ValueError):
    """Raised when combined files exceed max_ticks (never silently drop later days)."""


_RECORDER_NAME_RE = re.compile(r"^s1_ticks_(.+?)_(\d{8})(?:[T_].*)?$", re.IGNORECASE)


_TICK_FILE_PATTERNS = ("*.jsonl", "*.jsonl.gz", "*.ndjson", "*.ndjson.gz", "*.csv", "*.csv.gz", "*.tsv", "*.tsv.gz")


def _symbol_dir(name: str) -> bool:
    low = name.lower()
    return "xau" in low or "gold" in low


def discovery_search_paths(home: Path | None = None, extra_dirs: Iterable[Path] | None = None) -> list[Path]:
    """Every root scanned for local tick files (also shown in /api/status for diagnosis)."""
    home = (home or Path.home()).expanduser()
    roots: list[Path] = []
    if extra_dirs:
        roots.extend(Path(d).expanduser() for d in extra_dirs)
    roots.extend([
        home / "trade-mcp-live" / "logs",
        home / "trade-mcp" / "logs",
        home / "trade-mcp-live" / "data_ticks",
        home / "trade-mcp" / "data_ticks",
        Path("/media/joshua/SATA500/Trade/trade-mcp/logs"),
        Path("/media/joshua/Linux/Trade/trade-mcp/data_ticks/XAUUSD_i"),
    ])
    env = os.environ.get("TRADE_MCP_TICK_DIR") or os.environ.get("TICK_DATA_DIR")
    if env:
        for part in env.split(os.pathsep):
            if part.strip():
                roots.append(Path(part.strip()).expanduser())
    bases = list(dict.fromkeys((home, Path.cwd(), Path(__file__).resolve().parents[1])))
    for base in bases:
        roots.append(base)
        roots.append(base / "data_ticks")
    for base in dict.fromkeys((home, Path.cwd())):
        for pattern in ("arena-*/data_ticks", "trade-mcp*/data_ticks", "*/data_ticks", "*/*/data_ticks", "*/trade-mcp*/data_ticks"):
            for found in sorted(base.glob(pattern)):
                if found.is_dir():
                    roots.append(found)
    for users in (Path("C:/Users"), Path("/mnt/c/Users")):
        try:
            if users.is_dir():
                for pattern in ("*/trade-mcp/data_ticks", "*/trade-mcp-live/data_ticks", "*/trade-mcp/logs", "*/trade-mcp-live/logs"):
                    for found in sorted(users.glob(pattern)):
                        if found.is_dir():
                            roots.append(found)
        except OSError:
            pass
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root)
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return unique


def _recorder_symbol_from_name(filename: str) -> str | None:
    stem = filename.lower()
    if stem.endswith(".gz"):
        stem = stem[:-3]
    for ext in (".jsonl", ".ndjson", ".csv", ".tsv"):
        if stem.endswith(ext):
            stem = stem[:-len(ext)]
            break
    m = _RECORDER_NAME_RE.match(stem)
    return m.group(1).strip() if m else None


def _scan_tick_root(root: Path, found: set[Path], symbol: str | None = None) -> None:
    if not root.is_dir():
        return
    symbol_l = symbol.strip().lower() if symbol and symbol.strip().lower() != "all" else ""
    symbol_base = symbol_l.split("_")[0] if symbol_l else ""
    targets = [root]
    try:
        for p in sorted(root.iterdir()):
            if not p.is_dir():
                continue
            if (p.name.lower() in (symbol_l, symbol_base)) if symbol_l else _symbol_dir(p.name):
                targets.append(p)
    except OSError:
        pass
    for target in targets:
        target_name_is_symbol = bool(symbol_l) and target.name.lower() == symbol_l
        symbol_scope = target_name_is_symbol if symbol_l else _symbol_dir(target.name)
        for pattern in _TICK_FILE_PATTERNS:
            try:
                matches = target.glob(pattern)
            except OSError:
                continue
            for path in matches:
                try:
                    if not path.is_file():
                        continue
                    low = path.name.lower()
                    if symbol_l:
                        rec_sym = _recorder_symbol_from_name(low)
                        if rec_sym is not None:
                            # Recorder logs s1_ticks_<SYM>_... are per-symbol: match symbol exactly
                            # so GER40 / NAS100 / XAGUSD / US500 logs are NEVER mixed into XAUUSD_i.
                            if rec_sym.lower() != symbol_l:
                                continue
                        elif not (
                            symbol_scope or symbol_base in low
                            or (symbol_base.startswith("xau") and ("xau" in low or "gold" in low))
                        ):
                            continue
                    elif not symbol_scope:
                        if not ("xau" in low or "gold" in low or "tick" in low):
                            continue
                    found.add(path.resolve())
                except OSError:
                    continue


def discover_local_tick_files(
    home: Path | None = None,
    extra_dirs: Iterable[Path] | None = None,
    *,
    only_extra_dirs: bool = False,
    symbol: str | None = "XAUUSD_i",
) -> list[Path]:
    """Find local tick files (jsonl/ndjson/csv/tsv, optionally gzipped) for one symbol.

    Default symbol is XAUUSD_i (pass symbol=None or "all" to disable symbol filtering).
    By default every documented auto-discovery location is scanned. Pass extra_dirs
    to add folders, or only_extra_dirs=True (--tick-dir on the studio CLI) to scan
    ONLY those folders (and the symbol's subfolder inside them).
    """
    extra_list = [Path(d).expanduser() for d in extra_dirs] if extra_dirs else []
    if only_extra_dirs and extra_list:
        roots = list(dict.fromkeys(extra_list))
    else:
        roots = discovery_search_paths(home, extra_list)
    found: set[Path] = set()
    for root in roots:
        _scan_tick_root(root, found, symbol=symbol)
    return sorted(found, key=lambda p: (p.stat().st_mtime, str(p)))


def _tick_cache_paths(cache_dir: Path, path: Path) -> tuple[Path, Path]:
    key = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{key}.bin", cache_dir / f"{key}.meta.json"


def _read_tick_cache(cache_dir: Path, path: Path, max_ticks: int) -> tuple[list[Tick], int] | None:
    """Return (parsed ticks, bad_lines) when the binary cache matches the source file."""
    try:
        bin_path, meta_path = _tick_cache_paths(cache_dir, path)
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        source = path.stat()
        if meta.get("size") != source.st_size or meta.get("mtime") != source.st_mtime:
            return None
        raw = bin_path.read_bytes()
        if len(raw) % 24 != 0:
            return None
        values = array("d")
        values.frombytes(raw)
        count = len(values) // 3
        if count != meta.get("quotes") or count > max_ticks:
            return None
        bad_lines = int(meta.get("bad_lines", 0))
        return [Tick(values[i * 3], values[i * 3 + 1], values[i * 3 + 2]) for i in range(count)], bad_lines
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_tick_cache(cache_dir: Path, path: Path, parsed: list[Tick], bad_lines: int) -> None:
    """Best-effort binary cache so the next start skips JSON parsing entirely."""
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        bin_path, meta_path = _tick_cache_paths(cache_dir, path)
        values = array("d")
        for tick in parsed:
            values.extend((tick.ts, tick.bid, tick.ask))
        tmp = bin_path.with_suffix(".tmp")
        tmp.write_bytes(values.tobytes())
        tmp.replace(bin_path)
        source = path.stat()
        meta_path.write_text(
            json.dumps(
                {
                    "path": str(path),
                    "size": source.st_size,
                    "mtime": source.st_mtime,
                    "quotes": len(parsed),
                    "bad_lines": bad_lines,
                }
            ),
            encoding="utf-8",
        )
    except (OSError, ValueError, TypeError):
        return


def load_local_tick_files(
    paths: Iterable[Path],
    *,
    max_ticks: int = MAX_LOCAL_TICKS,
    file_stats: list[dict[str, Any]] | None = None,
    progress: Callable[[Path], None] | None = None,
    cache_dir: Path | None = None,
) -> list[Tick]:
    """Load observed quotes, skip isolated damaged JSONL lines, and deduplicate overlap."""
    ticks: list[Tick] = []
    seen: set[tuple[float, float, float]] = set()
    failures: list[str] = []
    for path in paths:
        if progress is not None:
            progress(path)
        stat: dict[str, Any] = {"path": str(path), "quotes": 0, "bad_lines": 0, "duplicates": 0}
        try:
            cached = _read_tick_cache(cache_dir, path, max_ticks) if cache_dir is not None else None
            if cached is not None:
                parsed, stat["bad_lines"] = cached
            else:
                opener = gzip.open if path.suffix.lower() == ".gz" else open
                with opener(path, "rt", encoding="utf-8-sig") as stream:
                    if path.name.lower().removesuffix(".gz").endswith((".jsonl", ".ndjson")):
                        parsed: list[Tick] = []
                        for line in stream:
                            if not line.strip():
                                continue
                            if len(parsed) >= max_ticks:
                                raise ValueError(f"file exceeds the {max_ticks:,}-tick safety limit")
                            try:
                                row = json.loads(line)
                                if not isinstance(row, dict):
                                    raise ValueError("row is not an object")
                                parsed.append(_tick_from_row(row, 0.0))
                            except (json.JSONDecodeError, TypeError, ValueError, OverflowError):
                                stat["bad_lines"] += 1
                        if len(parsed) > max_ticks:
                            raise ValueError(f"file exceeds the {max_ticks:,}-tick safety limit")
                    else:
                        parsed = parse_ticks(stream.read(), path.name.removesuffix(".gz"), max_ticks=max_ticks)
                if cache_dir is not None:
                    _write_tick_cache(cache_dir, path, parsed, stat["bad_lines"])
            new_ticks: list[Tick] = []
            file_seen: set[tuple[float, float, float]] = set()
            for tick in parsed:
                key = (tick.ts, tick.bid, tick.ask)
                if key in seen or key in file_seen:
                    stat["duplicates"] += 1
                    continue
                file_seen.add(key)
                new_ticks.append(tick)
            if len(ticks) + len(new_ticks) > max_ticks:
                raise TickLimitExceededError(
                    f"combined files exceed {max_ticks:,} unique-quote safety limit "
                    f"(stopped at {path.name}) — raise --max-ticks or pick a smaller subset"
                )
            seen.update(file_seen)
            ticks.extend(new_ticks)
            stat["quotes"] = len(parsed)
            if not parsed:
                stat["error"] = "empty or no valid bid/ask rows"
                failures.append(f"{path.name}: {stat['error']}")
        except TickLimitExceededError:
            stat["error"] = f"would exceed max_ticks={max_ticks:,} safety limit"
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            stat["error"] = str(exc)
            failures.append(f"{path.name}: {exc}")
        if file_stats is not None:
            file_stats.append(stat)
    if not ticks:
        detail = "; ".join(failures[:3])
        raise ValueError("no usable local bid/ask tick files found" + (f" ({detail})" if detail else ""))
    ticks.sort(key=lambda tick: tick.ts)
    return ticks


@dataclass(frozen=True, slots=True)
class Tick:
    ts: float
    bid: float
    ask: float


@dataclass(slots=True)
class Candle:
    ts: int
    open: float
    high: float
    low: float
    close: float
    spread: float
    ticks: list[Tick]

    def payload(self) -> list[float | int]:
        return [self.ts, round(self.open, 5), round(self.high, 5), round(self.low, 5), round(self.close, 5), round(self.spread, 5)]


def _normal_key(value: Any) -> str:
    return "".join(ch for ch in str(value or "").strip().lower() if ch.isalnum())


def _pick(row: dict[str, Any], *names: str) -> Any:
    normalized = {_normal_key(k): v for k, v in row.items()}
    for name in names:
        if _normal_key(name) in normalized and normalized[_normal_key(name)] not in (None, ""):
            return normalized[_normal_key(name)]
    return None


def _timestamp(row: dict[str, Any], naive_utc_offset_hours: float) -> float:
    raw = _pick(row, "ts", "timestamp", "time_msc", "datetime", "timestamp_utc")
    if raw is None:
        date = _pick(row, "date", "day")
        clock = _pick(row, "clock", "time_of_day", "time")
        if date is not None and clock is not None:
            raw = f"{date} {clock}"
        else:
            raw = _pick(row, "time")
    if raw is None:
        raise ValueError("tick row has no timestamp (expected ts/time/timestamp or date+time)")
    text = str(raw).strip()
    try:
        value = float(text)
        if value > 100_000_000_000:
            value /= 1000.0
        if value > 1_000_000_000:
            return value
    except ValueError:
        pass
    candidate = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        parsed = None
        for fmt in ("%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                parsed = datetime.strptime(candidate, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError(f"unrecognized tick timestamp: {text!r}") from None
    if parsed.tzinfo is None:
        if not -14 <= naive_utc_offset_hours <= 14:
            raise ValueError("naive timestamp UTC offset must be between -14 and +14 hours")
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=naive_utc_offset_hours)))
    return parsed.timestamp()


def _tick_from_row(row: dict[str, Any], naive_utc_offset_hours: float) -> Tick:
    bid = _pick(row, "bid", "bid_price")
    ask = _pick(row, "ask", "ask_price")
    if bid is None or ask is None:
        raise ValueError("file must contain tick bid and ask columns; OHLC candle data cannot verify intrabar entries")
    tick = Tick(_timestamp(row, naive_utc_offset_hours), float(bid), float(ask))
    if not (math.isfinite(tick.ts) and math.isfinite(tick.bid) and math.isfinite(tick.ask)):
        raise ValueError("tick row contains a non-finite value")
    if tick.bid <= 0 or tick.ask < tick.bid:
        raise ValueError("tick prices must be positive and ask must be greater than or equal to bid")
    return tick


def _parse_positional_csv(rows: list[list[str]], naive_utc_offset_hours: float, max_ticks: int) -> list[Tick]:
    """Best-effort headerless rows: (time,bid,ask) or (date,time,bid,ask) — MT5 exports with/without a header line."""
    layouts = ("time_bid_ask", "date_time_bid_ask")
    best: list[Tick] = []
    for layout in layouts:
        parsed: list[Tick] = []
        for row in rows:
            if len(parsed) >= max_ticks:
                raise ValueError(f"file exceeds the {max_ticks:,}-tick safety limit")
            try:
                if layout == "time_bid_ask":
                    if len(row) < 3:
                        continue
                    record = {"time": row[0], "bid": row[1], "ask": row[2]}
                else:
                    if len(row) < 4:
                        continue
                    record = {"date": row[0], "time": row[1], "bid": row[2], "ask": row[3]}
                parsed.append(_tick_from_row(record, naive_utc_offset_hours))
            except (TypeError, ValueError, OverflowError):
                continue
        if len(parsed) > len(best):
            best = parsed
    return best


def parse_ticks(
    text: str,
    filename: str = "ticks.csv",
    *,
    max_ticks: int = 2_000_000,
    naive_utc_offset_hours: float = 0.0,
) -> list[Tick]:
    """Parse a CSV or JSONL of bid/ask ticks and return strictly ordered ticks.

    Numeric epochs and timezone-aware timestamps are unambiguous. For naive wall-clock
    timestamps the caller supplies the source UTC offset (for example Alpari UTC+2).
    """
    stripped = text.lstrip("\ufeff\n\r\t ")
    if not stripped:
        raise ValueError("the selected file is empty")
    ticks: list[Tick] = []

    def append_row(row: dict[str, Any], row_no: int) -> None:
        if len(ticks) >= max_ticks:
            raise ValueError(f"file exceeds the {max_ticks:,}-tick safety limit")
        try:
            ticks.append(_tick_from_row(row, naive_utc_offset_hours))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid tick row {row_no}: {exc}") from exc

    if filename.lower().endswith((".jsonl", ".ndjson")) or stripped.startswith("{"):
        for line_no, line in enumerate(stripped.splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON on line {line_no}: {exc.msg}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"JSON line {line_no} must be an object")
            append_row(row, line_no)
    else:
        sample = stripped[:8192]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = [row for row in csv.reader(io.StringIO(stripped), dialect=dialect) if any(cell.strip() for cell in row)]
        if not rows:
            raise ValueError("the selected file has no rows")
        header_keys = {_normal_key(cell) for cell in rows[0]}
        has_bid_ask = bool(header_keys & {"bid", "bidprice", "ask", "askprice"}) and (
            "bid" in header_keys or "bidprice" in header_keys
        ) and ("ask" in header_keys or "askprice" in header_keys)
        if has_bid_ask:
            header = rows[0]
            for row_no, row in enumerate(rows[1:], 2):
                if len(ticks) >= max_ticks:
                    raise ValueError(f"file exceeds the {max_ticks:,}-tick safety limit")
                record = {name: (row[i] if i < len(row) else "") for i, name in enumerate(header)}
                try:
                    ticks.append(_tick_from_row(record, naive_utc_offset_hours))
                except (TypeError, ValueError):
                    continue
        elif header_keys & {"open", "high", "low", "close", "openprice", "highprice", "lowprice", "closeprice"}:
            raise ValueError("file must contain tick bid and ask columns; OHLC candle data cannot verify intrabar entries")
        else:
            ticks = _parse_positional_csv(rows, naive_utc_offset_hours, max_ticks)
            if len(ticks) < 2:
                raise ValueError(
                    "file must contain tick bid and ask columns (a header with bid/ask, "
                    "or rows like time,bid,ask / date,time,bid,ask); OHLC candle data cannot verify intrabar entries"
                )
    if len(ticks) < 2:
        raise ValueError("at least two valid bid/ask ticks are required")
    ticks.sort(key=lambda tick: tick.ts)
    # Repeated timestamps can be legitimate quote updates in MT5 tick feeds.
    return ticks


def parse_tick_text(
    text: str,
    filename: str = "ticks.jsonl",
    *,
    max_ticks: int = MAX_LOCAL_TICKS,
    naive_utc_offset_hours: float = 0.0,
) -> tuple[list[Tick], int]:
    """Parse one uploaded tick file (JSONL, CSV, or MT5 TSV), skipping isolated bad lines.

    Returns (ticks_sorted_by_ts, bad_lines). Raises ValueError when the text holds
    no valid bid/ask tick rows (OHLC candle-only files are rejected).
    """
    clean_name = filename.lower().removesuffix(".gz")
    stripped = text.lstrip("\ufeff\n\r\t ")
    if not stripped:
        raise ValueError("the selected file is empty")
    if clean_name.endswith((".csv", ".tsv")) or (
        not stripped.startswith("{") and not stripped.startswith("[")
    ):
        try:
            ticks = parse_ticks(
                text, clean_name if clean_name.endswith((".csv", ".tsv")) else "data.csv",
                max_ticks=max_ticks, naive_utc_offset_hours=naive_utc_offset_hours,
            )
            return ticks, 0
        except ValueError as csv_exc:
            if clean_name.endswith((".csv", ".tsv")):
                raise
            if not clean_name.endswith((".json", ".jsonl", ".ndjson")) and not stripped.startswith(("{", "[")):
                raise csv_exc

    ticks: list[Tick] = []
    bad_lines = 0
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        if len(ticks) >= max_ticks:
            raise ValueError(f"file exceeds the {max_ticks:,}-tick safety limit")
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                ticks.append(_tick_from_row(row, naive_utc_offset_hours))
            elif isinstance(row, (list, tuple)) and len(row) >= 4 and not isinstance(row[0], (int, float)):
                ticks.append(_tick_from_row({"date": row[0], "time": row[1], "bid": row[2], "ask": row[3]}, naive_utc_offset_hours))
            elif isinstance(row, (list, tuple)) and len(row) >= 3:
                ticks.append(_tick_from_row({"ts": row[0], "bid": row[1], "ask": row[2]}, naive_utc_offset_hours))
            else:
                raise ValueError("row is not a tick object")
        except (json.JSONDecodeError, TypeError, ValueError, OverflowError):
            bad_lines += 1
    if ticks:
        ticks.sort(key=lambda tick: tick.ts)
        return ticks, bad_lines
    try:
        return parse_ticks(
            text, "data.csv", max_ticks=max_ticks,
            naive_utc_offset_hours=naive_utc_offset_hours,
        ), 0
    except ValueError:
        raise ValueError("no valid bid/ask tick rows in file (expected ts/time/timestamp + bid + ask)") from None


def aggregate_ticks(ticks: list[Tick], seconds: int) -> list[Candle]:
    """Aggregate bid-price candles while retaining the exact ticks in each bar."""
    if seconds not in TIMEFRAMES.values():
        raise ValueError("unsupported timeframe")
    buckets: list[Candle] = []
    current_key: int | None = None
    for tick in ticks:
        key = int(tick.ts // seconds * seconds)
        if key != current_key:
            buckets.append(Candle(key, tick.bid, tick.bid, tick.bid, tick.bid, tick.ask - tick.bid, [tick]))
            current_key = key
        else:
            candle = buckets[-1]
            candle.high = max(candle.high, tick.bid)
            candle.low = min(candle.low, tick.bid)
            candle.close = tick.bid
            candle.spread = tick.ask - tick.bid
            candle.ticks.append(tick)
    # The final bucket may be a partial candle. Drop it rather than pretend it closed.
    if buckets and ticks[-1].ts < buckets[-1].ts + seconds:
        buckets.pop()
    return buckets


def _atr(candles: list[Candle], end_index: int, period: int = 14) -> float | None:
    """ATR using only fully completed candles strictly before end_index."""
    start = max(0, end_index - period)
    ranges: list[float] = []
    for i in range(start, end_index):
        candle = candles[i]
        previous_close = candles[i - 1].close if i > 0 else candle.open
        ranges.append(max(candle.high - candle.low, abs(candle.high - previous_close), abs(candle.low - previous_close)))
    return sum(ranges) / len(ranges) if len(ranges) == period else None


def _summary(trades: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [float(trade["net_usd"]) for trade in trades]
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]
    gross_win = sum(winners)
    gross_loss = abs(sum(losers))
    net = sum(pnls)
    equity = peak = max_dd = 0.0
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    avg_win = sum(winners) / len(winners) if winners else None
    avg_loss = abs(sum(losers) / len(losers)) if losers else None
    return {
        "trades": len(trades), "wins": len(winners), "losses": len(losers),
        "days_with_trades": len({int(trade["candle_ts"]) // 86_400 for trade in trades}),
        "win_rate_pct": round(100 * len(winners) / len(trades), 2) if trades else None,
        "net_usd": round(net, 2), "gross_profit_usd": round(gross_win, 2),
        "gross_loss_usd": round(gross_loss, 2),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss else (None if not gross_win else "infinite"),
        "avg_win_usd": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss_usd": round(avg_loss, 2) if avg_loss is not None else None,
        "avg_win_loss_ratio": round(avg_win / avg_loss, 3) if avg_win is not None and avg_loss else None,
        "at_least_2r_count": sum((trade.get("r_multiple") or 0) >= 2.0 for trade in trades),
        "max_drawdown_usd": round(max_dd, 2),
    }


def _parse_hhmm(text: str) -> int:
    """Parse 'H' or 'H:MM' into minutes since chart-clock midnight."""
    text = text.strip()
    hour_txt, sep, minute_txt = text.partition(":")
    hour = int(hour_txt)  # raises ValueError on junk
    minute = int(minute_txt) if sep else 0
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError
    return hour * 60 + minute


def parse_allowed_times(raw: Any) -> list[tuple[int, int]] | None:
    """Parse a time filter into [start_minute, end_minute) chart-clock windows.

    Accepts a comma-separated string (or a list of items); each item is ``H``
    (whole hour), ``H:MM`` (from that minute to the end of the hour), or
    ``H:MM-H:MM`` (explicit range; end <= start wraps past midnight and
    start == end means the whole day). Empty input -> None (no gate).
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",")]
    else:
        items = [str(item).strip() for item in raw]
    items = [item for item in items if item]
    if not items:
        return None
    windows: list[tuple[int, int]] = []
    for item in items:
        try:
            start_txt, sep, end_txt = item.partition("-")
            if sep:
                start, end = _parse_hhmm(start_txt), _parse_hhmm(end_txt)
            else:
                start = _parse_hhmm(item)
                end = (start // 60 + 1) * 60
        except ValueError:
            raise ValueError(
                f"invalid time item {item!r}; use H, H:MM, or H:MM-H:MM "
                "(example: 3,4,15:30-17:00)"
            ) from None
        windows.append((start, end))
    return windows


def compute_cfar_thresholds(
    ticks: Sequence[Tick], *, window: int = 50, guard: int = 5, alpha: float = 3.0,
) -> list[float | None]:
    """Per-tick CFAR threshold: window mean + alpha * mean absolute deviation.

    Mirrors the red line on the tick chart exactly: for tick i the reference
    cells are the ``window`` samples ending ``guard`` ticks before i
    (indices i - guard - window .. i - guard - 1, so exactly ``window``
    samples); the first ``window + guard`` ticks have no threshold (None).
    Same formula as the old O(len * window) scan, but the sliding window is
    served by count/sum Fenwick trees over the compressed mid values, so a
    large averaging window (thousands of samples) costs O(len * log len)
    instead of minutes. Thresholds may differ from the naive scan by float
    rounding (~1e-11 relative). Precompute once per run and share via
    ``cfar_thresholds`` when replaying several variants or timeframes.
    """
    if window < 2 or guard < 0 or alpha < 0.1:
        raise ValueError("cfar window >= 2, guard >= 0 and alpha >= 0.1 required")
    mids = [(tick.bid + tick.ask) / 2.0 for tick in ticks]
    n = len(mids)
    thr: list[float | None] = [None] * n
    if n < window + guard:
        return thr
    order = sorted(set(mids))
    size = len(order)
    rank = {value: i for i, value in enumerate(order)}
    ranks = [rank[value] for value in mids]
    bit_c = [0.0] * (size + 1)
    bit_s = [0.0] * (size + 1)
    bisect = bisect_right

    run = 0.0
    for j in range(window):
        r = ranks[j] + 1
        v = mids[j]
        while r <= size:
            bit_c[r] += 1.0
            bit_s[r] += v
            r += r & (-r)
        run += v
    for i in range(window + guard, n):
        if i > window + guard:
            out_j = i - guard - window - 1
            in_j = i - guard - 1
            v = mids[out_j]
            r = ranks[out_j] + 1
            while r <= size:
                bit_c[r] -= 1.0
                bit_s[r] -= v
                r += r & (-r)
            run -= v
            v = mids[in_j]
            r = ranks[in_j] + 1
            while r <= size:
                bit_c[r] += 1.0
                bit_s[r] += v
                r += r & (-r)
            run += v
        if i % 65536 == 0:
            run = math.fsum(mids[i - guard - window:i - guard])
        mean = run / window
        split = bisect(order, mean)
        c_le = 0.0
        s_le = 0.0
        z = split
        while z > 0:
            c_le += bit_c[z]
            s_le += bit_s[z]
            z -= z & (-z)
        c_gt = window - c_le
        s_gt = run - s_le
        mad = ((s_gt - c_gt * mean) + (c_le * mean - s_le)) / window
        thr[i] = mean + alpha * mad
    return thr


def _with_cfar_thresholds(ticks: Sequence[Tick], settings: dict[str, Any]) -> dict[str, Any]:
    """Inject a freshly computed cfar_thresholds array once per matrix/report run."""
    if not settings.get("cfar_trade_enabled") or settings.get("cfar_thresholds") is not None:
        return settings
    window_raw = settings.get("cfar_window")
    guard_raw = settings.get("cfar_guard")
    alpha_raw = settings.get("cfar_alpha")
    out = dict(settings)
    out["cfar_thresholds"] = compute_cfar_thresholds(
        ticks,
        window=50 if window_raw is None else int(window_raw),
        guard=5 if guard_raw is None else int(guard_raw),
        alpha=3.0 if alpha_raw is None else float(alpha_raw),
    )
    return out


def replay_tick_stream(
    ticks: Sequence[Tick],
    *,
    cfar_diff_threshold: float,
    cfar_exit_diff_threshold: float | None = None,
    cfar_window: int = 50,
    cfar_guard: int = 5,
    cfar_alpha: float = 3.0,
    cfar_thresholds: Sequence[float | None] | None = None,
    direction_lookback_ticks: int = 4,
    cfar_confirm_ticks: int = 1,
    slope_mode: str = "gradient",
    ma_period: int = 20,
    ma_grad_min: float | None = None,
    ma_grad_max: float | None = None,
    ma_cfar_max_diff: float | None = None,
    ma_grad_exit: float | None = None,
    ma_grad_exit_on: bool = False,
    ma_exit_period: int | None = None,
    ma_exit_on: bool = True,
    ma_dir_align_entry: bool = False,
    ma_dir_oppose_entry: bool = False,
    ma_diff_min: float | None = None,
    ma_diff_exit_min: float | None = None,
    ma_grad_flip_ticks: int | None = None,
    ma_grad_flip_reentry_on: bool = False,
    ma_grad_flip_reentry_points: int | None = None,
    ma3_ma1_exit_on: bool = False,
    ma3_ma1_exit_k: int | None = None,
    child_trade_on: bool = False,
    child_profit_ticks: int | None = None,
    child_profit_usd: float | None = None,
    nocross_entry_on: bool = False,
    nocross_entry_ma3_ma2_ticks: int | None = None,
    nocross_entry_ma3_ma1_ticks: int | None = None,
    nocross_start_on: bool = False,
    nocross_start_ma3_ma2_ticks: int | None = None,
    nocross_start_ma3_ma1_ticks: int | None = None,
    ma3_period: int = 20,
    ma3_var_period: int = 20,
    grad_avg_n: int = 50,
    grad_sum_points: int | None = None,
    grad_sum_threshold: float | None = None,
    grad_sum_acc_on: bool = False,
    grad_sum_delay_points: int | None = None,
    grad_sum_delay_pct: float | None = None,
    ma4_period: int = 20,
    grad4_avg_n: int = 50,
    grad4_sum_points: int | None = None,
    grad4_threshold: float | None = None,
    ma_flip_entry: bool = False,
    ma2_cfar_diff_min: float | None = None,
    ma2_cfar_diff_max: float | None = None,
    stop_loss_usd: float | None = None,
    ma_exit_grad_min: float | None = None,
    ma_exit_gate_on: bool = False,
    ma_exit_grad_lookback: int | None = None,
    signal_source: str = "price",
    invert_direction: bool = False,
    cross_mode: bool = False,
    lot: float = 0.01,
    usd_per_price_unit_per_lot: float = 100.0,
    commission_round_turn_per_lot: float = 0.0,
    timeframe_seconds: int = 60,
) -> dict[str, Any]:
    """Pure tick-second strategy: trade the raw quote stream, never candles.

    The GRADIENT at tick i is mid_i - mid_{i-direction_lookback_ticks} (the
    G-tick slope of the mid price). Entry: the first tick whose
    |signal - CFAR line| >= cfar_diff_threshold opens a trade — after the
    condition has held for `cfar_confirm_ticks` consecutive same-side ticks
    (1 = the plain single-tick rule). The SIDE comes from `slope_mode`:
    "gradient" = the sign of the G-tick gradient (positive -> buy at ask,
    negative -> sell at bid, flat/undefined -> wait), NOT which side of the
    CFAR line the price sits on; "ma" = the sign of the MA slope
    (MA_i - MA_{i-1} == (mid_i - mid_{i-ma_period}) / ma_period);
    "none" = the side of the CFAR line (buy above the line, sell below).
    Exit — whichever happens first:
      1. a sign flip of (mid - CFAR) against the entry difference (the price
         crossing the CFAR line) closes immediately ("line_cross");
      2. |mid - CFAR| < cfar_exit_diff_threshold closes ("stop");
      3. a sign flip of the active slope against the entry slope closes
         ("gradient_flip" in gradient mode, "ma_flip" in MA mode; no slope
         exit in "none" mode) — this catches fast direction changes the
         magnitude rule cannot see;
      4. |MA gradient| < ma_grad_exit closes ("ma_grad_exit"; the "MA
         gradient for exit" box, empty = no decay exit);
      5. end of data closes ("data_end").
    A trade therefore lives on one side of the CFAR line and keeps its
    gradient direction.
    Candles, hour windows and the one-trade-per-candle limit do NOT apply:
    trades may open back-to-back anywhere in the stream and may hold across any
    candle boundary. entry_tick_index is the index into the raw tick stream.
    """
    if not cross_mode and cfar_diff_threshold <= 0:
        raise ValueError("cfar_diff_threshold must be > 0")
    if not cross_mode and cfar_exit_diff_threshold is not None:
        if cfar_exit_diff_threshold <= 0:
            raise ValueError("cfar_exit_diff_threshold must be > 0")
        if cfar_exit_diff_threshold >= cfar_diff_threshold:
            raise ValueError("cfar_exit_diff_threshold must be smaller than cfar_diff_threshold")
    if isinstance(cfar_window, bool) or not isinstance(cfar_window, int) or cfar_window < 2:
        raise ValueError("cfar_window must be an integer >= 2")
    if isinstance(cfar_guard, bool) or not isinstance(cfar_guard, int) or cfar_guard < 0:
        raise ValueError("cfar_guard must be an integer >= 0")
    if cfar_alpha < 0.1:
        raise ValueError("cfar_alpha must be >= 0.1")
    if isinstance(direction_lookback_ticks, bool) or not isinstance(direction_lookback_ticks, int) or direction_lookback_ticks < 1:
        raise ValueError("direction_lookback_ticks must be an integer >= 1")
    if isinstance(cfar_confirm_ticks, bool) or not isinstance(cfar_confirm_ticks, int) or cfar_confirm_ticks < 1:
        raise ValueError("cfar_confirm_ticks must be an integer >= 1")
    if slope_mode not in ("gradient", "ma", "none"):
        raise ValueError("slope_mode must be 'gradient', 'ma' or 'none'")
    if signal_source not in ("price", "ma"):
        raise ValueError("signal_source must be 'price' or 'ma'")
    if isinstance(ma_period, bool) or not isinstance(ma_period, int) or ma_period < 1:
        raise ValueError("ma_period must be an integer >= 1")
    if ma_grad_min is not None:
        try:
            ma_grad_min = float(ma_grad_min)
        except (TypeError, ValueError) as exc:
            raise ValueError("ma_grad_min must be a number >= 0 or None") from exc
        if ma_grad_min != ma_grad_min or ma_grad_min < 0:
            raise ValueError("ma_grad_min must be a number >= 0 or None")
    if ma_grad_max is not None:
        try:
            ma_grad_max = float(ma_grad_max)
        except (TypeError, ValueError) as exc:
            raise ValueError("ma_grad_max must be a number >= 0 or None") from exc
        if ma_grad_max != ma_grad_max or ma_grad_max < 0:
            raise ValueError("ma_grad_max must be a number >= 0 or None")
    if ma_cfar_max_diff is not None:
        try:
            ma_cfar_max_diff = float(ma_cfar_max_diff)
        except (TypeError, ValueError) as exc:
            raise ValueError("ma_cfar_max_diff must be a number >= 0 or None") from exc
        if ma_cfar_max_diff != ma_cfar_max_diff or ma_cfar_max_diff < 0:
            raise ValueError("ma_cfar_max_diff must be a number >= 0 or None")
    if ma_grad_exit is not None:
        try:
            ma_grad_exit = float(ma_grad_exit)
        except (TypeError, ValueError) as exc:
            raise ValueError("ma_grad_exit must be a number >= 0 or None") from exc
        if ma_grad_exit != ma_grad_exit or ma_grad_exit < 0:
            raise ValueError("ma_grad_exit must be a number >= 0 or None")
    if ma_exit_period is not None and (
        isinstance(ma_exit_period, bool) or not isinstance(ma_exit_period, int) or ma_exit_period < 1
    ):
        raise ValueError("ma_exit_period must be an integer >= 1 or None")
    if not isinstance(ma_exit_on, bool):
        raise ValueError("ma_exit_on must be a boolean")
    if not isinstance(ma_dir_align_entry, bool):
        raise ValueError("ma_dir_align_entry must be a boolean")
    if ma_exit_grad_min is not None:
        try:
            ma_exit_grad_min = float(ma_exit_grad_min)
        except (TypeError, ValueError) as exc:
            raise ValueError("ma_exit_grad_min must be a number >= 0 or None") from exc
        if ma_exit_grad_min != ma_exit_grad_min or ma_exit_grad_min < 0:
            raise ValueError("ma_exit_grad_min must be a number >= 0 or None")
    if not isinstance(ma_exit_gate_on, bool):
        raise ValueError("ma_exit_gate_on must be a boolean")
    if not isinstance(ma_grad_exit_on, bool):
        raise ValueError("ma_grad_exit_on must be a boolean")
    if ma_exit_grad_lookback is not None and (
        isinstance(ma_exit_grad_lookback, bool)
        or not isinstance(ma_exit_grad_lookback, int)
        or ma_exit_grad_lookback < 1
    ):
        raise ValueError("ma_exit_grad_lookback must be an integer >= 1 or None")
    exit_period = ma_period if ma_exit_period is None else ma_exit_period
    if lot <= 0 or usd_per_price_unit_per_lot <= 0 or commission_round_turn_per_lot < 0:
        raise ValueError("lot and contract value must be positive; commission cannot be negative")
    if stop_loss_usd is not None:
        try:
            stop_loss_usd = float(stop_loss_usd)
        except (TypeError, ValueError) as exc:
            raise ValueError("stop_loss_usd must be a number >= 0 or None") from exc
        if stop_loss_usd != stop_loss_usd or stop_loss_usd < 0:
            raise ValueError("stop_loss_usd must be a number >= 0 or None")
    if ma_grad_flip_ticks is not None:
        try:
            ma_grad_flip_ticks = int(ma_grad_flip_ticks)
        except (TypeError, ValueError) as exc:
            raise ValueError("ma_grad_flip_ticks must be an integer >= 1 or None") from exc
        if ma_grad_flip_ticks < 1:
            raise ValueError("ma_grad_flip_ticks must be an integer >= 1 or None")
    if ma_grad_flip_reentry_points is not None:
        try:
            ma_grad_flip_reentry_points = int(ma_grad_flip_reentry_points)
        except (TypeError, ValueError):
            raise ValueError("ma_grad_flip_reentry_points must be an integer >= 1 or None") from None
        if ma_grad_flip_reentry_points < 1:
            raise ValueError("ma_grad_flip_reentry_points must be an integer >= 1 or None")
    if ma_grad_flip_reentry_on and (ma_grad_flip_ticks is None or ma_grad_flip_reentry_points is None):
        raise ValueError("ma_grad_flip_reentry_on requires ma_grad_flip_ticks and ma_grad_flip_reentry_points")
    if ma3_ma1_exit_k is not None:
        try:
            ma3_ma1_exit_k = int(ma3_ma1_exit_k)
        except (TypeError, ValueError):
            raise ValueError("ma3_ma1_exit_k must be an integer >= 1 or None") from None
        if ma3_ma1_exit_k < 1:
            raise ValueError("ma3_ma1_exit_k must be an integer >= 1 or None")
    if ma3_ma1_exit_on and ma3_ma1_exit_k is None:
        raise ValueError("ma3_ma1_exit_on requires ma3_ma1_exit_k")
    if child_profit_ticks is not None:
        try:
            child_profit_ticks = int(child_profit_ticks)
        except (TypeError, ValueError) as exc:
            raise ValueError("child_profit_ticks must be an integer >= 1 or None") from exc
        if child_profit_ticks < 1:
            raise ValueError("child_profit_ticks must be an integer >= 1 or None")
    if child_profit_usd is not None:
        try:
            child_profit_usd = float(child_profit_usd)
        except (TypeError, ValueError) as exc:
            raise ValueError("child_profit_usd must be a number >= 0 or None") from exc
        if child_profit_usd != child_profit_usd or child_profit_usd < 0:
            raise ValueError("child_profit_usd must be a number >= 0 or None")
    try:
        ma3_period = int(ma3_period)
        ma3_var_period = int(ma3_var_period)
    except (TypeError, ValueError) as exc:
        raise ValueError("ma3_period and ma3_var_period must be integers >= 2") from exc
    if ma3_period < 2 or ma3_var_period < 2:
        raise ValueError("ma3_period and ma3_var_period must be integers >= 2")
    for _nc_name, _nc_val in (
        ("nocross_entry_ma3_ma2_ticks", nocross_entry_ma3_ma2_ticks),
        ("nocross_entry_ma3_ma1_ticks", nocross_entry_ma3_ma1_ticks),
        ("nocross_start_ma3_ma2_ticks", nocross_start_ma3_ma2_ticks),
        ("nocross_start_ma3_ma1_ticks", nocross_start_ma3_ma1_ticks),
    ):
        if _nc_val is not None and (isinstance(_nc_val, bool) or not isinstance(_nc_val, int) or _nc_val < 1):
            raise ValueError(f"{_nc_name} must be an integer >= 1 or None")
    if nocross_entry_on and (nocross_entry_ma3_ma2_ticks is None or nocross_entry_ma3_ma1_ticks is None):
        raise ValueError("nocross_entry_ma3_ma2_ticks and nocross_entry_ma3_ma1_ticks are required when nocross_entry_on is set")
    if nocross_start_on and (nocross_start_ma3_ma2_ticks is None or nocross_start_ma3_ma1_ticks is None):
        raise ValueError("nocross_start_ma3_ma2_ticks and nocross_start_ma3_ma1_ticks are required when nocross_start_on is set")
    try:
        grad_avg_n = int(grad_avg_n)
    except (TypeError, ValueError):
        raise ValueError("grad_avg_n must be an integer >= 1") from None
    if grad_avg_n < 1:
        raise ValueError("grad_avg_n must be an integer >= 1")
    if grad_sum_points is not None:
        try:
            grad_sum_points = int(grad_sum_points)
        except (TypeError, ValueError):
            raise ValueError("grad_sum_points must be an integer >= 1 or None") from None
        if grad_sum_points < 1:
            raise ValueError("grad_sum_points must be an integer >= 1 or None")
    if grad_sum_threshold is not None:
        try:
            grad_sum_threshold = float(grad_sum_threshold)
        except (TypeError, ValueError):
            raise ValueError("grad_sum_threshold must be a number >= 0 or None") from None
        if not grad_sum_threshold >= 0:
            raise ValueError("grad_sum_threshold must be a number >= 0 or None")
    if (grad_sum_threshold is None) != (grad_sum_points is None):
        raise ValueError("grad_sum_points and grad_sum_threshold must be set together")
    if (grad_sum_delay_points is None) != (grad_sum_delay_pct is None):
        raise ValueError("grad_sum_delay_points and grad_sum_delay_pct must be set together")
    if grad_sum_delay_points is not None:
        if grad_sum_threshold is None:
            raise ValueError("grad_sum_delay_points and grad_sum_delay_pct require grad_sum_threshold")
        try:
            grad_sum_delay_points = int(grad_sum_delay_points)
        except (TypeError, ValueError):
            raise ValueError("grad_sum_delay_points must be an integer >= 1 or None") from None
        if grad_sum_delay_points < 1:
            raise ValueError("grad_sum_delay_points must be an integer >= 1 or None")
        try:
            grad_sum_delay_pct = float(grad_sum_delay_pct)
        except (TypeError, ValueError):
            raise ValueError("grad_sum_delay_pct must be a number >= 0 or None") from None
        if not grad_sum_delay_pct >= 0:
            raise ValueError("grad_sum_delay_pct must be a number >= 0 or None")
    if grad_sum_acc_on and grad_sum_threshold is None:
        raise ValueError("grad_sum_acc_on requires grad_sum_threshold")
    if isinstance(ma4_period, bool) or not isinstance(ma4_period, int) or ma4_period < 2:
        raise ValueError("ma4_period must be an integer >= 2")
    if isinstance(grad4_avg_n, bool) or not isinstance(grad4_avg_n, int) or grad4_avg_n < 1:
        raise ValueError("grad4_avg_n must be an integer >= 1")
    if (grad4_threshold is None) != (grad4_sum_points is None):
        raise ValueError("grad4_sum_points and grad4_threshold must be set together")
    if grad4_sum_points is not None:
        if isinstance(grad4_sum_points, bool) or not isinstance(grad4_sum_points, int) or grad4_sum_points < 1:
            raise ValueError("grad4_sum_points must be an integer >= 1 or None")
    if grad4_threshold is not None:
        try:
            grad4_threshold = float(grad4_threshold)
        except (TypeError, ValueError):
            raise ValueError("grad4_threshold must be a number >= 0 or None") from None
        if not grad4_threshold >= 0:
            raise ValueError("grad4_threshold must be a number >= 0 or None")
    if not isinstance(cross_mode, bool):
        raise ValueError("cross_mode must be a boolean")
    if not ticks:
        raise ValueError("at least one tick is required")
    if cross_mode:
        # cross mode trades MA1/MA2 crossovers; its CFAR is display-only (drawn
        # client-side), so no server-side thresholds are needed at all.
        thr: Sequence[float | None] = [None] * len(ticks)
    elif cfar_thresholds is not None and len(cfar_thresholds) >= len(ticks):
        thr = cfar_thresholds
    else:
        thr = compute_cfar_thresholds(ticks, window=cfar_window, guard=cfar_guard, alpha=cfar_alpha)
    exit_thr = cfar_exit_diff_threshold if cfar_exit_diff_threshold is not None else cfar_diff_threshold
    trades: list[dict[str, Any]] = []
    child_trades: list[dict[str, Any]] = []
    child_open: dict[str, Any] | None = None

    def close_trade(entry_tick: Tick, entry_price: float, entry_pos: int, side: str,
                    stop: float, exit_tick: Tick, exit_price: float, reason: str,
                    momentum: float = 0.0, exit_grad: float | None = None,
                    entry_grad: float | None = None, entry_ma: float | None = None,
                    exit_ma: float | None = None,
                    entry_ma_grad: float | None = None,
                    exit_ma_grad: float | None = None) -> None:
        nonlocal child_open
        _m3, _v3, _s3 = _ma3_stats_at(entry_pos)
        move = (float(exit_price) - entry_price) * (1 if side == "buy" else -1)
        gross_usd = move * usd_per_price_unit_per_lot * lot
        commission = commission_round_turn_per_lot * lot
        net_usd = gross_usd - commission
        initial_risk = abs(entry_price - stop) * usd_per_price_unit_per_lot * lot if stop is not None else 0.0
        trades.append({
            "id": len(trades) + 1,
            "candle_ts": (int(entry_tick.ts) // timeframe_seconds) * timeframe_seconds,
            "entry_ts": entry_tick.ts, "exit_ts": exit_tick.ts, "side": side,
            "invert_direction": invert_direction,
            "entry": round(entry_price, 5), "stop": round(stop, 5) if stop is not None else None, "exit": round(float(exit_price), 5),
            "reason": reason, "body_model": "tick_cfar", "stop_model": "tick_cfar",
            "gross_usd": round(gross_usd, 4), "commission_usd": round(commission, 4),
            "net_usd": round(net_usd, 4), "initial_risk_usd": round(initial_risk, 4),
            "r_multiple": round(net_usd / initial_risk, 4) if initial_risk > 0 else None,
            "entry_tick_index": entry_pos, "entry_speed": None,
            "direction_lookback_ticks": direction_lookback_ticks,
            "cfar_confirm_ticks": cfar_confirm_ticks,
            "entry_momentum": round(momentum, 5),
            "entry_gradient": round(entry_grad, 5) if entry_grad is not None else None,
            "exit_gradient": round(exit_grad, 5) if exit_grad is not None else None,
            "entry_ma_slope": round(entry_ma, 5) if entry_ma is not None else None,
            "exit_ma_slope": round(exit_ma, 5) if exit_ma is not None else None,
            "entry_ma_grad": round(entry_ma_grad, 5) if entry_ma_grad is not None else None,
            "exit_ma_grad": round(exit_ma_grad, 5) if exit_ma_grad is not None else None,
            "slope_mode": slope_mode,
            "ma_period": ma_period,
            "ma_grad_min": ma_grad_min,
            "ma_grad_max": ma_grad_max,
            "ma_cfar_max_diff": ma_cfar_max_diff,
            "ma2_cfar_diff_min": ma2_cfar_diff_min,
            "ma2_cfar_diff_max": ma2_cfar_diff_max,
            "stop_loss_usd": stop_loss_usd,
            "ma_grad_exit": ma_grad_exit,
            "ma_grad_exit_on": ma_grad_exit_on,
            "ma_exit_period": exit_period,
            "ma_exit_on": ma_exit_on,
            "ma_dir_align_entry": ma_dir_align_entry,
            "ma_exit_grad_min": ma_exit_grad_min,
            "ma_exit_gate_on": ma_exit_gate_on,
            "ma_exit_grad_lookback": ma_exit_grad_lookback,
            "signal_source": signal_source,
            "cross_mode": cross_mode,
            "ma_diff_min": ma_diff_min,
            "ma_diff_exit_min": ma_diff_exit_min,
            "ma_grad_flip_ticks": ma_grad_flip_ticks,
            "child_trade_on": child_trade_on,
            "child_profit_ticks": child_profit_ticks,
            "child_profit_usd": child_profit_usd,
            "ma3_period": ma3_period,
            "ma3_var_period": ma3_var_period,
            "entry_instant_speed": None, "entry_avg_speed": None,
            "speed_lookback_ticks": None, "body_at_entry": None, "body_ratio_at_entry": None,
            "entry_ma3": round(_m3, 5) if _m3 is not None else None,
            "entry_ma3_var": round(_v3, 8) if _v3 is not None else None,
            "entry_ma3_sd": round(_s3, 8) if _s3 is not None else None,
        })
        if child_open is not None:
            # «معامله فرزند»: closes at the same moment, price and reason as
            # its parent trade («همزمان با معامله اول تمام بشه»)
            _c = child_open
            _cm = (float(exit_price) - _c["price"]) * (1 if side == "buy" else -1)
            _cg = _cm * usd_per_price_unit_per_lot * lot
            _cc = commission_round_turn_per_lot * lot
            _crisk = abs(_c["price"] - stop) * usd_per_price_unit_per_lot * lot
            _m3c, _v3c, _s3c = _ma3_stats_at(_c["pos"])
            _crow = dict(trades[-1])
            _crow.update({
                "id": len(child_trades) + 1,
                "parent_id": trades[-1]["id"],
                "candle_ts": (int(_c["tick"].ts) // timeframe_seconds) * timeframe_seconds,
                "entry_ts": _c["tick"].ts,
                "entry": round(_c["price"], 5),
                "entry_tick_index": _c["pos"],
                "entry_momentum": _c.get("momentum", 0.0),
                "entry_gradient": round(_c["grad"], 5) if _c.get("grad") is not None else None,
                "entry_ma_slope": round(_c["ma_slope"], 5) if _c.get("ma_slope") is not None else None,
                "entry_ma_grad": round(_c["ma_grad"], 5) if _c.get("ma_grad") is not None else None,
                "gross_usd": round(_cg, 4),
                "commission_usd": round(_cc, 4),
                "net_usd": round(_cg - _cc, 4),
                "initial_risk_usd": round(_crisk, 4),
                "r_multiple": round((_cg - _cc) / _crisk, 4) if _crisk > 0 else None,
                "entry_ma3": round(_m3c, 5) if _m3c is not None else None,
                "entry_ma3_var": round(_v3c, 8) if _v3c is not None else None,
                "entry_ma3_sd": round(_s3c, 8) if _s3c is not None else None,
            })
            child_trades.append(_crow)
            child_open = None

    open_tick: Tick | None = None
    open_price = 0.0
    open_pos = 0
    side: str | None = None
    stop = 0.0
    entry_momentum = 0.0
    entry_grad_val: float | None = None
    entry_ma_val: float | None = None
    entry_sign = 0
    confirm_count = 0
    confirm_sign = 0
    last_cross_sign = 0
    pending_armed = False
    flip_count = 0
    _flip_re_due: int | None = None  # «شروع دوباره بعد از m نقطه»: لحظهٔ بررسیِ دوباره
    _ma3x_sign = 0  # «تقاطع MA3 با MA1» (نقطهٔ خروج): آخرین علامتِ (MA1 − MA3)
    # «شروع معامله با تغییر جهت MA1» state: the established MA1 gradient sign,
    # the pending trade direction from the last change point, the «بعد از صفر
    # شدن» wait for the next sign, and the previous tick's gradient sign.
    flip_last_sign = 0
    flip_pend_dir = 0
    flip_wait_zero = False
    _flip_prev_sg = 0
    mids_all = [(t.bid + t.ask) / 2.0 for t in ticks]
    _pre = [0.0]
    for _m in mids_all:
        _pre.append(_pre[-1] + _m)

    def _ma_at(j: int, period: int | None = None) -> float | None:
        # causal simple average of the last `period` mids up to (and including) j
        p_len = ma_period if period is None else period
        if j < p_len - 1:
            return None
        return (_pre[j + 1] - _pre[j + 1 - p_len]) / p_len

    def _ma3_stats_at(j: int) -> tuple[float | None, float | None, float | None]:
        # (MA3, population variance of the MA3 chart over ma3_var_period,
        # standard deviation) ending at tick j — «واریانس و انحراف معیار MA3»
        if j < ma3_period - 1 + ma3_var_period - 1:
            return None, None, None
        s1 = 0.0
        s2 = 0.0
        for k in range(j - ma3_var_period + 1, j + 1):
            v = _ma_at(k, ma3_period)
            if v is None:
                return None, None, None
            s1 += v
            s2 += v * v
        m = s1 / ma3_var_period
        var = max(0.0, s2 / ma3_var_period - m * m)
        return m, var, var ** 0.5

    def _cross_within(i: int, p32: int | None, p31: int | None) -> bool:
        # «عدم تقاطع نمودار MA3 با MA2/MA1 حداکثر تا P تیک ثانیه»: True when the
        # MA3 chart crossed MA2 (or MA1) inside the last P ticks ending at i.
        for p_ticks, other in ((p32, exit_period), (p31, ma_period)):
            if not p_ticks:
                continue
            prev_sign = 0
            for j in range(max(0, i - p_ticks + 1), i + 1):
                a3 = _ma_at(j, ma3_period)
                ax = _ma_at(j, other)
                if a3 is None or ax is None:
                    continue
                d = a3 - ax
                sgn = 1 if d > 0 else (-1 if d < 0 else 0)
                if sgn == 0:
                    continue
                if prev_sign and sgn != prev_sign:
                    return True
                prev_sign = sgn
        return False

    def _signal_blocked(i: int) -> bool:
        # جفت ۱ — checked at the moment the entry conditions are satisfied
        return nocross_entry_on and _cross_within(i, nocross_entry_ma3_ma2_ticks, nocross_entry_ma3_ma1_ticks)

    def _start_blocked(i: int) -> bool:
        # جفت ۲ — checked at every trade-start point (the actual open tick)
        return nocross_start_on and _cross_within(i, nocross_start_ma3_ma2_ticks, nocross_start_ma3_ma1_ticks)

    # «جمع متوسط گرادیان MA1 روی r نقطه»: گرادیانِ MA1 (ΔMA1 در
    # direction_lookback_ticks تیک) در پنجرهٔ grad_avg_n میانگین می‌شود
    # («متوسط گرادیان»)، سپس مجموعِ grad_sum_points مقدارِ اخیرِ آن
    # («جمع … بعد از r نقطه») سنجیده می‌شود.
    _gs_arr: list[float | None] = [None] * len(ticks)
    if grad_sum_threshold is not None:
        _mg_sum = 0.0
        _mg_win: list[float] = []
        _ga_sum = 0.0
        _ga_win: list[float] = []
        for _i in range(len(ticks)):
            if _i < ma_period - 1 + direction_lookback_ticks:
                continue
            _m1 = _ma_at(_i)
            _m0 = _ma_at(_i - direction_lookback_ticks)
            if _m1 is None or _m0 is None:
                continue
            _mg = _m1 - _m0
            _mg_win.append(_mg)
            _mg_sum += _mg
            if len(_mg_win) > grad_avg_n:
                _mg_sum -= _mg_win.pop(0)
            if len(_mg_win) < grad_avg_n:
                continue
            _ga = _mg_sum / grad_avg_n
            _ga_win.append(_ga)
            _ga_sum += _ga
            if len(_ga_win) > grad_sum_points:
                _ga_sum -= _ga_win.pop(0)
            if len(_ga_win) == grad_sum_points:
                _gs_arr[_i] = _ga_sum
    # «جمع شونده»: «نقطه شروع گرادیان» = آخرین نقطهٔ بازگشتِ مقدارِ جمع (کفِ
    # حرکتِ صعودی یا قلهٔ حرکتِ نزولی)؛ جابه‌جاییِ جمع از این نقطه سنجیده می‌شود
    _gs_ref: list[float | None] = [None] * len(ticks)
    if grad_sum_threshold is not None and grad_sum_acc_on:
        _ref_v: float | None = None
        _ref_d = 0
        _ref_p: float | None = None
        for _i in range(len(ticks)):
            _v = _gs_arr[_i]
            if _v is None:
                _gs_ref[_i] = _ref_v
                continue
            if _ref_p is not None and _v != _ref_p:
                _d = 1 if _v > _ref_p else -1
                if _ref_d != 0 and _d != _ref_d:
                    _ref_v = _ref_p  # the turning point: where the move started
                _ref_d = _d
            if _ref_v is None:
                _ref_v = _v
            _gs_ref[_i] = _ref_v
            _ref_p = _v
    # «جمع متوسط گرادیان MA4 (r نقطه)»: همان قاعدهٔ «جمع متوسط گرادیان» ولی روی
    # خطِ MA4 (پنجرهٔ ma4_period) — به‌عنوان شرطِ ورودِ مستقل
    _gs4_arr: list[float | None] = [None] * len(ticks)
    if grad4_threshold is not None:
        _mg4_sum = 0.0
        _mg4_win: list[float] = []
        _ga4_sum = 0.0
        _ga4_win: list[float] = []
        for _i in range(len(ticks)):
            if _i < ma4_period - 1 + direction_lookback_ticks:
                continue
            _m1 = _ma_at(_i, ma4_period)
            _m0 = _ma_at(_i - direction_lookback_ticks, ma4_period)
            if _m1 is None or _m0 is None:
                continue
            _mg4 = _m1 - _m0
            _mg4_win.append(_mg4)
            _mg4_sum += _mg4
            if len(_mg4_win) > grad4_avg_n:
                _mg4_sum -= _mg4_win.pop(0)
            if len(_mg4_win) < grad4_avg_n:
                continue
            _ga4 = _mg4_sum / grad4_avg_n
            _ga4_win.append(_ga4)
            _ga4_sum += _ga4
            if len(_ga4_win) > grad4_sum_points:
                _ga4_sum -= _ga4_win.pop(0)
            if len(_ga4_win) == grad4_sum_points:
                _gs4_arr[_i] = _ga4_sum

    def _gs_move(i: int) -> float | None:
        # مقدارِ سنجیده‌شده: |جمع متوسط گرادیان| — در حالتِ «جمع شونده»
        # جابه‌جاییِ آن از «نقطه شروع گرادیان» (آخرین نقطهٔ بازگشت)
        v = _gs_arr[i]
        if v is None:
            return None
        if grad_sum_acc_on and _gs_ref[i] is not None:
            return abs(v - _gs_ref[i])
        return abs(v)

    def _grad_sum_blocked(i: int) -> bool:
        # «جمع متوسط گرادیان» باید به آستانه برسد تا معامله شروع شود؛
        # «جمع متوسط گرادیان MA4» هم اگر تنظیم باشد همین‌طور (هر دو با هم)
        if grad_sum_threshold is None and grad4_threshold is None:
            return False
        if grad_sum_threshold is not None:
            m = _gs_move(i)
            if m is None or m < grad_sum_threshold:
                return True
        if grad4_threshold is not None:
            v4 = _gs4_arr[i]
            if v4 is None or abs(v4) < grad4_threshold:
                return True
        return False

    # «شرط دوم» (باکس‌های t نقطه و y درصد رشد): با تنظیم بودنشان، لحظهٔ سیگنالِ
    # ورود (شرط ورود + |جمع| ≥ آستانه) فقط «نامزد» می‌سازد؛ معامله t نقطه بعد
    # شروع می‌شود، آن هم فقط اگر |جمع| به آستانه × (۱ + y/۱۰۰) رسیده باشد —
    # «رشدِ y درصدی نسبت به آستانه» (مثلاً ۸۰۰ با y=۳۰ یعنی ۱۰۴۰)؛ وگرنه نامزد رد می‌شود
    _gs_limit2 = (
        grad_sum_threshold * (1.0 + grad_sum_delay_pct / 100.0)
        if grad_sum_delay_points is not None and grad_sum_threshold is not None
        else None
    )
    _gs_pending: tuple[int, str, int, float | None] | None = None

    def _gs_defer(i: int, side: str, sign: int, stop_val: float | None) -> bool:
        # True = «الان باز نکن»: یا نامزدی در انتظار تأیید است، یا همین سیگنال
        # به‌عنوان نامزدِ جدید ثبت شد و t نقطه بعد بررسی می‌شود
        nonlocal _gs_pending
        if grad_sum_delay_points is None:
            return False
        if _gs_pending is not None:
            return True
        _gs_pending = (i + grad_sum_delay_points, side, sign, stop_val)
        return True

    for i, tick in enumerate(ticks):
        ref = thr[i]
        if not cross_mode and ref is None:
            continue  # warm-up: the CFAR line is not defined yet
        mid = (tick.bid + tick.ask) / 2.0
        ma_now = _ma_at(i)
        grad: float | None = None
        if i >= direction_lookback_ticks:
            grad = mid - (ticks[i - direction_lookback_ticks].bid + ticks[i - direction_lookback_ticks].ask) / 2.0
        ma_slope: float | None = None
        if i >= ma_period:
            ma_slope = (mid - mids_all[i - ma_period]) / ma_period
        ma_slope_x: float | None = None
        if i >= exit_period:
            ma_slope_x = (mid - mids_all[i - exit_period]) / exit_period
        ma_grad: float | None = None
        if i >= ma_period - 1 + direction_lookback_ticks:
            _mg = _ma_at(i - direction_lookback_ticks)
            if ma_now is not None and _mg is not None:
                ma_grad = ma_now - _mg
        # "گرادیان MA اتمام": the gradient of the exit-MA chart, taken over
        # ma_exit_grad_lookback points when the box is set (else over
        # direction_lookback_ticks). This is the value shown in the hover and
        # the one whose sign flip ("ma_flip") closes the trade.
        grad_x_lookback = direction_lookback_ticks if ma_exit_grad_lookback is None else ma_exit_grad_lookback
        ma_grad_x: float | None = None
        if i >= exit_period - 1 + grad_x_lookback:
            _mx = _ma_at(i, exit_period)
            _mxg = _ma_at(i - grad_x_lookback, exit_period)
            if _mx is not None and _mxg is not None:
                ma_grad_x = _mx - _mxg
        # «تقاطع MA3 با MA1» (نقطهٔ خروج): crossover event of the MA3 chart with MA1
        _ma3x_event = False
        if ma3_ma1_exit_on:
            _m3n = _ma_at(i, ma3_period)
            if ma_now is not None and _m3n is not None:
                _m3d = ma_now - _m3n
                if _m3d != 0:
                    _m3s = 1 if _m3d > 0 else -1
                    if _ma3x_sign != 0 and _m3s != _ma3x_sign:
                        _ma3x_event = True
                    _ma3x_sign = _m3s
        if _gs_pending is not None and i >= _gs_pending[0]:
            # «شرط دوم»: t نقطه از لحظهٔ سیگنال گذشت — اگر |جمع| به آستانه ×
            # (۱ + y%) رسیده باشد معامله همین‌جا شروع می‌شود، وگرنه نامزد رد می‌شود
            _due, _pside, _psign, _pstop = _gs_pending
            _gs_pending = None
            _Sv = _gs_arr[i]
            _Sm = _gs_move(i)
            if open_tick is None and _Sm is not None and _gs_limit2 is not None and _Sm >= _gs_limit2:
                side = _pside
                open_tick, open_price, open_pos = tick, (tick.ask if side == "buy" else tick.bid), i
                entry_momentum = ma_grad if ma_grad is not None else 0.0
                entry_grad_val = grad
                entry_ma_val = ma_slope
                entry_ma_grad_val = ma_grad
                entry_grad_x_val = ma_grad_x
                entry_sign = _psign
                stop = _pstop
                flip_count = 0
                pending_armed = False
                flip_pend_dir = 0
        if ma_flip_entry:
            # «شروع معامله با تغییر جهت MA1»: a change point («نقطهٔ تغییر جهت») is
            # where the MA1 gradient turns to the opposite sign, or reaches zero
            # after a run («بعد از صفر شدن») and then goes to the opposite sign
            # («۲ ۱ ۰ و بعد از صفر شدن شده -۱ -۲ -۳»). The trade starts right at
            # the change in the new gradient direction («این یعنی تغییر جهت و
            # معامله فروش»). If after a zero the gradient only resumes the old
            # direction («تغییر جهت رخ نداده») there is no trade. The start waits
            # for an open position to close and for the stop line to exist (never
            # opens with stop=None), and opens only on a tick whose own gradient
            # sign points the trade's way («گرادیان برای شروع معامله»). All other
            # start parameters are ignored; «معاملهٔ دوم» (child) keeps its own
            # start parameters.
            _sg = 0
            if ma_grad is not None:
                _sg = 1 if ma_grad > 0 else (-1 if ma_grad < 0 else 0)
            if flip_wait_zero:
                if _sg:
                    flip_wait_zero = False
                    if flip_last_sign != 0 and _sg != flip_last_sign and not _signal_blocked(i):
                        flip_pend_dir = _sg  # the zero turned into the opposite sign
                    flip_last_sign = _sg
            elif _sg and flip_last_sign != 0 and _sg != flip_last_sign and not _signal_blocked(i):
                flip_pend_dir = _sg  # direct sign flip: the change point
                flip_last_sign = _sg
            elif _sg:
                flip_last_sign = _sg
            elif _flip_prev_sg:
                flip_wait_zero = True  # «بعد از صفر شدن»: wait for the next sign
            _flip_prev_sg = _sg
            if (
                flip_pend_dir and open_tick is not None and side is not None
                and ((side == "buy" and flip_pend_dir < 0) or (side == "sell" and flip_pend_dir > 0))
            ):
                # «تغییر جهت MA1»: the open trade cannot survive the gradient
                # reversal — close it here so the new one can start below
                close_trade(open_tick, open_price, open_pos, side, stop, tick,
                            tick.bid if side == "buy" else tick.ask, "ma_grad_flip", entry_momentum,
                            grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                open_tick = None
                flip_count = 0
                if (trades[-1]["net_usd"] >= 0 and ma_grad_flip_reentry_on
                        and ma_grad_flip_reentry_points is not None):
                    # این بسته شدنِ «تغییر جهت» هم نامزدِ «شروع دوباره بعد از m نقطه» می‌سازد؛
                    # اگر معاملهٔ قبلی ضررده بود، شروع دوباره نداریم
                    _flip_re_due = i + ma_grad_flip_reentry_points
            if flip_pend_dir and open_tick is None and _sg == flip_pend_dir:
                # the stop reference (MA2 in cross mode, CFAR line otherwise) may
                # still be warming up; enter only once it exists
                _flip_stop = _ma_at(i, exit_period) if cross_mode else ref
                if _flip_stop is not None and not _start_blocked(i) and not _grad_sum_blocked(i):
                    side = "buy" if flip_pend_dir > 0 else "sell"
                    if _gs_defer(i, side, flip_pend_dir, _flip_stop):
                        continue  # نامزد ثبت شد؛ t نقطه بعد (و نه الان) باز می‌شود
                    open_tick, open_price, open_pos = tick, (tick.ask if side == "buy" else tick.bid), i
                    entry_momentum = ma_grad if ma_grad is not None else 0.0
                    entry_grad_val = grad
                    entry_ma_val = ma_slope
                    entry_ma_grad_val = ma_grad
                    entry_grad_x_val = ma_grad_x
                    entry_sign = flip_pend_dir
                    stop = _flip_stop
                    flip_count = 0
                    pending_armed = False
                    flip_pend_dir = 0
        if cross_mode:
            # «معاملات کراس»: entry and exit at MA1/MA2 crossovers; the trade
            # direction comes from the MA1 gradient at trade start (the cross
            # tick, or the tick where |MA2-MA1| passes its minimum). CFAR is
            # display-only here.
            if open_tick is not None and stop_loss_usd is not None:
                _px = tick.bid if side == "buy" else tick.ask
                _net = ((_px - open_price) * (1 if side == "buy" else -1)) * usd_per_price_unit_per_lot * lot - commission_round_turn_per_lot * lot
                if -_net >= stop_loss_usd:
                    # dollar stop: this cross trade's loss reached its stop -> close now
                    close_trade(open_tick, open_price, open_pos, side, stop, tick,
                                _px, "usd_stop", entry_momentum,
                                grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                    open_tick = None
            ma2_now = _ma_at(i, exit_period)
            if ma_now is None or ma2_now is None:
                continue  # warm-up: both MA lines are needed for the cross
            _dn = ma_now - ma2_now
            if _dn == 0:
                continue  # the two lines touch: not a cross
            _ds = 1 if _dn > 0 else -1
            if last_cross_sign == 0:
                last_cross_sign = _ds
                continue  # the first reading only sets the initial side
            _diff_now = abs(ma2_now - ma_now)
            if _ds == last_cross_sign:
                # no crossover on this tick: the |MA2-MA1| minimums still act on
                # an open position (exit below the exit minimum) or on a pending
                # cross signal (entry once the diff passes the entry minimum)
                if _flip_re_due is not None and i >= _flip_re_due:
                    # «شروع دوباره بعد از m نقطه»: m نقطه از بسته شدنِ معامله با خروجِ
                    # «تغییر جهت گرادیان» گذشت — اگر گرادیان‌های MA1 و MA2 دوباره هم‌جهت
                    # شده باشند (و در این مدت خط‌ها تقاطع نداشته‌اند)، معامله دوباره در
                    # جهتِ شیبِ همان دو شروع می‌شود. آستانهٔ |جمع متوسط گرادیان| (همان
                    # «شرط ورود به معامله») هم باید برقرار باشد، ولی مرحلهٔ t نقطه لازم نیست
                    _flip_re_due = None
                    if (
                        open_tick is None
                        and ma_grad is not None and ma_grad_x is not None
                        and ma_grad != 0 and ma_grad_x != 0
                        and (ma_grad > 0) == (ma_grad_x > 0)
                        and not _grad_sum_blocked(i)
                    ):
                        side = "buy" if ma_grad > 0 else "sell"
                        open_tick, open_price, open_pos = tick, (tick.ask if side == "buy" else tick.bid), i
                        entry_momentum = ma_grad
                        entry_grad_val = grad
                        entry_ma_val = ma_slope
                        entry_ma_grad_val = ma_grad
                        entry_grad_x_val = ma_grad_x
                        entry_sign = 1 if ma_grad > 0 else -1
                        stop = ma2_now
                        flip_count = 0
                        pending_armed = False
                        flip_pend_dir = 0
                        continue
                if open_tick is not None:
                    if ma_grad_flip_ticks is not None:
                        # «تغییر جهت گرادیان MA1 بعد از N نقطه»: count consecutive
                        # ticks whose MA1 gradient opposes the direction at trade start
                        if ma_grad is not None and ((side == "buy" and ma_grad < 0) or (side == "sell" and ma_grad > 0)):
                            flip_count += 1
                        else:
                            flip_count = 0
                    if ma_grad_flip_ticks is not None and flip_count >= ma_grad_flip_ticks:
                        close_trade(open_tick, open_price, open_pos, side, stop, tick,
                                    tick.bid if side == "buy" else tick.ask, "ma_grad_flip", entry_momentum,
                                    grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                        open_tick = None
                        flip_count = 0
                        if (trades[-1]["net_usd"] >= 0 and ma_grad_flip_reentry_on
                                and ma_grad_flip_reentry_points is not None):
                            # «شروع دوباره بعد از m نقطه»: m نقطه بعد دوباره بررسی می‌شود؛
                            # اگر معاملهٔ قبلی ضررده بود، شروع دوباره نداریم
                            _flip_re_due = i + ma_grad_flip_reentry_points
                    elif (not ma_flip_entry) and ma_diff_exit_min is not None and _diff_now < ma_diff_exit_min:
                        close_trade(open_tick, open_price, open_pos, side, stop, tick,
                                    tick.bid if side == "buy" else tick.ask, "ma_diff_exit", entry_momentum,
                                    grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                        open_tick = None
                    if (
                        open_tick is not None and child_trade_on
                        and child_profit_ticks is not None and child_profit_usd is not None
                        and child_open is None
                        and not _signal_blocked(i) and not _start_blocked(i) and not _grad_sum_blocked(i)
                    ):
                        # «معامله فرزند»: after a total of N points since trade
                        # start, once its profit exceeds the box, open a child
                        # trade inside this one (it closes with the parent)
                        _cpx = tick.bid if side == "buy" else tick.ask
                        _cnet = ((_cpx - open_price) * (1 if side == "buy" else -1)) * usd_per_price_unit_per_lot * lot - commission_round_turn_per_lot * lot
                        if (i - open_pos) >= child_profit_ticks and _cnet > child_profit_usd:
                            child_open = {
                                "tick": tick,
                                "price": (tick.ask if side == "buy" else tick.bid),
                                "pos": i, "momentum": ma_grad if ma_grad is not None else 0.0,
                                "grad": grad, "ma_slope": ma_slope, "ma_grad": ma_grad,
                            }
                elif (
                    not ma_flip_entry
                    and pending_armed and (ma_diff_min is None or _diff_now > ma_diff_min)
                    and ma_grad is not None and ma_grad != 0
                ):
                    if _start_blocked(i) or _grad_sum_blocked(i):
                        continue  # start point not clean yet / |جمع متوسط گرادیان| below the box
                    # «جهت ورود» is read at trade start (this tick), not at the cross
                    side = "buy" if ma_grad > 0 else "sell"
                    if _gs_defer(i, side, 1 if ma_grad > 0 else -1, ma2_now):
                        continue  # نامزد ثبت شد؛ t نقطه بعد (و نه الان) باز می‌شود
                    open_tick, open_price, open_pos = tick, (tick.ask if side == "buy" else tick.bid), i
                    entry_momentum = ma_grad
                    entry_grad_val = grad
                    entry_ma_val = ma_slope
                    entry_ma_grad_val = ma_grad
                    entry_grad_x_val = ma_grad_x
                    entry_sign = 1 if ma_grad > 0 else -1
                    stop = ma2_now
                    flip_count = 0
                    pending_armed = False
                if (
                    open_tick is not None and _ma3x_event
                    and ma3_ma1_exit_k is not None and (i - open_pos) >= ma3_ma1_exit_k
                ):
                    # «تقاطع MA3 با MA1»: اگر هیچ خروجِ دیگری رخ نداده باشد، این
                    # تقاطع (بعد از k تیک از شروع معامله) نقطهٔ خروج است
                    close_trade(open_tick, open_price, open_pos, side, stop, tick,
                                tick.bid if side == "buy" else tick.ask, "ma3_ma1_cross", entry_momentum,
                                grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                    open_tick = None
                    flip_count = 0
                continue
            last_cross_sign = _ds
            if _flip_re_due is not None:
                _flip_re_due = None  # خط‌های MA1 و MA2 همدیگر را قطع کردند — نامزدِ شروعِ دوباره رد شد
            if open_tick is not None and not ma_flip_entry:
                # «پایان معامله با گرادیان MA1»: with the flip-entry start the
                # MA1/MA2 cross no longer closes the trade
                close_trade(open_tick, open_price, open_pos, side, stop, tick,
                            tick.bid if side == "buy" else tick.ask, "ma_cross", entry_momentum,
                            grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                open_tick = None
            pending_armed = False  # a new cross resets any stale pending signal
            if (
                open_tick is not None and _ma3x_event
                and ma3_ma1_exit_k is not None and (i - open_pos) >= ma3_ma1_exit_k
            ):
                # «تقاطع MA3 با MA1»: نقطهٔ خروج — اگر معامله هنوز باز است
                close_trade(open_tick, open_price, open_pos, side, stop, tick,
                            tick.bid if side == "buy" else tick.ask, "ma3_ma1_cross", entry_momentum,
                            grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                open_tick = None
                flip_count = 0
            if ma_flip_entry:
                continue  # «شروع با تغییر جهت MA1»: the classic cross start is ignored
            if ma_grad is None or ma_grad == 0:
                continue  # no MA1 gradient: trade direction unknown
            if ma_grad_min is not None and abs(ma_grad) <= ma_grad_min:
                continue  # min |MA1 gradient| gate (checkbox on the cross tab)
            if ma_grad_max is not None and abs(ma_grad) > ma_grad_max:
                continue  # max |MA1 gradient| gate (checkbox on the cross tab)
            if ma_exit_gate_on and ma_exit_grad_min is not None and (
                ma_grad_x is None or abs(ma_grad_x) <= ma_exit_grad_min
            ):
                continue  # min |MA2 gradient| gate (checkbox on the cross tab)
            if ma_dir_align_entry and (
                ma_grad is None or ma_grad_x is None
                or ma_grad == 0 or ma_grad_x == 0
                or (ma_grad > 0) != (ma_grad_x > 0)
            ):
                continue  # entry condition: both MA gradients must point the same way
            if ma_dir_oppose_entry and (
                ma_grad is None or ma_grad_x is None
                or ma_grad == 0 or ma_grad_x == 0
                or (ma_grad > 0) == (ma_grad_x > 0)
            ):
                continue  # entry condition: the two MA gradients must oppose each other
            if _signal_blocked(i):
                continue  # «عدم تقاطع MA3»: the entry signal is rejected
            pending_armed = True  # cross setup accepted; the entry may wait for the diff
            if ma_diff_min is not None and _diff_now <= ma_diff_min:
                continue  # wait: |MA2-MA1| must pass the minimum before entering
            if _start_blocked(i) or _grad_sum_blocked(i):
                continue  # «عدم تقاطع MA3» / |جمع متوسط گرادیان|: start point is not ready
            # «جهت ورود» is read at trade start — here the cross tick itself
            side = "buy" if ma_grad > 0 else "sell"
            if _gs_defer(i, side, 1 if ma_grad > 0 else -1, ma2_now):
                continue  # نامزد ثبت شد؛ t نقطه بعد (و نه الان) باز می‌شود
            open_tick, open_price, open_pos = tick, (tick.ask if side == "buy" else tick.bid), i
            entry_momentum = ma_grad
            entry_grad_val = grad
            entry_ma_val = ma_slope
            entry_ma_grad_val = ma_grad
            entry_grad_x_val = ma_grad_x
            entry_sign = 1 if ma_grad > 0 else -1
            stop = ma2_now
            flip_count = 0
            pending_armed = False
            continue
        if signal_source == "ma":
            if ma_now is None:
                continue  # MA warm-up: no signal yet
            diff = ma_now - ref  # |MA - CFAR line| drives the entry/exit conditions
        else:
            diff = mid - ref
        if open_tick is None:
            if abs(diff) >= cfar_diff_threshold and diff != 0:
                run_sign = 1 if diff > 0 else -1
                if run_sign == confirm_sign:
                    confirm_count += 1
                else:
                    confirm_count, confirm_sign = 1, run_sign
            else:
                confirm_count, confirm_sign = 0, 0
            if confirm_count < cfar_confirm_ticks:
                continue  # entry condition not confirmed for N ticks in a row
            if slope_mode == "gradient":
                if grad is None or grad == 0:
                    continue  # no gradient yet (or flat): no direction
                entry_slope = grad
                side = "buy" if grad > 0 else "sell"
            elif slope_mode == "ma":
                if ma_grad is None or ma_grad == 0:
                    continue  # no MA-chart gradient yet (or flat): no direction
                entry_slope = ma_grad
                side = "buy" if ma_grad > 0 else "sell"
            else:  # "none": direction from the side of the CFAR line
                entry_slope = diff
                side = "buy" if diff > 0 else "sell"
            if ma_grad_min is not None and (ma_grad is None or abs(ma_grad) <= ma_grad_min):
                continue  # MA-gradient gate: |gradient of the MA chart| must exceed ma_grad_min
            if ma_grad_max is not None and (ma_grad is None or abs(ma_grad) > ma_grad_max):
                continue  # MA-gradient ceiling: |gradient of the MA chart| must stay within ma_grad_max
            if ma_cfar_max_diff is not None and (ma_now is None or abs(ma_now - ref) > ma_cfar_max_diff):
                continue  # entry ceiling: |MA - CFAR line| must stay within ma_cfar_max_diff
            if ma2_cfar_diff_min is not None or ma2_cfar_diff_max is not None:
                _ma2_now = _ma_at(i, exit_period)
                if _ma2_now is None:
                    continue  # warm-up: MA2 unknown while the |CFAR - MA2| gate is on
                _m2d = abs(ref - _ma2_now)
                if ma2_cfar_diff_min is not None and not (_m2d > ma2_cfar_diff_min):
                    continue  # |CFAR - MA2| must exceed the min box
                if ma2_cfar_diff_max is not None and not (_m2d < ma2_cfar_diff_max):
                    continue  # |CFAR - MA2| must stay below the max box
            if ma_exit_gate_on and ma_exit_grad_min is not None and (
                ma_grad_x is None or abs(ma_grad_x) <= ma_exit_grad_min
            ):
                continue  # entry condition: |exit-MA gradient| must exceed the box
            if ma_dir_align_entry and (
                ma_grad is None or ma_grad_x is None
                or ma_grad == 0 or ma_grad_x == 0
                or (ma_grad > 0) != (ma_grad_x > 0)
            ):
                continue  # entry condition: both MA gradients must point the same way
            if ma_dir_oppose_entry and (
                ma_grad is None or ma_grad_x is None
                or ma_grad == 0 or ma_grad_x == 0
                or (ma_grad > 0) == (ma_grad_x > 0)
            ):
                continue  # entry condition: the two MA gradients must oppose each other
            if not ma_flip_entry:
                if _signal_blocked(i) or _start_blocked(i) or _grad_sum_blocked(i):
                    continue  # «عدم تقاطع MA3»: the signal/start window is not clean
                # «شروع معامله با تغییر جهت MA1»: the classic start is ignored
                if invert_direction:
                    side = "sell" if side == "buy" else "buy"
                if _gs_defer(i, side, 1 if diff > 0 else -1, ref):
                    continue  # نامزد ثبت شد؛ t نقطه بعد (و نه الان) باز می‌شود
                open_tick, open_price, open_pos = tick, (tick.ask if side == "buy" else tick.bid), i
                entry_momentum = entry_slope
                entry_grad_val = grad
                entry_ma_val = ma_slope
                entry_ma_grad_val = ma_grad
                entry_grad_x_val = ma_grad_x
                entry_sign = 1 if diff > 0 else -1
                stop = ref  # the CFAR line itself is the stop reference
                continue
        if stop_loss_usd is not None:
            _px = tick.bid if side == "buy" else tick.ask
            _net = ((_px - open_price) * (1 if side == "buy" else -1)) * usd_per_price_unit_per_lot * lot - commission_round_turn_per_lot * lot
            if -_net >= stop_loss_usd:
                # dollar stop: this trade's loss reached its section's stop -> close now
                close_trade(open_tick, open_price, open_pos, side, stop, tick,
                            _px, "usd_stop", entry_momentum,
                            grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
                open_tick = None
                continue
        flipped = (diff > 0 and entry_sign < 0) or (diff < 0 and entry_sign > 0)
        if flipped:
            # price crossed the CFAR line to the opposite side of the entry
            # difference: the situation reversed -> close immediately
            close_trade(open_tick, open_price, open_pos, side, stop, tick,
                        tick.bid if side == "buy" else tick.ask, "line_cross", entry_momentum,
                        grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
            open_tick = None
            continue
        if abs(diff) < exit_thr:
            close_trade(open_tick, open_price, open_pos, side, stop, tick,
                        tick.bid if side == "buy" else tick.ask, "stop", entry_momentum,
                        grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
            open_tick = None
            continue
        if ma_exit_on and ma_grad_exit_on and ma_grad_exit is not None and ma_grad_x is not None and abs(ma_grad_x) < ma_grad_exit:
            # the MA gradient decayed below the exit box -> close ("ma_grad_exit")
            close_trade(open_tick, open_price, open_pos, side, stop, tick,
                        tick.bid if side == "buy" else tick.ask, "ma_grad_exit", entry_momentum,
                        grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
            open_tick = None
            continue
        if slope_mode == "gradient":
            flip = (grad is not None and grad != 0 and
                    ((grad > 0 and entry_momentum < 0) or (grad < 0 and entry_momentum > 0)))
            flip_reason = "gradient_flip"
        elif slope_mode == "ma":
            # "ma_flip": the exit-MA gradient reversed its sign compared to the
            # entry point (or, when it was undefined there, compared to the
            # trade direction) and now points against the trade.
            _flip_ref = entry_grad_x_val if (entry_grad_x_val is not None and entry_grad_x_val != 0) else entry_momentum
            flip = (ma_exit_on and ma_grad_x is not None and ma_grad_x != 0
                    and _flip_ref is not None and _flip_ref != 0
                    and (ma_grad_x > 0) != (_flip_ref > 0)
                    and ((ma_grad_x > 0 and entry_momentum < 0) or (ma_grad_x < 0 and entry_momentum > 0)))
            flip_reason = "ma_flip"
        else:
            flip = False
            flip_reason = ""
        if flip:
            # the active slope reversed sign: the trend flipped -> close fast
            close_trade(open_tick, open_price, open_pos, side, stop, tick,
                        tick.bid if side == "buy" else tick.ask, flip_reason, entry_momentum,
                        grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
            open_tick = None
        if (
            open_tick is not None and _ma3x_event
            and ma3_ma1_exit_k is not None and (i - open_pos) >= ma3_ma1_exit_k
        ):
            # «تقاطع MA3 با MA1»: نقطهٔ خروج — اگر هیچ خروجِ دیگری رخ نداده باشد
            close_trade(open_tick, open_price, open_pos, side, stop, tick,
                        tick.bid if side == "buy" else tick.ask, "ma3_ma1_cross", entry_momentum,
                        grad, entry_grad_val, entry_ma_val, ma_slope_x, entry_ma_grad_val, ma_grad_x)
            open_tick = None
            flip_count = 0
    if open_tick is not None and side is not None:
        last = ticks[-1]
        last_grad = None
        if len(ticks) > direction_lookback_ticks:
            last_grad = (last.bid + last.ask) / 2.0 - (
                ticks[-1 - direction_lookback_ticks].bid + ticks[-1 - direction_lookback_ticks].ask) / 2.0
        last_ma_slope_x = None
        if len(ticks) > exit_period:
            last_ma_slope_x = ((last.bid + last.ask) / 2.0 - mids_all[-1 - exit_period]) / exit_period
        _last_kx = direction_lookback_ticks if ma_exit_grad_lookback is None else ma_exit_grad_lookback
        last_ma_grad_x = None
        if len(ticks) >= exit_period - 1 + _last_kx:
            _lmx = _ma_at(len(ticks) - 1, exit_period)
            _lmx0 = _ma_at(len(ticks) - 1 - _last_kx, exit_period)
            if _lmx is not None and _lmx0 is not None:
                last_ma_grad_x = _lmx - _lmx0
        close_trade(open_tick, open_price, open_pos, side, stop, last,
                    last.bid if side == "buy" else last.ask, "data_end", entry_momentum,
                    last_grad, entry_grad_val, entry_ma_val, last_ma_slope_x, entry_ma_grad_val, last_ma_grad_x)
    return {"trades": trades, "summary": _summary(trades),
            "child_trades": child_trades, "child_summary": _summary(child_trades)}


def replay_one_candle(
    candles: list[Candle], *, body_model: str, stop_model: str,
    body_threshold: float = 1.0, body_ratio: float = 0.75,
    min_body: float = 0.5, stop_buffer: float = 0.05,
    atr_multiple: float = 1.0, lot: float = 0.01,
    usd_per_price_unit_per_lot: float = 100.0, commission_round_turn_per_lot: float = 0.0,
    speed_filter_enabled: bool = False, speed_lookback_ticks: int = 3,
    minimum_speed: float = 0.8, speed_window_seconds: float = 15.0,
    allowed_windows: list[tuple[int, int]] | None = None,
    max_entry_pct: float = 100.0, confirm_ticks: int = 0,
    min_entry_delay_seconds: float = 0.0,
    min_entry_tick: int = 0,
    min_instant_speed: float | None = None,
    min_instant_speed_from_tick: int = 1,
    avg_speed_from_tick: int = 0,
    avg_speed_to_tick: int = 0,
    min_avg_speed: float | None = None,
    cfar_trade_enabled: bool = False,
    cfar_diff_threshold: float = 0.0,
    cfar_exit_diff_threshold: float | None = None,
    cfar_window: int = 50,
    cfar_guard: int = 5,
    cfar_alpha: float = 3.0,
    cfar_thresholds: list[float | None] | None = None,
    direction_lookback_ticks: int = 4,
    cfar_confirm_ticks: int = 1,
    slope_mode: str = "gradient",
    ma_period: int = 20,
    ma_grad_min: float | None = None,
    ma_grad_max: float | None = None,
    ma_cfar_max_diff: float | None = None,
    ma_grad_exit: float | None = None,
    ma_grad_exit_on: bool = False,
    ma_exit_period: int | None = None,
    ma_exit_on: bool = True,
    ma_dir_align_entry: bool = False,
    ma_exit_grad_min: float | None = None,
    ma_exit_gate_on: bool = False,
    ma_exit_grad_lookback: int | None = None,
    stop_loss_usd: float | None = None,
    timeframe_seconds: int | None = None,
) -> dict[str, Any]:
    """Run one trade max per candle; entry/stop checks use ordered bid/ask ticks.

    Body thresholds are multiples of the prior ATR14 (not fixed dollar values):
    a candle only triggers once its body is big relative to recent candles.
    The optional speed filter measures trailing N-quote momentum AT the entry
    moment (not the candle's opening quotes), so a slow-starting big candle is
    not blocked while a fast flick on a small candle still fails the body bar.
    max_entry_pct (100 = off) refuses NEW entries after that share of the
    candle's lifetime has elapsed (needs timeframe_seconds); confirm_ticks
    (0 = off) requires the body to stay beyond the threshold on that side for
    that many consecutive quotes before entering, which rejects flicker
    reversals (entering on the first thrust of a candle that then flips).
    min_entry_delay_seconds (>0) blocks NEW entries until that many seconds have
    passed since the candle opened (measured on tick timestamps), so the opening
    flurry cannot trigger; it gates entries only — extremes, ATR context and
    open-position stop handling are untouched.
    Candle-trade module (all off by default): min_entry_tick delays entries
    until the Nth tick of the candle (1-based); min_instant_speed requires the
    signed per-tick mid speed (price/s, positive = up) scaled by the trade
    direction to clear the bar from min_instant_speed_from_tick onward;
    min_avg_speed requires the mean of those directional per-tick speeds over
    ticks avg_speed_from_tick..avg_speed_to_tick (0 end = up to the current
    tick) to clear the bar. Entry direction follows the candle body; the exit
    stays candle-end (bar_close) and one trade per candle is kept.
    CFAR trade mode (cfar_trade_enabled, the studio pane's default) does NOT
    trade on candles: it delegates to replay_tick_stream and scans the quote
    stream tick by tick against the CFAR line (the same red line as the tick
    chart). Entry and exit thresholds are the only rules — candles, hour
    windows and the one-trade-per-candle limit do not apply — and the candles
    argument only supplies display rows in that mode.
    allowed_windows gates ENTRIES only (chart-clock minute-of-day windows as
    (start, end) pairs; end <= start wraps past midnight, start == end means
    the whole day); candles outside every window are skipped entirely, ATR
    context is untouched. See parse_allowed_times for the text syntax.
    """
    if cfar_trade_enabled:
        stream = [t for c in candles for t in c.ticks]
        result = replay_tick_stream(
            stream,
            cfar_diff_threshold=cfar_diff_threshold,
            cfar_exit_diff_threshold=cfar_exit_diff_threshold,
            cfar_window=cfar_window,
            cfar_guard=cfar_guard,
            cfar_alpha=cfar_alpha,
            cfar_thresholds=cfar_thresholds,
            direction_lookback_ticks=direction_lookback_ticks,
            cfar_confirm_ticks=cfar_confirm_ticks,
            slope_mode=slope_mode,
            ma_period=ma_period,
            ma_grad_min=ma_grad_min,
            ma_grad_max=ma_grad_max,
            ma_cfar_max_diff=ma_cfar_max_diff,
            ma_grad_exit=ma_grad_exit,
            ma_exit_period=ma_exit_period,
            ma_exit_on=ma_exit_on,
            ma_dir_align_entry=ma_dir_align_entry,
            ma_exit_grad_min=ma_exit_grad_min,
            ma_exit_gate_on=ma_exit_gate_on,
            ma_exit_grad_lookback=ma_exit_grad_lookback,
            ma_grad_exit_on=ma_grad_exit_on,
            lot=lot,
            usd_per_price_unit_per_lot=usd_per_price_unit_per_lot,
            commission_round_turn_per_lot=commission_round_turn_per_lot,
            timeframe_seconds=timeframe_seconds or 60,
        )
        return {"candles": [c.payload() for c in candles], **result}
    if body_model not in {"absolute", "range_ratio"} or stop_model not in {"bar_extreme", "prior_atr"}:
        raise ValueError("invalid body or stop model")
    if allowed_windows is not None:
        if not allowed_windows:
            raise ValueError("allowed_windows must be a non-empty list of [start, end) minute windows")
        for window in allowed_windows:
            if (
                not isinstance(window, (list, tuple))
                or len(window) != 2
                or isinstance(window[0], bool)
                or isinstance(window[1], bool)
                or not isinstance(window[0], int)
                or not isinstance(window[1], int)
                or not 0 <= window[0] < 1440
                or not 0 <= window[1] <= 1440
            ):
                raise ValueError(
                    "allowed_windows entries must be [start_minute, end_minute] "
                    "with start in 0..1439 and end in 0..1440"
                )
    if body_threshold <= 0 or not 0 < body_ratio <= 1 or min_body <= 0 or stop_buffer < 0 or atr_multiple <= 0:
        raise ValueError("thresholds must be positive and ratio must be in (0, 1]")
    if lot <= 0 or usd_per_price_unit_per_lot <= 0 or commission_round_turn_per_lot < 0:
        raise ValueError("lot and contract value must be positive; commission cannot be negative")
    if stop_loss_usd is not None:
        try:
            stop_loss_usd = float(stop_loss_usd)
        except (TypeError, ValueError) as exc:
            raise ValueError("stop_loss_usd must be a number >= 0 or None") from exc
        if stop_loss_usd != stop_loss_usd or stop_loss_usd < 0:
            raise ValueError("stop_loss_usd must be a number >= 0 or None")
    if not 2 <= speed_lookback_ticks <= 100 or minimum_speed <= 0 or speed_window_seconds <= 0:
        raise ValueError("speed lookback must be 2..100 quotes; speed and early window must be positive")
    if not 0 < max_entry_pct <= 100:
        raise ValueError("max_entry_pct must be in (0, 100]")
    if isinstance(confirm_ticks, bool) or not isinstance(confirm_ticks, int) or not 0 <= confirm_ticks <= 50:
        raise ValueError("confirm_ticks must be an integer 0..50")
    if min_entry_delay_seconds < 0:
        raise ValueError("min_entry_delay_seconds must be >= 0")
    if isinstance(min_entry_tick, bool) or not isinstance(min_entry_tick, int) or min_entry_tick < 0:
        raise ValueError("min_entry_tick must be an integer >= 0")
    if min_instant_speed_from_tick < 1:
        raise ValueError("min_instant_speed_from_tick must be >= 1")
    if avg_speed_from_tick < 0 or avg_speed_to_tick < 0:
        raise ValueError("avg speed tick window must be >= 0")
    if min_instant_speed is not None and min_instant_speed < 0:
        raise ValueError("min_instant_speed must be >= 0")
    if min_avg_speed is not None and min_avg_speed < 0:
        raise ValueError("min_avg_speed must be >= 0")
    if max_entry_pct < 100 and not timeframe_seconds:
        raise ValueError("timeframe_seconds is required when max_entry_pct < 100")

    trades: list[dict[str, Any]] = []
    chart_bars: list[list[float | int]] = []
    for index, candle in enumerate(candles):
        chart_bars.append(candle.payload())
        if not candle.ticks:
            continue
        if allowed_windows is not None:
            minute = int((candle.ts % 86_400) // 60)
            if not any(
                (start < end and start <= minute < end)
                or (start > end and (minute >= start or minute < end))
                or start == end
                for start, end in allowed_windows
            ):
                continue
        if index < 1:
            continue
        prev_atr = _atr(candles, index)
        if prev_atr is None:
            continue  # body size cannot be judged without 14 prior closed candles
        high = candle.open
        low = candle.open
        entry_tick: Tick | None = None
        side: str | None = None
        stop: float | None = None
        entry_price: float | None = None
        entry_pos = -1
        entry_body = 0.0
        entry_span = 0.0
        entry_speed: float | None = None
        inst: float | None = None
        avg: float | None = None
        confirm_streak = 0
        confirm_side = 0

        for position, tick in enumerate(candle.ticks):
            high = max(high, tick.bid)
            low = min(low, tick.bid)
            body = tick.bid - candle.open
            span = max(high - low, 1e-12)
            if entry_tick is None:
                if min_entry_delay_seconds > 0 and (tick.ts - candle.ts) < min_entry_delay_seconds:
                    continue  # opening phase suppressed; entries only after the delay
                if min_entry_tick and (position + 1) < min_entry_tick:
                    continue  # entries only from the Nth tick of the candle onward
                if max_entry_pct < 100 and (tick.ts - candle.ts) * 100.0 / float(timeframe_seconds) > max_entry_pct:
                    continue  # entry window for this candle has closed
                if body_model == "absolute":
                    triggered = abs(body) >= body_threshold * prev_atr
                else:
                    triggered = abs(body) >= min_body * prev_atr and abs(body) / span >= body_ratio
                if not triggered:
                    confirm_streak = 0
                    confirm_side = 0
                    continue
                this_side = 1 if body > 0 else -1
                confirm_streak = confirm_streak + 1 if this_side == confirm_side else 1
                confirm_side = this_side
                if confirm_streak <= confirm_ticks:
                    continue  # body must persist beyond the threshold for more quotes
                if speed_filter_enabled:
                    if position < speed_lookback_ticks - 1:
                        continue  # not enough quotes yet to measure the move
                    window = candle.ticks[position - speed_lookback_ticks + 1: position + 1]
                    elapsed = window[-1].ts - window[0].ts
                    if elapsed <= 0 or elapsed > speed_window_seconds:
                        continue  # quotes too sparse to measure; retry on later ticks
                    first_mid = (window[0].bid + window[0].ask) / 2
                    last_mid = (window[-1].bid + window[-1].ask) / 2
                    entry_speed = (last_mid - first_mid) / elapsed
                    if abs(entry_speed) < minimum_speed:
                        continue  # this push is not fast enough; a later tick may qualify
                tick_no = position + 1  # 1-based tick number inside the candle
                inst = None
                avg = None
                if min_instant_speed:
                    if position < 1:
                        continue  # no prior tick to measure the first quote
                    prev_tick = candle.ticks[position - 1]
                    dt = tick.ts - prev_tick.ts
                    if dt <= 0:
                        continue
                    inst = ((tick.bid + tick.ask) - (prev_tick.bid + prev_tick.ask)) / 2.0 / dt
                    if inst * this_side < min_instant_speed:
                        continue  # per-tick speed is short of the bar in trade direction
                if min_avg_speed:
                    if avg_speed_to_tick and tick_no < avg_speed_to_tick:
                        continue  # chosen average window has not ended yet
                    from_no = max(2, avg_speed_from_tick)
                    to_no = min(avg_speed_to_tick or tick_no, tick_no)
                    window_vals: list[float] = []
                    for k in range(from_no, to_no + 1):
                        tk = candle.ticks[k - 1]
                        pk = candle.ticks[k - 2]
                        dt = tk.ts - pk.ts
                        if dt > 0:
                            window_vals.append(((tk.bid + tk.ask) - (pk.bid + pk.ask)) / 2.0 / dt)
                    if not window_vals:
                        continue
                    avg = sum(window_vals) / len(window_vals)
                    if avg * this_side < min_avg_speed:
                        continue  # average directional speed is short of the bar
                side = "buy" if body > 0 else "sell"
                entry_tick = tick
                entry_pos = position
                entry_body = abs(body)
                entry_span = span
                entry_price = tick.ask if side == "buy" else tick.bid
                if stop_model == "bar_extreme":
                    stop = (low - stop_buffer) if side == "buy" else (high + stop_buffer)
                else:
                    distance = prev_atr * atr_multiple
                    stop = entry_price - distance if side == "buy" else entry_price + distance
                continue
            if stop_loss_usd is not None:
                _px = tick.bid if side == "buy" else tick.ask
                _net = ((_px - entry_price) * (1 if side == "buy" else -1)) * usd_per_price_unit_per_lot * lot - commission_round_turn_per_lot * lot
                if -_net >= stop_loss_usd:
                    # dollar stop: this trade's loss reached its stop -> close now
                    exit_tick = tick
                    exit_price = _px
                    reason = "usd_stop"
                    break
            if side == "buy" and tick.bid <= float(stop):
                exit_tick = tick
                exit_price = tick.bid
                reason = "stop"
                break
            elif side == "sell" and tick.ask >= float(stop):
                exit_tick = tick
                exit_price = tick.ask
                reason = "stop"
                break
        else:
            if entry_tick is None:
                continue
            exit_tick = candle.ticks[-1]
            exit_price = exit_tick.bid if side == "buy" else exit_tick.ask
            reason = "bar_close"

        if entry_tick is None or entry_price is None or side is None or stop is None:
            continue
        move = (float(exit_price) - entry_price) * (1 if side == "buy" else -1)
        gross_usd = move * usd_per_price_unit_per_lot * lot
        commission = commission_round_turn_per_lot * lot
        net_usd = gross_usd - commission
        initial_risk = abs(entry_price - stop) * usd_per_price_unit_per_lot * lot if stop is not None else 0.0
        trades.append({
            "id": len(trades) + 1, "candle_ts": candle.ts, "entry_ts": entry_tick.ts,
            "exit_ts": exit_tick.ts, "side": side, "entry": round(entry_price, 5),
            "stop": round(stop, 5) if stop is not None else None, "exit": round(float(exit_price), 5),
            "reason": reason, "body_model": body_model, "stop_model": stop_model,
            "gross_usd": round(gross_usd, 4), "commission_usd": round(commission, 4),
            "net_usd": round(net_usd, 4), "initial_risk_usd": round(initial_risk, 4),
            "r_multiple": round(net_usd / initial_risk, 4) if initial_risk > 0 else None,
            "entry_tick_index": entry_pos, "entry_speed": round(entry_speed, 6) if entry_speed is not None else None,
            "entry_instant_speed": round(inst, 6) if inst is not None else None,
            "entry_avg_speed": round(avg, 6) if avg is not None else None,
            "speed_lookback_ticks": (speed_lookback_ticks if speed_filter_enabled else None),
            "body_at_entry": round(entry_body, 5),
            "body_ratio_at_entry": round(entry_body / entry_span, 4) if entry_span > 0 else None,
        })

    return {"candles": chart_bars, "trades": trades, "summary": _summary(trades)}


def selection_payload(
    ticks: list[Tick],
    replay_result: dict[str, Any] | None,
    *,
    start_ts: float,
    end_ts: float,
    timeframe_seconds: int,
    max_quotes: int = 25_000,
    lookback_ticks: int = 0,
) -> dict[str, Any]:
    """Return selected chart bars, all variant trades, and observed quotes in that range."""
    if not (math.isfinite(start_ts) and math.isfinite(end_ts) and start_ts < end_ts):
        raise ValueError("selection start/end timestamps are invalid")
    if timeframe_seconds not in TIMEFRAMES.values():
        raise ValueError("unsupported timeframe")
    lookback = max(0, min(int(lookback_ticks or 0), 50_000))
    if replay_result is not None:
        bars = [
            {
                "ts": bar[0], "open_bid": bar[1], "high_bid": bar[2],
                "low_bid": bar[3], "close_bid": bar[4], "last_observed_spread": bar[5],
            }
            for bar in replay_result["candles"]
            if start_ts <= float(bar[0]) < end_ts
        ]
        variants = []
        tick_mode = bool(replay_result.get("cfar_tick_mode"))
        for variant in replay_result["variants"]:
            src = replay_result["variants"][0]["trades"] if tick_mode else variant["trades"]
            trades = [trade for trade in src if start_ts <= float(trade["candle_ts"]) < end_ts]
            variants.append({
                "key": variant["key"],
                "body_model": variant["body_model"],
                "stop_model": variant["stop_model"],
                "trades": trades,
            })
    else:
        range_ticks = [tick for tick in ticks if start_ts <= tick.ts < end_ts]
        buckets: dict[int, dict[str, Any]] = {}
        for tick in range_ticks:
            key = int(tick.ts // timeframe_seconds)
            bar = buckets.get(key)
            if bar is None:
                buckets[key] = {
                    "ts": float(key * timeframe_seconds), "open_bid": tick.bid,
                    "high_bid": tick.bid, "low_bid": tick.bid, "close_bid": tick.bid,
                    "last_observed_spread": tick.ask - tick.bid,
                }
            else:
                bar["high_bid"] = max(bar["high_bid"], tick.bid)
                bar["low_bid"] = min(bar["low_bid"], tick.bid)
                bar["close_bid"] = tick.bid
                bar["last_observed_spread"] = tick.ask - tick.bid
        bars = [buckets[key] for key in sorted(buckets)]
        variants = []
    warmup: list[Tick] = []
    rows: list[dict[str, float]] = []
    quote_count = 0
    for tick in ticks:
        if tick.ts < start_ts:
            if lookback:
                warmup.append(tick)
                if len(warmup) > lookback:
                    warmup.pop(0)
            continue
        if tick.ts >= end_ts:
            break
        quote_count += 1
        if len(rows) < max_quotes:
            rows.append({"ts": tick.ts, "bid": tick.bid, "ask": tick.ask, "spread": tick.ask - tick.bid})
    quotes = [
        {"ts": t.ts, "bid": t.bid, "ask": t.ask, "spread": t.ask - t.bid}
        for t in warmup
    ] + rows
    return {
        "selection": {
            "start_ts": start_ts,
            "end_ts_exclusive": end_ts,
            "timeframe_seconds": timeframe_seconds,
            "timestamp_note": "source timestamp as stored; UTC conversion unverified for MT5 chart-clock logs",
        },
        "candles": bars,
        "variants": variants,
        "quotes": quotes,
        "quote_count": quote_count,
        "quotes_truncated": quote_count > len(rows),
        "replay_settings": (replay_result or {}).get("replay_settings", {}),
    }


def _tick_stream_kwargs(settings: dict[str, Any]) -> dict[str, Any]:
    """Map a parsed settings dict onto replay_tick_stream kwargs (tick-second mode).

    One shared mapping so the tick trades stream and the "speed" trades stream
    (speed_settings) both read their own numbers from their own settings dict.
    """
    return {
        "cfar_diff_threshold": float(settings.get("cfar_diff_threshold") or 0),
        "cfar_exit_diff_threshold": settings.get("cfar_exit_diff_threshold"),
        "cfar_window": int(settings.get("cfar_window") or 50),
        "cfar_guard": 5 if settings.get("cfar_guard") is None else int(settings.get("cfar_guard")),
        "cfar_alpha": float(settings.get("cfar_alpha") or 3),
        "cfar_thresholds": settings.get("cfar_thresholds"),
        "direction_lookback_ticks": int(settings.get("direction_lookback_ticks") or 4),
        "cfar_confirm_ticks": int(settings.get("cfar_confirm_ticks") or 1),
        "slope_mode": str(settings.get("slope_mode") or "gradient"),
        "ma_period": int(settings.get("ma_period") or 20),
        "signal_source": str(settings.get("signal_source") or "price"),
        "ma_grad_min": (float(settings["ma_grad_min"]) if settings.get("ma_grad_min") is not None else None),
        "ma_grad_max": (float(settings["ma_grad_max"]) if settings.get("ma_grad_max") is not None else None),
        "ma_cfar_max_diff": (float(settings["ma_cfar_max_diff"]) if settings.get("ma_cfar_max_diff") is not None else None),
        "ma2_cfar_diff_min": (float(settings["ma2_cfar_diff_min"]) if settings.get("ma2_cfar_diff_min") is not None else None),
        "ma2_cfar_diff_max": (float(settings["ma2_cfar_diff_max"]) if settings.get("ma2_cfar_diff_max") is not None else None),
        "stop_loss_usd": (float(settings["stop_loss_usd"]) if settings.get("stop_loss_usd") is not None else None),
        "cross_mode": bool(settings.get("cross_mode", False)),
        "ma_grad_exit": (float(settings["ma_grad_exit"]) if settings.get("ma_grad_exit") is not None else None),
        "ma_exit_period": (int(settings["ma_exit_period"]) if settings.get("ma_exit_period") is not None else None),
        "ma_exit_on": bool(settings.get("ma_exit_on", True)),
        "ma_dir_align_entry": bool(settings.get("ma_dir_align_entry", False)),
        "ma_dir_oppose_entry": bool(settings.get("ma_dir_oppose_entry", False)),
        "ma_diff_min": (float(settings["ma_diff_min"]) if settings.get("ma_diff_min") is not None else None),
        "ma_diff_exit_min": (float(settings["ma_diff_exit_min"]) if settings.get("ma_diff_exit_min") is not None else None),
        "ma_grad_flip_ticks": (int(settings["ma_grad_flip_ticks"]) if settings.get("ma_grad_flip_ticks") is not None else None),
        "ma_grad_flip_reentry_on": bool(settings.get("ma_grad_flip_reentry_on", False)),
        "ma_grad_flip_reentry_points": (int(settings["ma_grad_flip_reentry_points"]) if settings.get("ma_grad_flip_reentry_points") is not None else None),
        "ma3_ma1_exit_on": bool(settings.get("ma3_ma1_exit_on", False)),
        "ma3_ma1_exit_k": (int(settings["ma3_ma1_exit_k"]) if settings.get("ma3_ma1_exit_k") is not None else None),
        "child_trade_on": bool(settings.get("child_trade_on", False)),
        "child_profit_ticks": (int(settings["child_profit_ticks"]) if settings.get("child_profit_ticks") is not None else None),
        "child_profit_usd": (float(settings["child_profit_usd"]) if settings.get("child_profit_usd") is not None else None),
        "ma3_period": int(settings.get("ma3_period") or 20),
        "ma3_var_period": int(settings.get("ma3_var_period") or 20),
        "ma_flip_entry": bool(settings.get("ma_flip_entry", False)),
        "grad_avg_n": int(settings.get("grad_avg_n") or 50),
        "grad_sum_points": (int(settings["grad_sum_points"]) if settings.get("grad_sum_points") is not None else None),
        "grad_sum_threshold": (float(settings["grad_sum_threshold"]) if settings.get("grad_sum_threshold") is not None else None),
        "grad_sum_acc_on": bool(settings.get("grad_sum_acc_on", False)),
        "ma4_period": int(settings.get("ma4_period") or 20),
        "grad4_avg_n": int(settings.get("grad4_avg_n") or 50),
        "grad4_sum_points": (int(settings["grad4_sum_points"]) if settings.get("grad4_sum_points") is not None else None),
        "grad4_threshold": (float(settings["grad4_threshold"]) if settings.get("grad4_threshold") is not None else None),
        "grad_sum_delay_points": (int(settings["grad_sum_delay_points"]) if settings.get("grad_sum_delay_points") is not None else None),
        "grad_sum_delay_pct": (float(settings["grad_sum_delay_pct"]) if settings.get("grad_sum_delay_pct") is not None else None),
        "nocross_entry_on": bool(settings.get("nocross_entry_on", False)),
        "nocross_entry_ma3_ma2_ticks": (int(settings["nocross_entry_ma3_ma2_ticks"]) if settings.get("nocross_entry_ma3_ma2_ticks") is not None else None),
        "nocross_entry_ma3_ma1_ticks": (int(settings["nocross_entry_ma3_ma1_ticks"]) if settings.get("nocross_entry_ma3_ma1_ticks") is not None else None),
        "nocross_start_on": bool(settings.get("nocross_start_on", False)),
        "nocross_start_ma3_ma2_ticks": (int(settings["nocross_start_ma3_ma2_ticks"]) if settings.get("nocross_start_ma3_ma2_ticks") is not None else None),
        "nocross_start_ma3_ma1_ticks": (int(settings["nocross_start_ma3_ma1_ticks"]) if settings.get("nocross_start_ma3_ma1_ticks") is not None else None),
        "ma_exit_grad_min": (float(settings["ma_exit_grad_min"]) if settings.get("ma_exit_grad_min") is not None else None),
        "ma_exit_gate_on": bool(settings.get("ma_exit_gate_on", False)),
        "ma_exit_grad_lookback": (int(settings["ma_exit_grad_lookback"]) if settings.get("ma_exit_grad_lookback") is not None else None),
        "ma_grad_exit_on": bool(settings.get("ma_grad_exit_on", False)),
        "invert_direction": bool(settings.get("invert_direction", False)),
        "lot": float(settings.get("lot", 0.01)),
        "usd_per_price_unit_per_lot": float(settings.get("usd_per_price_unit_per_lot", 100.0)),
        "commission_round_turn_per_lot": float(settings.get("commission_round_turn_per_lot", 0.0)),
    }


def timeframe_matrix(ticks: list[Tick], *, seconds: int, **settings: Any) -> dict[str, Any]:
    _thr_cache: dict[tuple[Any, Any, Any], list[float | None]] = {}

    def _inject_thr(cfg: dict[str, Any]) -> dict[str, Any]:
        """Share one cfar_thresholds array per unique (window, guard, alpha) across
        the tick/speed/same streams; cross streams never need one (their CFAR is
        display-only, drawn on the client)."""
        if not cfg.get("cfar_trade_enabled") or cfg.get("cfar_thresholds") is not None or cfg.get("cross_mode"):
            return cfg
        key = (cfg.get("cfar_window"), cfg.get("cfar_guard"), cfg.get("cfar_alpha"))
        if key not in _thr_cache:
            _thr_cache[key] = compute_cfar_thresholds(
                ticks,
                window=50 if key[0] is None else int(key[0]),
                guard=5 if key[1] is None else int(key[1]),
                alpha=3.0 if key[2] is None else float(key[2]),
            )
        out = dict(cfg)
        out["cfar_thresholds"] = _thr_cache[key]
        return out

    settings = _inject_thr(settings)
    seam_reset_ts = settings.pop("seam_reset_ts", None) or []
    reset_ts = sorted({float(t) for t in seam_reset_ts})
    tick_enabled = bool(settings.pop("tick_enabled", True))
    speed_settings = settings.pop("speed_settings", None)
    same_settings = settings.pop("same_settings", None)
    cross_settings = settings.pop("cross_settings", None)
    cfar_settings = settings.pop("cfar_settings", None)
    candles = aggregate_ticks(ticks, seconds)
    if len(candles) < 16:
        raise ValueError("not enough complete candles: need at least 16 (14 prior bars plus a test candle)")
    variants: list[dict[str, Any]] = []
    cfar_tick_mode = bool(settings.get("cfar_trade_enabled"))
    if cfar_tick_mode:
        # Pure tick-second strategy: trade the raw quote stream once; the
        # candles below are display-only and no candle/window rule applies.
        def _run_stream_ticks(cfg: dict[str, Any]) -> dict[str, Any]:
            """Run one stream; at gap seams («تاریخ ۱ به تاریخ ۸») split the stream so
            every moving average / parameter restarts, while continuous seams (the
            Alpari break, Friday close → Monday open) keep history across the join."""
            kw = _tick_stream_kwargs(cfg)
            if not reset_ts:
                return replay_tick_stream(ticks, **kw, timeframe_seconds=seconds)
            segs: list[list[Tick]] = [[]]
            ridx = 0
            for tk in ticks:
                while ridx < len(reset_ts) and tk.ts >= reset_ts[ridx]:
                    if segs[-1]:
                        segs.append([])
                    ridx += 1
                segs[-1].append(tk)
            trades_all: list[dict[str, Any]] = []
            child_all: list[dict[str, Any]] = []
            seg_kw = {k: v for k, v in kw.items() if k != "cfar_thresholds"}
            for seg in segs:
                if not seg:
                    continue
                r = replay_tick_stream(seg, **seg_kw, timeframe_seconds=seconds)
                trades_all.extend(r["trades"])
                child_all.extend(r.get("child_trades") or [])
            trades_all.sort(key=lambda tr: float(tr.get("entry_ts") or 0.0))
            return {"trades": trades_all, "child_trades": child_all, "summary": _summary(trades_all)}

        streams: dict[str, Any] = {"tick": None, "speed": None, "same": None, "cross": None, "cfar": None}
        merged_trades: list[dict[str, Any]] = []
        merged_child_trades: list[dict[str, Any]] = []
        if tick_enabled:
            tick_result = _run_stream_ticks(settings)
            streams["tick"] = tick_result["summary"]
            merged_trades.extend({**trade, "stream": "tick"} for trade in tick_result["trades"])
        if speed_settings:
            speed_cfg = _inject_thr(dict(speed_settings))
            speed_result = _run_stream_ticks(speed_cfg)
            streams["speed"] = speed_result["summary"]
            merged_trades.extend({**trade, "stream": "speed"} for trade in speed_result["trades"])
        if same_settings:
            same_cfg = _inject_thr(dict(same_settings))
            same_result = _run_stream_ticks(same_cfg)
            streams["same"] = same_result["summary"]
            merged_trades.extend({**trade, "stream": "same"} for trade in same_result["trades"])
        if cross_settings:
            cross_cfg = _inject_thr(dict(cross_settings))
            cross_result = _run_stream_ticks(cross_cfg)
            streams["cross"] = cross_result["summary"]
            merged_trades.extend({**trade, "stream": "cross"} for trade in cross_result["trades"])
            merged_child_trades.extend({**trade, "stream": "cross"} for trade in cross_result.get("child_trades", []))
        if cfar_settings:
            # «معاملات CFAR»: همان مکانیکِ تقاطع MA1 و MA2 با گیت‌های جمعِ
            # متوسطِ گرادیانِ MA1 و MA4 و شرط‌های جهتِ گرادیان‌ها
            cfar_cfg = _inject_thr(dict(cfar_settings))
            cfar_result = _run_stream_ticks(cfar_cfg)
            streams["cfar"] = cfar_result["summary"]
            merged_trades.extend({**trade, "stream": "cfar"} for trade in cfar_result["trades"])
        merged_trades.sort(key=lambda trade: float(trade.get("entry_ts") or 0.0))
        for body_model in ("absolute", "range_ratio"):
            for stop_model in ("bar_extreme", "prior_atr"):
                variants.append({
                    "key": f"{body_model}__{stop_model}", "body_model": body_model,
                    "stop_model": stop_model,
                    "summary": streams["tick"] if streams["tick"] is not None else (streams["speed"] if streams["speed"] is not None else (streams["same"] if streams["same"] is not None else (streams["cross"] if streams["cross"] is not None else (streams["cfar"] or {})))),
                    "trades": merged_trades if not variants else [],
                    "child_trades": merged_child_trades if not variants else [],
                })
    else:
        for body_model in ("absolute", "range_ratio"):
            for stop_model in ("bar_extreme", "prior_atr"):
                result = replay_one_candle(
                    candles, body_model=body_model, stop_model=stop_model,
                    timeframe_seconds=seconds,
                    **{k: v for k, v in settings.items() if k not in ("invert_direction", "signal_source", "ma_dir_oppose_entry", "ma2_cfar_diff_min", "ma2_cfar_diff_max")},
                )
                variants.append({
                    "key": f"{body_model}__{stop_model}", "body_model": body_model,
                    "stop_model": stop_model, "summary": result["summary"], "trades": result["trades"],
                })
    out: dict[str, Any] = {
        "timeframe_seconds": seconds,
        "candles": [c.payload() for c in candles],
        "variants": variants,
        "cfar_tick_mode": cfar_tick_mode,
        "replay_settings": _jsonable_settings(settings),
    }
    if cfar_tick_mode:
        out["streams"] = streams
        out["replay_settings"]["tick_enabled"] = tick_enabled
        out["replay_settings"]["speed_settings"] = _jsonable_settings(speed_settings) if speed_settings else None
        out["replay_settings"]["same_settings"] = _jsonable_settings(same_settings) if same_settings else None
        out["replay_settings"]["cross_settings"] = _jsonable_settings(cross_settings) if cross_settings else None
        out["replay_settings"]["cfar_settings"] = _jsonable_settings(cfar_settings) if cfar_settings else None
        out["replay_settings"]["cfar_enabled"] = bool(cfar_settings)
    if settings.get("cfar_trade_enabled") and settings.get("cfar_thresholds") is not None:
        thr = settings["cfar_thresholds"]
        diffs: list[float] = []
        hours: set[int] = set()
        step = 1 if len(ticks) <= 300_000 else math.ceil(len(ticks) / 300_000)
        for tick, rv in zip(ticks[::step], thr[::step]):
            hours.add((int(tick.ts) // 3600) % 24)
            if rv is not None:
                diffs.append(abs((tick.bid + tick.ask) / 2.0 - rv))
        if diffs:
            diffs.sort()
            n = len(diffs)
            out["cfar_diag"] = {
                "max_abs_diff": diffs[-1],
                "p50_abs_diff": diffs[n // 2],
                "p95_abs_diff": diffs[min(n - 1, int(n * 0.95))],
                "hours": sorted(hours),
                "first_ts": ticks[0].ts,
                "last_ts": ticks[-1].ts,
            }
    return out


REPORT_VARIANTS: list[tuple[str, str]] = [
    ("absolute", "bar_extreme"),
    ("absolute", "prior_atr"),
    ("range_ratio", "bar_extreme"),
    ("range_ratio", "prior_atr"),
]


def _jsonable_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Copy settings for JSON echoes: window tuples -> plain lists."""
    out = dict(settings)
    out.pop("cfar_thresholds", None)
    windows = out.get("allowed_windows")
    if isinstance(windows, (list, tuple)):
        out["allowed_windows"] = [list(window) for window in windows]
    return out


def report_matrix(
    ticks: Sequence[Tick],
    *,
    timeframes: Sequence[str] = ("M1", "M5", "M15", "M30"),
    settings: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run the four body x stop variants per timeframe; one shared settings dict.

    Rows carry the replay summary (or an ``error`` string when a timeframe
    cannot be replayed). Used by both the CLI report and the in-app report so
    they print identical numbers. Body thresholds inside ``settings`` are
    ATR multiples, matching :func:`replay_one_candle`.
    """
    base = _with_cfar_thresholds(ticks, dict(settings or {}))
    rows: list[dict[str, Any]] = []
    if base.get("cfar_trade_enabled"):
        # tick-second strategy: identical trades on every timeframe row
        tick_result = replay_tick_stream(
            ticks,
            cfar_diff_threshold=float(base.get("cfar_diff_threshold") or 0),
            cfar_exit_diff_threshold=base.get("cfar_exit_diff_threshold"),
            cfar_window=int(base.get("cfar_window") or 50),
            cfar_guard=5 if base.get("cfar_guard") is None else int(base.get("cfar_guard")),
            cfar_alpha=float(base.get("cfar_alpha") or 3),
            cfar_thresholds=base.get("cfar_thresholds"),
            direction_lookback_ticks=int(base.get("direction_lookback_ticks") or 4),
            cfar_confirm_ticks=int(base.get("cfar_confirm_ticks") or 1),
            slope_mode=str(base.get("slope_mode") or "gradient"),
            ma_period=int(base.get("ma_period") or 20),
            signal_source=str(base.get("signal_source") or "price"),
            ma_grad_min=(float(base["ma_grad_min"]) if base.get("ma_grad_min") is not None else None),
            ma_grad_max=(float(base["ma_grad_max"]) if base.get("ma_grad_max") is not None else None),
            ma_cfar_max_diff=(float(base["ma_cfar_max_diff"]) if base.get("ma_cfar_max_diff") is not None else None),
            ma_grad_exit=(float(base["ma_grad_exit"]) if base.get("ma_grad_exit") is not None else None),
            ma_exit_period=(int(base["ma_exit_period"]) if base.get("ma_exit_period") is not None else None),
            ma_exit_on=bool(base.get("ma_exit_on", True)),
            ma_dir_align_entry=bool(base.get("ma_dir_align_entry", False)),
            ma_exit_grad_min=(float(base["ma_exit_grad_min"]) if base.get("ma_exit_grad_min") is not None else None),
            ma_exit_gate_on=bool(base.get("ma_exit_gate_on", False)),
            ma_exit_grad_lookback=(int(base["ma_exit_grad_lookback"]) if base.get("ma_exit_grad_lookback") is not None else None),
            ma_grad_exit_on=bool(base.get("ma_grad_exit_on", False)),
            lot=float(base.get("lot", 0.01)),
            usd_per_price_unit_per_lot=float(base.get("usd_per_price_unit_per_lot", 100.0)),
            commission_round_turn_per_lot=float(base.get("commission_round_turn_per_lot", 0.0)),
        )
        return [
            {"tf": tf, "body_model": body_model, "stop_model": stop_model, **tick_result["summary"]}
            for tf in timeframes
            for body_model, stop_model in REPORT_VARIANTS
        ]
    for tf in timeframes:
        if tf not in TIMEFRAMES:
            rows.append({"tf": tf, "error": f"unsupported timeframe {tf!r}"})
            continue
        try:
            candles = aggregate_ticks(ticks, TIMEFRAMES[tf])
        except ValueError as exc:
            rows.append({"tf": tf, "error": str(exc)})
            continue
        if len(candles) < 16:
            rows.append({"tf": tf, "error": f"not enough complete candles ({len(candles)}); need >= 16"})
            continue
        for body_model, stop_model in REPORT_VARIANTS:
            result = replay_one_candle(
                candles, body_model=body_model, stop_model=stop_model,
                timeframe_seconds=TIMEFRAMES[tf], **base,
            )
            rows.append({
                "tf": tf,
                "body_model": body_model,
                "stop_model": stop_model,
                **result["summary"],
            })
    return rows


def hour_range_rows(ticks: Sequence[Tick], *, top: int = 12) -> list[dict[str, Any]]:
    """M1 range by chart-clock hour: when do big candles actually happen."""
    if not ticks:
        return []
    m1 = aggregate_ticks(ticks, 60)
    buckets: dict[int, list[float]] = {}
    for candle in m1:
        ts = candle.ts
        if ts > 10_000_000_000:  # raw ts may be epoch ms; hour-of-day only
            ts /= 1000.0
        hour = int((ts % 86_400) // 3600)
        buckets.setdefault(hour, []).append(candle.high - candle.low)
    rows: list[dict[str, Any]] = []
    ranked = sorted(buckets.items(), key=lambda kv: -sum(kv[1]) / len(kv[1]))
    for hour, ranges in ranked[:top]:
        ranges.sort()
        rows.append({
            "hour": hour,
            "n": len(ranges),
            "avg_range": sum(ranges) / len(ranges),
            "p90_range": ranges[int(len(ranges) * 0.9)],
        })
    return rows


OPTIMIZABLE_PARAMS: frozenset[str] = frozenset({
    "body_threshold", "min_body", "body_ratio", "stop_buffer", "atr_multiple",
    "speed_filter_enabled", "minimum_speed", "speed_lookback_ticks", "speed_window_seconds",
    "max_entry_pct", "confirm_ticks", "min_entry_delay_seconds",
})


def _optimize_objective(row: dict[str, Any], objective: str) -> float:
    if objective == "net":
        return float(row.get("net_usd") or 0.0)
    if objective == "two_r":
        return float(row.get("at_least_2r_count") or 0)
    pf = row.get("profit_factor")
    if pf == "infinite":
        return math.inf
    if isinstance(pf, (int, float)):
        return float(pf)
    return math.inf if float(row.get("net_usd") or 0.0) > 0 else -1.0


def _optimize_key(variant: tuple[str, str], s: dict[str, Any]) -> tuple[Any, ...]:
    """Effective-settings key: drop parameters a variant cannot observe, so
    equivalent combos are replayed only once."""
    body_model, stop_model = variant
    if body_model == "absolute":
        trigger: tuple[Any, ...] = ("abs", s.get("body_threshold"))
    else:
        trigger = ("rr", s.get("min_body"), s.get("body_ratio"))
    if s.get("speed_filter_enabled"):
        speed: tuple[Any, ...] = (
            "on", s.get("speed_lookback_ticks"), s.get("minimum_speed"), s.get("speed_window_seconds"),
        )
    else:
        speed = ("off",)
    if stop_model == "bar_extreme":
        stop: tuple[Any, ...] = ("be", s.get("stop_buffer"))
    else:
        stop = ("pa", s.get("atr_multiple"))
    allowed = s.get("allowed_windows")
    if isinstance(allowed, (list, tuple)) and allowed:
        allowed_key = tuple(sorted(tuple(window) for window in allowed))
    else:
        allowed_key = None
    return (
        variant, trigger, speed, stop, allowed_key,
        s.get("max_entry_pct", 100.0), s.get("confirm_ticks", 0),
        s.get("min_entry_delay_seconds", 0.0),
        s.get("lot"), s.get("usd_per_price_unit_per_lot"), s.get("commission_round_turn_per_lot"),
    )


def optimize_settings(
    ticks: Sequence[Tick],
    *,
    timeframes: Sequence[str] = ("M1",),
    grid: dict[str, list[Any]],
    base: dict[str, Any] | None = None,
    objective: str = "net",
    min_trades: int = 0,
    min_days: int = 0,
    top: int = 50,
    max_replays: int = 800,
    time_budget_seconds: float | None = None,
) -> dict[str, Any]:
    """Grid-search the ticked parameters; returns rows ranked by objective.

    ``grid`` maps parameter name -> list of candidate values (cartesian
    product). Equivalent combos (parameters a variant cannot observe, e.g.
    body_ratio for the absolute model, or speed values while the speed filter
    is off) are replayed once and reused. ``base`` holds the fixed settings
    (lot, contract, allowed_hours, ...). One row per (timeframe, variant).
    """
    if objective not in {"net", "pf", "two_r"}:
        raise ValueError("objective must be one of: net, pf, two_r")
    if not grid:
        raise ValueError("grid must contain at least one parameter")
    unknown = [name for name in grid if name not in OPTIMIZABLE_PARAMS]
    if unknown:
        raise ValueError(f"unknown optimizable parameters: {', '.join(sorted(unknown))}")
    for name, values in grid.items():
        if not isinstance(values, list) or not values:
            raise ValueError(f"grid[{name}] must be a non-empty list of values")
        if name == "speed_filter_enabled":
            if any(not isinstance(value, bool) for value in values):
                raise ValueError("grid[speed_filter_enabled] values must be true/false")
        elif name in {"speed_lookback_ticks", "confirm_ticks"}:
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not float(value).is_integer()
                for value in values
            ):
                raise ValueError(f"grid[{name}] values must be integers")
            grid[name] = [int(value) for value in values]
        elif any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            raise ValueError(f"grid[{name}] values must be numbers")
        else:
            grid[name] = [float(value) for value in values]
    if min_trades < 0 or min_days < 0 or top < 1:
        raise ValueError("min_trades and min_days must be >= 0; top must be >= 1")

    names = list(grid)
    combos: list[dict[str, Any]] = []
    for values in itertools.product(*(grid[name] for name in names)):
        combos.append(dict(zip(names, values)))
    if len(combos) * len(timeframes) > 1000:
        raise ValueError(
            f"grid too large: {len(combos)} combos x {len(timeframes)} timeframe(s) > 1000; "
            "reduce the number of ticked parameters or values"
        )
    # Deterministic pseudo-random order (stable crc32, not Python's salted hash):
    # when a time budget cuts the run short, the tested subset is a reproducible
    # sample of the whole grid instead of its systematic first slice.
    combos.sort(key=lambda combo: zlib.crc32(json.dumps(combo, sort_keys=True).encode("utf-8")))

    settings_base = _with_cfar_thresholds(ticks, dict(base or {}))
    objective_name = objective
    started = time.monotonic()
    rows: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    seen: set[tuple[Any, ...]] = set()
    executed = 0
    tested_combos = 0
    partial = False
    for tf in timeframes:
        if tf not in TIMEFRAMES:
            errors.append({"tf": tf, "error": f"unsupported timeframe {tf!r}"})
            continue
        try:
            candles = aggregate_ticks(ticks, TIMEFRAMES[tf])
        except ValueError as exc:
            errors.append({"tf": tf, "error": str(exc)})
            continue
        if len(candles) < 16:
            errors.append({"tf": tf, "error": f"not enough complete candles ({len(candles)}); need >= 16"})
            continue
        for combo in combos:
            if time_budget_seconds is not None and time.monotonic() - started >= time_budget_seconds:
                partial = True
                break
            tested_combos += 1
            settings = {**settings_base, **combo}
            for variant in REPORT_VARIANTS:
                key = _optimize_key(variant, settings)
                if key in seen:
                    continue
                if executed >= max_replays:
                    raise ValueError(
                        f"replay budget exhausted ({max_replays}); reduce the grid size"
                    )
                seen.add(key)
                executed += 1
                result = replay_one_candle(
                    candles, body_model=variant[0], stop_model=variant[1],
                    timeframe_seconds=TIMEFRAMES[tf], **settings,
                )
                summary = result["summary"]
                rows.append({
                    "tf": tf,
                    "body_model": variant[0],
                    "stop_model": variant[1],
                    "params": {name: combo[name] for name in names},
                    **summary,
                })
        if partial:
            break
    ranked = sorted(
        (
            row for row in rows
            if int(row.get("trades") or 0) >= min_trades
            and int(row.get("days_with_trades") or 0) >= min_days
        ),
        key=lambda row: (_optimize_objective(row, objective_name), int(row.get("trades") or 0)),
        reverse=True,
    )
    return {
        "objective": objective,
        "min_trades": min_trades,
        "min_days": min_days,
        "combos": len(combos),
        "tested_combos": tested_combos,
        "partial": partial,
        "unique_replays": executed,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "timeframes": list(timeframes),
        "errors": errors,
        "rows": ranked[:top],
        "matched": len(ranked),
    }
