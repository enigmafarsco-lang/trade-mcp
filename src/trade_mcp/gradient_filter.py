"""The gradient filter, packaged so any engine's trades can be tagged with it.

The filter does not look at the trade at all — only at the **quote stream** at the moment of
the entry. Given the 1-second bid/ask series it builds the same two series the basket
research uses and asks one question: *is the average MA2 gradient negative and bigger than
this month's own average |avgG| at this second?*

1. ``ma2[i]``  = mean of mid over the last ``ma2_n`` ticks (200),
2. ``grad[i]`` = ``ma2[i] − ma2[i − g2_n]`` (``g2_n`` = 4),
3. ``avgG[i]`` = mean of ``grad`` over the last ``ga2_w`` ticks (1000) — the "average
   gradient",
4. ``slope[i]``= ``avgG[i] − avgG[i − slope_n]`` (``slope_n`` = 100),
5. ``ref[i]``  = mean of ``|avgG|`` over the ticks **from the start of that month up to i**
   (no look-ahead; ``ref="month"`` uses the whole month and is research-only),
6. the cell is ``sign(avgG)`` × ("strong" if ``|avgG| > ref``) and the filter keeps
   ``neg|strong``.

Everything here is a thin, documented layer over :mod:`trade_mcp.basket_gradient`.
"""

from __future__ import annotations

from typing import Any, Sequence

from . import basket_gradient

FILTER_PARAMS: dict[str, Any] = {"ma2_n": 200, "g2_n": 4, "ga2_w": 1000, "slope_n": 100,
                                 "ref": "trailing"}
KEEP_CELL = "neg|strong"


def describe() -> str:
    """The filter in one block of text (printed by the CLI)."""
    return (
        "MA2 window 200 ticks · gradient step 4 ticks · averaging window 1000 ticks · "
        "slope length 100 ticks\n"
        "cell = sign(avgG) × (|avgG| above this month's running mean |avgG|)\n"
        f"keep = {KEEP_CELL} (negative average gradient, stronger than the month's own "
        "average)\n"
        "reference is the running mean of |avgG| from the month start to the entry tick "
        "(no look-ahead)"
    )


def tag(trades: Sequence[dict[str, Any]], ts: Sequence[float], bid: Sequence[float],
        ask: Sequence[float], params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """One row per trade: the cell it falls in, and whether the filter keeps it.

    ``trades`` needs ``entry_ts`` (epoch seconds, UTC) and may carry ``pnl``.
    """
    cfg = dict(FILTER_PARAMS)
    if params:
        cfg.update(params)
    rows = basket_gradient.month_relative_features(trades, ts, bid, ask, cfg)["rows"]
    for trade, row in zip(trades, rows):
        row["entry_ts"] = trade.get("entry_ts")
        row["pnl"] = float(row.get("pnl") or trade.get("pnl") or 0.0)
        row["date"] = row.get("date") or trade.get("date") or ""
    for row in rows:
        row["cell"] = f"{row.get('sign')}|{row.get('abs_rel')}"
        row["kept"] = row["cell"] == KEEP_CELL
    return rows


def is_kept(row: dict[str, Any], keep: str = KEEP_CELL) -> bool:
    return f"{row.get('sign')}|{row.get('abs_rel')}" == keep


def summarise(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """How many trades the filter keeps and what they earned, per cell."""
    cells: dict[str, dict[str, Any]] = {}
    for row in rows:
        cell = row.get("cell") or "?"
        bucket = cells.setdefault(cell, {"n": 0, "pnl": 0.0, "kept": cell == KEEP_CELL})
        bucket["n"] += 1
        bucket["pnl"] += float(row.get("pnl") or 0.0)
    kept = [row for row in rows if row.get("kept")]
    dropped = [row for row in rows if not row.get("kept")]
    return {"cells": dict(sorted(cells.items())),
            "kept": {"n": len(kept), "pnl": round(sum(float(r.get("pnl") or 0.0)
                                                      for r in kept), 2)},
            "dropped": {"n": len(dropped), "pnl": round(sum(float(r.get("pnl") or 0.0)
                                                            for r in dropped), 2)}}
