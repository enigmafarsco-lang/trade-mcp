"""Local, append-only manual PAPER close queue. No broker/order API."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

REQUESTS = "paper_close_requests.jsonl"
RESULTS = "paper_close_results.jsonl"


@contextmanager
def _serialize_windows_requests(path: Path) -> Iterator[None]:
    # Multiple Studios can enqueue concurrently. The Windows CRT implements
    # O_APPEND as seek+write, unlike POSIX atomic append. Lock a sidecar so
    # the consumer may keep reading the journal while a writer fsyncs it.
    if os.name != "nt" or path.name != REQUESTS:
        yield
        return
    import msvcrt

    fd = os.open(path.with_suffix(".writer.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        yield
    finally:
        os.close(fd)


def append_row(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _serialize_windows_requests(path):
        _append_complete_line(path, row)


def _append_complete_line(path: Path, row: dict[str, Any]) -> None:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a+b") as fh:
        # A torn last line must not swallow the next acknowledgement. Append a
        # separator if necessary; never truncate or rewrite original evidence.
        separator = b""
        if fh.seek(0, os.SEEK_END):
            fh.seek(-1, os.SEEK_END)
            if fh.read(1) != b"\n":
                separator = b"\n"
        fh.write(separator + json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")
        fh.flush()
        os.fsync(fh.fileno())


def _new_rows(path: Path, offset: int) -> Iterator[tuple[int, dict[str, Any]]]:
    try:
        fh = path.open("rb")
    except FileNotFoundError:
        return
    with fh:
        if os.fstat(fh.fileno()).st_size >= offset:
            fh.seek(offset)
        for line in iter(fh.readline, b""):
            if not line.endswith(b"\n"):
                break  # May still be in the writer's buffer; retry from the same offset.
            try:
                obj = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                obj = None
            yield fh.tell(), obj if isinstance(obj, dict) else {}


class PaperCloseHistory:
    """Read-only view for Studio. Index both journals incrementally, not just unmatched tails."""

    def __init__(self, logs: Path):
        self.logs = logs
        self._rows: dict[str, dict[str, dict[str, Any]]] = {REQUESTS: {}, RESULTS: {}}
        self._offsets = {REQUESTS: 0, RESULTS: 0}
        self._lock = threading.Lock()

    def read(self, *, request_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            unreadable = False
            for name in (REQUESTS, RESULTS):
                try:
                    for offset, row in _new_rows(self.logs / name, self._offsets[name]):
                        rid = row.get("id")
                        if isinstance(rid, str) and rid:
                            self._rows[name][rid] = row
                        self._offsets[name] = offset
                except OSError:
                    unreadable = True
            requests, results = self._rows[REQUESTS], self._rows[RESULTS]
            ids = [request_id] if request_id is not None else islice(reversed(requests), limit)
            return [
                {**requests.get(rid, {}), "status": "unavailable" if unreadable else "queued", **results.get(rid, {}),
                 "worker_session_id": requests.get(rid, {}).get("worker_session_id") or results.get(rid, {}).get("worker_session_id")}
                for rid in ids
                if rid in requests or rid in results
            ]


class PaperCloseQueue:
    """Single live consumer (protected by the worker lock); reconnects keep the same queue."""

    def __init__(self, logs: Path):
        self.requests = logs / REQUESTS
        self.results = logs / RESULTS
        self._offset = 0
        self._pending: dict[str, dict[str, Any]] = {}
        self._seen: set[str] = set()
        self._outbox: dict[str, dict[str, Any]] = {}
        interrupted = {}
        for _, row in _new_rows(self.results, 0):
            rid = row.get("id")
            if isinstance(rid, str) and rid:
                self._seen.add(rid)
                if row.get("status") == "processing":
                    interrupted[rid] = row
                else:
                    interrupted.pop(rid, None)
        # Death after intent and before acknowledgement has an UNKNOWN outcome.
        # Never issue a second close or claim that the position is closed/flat.
        for row in interrupted.values():
            self.finish(row, "unconfirmed", reason="worker_exited_before_ack")

    def poll(self) -> list[dict[str, Any]]:
        self.flush()
        for offset, row in _new_rows(self.requests, self._offset):
            rid = row.get("id")
            if isinstance(rid, str) and rid and rid not in self._seen:
                self._pending.setdefault(rid, row)
            self._offset = offset
        return list(self._pending.values())

    @staticmethod
    def _row(req: dict[str, Any], status: str, extra: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": req["id"],
            "symbol": req.get("symbol"),
            "venue": "PAPER",
            "orders_submitted": 0,
            "requested_utc": req.get("requested_utc"),
            "worker_session_id": req.get("worker_session_id"),
            "status": status,
            "processed_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            **extra,
        }

    def begin(self, req: dict[str, Any]) -> None:
        # If this write fails, don't touch the engine. A restart can retry safely.
        append_row(self.results, self._row(req, "processing", {}))

    def finish(self, req: dict[str, Any], status: str, **extra: Any) -> None:
        rid = req["id"]
        self._outbox[rid] = self._row(req, status, extra)
        self._seen.add(rid)
        self._pending.pop(rid, None)
        self.flush()

    def flush(self) -> None:
        # Disk errors retry the acknowledgement, NEVER the engine operation.
        for rid in list(self._outbox):
            append_row(self.results, self._outbox[rid])
            del self._outbox[rid]
