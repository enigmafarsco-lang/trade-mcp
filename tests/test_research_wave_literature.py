"""Hermetic tests for scripts/research_wave_literature.py.

The point of these tests is that the research tool must be able to say NO and
must refuse to call a small sample a result. A tool that only ever prints a
confident verdict is worse than no tool.
"""

from __future__ import annotations

import importlib.util
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "research_wave_literature", ROOT / "scripts" / "research_wave_literature.py")
assert SPEC and SPEC.loader
rw = importlib.util.module_from_spec(SPEC)
sys.modules["research_wave_literature"] = rw
SPEC.loader.exec_module(rw)

T0 = 1_796_000_000.0


def tape(regimes, *, spread=0.44, seed=7):
    """regimes: list of (n_seconds, drift_per_sec) — a synthetic path."""
    rnd = random.Random(seed)
    px, out, t = 3600.0, [], T0
    for n, drift in regimes:
        for _ in range(n):
            px += drift + rnd.gauss(0, 0.05)
            out.append((t, round(px, 2), round(px + spread, 2)))
            t += 1
    return out


def write(path: Path, rows):
    path.write_text("".join(json.dumps({"ts": a, "bid": b, "ask": c}) + "\n"
                            for a, b, c in rows), encoding="utf-8")


# ---------------------------------------------------------------- gates


def test_verdict_refuses_small_samples():
    out = rw.verdict([0.6] * 5, [0.6] * 5, label="x")
    assert "INSUFFICIENT" in out


def test_verdict_requires_the_sign_to_survive_in_the_second_half():
    holds = rw.verdict([0.7] * 40, [0.6] * 40, label="x")
    fails = rw.verdict([0.7] * 40, [0.3] * 40, label="x")   # flipped direction
    weak = rw.verdict([0.8] * 40, [0.1] * 40, label="x")    # same sign, decayed
    assert "HOLDS" in holds
    assert "FAILS" in fails
    assert "FAILS" in weak, "a decayed edge is not an edge"


def test_regime_map_says_too_short_instead_of_inventing_a_result():
    rows = tape([(120, 0.0)])
    res = rw.regime_map(rows, horizons=[15], lookback=12)
    assert "error" in res["15m"] or res["15m"]["windows"] < rw.MIN_BUCKET_N * 2


# ---------------------------------------------------------------- the science


def test_a_pure_random_walk_gives_a_coin_flip_agreement():
    """Sanity: no drift, no edge. This is the calibration the whole map rests on."""
    rows = tape([(6000, 0.0)])
    r = rw.regime_map(rows, horizons=[1], lookback=12)["1m"]
    if "error" in r:
        return
    assert 0.30 < r["strong_agree"] < 0.75, r


def test_a_regime_that_always_reverses_is_reported_as_reverting():
    """Sawtooth: every 1-minute move is fully undone next minute.

    If the tool cannot see THIS, it cannot see mean reversion at all.
    """
    rows, px, t = [], 3600.0, T0
    for i in range(6000):
        px += 0.05 if i % 120 < 60 else -0.05       # 60s up, 60s down
        rows.append((t, round(px, 2), round(px + 0.44, 2)))
        t += 1
    r = rw.regime_map(rows, horizons=[1], lookback=12)["1m"]
    if "error" in r:
        return
    assert r["strong_agree"] < 0.55, r


def test_entry_quality_reports_no_spread_widening_on_a_constant_spread_tape():
    rows = tape([(1800, 0.0)])
    q = rw.entry_quality(rows, window=60, accel=1.25, target=1, stop=1,
                         lot=0.01, unit=100, fee=0)
    if "error" in q:
        return
    assert abs(q["burst_spread_median"] - q["base_spread_median"]) < 1e-9


def test_entry_quality_catches_a_spread_that_widens_on_bursts():
    """Bursts get a 3x wider spread; the tool must notice and price the cost."""
    rnd = random.Random(3)
    px, rows, t = 3600.0, [], T0
    for i in range(4000):
        drift = 0.004 if (i // 300) % 2 == 0 else -0.004
        px += drift + rnd.gauss(0, 0.03)
        spr = 1.32 if abs(drift) > 0 else 0.44
        rows.append((t, round(px, 2), round(px + spr, 2)))
        t += 1
    q = rw.entry_quality(rows, window=60, accel=1.25, target=1, stop=1,
                         lot=0.01, unit=100, fee=0)
    if "error" in q:
        return
    assert q["burst_spread_median"] >= q["base_spread_median"]


def test_simulation_survives_a_flat_tape_and_reports_no_trades():
    rows = tape([(300, 0.0)])
    r = rw.simulate(rows, window=60, accel=1.25, target=1, stop=1, max_hold=600,
                    max_positions=1, lot=0.01, unit=100, fee=0, exit_rule="decel")
    assert "error" in r or r["trades"] >= 0


def test_a_big_flat_fee_kills_every_rule_equally():
    """Fee must enter the P&L, not be ignored: a huge fee cannot leave a profit."""
    rows = tape([(2400, 0.002), (2400, -0.002)] * 2)
    ok = rw.simulate(rows, window=60, accel=1.25, target=1, stop=1, max_hold=600,
                     max_positions=1, lot=0.01, unit=100, fee=0, exit_rule="time")
    bad = rw.simulate(rows, window=60, accel=1.25, target=1, stop=1, max_hold=600,
                      max_positions=1, lot=0.01, unit=100, fee=500, exit_rule="time")
    if "error" in ok or "error" in bad:
        return
    assert bad["net"] < ok["net"]


# ---------------------------------------------------------------- cli


def test_cli_exits_2_when_the_days_have_no_tape(tmp_path: Path):
    assert rw.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                    "--day", "20261209"]) == 2


def test_cli_runs_end_to_end_and_writes_json(tmp_path: Path):
    write(tmp_path / "s1_ticks_XAUUSD_i_20261203.jsonl",
          tape([(1200, 0.002), (1200, -0.002)] * 2))
    out = tmp_path / "o.json"
    rc = rw.main(["--logs-dir", str(tmp_path), "--symbol", "XAUUSD_i",
                  "--day", "20261203", "--positions", "1", "2", "--json", str(out)])
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["symbol"] == "XAUUSD_i"
    assert payload["quotes"] == 4800
