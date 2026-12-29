"""«فیلتر علی» — dynamic lot sizing on the slope of the smoothed MA2 gradient.

The idea (from the gradient study in docs section 32.17): baskets entered while the
average MA2-gradient line is in some states are clearly better than others. So instead
of one fixed lot:

1. every basket gets the slope of the average MA2 gradient *at its entry tick*,
2. baskets are sorted into ``k`` equal-count groups by that slope,
3. each group earns a lot proportional to its average net profit per basket
   (best group = ``max_lot``), and a group whose average is not positive is dropped
   entirely (lot 0) — that is the "remove the losing ones" part,
4. the result is reported month by month, both for the flat 0.1-lot baseline and for
   the filtered/scaled portfolio.

P&L scales with the lot but the commission does not (``cost_per_leg`` is per leg, flat),
so a trade that made ``pnl`` at ``base_lot`` makes

    (pnl + cost_per_leg * legs) * (lot / base_lot) - cost_per_leg * legs

at ``lot``. Two modes are supported:

* ``insample``    - the group stats and lots come from the whole sample (an upper bound,
                    the schedule already knows the future),
* ``walkforward`` - month M only uses the schedule built from months before M.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

DEFAULT_PLAN: dict[str, Any] = {
    "k": 5,             # equal-count slope groups
    "max_lot": 0.15,    # lot of the best group
    "base_lot": 0.1,    # the lot the engine produced the trades with
    "min_wr": 0.0,      # extra guard: a group below this win rate is dropped too
    "cost_per_leg": 3.0,
    "mode": "insample",
    "keep": 0,          # 0 = keep every group; N = keep only the N best groups (train)
    "rule": "quintile",  # "quintile" = lot follows each group's average P&L,
                         # "monotone" = prior only: the more negative the slope, the bigger
                         #              the lot (1.0 → 0.2 of max_lot), no P&L in the weights
                         # "cells"    = groups are (sign of avgG) × (|avgG| vs the month's
                         #              own average |avgG|), optionally × slope direction;
                         #              needs "sign"/"abs_rel"/"slope_sign" on every row
    "use_slope": False,  # with rule "cells": also split by the slope direction (8 cells)
}


def _cfg(params: dict[str, Any] | None) -> dict[str, Any]:
    cfg = dict(DEFAULT_PLAN)
    if params:
        for key in cfg:
            if params.get(key) is not None:
                cfg[key] = params[key]
    cfg["k"] = max(2, min(20, int(cfg["k"])))
    cfg["max_lot"] = max(0.01, float(cfg["max_lot"]))
    cfg["base_lot"] = max(0.01, float(cfg["base_lot"]))
    cfg["min_wr"] = float(cfg["min_wr"])
    cfg["cost_per_leg"] = float(cfg["cost_per_leg"])
    cfg["mode"] = "walkforward" if str(cfg["mode"]).lower().startswith("walk") else "insample"
    rule = str(cfg["rule"]).lower()
    cfg["rule"] = "cells" if rule.startswith("cell") else (
        "monotone" if rule.startswith("mono") else "quintile")
    cfg["use_slope"] = bool(cfg.get("use_slope"))
    cfg["keep"] = max(0, int(cfg.get("keep") or 0))
    return cfg


def scale_pnl(pnl: float, legs: float, lot: float, base_lot: float, cost_per_leg: float) -> float:
    """P&L of the same trade at ``lot`` instead of ``base_lot`` (commission stays flat)."""
    cost = cost_per_leg * max(1.0, float(legs or 1))
    return (float(pnl) + cost) * (float(lot) / float(base_lot)) - cost


def _stats(pnls: Sequence[float]) -> dict[str, Any]:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp = float(sum(wins))
    gl = float(-sum(losses))
    return {
        "n": len(pnls),
        "wins": len(wins),
        "win_rate": round(100.0 * len(wins) / len(pnls), 2) if pnls else 0.0,
        "net": round(float(sum(pnls)), 2),
        "gross_profit": round(gp, 2),
        "gross_loss": round(gl, 2),
        "avg": round(float(sum(pnls)) / len(pnls), 2) if pnls else 0.0,
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,
        "worst": round(min(pnls), 2) if pnls else 0.0,
        "best": round(max(pnls), 2) if pnls else 0.0,
        "pf_infinite": gl == 0 and gp > 0,
    }


def _drawdown(pnls: Sequence[float]) -> float:
    peak = 0.0
    equity = 0.0
    worst = 0.0
    for p in pnls:
        equity += p
        peak = max(peak, equity)
        worst = min(worst, equity - peak)
    return round(worst, 2)


CELL_ORDER = ("neg|strong|down", "neg|strong|up", "neg|weak|down", "neg|weak|up",
               "pos|strong|down", "pos|strong|up", "pos|weak|down", "pos|weak|up")


def cell_key(row: dict[str, Any], use_slope: bool = False) -> str:
    """Group name of a basket for the ``cells`` rule (``neg|strong`` / ``pos|weak|up`` …)."""
    sign = str(row.get("sign") or ("pos" if float(row.get("grad") or 0.0) > 0 else "neg"))
    strength = str(row.get("abs_rel") or "weak")
    if not use_slope:
        return f"{sign}|{strength}"
    direction = str(row.get("slope_sign") or ("up" if float(row.get("slope") or 0.0) > 0 else "down"))
    return f"{sign}|{strength}|{direction}"


def _split_cells(rows: Sequence[dict[str, Any]], use_slope: bool) -> list[list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(cell_key(row, use_slope), []).append(row)
    order = CELL_ORDER if use_slope else ("neg|strong", "neg|weak", "pos|strong", "pos|weak")
    return [groups[k] for k in order if groups.get(k)]


def _split(rows: Sequence[dict[str, Any]], k: int) -> list[list[dict[str, Any]]]:
    """Equal-count groups by ``slope`` (stable: original order kept inside a group)."""
    ordered = sorted(rows, key=lambda r: float(r.get("slope") or 0.0))
    n = len(ordered)
    if not n:
        return []
    groups: list[list[dict[str, Any]]] = []
    for g in range(k):
        lo = round(g * n / k)
        hi = round((g + 1) * n / k)
        if hi > lo:
            groups.append(ordered[lo:hi])
    return groups


def schedule(rows: Sequence[dict[str, Any]], params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Group the baskets by slope and give every group a lot (0 = dropped)."""
    cfg = _cfg(params)
    cells_mode = cfg["rule"] == "cells"
    groups = _split_cells(rows, cfg["use_slope"]) if cells_mode else _split(rows, cfg["k"])
    cells: list[dict[str, Any]] = []
    for g, group in enumerate(groups):
        pnls = [float(r["pnl"]) for r in group]
        st = _stats(pnls)
        slopes = [float(r.get("slope") or 0.0) for r in group]
        st.update({"group": g + 1,
                   "slope_from": round(slopes[0], 6),
                   "slope_to": round(slopes[-1], 6)})
        if cells_mode:
            st["key"] = cell_key(group[0], cfg["use_slope"])
        cells.append(st)
    best = max((c["avg"] for c in cells), default=0.0)
    total = max(1, len(cells) - 1)
    keep = int(cfg.get("keep") or 0)
    if keep:
        # which groups survive is decided on the training sample only
        if cfg["rule"] == "monotone":
            survivors = {id(c) for c in cells[:keep]}
        else:
            ranked = sorted(cells, key=lambda c: c["avg"], reverse=True)
            survivors = {id(c) for c in ranked[:keep]}
    else:
        survivors = {id(c) for c in cells}
    for i, c in enumerate(cells):
        if cfg["rule"] == "monotone":
            # prior only: the most negative slope group gets 100% of max_lot, the most
            # positive one 20%; nothing here is fitted to the P&L of the sample.
            weight = 1.0 - 0.8 * (i / total)
            c["lot"] = round(cfg["max_lot"] * weight, 2) if id(c) in survivors else 0.0
            c["weight"] = round(weight, 3)
            c["kept"] = id(c) in survivors
            continue
        if (best <= 0 or c["avg"] <= 0 or c["win_rate"] < cfg["min_wr"]
                or id(c) not in survivors):
            c["lot"] = 0.0
            c["kept"] = False
        else:
            c["lot"] = round(cfg["max_lot"] * min(1.0, c["avg"] / best), 2)
            c["kept"] = True
    return {"cells": cells, "config": cfg, "slope_cuts": [c["slope_from"] for c in cells]}


def _lot_for(slope: float, cells: Sequence[dict[str, Any]], key: str | None = None) -> float:
    if key is not None:
        for c in cells:
            if c.get("key") == key:
                return float(c["lot"])
        return 0.0            # a cell never seen in training is not traded
    for c in cells:
        if c["slope_from"] <= slope <= c["slope_to"]:
            return float(c["lot"])
    # outside every cell (should not happen): use the nearest group
    if not cells:
        return 0.0
    nearest = min(cells, key=lambda c: min(abs(slope - c["slope_from"]), abs(slope - c["slope_to"])))
    return float(nearest["lot"])


def _monthly(rows: Sequence[dict[str, Any]], lots: Sequence[float], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    months: dict[str, list[tuple[dict[str, Any], float]]] = {}
    for row, lot in zip(rows, lots):
        months.setdefault(str(row.get("date") or "")[:7], []).append((row, lot))
    out: list[dict[str, Any]] = []
    for month in sorted(months):
        items = months[month]
        base = _stats([float(r["pnl"]) for r, _ in items])
        base["drawdown"] = _drawdown([float(r["pnl"]) for r, _ in items])
        kept = [(r, lot) for r, lot in items if lot > 0]
        scaled = [scale_pnl(float(r["pnl"]), r.get("legs") or 1, lot,
                            cfg["base_lot"], cfg["cost_per_leg"]) for r, lot in kept]
        ali = _stats(scaled)
        ali["drawdown"] = _drawdown(scaled)
        ali["dropped"] = len(items) - len(kept)
        ali["avg_lot"] = round(sum(lot for _, lot in kept) / len(kept), 3) if kept else 0.0
        # same exposure as the baseline: rescale this month's lots to the base lot
        factor = (cfg["base_lot"] / ali["avg_lot"]) if ali["avg_lot"] > 0 else 1.0
        normed = [scale_pnl(float(r["pnl"]), r.get("legs") or 1, lot * factor,
                            cfg["base_lot"], cfg["cost_per_leg"]) for r, lot in kept]
        ali_norm = _stats(normed)
        ali_norm["drawdown"] = _drawdown(normed)
        ali_norm["lot_factor"] = round(factor, 4)
        out.append({"month": month, "base": base, "ali": ali, "ali_norm": ali_norm})
    return out


def plan_train(rows: Sequence[dict[str, Any]], params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Train the filter on the first ``train_count`` months, then test it on the rest.

    Three variants are reported month by month (all comparable, same lot base):

    * ``base``  - the optimised model with no filter: every basket, flat 0.1 lot,
    * ``fixed`` - only the baskets the filter keeps, still a flat 0.1 lot
                  (this isolates the *selection* effect),
    * ``var``   - the same baskets with the filter's own lots (selection + sizing).

    Nothing is learnt from the test months: the slope groups and their lots come from
    the training months only.
    """
    cfg = _cfg(params)
    rows = [dict(r) for r in rows]
    for r in rows:
        r["pnl"] = float(r["pnl"])
        r["slope"] = float(r.get("slope") or 0.0)
    if not rows:
        return {"error": "no baskets to filter", "config": cfg}
    months = sorted({str(r.get("date") or "")[:7] for r in rows})
    count = int(params.get("train_count") if isinstance(params, dict) and params.get("train_count")
                else cfg.get("train_count") or 2)
    count = max(1, min(len(months), count))
    train_months = months[:count]
    train_rows = [r for r in rows if str(r.get("date") or "")[:7] in train_months]

    sch = schedule(train_rows, cfg)
    cells_mode = cfg["rule"] == "cells"
    lots = [_lot_for(r["slope"], sch["cells"],
                     cell_key(r, cfg["use_slope"]) if cells_mode else None) for r in rows]
    kept = [(r, lot) for r, lot in zip(rows, lots) if lot > 0]

    def _stat(pnls: Sequence[float]) -> dict[str, Any]:
        st = _stats(pnls)
        st["drawdown"] = _drawdown(pnls)
        st["avg"] = round(float(sum(pnls)) / len(pnls), 2) if pnls else 0.0
        return st

    by_month: dict[str, dict[str, list[float]]] = {}
    for r in rows:
        month = str(r.get("date") or "")[:7]
        by_month.setdefault(month, {"base": [], "fixed": [], "var": []})["base"].append(r["pnl"])
    for r, lot in kept:
        month = str(r.get("date") or "")[:7]
        by_month[month]["fixed"].append(r["pnl"])
        by_month[month]["var"].append(scale_pnl(r["pnl"], r.get("legs") or 1, lot,
                                                cfg["base_lot"], cfg["cost_per_leg"]))
    monthly = []
    for month in sorted(by_month):
        bucket = by_month[month]
        month_lots = [lot for r, lot in kept if str(r.get("date") or "")[:7] == month]
        monthly.append({
            "month": month,
            "phase": "train" if month in train_months else "test",
            "base": _stat(bucket["base"]),
            "fixed": _stat(bucket["fixed"]),
            "var": _stat(bucket["var"]),
            "avg_lot": round(sum(month_lots) / max(1, len(month_lots)), 2),
        })
        flat_lots = {"min": cfg["base_lot"], "max": cfg["base_lot"],
                     "avg": cfg["base_lot"], "values": [cfg["base_lot"]]}
        var_lots = {"min": round(min(month_lots), 2) if month_lots else 0.0,
                    "max": round(max(month_lots), 2) if month_lots else 0.0,
                    "avg": round(sum(month_lots) / len(month_lots), 3) if month_lots else 0.0,
                    "values": sorted({round(lot, 2) for lot in month_lots})}
        for st, lot_sum, lot_info in (
                (monthly[-1]["base"], len(bucket["base"]) * cfg["base_lot"], flat_lots),
                (monthly[-1]["fixed"], len(bucket["fixed"]) * cfg["base_lot"], flat_lots),
                (monthly[-1]["var"], sum(month_lots), var_lots)):
            st["total_lot"] = round(lot_sum, 2)
            st["lots"] = lot_info
    total = {
        "base": _stat([r["pnl"] for r in rows]),
        "fixed": _stat([r["pnl"] for r, _ in kept]),
        "var": _stat([scale_pnl(r["pnl"], r.get("legs") or 1, lot, cfg["base_lot"], cfg["cost_per_leg"])
                      for r, lot in kept]),
    }
    total["var"]["avg_lot"] = round(sum(lot for _, lot in kept) / max(1, len(kept)), 2)
    total["var"]["dropped"] = len(rows) - len(kept)

    def _phase(months_in: Sequence[str]) -> dict[str, Any]:
        base = [r["pnl"] for r in rows if str(r.get("date") or "")[:7] in months_in]
        kept_ph = [(r, lot) for r, lot in kept if str(r.get("date") or "")[:7] in months_in]
        phase = {"base": _stat(base),
                 "fixed": _stat([r["pnl"] for r, _ in kept_ph]),
                 "var": _stat([scale_pnl(r["pnl"], r.get("legs") or 1, lot, cfg["base_lot"],
                                         cfg["cost_per_leg"]) for r, lot in kept_ph])}
        lots = [lot for _, lot in kept_ph]
        info = {"min": round(min(lots), 2) if lots else 0.0,
                "max": round(max(lots), 2) if lots else 0.0,
                "avg": round(sum(lots) / len(lots), 3) if lots else 0.0,
                "values": sorted({round(lot, 2) for lot in lots})}
        for key in ("fixed", "var"):
            phase[key]["lots"] = info
        phase["base"]["lots"] = {"min": cfg["base_lot"], "max": cfg["base_lot"],
                                 "avg": cfg["base_lot"], "values": [cfg["base_lot"]]}
        # total lot volume (sum of the lots that were actually traded)
        phase["base"]["total_lot"] = round(len(base) * cfg["base_lot"], 2)
        phase["fixed"]["total_lot"] = round(len(kept_ph) * cfg["base_lot"], 2)
        phase["var"]["total_lot"] = round(sum(lots), 2)
        return phase

    phases = {"train": _phase(train_months), "test": _phase(months[count:])}
    return {"config": {**cfg, "train_count": count, "train_months": train_months},
            "cells": sch["cells"], "monthly": monthly, "total": total, "phases": phases,
            "train_months": train_months, "test_months": months[count:]}


def plan(rows: Sequence[dict[str, Any]], params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Full report: lot schedule + month-by-month comparison (insample or walk-forward)."""
    cfg = _cfg(params)
    rows = [dict(r) for r in rows]
    for r in rows:
        r["pnl"] = float(r["pnl"])
        r["slope"] = float(r.get("slope") or 0.0)
    if not rows:
        return {"error": "no baskets to filter", "config": cfg}

    if cfg["mode"] == "insample":
        sch = schedule(rows, cfg)
        lots = [_lot_for(r["slope"], sch["cells"]) for r in rows]
        cells = sch["cells"]
    else:
        # month M is traded with the schedule learnt from months < M; the first month
        # has no history, so it runs on the plain base lot (no filtering yet).
        months = sorted({str(r.get("date") or "")[:7] for r in rows})
        lots = []
        learned: dict[str, Any] | None = None
        for month in months:
            prev = [r for r in rows if str(r.get("date") or "")[:7] < month]
            cur = [r for r in rows if str(r.get("date") or "")[:7] == month]
            if len(prev) >= 2 * cfg["k"]:
                learned = schedule(prev, cfg)
                lots.extend(_lot_for(r["slope"], learned["cells"]) for r in cur)
            else:
                lots.extend([cfg["base_lot"]] * len(cur))
        cells = learned["cells"] if learned else []

    monthly = _monthly(rows, lots, cfg)
    base_pnl = [float(r["pnl"]) for r in rows]
    ali_pnl = [scale_pnl(float(r["pnl"]), r.get("legs") or 1, lot, cfg["base_lot"], cfg["cost_per_leg"])
               for r, lot in zip(rows, lots) if lot > 0]
    base = _stats(base_pnl)
    base["drawdown"] = _drawdown(base_pnl)
    ali = _stats(ali_pnl)
    ali["drawdown"] = _drawdown(ali_pnl)
    # Fair comparison: rescale the kept lots so the average lot equals the baseline
    # lot, i.e. "same exposure, but distributed by the filter".
    kept = [(r, lot) for r, lot in zip(rows, lots) if lot > 0]
    avg_lot = sum(lot for _, lot in kept) / len(kept) if kept else cfg["base_lot"]
    norm_factor = (cfg["base_lot"] / avg_lot) if avg_lot > 0 else 1.0
    normed = [scale_pnl(float(r["pnl"]), r.get("legs") or 1, lot * norm_factor,
                        cfg["base_lot"], cfg["cost_per_leg"]) for r, lot in kept]
    ali_norm = _stats(normed)
    ali_norm["drawdown"] = _drawdown(normed)
    ali_norm["lot_factor"] = round(norm_factor, 4)
    ali["dropped"] = sum(1 for lot in lots if lot <= 0)
    ali["avg_lot"] = round(sum(lot for lot in lots if lot > 0) / max(1, sum(1 for lot in lots if lot > 0)), 3)
    return {
        "config": cfg,
        "cells": cells,
        "monthly": monthly,
        "base": base,
        "ali": ali,
        "ali_norm": ali_norm,
        "rows": [{"date": r.get("date"), "pnl": r["pnl"], "slope": r["slope"], "lot": lot}
                 for r, lot in zip(rows, lots)],
    }
