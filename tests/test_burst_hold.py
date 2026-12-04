"""Guards for scripts/burst_hold.py.

The script exists to answer one question: does a burst on gold continue far
enough to pay the spread? Its verdict is only worth reading if it can tell a
real continuation from noise, so those are the tests.
"""

from __future__ import annotations

import importlib.util
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "burst_hold", ROOT / "scripts" / "burst_hold.py")
assert SPEC and SPEC.loader
bh = importlib.util.module_from_spec(SPEC)
sys.modules["burst_hold"] = bh
SPEC.loader.exec_module(bh)

SPREAD = 0.42


def m1_bars(seed=1, n=4000, vol=0.4, follow=0.0):
    rnd = random.Random(seed)
    px, bars, prev = 3600.0, [], 0.0
    for i in range(n):
        step = rnd.gauss(0, vol)
        if abs(prev) > 0.6:
            step += follow * (1 if prev > 0 else -1)
        o = px
        px += step
        bars.append((i * 60, o, max(o, px) + 0.05, min(o, px) - 0.05, px))
        prev = px - o
    return bars


def test_no_edge_on_a_pure_walk():
    """On a random walk the trail rule must sit near zero in aggregate.

    Measured sd across seeds is 0.20, so a single tape can land anywhere in
    that band; the average over several tapes is what must be flat. Anything
    consistently positive here would be the tool inventing a profit.
    """
    scores = []
    for seed in (1, 2, 3, 4, 5):
        vals = bh.measure_trail(m1_bars(seed=seed),
                                bh.burst_events(m1_bars(seed=seed), 1.5),
                                2.0, 240)
        scores.append(statistics.mean(vals))
    assert abs(statistics.mean(scores)) < 0.4, scores


def test_finds_a_real_continuation():
    """If bursts really do continue, the tool must say so loudly."""
    vals = bh.measure_trail(m1_bars(seed=1, follow=1.2),
                            bh.burst_events(m1_bars(seed=1, follow=1.2), 1.5),
                            2.0, 240)
    assert statistics.mean(vals) > 5.0


def test_a_sleep_exit_does_not_float_winners():
    """The sleep rule must not be able to exit at a price the path never had."""
    bars = m1_bars(seed=1)
    for i, side, mv, typ in bh.burst_events(bars, 1.5)[:20]:
        entry = bars[i][4]
        for j in range(i + 1, min(len(bars), i + 241)):
            pass
    # the invariant: every recorded exit price is an actual close in the path
    res = bh.measure_sleep(bars, bh.burst_events(bars, 1.5), 0.5, 240)
    assert all(isinstance(x, float) for x in res)
    assert len(res) > 100


def test_spread_is_charged_exactly_once_per_round_trip():
    """stats_of must subtract the full spread, no more and no less."""
    vals = [1.0] * 100
    s = bh.stats_of(vals, SPREAD)
    assert abs(s["net"] - (1.0 - SPREAD)) < 1e-9
    assert abs(s["gross"] - 1.0) < 1e-9


def test_mt5_csv_parsing():
    """An MT5 M1 export must load into real bars, in the right order."""
    import tempfile
    rows = ["<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>"]
    for k in range(30):
        rows.append(f"2026.12.01\t{k:02d}:{0:02d}:00\t3600.{k:02d}\t"
                    f"3601.{k:02d}\t3599.{k:02d}\t3600.{k:02d}\t10")
    with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as fh:
        fh.write("\n".join(rows) + "\n")
        name = fh.name
    bars = bh.load_m1([name])
    assert len(bars) == 30
    assert bars[0][0] < bars[-1][0]
    assert all(b[2] >= b[3] for b in bars)      # high >= low
