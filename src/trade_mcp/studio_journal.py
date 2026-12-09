"""Incremental, read-only indexes for Studio evidence files."""

from __future__ import annotations

import json
import math
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path


class TradeJournal:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._identity: tuple[int, int] | None = None
        self._offset = self._mtime = 0
        self._rows: list[dict] = []

    def read(self) -> list[dict]:
        with self._lock:
            try:
                with self.path.open("rb") as f:
                    st = os.fstat(f.fileno())
                    ident = st.st_dev, st.st_ino
                    if (
                        ident != self._identity
                        or st.st_size < self._offset
                        or (st.st_size == self._offset and st.st_mtime_ns != self._mtime)
                    ):
                        self._rows.clear()
                        self._offset, self._identity = 0, ident
                    self._mtime = st.st_mtime_ns
                    f.seek(self._offset)
                    for line in f:
                        if not line.endswith(b"\n"):
                            break
                        self._offset += len(line)
                        try:
                            row = json.loads(line)
                        except (ValueError, UnicodeDecodeError):
                            continue
                        if isinstance(row, dict):
                            self._rows.append(row)
            except FileNotFoundError:
                return []
            return self._rows.copy()


@dataclass
class _Excursion:
    count: int = 0
    peak: tuple[float, float] | None = None  # (exit-side quote, chart time)
    last: tuple[float, float] | None = None

    def merge(
        self,
        count: int,
        peak: tuple[float, float] | None,
        last: tuple[float, float] | None,
        buy: bool,
    ) -> None:
        self.count += count
        if peak and (not self.peak or (peak[0] > self.peak[0] if buy else peak[0] < self.peak[0])):
            self.peak = peak
        if last and (not self.last or last[1] >= self.last[1]):
            self.last = last


@dataclass
class _FileExcursion(_Excursion):
    identity: tuple[int, int] | None = None
    offset: int = 0
    mtime: int = 0


class ExcursionIndex:
    """Bounded, incremental counterfactuals. Refreshing a wave reads only new complete ticks."""

    def __init__(self):
        self._lock = threading.Lock()
        self._files: OrderedDict[tuple[Path, float, bool], _FileExcursion] = OrderedDict()

    def read(self, files: list[Path], since: float, buy: bool) -> _Excursion:
        total = _Excursion()
        for path in files:
            key = (path, since, buy)
            try:
                with self._lock, path.open("rb") as f:
                    st = os.fstat(f.fileno())
                    entry = self._files.get(key)
                    identity = (st.st_dev, st.st_ino)
                    if (
                        entry is None
                        or entry.identity != identity
                        or st.st_size < entry.offset
                        or (st.st_size == entry.offset and st.st_mtime_ns != entry.mtime)
                    ):
                        entry = self._files[key] = _FileExcursion(identity=identity)
                    entry.mtime = st.st_mtime_ns
                    self._files.move_to_end(key)
                    if len(self._files) > 256:
                        self._files.popitem(last=False)
                    f.seek(entry.offset)
                    for line in f:
                        if not line.endswith(b"\n"):
                            break
                        entry.offset += len(line)
                        try:
                            row = json.loads(line)
                            ts, bid, ask = (float(row[k]) for k in ("ts", "bid", "ask"))
                        except (ValueError, TypeError, KeyError, UnicodeDecodeError):
                            continue
                        if (
                            ts >= since
                            and math.isfinite(ts)
                            and 0 < bid <= ask
                            and math.isfinite(ask)
                        ):
                            tick = (bid if buy else ask, ts)
                            entry.merge(1, tick, tick, buy)
                    total.merge(entry.count, entry.peak, entry.last, buy)
            except OSError:
                continue
        return total
