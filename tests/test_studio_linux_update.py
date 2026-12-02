"""Deployment helper must preserve local code drift, evidence and unrelated processes."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import update_studio_linux as deploy

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not hasattr(os, "pidfd_open"), reason="Linux updater only"
)


def test_install_only_changed_code_refuses_drift_and_is_repeatable(tmp_path, monkeypatch):
    root = tmp_path / "live"
    root.mkdir()
    code = "src/trade_mcp/studio_app.py"
    newfile = "src/trade_mcp/new.py"
    (root / code).parent.mkdir(parents=True)
    files = {".studio-build": b"v5.15-worker-recovery\n", code: b"local edit"}
    for rel, data in files.items():
        (root / rel).write_bytes(data)
    for rel in [
        ".env",
        ".venv/keep",
        "logs/gold_demo_v5_state.json",
        "logs/studio_state/gold_demo.lock",
        "reports/paper_live/keep",
    ]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"unchanged")
    old = {**files, code: b"old"}
    new = {code: b"new", newfile: b"added", ".studio-build": deploy.BUILD + b"\n"}

    def git(*args):
        if args[:2] == ("rev-parse", "--show-toplevel"):
            return str(tmp_path / "git").encode()
        if args[0] == "rev-parse":
            return b"abc1234"
        if args[0] == "merge-base":
            return b""
        if args[0] == "ls-tree":
            return b"found" if args[-1] in old else b""
        if args[0] == "diff":
            return "\0".join(new).encode()
        rev, rel = args[-1].split(":")
        return (old if rev == deploy.BASE else new)[rel]

    monkeypatch.setattr(deploy, "git", git)
    with pytest.raises(ValueError, match="differs from the base"):
        deploy.install_plan(root, "abc1234")
    assert (root / code).read_bytes() == b"local edit" and not (root / newfile).exists()
    (root / code).write_bytes(b"old")
    deploy.install(root, deploy.install_plan(root, "abc1234"))
    assert not deploy.install_plan(root, "abc1234")
    assert all((root / rel).read_bytes() == data for rel, data in new.items())
    assert next(root.glob(".studio-code-backup-*")).joinpath(code).read_bytes() == b"old"
    for rel in [
        ".env",
        ".venv/keep",
        "logs/gold_demo_v5_state.json",
        "logs/studio_state/gold_demo.lock",
        "reports/paper_live/keep",
    ]:
        assert (root / rel).read_bytes() == b"unchanged"


def test_stop_only_the_matching_runtime_even_with_same_script_name(tmp_path):
    processes = []
    try:
        for dr in ("live", "other"):
            folder = tmp_path / dr / "scripts"
            folder.mkdir(parents=True)
            (folder / deploy.LAUNCHER).write_text("import time; time.sleep(100)")
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-u", "scripts/" + deploy.LAUNCHER], cwd=folder.parent
                )
            )
        assert deploy.studio_pids(tmp_path / "live") == {processes[0].pid: deploy.LAUNCHER}
        deploy.stop_owned(tmp_path / "live")
        assert processes[0].wait(timeout=3) != 0 and processes[1].poll() is None
    finally:
        for proc in processes:
            proc.terminate()
            proc.wait(timeout=5)


def test_foreign_port_aborts_without_writing(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / deploy.LAUNCHER).touch()
    monkeypatch.setattr(deploy, "install_plan", lambda *a: [])
    monkeypatch.setattr(deploy, "install", lambda *a: pytest.fail("port is not free"))
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        monkeypatch.setattr(
            sys,
            "argv",
            ["update", str(tmp_path), "abcd123", "--apply", "--port", str(srv.getsockname()[1])],
        )
        with pytest.raises(ValueError, match="not free"):
            deploy.main()
        assert srv.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
