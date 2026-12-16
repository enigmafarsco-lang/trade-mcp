"""Replay the LIVE engine over a window of saved M1 bars — read-only.

The question this answers, in the operator's words (2026-12-11): *if the engine
had been running for the last N hours, on the data that is already on disk,
would it have traded — and where?*

It is the same `ChampionsPaperEngine` the live trader runs, with the same layout
(candles + bad-hour buckets) and the same bad-hour veto, fed the saved M1 bars one
by one exactly like `LiveTrader.feed_m1_bar` does. Nothing is written to MT5:
the engine opens/closes virtual positions only, and this module never imports the
bridge to trade.

Where the bars come from, in order:
  1. the saved M1 CSV export  (``<SYMBOL>_m1_*.csv`` in MQL5/Files)  — written by
     the EA's own ``rates`` answer, so it can fill a gap in the export;
  2. if there is no CSV, the EA's own M1 history (``rates`` over the bridge);
  3. if there are saved tick files (``<SYMBOL>*tick*.csv/jsonl``), they are
     aggregated into M1 bid bars exactly like ``load_ticks_any`` does.

Saying "I could not" is allowed; saying "no trades" when there was no data is not.
"""

from __future__ import annotations

import csv
import glob
import gzip
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

ROOT = Path(__file__).resolve().parents[2]
CHAMPIONS = ROOT / "champions-offline"
_SCRIPTS = CHAMPIONS / "scripts"
_UPGRADE = CHAMPIONS / "research" / "champions_upgrade"

import sys  # noqa: E402

for _p in (str(_SCRIPTS), str(_UPGRADE), str(ROOT / "src")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_CLT = None            # champions_live_trader, imported on first use
_ROT = None            # run_offline_test (the project's CSV/tick parsers)
_TRADER_CLS = None     # the read-only subclass of the live trader


def _champions():
    """Import the live trader's modules WITHOUT losing this package.

    ``champions_offline_report`` (pulled in by ``champions_live_trader``)
    deletes every ``trade_mcp.*`` entry from ``sys.modules`` on purpose, to
    escape a research snapshot that shadows the real package. Run from inside
    ``trade_mcp.tape_replay`` that deletion aborts this very import with
    ``KeyError: 'trade_mcp.tape_replay'`` — so it happens lazily, and the real
    modules are put back afterwards, keeping every already-imported
    ``trade_mcp`` module the same object it was.
    """
    global _CLT, _ROT
    if _CLT is None:
        saved = {k: v for k, v in list(sys.modules.items())
                 if k == "trade_mcp" or k.startswith("trade_mcp.")}
        import champions_live_trader as clt
        import run_offline_test as rot
        sys.modules.update(saved)
        _CLT, _ROT = clt, rot
    return _CLT, _ROT


# ------------------------------------------------------------------ data in --
_FAST_TS = ("%Y.%m.%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M",
            "%Y-%m-%d %H:%M")


def _parse_ts(value: str) -> float | None:
    """UTC epoch for a bar/tick stamp; the project's parser for the odd ones.

    A fast path for the formats MetaTrader and the exporter actually write:
    a 2 M-row export spends ~3 s inside ``strptime`` otherwise.
    """
    s = str(value).strip()
    if len(s) >= 16 and s[4] in ".-/":
        cand = s.replace("T", " ").rstrip("Z")
        cand = cand.split("+")[0].strip()
        for fmt in _FAST_TS:
            try:
                d = datetime.strptime(cand, fmt)
            except ValueError:
                continue
            return d.replace(tzinfo=timezone.utc).timestamp()
    try:
        return _champions()[1]._parse_ts(value)     # noqa: SLF001 - shared parser
    except Exception:                              # noqa: BLE001
        return None


def _open_text(path: Path):
    return gzip.open(path, "rt") if str(path).endswith(".gz") else open(
        path, "r", encoding="utf-8-sig")


def read_m1_csv(path: Path, *, tail_minutes: float = 0,
                tail_bytes: int = 0) -> list[list[float]]:
    """M1 bars ``[ts,o,h,l,c,vol]`` from a MetaTrader / ExportSymbolsM1 CSV.

    Separators, headers and MetaTrader's angle-bracket headers are all accepted
    by the project's one loader, so a file written by the EA and a file written
    by the exporter cannot disagree here.

    ``tail_minutes``/``tail_bytes``: read only the end of a long export. Their
    XAU file is 2 M rows / 120 MB and a full parse takes ~a minute — twice, if
    the window and the anchor each read it. The window only ever needs the tail,
    and the tail is read *backwards* from the file end, so nothing is guessed:
    start/end are still the real first/last bar of what was read.
    """
    stats: dict[str, Any] = {}
    body = None
    if tail_minutes:
        # Grow the read from the file's end until the slice reaches back past
        # the window; a printed cap keeps 120 MB files at a few seconds.
        size = 0
        try:
            size = path.stat().st_size
        except OSError:
            pass
        # Start small (usually the whole window + warm-up is inside) and double.
        chunk = max(4, int(tail_bytes / (1024 * 1024))) * 1024 * 1024
        ceiling = max(4 * 1024 * 1024, min(size or chunk, 256 * 1024 * 1024))
        while chunk <= ceiling:
            body = _tail_slice(_tail_lines(path, chunk), tail_minutes)
            if body is not None and not body.get("too_short"):
                break
            if body is not None and chunk >= size > 0:
                break                     # the whole file is short: keep it
            body = None
            if chunk >= size > 0:
                break                     # the whole file was read: use it as is
            chunk *= 2

    def _columns(rows: list[list[str]]) -> tuple[list[str], list[list[str]]]:
        h = [str(c).strip().strip("<>").strip('"').lower() for c in rows[0]]
        is_head = "open" in h and "close" in h
        hdr = h if is_head else ["date", "time", "open", "high", "low", "close",
                                 "tick_volume", "vol", "spread"][:len(rows[0])]
        return hdr, (rows[1:] if is_head else rows)

    names, data = ([], [])
    if body is None:
        with _open_text(path) as fh:
            delim = _champions()[1]._sniff_delim(fh.read(4096))   # noqa: SLF001
        with _open_text(path) as fh:
            rows = list(csv.reader(fh, delimiter=delim))
        rows = [r for r in rows if r and any(str(c).strip() for c in r)]
        if not rows:
            return []
        names, data = _columns(rows)
    else:
        # The sliced read keeps whichever line came first in the chunk; the
        # column layout must come from the file's own header, or the volume
        # column would be read off by one.
        with _open_text(path) as fh:
            first = list(csv.reader([fh.readline()], delimiter=body["delim"]))
        layout, _ = _columns(first or body["rows"][:1])
        raw = list(body["rows"])
        if raw and "open" in [str(c).strip().strip("<>").strip('"').lower()
                              for c in raw[0]]:
            raw = raw[1:]                 # the chunk carried the header too
        names, data, stats = layout, raw, body["stats"]
        if not data:
            return []
    idx = {n: i for i, n in enumerate(names)}

    def pick(*opts: str) -> int | None:
        for name in opts:
            if name in idx:
                return idx[name]
        return None

    t_one = pick("time_utc", "datetime", "timestamp")
    d_col, t_col = pick("date"), pick("time")
    o, h, l, c = pick("open"), pick("high"), pick("low"), pick("close")
    v = pick("tick_volume", "volume", "vol")
    if None in (o, h, l, c):
        raise ValueError(f"no OHLC columns in {path.name}")
    if t_one is None and (d_col is None or t_col is None):
        raise ValueError(f"no time column in {path.name}")
    bars: list[list[float]] = []
    for row in data:
        try:
            if t_one is not None:
                ts = _parse_ts(str(row[t_one]))
            else:
                ts = _parse_ts(f"{row[d_col]} {row[t_col]}")
            if ts is None:
                continue
            bars.append([float(int(ts)), float(row[o]), float(row[h]),
                         float(row[l]), float(row[c]),
                         float(row[v]) if v is not None and str(row[v]).strip() else 0.0])
        except (ValueError, IndexError):
            continue
    out = _dedupe(bars)
    if stats:
        stats["lines_in_file"] = _count_lines(path)
        _TAIL_STATS[id(out)] = stats
    return out


def _count_lines(path: Path) -> int:
    """Rows in the file (a byte count of newlines: 120 MB in ~0.1 s)."""
    try:
        with open(path, "rb") as fh:
            return sum(chunk.count(b"\n") for chunk in iter(
                lambda: fh.read(4 << 20), b""))
    except OSError:
        return 0


def tail_stats(bars: list[list[float]]) -> dict[str, Any]:
    """How much of the file the last ``read_m1_csv`` actually read, if it sliced."""
    return _TAIL_STATS.pop(id(bars), {})


_TAIL_STATS: dict[int, dict[str, Any]] = {}


def _tail_lines(path: Path, tail_bytes: int) -> list[str]:
    """The last ``tail_bytes`` of a text file, whole lines, forward order."""
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rb") as fh:                          # type: ignore[arg-type]
        if str(path).endswith(".gz"):                       # a gz tail is not seekable
            text = fh.read().decode("utf-8-sig", "replace")
            return text.splitlines()[-max(1, tail_bytes // 80):]
        fh.seek(0, 2)
        size = fh.tell()
        start = max(0, size - int(tail_bytes))
        fh.seek(start)
        text = fh.read().decode("utf-8-sig", "replace")
    lines = text.splitlines()
    if start > 0 and lines:
        lines = lines[1:]              # the first line was cut mid-row
    return lines


def _tail_slice(lines: list[str], tail_minutes: float) -> dict[str, Any] | None:
    """Rows from before the window to the end of the file, and nothing earlier.

    Walks backwards and stops once a row is comfortably older than the window
    (90 min of slack, so a hole in the data cannot cut the window short), so the
    parse covers the window instead of the decade. None = the file is small
    enough that the full read is the honest answer.
    """
    if len(lines) < 4:
        return None
    head_sample = "\n".join(lines[:2])
    delim = _champions()[1]._sniff_delim(head_sample)     # noqa: SLF001
    rows = [r for r in csv.reader(lines, delimiter=delim) if r]
    if not rows:
        return None
    # A column count that changes mid-file means the chunk began inside a line
    # (or the file mixes layouts): only the full read can be trusted there.
    if len({len(r) for r in rows}) != 1:
        return None
    head = [str(c).strip().strip("<>").strip('"').lower() for c in rows[0]]
    has_header = "open" in head and "close" in head
    if not has_header:
        # no header line: MetaTrader's own column order, decided by the loader
        head = ["date", "time", "open", "high", "low", "close",
                "tick_volume", "vol", "spread"][:len(rows[0])]
    data = rows[1:] if has_header else rows
    if not data:
        return None
    t_one = next((i for i, n in enumerate(head)
                  if n in ("time_utc", "datetime", "timestamp")), None)
    if t_one is not None:
        def stamp(r: list[str]) -> str:
            return str(r[t_one])
    elif "date" in head and "time" in head:
        d_col, t_col = head.index("date"), head.index("time")

        def stamp(r: list[str]) -> str:
            return f"{r[d_col]} {r[t_col]}"
    else:
        return None                       # unknown layout: the full read decides

    limit = int(float(tail_minutes)) + 60 + 90        # window + one bar + slack
    try:
        last = _parse_ts(stamp(data[-1]))
    except (ValueError, IndexError):
        return None
    if last is None:
        return None
    edge = last - limit * 60

    def ts_at(i: int) -> float | None:
        try:
            return _parse_ts(stamp(data[i]))
        except (ValueError, IndexError):
            return None

    # Walk back a day at a time (an M1 file holds 1440 rows a day) until a row
    # is older than the window, then bisect for the exact edge: ~40 stamp
    # parses instead of one per row.
    hi = len(data) - 1
    found = False
    lo = 0
    while hi > 0:
        lo = max(0, hi - 1440)
        ts = ts_at(lo)
        if ts is not None and ts < edge:
            found = True
            break
        if ts is None:
            return None                   # unparsable rows: let the full read decide
        hi = lo
    if not found:
        if len(data) > 200_000:
            return None                   # walked to the top: the full read decides
        keep_from = 0                     # small chunk: keep it all, the caller grows
    else:
        # data[lo] is too old, data[hi] (and everything after) is inside:
        # first row that is not too old
        while lo < hi:
            mid = (lo + hi) // 2
            ts = ts_at(mid)
            if ts is not None and ts < edge:
                lo = mid + 1
            else:
                hi = mid
        keep_from = lo
    if keep_from <= 0 and len(data) > 200_000:
        return None
    kept = data[keep_from:]
    # If the slice needed almost the whole chunk, the chunk itself was too
    # small: the caller must grow it, or the window would be silently cut.
    if len(kept) > len(data) // 2:
        return {"delim": delim, "rows": rows, "too_short": True,
                "stats": {"rows_in_file": len(data), "rows_read": len(kept),
                          "skipped": 0}}
    out_rows = ([rows[0]] if has_header else []) + kept
    return {"delim": delim, "rows": out_rows,
            "stats": {"rows_in_file": len(data), "rows_read": len(kept),
                      "skipped": len(data) - len(kept)}}


def _dedupe(bars: Iterable[list[float]]) -> list[list[float]]:
    """Sorted by time, one bar per minute (a file can hold a re-exported tail)."""
    by_ts: dict[int, list[float]] = {}
    for b in bars:
        by_ts[int(b[0])] = b
    return [by_ts[k] for k in sorted(by_ts)]


def _layout_of(first_line: str, delim: str) -> tuple[list[str], Any] | None:
    """Column names and a row->stamp function for one layout line."""
    try:
        cells = next(csv.reader([first_line], delimiter=delim))
    except (csv.Error, StopIteration):
        return None
    head = [str(c).strip().strip("<>").strip('"').lower() for c in cells]
    if "open" in head and "close" in head:
        names = head
    else:
        names = ["date", "time", "open", "high", "low", "close",
                 "tick_volume", "vol", "spread"][:len(cells)]
    if "time_utc" in names or "datetime" in names or "timestamp" in names:
        i = next(names.index(n) for n in ("time_utc", "datetime", "timestamp")
                 if n in names)
        return names, (lambda r, i=i: str(r[i]))
    if "date" in names and "time" in names:
        d, t = names.index("date"), names.index("time")
        return names, (lambda r, d=d, t=t: f"{r[d]} {r[t]}")
    return None


def last_bar_ts(path: Path) -> float:
    """The last usable bar time in a saved M1 export (0 = none to be found).

    Reads the file's tail only: this is what decides which export is *the* one,
    so it must not cost a full parse of a 120 MB file.
    """
    try:
        lines = _tail_lines(path, 256 << 10)
    except OSError:
        return 0.0
    if not lines:
        return 0.0
    try:
        with _open_text(path) as fh:
            first = fh.readline()
    except OSError:
        return 0.0
    delim = _champions()[1]._sniff_delim(lines[0] + "\n" +
                                         (lines[1] if len(lines) > 1 else ""))
    layout = _layout_of(first.strip() or lines[0], delim)
    if layout is None:
        return 0.0
    _names, stamp = layout
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            row = next(csv.reader([line], delimiter=delim))
            ts = _parse_ts(stamp(row))
        except (csv.Error, StopIteration, ValueError, IndexError):
            continue
        if ts:
            return float(ts)
    return 0.0


def csv_candidates(files_dir: Path, symbol: str) -> list[Path]:
    """The exporter's files for this symbol, newest first (plus ``.gz``).

    The operator's two suffixes are both matched (``SYM_m1_*.csv`` and
    ``SYM_*fresh.csv``): on 2026-12-12 the dialog's suffix was set to
    ``_fresh.csv`` and the export landed as ``SYM_fresh.csv``, which the old
    pattern (``SYM_m1_*``) could never see — the report then printed "no saved
    M1 file" while the fresh file sat in the folder.
    """
    out: list[Path] = []
    for pat in (f"{symbol}_m1_*.csv", f"{symbol}_M1*.csv", f"{symbol}*M1*.csv",
                f"{symbol}_m1_*.csv.gz", f"{symbol}_*fresh*.csv",
                f"{symbol}_*fresh*.csv.gz"):
        out.extend(Path(p) for p in glob.glob(str(Path(files_dir) / pat)))
    seen, uniq = set(), []
    for p in sorted(out, key=lambda q: q.stat().st_mtime, reverse=True):
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def newest_saved_bar(files_dir: str | Path, symbol: str) -> tuple[Path | None, float]:
    """The saved export that reaches furthest into the present, and its last bar.

    By content, not by mtime: on the operator's disk a stale
    ``SYM_m1_2024_2026.csv`` can be written *after* ``..._fresh.csv`` and then
    sorts first, and the whole report would be about 2024.
    """
    best: Path | None = None
    best_ts = 0.0
    for path in csv_candidates(Path(files_dir), symbol):
        ts = last_bar_ts(path)
        if ts > best_ts:
            best, best_ts = path, ts
    # Prefer a human-readable export over the exporter's numeric one when both
    # hold the same newest bar: SYM_fresh.csv over SYM_fresh1112.csv.
    if best is not None:
        for path in csv_candidates(Path(files_dir), symbol):
            if (path != best and path.suffix == ".csv"
                    and not re.search(r"\d{4}\.csv$", path.name)
                    and abs(last_bar_ts(path) - best_ts) < 60):
                best = path
                break
    return best, best_ts


def tick_candidates(files_dir: Path, symbol: str) -> list[Path]:
    out: list[Path] = []
    # files: an explicit tick export; logs: the recorder's own names
    # (logs/s1_ticks_<SYMBOL>_<stamp>.jsonl).
    for pat in (f"{symbol}*tick*.csv", f"{symbol}*tick*.jsonl",
                f"{symbol}*tick*.csv.gz", f"{symbol}*TICK*",
                f"*ticks*{symbol}*.jsonl", f"*ticks*{symbol.lower()}*.jsonl",
                f"s1_ticks_{symbol}*.jsonl"):
        out.extend(Path(p) for p in glob.glob(str(Path(files_dir) / pat)))
    # Newest by content, not by mtime: an old file copied around keeps a fresh
    # timestamp and would be replayed as if it were today's ticks.
    uniq = {p for p in out if p.is_file()}
    return sorted(uniq, key=lambda q: (_file_last_ts(q), q.stat().st_mtime),
                  reverse=True)


def _file_last_ts(path: Path) -> float:
    """Last stamp in a saved tick file, cheaply (the tail, never the whole file)."""
    try:
        with _open_text(path) as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 64 * 1024))
            tail = fh.read()
    except (OSError, ValueError):
        return 0.0
    best = 0.0
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if not line:
            continue
        if line.startswith("{"):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = row.get("time", row.get("ts", row.get("timestamp",
                                                      row.get("time_utc"))))
        else:
            t = line.split(",")[0]
        ts = _parse_ts(t) if t is not None else None
        if ts:
            best = float(ts)
            break
    return best


# --------------------------------------------------------------- the replay --
class Tape:
    """Bars for one symbol, plus where each piece came from."""

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.bars: list[list[float]] = []
        self.source = ""
        self.files: list[str] = []
        self.notes: list[str] = []

    @property
    def first_utc(self) -> str | None:
        return _utc(self.bars[0][0]) if self.bars else None

    @property
    def last_utc(self) -> str | None:
        return _utc(self.bars[-1][0]) if self.bars else None


def _utc(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


def _now_ts() -> float:
    return time.time()


def load_tape(files_dir: str | Path, symbol: str, *,
              hours: float = 12.0, warmup_days: float = 21.0,
              rates_fn: Callable[[int], list] | None = None,
              now_fn: Callable[[], float] = _now_ts,
              source: str = "",
              server_offset: float | None = None) -> Tape:
    """Bars covering [now-hours-warmup, now] for ``symbol``.

    ``rates_fn(count)`` is the bridge's M1 history (the EA answers it), used only
    when no saved file has this symbol. It is a callable, not a client, so a test
    can hand over a list and nothing can trade by accident.
    """
    files_dir = Path(files_dir)
    tape = Tape(symbol=symbol)
    need_from = now_fn() - (hours + warmup_days * 24.0) * 3600.0
    if server_offset is None:
        server_offset = _server_offset_of(files_dir)
        if server_offset:
            tape.notes.append(
                f"the EA's M1 tail is broker server time: shifted by "
                f"-{int(server_offset)}s so it sits on the same UTC clock as "
                f"the saved export")

    # The window + warm-up, in minutes: a 2 M-row export is read from its end,
    # not from 2024 (their XAU file: ~a minute per full parse).
    slab = int((hours + warmup_days * 24.0) * 60) + 60 * 24
    # where the tail read starts (it doubles until the window is covered)
    tail_bytes = 8 << 20
    stale: list[str] = []
    chosen, _chosen_last = newest_saved_bar(files_dir, symbol)
    for path in csv_candidates(files_dir, symbol):
        # Only the export that reaches closest to now is the tape. A file beside
        # it (a stale half-finished export, an old year) is not read into it: a
        # single 2024 row would drag "the data starts in 2024" into a report
        # about yesterday. Its name is printed instead.
        if chosen is None or path != chosen:
            stale.append(path.name)
            continue
        try:
            bars = read_m1_csv(path, tail_minutes=slab, tail_bytes=tail_bytes)
        except (OSError, ValueError) as exc:
            tape.notes.append(f"{path.name}: {exc}")
            continue
        stats = tail_stats(bars)
        if not bars:
            head = ""
            try:
                with _open_text(path) as fh:
                    head = fh.readline().strip()[:120]
            except OSError:
                pass
            tape.notes.append(f"{path.name}: no parsable M1 rows "
                              f"(first line: {head or 'empty file'})")
            continue
        tape.files.append(str(path))
        tape.bars = _dedupe(list(tape.bars) + bars)
        if not tape.source:
            tape.source = "saved M1 CSV"
        if stats.get("skipped"):
            total = stats.get("lines_in_file") or 0
            tape.notes.append(
                f"{path.name}: {total:,} rows in the file, read the last "
                f"{stats['rows_read']:,} — everything older is before the "
                f"window + warm-up, so it cannot change the replay")
        if tape.bars and tape.bars[-1][0] >= now_fn() - 2 * 3600:
            continue        # this file already reaches "now": the rest are stale
    if stale:
        tape.notes.append(
            f"older export(s) beside the newest file were not read: "
            f"{', '.join(stale)}")
    if tape.bars:
        tape.notes.append(
            f"{len(tape.bars):,} M1 bars on the tape, {_utc(tape.bars[0][0])}Z .. "
            f"{_utc(tape.bars[-1][0])}Z, last bar "
            f"{_age(max(0.0, time.time() - tape.bars[-1][0]))} old")
        if tape.bars[0][0] > need_from + 86400:
            tape.notes.append(
                f"the tape starts at {_utc(tape.bars[0][0])}Z: shorter than the "
                f"{hours:g}h window + {warmup_days:g}d warm-up")

    # Ask the EA for the tail whenever the saved file stops before "now": the
    # exporter runs when a human runs it, so the last hours are usually missing.
    stale = not tape.bars or tape.bars[-1][0] < now_fn() - 10 * 60
    if stale:
        note_before = len(tape.notes)
        # ``rates_fn`` is optional and is None on an offline run (the CLI on
        # saved data). None is not an EA that failed: calling it produced
        # "EA rates() failed: TypeError: 'NoneType' object is not callable" on
        # the operator's machine, which said the opposite of the truth.
        ea = rates_fn if callable(rates_fn) else None
        if not tape.bars and ea is None:
            tape.notes.append(
                f"no saved M1 file for {symbol} in {files_dir} — expected "
                f"{symbol}_m1_*.csv / {symbol}_*fresh.csv (gz too), or a saved "
                f"tick file ({symbol}*tick*.csv / s1_ticks_{symbol}*.jsonl)")
        elif ea is None:
            gap = int(max(0.0, now_fn() - tape.bars[-1][0])) // 60
            tape.notes.append(
                f"the saved bars stop {gap} min before the window end and this "
                f"offline run has no EA to ask for the tail: the window is "
                f"replayed on the saved bars alone, nothing is downloaded")
        else:
            # Ask for the whole distance back to the saved file, not just the
            # window: a file that stops 4 days ago leaves a hole, and a hole
            # shortens the H1 Donchian look-back (the engine takes the last 51
            # H1 bars, so 24 bars give a different channel than 51). That made
            # the 2026-12-16 replay invent a BTC breakout the live engine —
            # which had the full look-back — never saw.
            have_last = tape.bars[-1][0] if tape.bars else 0.0
            want = int((now_fn() - have_last) / 60.0) + int((hours + 8) * 60) + 600
            count = int(max(600, min(20000, want)))
            try:
                rows = ea(count)
            except Exception as exc:  # noqa: BLE001
                tape.notes.append(f"EA rates() failed: {type(exc).__name__}: {exc}")
                rows = []
            bars = _rates_to_bars(rows, server_offset)
            if bars and len(bars) < count:
                tape.notes.append(
                    f"the EA returned {len(bars)} of the {count} M1 bars asked "
                    f"for (its InpMaxRatesCount cap is 5000 per request, and "
                    f"rates cannot page backwards): the tape reaches back only "
                    f"to {_utc(bars[0][0])}Z, so anything older is missing")
            if bars:
                have_last = tape.bars[-1][0] if tape.bars else 0
                filled = [b for b in bars if b[0] > have_last]
                if filled:
                    tape.bars = _dedupe(list(tape.bars) + filled)
                    tape.notes.append(
                        f"EA filled {len(filled)} M1 bars after the file's last "
                        f"bar ({_utc(have_last)}Z -> {_utc(tape.bars[-1][0])}Z)")
                    if not server_offset:
                        tape.notes.append(
                            "no broker offset was found (status.json missing or "
                            "has no server_offset_seconds): the EA tail is kept "
                            "in broker server time, so it may sit hours away "
                            "from the saved export's UTC bars")
                tape.source = (f"{tape.source} + EA M1 history" if tape.source
                               else "EA M1 history (rates)")

    if not tape.bars and not source:
        dropped: list[str] = []
        for path in tick_candidates(files_dir, symbol):
            try:
                bars, _spreads, meta = _champions()[1].load_ticks_any(path)
            except Exception as exc:                # noqa: BLE001
                dropped.append(f"{path.name}: {exc}")
                continue
            if bars:
                tape.files.append(str(path))
                tape.bars = _dedupe(list(tape.bars) + [[float(int(b[0])), *b[1:]]
                                                       for b in bars])
                tape.source = f"saved ticks ({meta.get('source', '')})".strip()
                # the "no saved M1 file" note is wrong now that ticks are here
                del tape.notes[note_before:]
                tape.notes.append(f"no M1 export for {symbol}; bars built from "
                                  f"{path.name}")
                break
        if not tape.bars and dropped:
            # One line for the whole pile: a folder with 40 old tick files must
            # not push the real reason off the screen.
            tape.notes.append(f"{len(dropped)} saved tick file(s) could not be "
                              f"read either ({dropped[0]}); the reason below is "
                              f"missing data, not the engine")
    else:
        extra = tick_candidates(files_dir, symbol)
        if extra:
            tape.notes.append(
                f"{len(extra)} saved tick file(s) found but not needed: the M1 "
                f"bars already cover the window ({tape.source})")

    while tape.notes and not tape.notes[-1]:
        tape.notes.pop()
    return tape


def _rates_to_bars(rows: Iterable[dict], server_offset: float = 0.0) -> list[list[float]]:
    """EA ``rates`` rows -> bars, on the SAME clock as the saved CSV.

    ``MqlRates.time`` is broker *server* time, while the exporter writes
    ``time - server_offset_seconds`` (see ``ExportSymbolsM1.mq5``). Feeding the
    raw server epoch made the EA tail sit +2 h ahead of the CSV (this account),
    which both truncated the window (``b[0] <= now``) and shifted every session
    bucket — so a replay could veto an hour the live engine never vetoed.
    """
    bars: list[list[float]] = []
    for r in rows or []:
        try:
            bars.append([int(round(float(r["time"]) - float(server_offset))),
                         float(r["open"]), float(r["high"]), float(r["low"]),
                         float(r["close"]),
                         float(r.get("tick_volume") or r.get("volume") or 0.0)])
        except (KeyError, TypeError, ValueError):
            continue
    return _dedupe(bars)


def _server_offset_of(files_dir: Path) -> float:
    """The broker offset the EA last wrote, or 0.0 (and say so downstream)."""
    for path in (Path(files_dir) / "trade-mcp" / "status.json",
                 Path(files_dir) / "status.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        try:
            return float(data.get("server_offset_seconds"))
        except (TypeError, ValueError):
            return 0.0
    return 0.0
    val = data.get("server_offset_seconds")
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _trader_class():
    """The live trader's own class, subclassed once (import is lazy)."""
    global _TRADER_CLS
    if _TRADER_CLS is None:
        base = _champions()[0].LiveTrader

        class _ReplayTrader(base):                   # noqa: D101
            """The live trader's bar folding with no broker behind it.

            Only the bookkeeping the engine needs is supplied: it opens virtual
            positions, and the stop/close calls are recorded instead of sent.
            """

            def __init__(self, mt5, a):              # noqa: D107 - see LiveTrader
                self.a = a
                self.symbol = a.symbol
                self.state_dir = Path(a.state_dir).expanduser()
                self.state_dir.mkdir(parents=True, exist_ok=True)
                self.log_file = self.state_dir / "replay.log"
                self.state = {"loss_streak": 0, "triggers": [], "stats": {}}
                self.layout = None
                self.eng = None
                self.spec = None
                self.sym = None
                self.multiplier = 1.0
                self.digits = 2
                self.vol_min = 0.01
                self.vol_max = 1.0
                self.vol_step = 0.01
                self.mothers = {}
                self.b5 = self.b15 = self.b60 = None
                self.m5, self.m15, self.h1 = [], [], []
                self.last_fed_ts = 0
                self.last_bid = 0.0
                self.last_ask = 0.0
                self.last_tick_ts = 0.0
                self.server_offset = 0.0
                self.server_offset_source = "not needed (bars are already UTC)"
                self.warmup = True
                self._last_reconcile = 0.0
                self._loops = 0
                self.stop_requested = False
                self._log_lines = []
                self._ea_down_since = None
                self._ea_notice_at = 0.0
                self.last_account = None
                self.orders = []                     # what it WOULD have sent

            # ---- no broker -------------------------------------------------
            def our_positions(self):                 # noqa: D102
                return []

            def broker_positions(self):              # noqa: D102
                return []

            def log(self, msg):                      # noqa: D102 - memory only
                self._log_lines.append(msg)

            def bump(self, key, n=1):                # noqa: D102 - memory only
                st = self.state.setdefault("stats", {})
                st[key] = int(st.get(key, 0)) + n

            def open_broker(self, *, side, volume, sl, tp, magic, comment):  # noqa: D102
                # "CHM-" is the mother (magic_mother), "CHC-" a child add: the
                # prefix is what tells them apart, the replay s magic numbers are 0.
                mother = str(comment).startswith("CHM-")
                ticket = 900000 + len(self.orders) + 1
                # The fill and the stop as DISTANCES from the price: an absolute
                # stop from another symbol's price scale (a 18,786,108 stop on a
                # 3,300 instrument) is how a wrong spec shows up in a report.
                px = (float(self.last_bid) + float(self.last_ask)) / 2.0
                row = {"opened_at": float(self.last_fed_ts),
                       "side": side, "volume": float(volume),
                       "sl": float(sl), "magic": int(magic),
                       "comment": comment, "ticket": ticket,
                       "price": px, "mother": mother,
                       "sl_dist": (px - float(sl)) if side == "buy"
                                  else (float(sl) - px)}
                ctx = self.mothers.get(str(comment)[4:]) if mother else None
                if ctx and ctx.get("entry"):
                    # an M5 pullback entry is not at the level the stop was set from
                    row["sl_dist_from_entry"] = abs(px - float(ctx["entry"]))
                self.orders.append(row)
                return ticket

            def close_ticket(self, ticket, why):     # noqa: D102
                for o in self.orders:
                    if o["ticket"] == int(ticket) and "closed_at" not in o:
                        o["closed_at"] = float(self.last_fed_ts)
                        o["why_closed"] = why
                        break

            def stop_and_exit(self, how):            # noqa: D102
                self.stop_requested = True
                return 0

        _TRADER_CLS = _ReplayTrader
    return _TRADER_CLS


def replay_window(files_dir: str | Path, symbol: str, *,
                  hours: float = 12.0, warmup_days: float = 21.0,
                  layout: dict | None = None, risk: float = 1.5,
                  capital: float = 1000.0, commission: float = 7.0,
                  min_h1_atr: float | None = None,
                  rates_fn: Callable[[int], list] | None = None,
                  symbol_spec: dict[str, Any] | None = None,
                  end_ts: float | None = None,
                  now_fn: Callable[[], float] = _now_ts,
                  log_fn: Callable[[str], None] | None = None,
                  chain_cooldown: bool = False,
                  live_triggers: list | None = None) -> dict[str, Any]:
    """Replay the live engine over the last ``hours`` and report what it did.

    The window ends at ``now_fn()`` by default. ``end_ts`` asks the callers of
    the API for a window that ends somewhere else (the same saved data, older
    hours), and then the tape is cut for that end instead of the wall clock.
    """
    log = log_fn or (lambda _m: None)
    if end_ts:
        # read what lies after this window too (warm-up is behind it, but the
        # file's tail is what tells us the file is the right one)
        tape = load_tape(files_dir, symbol, hours=hours, warmup_days=warmup_days,
                         rates_fn=rates_fn, now_fn=lambda: float(end_ts))
    else:
        tape = load_tape(files_dir, symbol, hours=hours, warmup_days=warmup_days,
                         rates_fn=rates_fn, now_fn=now_fn)
    out: dict[str, Any] = {
        "ok": False, "symbol": symbol, "hours": hours,
        "source": tape.source, "files": tape.files, "notes": list(tape.notes),
        "authoritative": False,
        "disclaimer": ("read-only replay on saved bars: not one order is sent to "
                       "MetaTrader; it only reports what the engine would have done"),
    }
    if not tape.bars:
        out["error"] = (f"no saved M1 or tick data for {symbol} in {files_dir} "
                        f"(expected {symbol}_m1_*.csv or {symbol}_*fresh.csv, "
                        f"or a tick file)")
        out["data"] = {"bars": 0, "first_utc": None, "last_utc": None}
        return out
    bars = tape.bars
    now = float(end_ts or now_fn())
    lo = now - float(hours) * 3600.0
    gaps = tape_gaps(bars, lo - warmup_days * 24 * 3600.0, now)
    if gaps:
        # A hole shortens the H1 Donchian look-back, so a breakout found across
        # it is not the breakout the live engine (continuous data) would see.
        named = ", ".join(f"{a}..{b} ({m} min)" for a, b, m in gaps[:3])
        out["notes"].append(
            f"the tape has {len(gaps)} hole(s) of >15 min inside the warm-up or "
            f"window: {named}{' …' if len(gaps) > 3 else ''} — the H1 look-back "
            f"is short there, so treat any H1 breakout verdict across a hole as "
            f"not comparable with the live engine")
    if layout is None:
        out["error"] = (f"no layout for {symbol} yet (champions-offline/live_state*/"
                        f"layout.json): start the engine once so the children "
                        f"candles and bad hours exist")
        return out
    if layout.get("symbol") and str(layout["symbol"]) != symbol:
        out["notes"].append(f"WARNING: layout symbol {layout['symbol']} != {symbol}")

    clt = _champions()[0]
    cor = clt.cor

    ad = clt.argparse.Namespace(                # the live trader's own switches
        symbol=symbol, dry_run=True, state_dir=str(tape_dir(symbol)),
        magic_mother=0, magic_child=0, capital=capital, risk=risk,
        min_h1_atr=float(min_h1_atr or 0.0), no_chain=not chain_cooldown,
        max_spread=0.0,
        layout_file="", history_csv="", poll=0.0, ea_wait=0.0,
        warmup_bars=0, refresh_layout=False, layout_only=False, files_dir="",
    )
    trader = _trader_class()(None, ad)
    trader.layout = layout
    # The live engine carries its 3-loss chain cooldown in state.json and blocks
    # EVERY mother for 3000 candles after it. A replay that ignored it would
    # report "the engine missed a signal" for a signal the live engine was
    # forbidden to take — the exact false accusation this tool exists to prevent.
    triggers = [int(t) for t in (live_triggers or [])]
    if triggers:
        trader.state["triggers"] = triggers
    # The engine's own signal names, so a "found no mother signal" verdict can
    # say how many engines were actually looking instead of implying one.
    trader.engines = _engine_names(layout)
    # The sizing numbers must be the broker's own: the live trader reads them
    # from symbol_info, and a replay on invented contract_size / tick_value
    # would size every lot wrong while still looking "successful".
    spec = dict(symbol_spec or {})
    from trade_mcp.daytrade_paper import audit_symbol_spec

    try:
        audit = audit_symbol_spec(spec)
    except (ValueError, TypeError) as exc:
        out["error"] = (f"symbol spec unavailable ({exc}) — lot sizes cannot be "
                        f"verified, so this replay would be a guess")
        out["needs"] = ["symbol_info from the EA (start MT5 + the Studio once)"]
        return out
    if audit.get("warning"):
        out["notes"].append(audit["warning"][:300])
    spec.setdefault("user_modified", True)
    trader.spec = spec
    closes = [b[4] for b in bars]
    median_close = sorted(closes)[len(closes) // 2] if closes else 0.0
    atr = float(min_h1_atr) if min_h1_atr else (
        5.0 if "XAU" in symbol.upper() else median_close * 0.0015)
    trader.eng = cor.ChampionsPaperEngine(
        spec=spec, symbol=symbol, enable_accel_engines=False, risk_pct=risk,
        min_h1_atr=atr, initial_capital_usd=capital)
    trader.multiplier = float(getattr(trader.eng, "multiplier", 1.0) or 1.0)
    if not spec.get("digits"):
        spec["digits"] = 2
    trader.digits = int(spec.get("digits") or 2)
    trader.vol_min = float(spec.get("volume_min") or 0.01)
    trader.vol_step = float(spec.get("volume_step") or 0.01)
    trader.vol_max = float(spec.get("volume_max") or 1.0)

    # Warm-up exactly like a live start, then trade ONLY inside the window: an
    # engine that "traded 12 h ago" must not be judged on its first bars.
    warm = [b for b in bars if b[0] + 60 <= lo]
    # A window that ends BEFORE the data (--end 3) stops there: the bars after
    # the window are not traded on, they only exist to prove the file is the one
    # holding the newest data.
    live = [b for b in bars if b[0] + 60 > lo and b[0] <= now]
    for b in warm:
        trader.feed_m1_bar(b)
    trader.eng.positions.clear()
    if hasattr(trader.eng, "pending_m5_pullback"):
        trader.eng.pending_m5_pullback = None
    trader.warmup = False
    log(f"warm-up: {len(warm)} bars -> {len(trader.m5)} m5 / {len(trader.h1)} h1")
    for b in live:
        trader.last_bid = float(b[4])
        trader.last_ask = float(b[4])
        trader.feed_m1_bar(b)

    mothers = [o for o in trader.orders if o.get("mother")]
    children = [o for o in trader.orders if not o.get("mother")]
    stats = (getattr(trader, "state", {}) or {}).get("stats", {}) or {}
    skipped = int(stats.get("mothers_skipped", 0) or 0)
    # The reason each vetoed signal was dropped, from this replay's own log —
    # "see the live log" is a dead end for a run that has no live log.
    vetoes: list[str] = []
    for line in getattr(trader, "_log_lines", []):
        if "SKIPPED (" not in line:
            continue
        head, _, tail = line.partition("SKIPPED (")
        reason = tail.split(")")[0].strip()
        engine = head.replace("MOTHER ", "").strip().split(" ")[0]
        vetoes.append(f"{reason} — {engine}" if engine else reason)
    out.update({
        "ok": True,
        "data": {"bars": len(bars), "in_window": len(live),
                 "first_utc": tape.first_utc, "last_utc": tape.last_utc,
                 "window_from_utc": _utc(lo), "window_to_utc": _utc(now),
                 # the window is the last `hours` of DATA: its last bar is the
                 # newest saved one, so partial trailing minutes are not a hole
                 "coverage": coverage_note((b[0] for b in live), lo,
                                           min(float(bars[-1][0]), now),
                                           float(hours))},
        "mothers": len(mothers),
        "children": len(children),
        "orders": len(trader.orders),
        "mothers_skipped": skipped,
        "min_h1_atr": atr,
        "chain": {
            "cooldown_applied": bool(chain_cooldown),
            "triggers": triggers,
            "cooldown_candles": int(getattr(clt, "CHAIN_COOLDOWN_CANDLES", 0) or 0),
            "blocks_until_bar": (max(triggers) + int(
                getattr(clt, "CHAIN_COOLDOWN_CANDLES", 0) or 0)) if triggers else None,
            # "blocked at the window's end" is trig < now <= trig+cooldown; a
            # trigger in the future, or one older than the cooldown, is not it.
            "active_at_window_end": bool(
                triggers and (max(triggers) < int(now // 60)
                             <= max(triggers) + int(
                                 getattr(clt, "CHAIN_COOLDOWN_CANDLES", 0) or 0))),
        },
        "vetoes": vetoes[:6],
        "engines": list(getattr(trader, "engines", []) or []),
        "stats": {k: v for k, v in stats.items() if k != "mothers_skipped"},
        # The engine's own last decision, so a replay that found no mother can
        # still be compared with the live engine_snapshot (same bars -> same
        # verdict). Without it "0 mothers" cannot be told apart from "the
        # engine never looked".
        "snapshot": dict(getattr(trader.eng, "last_snapshot", {}) or {}),
        "trades": [_trade_row(o) for o in trader.orders],
        "layout": {"candles": layout.get("candles"),
                   "bad_buckets": layout.get("bad_buckets"),
                   "mothers_in_layout": layout.get("mothers")},
        "engine_log": trader._log_lines[-80:],
        "gaps": [{"from": a, "to": b, "minutes": m} for a, b, m in gaps],
        "authoritative": not (tape.source.startswith("EA raw")),
    })
    if not live:
        out["ok"] = False
        out["error"] = (f"the saved data ends at {tape.last_utc}Z but the "
                        f"{hours:g}h window ends at {_utc(now)}Z: no bar for this "
                        f"window (the CSV is older than the window)")
    return out


def _age(seconds: float) -> str:
    """'43 min' or '21 h' — a minute count of 1300 is not a number anyone reads."""
    minutes = int(max(0.0, seconds)) // 60
    if minutes < 180:
        return f"{minutes} min"
    hours = minutes / 60.0
    if hours < 48:
        return f"{hours:.0f} h"
    return f"{hours / 24:.0f} days"


def coverage_note(times: Iterable[float], lo: float, hi: float, hours: float) -> str:
    """What part of the window the bars actually cover.

    A saved export that is missing hours (a weekend gap, a stopped exporter, a
    market holiday) still yields "720 bars" only if the minutes are all there.
    Saying the window held 650 bars and not saying which 70 minutes were missing
    would let a refusal read like a judgement on a full window.
    """
    mins = {int(t // 60) for t in times if lo <= t <= hi}
    total = max(0, int((hi - lo) // 60) + 1)
    if not mins:
        return f"the window is empty: 0 of {total} minutes have a bar"
    missing = total - len(mins)
    if missing <= 0:
        return f"all {total} minutes of the window have a bar"
    # find the holes, so the note names them instead of only counting them
    gaps: list[tuple[int, int]] = []
    ordered = sorted(mins)
    run_start = prev = None
    for m in ordered:
        if prev is not None and m - prev > 1:
            if run_start is not None:
                gaps.append((prev + 1, m - 1))
            run_start = m
        elif run_start is None:
            run_start = m
        prev = m
    if ordered and ordered[0] > int(lo // 60):
        gaps.insert(0, (int(lo // 60), ordered[0] - 1))
    if ordered and ordered[-1] < int(hi // 60):
        gaps.append((ordered[-1] + 1, int(hi // 60)))
    named = ", ".join(f"{_utc(a * 60)}Z..{_utc(b * 60)}Z ({b - a + 1} min)"
                      for a, b in gaps[:3])
    more = f" (+{len(gaps) - 3} more gap(s))" if len(gaps) > 3 else ""
    return (f"{len(mins)} of {total} minutes of the {hours:g}h window have a bar; "
            f"missing {missing} min: {named}{more}")


def tape_gaps(bars: list[list[float]], lo: float, hi: float, *,
              max_min: int = 15) -> list[tuple[str, str, int]]:
    """Holes in the tape inside [lo, hi] longer than ``max_min`` minutes.

    ``coverage_note`` only inspects the window; a hole in the *warm-up* is
    invisible there and still changes the H1 look-back, so it gets its own
    answer. Returns ``(from_utc, to_utc, minutes)`` in minutes.
    """
    mins = sorted({int(b[0] // 60) for b in bars if lo <= b[0] <= hi})
    out: list[tuple[str, str, int]] = []
    for a, b in zip(mins, mins[1:]):
        if b - a - 1 >= max_min:
            out.append((_utc((a + 1) * 60), _utc(b * 60), b - a - 1))
    return out


def _live_chain_setting(root: Path, subdir: str) -> tuple[bool | None, str]:
    """Whether the live engine for this symbol runs with the chain filter.

    The champion algorithm is documented to run with ``--no-chain`` (it lowered
    net profit on every symbol), and the trader prints its own setting on the
    ``LIVE on …`` line. A replay must match THAT, not a default: applying a
    cooldown the live engine does not have would invent skipped mothers, and
    dropping one it does have would invent traded ones. Returns ``(None, why)``
    when no ``chain=ON/OFF`` line can be found.
    """
    d = root / "champions-offline" / subdir
    paths = [d / "trader.log"] + sorted(d.glob("trader-*.log"),
                                        key=lambda p: p.name, reverse=True)
    for p in paths:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hits = re.findall(r"chain=(ON|OFF)", text)
        if hits:
            on = hits[-1] == "ON"
            return on, f"{p.name}: chain={'ON' if on else 'OFF'}"
    return False, "no chain=ON/OFF line found; the champion default is OFF"


def _engine_names(layout: dict | None) -> list[str]:
    """The engine names the live trader runs (its own constants, not a guess).

    A "found no mother signal" verdict has to say how many engines were looking:
    two engines over 720 minutes is a different statement from one.
    """
    names: list[str] = []
    try:
        cls = _champions()[0].cor.ChampionsPaperEngine
        names = [getattr(cls, attr) for attr in
                 ("ENGINE_M5", "ENGINE_H1") if isinstance(getattr(cls, attr, None), str)]
        accel = layout.get("engine_accel") if isinstance(layout, dict) else None
        if accel:
            names.append(str(accel))
    except Exception:                                    # noqa: BLE001
        names = []
    return names


def _trade_row(o: dict[str, Any]) -> dict[str, Any]:
    return {"opened_utc": _utc(o["opened_at"]), "side": o["side"],
            "volume": o["volume"], "sl": o["sl"], "comment": o["comment"],
            "mother": bool(o.get("mother")),
            "price": o.get("price"), "sl_dist": o.get("sl_dist"),
            "sl_dist_from_entry": o.get("sl_dist_from_entry"),
            "closed_utc": (_utc(o["closed_at"]) if "closed_at" in o else None),
            "why_closed": o.get("why_closed")}


def tape_dir(symbol: str) -> Path:
    """Replay state lives apart from the live engine's, so nothing is mixed."""
    return CHAMPIONS / "replay_state" / symbol.replace("/", "_")


def replay_for_worker(root: Path, worker: str, *, hours: float = 12.0,
                      files_dir: str | None = None,
                      rates_fn: Callable[[int], list] | None = None,
                      symbol_spec: dict[str, Any] | None = None,
                      now_fn: Callable[[], float] = _now_ts,
                      ea_tail: bool = False) -> dict[str, Any]:
    """Replay one champion worker (gold/brent/btc/eth) from the Studio."""
    info = {
        "gold_demo": ("XAUUSD_i", "live_state"),
        "brent_demo": ("BRN_i", "live_state_brent"),
        "btc_demo": ("BITCOIN_i", "live_state_btc"),
        "eth_demo": ("ETHEREUM_i", "live_state_eth"),
    }.get(worker)
    if not info:
        return {"ok": False, "error": f"unknown champion worker: {worker}"}
    symbol, subdir = info
    layout_path = Path(root) / "champions-offline" / subdir / "layout.json"
    layout = None
    if layout_path.is_file():
        try:
            layout = json.loads(layout_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            layout = None
    fd = files_dir or ""
    if not fd:
        import os
        fd = (os.environ.get("TRADE_MCP_FILES_DIR") or os.environ.get("FILES_DIR") or "")
    if not fd:
        return {"ok": False, "worker": worker, "symbol": symbol,
                "error": "MQL5/Files is unknown (set TRADE_MCP_FILES_DIR)"}
    spec: dict[str, Any] = {}
    bridge = None
    if symbol_spec:
        spec = dict(symbol_spec)
    else:
        try:                                 # read-only: one symbol_info question
            from trade_mcp.bridge.file import FileBridge

            bridge = FileBridge(fd, timeout=8.0)
            spec = dict(bridge.request("symbol_info", symbol=symbol) or {})
        except Exception as exc:              # noqa: BLE001
            res = replay_window(fd, symbol, hours=hours, layout=layout,
                                rates_fn=rates_fn, now_fn=now_fn)
            res.setdefault("notes", []).append(
                f"symbol_info from the EA failed: {type(exc).__name__}: {exc}")
            res.update({"worker": worker, "symbol": symbol})
            return res
    if ea_tail and bridge is not None:
        # The exporter runs when a human runs it, so a saved CSV usually stops
        # hours before "now". Asking the EA for the tail (read-only) is what
        # makes a replay of *today* possible at all.
        def _ea_rates(count: int) -> list:
            data = bridge.request("rates", symbol=symbol, timeframe="M1",
                                  count=int(count))
            rates = data.get("rates") if isinstance(data, dict) else data
            return list(rates or [])

        rates_fn = _ea_rates

    # The live engine's own chain state: without it a replay cannot say whether
    # a signal was dropped by the strategy or forbidden by the 3-loss cooldown.
    state_path = Path(root) / "champions-offline" / subdir / "state.json"
    triggers = None
    if state_path.is_file():
        try:
            triggers = (json.loads(state_path.read_text(encoding="utf-8-sig"))
                        .get("triggers"))
        except (OSError, json.JSONDecodeError):
            triggers = None
    chain_on, chain_src = _live_chain_setting(Path(root), subdir)
    res = replay_window(fd, symbol, hours=hours, layout=layout,
                        rates_fn=rates_fn, symbol_spec=spec, now_fn=now_fn,
                        chain_cooldown=bool(chain_on), live_triggers=triggers)
    res["worker"] = worker
    res["layout_file"] = str(layout_path) if layout_path.is_file() else None
    res["live_state_file"] = str(state_path) if state_path.is_file() else None
    res["chain_source"] = chain_src
    return res
