"""Legacy-800 audit helpers: per-day PF rows from engine trades."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location(
        "shape_legacy800_test", ROOT / "scripts" / "shape_legacy800.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_day_rows_pf_and_all_win():
    sl8 = _load()
    day0 = 1790812800.0          # some UTC midnight epoch
    trades = [
        {"entry_ts": day0 + 100, "exit_ts": day0 + 1100, "net_usd": 10.0},
        {"entry_ts": day0 + 200, "exit_ts": day0 + 1200, "net_usd": 5.0},
        {"entry_ts": day0 + 300, "exit_ts": day0 + 1300, "net_usd": 2.0},
        {"entry_ts": day0 + 86400 + 50, "exit_ts": day0 + 86400 + 550, "net_usd": 6.0},
        {"entry_ts": day0 + 86400 + 60, "exit_ts": day0 + 86400 + 660, "net_usd": -3.0},
    ]
    rows = sl8.day_rows(trades)
    assert len(rows) == 2
    assert rows[0]["pf"] == 999.0 and rows[0]["win_pct"] == 100.0 and rows[0]["med_hold_sec"] == 1000
    assert rows[1]["pf"] == 2.0 and rows[1]["net"] == 3.0


def test_day_rows_gross_minus_commission_fallback():
    sl8 = _load()
    day0 = 1790812800.0
    trades = [{"entry_ts": day0 + 1, "exit_ts": day0 + 11,
               "gross_usd": 4.5, "commission_usd": 0.3}]
    rows = sl8.day_rows(trades)
    assert rows[0]["net"] == 4.2 and rows[0]["pf"] == 999.0
