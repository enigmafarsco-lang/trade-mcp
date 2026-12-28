"""Relation between the smoothed MA2 gradient of the tick stream and the basket engine.

The studio's spike pane draws, on the tick (mid) chart:

* ``MA2``   - moving average of mid over ``ma2_n`` ticks (default 1000),
* ``G``     - the gradient of MA2 over ``g2_n`` ticks (default 4),
* ``avgG``  - the average of that gradient over ``ga2_w`` ticks (default 1000,
  allowed up to 5000),
* slope     - the change of ``avgG`` over ``slope_n`` ticks (default
  ``ga2_w // 10``), i.e. the slope of the average-gradient line itself.

This module answers the question "does any of it say anything about the baskets?": for
every basket trade it samples ``avgG`` and its slope at the entry tick and then splits
the trades by the sign of the gradient and the sign of the slope (a 2x2 matrix), by the
sign alone, and into slope quintiles. Each bucket gets count / win rate / net / PF.

Both numpy and pure python are supported (the studio has to run on a plain python3).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Sequence
from typing import Any

try:  # numpy is optional, exactly like in countertrend_basket
    import numpy as np
except ImportError:  # pragma: no cover - exercised on machines without numpy
    np = None  # type: ignore[assignment]

DEFAULT_PARAMS: dict[str, int] = {"ma2_n": 1000, "g2_n": 4, "ga2_w": 1000, "slope_n": 0}
MATRIX_KEYS = ("pos_up", "pos_down", "neg_up", "neg_down", "na")


def _norm_params(params: dict[str, Any] | None) -> dict[str, int]:
    src = dict(DEFAULT_PARAMS)
    if params:
        for key in src:
            try:
                value = int(params.get(key, src[key]))
            except (TypeError, ValueError):
                value = src[key]
            src[key] = value
    src["ma2_n"] = max(1, src["ma2_n"])
    src["g2_n"] = max(1, src["g2_n"])
    src["ga2_w"] = max(1, src["ga2_w"])
    src["slope_n"] = max(1, src["slope_n"] or max(2, src["ga2_w"] // 10))
    return src


def _features_np(mid, ma2_n: int, g2_n: int, ga2_w: int, slope_n: int):
    n = int(mid.size)
    idx = np.arange(n)
    c = np.cumsum(np.concatenate(([0.0], mid)))
    lo = np.maximum(0, idx + 1 - ma2_n)
    ma2 = (c[idx + 1] - c[lo]) / (idx + 1 - lo)
    grad = np.full(n, np.nan)
    if n > g2_n:
        grad[g2_n:] = ma2[g2_n:] - ma2[:-g2_n]
    ok = ~np.isnan(grad)
    cg = np.concatenate(([0.0], np.cumsum(np.where(ok, grad, 0.0))))
    cn = np.concatenate(([0.0], np.cumsum(ok.astype(np.float64))))
    lo2 = np.maximum(0, idx + 1 - ga2_w)
    den = cn[idx + 1] - cn[lo2]
    avg = np.full(n, np.nan)
    np.divide(cg[idx + 1] - cg[lo2], den, out=avg, where=den > 0)
    slope = np.full(n, np.nan)
    if n > slope_n:
        slope[slope_n:] = avg[slope_n:] - avg[:-slope_n]
    return avg, slope


def _features_py(mid, ma2_n: int, g2_n: int, ga2_w: int, slope_n: int):
    n = len(mid)
    cum = [0.0] * (n + 1)
    acc = 0.0
    for i in range(n):
        acc += mid[i]
        cum[i + 1] = acc
    ma2 = [0.0] * n
    for i in range(n):
        lo = max(0, i + 1 - ma2_n)
        ma2[i] = (cum[i + 1] - cum[lo]) / (i + 1 - lo)
    grad: list[float | None] = [None] * n
    for i in range(g2_n, n):
        grad[i] = ma2[i] - ma2[i - g2_n]
    cg = [0.0] * (n + 1)
    cn = [0] * (n + 1)
    for i in range(n):
        g = grad[i]
        cg[i + 1] = cg[i] + (g if g is not None else 0.0)
        cn[i + 1] = cn[i] + (0 if g is None else 1)
    avg: list[float | None] = [None] * n
    for i in range(n):
        lo = max(0, i + 1 - ga2_w)
        den = cn[i + 1] - cn[lo]
        if den > 0:
            avg[i] = (cg[i + 1] - cg[lo]) / den
    slope: list[float | None] = [None] * n
    for i in range(slope_n, n):
        a, b = avg[i], avg[i - slope_n]
        if a is not None and b is not None:
            slope[i] = a - b
    return avg, slope


def gradient_series(bid: Sequence[float], ask: Sequence[float],
                    params: dict[str, Any] | None = None):
    """Return ``(avg_grad, slope)`` sampled per tick (NaN/None while warming up)."""
    p = _norm_params(params)
    if np is not None:
        b = np.asarray(bid, dtype=np.float64)
        a = np.asarray(ask, dtype=np.float64)
        mid = (b + a) / 2.0
        return _features_np(mid, p["ma2_n"], p["g2_n"], p["ga2_w"], p["slope_n"])
    mid = [(float(x) + float(y)) / 2.0 for x, y in zip(bid, ask)]
    return _features_py(mid, p["ma2_n"], p["g2_n"], p["ga2_w"], p["slope_n"])


def _value(arr, i: int) -> float | None:
    if i < 0 or i >= len(arr):
        return None
    v = arr[i]
    if v is None:
        return None
    v = float(v)
    if v != v:  # NaN
        return None
    return v


def bucket_stats(pnls: Sequence[float]) -> dict[str, Any]:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp = float(sum(wins))
    gl = float(-sum(losses))
    net = float(sum(pnls))
    return {
        "n": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100.0 * len(wins) / len(pnls), 2) if pnls else 0.0,
        "net": round(net, 2),
        "gross_profit": round(gp, 2),
        "gross_loss": round(gl, 2),
        # JSON has no Infinity: a loss-free bucket reports PF as null + a flag.
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,
        "pf_infinite": gl == 0 and gp > 0,
        "avg": round(net / len(pnls), 2) if pnls else 0.0,
    }


def _pearson(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sx = sum((x - mx) ** 2 for x in xs) ** 0.5
    sy = sum((y - my) ** 2 for y in ys) ** 0.5
    if sx == 0 or sy == 0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return round(cov / (sx * sy), 4)


def quintiles(points: Sequence[dict[str, Any]], key: str, buckets: int = 5) -> list[dict[str, Any]]:
    """Split the samples into equal-count groups of ``key`` and stat every group."""
    usable = [p for p in points if p.get(key) is not None]
    usable.sort(key=lambda p: p[key])
    if not usable:
        return []
    size = max(1, len(usable) // buckets)
    out: list[dict[str, Any]] = []
    for q in range(buckets):
        lo = q * size
        hi = len(usable) if q == buckets - 1 else (q + 1) * size
        group = usable[lo:hi]
        if not group:
            continue
        stats = bucket_stats([float(p["pnl"]) for p in group])
        stats.update({
            "group": q + 1,
            key + "_from": round(float(group[0][key]), 4),
            key + "_to": round(float(group[-1][key]), 4),
        })
        out.append(stats)
    return out


def report(trades: Sequence[dict[str, Any]], ts: Sequence[float],
           bid: Sequence[float], ask: Sequence[float],
           params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sample the MA2 gradient at every basket entry and bucket the outcomes."""
    p = _norm_params(params)
    if not len(ts):
        return {"error": "no ticks", "params": p}
    avg, slope = gradient_series(bid, ask, p)
    ts_list = list(ts)
    points: list[dict[str, Any]] = []
    for i, t in enumerate(trades):
        entry = float(t.get("entry_ts") or 0.0)
        idx = bisect_right(ts_list, entry) - 1
        g = _value(avg, idx)
        s = _value(slope, idx) if g is not None else None
        pnl = float(t.get("pnl") or 0.0)
        points.append({
            "i": i,
            "entry_ts": entry,
            "date": t.get("date"),
            "dir": t.get("dir"),
            "pnl": pnl,
            "grad": None if g is None else round(g, 6),
            "slope": None if s is None else round(s, 6),
            "sign": None if g is None else ("pos" if g > 0 else ("neg" if g < 0 else "zero")),
            "slope_sign": None if s is None else ("up" if s > 0 else ("down" if s < 0 else "flat")),
        })

    matrix: dict[str, list[dict[str, Any]]] = {k: [] for k in MATRIX_KEYS}
    by_sign: dict[str, list[dict[str, Any]]] = {"pos": [], "neg": [], "na": []}
    for pt in points:
        sign = pt["sign"]
        slope_sign = pt["slope_sign"]
        if sign in ("pos", "neg") and slope_sign in ("up", "down"):
            matrix[f"{sign}_{slope_sign}"].append(pt)
        else:
            matrix["na"].append(pt)
        by_sign["na" if sign not in ("pos", "neg") else sign].append(pt)

    def stats_of(group: Sequence[dict[str, Any]]) -> dict[str, Any]:
        return bucket_stats([float(g["pnl"]) for g in group])

    usable = [pt for pt in points if pt["grad"] is not None]
    return {
        "params": p,
        "ticks": int(len(ts)),
        "trades": len(points),
        "samples": len(usable),
        "matrix": {k: stats_of(v) for k, v in matrix.items()},
        "by_sign": {k: stats_of(v) for k, v in by_sign.items()},
        "by_slope": {
            "up": stats_of([pt for pt in usable if pt["slope_sign"] == "up"]),
            "down": stats_of([pt for pt in usable if pt["slope_sign"] == "down"]),
            "flat": stats_of([pt for pt in usable if pt["slope_sign"] == "flat"]),
        },
        "grad_quintiles": quintiles(usable, "grad"),
        "slope_quintiles": quintiles(usable, "slope"),
        "corr": {
            "grad_vs_pnl": _pearson([pt["grad"] for pt in usable], [pt["pnl"] for pt in usable]),
            "slope_vs_pnl": _pearson([pt["slope"] for pt in usable if pt["slope"] is not None],
                                     [pt["pnl"] for pt in usable if pt["slope"] is not None]),
            "grad_vs_win": _pearson([pt["grad"] for pt in usable],
                                    [1.0 if pt["pnl"] > 0 else 0.0 for pt in usable]),
        },
        "rows": points,
    }


def _month_of(ts_value: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(ts_value), tz=timezone.utc).strftime("%Y-%m")


def month_relative_features(trades: Sequence[dict[str, Any]], ts: Sequence[float],
                            bid: Sequence[float], ask: Sequence[float],
                            params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classify every entry by the gradient *relative to its own month*.

    For each basket the average MA2 gradient ``avgG`` at the entry tick is compared with
    the **monthly average of ``avgG``** (mean over all ticks of that month), and the
    slope of the average-gradient line gives the direction. So every basket falls into
    one of four cells:

        g > month mean / g < month mean  ×  slope up / slope down

    plus the plain sign of ``avgG``. Returns the per-trade rows, the monthly means, and
    the four-cell / eight-cell bucket stats.

    ``params["ref"]`` picks the reference: ``"month"`` (default) compares the entry with
    the **whole** month's average (ex-post — good for research only), ``"trailing"``
    compares it with the average of the ticks from the month start up to that entry, so
    the decision uses nothing that came after it (the version that can be traded).
    """
    p = _norm_params(params)
    ref = str((params or {}).get("ref") or "month").lower()
    trailing = ref.startswith("trail")
    if not len(ts):
        return {"error": "no ticks", "params": p}
    ts_list = [float(x) for x in ts]
    avg, slope = gradient_series(bid, ask, p)

    # monthly mean of avgG over the ticks of that month
    totals: dict[str, list[float]] = {}
    for i, t in enumerate(ts_list):
        v = _value(avg, i)
        if v is None:
            continue
        totals.setdefault(_month_of(t), []).append(v)
    month_mean = {m: sum(v) / len(v) for m, v in totals.items() if v}
    # the mean *magnitude* of the gradient in that month, and its standard deviation:
    # entries almost always sit at an extreme, so comparing |avgG| with the month's
    # average |avgG| is what actually separates "a big push" from "a small one".
    month_abs: dict[str, list[float]] = {}
    for i, t in enumerate(ts_list):
        v = _value(avg, i)
        if v is not None:
            month_abs.setdefault(_month_of(t), []).append(abs(v))
    month_abs_mean = {m: sum(v) / len(v) for m, v in month_abs.items() if v}
    month_std = {}
    for month, values in totals.items():
        if len(values) > 1:
            mu = month_mean[month]
            month_std[month] = (sum((x - mu) ** 2 for x in values) / (len(values) - 1)) ** 0.5

    run_mean: list[float | None] = [None] * len(ts_list)   # signed, since month start
    run_abs: list[float | None] = [None] * len(ts_list)    # |avgG|, since month start
    if trailing:
        acc = 0.0
        acc_abs = 0.0
        n = 0
        month_prev = None
        for i, t in enumerate(ts_list):
            month = _month_of(t)
            if month != month_prev:
                acc, acc_abs, n, month_prev = 0.0, 0.0, 0, month
            v = _value(avg, i)
            if v is not None:
                acc += v
                acc_abs += abs(v)
                n += 1
            if n:
                run_mean[i] = acc / n
                run_abs[i] = acc_abs / n

    rows: list[dict[str, Any]] = []
    for i, trade in enumerate(trades):
        entry = float(trade.get("entry_ts") or 0.0)
        idx = bisect_right(ts_list, entry) - 1
        g = _value(avg, idx)
        sl = _value(slope, idx) if g is not None else None
        month = _month_of(entry)
        mean = month_mean.get(month)
        abs_mean = month_abs_mean.get(month)
        if trailing and 0 <= idx < len(run_mean):
            mean = run_mean[idx] if run_mean[idx] is not None else mean
            abs_mean = run_abs[idx] if run_abs[idx] is not None else abs_mean
        rel = None if (g is None or mean is None) else ("above" if g > mean else "below")
        abs_rel = None if (g is None or abs_mean is None) else (
            "strong" if abs(g) > abs_mean else "weak")
        sd = month_std.get(month)
        z = None if (g is None or not sd) else (g - mean) / sd
        rows.append({
            "i": i,
            "date": trade.get("date"),
            "month": month,
            "pnl": float(trade.get("pnl") or 0.0),
            "grad": None if g is None else round(g, 6),
            "slope": None if sl is None else round(sl, 6),
            "month_mean": None if mean is None else round(mean, 6),
            "rel": rel,
            "abs_rel": abs_rel,
            "abs_mean": None if month_abs_mean.get(month) is None else round(month_abs_mean[month], 6),
            "z": None if z is None else round(z, 3),
            "sign": None if g is None else ("pos" if g > 0 else "neg"),
            "slope_sign": None if sl is None else ("up" if sl > 0 else "down"),
        })

    return {"params": {**p, "ref": "trailing" if trailing else "month"}, "rows": rows,
            "month_mean": {k: round(v, 6) for k, v in month_mean.items()},
            "month_abs_mean": {k: round(v, 6) for k, v in month_abs_mean.items()}}
