"""Hermetic tests for scripts/market_making_test.py.

This tool answers one question: "can passive market making pay on this tape?"
The only way to trust such a tool is to feed it tapes whose answer is known:

  * a zero-drift random walk -> a maker must break even, so the measurement
    must land on zero (any positive number here would be an invented edge),
  * a tape that reverts after a move -> the maker must show a profit,
  * a tape that trends -> the maker must show a loss (adverse selection).

If it cannot separate those three, its verdict on real data is worthless.
"""

from __future__ import annotations

import importlib.util
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "market_making_test", ROOT / "scripts" / "market_making_test.py")
assert SPEC and SPEC.loader
mm = importlib.util.module_from_spec(SPEC)
sys.modules["market_making_test"] = mm
SPEC.loader.exec_module(mm)

T0 = 1_796_000_000.0


def walk(n=120_000, vol=0.045, pull=0.0, drift=0.0, seed=5):
    """price path at 3 quotes/second. pull>0 reverts, drift!=0 trends."""
    rnd = random.Random(seed)
    times, mids = [], []
    px = 3600.0
    for _ in range(n):
        px += drift + rnd.gauss(0, vol) - pull * (px - 3600.0)
        times.append(T0 + len(times) / 3.0)
        mids.append(px)
    return times, mids


def measure(times, mids, spread=0.42, horizon=30, bids=None, asks=None):
    return mm.maker_markout(mids, times, horizon=horizon, spread=spread,
                            bids=bids, asks=asks)


def test_break_even_on_a_zero_drift_walk():
    """The null hypothesis. On a fair coin a maker makes exactly nothing, so
    the measurement must land on zero -- and it must do so at every ratio of
    volatility to spread, because spread is the unit it reports in."""
    for vol, spread in ((0.045, 0.42), (0.045, 0.08), (0.15, 0.059)):
        t, m = walk(vol=vol, seed=7)
        r = measure(t, m, spread=spread)
        assert r is not None, (vol, spread)
        assert r["n"] > 100
        assert abs(r["spreads"]) < 1.0, (vol, spread, r)


def test_the_two_sides_agree_on_a_flat_tape():
    """Buy-side and sell-side are measured by identical rules. On a tape with
    no drift they must agree; if they never do, one of them is broken."""
    t, m = walk(vol=0.15, seed=9)
    r = measure(t, m, spread=0.059)
    assert r["split"] < 3.0, r


def test_reverting_tape_pays_the_maker():
    """Positive control: price moves away, then comes back. The maker bought
    the dip, so the mark-out must be positive and large compared with noise."""
    rnd = random.Random(3)
    n = 120_000
    t = [T0 + i / 3.0 for i in range(n)]
    m, px = [], 3600.0
    for _ in range(n):
        px += rnd.gauss(0, 0.045)
        m.append(px)
    # after each quote, add a decaying pull toward the value 60s earlier
    for i in range(180, n):
        m[i] += 0.6 * (m[i - 180] - m[i])
    r = measure(t, m, spread=0.02, horizon=30)
    assert r is not None
    assert r["spreads"] > 0.0, r


def test_trending_tape_punishes_the_maker():
    """Adverse selection: the maker's bid is hit exactly when informed flow is
    selling. On a downtrend every buy is a loser."""
    t, m = walk(drift=-0.01, seed=13)
    r = measure(t, m, spread=0.08, horizon=30)
    assert r is not None
    assert r["spreads"] < 0.0, r


def test_too_few_fills_returns_none_not_a_number():
    """A verdict must never rest on a handful of fills.

    A flat book: bid and ask never move, so the resting quote is never traded
    through. The tool must say None rather than report an average of 0 samples.
    """
    t, m = walk(n=4000, vol=0.045, seed=3)
    flat_b = [3600.0] * len(m)
    flat_a = [3600.5] * len(m)
    assert measure(t, m, spread=0.5, bids=flat_b, asks=flat_a) is None


def ar1(n=200_000, phi=0.0, scale=0.03, spread=0.05, seed=21):
    """A tape with a KNOWN amount of tick-to-tick reversion.

    phi is the tick-to-tick autocorrelation of the return. phi=0 is a random
    walk (a maker must break even). phi<0 means every tick tends to reverse
    the one before it, which is precisely the condition that pays a market
    maker: you get filled on a down-tick, and the next tick comes back up.

    This is the correct positive control. An earlier version of this test used
    a sine wave and asserted a profit; that was wrong, and the tool said so.
    A sine is a CONTINUATION at the moment of the fill -- the price is falling
    and keeps falling -- so a maker who buys every downtick loses on it. The
    tool returning a large negative number there was correct behaviour, not a
    defect.
    """
    rnd = random.Random(seed)
    eps = [rnd.gauss(0, scale) for _ in range(n)]
    r = [0.0] * n
    for i in range(1, n):
        r[i] = phi * r[i - 1] + eps[i]
    times, mids, bids, asks = [], [], [], []
    px = 1000.0
    for i in range(n):
        px += r[i]
        times.append(T0 + i / 3.0)
        mids.append(px)
        bids.append(px - spread / 2)
        asks.append(px + spread / 2)
    return times, mids, bids, asks


def test_reverting_flow_pays_the_maker():
    """The positive control. Give the tool a tape that genuinely pays a maker
    and it must find the money -- otherwise a "no" on his data is meaningless."""
    t, m, b, a = ar1(phi=-0.4)
    r = measure(t, m, spread=0.05, horizon=20, bids=b, asks=a)
    assert r is not None
    assert r["spreads"] > 0.05, r
    assert r["t"] > 5.0, r


def test_the_more_it_reverts_the_more_the_maker_earns():
    """The effect must be monotone in the amount of reversion. A tool that
    reports a number driven by an artefact would not order itself this way."""
    got = []
    for phi in (0.0, -0.2, -0.4, -0.6):
        t, m, b, a = ar1(phi=phi, seed=31)
        r = measure(t, m, spread=0.05, horizon=20, bids=b, asks=a)
        assert r is not None
        got.append(r["spreads"])
    assert got == sorted(got), got
    assert got[0] < 0.05 and got[-1] > 0.15, got
