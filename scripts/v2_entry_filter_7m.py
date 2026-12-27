#!/usr/bin/env python3
"""7-month (Jun–Dec 2026) real-tick test of a causal H4 entry filter for FROZEN_V2.

Question: baskets held > 24h were 100% WITH the closed-H4 trend at entry, while
43–44% of <=24h baskets were counter-H4.  Can a purely causal entry filter
(closed H4 EMA20-SMA20 only, no exit rule, no config change) prevent them?

FROZEN_V2 config/hash is untouched.  The filter is an external admission rule
applied to candidate entries before the frozen F1 gate stream; ORDERS=0.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "forward_test"))
import backtest_6m_ticks as b6  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import tick_data_7m as td  # noqa: E402

OUT = ROOT / "forward_test" / "runs_7m_ticks"
THRESH_USD = 1.0       # mirrors frozen F1 ±$1 FLAT band, now on closed H4
THRESH_ATR = 0.05      # 5% of closed H4 ATR14


def h4_bars(ts: np.ndarray, mid: np.ndarray, sec: int = 14400) -> dict[str, np.ndarray]:
    """Closed H4 bar features from 1s mid. bar_close = bar_open + sec (strictly causal)."""
    bucket = (ts // sec) * sec
    uniq, first = np.unique(bucket, return_index=True)
    last = np.concatenate((first[1:] - 1, [len(ts) - 1]))
    close = mid[last]
    hi = np.array([float(np.max(mid[a:b + 1])) for a, b in zip(first, last, strict=False)])
    lo = np.array([float(np.min(mid[a:b + 1])) for a, b in zip(first, last, strict=False)])
    bar_close = uniq + sec
    k = 2.0 / 21.0
    ema = np.empty(len(close), dtype=np.float64)
    e = close[0]
    for i, c in enumerate(close):
        e = c * k + e * (1 - k)
        ema[i] = e
    s = np.convolve(close, np.ones(20) / 20.0, mode="valid")
    diff = np.full(len(close), np.nan, dtype=np.float64)
    diff[19:] = ema[19:] - s
    atr = np.full(len(close), np.nan, dtype=np.float64)
    for i in range(13, len(close)):
        atr[i] = float(np.mean(hi[i - 13:i + 1] - lo[i - 13:i + 1]))
    return {"bar_close": bar_close, "close": close, "diff": diff,
            "ema20": ema, "atr14": atr}


def per_second_h4(ts: np.ndarray, bars: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Map 1s timestamps to the latest strictly closed H4 EMA20-SMA20 and ATR14."""
    j = np.searchsorted(bars["bar_close"], ts, side="right") - 1
    ok = j >= 19
    diff = np.full(len(ts), np.nan, dtype=np.float64)
    atr = np.full(len(ts), np.nan, dtype=np.float64)
    diff[ok] = bars["diff"][j[ok]]
    atr[ok] = bars["atr14"][j[ok]]
    return diff, atr


def make_filters(h4_diff: np.ndarray, h4_atr: np.ndarray,
                 gap: np.ndarray) -> dict[str, Any]:
    def signed(side: str, i: int) -> float:
        return (1.0 if side == "BUY" else -1.0) * h4_diff[i]

    return {
        "NONE": None,
        "H4_COUNTER_1USD": lambda side, i: bool(np.isfinite(signed(side, i)) and signed(side, i) < -THRESH_USD),
        "H4_COUNTER_SIGN": lambda side, i: bool(np.isfinite(signed(side, i)) and signed(side, i) < 0.0),
        "H4_COUNTER_ATR05": lambda side, i: bool(
            np.isfinite(signed(side, i)) and np.isfinite(h4_atr[i]) and h4_atr[i] > 0
            and signed(side, i) / h4_atr[i] < -THRESH_ATR),
        # Stable split-half signal on 7m: H4 trend stronger than H1 at entry.
        "H1_H4_GAP_LT0": lambda side, i: bool(np.isfinite(gap[i]) and gap[i] < 0.0),
        "H1_H4_GAP_LT_M05": lambda side, i: bool(np.isfinite(gap[i]) and gap[i] < -0.05),
        "COMBO_GAP0_ATR38": lambda side, i: bool(
            np.isfinite(gap[i]) and gap[i] < 0.0 and np.isfinite(h4_atr[i]) and h4_atr[i] > 38.0),
    }


def month_of(epoch: int) -> str:
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m")


def summarize(res: dict[str, Any], ts: np.ndarray, bid: np.ndarray, ask: np.ndarray) -> dict[str, Any]:
    """Add basket-open-month breakdown, >24h stats and approximate worst float."""
    rep = dict(res["report"])
    legs, baskets = res["legs"], res["baskets"]
    by_month: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n_baskets": 0, "n_legs": 0, "net_usd": 0.0, "gp_usd": 0.0, "gl_usd": 0.0,
                 "win_legs": 0, "gt24h": 0, "gt48h": 0, "max_hold_h": 0.0,
                 "long_net_usd": 0.0, "worst_float_usd": 0.0})
    gt24, gt48 = [], []
    all_long_float: list[float] = []
    for b in baskets:
        m = month_of(b["open_ts"])
        d = by_month[m]
        d["n_baskets"] += 1
        d["n_legs"] += b["n_legs"]
        d["net_usd"] += b["net_pnl_usd"]
        hold_h = b["hold_min"] / 60.0
        d["max_hold_h"] = max(d["max_hold_h"], hold_h)
        if hold_h > 24.0:
            d["gt24h"] += 1
            d["long_net_usd"] += b["net_pnl_usd"]
            gt24.append(b)
        if hold_h > 48.0:
            d["gt48h"] += 1
            gt48.append(b)
    for lg in legs:
        d = by_month[month_of(lg["entry_ts"])]
        p = lg["net_pnl_usd"]
        d["gp_usd"] += max(p, 0.0)
        d["gl_usd"] += max(-p, 0.0)
        if p > 0:
            d["win_legs"] += 1
    # Per-basket approximate worst float on 10s sampling (only for >24h baskets)
    for b in gt24:
        sign = 1.0 if b["direction"] == "BUY" else -1.0
        b_legs = [lg for lg in legs if b["open_ts"] <= lg["entry_ts"] <= b["close_ts"]
                  and lg["side"] == b["direction"]]
        if not b_legs:
            continue
        vol_sum = sum(float(lg["vol"]) for lg in b_legs)
        vwap = sum(float(lg["entry_px"]) * float(lg["vol"]) for lg in b_legs) / vol_sum
        a = int(np.searchsorted(ts, b["open_ts"], side="left"))
        z = int(np.searchsorted(ts, b["close_ts"], side="right"))
        px = bid[a:z:10] if b["direction"] == "BUY" else ask[a:z:10]
        fl = sign * (px - vwap) / b6.PIP * b6.USD_PIP_LOT * vol_sum
        wf = float(np.min(fl)) if len(fl) else 0.0
        b["worst_float_usd"] = round(wf, 2)
        all_long_float.append(wf)
        md = by_month[month_of(b["open_ts"])]
        md["worst_float_usd"] = wf if md["worst_float_usd"] == 0.0 else min(md["worst_float_usd"], wf)
    out = {m: {
        "n_baskets": d["n_baskets"], "n_legs": d["n_legs"],
        "net_usd": round(d["net_usd"], 2),
        "gp_usd": round(d["gp_usd"], 2), "gl_usd": round(d["gl_usd"], 2),
        "pf_legs": round(d["gp_usd"] / d["gl_usd"], 2) if d["gl_usd"] > 0 else 99.0,
        "wr_leg_pct": round(100.0 * d["win_legs"] / d["n_legs"], 2) if d["n_legs"] else 0.0,
        "gt24h": d["gt24h"], "gt48h": d["gt48h"],
        "long_net_usd": round(d["long_net_usd"], 2),
        "max_hold_h": round(d["max_hold_h"], 1),
        "long_worst_float_usd": round(d["worst_float_usd"], 2),
    } for m, d in sorted(by_month.items())}
    rep["monthly_open"] = out
    rep["n_gt24h"] = len(gt24)
    rep["n_gt48h"] = len(gt48)
    rep["gt24h_net_usd"] = round(sum(b["net_pnl_usd"] for b in gt24), 2)
    rep["gt24h_max_hold_h"] = round(max((b["hold_min"] / 60.0 for b in gt24), default=0.0), 1)
    rep["gt24h_worst_float_usd"] = round(min(all_long_float), 2) if all_long_float else 0.0
    rep["max_basket_hold_h"] = round(max((b["hold_min"] / 60.0 for b in baskets), default=0.0), 2)
    rep["n_time_cap_closed"] = sum(1 for b in baskets if b["close_reason"] == "TIME_CAP_48H")
    rep["time_cap_pnl_usd"] = round(
        sum(b["net_pnl_usd"] for b in baskets if b["close_reason"] == "TIME_CAP_48H"), 2)
    rep["gt24h_detail"] = [{k: b[k] for k in ("basket_id", "direction", "n_legs", "open_ts",
                                              "close_ts", "hold_min", "net_pnl_usd",
                                              "close_reason", "worst_float_usd")} for b in gt24]
    return rep


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--filters", default="NONE,H4_COUNTER_1USD,H4_COUNTER_SIGN,H4_COUNTER_ATR05")
    ap.add_argument("--modes", default="AUTONOMOUS_GS,FROZEN_CANDIDATES")
    ap.add_argument("--arms", default="A,B")
    args = ap.parse_args()
    filters = args.filters.split(",")
    modes = args.modes.split(",")
    arms = args.arms.split(",")
    OUT.mkdir(parents=True, exist_ok=True)
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    print(f"[ticks] {len(ts):,} 1s rows, raw={d['raw_ticks']:,}, "
          f"{datetime.fromtimestamp(int(ts[0]), timezone.utc)} .. "
          f"{datetime.fromtimestamp(int(ts[-1]), timezone.utc)}", flush=True)
    trend = b6.tick_h1_trend(ts, mid)
    h4 = h4_bars(ts, mid)
    h4_diff, h4_atr = per_second_h4(ts, h4)
    from scripts.v2_hold_diagnostic import _bars  # noqa: E402
    h1 = _bars(ts, mid, 3600)
    h1_diff, _ = per_second_h4(ts, h1)
    gap = np.full(len(ts), np.nan, dtype=np.float64)
    ok = np.isfinite(h1_diff) & np.isfinite(h4_diff) & np.isfinite(h4_atr) & (h4_atr > 0)
    gap[ok] = (h1_diff[ok] - h4_diff[ok]) / h4_atr[ok]
    fmap = make_filters(h4_diff, h4_atr, gap)
    print(f"[h4] {len(h4['close'])} bars, median |diff|="
          f"{np.nanmedian(np.abs(h4['diff'][19:])):.2f}, "
          f"median ATR14={np.nanmedian(h4['atr14'][13:]):.2f}", flush=True)
    out_path = OUT / "reports_7m_filter.json"
    if out_path.exists():
        all_reports = json.loads(out_path.read_text(encoding="utf-8"))
        all_reports.setdefault("results", {})
    else:
        all_reports = {
            "config_hash": fc2.HASH_V2,
            "ticks": {"raw": d["raw_ticks"], "1s_rows": len(ts),
                      "from_utc": datetime.fromtimestamp(int(ts[0]), timezone.utc).isoformat(),
                      "to_utc": datetime.fromtimestamp(int(ts[-1]), timezone.utc).isoformat(),
                      "median_spread_usd": round(float(np.median(ask - bid)), 3)},
            "filters": {"THRESH_USD": THRESH_USD, "THRESH_ATR": THRESH_ATR,
                        "warmup": "closed H4 EMA20-SMA20 requires 20 closed H4 bars (~3.3 days)"},
            "results": {},
        }
    for mode in modes:
        cands = b6.autonomous_gs_entries(ts, bid, ask, mid) if mode == "AUTONOMOUS_GS" else b6.frozen_candidates(ROOT)
        print(f"[cands] {mode}: {len(cands):,}", flush=True)
        for arm in arms:
            for fname in filters:
                key = f"{mode}_{arm}_{fname}"
                res = b6.run_tick_engine(ts, bid, ask, trend, cands, arm, mode=mode,
                                         entry_filter=fmap[fname])
                rep = summarize(res, ts, bid, ask)
                rep["filter"] = fname
                all_reports["results"][key] = rep
                write_csv(OUT / f"baskets_{key}.csv", res["baskets"])
                write_csv(OUT / f"legs_{key}.csv", res["legs"])
                print(f"[{key}] {rep['verdict']} | baskets={rep['n_baskets']} legs={rep['n_legs']} "
                      f"net={rep['net']} PF={rep['pf_legs']} >24h={rep['n_gt24h']} "
                      f"maxhold={rep['gt24h_max_hold_h']}h float={rep['worst_floating_open']} "
                      f"blocked={rep['n_filter_blocked']}", flush=True)
    out_path.write_text(
        json.dumps(all_reports, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[done] {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
