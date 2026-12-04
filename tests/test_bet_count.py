"""Counting bets, not rows.

Every "n=1345 trades, net +1.991, passed" claim rests on treating 1345 rows
as 1345 observations. They are not. When the exit rule is "hold to the end of
the day", every row of a day closes at the same bar and the same price -- it
is one bet that got counted 1345 times.

The tests below pin that down three ways:

  1. a hold-to-close rule must collapse a day into ONE bet, no matter how many
     burst signals fire;
  2. a random walk with no edge must not produce a significant number;
  3. a tape with a real drift must produce one -- otherwise the check would
     simply reject everything and prove nothing.
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def build(tmp_path: Path, follow: float, seed: int = 1, days: int = 8,
          n: int = 400, drift: float = 0.0, spread: float = 0.42):
    """A 1-minute tape with optional continuation and optional drift."""
    rnd = random.Random(seed)
    px, prev = 3600.0, 0.0
    path = tmp_path / "X_m1.jsonl"
    with open(path, "w") as fh:
        for d in range(days):
            for i in range(n):
                step = rnd.gauss(0, 0.30) + drift
                if abs(prev) > 0.6:
                    step += follow * (1 if prev > 0 else -1)
                o = px
                px += step
                fh.write(json.dumps({"ts": 1796000000 + d * 86400 + i * 60,
                                     "open": o, "high": max(o, px),
                                     "low": min(o, px), "close": px}) + "\n")
                prev = px - o
    (tmp_path / "X_spread.txt").write_text(str(spread))
    return path


def load_mod(name, filename):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def bars_of(path):
    bc = load_mod("bc_t", "bet_count.py")
    return bc.load_bars(path)


# --------------------------------------------------------------- the collapse

def test_hold_to_close_is_one_bet_per_day(tmp_path):
    """Twenty burst signals in a day, all closing at the close: that is one bet."""
    path = build(tmp_path, follow=0.5, days=3)
    bc = load_mod("bc1", "bet_count.py")
    bh = load_mod("bh1", "burst_hold.py")
    days = bc.split_days(bars_of(path))
    for _, db in days:
        n_all, taken = bc.independent_bets(bh, db, ("session", 1.5, 4.0), 0.42)
        assert n_all > 10, "the tape should produce many burst signals"
        assert len(taken) == 1, (
            f"hold-to-the-close must collapse {n_all} signals to 1 bet, "
            f"got {len(taken)}")


def test_every_row_of_a_session_day_exits_at_the_same_price(tmp_path):
    """The mechanical reason the rows are not independent."""
    path = build(tmp_path, follow=0.0, days=2)
    bc = load_mod("bc2", "bet_count.py")
    bh = load_mod("bh2", "burst_hold.py")
    days = bc.split_days(bars_of(path))
    for _, db in days:
        n_all, taken = bc.independent_bets(bh, db, ("session", 1.5, 4.0), 0.42)
        exits = {j for _, j, _ in taken}
        assert exits == {len(db) - 1}
        assert len(exits) == 1


def test_a_trailing_rule_still_collapses_but_keeps_several_bets(tmp_path):
    """A rule that closes intraday leaves more than one bet, but far fewer than rows."""
    path = build(tmp_path, follow=0.5, days=2)
    bc = load_mod("bc3", "bet_count.py")
    bh = load_mod("bh3", "burst_hold.py")
    days = bc.split_days(bars_of(path))
    n_all, taken = bc.independent_bets(bh, days[0][1], ("trail", 1.5, 2.0), 0.42)
    assert n_all > 50
    assert 1 < len(taken) < n_all / 5


# --------------------------------------------------------- significance, both ways

def test_random_walk_shows_no_edge(tmp_path):
    """No continuation, no drift: the day-clustered t must stay quiet."""
    path = build(tmp_path, follow=0.0, seed=7, days=8)
    bc = load_mod("bc4", "bet_count.py")
    days = bc.split_days(bars_of(path))
    moves = [db[-1][4] - db[0][4] for _, db in days]
    t = bc.clustered_t([m - 0.42 for m in moves])
    assert t is not None
    assert abs(t) < 2.0, f"a pure walk produced t={t:+.2f}"


def test_a_real_drift_shows_up(tmp_path):
    """A tape that genuinely trends must be detected, or the check is useless."""
    path = build(tmp_path, follow=0.0, seed=3, days=8, drift=0.05)
    bc = load_mod("bc5", "bet_count.py")
    days = bc.split_days(bars_of(path))
    moves = [db[-1][4] - db[0][4] for _, db in days]
    t = bc.clustered_t([m - 0.42 for m in moves])
    assert t is not None and t > 4.0, f"missed a real drift, t={t}"


def test_min_detectable_scales_with_days(tmp_path):
    """Four times the days halves the smallest edge the data can prove."""
    bc = load_mod("bc6", "bet_count.py")
    a = bc.min_detectable(2.0, 8)
    b = bc.min_detectable(2.0, 32)
    assert abs(b - a / 2) < 1e-9


def test_days_needed_is_infinite_when_the_edge_is_not_positive():
    bc = load_mod("bc7", "bet_count.py")
    assert bc.days_needed(2.0, 0.0) is None
    assert bc.days_needed(2.0, -1.0) is None
    need = bc.days_needed(2.0, 1.0)
    assert need == 16.0


# ------------------------------------------------------------------- end to end

def test_cli_prints_inflation_ratio(tmp_path):
    (tmp_path / "m1").mkdir()
    build(tmp_path / "m1", follow=0.55, seed=1, days=6)
    for f in (tmp_path / "m1").glob("X_m1.jsonl"):
        f.rename(tmp_path / "m1" / "EDGE_i_m1.jsonl")
    (tmp_path / "m1" / "EDGE_i_spread.txt").write_text("0.42")

    out = subprocess.run(
        [sys.executable, str(SCRIPTS / "bet_count.py"),
         "--m1-dir", str(tmp_path / "m1"), "--train", "2", "--min-days", "5"],
        capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    assert "شرط مستقل" in out.stdout
    assert "تورم" in out.stdout
    assert "صبح بخر، شب بفروش" in out.stdout


def test_cli_reports_rows_far_exceeding_bets(tmp_path):
    """The whole point: rows >> bets for a hold-to-close rule."""
    (tmp_path / "m1").mkdir()
    build(tmp_path / "m1", follow=0.55, seed=2, days=6)
    (tmp_path / "m1" / "X_m1.jsonl").rename(tmp_path / "m1" / "SYM_i_m1.jsonl")
    (tmp_path / "m1" / "SYM_i_spread.txt").write_text("0.42")

    bc = load_mod("bc8", "bet_count.py")
    bh = load_mod("bh8", "burst_hold.py")
    days = bc.split_days(bc.load_bars(tmp_path / "m1" / "SYM_i_m1.jsonl"))
    rows = sum(bc.independent_bets(bh, db, ("session", 1.5, 4.0), 0.42)[0]
               for _, db in days)
    bets = sum(len(bc.independent_bets(bh, db, ("session", 1.5, 4.0), 0.42)[1])
               for _, db in days)
    assert bets == len(days), "one bet per day for a hold-to-close rule"
    assert rows / bets > 20, f"expected a big inflation, got {rows}/{bets}"
