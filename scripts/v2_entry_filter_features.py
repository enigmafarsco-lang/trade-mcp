#!/usr/bin/env python3
"""Causal feature table + separation stats for 7-month FROZEN_V2 baskets (ORDERS=0)."""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "forward_test"))
import tick_data_7m as td  # noqa: E402

from scripts.v2_hold_diagnostic import _bars  # noqa: E402

OUT = ROOT / "forward_test" / "runs_7m_ticks"


def load_rows(name: str) -> list[dict[str, str]]:
    with (OUT / name).open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def med(vals: list[float]) -> float | None:
    return round(float(np.median(vals)), 3) if vals else None


def auc(x: list[float], y: list[int]) -> float | None:
    """Area under ROC for predicting long (y=1) from a scalar feature (higher=x)."""
    pairs = [(a, b) for a, b in zip(x, y, strict=True) if a is not None]
    if not pairs or len({b for _, b in pairs}) < 2:
        return None
    xv = np.array([p[0] for p in pairs], dtype=np.float64)
    yv = np.array([p[1] for p in pairs], dtype=np.int64)
    order = np.argsort(xv)
    xv, yv = xv[order], yv[order]
    n1 = int(yv.sum())
    n0 = len(yv) - n1
    ranks = np.empty(len(yv), dtype=np.float64)
    i = 0
    while i < len(xv):
        j = i + 1
        while j < len(xv) and xv[j] == xv[i]:
            j += 1
        ranks[i:j] = 0.5 * (i + j - 1) + 1.0
        i = j
    return round(float((ranks[yv == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)), 3)


def build(arm: str, ts: np.ndarray, bid: np.ndarray, ask: np.ndarray, mid: np.ndarray,
          h1: dict[str, np.ndarray], h4: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    baskets = load_rows(f"baskets_AUTONOMOUS_GS_{arm}_NONE.csv")
    feats: list[dict[str, Any]] = []
    prev_close = -10**12
    last_dir = ""
    streak = 0
    for b in baskets:
        t0 = int(b["open_ts"])
        j1 = int(np.searchsorted(h1["bar_close"], t0, side="right") - 1)
        j4 = int(np.searchsorted(h4["bar_close"], t0, side="right") - 1)
        i0 = int(np.searchsorted(ts, t0, side="left"))
        s = 1.0 if b["direction"] == "BUY" else -1.0
        d1 = float(h1["diff"][j1]) if j1 >= 19 and np.isfinite(h1["diff"][j1]) else np.nan
        d4 = float(h4["diff"][j4]) if j4 >= 19 and np.isfinite(h4["diff"][j4]) else np.nan
        a1 = float(h1["atr14"][j1]) if j1 >= 13 and np.isfinite(h1["atr14"][j1]) else np.nan
        a4 = float(h4["atr14"][j4]) if j4 >= 13 and np.isfinite(h4["atr14"][j4]) else np.nan
        a200 = float(h1["atr200"][j1]) if j1 >= 199 and np.isfinite(h1["atr200"][j1]) else np.nan
        e1 = float(h1["ema20"][j1])
        e4 = float(h4["ema20"][j4])
        row = {
            "arm": arm, "bid": int(b["basket_id"]), "open_ts": t0,
            "month": datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m"),
            "direction": b["direction"], "hold_h": round(float(b["hold_min"]) / 60.0, 2),
            "long": int(float(b["hold_min"]) > 1440.0),
            "n_legs": int(b["n_legs"]), "net": float(b["net_pnl_usd"]),
            "reason": b["close_reason"],
            "signed_h4_usd": s * d4 if np.isfinite(d4) else None,
            "signed_h1_usd": s * d1 if np.isfinite(d1) else None,
            "signed_h4_atr": s * d4 / a4 if np.isfinite(d4) and a4 else None,
            "signed_h1_atr": s * d1 / a1 if np.isfinite(d1) and a1 else None,
            "h4_atr14": a4 if np.isfinite(a4) else None,
            "h1_atr14": a1 if np.isfinite(a1) else None,
            "h1_atr200": a200 if np.isfinite(a200) else None,
            "vol_ratio_h1": a1 / a200 if np.isfinite(a1) and np.isfinite(a200) and a200 else None,
            "stretch_h1ema_atr": s * (mid[i0] - e1) / a1 if np.isfinite(a1) and a1 else None,
            "stretch_h4ema_atr": s * (mid[i0] - e4) / a4 if np.isfinite(a4) and a4 else None,
            "h1_h4_diff_gap": (d1 - d4) / a4 if np.isfinite(d1) and np.isfinite(d4) and a4 else None,
            "spread": float(ask[i0] - bid[i0]),
            "hour": int(np.datetime64(int(t0), "s").astype("datetime64[h]").astype(int) % 24),
            "gap_since_prev_s": t0 - prev_close,
            "dir_streak": streak if b["direction"] == last_dir else 0,
        }
        feats.append(row)
        prev_close = int(b["close_ts"])
        streak = streak + 1 if b["direction"] == last_dir else 1
        last_dir = b["direction"]
    return feats


def main() -> int:
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    h1 = _bars(ts, mid, 3600)
    h4 = _bars(ts, mid, 14400)
    all_feats = [f for arm in ("A", "B") for f in build(arm, ts, bid, ask, mid, h1, h4)]
    keys = ["signed_h4_usd", "signed_h1_usd", "signed_h4_atr", "signed_h1_atr",
            "h4_atr14", "h1_atr14", "vol_ratio_h1", "stretch_h1ema_atr",
            "stretch_h4ema_atr", "h1_h4_diff_gap", "spread", "gap_since_prev_s",
            "dir_streak", "hour"]
    print("7m AUTONOMOUS_GS baseline causal feature separation (long >24h = 1):")
    for arm in ("A", "B"):
        f = [x for x in all_feats if x["arm"] == arm]
        short = [x for x in f if not x["long"]]
        long = [x for x in f if x["long"]]
        print(f"\n=== Arm {arm}: {len(f)} baskets, short={len(short)}, long={len(long)}, "
              f"long_net={round(sum(x['net'] for x in long),2)}, short_net={round(sum(x['net'] for x in short),2)} ===")
        for k in keys:
            vs = [x[k] for x in short if x[k] is not None]
            vl = [x[k] for x in long if x[k] is not None]
            a = auc([x[k] for x in f], [x["long"] for x in f])
            print(f"  {k:22s} <=24h med={str(med(vs)):>10s} | >24h med={str(med(vl)):>10s} | AUC={a}")
    (OUT / "features_7m_baseline.json").write_text(json.dumps(all_feats, indent=2), encoding="utf-8")
    print(f"\n-> {OUT / 'features_7m_baseline.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
