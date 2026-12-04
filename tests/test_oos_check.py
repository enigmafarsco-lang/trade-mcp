"""The out-of-sample gate must open for a real edge and close on noise.

This is the test that decides whether any of the reported "3 of 5 days"
results mean anything. Choosing the best of 36 configurations and then
scoring it on the same days it was chosen on reports a winner on pure noise
about 100% of the time. The gate exists to make that impossible.
"""

from __future__ import annotations

import importlib.util
import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(root: Path, sym: str, spread: float, follow: float, seed: int,
          days: int = 6):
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
                        str(ROOT / "scripts" / "oos_check.py"),
                        "--m1-dir", str(root), "--split", "3"],
                       capture_output=True, text=True)
    return r.stdout


def test_gate_opens_for_a_real_edge(tmp_path):
    build(tmp_path, "EDGE_i", 0.42, follow=1.0, seed=1)
    out = run(tmp_path)
    assert "✅" in out
    assert "EDGE_i" in out.split("حکم")[-1]


def test_gate_closes_on_noise(tmp_path):
    build(tmp_path, "NOISE_i", 0.42, follow=0.0, seed=2)
    out = run(tmp_path)
    assert "❌ هیچ نمادی" in out


def test_both_together_only_the_real_one_survives(tmp_path):
    """The decisive test: give it one real edge and one noise tape. Only the
    real one may survive, or the gate is not doing its job."""
    build(tmp_path, "EDGE_i", 0.42, follow=1.0, seed=1)
    build(tmp_path, "NOISE_i", 0.42, follow=0.0, seed=2)
    out = run(tmp_path)
    tail = out.split("حکم")[-1]
    assert "EDGE_i" in tail
    assert "NOISE_i" not in tail
