"""BACKEND=file must actually reach the file bridge.

Both of these were broken and both were silent:

1. `Config.from_env()` rewrote anything not in {"bridge","mock"} back to
   "bridge". So `TRADE_MCP_BACKEND=file` -- the documented command -- built a
   socket bridge and then failed with "EA not connected", which looks like a
   MetaTrader problem and is not.
2. `Config` had no `files_dir` field at all, so `FileBridge(files_dir=...)`
   in build_app would have raised AttributeError the moment it was reached.

A transport that cannot be selected is worse than one that is missing: the
error points at the wrong machine.
"""

from __future__ import annotations

import pytest

from trade_mcp.config import Config


def test_file_backend_survives_from_env(monkeypatch):
    monkeypatch.setenv("TRADE_MCP_BACKEND", "file")
    assert Config.from_env().backend == "file"


def test_mock_and_bridge_still_work(monkeypatch):
    for name in ("mock", "bridge"):
        monkeypatch.setenv("TRADE_MCP_BACKEND", name)
        assert Config.from_env().backend == name


def test_a_typo_is_reported_instead_of_silently_swapped(monkeypatch):
    monkeypatch.setenv("TRADE_MCP_BACKEND", "flie")
    with pytest.raises(SystemExit) as exc:
        Config.from_env()
    assert "flie" in str(exc.value)


def test_files_dir_exists_and_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("TRADE_MCP_FILES_DIR", "/media/x/MT5/MQL5/Files")
    cfg = Config.from_env()
    assert cfg.files_dir == "/media/x/MT5/MQL5/Files"


def test_files_dir_defaults_to_auto_discovery(monkeypatch):
    monkeypatch.delenv("TRADE_MCP_FILES_DIR", raising=False)
    assert Config.from_env().files_dir == ""


def test_build_app_can_actually_construct_the_file_bridge(tmp_path, monkeypatch):
    """The end of the chain: BACKEND=file -> a FileBridge that points somewhere."""
    from trade_mcp.app import build_app

    (tmp_path / "trade-mcp").mkdir()
    monkeypatch.setenv("TRADE_MCP_BACKEND", "file")
    monkeypatch.setenv("TRADE_MCP_FILES_DIR", str(tmp_path))
    app = build_app()
    try:
        st = app.mt5.status()
        assert st["transport"] == "file"
        assert st["files_dir"] == str(tmp_path)
    finally:
        app.close()
