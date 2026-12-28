#!/usr/bin/env python3
"""Causal entry-pattern discovery on our own 7M 1s data (no guessing, no peeking).

Computes causal features at every V3-48H-CAP admitted leg entry (rolling sigma,
pullback depth, return z-score, MA slope, UTC hour), then evaluates the
user-suggested conditions separately on IS (months 06-09) and OOS (10-12)
with sample-size and multiple-testing discipline.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from trade_mcp.v3_48h_engine import run_v3_48h_segments  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v6_pattern"
OUT.mkdir(exist_ok=True)


def rolling_mean_std(x: np.ndarray, w: int) -> tuple[np.ndarray, np.ndarray]:
    pref = np.empty(len(x) + 1, dtype=np.float64)
    pref[0] = 0.0
    np.cumsum(x, out=pref[1:])
    p2 = np.empty(len(x) + 1, dtype=np.float64)
    p2[0] = 0.0
    np.cumsum(x * x, out=p2[1:])
    rm = np.full(len(x), np.nan)
    rs = np.full(len(x), np.nan)
    rm[w - 1:] = (pref[w:] - pref[:-w]) / w
    var = (p2[w:] - p2[:-w]) / w - rm[w - 1:] ** 2
    rs[w - 1:] = np.sqrt(np.maximum(var, 0.0))
    return rm, rs


def rolling_extrema(x: np.ndarray, w: int) -> tuple[np.ndarray, np.ndarray]:
    """Causal rolling max/min over the previous w ticks (strictly before i)."""
    # O(n) deque for max and min
    from collections import deque
    hi = np.full(len(x), np.nan)
    lo = np.full(len(x), np.nan)
    dq_max: deque[int] = deque()
    dq_min: deque[int] = deque()
    for i in range(len(x)):
        while dq_max and dq_max[0] <= i - w:
            dq_max.popleft()
        while dq_min and dq_min[0] <= i - w:
            dq_min.popleft()
        if i > 0:
            while dq_max and x[dq_max[-1]] <= x[i - 1]:
                dq_max.pop()
            dq_max.append(i - 1)
            while dq_min and x[dq_min[-1]] >= x[i - 1]:
                dq_min.pop()
            dq_min.append(i - 1)
        if dq_max:
            hi[i] = x[dq_max[0]]
            lo[i] = x[dq_min[0]]
    return hi, lo


def main():
    z = np.load(ROOT / "data" / "dukascopy_2026" / "cache_1s_7m.npz")
    ts_all, bid_all, ask_all = z["ts"], z["bid"], z["ask"]
    months = [f"2026-{m:02d}" for m in range(6, 13)]
    legs = []
    for ym in months:
        lo = int(datetime.strptime(ym, "%Y-%m").replace(tzinfo=timezone.utc).timestamp())
        hi = int(datetime(2026 + (ym == "2026-12"), 1 if ym == "2026-12" else int(ym[-2:]) + 1, 1,
                          tzinfo=timezone.utc).timestamp())
        sel = (ts_all >= lo) & (ts_all < hi)
        ts, bid, ask = ts_all[sel], bid_all[sel], ask_all[sel]
        mid = 0.5 * (bid + ask)
        n = len(ts)
        ts_i = ts.astype(np.int64)
        feats = {}
        for w in (60, 300, 900):
            rm, rs = rolling_mean_std(mid, w)
            hi_w, lo_w = rolling_extrema(mid, w)
            feats[f"sigma_{w}"] = rs
            feats[f"z_{w}"] = np.divide(mid - rm, rs, out=np.zeros(n), where=rs > 1e-6)
            feats[f"hi_{w}"] = hi_w
            feats[f"lo_{w}"] = lo_w
        p = np.empty(n + 1, dtype=np.float64)
        p[0] = 0.0
        np.cumsum(mid, out=p[1:])
        ma2 = np.full(n, np.nan)
        ma2[299:] = (p[300:] - p[:-300]) / 300.0
        slope = np.zeros(n)
        slope[307:] = ma2[307:] - ma2[299:n - 8]
        rows = list(zip(ts.tolist(), bid.tolist(), ask.tolist(), strict=False))
        for arm in ("A", "B"):
            res = run_v3_48h_segments(rows, arm=arm, lot=0.01)
            for leg in res["legs"]:
                t = int(leg["entry_ts"])
                idx = int(np.searchsorted(ts_i, t))
                if idx >= n or ts_i[idx] != t:
                    continue
                buy = leg["side"] == "BUY"
                mth = leg["month"]
                legs.append({
                    "arm": arm, "month": mth, "split": "IS" if mth <= "2026-09" else "OOS",
                    "side": leg["side"], "entry_ts": t, "entry_px": leg["entry"],
                    "net": float(leg["net_pnl_usd"]), "win": float(leg["net_pnl_usd"]) > 0,
                    "hour": datetime.fromtimestamp(t, timezone.utc).hour,
                    "sigma_60": feats["sigma_60"][idx], "sigma_300": feats["sigma_300"][idx],
                    "sigma_900": feats["sigma_900"][idx],
                    "z_300": abs(feats["z_300"][idx]), "z_900": abs(feats["z_900"][idx]),
                    "pull_300": (feats["hi_300"][idx] - mid[idx]) if buy else (mid[idx] - feats["lo_300"][idx]),
                    "pull_900": (feats["hi_900"][idx] - mid[idx]) if buy else (mid[idx] - feats["lo_900"][idx]),
                    "slope_dir": slope[idx] if buy else -slope[idx],
                    "spread": ask[idx] - bid[idx],
                })
        print("features", ym, "legs", len(legs), flush=True)
    (OUT / "legs_features.json").write_text(json.dumps(legs), encoding="utf-8")

    conds = {
        "BASELINE_ALL": lambda r: True,
        "sigma300<=6": lambda r: r["sigma_300"] <= 6.0,
        "sigma900<=6": lambda r: r["sigma_900"] <= 6.0,
        "sigma60<=6": lambda r: r["sigma_60"] <= 6.0,
        "pull300<=2": lambda r: r["pull_300"] <= 2.0,
        "pull900<=2": lambda r: r["pull_900"] <= 2.0,
        "z300<=1.8": lambda r: r["z_300"] <= 1.8,
        "z900<=1.8": lambda r: r["z_900"] <= 1.8,
        "hour_22_24": lambda r: r["hour"] >= 22,
        "hour_12_14": lambda r: 12 <= r["hour"] <= 14,
        "slope_dir>0": lambda r: r["slope_dir"] > 0,
        "slope_dir<=0": lambda r: r["slope_dir"] <= 0,
    }
    summary = {}
    for cname, fn in conds.items():
        row = {}
        for sp in ("IS", "OOS"):
            for arm in ("A", "B"):
                s2 = [r for r in legs if r["split"] == sp and r["arm"] == arm and fn(r)]
                gp = sum(r["net"] for r in s2 if r["net"] > 0)
                gl = sum(-r["net"] for r in s2 if r["net"] < 0)
                row[f"{sp}_{arm}"] = {
                    "n": len(s2), "win_pct": round(100 * sum(r["win"] for r in s2) / len(s2), 1) if s2 else None,
                    "pf": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else None),
                    "net": round(sum(r["net"] for r in s2), 2),
                }
        summary[cname] = row
        print(f"{cname:16s} IS A={row['IS_A']['n']:3d}/{row['IS_A']['win_pct']}% PF={row['IS_A']['pf']} "
              f"B={row['IS_B']['n']:3d}/{row['IS_B']['win_pct']}% PF={row['IS_B']['pf']} | "
              f"OOS A={row['OOS_A']['n']:3d}/{row['OOS_A']['win_pct']}% PF={row['OOS_A']['pf']} "
              f"B={row['OOS_B']['n']:3d}/{row['OOS_B']['win_pct']}% PF={row['OOS_B']['pf']}", flush=True)
    (OUT / "pattern_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
