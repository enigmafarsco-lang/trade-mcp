#!/usr/bin/env python3
"""Split lots: accepted baskets big, rejected baskets 0.01 + one extra slope trade.

The rule the user asked for:

* a basket the filter **accepts** is traded with a **higher variable lot** (``--keep-lots``),
* a basket the filter **rejects** is *not* dropped: it is traded with **0.01 lot** instead of
  the 0.1 baseline, **and** one extra trade is opened one second later **in the direction of
  the gradient slope**, with its **own lot** (``--hedge-lots``) and its **own stop**
  (``--stops``, an adverse move in dollars),
* the ladder is longer (``--legs``; ``stop_steps = legs`` so the extra legs can actually fill),
  and every leg of an accepted basket carries the higher lot.

Everything is chosen on the **training months only** (the filter cell, the exit rule, the two
lots and the stop), then applied unchanged to the unseen months.

    python scripts/ali_split_lot_report.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12 --legs 6,8
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402
import ali_hedge_report as hedge  # noqa: E402

OUNCES = 100.0
BASE_LOT = 0.1
COST = 3.0


def scale_basket(pnl: float, legs: int, lot: float) -> float:
    """P&L of an engine basket at ``lot`` (commission is per leg, flat)."""
    legs = max(1, int(legs or 1))
    return (pnl + COST * legs) * (lot / BASE_LOT) - COST * legs


def features_from_series(trades, ts, month_series) -> list[dict[str, Any]]:
    ts_list = [float(x) for x in ts]
    avg, slope, run_abs = month_series["avg"], month_series["slope"], month_series["run_abs"]
    rows = []
    for trade in trades:
        i = bisect_right(ts_list, int(trade["entry_ts"])) - 1
        if i < 0:
            continue
        g, sl = avg[i], slope[i]
        g = None if g != g else float(g)
        sl = None if sl != sl else float(sl)
        abs_mean = float(run_abs[i]) if i < len(run_abs) else 0.0
        rows.append({"pnl": float(trade["pnl"]),
                     "sign": None if g is None else ("pos" if g > 0 else "neg"),
                     "abs_rel": None if (g is None or not abs_mean) else (
                         "strong" if abs(g) > abs_mean else "weak"),
                     "slope_sign": None if sl is None else ("up" if sl > 0 else "down"),
                     "i": i})
    return rows


def slope_trade(trade, month_series, idx: int, lot: float, stop: float,
                k: float = 3.0, horizon: int = 21600) -> dict[str, Any]:
    """Extra trade in the slope direction: stop on an adverse move, else gradient-change exit."""
    mid, avg, slope, run_abs = (month_series["mid"], month_series["avg"],
                                month_series["slope"], month_series["run_abs"])
    n = len(mid)
    i_in = min(idx + 1, n - 1)
    s0 = slope[idx]
    d = 1 if (s0 == s0 and s0 > 0) else -1
    a0 = avg[idx]
    a0 = None if a0 != a0 else float(a0)
    scale = float(run_abs[idx]) if idx < len(run_abs) else 0.0
    px_in = float(mid[i_in])
    j_end = min(i_in + horizon, n - 1)
    j_out, why = n - 1, "month_end"
    if j_end > i_in:
        seg = mid[i_in + 1:j_end + 1]
        adverse = (px_in - seg) if d > 0 else (seg - px_in)
        hit_stop = adverse >= stop
        hit_grad = np.zeros(len(seg), dtype=bool)
        if a0 is not None and scale > 0:
            seg_avg = avg[i_in + 1:j_end + 1]
            hit_grad = np.abs(seg_avg - a0) >= k * scale       # NaN compares False
        both = hit_stop | hit_grad
        if both.any():
            j = int(np.argmax(both))
            j_out = i_in + 1 + j
            why = "stop" if hit_stop[j] else "grad"
    px_out = float(mid[j_out])
    return {"pnl": d * (px_out - px_in) * lot * OUNCES - COST, "lot": lot, "why": why,
            "dur_min": round((j_out - i_in) / 60.0, 1)}


def main() -> int:
    ap = argparse.ArgumentParser(description="Accepted baskets big, rejected 0.01 + slope trade")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--legs", default="6,8")
    ap.add_argument("--keep-lots", default="0.15,0.2,0.3")
    ap.add_argument("--hedge-lots", default="0.05,0.1,0.2")
    ap.add_argument("--stops", default="3,5,8,12", help="adverse move in dollars")
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    ap.add_argument("--train", type=int, default=2)
    args = ap.parse_args()

    months = list(args.months)
    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    all_bars = chart_bars.build_bars(rows_all)
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg, "slope_n": args.slope}

    series: dict[str, dict[str, Any]] = {}
    for month in months:
        ts, bid, ask = month_data[month]
        avg, slope = basket_gradient.gradient_series(bid, ask, params)
        mid = np.asarray([(float(b) + float(a)) / 2.0 for b, a in zip(bid, ask)])
        series[month] = {"avg": avg, "slope": slope, "run_abs": hedge.running_abs(avg),
                         "mid": mid}

    train_months, test_months = months[:args.train], months[args.train:]
    legs_list = [int(x) for x in str(args.legs).split(",") if x.strip()]
    keep_lots = [float(x) for x in str(args.keep_lots).split(",") if x.strip()]
    hedge_lots = [float(x) for x in str(args.hedge_lots).split(",") if x.strip()]
    stops = [float(x) for x in str(args.stops).split(",") if x.strip()]

    # ---- per leg count: engine, filter cell, and the material needed by the grid ----
    prepared: dict[int, dict[str, Any]] = {}
    for legs in legs_list:
        trades = basket.simulate(all_bars, {"maxlegs": legs, "stop_steps": legs})
        print(f"… legs {legs}: {len(trades)} baskets", file=sys.stderr)
        per_month: dict[str, dict[str, Any]] = {}
        for month in months:
            ts = month_data[month][0]
            month_trades = [t for t in trades if str(t["date"])[:7] == month]
            feats = features_from_series(month_trades, ts, series[month])
            per_month[month] = {"trades": month_trades, "feats": feats}
        scored: dict[str, float] = {}
        for m in train_months:
            for row in per_month[m]["feats"]:
                key = f"{row['sign']}|{row['abs_rel']}"
                scored[key] = scored.get(key, 0.0) + row["pnl"]
        keep_key = max(scored, key=scored.get)
        # every slope trade for every (hedge lot, stop) pair, kept for reuse
        hedge_pnl: dict[tuple[float, float], dict[str, list[float]]] = {}
        hedge_meta: dict[tuple[float, float], list[dict[str, Any]]] = {}
        for hl in hedge_lots:
            for stop in stops:
                bucket = {"train": [], "test": []}
                metas = []
                for m in months:
                    data = per_month[m]
                    for trade, feat in zip(data["trades"], data["feats"]):
                        if f"{feat['sign']}|{feat['abs_rel']}" == keep_key:
                            continue
                        st = slope_trade(trade, series[m], feat["i"], hl, stop)
                        bucket["train" if m in train_months else "test"].append(st["pnl"])
                        metas.append(st)
                hedge_pnl[(hl, stop)] = bucket
                hedge_meta[(hl, stop)] = metas
        prepared[legs] = {"per_month": per_month, "keep_key": keep_key,
                          "hedge_pnl": hedge_pnl, "hedge_meta": hedge_meta,
                          "scored": scored}
        print(f"… legs {legs}: cell {keep_key.replace('|', '·')}", file=sys.stderr)

    # ---- optimisation on the training months only ----
    board = []
    for legs, data in prepared.items():
        for kl in keep_lots:
            for hl in hedge_lots:
                for stop in stops:
                    base, acc, rej = [], [], []
                    for m in train_months:
                        for trade, feat in zip(data["per_month"][m]["trades"],
                                               data["per_month"][m]["feats"]):
                            accepted = f"{feat['sign']}|{feat['abs_rel']}" == data["keep_key"]
                            pnl = (scale_basket(float(trade["pnl"]), trade.get("legs", 1), kl)
                                   if accepted else
                                   scale_basket(float(trade["pnl"]), trade.get("legs", 1), 0.01))
                            base.append(float(trade["pnl"]))
                            (acc if accepted else rej).append(pnl)
                    st = hedge.stats(acc + rej + data["hedge_pnl"][(hl, stop)]["train"])
                    board.append({"net": st["net"], "legs": legs, "keep_lot": kl,
                                  "hedge_lot": hl, "stop": stop, "stats": st,
                                  "base_net": round(sum(base), 2)})
    board.sort(key=lambda r: r["net"], reverse=True)
    print(f"\n## Optimisation on {', '.join(train_months)} — top 8 of "
          f"{len(board)} combinations\n")
    print("| legs | accepted lot | slope-trade lot | stop $ | trades | win rate | net (train) |")
    print("|---|---|---|---|---|---|---|")
    for row in board[:8]:
        st = row["stats"]
        print(f"| {row['legs']} | {row['keep_lot']:.2f} | {row['hedge_lot']:.2f} | "
              f"{row['stop']:.0f} | {st['n']} | {st['win_rate']:.1f}% | "
              f"{hedge.money(st['net'])} |")
    best = board[0]
    print(f"\n… chosen on training: legs {best['legs']} · accepted lot "
          f"{best['keep_lot']:.2f} · slope-trade lot {best['hedge_lot']:.2f} · stop "
          f"${best['stop']:.0f} (train {hedge.money(best['net'])})", file=sys.stderr)

    # ---- that combination, unchanged, on the unseen months ----
    data = prepared[best["legs"]]
    print(f"\n## Chosen on training, applied to {', '.join(test_months)}\n")
    print("| month | phase | no filter (0.1) | new model | of which slope trades |")
    print("|---|---|---|---|---|")
    pooled = {"base": [], "new": [], "hedges": [], "accepted": [], "rejected": []}
    lots = {"base": 0.0, "new": 0.0}
    for m in months:
        base, new_l, hedge_l, lot_sum = [], [], [], 0.0
        for trade, feat in zip(data["per_month"][m]["trades"], data["per_month"][m]["feats"]):
            accepted = f"{feat['sign']}|{feat['abs_rel']}" == data["keep_key"]
            lot = best["keep_lot"] if accepted else 0.01
            pnl = scale_basket(float(trade["pnl"]), trade.get("legs", 1), lot)
            base.append(float(trade["pnl"]))
            new_l.append(pnl)
            lot_sum += lot * max(1, int(trade.get("legs") or 1))
            if m in test_months:
                pooled["accepted" if accepted else "rejected"].append(pnl)
        held = [x["pnl"] for x in data["hedge_meta"][(best["hedge_lot"], best["stop"])]]
        # slope trades of this month, in order (metas are built month by month)
        count = sum(1 for t, f in zip(data["per_month"][m]["trades"], data["per_month"][m]["feats"])
                    if f"{f['sign']}|{f['abs_rel']}" != data["keep_key"])
        offset = 0
        for prev in months[:months.index(m)]:
            offset += sum(1 for f in data["per_month"][prev]["feats"]
                          if f"{f['sign']}|{f['abs_rel']}" != data["keep_key"])
        month_hedges = held[offset:offset + count]
        new_l += month_hedges
        lot_sum += count * best["hedge_lot"]
        if m in test_months:
            pooled["base"] += base
            pooled["new"] += new_l
            pooled["hedges"] += month_hedges
            lots["base"] += len(base) * 0.1
            lots["new"] += lot_sum
        cell = lambda p: (f"{len(p)} · {hedge.stats(p)['win_rate']:.1f}% · "
                         f"{hedge.money(hedge.stats(p)['net'])} · "
                         f"PF {hedge.pf_text(hedge.stats(p)['pf'])}")
        print(f"| {m} | {'train' if m in train_months else '**test**'} | {cell(base)} | "
              f"{cell(new_l)} | {cell(month_hedges)} |")

    print(f"\n### Test months pooled ({', '.join(test_months)})\n")
    print("| model | trades | win rate | margin | net | PF | total loss | worst | total lot |")
    print("|---|---|---|---|---|---|---|---|---|")
    acc_baskets = len(pooled["accepted"])
    rej_baskets = len(pooled["rejected"])
    for label, key, lot_sum in (("no filter (0.1)", "base", lots["base"]),
                                ("new model", "new", lots["new"]),
                                (f"its accepted baskets @{best['keep_lot']:.2f}", "accepted",
                                 acc_baskets * best["keep_lot"]),
                                ("its rejected baskets @0.01", "rejected",
                                 rej_baskets * 0.01),
                                (f"the slope trades @{best['hedge_lot']:.2f} alone", "hedges",
                                 len(pooled["hedges"]) * best["hedge_lot"])):
        st = hedge.stats(pooled[key])
        print(f"| {label} | {st['n']} | {st['win_rate']:.1f}% | {hedge.money(st['avg'])} | "
              f"{hedge.money(st['net'])} | {hedge.pf_text(st['pf'])} | "
              f"{hedge.money(-st['gross_loss'])} | {hedge.money(st['worst'])} | "
              f"{lot_sum:.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
