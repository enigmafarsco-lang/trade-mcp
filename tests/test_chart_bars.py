"""Tests for chart_1m bar loading and the synthetic-tick reconstruction."""

from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from trade_mcp import chart_bars
from trade_mcp import countertrend_basket as basket

ROOT = Path(__file__).resolve().parents[1]
DEC_CHART = ROOT / "history" / "2026-12" / "chart_1m.csv.gz"
DEC_TICKS = ROOT / "history" / "2026-12" / "ticks.csv.gz"

pytestmark = pytest.mark.skipif(not DEC_CHART.exists(), reason="history/2026-12 is not available")


def _window(rows, dfrom: str, dto: str):
    from datetime import datetime, timezone
    lo = datetime.fromisoformat(dfrom).replace(tzinfo=timezone.utc).timestamp()
    hi = datetime.fromisoformat(dto).replace(tzinfo=timezone.utc).timestamp() + 86400
    return [r for r in rows if lo <= r[0] < hi]


def test_chart_bars_reproduce_the_tick_bars():
    if not DEC_TICKS.exists():
        pytest.skip("no ticks for 2026-12")
    rows = _window(chart_bars._read_chart_csv(DEC_CHART), "2026-12-07", "2026-12-08")
    from_csv = chart_bars.build_bars(rows)
    ts, bid, ask = basket.load_points([str(DEC_TICKS)])
    from_ticks = basket.minute_bars(ts, bid, ask, dfrom="2026-12-07", dto="2026-12-08")
    assert basket.count_bars(from_csv) == basket.count_bars(from_ticks) > 100
    for key in ("O", "H", "L", "C", "N"):
        a, b = from_csv[key], from_ticks[key]
        assert len(a) == len(b)
        for i in range(len(a)):
            if b[i] == b[i]:  # not NaN
                assert a[i] == pytest.approx(float(b[i]), abs=1e-6)


def test_synthetic_ticks_rebuild_the_same_minutes():
    rows = _window(chart_bars._read_chart_csv(DEC_CHART), "2026-12-10", "2026-12-10")
    bars = chart_bars.build_bars(rows)
    ts, bid, ask = chart_bars.synthetic_ticks(bars, max_ticks_per_bar=10000)
    again = basket.minute_bars(ts, bid, ask)
    assert basket.count_bars(again) == basket.count_bars(bars)
    for key in ("O", "H", "L", "C", "N"):
        a, b = bars[key], again[key]
        for i in range(len(a)):
            if b[i] == b[i]:
                assert a[i] == pytest.approx(float(b[i]), abs=1e-6)


def test_weekend_gap_minutes_stay_empty():
    # Friday 2026-12-11 .. Monday 2026-12-14: Saturday/Sunday must stay NaN, not flat bars
    rows = _window(chart_bars._read_chart_csv(DEC_CHART), "2026-12-11", "2026-12-14")
    bars = chart_bars.build_bars(rows)
    assert basket.count_bars(bars) > 100          # Fri + Mon carry bars
    n = len(bars["C"])
    assert n > 3 * 1440                            # the continuous axis spans the weekend
    weekend = [i for i in range(n)
               if 1440 <= i < 2 * 1440 and bars["C"][i] == bars["C"][i]]
    assert weekend == []


def test_month_chart_files_are_discovered():
    months = dict(chart_bars.month_chart_files(ROOT / "history"))
    assert "2026-12" in months
    assert str(months["2026-12"]).endswith("chart_1m.csv.gz")
