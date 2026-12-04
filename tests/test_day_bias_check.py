"""Separating 'wave detection' from 'betting on the day's direction'.

A hold-to-end-of-day exit is a day-direction position with extra steps. On a
trending day any entry in that direction wins, wave or not, so a pooled
comparison between "wave entry" and "random entry" is dominated by the drift
the two share. The difference has to be taken within each day and then
averaged, which is what the script now does.

Both halves are tested, because a check that only ever says "no difference"
is as useless as one that only ever says "yes".
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(tmp_path: Path, follow: float, seed: int = 1, days: int = 8):
    rnd = random.Random(seed)
    px, prev = 3600.0, 0.0
    path = tmp_path / "X_m1.jsonl"
    with open(path, "w") as fh:
        for d in range(days):
            for i in range(400):
                step = rnd.gauss(0, 0.30)
                if abs(prev) > 0.6:
                    step += follow * (1 if prev > 0 else -1)
                o = px
                px += step
                fh.write(json.dumps({"ts": 1796000000 + d * 86400 + i * 60,
                                     "open": o, "high": max(o, px),
                                     "low": min(o, px), "close": px}) + "\n")
                prev = px - o
    return path


def run(path: Path, stop: float = 4.0):
    r = subprocess.run([sys.executable,
                        str(ROOT / "scripts" / "day_bias_check.py"),
                        "--m1", str(path), "--spread", "0.05",
                        "--trigger", "1.5", "--stop", str(stop)],
                       capture_output=True, text=True)
    return r.stdout


def test_random_walk_shows_no_wave_advantage(tmp_path):
    """No continuation => entering on a burst must not beat entering at random."""
    out = run(build(tmp_path, follow=0.0))
    assert "تفاوت ناچیز" in out


def test_real_continuation_is_detected(tmp_path):
    """A real continuation must be found, and clearly."""
    out = run(build(tmp_path, follow=1.0))
    assert "بهتر از تصادفی" in out


def test_verdict_is_not_taken_from_pooled_means(tmp_path):
    """The pooled difference is drift-contaminated and must be labelled as such."""
    out = run(build(tmp_path, follow=0.0))
    assert "درون‌روزی" in out
    assert "گمراه‌کننده" in out


def test_reports_both_sides(tmp_path):
    out = run(build(tmp_path, follow=0.0))
    assert "موج واقعی" in out and "ورود تصادفی" in out
