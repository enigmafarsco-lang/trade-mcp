#!/usr/bin/env python3
"""Hedge instead of dropping: every basket the filter rejects gets a 0.01 opposite trade.

The filter (MA2 200 · averaging 1000 · cell ``neg·strong``, learnt on the first two
months) throws away most baskets. Here nothing is thrown away:

* the rejected basket itself is kept exactly as the engine produced it (previous stop,
  base lot 0.1),
* one second after that basket's entry a **hedge trade in the opposite direction** is
  opened with a fixed **0.01 lot**, and it is closed at the first tick where the sign of
  the average MA2-gradient slope changes (the same slope the filter reads).

So a rejected basket becomes two trades in opposite directions: the original (old stop)
and the 0.01 hedge (exit on the slope flip). The accepted baskets stay untouched.

    python scripts/ali_hedge_report.py \
        --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import ali_filter, basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402

OUNCES_PER_LOT = 100.0
HEDGE_LOT = 0.01
COST_PER_LEG = 3.0
ALL_HEDGES: dict[str, list[dict[str, Any]]] = {}


def money(value: float | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value >= 0 else "−"
    return f"{sign}${abs(value):,.2f}"


def pf_text(value: float | None) -> str:
    return "∞" if (value is None or value > 99) else f"{value:.2f}"


def stats(pnls: list[float]) -> dict[str, Any]:
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gp, gl = float(sum(wins)), float(-sum(losses))
    return {"n": len(pnls),
            "win_rate": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
            "net": round(float(sum(pnls)), 2),
            "avg": round(float(sum(pnls)) / len(pnls), 2) if pnls else 0.0,
            "gross_loss": round(gl, 2),
            "pf": round(gp / gl, 3) if gl > 0 else None,
            "worst": round(min(pnls), 2) if pnls else 0.0}


def cell_of(features_row: dict[str, Any], use_slope: bool = False) -> str:
    sign = features_row.get("sign") or "pos"
    strength = features_row.get("abs_rel") or "weak"
    if not use_slope:
        return f"{sign}|{strength}"
    return f"{sign}|{strength}|{features_row.get('slope_sign') or 'up'}"


def hedge_trades(trades: list[dict[str, Any]], ts, bid, ask, slope, month_end_px: float,
                 lot: float = HEDGE_LOT) -> list[dict[str, Any]]:
    """Opposite trade for every basket: entry one tick later, exit on the slope flip."""
    ts_list = [float(x) for x in ts]
    out: list[dict[str, Any]] = []
    for trade in trades:
        entry = int(trade["entry_ts"])
        i0 = bisect_right(ts_list, entry) - 1
        if i0 < 0:
            continue
        i_in = min(i0 + 1, len(ts_list) - 1)          # one second after the basket
        d = -int(trade["dir"])
        px_in = (float(bid[i_in]) + float(ask[i_in])) / 2.0
        slope_in = slope[i0]
        px_out, reason, j_out = month_end_px, "month_end", len(ts_list) - 1
        for j in range(i_in + 1, len(ts_list)):
            if slope[j] is None or slope[j] != slope[j]:      # NaN
                continue
            if slope_in is not None and slope[j] != slope_in and (
                    (slope[j] > 0) != (slope_in > 0)):
                px_out, reason, j_out = (float(bid[j]) + float(ask[j])) / 2.0, "slope", j
                break
        pnl = d * (px_out - px_in) * lot * OUNCES_PER_LOT - COST_PER_LEG
        out.append({"pnl": pnl, "dir": d, "date": trade["date"],
                    "entry_ts": int(ts_list[i_in]), "exit_ts": int(ts_list[j_out]),
                    "entry_px": px_in, "exit_px": px_out, "reason": reason,
                    "lot": lot, "legs": 1, "kind": "hedge",
                    "dur_min": round((int(ts_list[j_out]) - int(ts_list[i_in])) / 60.0, 1)})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Filter + 0.01 hedge on the rejected baskets")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--lot", type=float, default=HEDGE_LOT)
    args = ap.parse_args()

    tick_dir = Path(args.tick_dir)
    months = list(args.months)
    month_data, rows_all = grid.load_months(tick_dir, months)
    all_bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(all_bars, {})
    print(f"… engine: {len(trades)} baskets", file=sys.stderr)

    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg,
              "slope_n": args.slope}
    # the filter: which cell survives is decided on the training months only
    feat_rows: dict[str, list[dict[str, Any]]] = {}
    slopes: dict[str, Any] = {}
    for month in months:
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        ts, bid, ask = month_data[month]
        res = basket_gradient.month_relative_features(
            month_trades, ts, bid, ask, {**params, "ref": "trailing"})
        feat_rows[month] = res["rows"]
        avg_series, slope_series = basket_gradient.gradient_series(bid, ask, params)
        slopes[month] = (slope_series, (float(bid[-1]) + float(ask[-1])) / 2.0)

    train_months = months[:args.train]
    train_keys = [cell_of(r) for m in train_months for r in feat_rows[m]]
    scored: dict[str, float] = {}
    for m in train_months:
        for row in feat_rows[m]:
            key = cell_of(row)
            scored.setdefault(key, 0.0)
            scored[key] += float(row["pnl"])
    keep_key = max(scored, key=scored.get)
    counts = {k: train_keys.count(k) for k in scored}
    print(f"… filter: kept cell {keep_key.replace('|', '·')} "
          f"({counts[keep_key]} training baskets, {money(scored[keep_key])})", file=sys.stderr)

    pooled: dict[str, list[float]] = {"base": [], "filter": [], "hedge": [], "hedges": []}
    lots: dict[str, float] = {"base": 0.0, "filter": 0.0, "hedge": 0.0}
    per_month: list[dict[str, Any]] = []
    for month in months:
        month_trades = [t for t in trades if str(t["date"])[:7] == month]
        rows = feat_rows[month]
        slope_series, last_px = slopes[month]
        dropped = [t for t, r in zip(month_trades, rows) if cell_of(r) != keep_key]
        kept = [t for t, r in zip(month_trades, rows) if cell_of(r) == keep_key]
        hedges = hedge_trades(dropped, *month_data[month], slope_series, last_px, args.lot)
        ALL_HEDGES[month] = hedges
        b = [float(t["pnl"]) for t in month_trades]
        k = [float(t["pnl"]) for t in kept]
        # kept baskets + the rejected baskets at the old stop + their 0.01 hedges
        hv = k + [float(t["pnl"]) for t in dropped] + [h["pnl"] for h in hedges]
        hh = [h["pnl"] for h in hedges]
        if month not in train_months:                  # the pooled table is test only
            pooled["base"] += b
            pooled["filter"] += k
            pooled["hedge"] += hv
            pooled["hedges"] += hh
            lots["base"] += len(b) * 0.1
            lots["filter"] += len(k) * 0.1
            lots["hedge"] += len(k) * 0.1 + len(dropped) * 0.1 + len(hedges) * args.lot
        per_month.append({"month": month, "phase": "train" if month in train_months else "test",
                          "base": stats(b), "filter": stats(k), "hedge": stats(hv),
                          "hedges": stats(hh), "n_dropped": len(dropped),
                          "n_hedges": len(hedges),
                          "lot_base": round(len(b) * 0.1, 2),
                          "lot_filter": round(len(k) * 0.1, 2),
                          "lot_hedge": round(len(k) * 0.1 + len(dropped) * 0.1
                                             + len(hedges) * args.lot, 2)})

    print(f"\n## Filter «{keep_key.replace('|', '·')}» (trained on "
          f"{', '.join(train_months)}) — rejected baskets hedged with "
          f"{args.lot:.2f} lot, exit on the slope flip\n")
    print("| month | phase | no filter | filter (drop) | filter + hedge | of which hedges |")
    print("|---|---|---|---|---|---|")
    for m in per_month:
        cell = lambda s: (f"{s['n']} · {s['win_rate']:.1f}% · {money(s['net'])} · "
                          f"PF {pf_text(s['pf'])} · loss {money(-s['gross_loss'])} · "
                          f"worst {money(s['worst'])}")
        print(f"| {m['month']} | {'train' if m['phase'] == 'train' else '**test**'} | "
              f"{cell(m['base'])} | {cell(m['filter'])} | {cell(m['hedge'])} | "
              f"{m['n_hedges']} · {money(m['hedges']['net'])} |")
    hedges_all = [h for m in months for h in ALL_HEDGES.get(m, [])]
    if hedges_all:
        durations = sorted(h["dur_min"] for h in hedges_all)
        median = durations[len(durations) // 2]
        print(f"\n… 0.01 hedges: {len(hedges_all)} trades · median hold {median:.0f} min · "
              f"commission {money(-COST_PER_LEG * len(hedges_all))} · "
              f"net {money(sum(h['pnl'] for h in hedges_all))}", file=sys.stderr)
    print("\n### Test phase, all five months pooled\n")
    print("| model | trades | win rate | margin | net | PF | total loss | worst | total lot |")
    print("|---|---|---|---|---|---|---|---|---|")
    for label, key in (("no filter", "base"), ("filter (drop)", "filter"),
                       ("filter + hedge", "hedge"), ("the 0.01 hedges alone", "hedges")):
        pnls, lot_sum = pooled[key], lots.get(key, 0.0)
        s = stats(pnls)
        print(f"| {label} | {s['n']} | {s['win_rate']:.1f}% | {money(s['avg'])} | "
              f"{money(s['net'])} | {pf_text(s['pf'])} | {money(-s['gross_loss'])} | "
              f"{money(s['worst'])} | {lot_sum:.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
