#!/usr/bin/env python3
"""Apply just the v5.15 -> v5.16 code delta to a separate Linux runtime. No MT5 calls.

Run from the Git checkout with an explicit fetched revision. Dry-run by default.
Do not launch workers, trade, modify the checkout or operate on files in logs/reports.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

BASE = "2bf0093b1785106d24b4e4ded466b10cbf5ebe9a"
BUILD = b"v5.16-studio-ledgers"
LAUNCHER = "run_trading_studio.py"
WORKERS = ("daytrade_multi_symbol_live.py", "daytrade_gold_demo_live.py")


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def install_plan(root: Path, revision: str) -> list[tuple[Path, bytes, bytes | None]]:
    # Work from Git objects, never the potentially modified NTFS working tree.
    if not re.fullmatch(r"[0-9a-f]{7,40}", revision):
        raise ValueError("Pass the fetched commit hash, not a moving branch.")
    commit = git("rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    git("merge-base", "--is-ancestor", BASE, commit)
    if git("show", f"{commit}:.studio-build").strip() != BUILD:
        raise ValueError("Unexpected target build. This helper is for v5.16 only.")
    if (
        root == Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve()
        or (root / ".git").exists()
    ):
        raise ValueError("Expected a separate, non-Git runtime directory.")
    if (root / ".studio-build").read_bytes().strip() not in (b"v5.15-worker-recovery", BUILD):
        raise ValueError("Runtime marker is not v5.15/v5.16. No files changed.")
    paths = (
        git(
            "diff",
            "--no-renames",
            "--name-only",
            "-z",
            BASE,
            commit,
            "--",
            ".studio-build",
            "src/trade_mcp",
            *(f"scripts/{name}" for name in WORKERS),
        )
        .decode()
        .split("\0")
    )
    plan = []
    for rel in sorted(filter(None, paths), key=lambda r: r == ".studio-build"):
        path = root / rel
        if path.resolve() != path or not path.is_relative_to(root):
            raise ValueError(f"Refusing a symlink/out-of-tree path: {rel}")
        new = git("show", f"{commit}:{rel}")
        old = path.read_bytes() if path.exists() else None
        if old == new:
            continue
        base = git("show", f"{BASE}:{rel}") if git("ls-tree", BASE, "--", rel) else None
        if old != base:
            raise ValueError(
                f"Runtime file differs from the base: {rel}. Nothing overwritten; review the local change."
            )
        plan.append((path, new, old))
    return plan


def studio_pids(root: Path) -> dict[int, str]:
    scripts = {root / "scripts" / s for s in (*WORKERS, LAUNCHER)}
    found = {}
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if proc.stat().st_uid != os.getuid() or not (proc / "exe").resolve().name.startswith(
                "python"
            ):
                continue
            args = (
                (proc / "cmdline")
                .read_bytes()
                .decode(errors="surrogateescape")
                .rstrip("\0")
                .split("\0")[1:]
            )
            while args and args[0] in ("-u", "-B", "-E", "-I", "-O", "-s", "-S"):
                args.pop(0)
            if not args or args[0].startswith("-"):
                continue
            path = ((proc / "cwd").resolve() / args[0]).resolve()
            if path not in scripts:
                continue
            if path.name == WORKERS[1] and any(
                arg.startswith("--cl") and "--close-on-exit".startswith(arg) for arg in args[1:]
            ):
                raise ValueError(
                    "Gold was explicitly started with --close-on-exit. Review MT5 before manually stopping it."
                )
            found[int(proc.name)] = path.name
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    return found


def stop_owned(root: Path) -> None:
    # Let workers flush their own journals before the supervisor exits. Never
    # signal the process owning a port, a PID file, or another copy of Studio.
    for names in (WORKERS, (LAUNCHER,)):
        for pid, name in studio_pids(root).items():
            if name not in names:
                continue
            with contextlib.suppress(ProcessLookupError):
                fd = os.pidfd_open(pid)  # Linux pidfd avoids signalling a reused PID
                try:
                    if studio_pids(root).get(pid) == name:
                        print(f"Stopping {name} (PID {pid}, TERM)", flush=True)
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                finally:
                    os.close(fd)
        deadline = time.monotonic() + 90
        while any(name in names for name in studio_pids(root).values()):
            if time.monotonic() >= deadline:
                raise ValueError("Process has not stopped. No force kill; inspect its terminal.")
            time.sleep(0.25)
    if studio_pids(root):
        raise ValueError(
            "A Studio process restarted during shutdown; disable the external launcher first."
        )


def install(root: Path, plan: list[tuple[Path, bytes, bytes | None]]) -> None:
    if not plan:
        return
    backup = Path(tempfile.mkdtemp(prefix=".studio-code-backup-", dir=root))
    print(f"Original changed code only: {backup}", flush=True)
    for path, _, old in plan:
        if old is not None:
            dest = backup / path.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(old)
    for path, new, old in plan:  # build marker last; partially applied updates are safe to retry
        if path.resolve() != path or (path.read_bytes() if path.exists() else None) != old:
            raise ValueError(f"Runtime code changed while preparing the update: {path}; stopping.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(new)
                f.flush()
                os.fsync(f.fileno())
                os.chmod(tmp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("runtime", type=Path)
    p.add_argument("revision")
    p.add_argument(
        "--apply",
        action="store_true",
        help="Stop this runtime and install code; do not start workers.",
    )
    p.add_argument("--port", type=int, default=8795)
    args = p.parse_args()
    root = args.runtime.expanduser().resolve(strict=True)
    if (
        sys.platform != "linux"
        or not hasattr(os, "pidfd_open")
        or not (root / "scripts" / LAUNCHER).is_file()
    ):
        raise ValueError("Expected Linux, Python 3.10+ and an existing Studio runtime.")
    plan = install_plan(root, args.revision)
    procs = studio_pids(root)
    print(
        f"{root}: {len(plan)} code files to install; matching processes: {procs or 'none'}",
        flush=True,
    )
    if not args.apply:
        return
    stop_owned(root)
    import fcntl  # only on the supported Linux path

    with socket.socket() as sock, contextlib.ExitStack() as held:
        # Catch a worker launched with an unrecognized Python wrapper. Never
        # unlink or rewrite its lock, and never infer liveness from existence.
        for name in ("gold_demo", "multi_paper"):
            try:
                lock = held.enter_context((root / "logs/studio_state" / f"{name}.lock").open("rb"))
            except FileNotFoundError:
                continue
            try:
                fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError(
                    f"{name} still holds its runtime lock. Stop it from its owning terminal."
                ) from exc

        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", args.port))
            sock.listen(1)
        except OSError as exc:
            raise ValueError(
                f"Port {args.port} is not free. Its owner was not killed; inspect ss -ltnp."
            ) from exc
        install(root, plan)
    print(f"{BUILD.decode()} ready; workers not started.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from None
