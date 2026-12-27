#!/usr/bin/env python3
"""Load 7-month real XAUUSD Dukascopy ticks (1s) from gitignored data/dukascopy_2026.

Chunked weekly streaming loader (low peak RAM); writes cache_1s_7m.npz separately
from the existing 6-month cache so legacy 6-month reports remain reproducible.
"""

from __future__ import annotations

import gzip
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DUKA_DIR = ROOT / "data" / "dukascopy_2026"
START = int(np.datetime64("2026-06-01T00:00:00", "s").astype(np.int64))
END = int(np.datetime64("2026-12-24T00:00:00", "s").astype(np.int64))
CHUNK = 200_000


def _last_per_second(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray):
    """Last tick of each second from a chronologically ordered chunk."""
    rev_u, rev_i = np.unique(ts[::-1], return_index=True)
    last_idx = len(ts) - 1 - rev_i
    order = np.argsort(rev_u)
    return rev_u[order], bid[last_idx[order]], ask[last_idx[order]]


def load_ticks_1s(start: int = START, end: int = END) -> dict[str, Any]:
    """Return 1-second last-tick arrays (UTC) from weekly XAUUSD_*.csv.gz files."""
    files = sorted(DUKA_DIR.glob("XAUUSD_2026_w*.csv.gz"))
    if not files:
        raise FileNotFoundError(f"no tick files in {DUKA_DIR}; run scripts/download_6m_ticks.py --weeks 23-51")
    cache = DUKA_DIR / "cache_1s_7m.npz"
    if cache.exists():
        z = np.load(cache)
        return {"ts": z["ts"], "bid": z["bid"], "ask": z["ask"],
                "mid": z["mid"], "files": len(files),
                "raw_ticks": int(z["raw_ticks"]), "cached": True}
    ts_parts: list[np.ndarray] = []
    bid_parts: list[np.ndarray] = []
    ask_parts: list[np.ndarray] = []
    total_raw = 0
    for path in files:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            header = fh.readline()
            if not header.startswith("timestamp"):
                raise ValueError(f"unexpected header in {path.name}: {header[:60]!r}")
            w_ts: list[np.ndarray] = []
            w_bid: list[np.ndarray] = []
            w_ask: list[np.ndarray] = []
            while True:
                block = [fh.readline() for _ in range(CHUNK)]
                block = [line.rstrip("\n") for line in block if line]
                if not block:
                    break
                rows = [line.split(",") for line in block]
                total_raw += len(rows)
                ts = np.array([r[0][:19] for r in rows], dtype="datetime64[s]").astype(np.int64)
                bid = np.array([float(r[2]) for r in rows], dtype=np.float64)
                ask = np.array([float(r[1]) for r in rows], dtype=np.float64)
                del rows, block
                keep = (ts >= start) & (ts < end)
                if keep.any():
                    u, b, a = _last_per_second(ts[keep], bid[keep], ask[keep])
                    w_ts.append(u)
                    w_bid.append(b)
                    w_ask.append(a)
        if w_ts:
            wts, wbid, wask = (np.concatenate(x) for x in (w_ts, w_bid, w_ask))
            u, b, a = _last_per_second(wts, wbid, wask)
            ts_parts.append(u)
            bid_parts.append(b)
            ask_parts.append(a)
            print(f"[load] {path.name}: {total_raw:,} raw total -> {len(u):,} 1s", flush=True)
    ts = np.concatenate(ts_parts)
    bid = np.concatenate(bid_parts)
    ask = np.concatenate(ask_parts)
    del ts_parts, bid_parts, ask_parts
    order = np.argsort(ts, kind="stable")
    ts, bid, ask = ts[order], bid[order], ask[order]
    del order
    # Final dedupe across week boundaries
    u, first = np.unique(ts, return_index=True)
    last = np.concatenate((first[1:] - 1, [len(ts) - 1]))
    ts, bid, ask = u, bid[last], ask[last]
    mid = 0.5 * (bid + ask)
    np.savez_compressed(cache, ts=ts, bid=bid, ask=ask, mid=mid, raw_ticks=total_raw)
    return {"ts": ts, "bid": bid, "ask": ask, "mid": mid,
            "files": len(files), "raw_ticks": total_raw, "cached": False}
