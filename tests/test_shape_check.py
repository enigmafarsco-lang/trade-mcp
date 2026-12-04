"""The flip test: a real edge must not survive being mirrored.

If a rule makes money because it knows the direction, flipping every trade
must flip the sign. If flipping every trade STILL makes money, the profit was
never directional -- it came from the exit rule closing the two sides
differently.

The arithmetic behind it, which is exact rather than statistical: with a
symmetric exit (hold to the close, no stop) main(a) + main(flip(a)) = 0 to
within 1e-9. With a stop, that sum is no longer zero, and the distance from
zero is the size of the manufactured edge.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def tape(tmp_path: Path, drift: float, seed: int = 1, days: int = 4,
         n: int = 480, name: str = "X"):
    rnd = random.Random(seed)
    px = 3600.0
    path = tmp_path / f"{name}_m1.jsonl"
    with open(path, "w") as fh:
        for d in range(days):
            for i in range(n):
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


# --------------------------------------------------------------- the identity

def test_symmetric_exit_means_flip_cancels_exactly(tmp_path):
    """With no stop, a trade and its mirror must sum to zero. Exactly."""
    path = tape(tmp_path, drift=0.11)
    sc = load_mod("sc1", "shape_check.py")
    bh = load_mod("bh1", "burst_hold.py")
    days = sc.by_day(sc.load_bars(path))

    orig, flipd = sc.paired(bh, days, lambda db: bh.burst_events(db, 1.5), 10 ** 9)
    assert len(orig) == len(flipd) > 100
    for a, b in zip(orig, flipd):
        assert abs(a + b) < 1e-9, "a trade and its mirror must cancel exactly"


def test_a_stop_creates_a_floor_under_every_trade(tmp_path):
    """The mechanism: a stopped loss is capped, an open winner is not."""
    path = tape(tmp_path, drift=0.11, days=1, seed=1)
    bh = load_mod("bh2", "burst_hold.py")
    sc = load_mod("sc2", "shape_check.py")
    db = sc.by_day(sc.load_bars(path))[0][1]

    entry = db[100][4]
    long_val = bh.measure_session(db, [(100, +1, 0.0, 1.0)], 4.0)[0]
    short_val = bh.measure_session(db, [(100, -1, 0.0, 1.0)], 4.0)[0]

    # On a strongly rising day the long keeps the trend and the short is
    # stopped -- so BOTH can be positive loss terms at the same time.
    assert long_val > 0
    assert short_val >= -4.0 - 1e-9
    assert long_val + short_val > 0


def test_the_manufactured_edge_grows_with_the_stop_being_tight(tmp_path):
    """A tighter stop manufactures more, not less. That is the tell."""
    path = tape(tmp_path, drift=0.11, seed=3)
    bh = load_mod("bh3", "burst_hold.py")
    sc = load_mod("sc3", "shape_check.py")
    days = sc.by_day(sc.load_bars(path))
    evs_of = lambda db: bh.burst_events(db, 1.5)   # noqa: E731

    tight = sc.summarise(*sc.paired(bh, days, evs_of, 4.0), spread=0.42)
    loose = sc.summarise(*sc.paired(bh, days, evs_of, 8.0), spread=0.42)
    none = sc.summarise(*sc.paired(bh, days, evs_of, 10 ** 9), spread=0.42)

    assert abs(none["sum"]) < 1e-9, "no stop must produce no manufactured edge"
    assert tight["sum"] > loose["sum"] > 0, (
        "a tighter stop must manufacture more, not less")


def test_no_manufactured_edge_on_a_flat_tape(tmp_path):
    """No trend, no asymmetry: the flip sum stays near zero even with a stop."""
    path = tape(tmp_path, drift=0.0, seed=5, days=4)
    bh = load_mod("bh4", "burst_hold.py")
    sc = load_mod("sc4", "shape_check.py")
    days = sc.by_day(sc.load_bars(path))
    v = sc.summarise(*sc.paired(bh, days, lambda db: bh.burst_events(db, 1.5), 4.0),
                     spread=0.42)
    assert abs(v["sum"]) < 2.0, (
        f"flat tape manufactured {v['sum']:.2f} spreads")


# ------------------------------------------------------------------- the report

def test_cli_prints_the_verdict_and_the_zero_identity(tmp_path):
    tape(tmp_path, drift=0.11, seed=2, days=4, name="T")
    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "shape_check.py"),
         "--m1-dir", str(tmp_path), "--trigger", "1.5", "--stop", "0", "4"],
        capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    assert "گیت پنجم" in out.stdout
    assert "برگشته" in out.stdout
    assert "جمع" in out.stdout and "ضربه" in out.stdout


def test_flip_reverses_side_and_keeps_everything_else():
    sc = load_mod("sc5", "shape_check.py")
    evs = [(10, +1, 0.5, 1.0), (30, -1, -0.2, 1.0)]
    assert sc.flip(evs) == [(10, -1, 0.5, 1.0), (30, +1, -0.2, 1.0)]


# ------------------------------------------- the three bugs his run exposed

def test_manufactured_column_is_the_sum_not_the_edge():
    """CRUDEF7 had sum -0.003 printed as '+3.72x'. The column was the edge.

    The edge is orig-flip. The manufactured effect is orig+flip. Printing one
    under the other's name is the worst kind of error: it looks like a result.
    """
    sc = load_mod("sc6", "shape_check.py")
    # a symmetric pair: edge +1, mirror -1, so edge = 2 and sum = 0
    orig, flipd = [1.0, 1.0], [-1.0, -1.0]
    v = sc.summarise(orig, flipd, spread=1.0)
    assert abs(v["sum"]) < 1e-12, "the manufactured effect must be the sum"
    assert abs(v["orig"] - v["flip"]) > 0, "the edge is a different quantity"


def test_stop_never_hit_is_reported_not_hidden(tmp_path):
    """If the day never moves far enough, the stop is absent from the test."""
    path = tape(tmp_path, drift=0.0, seed=9, days=2, n=200)
    bh = load_mod("bh5", "burst_hold.py")
    sc = load_mod("sc7", "shape_check.py")
    days = sc.by_day(sc.load_bars(path))
    evs_of = lambda db: bh.burst_events(db, 1.5)   # noqa: E731
    hits, total = sc.stop_ever_hit(days, evs_of, 1000.0)
    assert total > 0
    assert hits == 0, "a 1000-point stop cannot fire on a 0.30-vol walk"
    # and with no stop in play, the sum must be exactly zero -- not "safe"
    v = sc.summarise(*sc.paired(bh, days, evs_of, 1000.0), spread=0.42)
    assert abs(v["sum"]) < 1e-9


def test_scales_are_spreads_so_the_threshold_means_something(tmp_path):
    """BITCOIN's +86.5 points on an 89.4 spread is ~1 spread, not 86."""
    sc = load_mod("sc8", "shape_check.py")
    v = sc.summarise([43.951, 43.0], [42.588, 43.0], spread=89.4)
    expected = ((43.951 + 42.588) + (43.0 + 43.0)) / 2 / 89.4
    assert abs(v["sum"] - expected) < 1e-9
    assert v["sum"] < 1.1, "in spreads this is about one spread, tests the units"


def test_a_clean_symbol_is_not_flagged(tmp_path):
    """Symmetry must survive: no stop means no manufactured profit, ever."""
    path = tape(tmp_path, drift=0.0, seed=11, days=3, n=300)
    bh = load_mod("bh6", "burst_hold.py")
    sc = load_mod("sc9", "shape_check.py")
    days = sc.by_day(sc.load_bars(path))
    v = sc.summarise(*sc.paired(bh, days, lambda db: bh.burst_events(db, 1.5), 10 ** 9),
                     spread=0.42)
    assert abs(v["sum"]) < 1e-9
