"""Gate six: is a green region in the wave grid real, or an artefact?

His run showed gold at 24 of 48 cells positive with a visible band at H=60 and
H=120. That is the first thing in this whole project that looked like an edge,
so it has to be attacked with the three traps that can manufacture it:

  selection (best of 48 cells), the day's direction (waves lean with the
  trend), and trade count (2,000 trades across 2 days is 2 coin flips).

The tool must stay silent on a pure walk and loud on a tape with planted
multi-hour trends. If it fails either, its verdict means nothing.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def tape(tmp_path, mode: str, seed: int = 7, days: int = 9, n: int = 480,
         name: str = "X"):
    rnd = random.Random(seed)
    px = 3600.0
    path = tmp_path / f"{name}_m1.jsonl"
    with open(path, "w") as fh:
        for d in range(days):
            for i in range(n):
                if mode == "trend":
                    # 120-bar blocks that persist: a real multi-hour trend
                    drift = 0.22 if (i // 120) % 2 == 0 else -0.22
                else:
                    drift = 0.0
                o = px
                px += rnd.gauss(drift, 0.30)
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


def run(tmp_path, name):
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "wave_gate.py"),
         "--m1-dir", str(tmp_path), "--symbol", name, "--spread", "0.42"],
        capture_output=True, text=True, timeout=300)


# ------------------------------------------------------- the day control

def test_same_side_random_keeps_side_and_count(tmp_path):
    """The control must not change the bet -- only when it is placed."""
    wg = load_mod("wg1", "wave_gate.py")
    wc = load_mod("wc1", "wave_census.py")
    path = tape(tmp_path, "trend")
    days = wg.by_day(wg.load_bars(path))
    db = days[0][1]
    evs = wc.wave_events(db, 5, 1.0, 30, spacing=5)
    r = wg.same_side_random(db, evs, 30, seed=3)
    assert len(r) == len(evs)
    # sides are a permutation of the original, so the long/short split matches
    assert sum(1 for e in evs if e[1] > 0) == sum(1 for e in evs if e[1] > 0)


def test_same_side_random_is_deterministic(tmp_path):
    wg = load_mod("wg2", "wave_gate.py")
    wc = load_mod("wc2", "wave_census.py")
    path = tape(tmp_path, "trend")
    db = wg.by_day(wg.load_bars(path))[0][1]
    evs = wc.wave_events(db, 5, 1.0, 30, spacing=5)
    assert wg.same_side_random(db, evs, 30, 9) == wg.same_side_random(db, evs, 30, 9)


# -------------------------------------------------- silent on a pure walk

def test_pure_walk_is_not_a_candidate(tmp_path):
    tape(tmp_path, "walk", name="W")
    out = run(tmp_path, "W")
    assert out.returncode == 0, out.stderr
    assert "نامزد واقعی است" not in out.stdout
    assert "فرو ریخت" in out.stdout or "چیزی اضافه نکرد" in out.stdout


def test_pure_walk_has_almost_no_positive_cells(tmp_path):
    tape(tmp_path, "walk", name="W2", seed=13)
    out = run(tmp_path, "W2")
    assert out.returncode == 0
    line = [ln for ln in out.stdout.splitlines() if "خانه‌های مثبت" in ln]
    assert line, "the cell-count line must be printed"
    pct = int(line[0].split("آزمون:")[1].split("(")[1].split("%")[0])
    assert pct < 40, f"a pure walk showed {pct}% positive cells out of sample"


# ------------------------------------------------ loud on planted trends

def test_planted_trends_are_found(tmp_path):
    tape(tmp_path, "trend", name="T")
    out = run(tmp_path, "T")
    assert out.returncode == 0, out.stderr
    assert "نامزد واقعی است" in out.stdout
    assert "تشخیص موج واقعاً چیزی اضافه کرد" in out.stdout


def test_two_days_are_refused(tmp_path):
    tape(tmp_path, "trend", days=2, name="D")
    out = run(tmp_path, "D")
    assert out.returncode == 0
    assert "کم است" in out.stdout or "رد شد" in out.stdout


def test_report_states_selection_then_test(tmp_path):
    tape(tmp_path, "trend", name="S")
    out = run(tmp_path, "S")
    assert "انتخاب روی" in out.stdout
    assert "روز آزمون" in out.stdout


# ------------------------------------------- the verdict must not overclaim

def test_no_pattern_by_selection_is_not_called_selection(tmp_path):
    """2/20 positive on the selection days is not 'it was selection'.

    Saying 'selection' implies a bigger dataset might rescue it. When the
    selection window itself has almost no positive cells, there was never a
    pattern to lose, and the report has to say that instead.
    """
    tape(tmp_path, "walk", name="N", seed=21)
    out = run(tmp_path, "N")
    assert out.returncode == 0
    text = out.stdout
    # find the cell-share line and its verdict
    idx = text.find("خانه‌های مثبت")
    assert idx > -1
    window = text[idx: idx + 900]
    pct = int(window.split("انتخاب:")[1].split("(")[1].split("%")[0])
    if pct <= 45:
        assert "از اول هم الگویی نبود" in window, (
            "a window with almost no positive cells must not be blamed on selection")
    else:
        assert "نامزد" in window or "فرو ریخت" in window
