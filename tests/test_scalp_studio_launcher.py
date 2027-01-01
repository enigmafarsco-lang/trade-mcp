"""Regression tests for the scalp studio's data-source selection."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "scripts" / "run_scalp_studio.sh"
MAY_DAYS = (1, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15, 17, 18, 19, 20, 21, 22, 24, 25, 26, 27, 28, 29, 31)


def _run_launcher(tmp_path: Path, *, nov_dec: bool = False) -> str:
    source = tmp_path / "source"
    source.mkdir()
    for day in MAY_DAYS:
        (source / f"XAUUSD_duka_2026-05-{day:02d}.jsonl.gz").write_bytes(b"")
    fake_python = tmp_path / "fake-python"
    fake_python.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    fake_python.chmod(0o755)
    env = os.environ.copy()
    env.update({
        "HOME": str(tmp_path / "home"),
        "MAY_SOURCE_DIR": str(source),
        "PYTHON": str(fake_python),
        "PORT": "65534",
    })
    if nov_dec:
        env["NOV_DEC"] = "1"
    else:
        env.pop("NOV_DEC", None)
    proc = subprocess.run(
        ["bash", str(LAUNCHER)], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_default_launcher_exposes_only_the_26_may_files(tmp_path: Path) -> None:
    output = _run_launcher(tmp_path)
    assert "May 2026 data:" in output
    assert "--symbol\nXAUUSD_duka" in output
    assert "history/2026-11" not in output
    args = output.splitlines()
    may_dir = Path(args[args.index("--tick-dir") + 1])
    assert len(list(may_dir.glob("XAUUSD_duka_2026-05-*.jsonl.gz"))) == 26


def test_nov_dec_opt_out_preserves_the_legacy_launcher(tmp_path: Path) -> None:
    output = _run_launcher(tmp_path, nov_dec=True)
    assert "May 2026 data:" not in output
    assert "--symbol\nall" in output
    assert "--tick-dir\nhistory/2026-11" in output
    assert "--tick-dir\nhistory/2026-12" in output
