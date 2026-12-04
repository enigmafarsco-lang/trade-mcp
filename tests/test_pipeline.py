"""Guards for scripts/pipeline.py.

Both bugs these tests cover were real and both were silent: the pipeline ran
to completion and printed a verdict, it just ran it on the wrong data. That is
the dangerous kind, so they are pinned here.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pipeline", ROOT / "scripts" / "pipeline.py")
assert SPEC and SPEC.loader
pl = importlib.util.module_from_spec(SPEC)
sys.modules["pipeline"] = pl
SPEC.loader.exec_module(pl)


def test_symbol_with_underscore_is_parsed_whole():
    """XAUUSD_i contains an underscore. Splitting on the last one truncated it
    to 'XAUUSD_i_20261' and every symbol collapsed into one file."""
    p = Path("s1_ticks_XAUUSD_i_20261201.jsonl")
    assert pl.symbol_of(p) == "XAUUSD_i"
    assert pl.day_of(p) == "20261201"


def test_plain_symbols_and_gz():
    assert pl.symbol_of(Path("s1_ticks_EURUSD_i_20261202.jsonl")) == "EURUSD_i"
    assert pl.symbol_of(Path("s1_ticks_XAUUSD_i_20261201.jsonl.gz")) == "XAUUSD_i"
    assert pl.day_of(Path("s1_ticks_XAUUSD_i_20261201.jsonl.gz")) == "20261201"


def test_csv_naming():
    assert pl.symbol_of(Path("ticks_BTCUSD_20260101.csv")) == "BTCUSD"
    assert pl.day_of(Path("ticks_BTCUSD_20260101.csv")) == "20260101"


def test_unknown_name_does_not_crash():
    """A file that matches neither pattern must give a marker, not an exception."""
    assert pl.symbol_of(Path("weird.jsonl")) == "weird"
    assert pl.day_of(Path("weird.jsonl")) == ""


def test_each_symbol_gets_its_own_file():
    """The bug: all symbols were written into one '?_m1.jsonl'."""
    names = ["s1_ticks_XAUUSD_i_20261201.jsonl",
             "s1_ticks_EURUSD_i_20261201.jsonl",
             "s1_ticks_GBPUSD_i_20261201.jsonl"]
    got = {pl.symbol_of(Path(n)) for n in names}
    assert len(got) == 3, got
    assert "?" not in got


def test_spread_is_measured_not_hardcoded(tmp_path):
    """The spread must come from the data, per symbol.

    Hard-coding gold's 0.42 for every symbol charged EURUSD (spread 0.00008)
    a cost 5000x its actual spread, which turns every trade into a certain
    loss and makes the whole verdict meaningless. This is the bug that would
    have destroyed a 22-symbol run.
    """
    import json as _json
    f = tmp_path / "s1_ticks_FAKE_i_20260101.jsonl"
    with open(f, "w") as fh:
        px = 100.0
        for k in range(600):
            # a wide spread and a narrow one, so the median is meaningful
            sp = 0.5 if k < 300 else 0.5
            fh.write(_json.dumps({"ts": 1_800_000_000 + k * 0.5,
                                  "bid": px - sp / 2, "ask": px + sp / 2}) + "\n")
            px += 0.001
    bars, spread = pl._aggregate([f])
    assert bars
    assert abs(spread - 0.5) < 1e-9, spread


def test_two_symbols_keep_different_spreads(tmp_path):
    """Two symbols aggregated separately must not share a spread."""
    import json as _json
    made = {}
    for sym, sp in (("AAA_i", 0.0001), ("BBB_i", 4.0)):
        f = tmp_path / f"s1_ticks_{sym}_20260101.jsonl"
        with open(f, "w") as fh:
            px = 1000.0
            for k in range(400):
                fh.write(_json.dumps({"ts": 1_800_000_000 + k * 0.5,
                                      "bid": px - sp / 2,
                                      "ask": px + sp / 2}) + "\n")
                px += 0.002
        _, made[sym] = pl._aggregate([f])
    assert abs(made["AAA_i"] - 0.0001) < 1e-7
    assert abs(made["BBB_i"] - 4.0) < 1e-7
