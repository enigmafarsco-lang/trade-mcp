#!/usr/bin/env python3
"""Read-only diagnostic: what distinguishes FROZEN_V2 baskets held > 24h?

Uses the same Nov/Dec Alpari 1s stream as Candle Replay Studio.  ALL features
are computed strictly causally at basket open_ts (closed H1/H4 bars only).
No engine config, exit rule or trade is modified; ORDERS=0.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.candle_replay import load_local_tick_files  # noqa: E402
from trade_mcp.motors import _norm_ticks, _resample_1s  # noqa: E402
from trade_mcp.v2_prereg_engine import HASH_V2, PIP, run_frozen_v2_engine  # noqa: E402

DEFAULT_FILES = [ROOT / "history/2026-11/ticks.csv.gz",
                 ROOT / "history/2026-12/ticks.csv.gz"]


def _bars(ts: np.ndarray, mid: np.ndarray, sec: int) -> dict[str, np.ndarray]:
    bucket = (ts // sec) * sec
    uniq, first = np.unique(bucket, return_index=True)
    last = np.concatenate((first[1:] - 1, [len(ts) - 1]))
    close = mid[last]
    hi = np.array([float(np.max(mid[a:b + 1])) for a, b in zip(first, last, strict=False)])
    lo = np.array([float(np.min(mid[a:b + 1])) for a, b in zip(first, last, strict=False)])
    bar_close = uniq + sec
    ema20 = np.empty(len(close))
    e = close[0]
    k = 2.0 / 21
    for i, c in enumerate(close):
        e = c * k + e * (1 - k)
        ema20[i] = e
    s = np.convolve(close, np.ones(20) / 20, mode="valid")
    diff = np.full(len(close), np.nan)
    diff[19:] = ema20[19:] - s
    tr = np.full(len(close), np.nan)
    tr[19:] = np.where(diff[19:] > 1.0, 1.0, np.where(diff[19:] < -1.0, -1.0, 0.0))
    atr14 = np.full(len(close), np.nan)
    for i in range(13, len(close)):
        atr14[i] = float(np.mean(hi[i - 13:i + 1] - lo[i - 13:i + 1]))
    atr200 = np.full(len(close), np.nan)
    for i in range(199, len(close)):
        atr200[i] = float(np.mean(hi[i - 199:i + 1] - lo[i - 199:i + 1]))
    return {"bar_close": bar_close, "close": close, "diff": diff, "trend": tr,
            "atr14": atr14, "ema20": ema20, "atr200": atr200}


def analyze(files: list[Path], arms: tuple[str, ...] = ("A", "B")) -> dict[str, Any]:
    ticks = load_local_tick_files(files, max_ticks=10_000_000)
    rows = _resample_1s(_norm_ticks(ticks))
    ts = np.array([r[0] for r in rows], dtype=np.int64)
    bid = np.array([r[1] for r in rows], dtype=np.float64)
    ask = np.array([r[2] for r in rows], dtype=np.float64)
    mid = 0.5 * (bid + ask)
    h1 = _bars(ts, mid, 3600)
    h4 = _bars(ts, mid, 14400)
    out: dict[str, Any] = {"config_hash": HASH_V2, "ticks_1s": len(rows), "arms": {}}

    for arm in arms:
        res = run_frozen_v2_engine(rows, arm=arm, lot=0.01)
        baskets = res["baskets"]
        all_legs = res["legs"]
        feats = []
        for b in baskets:
            # Worst floating P&L for this basket from its own open legs.
            b_legs = [lg for lg in all_legs
                      if b["open_ts"] <= lg["entry_ts"] <= b["close_ts"]
                      and lg["side"] == b["direction"]]
            worst_float = 0.0
            if b_legs:
                sign = 1.0 if b["direction"] == "BUY" else -1.0
                vwap = sum(lg["entry"] for lg in b_legs) / len(b_legs)
                vol_sum = 0.01 * len(b_legs)
                a = int(np.searchsorted(ts, b["open_ts"], side="left"))
                z = int(np.searchsorted(ts, b["close_ts"], side="right"))
                px = bid[a:z:10] if b["direction"] == "BUY" else ask[a:z:10]
                fl = sign * (px - vwap) / PIP * 10.0 * vol_sum
                worst_float = float(np.min(fl)) if len(fl) else 0.0
            t0 = int(b["open_ts"])
            j1 = int(np.searchsorted(h1["bar_close"], t0, side="right") - 1)
            j4 = int(np.searchsorted(h4["bar_close"], t0, side="right") - 1)
            i0 = int(np.searchsorted(ts, t0, side="left"))
            direction_sign = 1.0 if b["direction"] == "BUY" else -1.0
            atr1 = float(h1["atr14"][j1]) if j1 >= 13 and not np.isnan(h1["atr14"][j1]) else np.nan
            atr4 = float(h4["atr14"][j4]) if j4 >= 13 and not np.isnan(h4["atr14"][j4]) else np.nan
            diff1 = float(h1["diff"][j1]) if j1 >= 19 and not np.isnan(h1["diff"][j1]) else np.nan
            diff4 = float(h4["diff"][j4]) if j4 >= 19 and not np.isnan(h4["diff"][j4]) else np.nan
            # Directional stretch: how far price is against the basket direction
            # relative to H1 ATR at open (positive = already extended against us).
            stretch_atr = (direction_sign * (mid[i0] - float(h1["ema20"][j1])) / atr1
                           if atr1 and not np.isnan(atr1) else np.nan)
            feats.append({
                "hold_h": round(b["hold_min"] / 60.0, 2),
                "direction": b["direction"], "n_legs": b["n_legs"],
                "delta_pips": b["delta_pips"], "net_usd": b["net_pnl_usd"],
                "worst_float_usd": round(worst_float, 2),
                "close_reason": b["close_reason"], "month": b["month"],
                "open_ts": b["open_ts"],
                "h1_trend": int(h1["trend"][j1]) if j1 >= 19 else 0,
                "h1_ema_diff_usd": round(diff1, 2) if not np.isnan(diff1) else None,
                "h4_ema_diff_usd": round(diff4, 2) if not np.isnan(diff4) else None,
                "h1_atr14_usd": round(atr1, 2) if not np.isnan(atr1) else None,
                "h4_atr14_usd": round(atr4, 2) if not np.isnan(atr4) else None,
                "h1_diff_over_atr": round(diff1 / atr1, 3) if atr1 and not np.isnan(diff1) else None,
                "h4_diff_over_atr": round(diff4 / atr4, 3) if atr4 and not np.isnan(diff4) else None,
                "counter_h4": bool(direction_sign * (diff4 if not np.isnan(diff4) else 0.0) < 0),
                "stretch_vs_h1ema_atr": round(stretch_atr, 3) if not np.isnan(stretch_atr) else None,
                "spread_usd": round(float(ask[i0] - bid[i0]), 3),
                "hour_utc": int(np.datetime64(int(t0), "s").astype("datetime64[h]").astype(int) % 24),
            })
        short = [f for f in feats if f["hold_h"] <= 24.0]
        long = [f for f in feats if f["hold_h"] > 24.0]

        def med(items: list[dict[str, Any]], key: str) -> float | None:
            vals = [f[key] for f in items if f.get(key) is not None]
            return round(float(statistics.median(vals)), 3) if vals else None

        def share(items: list[dict[str, Any]], key: str) -> float | None:
            vals = [f[key] for f in items if f.get(key) is not None]
            return round(100.0 * sum(1 for v in vals if v) / len(vals), 1) if vals else None

        summary = {
            "n_baskets": len(feats), "n_legs": res["summary"]["n_legs"],
            "net_usd": res["summary"]["net_usd"], "pf_legs": res["summary"]["pf_legs"],
            "worst_floating_open": res["summary"]["worst_floating_open"],
            "short_le24h": {"n": len(short), "net_usd": round(sum(f["net_usd"] for f in short), 2),
                            "tp_count": sum(1 for f in short if f["close_reason"] == "LIMIT_ARM")},
            "long_gt24h": {"n": len(long), "net_usd": round(sum(f["net_usd"] for f in long), 2),
                           "tp_count": sum(1 for f in long if f["close_reason"] == "LIMIT_ARM"),
                           "max_hold_h": max((f["hold_h"] for f in long), default=0.0)},
            "median_features": {
                k: {"le24h": med(short, k), "gt24h": med(long, k)}
                for k in ("h1_ema_diff_usd", "h4_ema_diff_usd", "h1_atr14_usd",
                          "h4_atr14_usd", "h1_diff_over_atr", "h4_diff_over_atr",
                          "stretch_vs_h1ema_atr", "delta_pips", "n_legs", "spread_usd")
            },
            "counter_h4_pct": {"le24h": share(short, "counter_h4"),
                               "gt24h": share(long, "counter_h4")},
            "long_baskets": long,
        }
        out["arms"][arm] = summary
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    rep = analyze(DEFAULT_FILES)
    for arm, s in rep["arms"].items():
        print(f"\n=== Arm {arm}: {s['n_baskets']} baskets, {s['n_legs']} legs, "
              f"net {s['net_usd']}, PF {s['pf_legs']} ===")
        print(f"  <=24h: n={s['short_le24h']['n']} net={s['short_le24h']['net_usd']} "
              f"TP={s['short_le24h']['tp_count']}")
        print(f"  >24h : n={s['long_gt24h']['n']} net={s['long_gt24h']['net_usd']} "
              f"TP={s['long_gt24h']['tp_count']} max={s['long_gt24h']['max_hold_h']}h")
        print("  median features (<=24h vs >24h):")
        for k, v in s["median_features"].items():
            print(f"    {k:24s} {str(v['le24h']):>10s} | {str(v['gt24h']):>10s}")
        print("  counter-H4 at open %:", s["counter_h4_pct"])
        print("  >24h detail:")
        for b in s["long_baskets"]:
            print(f"    {b['hold_h']:6.1f}h {b['direction']:4s} legs={b['n_legs']} "
                  f"δ={b['delta_pips']:5.1f} net={b['net_usd']:+7.2f} {b['close_reason']} "
                  f"H1diff={b['h1_ema_diff_usd']} H4diff={b['h4_ema_diff_usd']} "
                  f"H1ATR={b['h1_atr14_usd']} stretch/ATR={b['stretch_vs_h1ema_atr']} "
                  f"counterH4={b['counter_h4']} worstFloat={b['worst_float_usd']} "
                  f"spread={b['spread_usd']}")
    if args.out:
        args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"\nreport -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
