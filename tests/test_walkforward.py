"""Walk-forward must pass a real edge on every fold and fail noise.

A single split can open by luck, especially when 21 symbols are tested at
once. This checks that rolling several folds does not.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(root: Path, sym: str, spread: float, follow: float, seed: int,
          days: int = 7):
    rnd = random.Random(seed)
    px, prev = 1000.0, 0.0
    with open(root / f"{sym}_m1.jsonl", "w") as fh:
        for d in range(days):
            for i in range(600):
                step = rnd.gauss(0, 0.4)
                if abs(prev) > 0.6:
                    step += follow * (1 if prev > 0 else -1)
                o = px
                px += step
                fh.write(json.dumps({"ts": 1796000000 + d * 86400 + i * 60,
                                     "open": o, "high": max(o, px),
                                     "low": min(o, px), "close": px}) + "\n")
                prev = px - o
    (root / f"{sym}_spread.txt").write_text(str(spread))


def run(root: Path):
    r = subprocess.run([sys.executable,
                        str(ROOT / "scripts" / "walkforward.py"),
                        "--m1-dir", str(root), "--train", "3"],
                       capture_output=True, text=True)
    return r.stdout


def test_real_edge_survives_every_fold(tmp_path):
    build(tmp_path, "EDGE_i", 0.42, follow=1.0, seed=1)
    out = run(tmp_path)
    tail = out.split("حکم")[-1]
    assert "EDGE_i" in tail


def test_noise_does_not_survive(tmp_path):
    build(tmp_path, "NOISE_i", 0.42, follow=0.0, seed=2)
    out = run(tmp_path)
    assert "هیچ نمادی" in out


def test_edge_and_noise_together(tmp_path):
    build(tmp_path, "EDGE_i", 0.42, follow=1.0, seed=1)
    build(tmp_path, "NOISE_i", 0.42, follow=0.0, seed=2)
    out = run(tmp_path)
    tail = out.split("حکم")[-1]
    assert "EDGE_i" in tail
    assert "NOISE_i" not in tail


def test_reports_more_than_one_fold(tmp_path):
    """With 7 days and a 3-day training window there must be several folds,
    otherwise the whole point of the script is lost."""
    build(tmp_path, "EDGE_i", 0.42, follow=1.0, seed=1, days=8)
    out = run(tmp_path)
    line = [l for l in out.splitlines() if l.strip().startswith("EDGE_i")][0]
    folds = int(line.split()[1])
    assert folds >= 3, line
