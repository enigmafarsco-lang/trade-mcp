"""The packaged gradient filter: cells, keep rule and the trailing reference."""

from __future__ import annotations

import numpy as np

from trade_mcp import gradient_filter as gf


def _series(n=6000):
    """A mid that falls, then rallies: the average gradient is negative then positive."""
    mid = np.concatenate([np.linspace(2000, 1980, n // 2), np.linspace(1980, 2005, n // 2)])
    ts = 1_760_000_000 + np.arange(n) * 60          # one tick per minute is enough
    bid = mid - 0.15
    ask = mid + 0.15
    return ts, bid, ask


def test_tag_reports_cells_and_keep_flag():
    ts, bid, ask = _series()
    trades = [{"entry_ts": float(ts[i]), "pnl": 1.0} for i in (1500, 2500, 3500, 5600)]
    rows = gf.tag(trades, ts, bid, ask)
    assert len(rows) == 4
    for row in rows:
        assert row["cell"] in ("neg|strong", "neg|weak", "pos|strong", "pos|weak")
        assert row["kept"] is (row["cell"] == gf.KEEP_CELL)
    # the first half of the series is the falling part: those entries must be "neg"
    assert rows[0]["sign"] == "neg"
    assert rows[-1]["sign"] == "pos"


def test_summary_splits_kept_and_dropped():
    ts, bid, ask = _series()
    trades = [{"entry_ts": float(ts[i]), "pnl": 10.0 if i < 3000 else -10.0}
              for i in (1500, 2500, 3500, 5600)]
    summary = gf.summarise(gf.tag(trades, ts, bid, ask))
    assert summary["kept"]["n"] + summary["dropped"]["n"] == 4
    assert sum(c["n"] for c in summary["cells"].values()) == 4


def test_describe_names_the_parameters():
    text = gf.describe()
    assert "200" in text and "1000" in text and gf.KEEP_CELL in text


def test_tag_carries_the_entry_timestamp():
    ts, bid, ask = _series()
    trades = [{"entry_ts": float(ts[2500]), "pnl": 5.0}]
    row = gf.tag(trades, ts, bid, ask)[0]
    assert row["entry_ts"] == float(ts[2500])
    assert row["pnl"] == 5.0
