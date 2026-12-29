"""Cost model of the entry grid: spread-only (Alpari Standard, no commission)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ali_entry_grid as grid  # noqa: E402


def test_thirty_point_spread_matches_the_engine_cost():
    # the engine charges $3 per leg per 0.1 lot == $0.30/oz spread, i.e. a no-commission account
    assert grid.real_pnl(100.0, 1, 0.30) == 100.0
    assert grid.real_pnl(100.0, 3, 0.30) == 100.0


def test_wider_spread_costs_one_dollar_per_leg_per_ten_points():
    # 0.10 more spread = $1 per leg at 0.1 lot
    assert grid.real_pnl(100.0, 2, 0.40) == 98.0
    assert grid.real_pnl(100.0, 2, 0.60) == 94.0
    # a tighter spread is a credit
    assert grid.real_pnl(100.0, 1, 0.20) == 101.0
