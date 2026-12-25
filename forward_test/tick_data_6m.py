#!/usr/bin/env python3
"""Load 6-month real XAUUSD Dukascopy ticks (1-second resolution) from data/dukascopy_2026."""

from __future__ import annotations

import csv
import gzip
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DUKA_DIR = ROOT / "data" / "dukascopy_2026"
START = int(datetime(2026, 7, 1, tzinfo=timezone.utc).timestamp())
END = int(datetime(2026, 12, 24, tzinfo=timezone.utc).timestamp())


def load_ticks_1s(start: int = START, end: int = END) -> dict[str, Any]:
    """Return 1-second last-tick arrays (UTC) from weekly XAUUSD_*.csv.gz files."""
    files = sorted(DUKA_DIR.glob("XAUUSD_2026_w*.csv.gz"))
    if not files:
        raise FileNotFoundError(f"no tick files in {DUKA_DIR}; run scripts/download_6m_ticks.py")
    cache = DUKA_DIR / "cache_1s.npz"
    if cache.exists():
        z = np.load(cache)
        return {"ts": z["ts"], "bid": z["bid"], "ask": z["ask"],
                "mid": z["mid"], "files": len(files),
                "raw_ticks": int(z["raw_ticks"]), "cached": True}
    sec: dict[int, tuple[float, float]] = {}
    total_raw = 0
    for path in files:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                total_raw += 1
                stamp = row["timestamp"]
                # 2026-07-02 00:00:00.055 -> epoch seconds (UTC)
                t = int(datetime(int(stamp[:4]), int(stamp[5:7]), int(stamp[8:10]),
                                 int(stamp[11:13]), int(stamp[14:16]), int(stamp[17:19]),
                                 tzinfo=timezone.utc).timestamp())
                if t < start or t >= end:
                    continue
                sec[t] = (float(row["bid"]), float(row["ask"]))
    times = np.array(sorted(sec), dtype=np.int64)
    bid = np.array([sec[int(t)][0] for t in times], dtype=np.float64)
    ask = np.array([sec[int(t)][1] for t in times], dtype=np.float64)
    mid = 0.5 * (bid + ask)
    np.savez_compressed(cache, ts=times, bid=bid, ask=ask, mid=mid, raw_ticks=total_raw)
    return {"ts": times, "bid": bid, "ask": ask, "mid": mid,
            "files": len(files), "raw_ticks": total_raw, "cached": False}


def m1_and_h1(ts: np.ndarray, mid: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """M1 last-mid close series and closed-H1 trend (EMA20 vs mean20, threshold 1.0)."""
    m1 = (ts // 60) * 60
    uniq, idx = np.unique(m1, return_index=True)
    m1_ts = uniq.astype(np.int64)
    m1_cl = mid[idx]
    # H1 closed bars: bar labelled by its OPEN minute (h1_start = (m1_ts//3600)*3600),
    # bar closes at h1_start+3600; only bars with close <= now are visible.
    last_in_h1: dict[int, float] = {}
    for t, c in zip(m1_ts.tolist(), m1_cl.tolist(), strict=True):
        last_in_h1[t - (t % 3600)] = c
    hs = np.array(sorted(last_in_h1), dtype=np.int64)
    hc = np.array([last_in_h1[int(t)] for t in hs], dtype=np.float64)
    k = 2.0 / 21.0
    ema = np.empty(len(hc), dtype=np.float64)
    e = hc[0]
    for i, c in enumerate(hc):
        e = c * k + e * (1 - k)
        ema[i] = e
    ma20 = np.convolve(hc, np.ones(20) / 20.0, mode="valid")  # index i -> hc[i-19..i]
    diff = np.full(len(hc), np.nan, dtype=np.float64)
    diff[19:] = ema[19:] - ma20
    h1_close_ts = hs + 3600  # bar close time
    # For each M1 bar at m1_ts[i], latest H1 bar with close <= m1_ts[i]
    j = np.searchsorted(h1_close_ts, m1_ts, side="right") - 1
    trend = np.full(len(m1_ts), "FLAT", dtype=object)
    ok = (j >= 19)
    trend[ok] = np.where(diff[j[ok]] > 1.0, "BULL",
                         np.where(diff[j[ok]] < -1.0, "BEAR", "FLAT"))
    return m1_ts, m1_cl, trend
