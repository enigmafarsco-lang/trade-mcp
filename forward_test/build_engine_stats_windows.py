#!/usr/bin/env python3
"""Statistical engine tables for 1-month measured vs 6-month MC projection.

Engine: frozen PREREGISTRATION v2.0, GS_phase10 + ValidatedF1 + v2 governance.
Arm A (ICDF delta) = primary winning arm, Arm B (TP50) = comparison.
"""

from __future__ import annotations

import csv
import json
import random
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
T = HERE / "tables_v2"
OUT = T
N_BOOT = 10_000
HORIZON_DAYS = 180
SEED = 20250911


def load() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    legs = list(csv.DictReader((T / "trades_legs_v2.csv").open(encoding="utf-8")))
    baskets = list(csv.DictReader((T / "trades_baskets_v2.csv").open(encoding="utf-8")))
    return legs, baskets


def pct(a: list[float], q: float) -> float:
    s = sorted(a)
    return float(s[min(len(s) - 1, max(0, int(q * len(s))))])


def duration_stats(rows: list[dict[str, Any]], start: str, end: str) -> dict[str, Any]:
    d = [(int(r[end]) - int(r[start])) / 60.0 for r in rows]
    if not d:
        return {}
    return {
        "n": len(d),
        "mean_min": round(float(np.mean(d)), 1),
        "std_min": round(float(np.std(d)), 1),
        "min_min": round(min(d), 1),
        "p10_min": round(pct(d, 0.10), 1),
        "p25_min": round(pct(d, 0.25), 1),
        "median_min": round(pct(d, 0.50), 1),
        "p75_min": round(pct(d, 0.75), 1),
        "p90_min": round(pct(d, 0.90), 1),
        "p95_min": round(pct(d, 0.95), 1),
        "max_min": round(max(d), 1),
        "max_hours": round(max(d) / 60.0, 2),
        "mean_hours": round(float(np.mean(d)) / 60.0, 2),
    }


def window_stats(legs: list[dict[str, Any]], baskets: list[dict[str, Any]],
                 t0: int, t1: int, label: str, arm: str) -> dict[str, Any]:
    L = [r for r in legs if r["dataset"] == "gs" and r["arm"] == arm and t0 <= int(r["exit_ts"]) <= t1]
    B = [r for r in baskets if r["dataset"] == "gs" and r["arm"] == arm and t0 <= int(r["close_ts"]) <= t1]
    lp = [float(r["net_pnl_usd"]) for r in L]
    bp = [float(r["net_pnl_usd"]) for r in B]
    lg = sum(x for x in lp if x > 0)
    ll = sum(-x for x in lp if x < 0)
    bg = sum(x for x in bp if x > 0)
    bl = sum(-x for x in bp if x < 0)
    peak, dd, eq = 0.0, 0.0, 0.0
    for x in bp:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    days = sorted({datetime.fromtimestamp(int(r["close_ts"]), timezone.utc).strftime("%Y-%m-%d") for r in B})
    daily: dict[str, float] = defaultdict(float)
    for r in B:
        daily[datetime.fromtimestamp(int(r["close_ts"]), timezone.utc).strftime("%Y-%m-%d")] += float(r["net_pnl_usd"])
    win_l = [x for x in lp if x > 0]
    loss_l = [x for x in lp if x < 0]
    win_b = [x for x in bp if x > 0]
    loss_b = [x for x in bp if x < 0]
    sizes = [int(r["n_legs"]) for r in B]
    wins_dur = duration_stats([r for r in L if float(r["net_pnl_usd"]) > 0], "entry_ts", "exit_ts")
    loss_dur = duration_stats([r for r in L if float(r["net_pnl_usd"]) <= 0], "entry_ts", "exit_ts")
    tp_dur = duration_stats([r for r in L if r["close_reason"] == "LIMIT_ARM"], "entry_ts", "exit_ts")
    nat_dur = duration_stats([r for r in L if r["close_reason"] == "Natural_Exit"], "entry_ts", "exit_ts")
    reasons = Counter(r["close_reason"] for r in L)
    size_bins = Counter(
        "1" if s == 1 else "2-3" if s <= 3 else "4-6" if s <= 6 else "7-10" if s <= 10 else "11+"
        for s in sizes)
    return {
        "window": label, "arm": arm,
        "days_active": len(days),
        "n_legs": len(L), "n_baskets": len(B),
        "legs_per_basket_mean": round(len(L) / len(B), 2) if B else 0.0,
        "legs_per_basket_median": round(pct([float(s) for s in sizes], 0.50), 1) if sizes else 0.0,
        "legs_per_basket_min": min(sizes) if sizes else 0,
        "legs_per_basket_p90": round(pct([float(s) for s in sizes], 0.90), 1) if sizes else 0.0,
        "legs_per_basket_max": max(sizes) if sizes else 0,
        "size_bins": dict(size_bins),
        "leg_wins": len(win_l), "leg_losses": len(loss_l),
        "wr_leg_pct": round(100 * len(win_l) / len(L), 2) if L else 0.0,
        "basket_wins": len(win_b), "basket_losses": len(loss_b),
        "wr_basket_pct": round(100 * len(win_b) / len(B), 2) if B else 0.0,
        "gross_profit_legs": round(lg, 2), "gross_loss_legs": round(ll, 2),
        "net_usd": round(sum(lp), 2), "pf_legs": round(lg / ll, 2) if ll > 0 else 99.0,
        "gross_profit_baskets": round(bg, 2), "gross_loss_baskets": round(bl, 2),
        "pf_baskets": round(bg / bl, 2) if bl > 0 else 99.0,
        "expectancy_leg": round(sum(lp) / len(L), 2) if L else 0.0,
        "expectancy_basket": round(sum(bp) / len(B), 2) if B else 0.0,
        "avg_win_leg": round(sum(win_l) / len(win_l), 2) if win_l else 0.0,
        "avg_loss_leg": round(sum(loss_l) / len(loss_l), 2) if loss_l else 0.0,
        "payoff_ratio_legs": round(abs(sum(win_l) / len(win_l)) / abs(sum(loss_l) / len(loss_l)), 2)
        if win_l and loss_l else 0.0,
        "best_leg": round(max(lp), 2) if lp else 0.0, "worst_leg": round(min(lp), 2) if lp else 0.0,
        "best_basket": round(max(bp), 2) if bp else 0.0, "worst_basket": round(min(bp), 2) if bp else 0.0,
        "std_leg": round(float(np.std(lp)), 2) if lp else 0.0,
        "maxdd_closed": round(dd, 2),
        "win_days": sum(1 for v in daily.values() if v > 0),
        "loss_days": sum(1 for v in daily.values() if v < 0),
        "avg_daily_net": round(sum(bp) / len(days), 2) if days else 0.0,
        "roi_on_50k_pct": round(100 * sum(bp) / 50000, 2),
        "leg_hold": duration_stats(L, "entry_ts", "exit_ts"),
        "basket_hold": duration_stats(B, "open_ts", "close_ts"),
        "win_leg_hold": wins_dur, "loss_leg_hold": loss_dur,
        "tp_leg_hold": tp_dur, "natural_leg_hold": nat_dur,
        "close_reasons": dict(reasons),
    }


def bootstrap_6m(legs: list[dict[str, Any]], baskets: list[dict[str, Any]],
                 arm: str) -> dict[str, Any]:
    """Basket-level bootstrap to a 180-active-day (6-month) horizon; projection only."""
    B = [r for r in baskets if r["dataset"] == "gs" and r["arm"] == arm]
    L = [r for r in legs if r["dataset"] == "gs" and r["arm"] == arm]
    by_day_b: dict[str, list[float]] = defaultdict(list)
    for r in B:
        d = datetime.fromtimestamp(int(r["close_ts"]), timezone.utc).strftime("%Y-%m-%d")
        by_day_b[d].append(float(r["net_pnl_usd"]))
    days = sorted(by_day_b)
    day_nb = [len(by_day_b[d]) for d in days]
    bp_pool = [float(r["net_pnl_usd"]) for r in B]
    lp_pool = [float(r["net_pnl_usd"]) for r in L]
    holds = [(int(r["exit_ts"]) - int(r["entry_ts"])) / 60.0 for r in L]
    legs_per_b = len(L) / len(B)

    rng = random.Random(SEED)
    nets, pfs_b, pfs_l, mdds, nbs, nls, hold_means = [], [], [], [], [], [], []
    for _ in range(N_BOOT):
        idx = rng.choices(range(len(days)), k=HORIZON_DAYS)
        nb = sum(day_nb[i] for i in idx)
        nl = int(round(nb * legs_per_b))
        seq = rng.choices(bp_pool, k=nb)
        net = sum(seq)
        gp = sum(x for x in seq if x > 0)
        gl = sum(-x for x in seq if x < 0)
        peak, dd, eq = 0.0, 0.0, 0.0
        for x in seq:
            eq += x
            peak = max(peak, eq)
            dd = max(dd, peak - eq)
        samp_l = rng.choices(lp_pool, k=min(nl, 3000))
        lgp = sum(x for x in samp_l if x > 0)
        lgl = sum(-x for x in samp_l if x < 0)
        nets.append(net)
        pfs_b.append(gp / gl if gl > 0 else 99.0)
        pfs_l.append(lgp / lgl if lgl > 0 else 99.0)
        mdds.append(dd)
        nbs.append(nb)
        nls.append(nl)
        hold_means.append(float(np.mean(rng.choices(holds, k=min(nl, 3000)))))
    for arr in (nets, pfs_b, pfs_l, mdds, nbs, nls, hold_means):
        arr.sort()
    return {
        "arm": arm, "horizon_active_days": HORIZON_DAYS, "n_sim": N_BOOT, "seed": SEED,
        "method": "basket-level bootstrap with 180-active-day horizon count; projection, NOT realized",
        "net_median": round(pct(nets, 0.50), 2),
        "net_ci80": [round(pct(nets, 0.10), 2), round(pct(nets, 0.90), 2)],
        "net_ci95": [round(pct(nets, 0.025), 2), round(pct(nets, 0.975), 2)],
        "p_net_negative": round(sum(1 for x in nets if x < 0) / N_BOOT, 4),
        "pf_baskets_median": round(pct(pfs_b, 0.50), 2),
        "pf_baskets_ci80": [round(pct(pfs_b, 0.10), 2), round(pct(pfs_b, 0.90), 2)],
        "pf_legs_median": round(pct(pfs_l, 0.50), 2),
        "pf_legs_ci80": [round(pct(pfs_l, 0.10), 2), round(pct(pfs_l, 0.90), 2)],
        "p_pf_legs_below_1": round(sum(1 for x in pfs_l if x < 1.0) / N_BOOT, 4),
        "p_pf_legs_below_1_5": round(sum(1 for x in pfs_l if x < 1.5) / N_BOOT, 4),
        "maxdd_median": round(pct(mdds, 0.50), 2),
        "maxdd_q95": round(pct(mdds, 0.95), 2),
        "maxdd_q99": round(pct(mdds, 0.99), 2),
        "p_maxdd_above_8k": round(sum(1 for x in mdds if x > 8000) / N_BOOT, 4),
        "p_maxdd_above_15k": round(sum(1 for x in mdds if x > 15000) / N_BOOT, 4),
        "baskets_median": int(pct(nbs, 0.50)), "baskets_ci80": [int(pct(nbs, 0.10)), int(pct(nbs, 0.90))],
        "legs_median": int(pct(nls, 0.50)), "legs_ci80": [int(pct(nls, 0.10)), int(pct(nls, 0.90))],
        "leg_hold_mean_min_median": round(pct(hold_means, 0.50), 1),
        "roi_on_50k_median_pct": round(100 * pct(nets, 0.50) / 50000, 2),
    }

def main() -> None:
    legs, baskets = load()
    ts = [int(r["open_ts"]) for r in baskets] + [int(r["close_ts"]) for r in baskets]
    t_min, t_max = min(ts), max(ts)
    nov0 = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp())
    nov1 = int(datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc).timestamp())
    roll1 = t_max - 30 * 86400
    windows = [
        ("1_month_2026-11", nov0, nov1),
        ("rolling_30d", roll1, t_max),
        ("available_full_window", t_min, t_max),
    ]
    result: dict[str, Any] = {"engine": "PREREGISTRATION v2.0 GS + ValidatedF1 + governance",
                              "data_span_utc": [datetime.fromtimestamp(t_min, timezone.utc).isoformat(),
                                                datetime.fromtimestamp(t_max, timezone.utc).isoformat()],
                              "measured_windows": {}, "projection_6m": {}}
    for arm in ("A", "B"):
        for label, t0, t1 in windows:
            result["measured_windows"][f"{label}_{arm}"] = window_stats(legs, baskets, t0, t1, label, arm)
        result["projection_6m"][arm] = bootstrap_6m(legs, baskets, arm)
    (OUT / "engine_stats_windows_v2.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    flat = []
    for k, v in result["measured_windows"].items():
        flat.append({"key": k, **{kk: vv for kk, vv in v.items()
                                  if not isinstance(vv, (dict, list))}})
    with (OUT / "engine_stats_windows_v2.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(flat[0].keys()))
        w.writeheader()
        w.writerows(flat)
    for k in ["1_month_2026-11_A", "rolling_30d_A", "available_full_window_A",
              "1_month_2026-11_B", "projection_6m_A", "projection_6m_B"]:
        print(k, json.dumps(result.get("measured_windows", {}).get(k)
                            or result["projection_6m"][k[-1]], ensure_ascii=False)[:600])
    return None


if __name__ == "__main__":
    main()
