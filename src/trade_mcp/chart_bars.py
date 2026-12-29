"""Minute bars straight from ``history/<month>/chart_1m.csv.gz`` (+ optional synthetic ticks).

The studio normally builds bars from ticks. Some months on disk only kept the
1-minute chart file (``minute_ts,open,high,low,close,ticks``) and no ``ticks.csv.gz``.
That file is enough to run the basket engine unchanged, because the engine only needs

* ``O/H/L/C`` per minute (mid price) and the tick *count* of the minute (the weight of
  the session VWAP / sigma),

and both are in the CSV. ``load_chart_bars`` reproduces ``countertrend_basket.minute_bars``
bit-for-bit on the months that do have ticks (checked in ``tests/test_chart_bars.py``:
max |diff| < 1e-9 on O/H/L/C and identical trade lists).

Because the MA2-gradient study needs a *tick* series, ``synthetic_ticks`` rebuilds one from
the bars: ``N`` ticks per minute walking the path ``O→L→H→C`` (down bars) or
``O→H→L→C`` (up bars), where ``N`` is the real tick count of that minute. Averages over
1000-5000 ticks are stable under that reconstruction; ``tests/test_chart_bars.py`` and the
report script compare it against the real ticks on the months that have both.
"""

from __future__ import annotations

import csv
import gzip
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:  # pragma: no cover - plain python3 fallback
    np = None  # type: ignore[assignment]

CSV_NAME = "chart_1m.csv.gz"


def _read_chart_csv(path: Path) -> list[tuple[int, float, float, float, float, float]]:
    opener = gzip.open if str(path).endswith(".gz") else open
    rows: list[tuple[int, float, float, float, float, float]] = []
    with opener(path, "rt") as handle:  # type: ignore[operator]
        reader = csv.DictReader(handle)
        for row in reader:
            try:
                stamp = int(float(row["minute_ts"]))
                rows.append((stamp, float(row["open"]), float(row["high"]), float(row["low"]),
                             float(row["close"]), float(row.get("ticks") or 1.0)))
            except (KeyError, TypeError, ValueError):
                continue
    return rows


def chart_csv_for(month_dir: Path) -> Path | None:
    """``history/2026-09`` -> ``history/2026-09/chart_1m.csv.gz`` (or None)."""
    candidate = Path(month_dir) / CSV_NAME
    return candidate if candidate.exists() else None


def rows_from_ticks(path: str | Path) -> list[tuple[int, float, float, float, float, float]]:
    """The same rows (minute, O, H, L, C, tick-count) taken from a ticks file."""
    from trade_mcp import countertrend_basket as basket

    ts, bid, ask = basket.load_points([str(path)])
    bars = basket.minute_bars(ts, bid, ask)
    m0 = int(bars["m0"])
    rows: list[tuple[int, float, float, float, float, float]] = []
    for i in range(len(bars["C"])):
        if not (bars["C"][i] == bars["C"][i]):  # NaN gap
            continue
        rows.append((int((m0 + i) * 60), float(bars["O"][i]), float(bars["H"][i]),
                     float(bars["L"][i]), float(bars["C"][i]), float(bars["N"][i])))
    return rows


def load_chart_bars(paths: Sequence[str | Path]) -> dict[str, Any]:
    """Build the same bar dict ``countertrend_basket.minute_bars`` returns."""
    rows: list[tuple[int, float, float, float, float, float]] = []
    for item in paths:
        rows.extend(_read_chart_csv(Path(item)))
    return build_bars(rows)


def build_bars(rows: Sequence[tuple[int, float, float, float, float, float]]) -> dict[str, Any]:
    """Continuous minute axis from ``(minute_ts, O, H, L, C, ticks)`` rows."""
    rows = list(rows)
    if not rows:
        raise ValueError("no rows to build bars from")
    rows.sort(key=lambda r: r[0])
    if np is None:  # pragma: no cover - plain python3 fallback
        raise RuntimeError("chart bars need numpy in this build")
    m0 = rows[0][0] // 60
    n = rows[-1][0] // 60 - m0 + 1
    o = np.full(n, np.nan)
    h = np.full(n, np.nan)
    low = np.full(n, np.nan)
    c = np.full(n, np.nan)
    count = np.zeros(n)
    for stamp, oo, hh, ll, cc, ticks in rows:
        i = stamp // 60 - m0
        o[i], h[i], low[i], c[i], count[i] = oo, hh, ll, cc, ticks

    typical = (h + low + c) / 3.0
    vwap = np.full(n, np.nan)
    sigma = np.full(n, np.nan)
    hours = np.full(n, -1, dtype=np.int64)
    sess_min = np.full(n, -1, dtype=np.int64)
    day_open = np.full(n, np.nan)
    days: list[str] = []
    cur: str | None = None
    s_n = s_p = s_p2 = 0.0
    sm = 0
    running_open = float("nan")
    for i in range(n):
        stamp = datetime.fromtimestamp(int((m0 + i) * 60), tz=timezone.utc)
        day = stamp.strftime("%Y-%m-%d")
        days.append(day)
        if not np.isfinite(c[i]):
            continue
        if day != cur:
            cur = day
            s_n = s_p = s_p2 = 0.0
            sm = 0
            running_open = float(o[i]) if np.isfinite(o[i]) else float(c[i])
        hours[i] = stamp.hour
        sess_min[i] = sm
        day_open[i] = running_open
        sm += 1
        if s_n > 0:
            v = s_p / s_n
            vwap[i] = v
            sigma[i] = float(np.sqrt(max(s_p2 / s_n - v * v, 0.0)))
        if np.isfinite(typical[i]) and count[i] > 0:
            s_n += count[i]
            s_p += typical[i] * count[i]
            s_p2 += typical[i] * typical[i] * count[i]
    return dict(m0=m0, O=o, H=h, L=low, C=c, N=count, vwap=vwap, sigma=sigma,
                hours=hours, sess_min=sess_min, day_open=day_open, day=days)


def synthetic_ticks(bars: dict[str, Any], max_ticks_per_bar: int = 400) -> tuple[Any, Any, Any]:
    """(ts, bid, ask) tick arrays that rebuild the very same bars.

    Every finite minute emits ``min(N, max_ticks_per_bar)`` ticks whose extreme path is
    O→L→H→C (down bar) or O→H→L→C (up bar); the count keeps the minute's real weight
    (capped for the very busy minutes so the arrays stay small).
    """
    if np is None:  # pragma: no cover
        raise RuntimeError("synthetic ticks need numpy")
    m0 = int(bars["m0"])
    stamps: list[Any] = []
    prices: list[Any] = []
    n = len(bars["C"])
    for i in range(n):
        close = float(bars["C"][i])
        if not np.isfinite(close):
            continue
        open_ = float(bars["O"][i]) if np.isfinite(bars["O"][i]) else close
        high = float(bars["H"][i]) if np.isfinite(bars["H"][i]) else close
        low = float(bars["L"][i]) if np.isfinite(bars["L"][i]) else close
        count = int(max(1, min(max_ticks_per_bar, round(float(bars["N"][i] or 1)))))
        path = (open_, low, high, close) if close <= open_ else (open_, high, low, close)
        anchors = np.asarray(path, dtype=np.float64)
        steps = np.linspace(0.0, 3.0, count, endpoint=True)
        seg = np.minimum(steps.astype(int), 2)
        frac = steps - seg
        values = anchors[seg] + (anchors[seg + 1] - anchors[seg]) * frac
        # the minute's O/H/L/C must appear exactly, otherwise the rebuilt bar is off
        values[0] = anchors[0]
        values[-1] = anchors[3]
        if count >= 4:
            values[int(np.argmin(np.abs(steps - 1.0)))] = anchors[1]
            values[int(np.argmin(np.abs(steps - 2.0)))] = anchors[2]
        stamps.append((m0 + i) * 60 + np.linspace(0, 59, count, endpoint=False))
        prices.append(values)
    ts = np.concatenate(stamps) if stamps else np.array([])
    mid = np.concatenate(prices) if prices else np.array([])
    order = np.argsort(ts, kind="stable")
    ts, mid = ts[order], mid[order]
    return ts, mid, mid


def month_chart_files(root: str | Path) -> list[tuple[str, Path]]:
    """[(month, chart_1m path)] sorted, for every ``history/<YYYY-MM>`` folder."""
    out: list[tuple[str, Path]] = []
    for month_dir in sorted(Path(root).glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]")):
        path = chart_csv_for(month_dir)
        if path is not None:
            out.append((month_dir.name, path))
    return out


def iter_chart_rows(paths: Iterable[str | Path]) -> Iterable[dict[str, Any]]:  # pragma: no cover
    for item in paths:
        for stamp, oo, hh, ll, cc, ticks in _read_chart_csv(Path(item)):
            yield {"minute_ts": stamp, "open": oo, "high": hh, "low": ll, "close": cc, "ticks": ticks}
