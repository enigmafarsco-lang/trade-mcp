#!/usr/bin/env python3
"""ساخت M1 واقعی (OHLC + اسپرد) از تیک‌های واقعی برای ماه‌های شمسی — برای اجرای پرامت V4."""
from __future__ import annotations
import array, json, pathlib, struct, sys

MONTHS = ["khordad", "tir", "mordad", "shahrivar", "mehr", "aban", "azar"]
DATA = pathlib.Path("/tmp/rt/months")
OUT = pathlib.Path("/tmp/v4real/m1")
SEC = 60


def _load(path: pathlib.Path):
    with open(path, "rb") as fh:
        magic = fh.read(8)
        assert magic == b"TICKBIN1"
        (n,) = struct.unpack("<q", fh.read(8))
        raw = fh.read(n * 24)
    arr = array.array("d")
    arr.frombytes(raw)
    ts = arr[0::3]
    bid = arr[1::3]
    ask = arr[2::3]
    return ts, bid, ask


def build(month: str) -> dict:
    f = list(DATA.glob(f"{month}_*.tickbin"))[0]
    ts, bid, ask = _load(f)
    n = len(ts)
    out = []
    i = 0
    start_bucket = None
    prev_day = None
    day_index = -1
    while i < n:
        b = int(ts[i]) // SEC
        hi = lo = bid[i]
        sp_sum = 0.0
        cnt = 0
        o = bid[i]
        c = bid[i]
        while i < n and int(ts[i]) // SEC == b:
            p = bid[i]
            if p > hi:
                hi = p
            if p < lo:
                lo = p
            c = p
            sp_sum += ask[i] - bid[i]
            cnt += 1
            i += 1
        day = b * SEC // 86400
        if day != prev_day:
            day_index += 1
            prev_day = day
        out.append({"t": b * SEC * 1000, "open": o, "high": hi, "low": lo, "close": c,
                    "spread": sp_sum / cnt if cnt else 0.25,
                    "dayIndex": day_index, "monthIdx": 0})
    return {"month": month, "candles": out, "days": day_index + 1}


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for m in MONTHS:
        d = build(m)
        p = OUT / f"{m}.json"
        p.write_text(json.dumps(d), encoding="utf-8")
        cs = d["candles"]
        print(f"{m}: {len(cs)} candles, {d['days']} days, "
              f"avg spread {sum(c['spread'] for c in cs)/max(1,len(cs)):.3f}, "
              f"first {cs[0]['t']} last {cs[-1]['t']}", flush=True)
