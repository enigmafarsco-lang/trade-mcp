"""The engines must be able to IMPORT and START, or "autostart" is theatre.

On 2026-12-11 the Studio kept saying "failed to start" and the engines never
ran. Three separate defects were behind it, all invisible from the Studio:
 - trade_mcp.champions_paper_engine did not exist in src/ (it lived only in the
   offline research snapshot), so the trader died on ImportError;
 - the snapshot package shadowed the real trade_mcp, breaking even the path;
 - LIVE_WORKERS did not include brent/btc/eth, so those three crashed with
   "Unknown live worker" and the Studio could never see them as running.
Each is now a test, so a restart cannot silently regress.
"""
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_champion_engine_imports_from_the_repo_package():
    code = (
        "import sys; sys.path.insert(0, %r);"
        "from trade_mcp.champions_paper_engine import ChampionsPaperEngine;"
        "print(ChampionsPaperEngine.__module__)" % str(REPO / "src")
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    assert "trade_mcp.champions_paper_engine" in out.stdout


def test_every_champion_worker_has_a_live_lock():
    from trade_mcp.worker_lock import LIVE_WORKERS, _path

    for name in ("gold_demo", "brent_demo", "btc_demo", "eth_demo"):
        assert name in LIVE_WORKERS
        assert _path(REPO, name).name == f"{name}.lock"


def test_trader_module_imports_the_report_helper():
    """champions_offline_report must not be shadowed by the research snapshot."""
    code = (
        "import sys;"
        "sys.path.insert(0, %r);"
        "sys.path.insert(0, %r);"
        "import champions_offline_report as cor;"
        "import trade_mcp; print(trade_mcp.__path__[0])"
        % (str(REPO / "src"), str(REPO / "champions-offline" / "scripts"))
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
    assert out.returncode == 0, out.stderr[-800:]
    assert str(REPO / "src") in out.stdout       # the real package, not the snapshot


def test_studio_status_endpoint_reports_autostart():
    src = (REPO / "src" / "trade_mcp" / "studio_app.py").read_text()
    assert 'path == "/api/autostart"' in src
    assert '"autostart": (getattr(supervisor, "autostart", {})' in src
