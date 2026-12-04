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
