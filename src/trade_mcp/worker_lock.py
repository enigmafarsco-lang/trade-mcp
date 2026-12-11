"""Process-lifetime locks shared by Studio and standalone live workers."""

from __future__ import annotations

import errno
import os
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

READY_PREFIX = "[STUDIO] Live worker lock acquired: "
# Every worker the Studio can start and probe (champion engines included).
# Brent/Bitcoin/Ethereum were missing, so their engines crashed on
# "Unknown live worker: brent_demo" and the Studio could never see them running.
LIVE_WORKERS = frozenset({
    "multi_paper", "gold_demo", "brent_demo", "btc_demo", "eth_demo",
})


class WorkerAlreadyRunning(RuntimeError):
    pass


def _path(root: Path, name: str) -> Path:
    if name not in LIVE_WORKERS:
        raise ValueError(f"Unknown live worker: {name}")
    return root / "logs" / "studio_state" / f"{name}.lock"


def _try_lock(fd: int, *, probe: bool = False) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            # Byte zero can be locked beyond EOF. No truncation or PID file race.
            if probe:
                # Reading a locked byte fails on Windows. Concurrent probes don't
                # falsely detect each other or prevent a worker from acquiring it.
                os.read(fd, 1)
            else:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, (fcntl.LOCK_SH if probe else fcntl.LOCK_EX) | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise
    return True


@contextmanager
def live_worker_lock(root: Path, name: str) -> Iterator[str]:
    """Acquire before connecting, opening journals or executing; release even on process death."""
    path = _path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if not _try_lock(fd):
            time.sleep(0.025)  # POSIX status probes hold a brief shared lock.
            if not _try_lock(fd):
                raise WorkerAlreadyRunning(f"{name} is already running in this checkout")
        # Only byte zero is mandatory-locked on Windows. The adjacent run ID
        # distinguishes this worker's snapshot/requests from a crashed predecessor's.
        session = uuid.uuid4().hex
        if os.write(fd, b"1" + session.encode("ascii")) != 33:
            raise OSError("incomplete live worker identity")
        if os.environ.get("TRADE_MCP_STUDIO_STARTING") == name:
            print(READY_PREFIX + name, file=sys.stderr, flush=True)
        yield session
    finally:
        # Never unlink the file: another process may already have opened the same inode.
        os.close(fd)


def worker_running(root: Path, name: str) -> bool:
    """Probe the OS lock, not the existence/mtime of a leftover file or snapshot."""
    try:
        fd = os.open(_path(root, name), os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        return not _try_lock(fd, probe=True)
    finally:
        os.close(fd)


def worker_session(root: Path, name: str) -> str | None:
    """Return the current lock owner's run ID; an unlocked file is stale evidence."""
    try:
        fd = os.open(_path(root, name), os.O_RDONLY)
    except FileNotFoundError:
        return None
    try:
        if _try_lock(fd, probe=True):
            return None
        os.lseek(fd, 1, os.SEEK_SET)
        data = os.read(fd, 32)
        return (
            data.decode("ascii")
            if len(data) == 32 and all(c in b"0123456789abcdef" for c in data)
            else None
        )
    finally:
        os.close(fd)
