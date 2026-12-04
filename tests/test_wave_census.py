"""Waves, measured as waves.

The complaint that produced this file was correct: every earlier test called a
single 1-minute bar a "wave". A burst of one bar is a tick, not a wave. These
tests use a tape with planted multi-bar regimes, so the question is answerable:

  - a tape where trends CONTINUE must show a broad region of profitable cells;
  - a tape where trends REVERSE must show almost none;
  - and the measurement must be non-overlapping, or one 200-bar move gets
    counted 200 times and every t is fiction.
"""

from __future__ import annotations

import json
import random
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def regime_tape(tmp_path, mode: str, seed: int = 4, days: int = 6,
                n: int = 480, vol: float = 0.28, size: float = 0.55,
                name: str = "X"):
    """Bars in 40-bar regimes. mode decides whether that regime persists."""
    rnd = random.Random(seed)
    px = 3600.0
    path = tmp_path / f"{name}_m1.jsonl"
    with open(path, "w") as fh:
        for d in range(days):
            regime_drift = 0.0
            for i in range(n):
                if i % 40 == 0:
                    r = rnd.random()
                    if mode == "continue":
                        regime_drift = size if r < 0.5 else 0.0
                    elif mode == "reverse":
                        # every regime runs against the one before it
                        prev = regime_drift
                        regime_drift = -size if prev >= 0 else size
                    else:
                        regime_drift = 0.0
                o = px
                px += rnd.gauss(regime_drift, vol)
                fh.write(json.dumps({"ts": 1796000000 + d * 86400 + i * 60,
                                     "open": o, "high": max(o, px),
                                     "low": min(o, px), "close": px}) + "\n")
    (tmp_path / f"{name}_spread.txt").write_text("0.42")
    return path


def load_mod(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------- no double counting

def test_events_never_share_an_exit(tmp_path):
    """One wave cannot be counted once per bar. Overlap would fake the t."""
    wc = load_mod("wc1", "wave_census.py")
    path = regime_tape(tmp_path, "continue")
    days = wc.by_day(wc.load_bars(path))
    for _, db in days:
        evs = wc.wave_events(db, 5, 0.42, 30)
        idx = [e[0] for e in evs]
        for a, b in zip(idx, idx[1:]):
            assert b - a >= 5, "events must be spaced at least by `look`"


def test_windows_do_not_overlap_by_more_than_the_spacing(tmp_path):
    wc = load_mod("wc2", "wave_census.py")
    path = regime_tape(tmp_path, "continue")
    days = wc.by_day(wc.load_bars(path))
    db = days[0][1]
    evs = wc.wave_events(db, 15, 0.42, 60, spacing=15)
    idx = [e[0] for e in evs]
    for a, b in zip(idx, idx[1:]):
        assert b - a >= 15


# ------------------------------------------------- the tool must see the truth

def test_continuing_waves_light_up_the_grid(tmp_path):
    """If trends persist, most cells clear the spread. If not, the tool is blind."""
    wc = load_mod("wc3", "wave_census.py")
    path = regime_tape(tmp_path, "continue")
    days = wc.by_day(wc.load_bars(path))
    pos, tot = wc.momentum_share(days, 0.42)
    assert tot >= 10, "the grid should be testable"
    assert pos / tot > 0.7, (
        f"only {pos}/{tot} cells positive on a tape built to trend")


def test_reversing_waves_do_not(tmp_path):
    """The opposite tape: waves that keep turning must not look profitable."""
    wc = load_mod("wc4", "wave_census.py")
    path = regime_tape(tmp_path, "reverse")
    days = wc.by_day(wc.load_bars(path))
    pos, tot = wc.momentum_share(days, 0.42)
    assert tot >= 10
    assert pos / tot < 0.4, (
        f"{pos}/{tot} cells positive on a tape that always reverses")


def test_flat_tape_sits_near_the_spread(tmp_path):
    """No waves: the cells should cluster around -1 spread, not scatter wildly."""
    wc = load_mod("wc5", "wave_census.py")
    path = regime_tape(tmp_path, "flat")
    days = wc.by_day(wc.load_bars(path))
    vals = []
    for _, db in days:
        vals += [e[2] for e in wc.wave_events(db, 5, 1.0, 30)]
    assert len(vals) > 20
    net = (statistics.mean(vals) - 0.42) / 0.42
    assert -2.5 < net < 0.5, f"flat tape reported {net:+.2f} spreads"


# --------------------------------------------------------------- the report

def test_cli_reports_the_positive_share(tmp_path):
    regime_tape(tmp_path, "continue", name="C")
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "wave_census.py"),
         "--m1-dir", str(tmp_path), "--look", "5", "15",
         "--thresh", "1.0", "2.0", "--hold", "15", "30"],
        capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    assert "سرشماری موج" in out.stdout
    assert "سهم" in out.stdout


def test_two_days_are_refused_a_t_statistic(tmp_path):
    """A t on two points is not a t. The report has to say so."""
    regime_tape(tmp_path, "continue", days=2, name="D")
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "wave_census.py"),
         "--m1-dir", str(tmp_path), "--look", "5",
         "--thresh", "1.0", "--hold", "15"],
        capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    assert "کمتر از ۳ روز" in out.stdout or "معنی ندارد" in out.stdout
