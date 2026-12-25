#!/usr/bin/env python3
"""Decompose a cached variant's trades by H1 Kaufman ER(24) at entry, engine,
and entry hour. Read-only; uses champions_year_cache.json written by the report
script. Usage: python3 analyze_regime.py --csv <M1.csv> --cache <cache.json>
[--variant pyramid_1r]. Prints net$ per bucket; no trading, no orders."""
from __future__ import annotations
import argparse
import csv
import datetime
import json
from pathlib import Path


def _parse_ts(s: str) -> float:
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y.%m.%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt).replace(
                tzinfo=datetime.timezone.utc).timestamp()
        except ValueError:
            continue
    raise ValueError(f"bad timestamp: {s!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True, help="M1 CSV used for the run")
    ap.add_argument("--cache", required=True, help="champions_year_cache.json")
    ap.add_argument("--variant", default="pyramid_1r")
    ap.add_argument("--er-n", type=int, default=24)
    ap.add_argument("--json-out", default="", help="also write buckets as JSON")
    a = ap.parse_args()

    cache = json.loads(Path(a.cache).read_text())
    res = {r["variant"]: r for r in cache["results"]}
    if a.variant not in res:
        raise SystemExit(f"variant {a.variant!r} not in cache; have {list(res)}")
    trades = res[a.variant]["trades"]

    h1: dict[int, list] = {}
    with open(a.csv, newline="") as f:
        rdr = csv.DictReader(f)
        cols = {c.lower(): c for c in rdr.fieldnames or []}
        tcol = cols.get("time_utc") or cols.get("time") or cols.get("datetime")
        for r in rdr:
            ts = _parse_ts(r[tcol])
            k = int(ts // 3600 * 3600)
            o, hi, lo, c = (float(r[cols["open"]]), float(r[cols["high"]]),
                            float(r[cols["low"]]), float(r[cols["close"]]))
            if k not in h1:
                h1[k] = [o, hi, lo, c]
            else:
                b = h1[k]
                b[1] = max(b[1], hi)
                b[2] = min(b[2], lo)
                b[3] = c
    ks = sorted(h1)
    kidx = {k: i for i, k in enumerate(ks)}

    def er_at(ts: float) -> float | None:
        k = int(ts // 3600 * 3600)
        idx = kidx.get(k)
        n = a.er_n
        if idx is None or idx < n + 1:
            return None
        cl = [h1[ks[j]][3] for j in range(idx - n - 1, idx)]  # closed H1 only
        vol = sum(abs(cl[j] - cl[j - 1]) for j in range(1, len(cl)))
        return abs(cl[-1] - cl[0]) / vol if vol > 0 else 0.0

    by_eng: dict[str, dict] = {}
    by_hour: dict[int, dict] = {}
    by_er: dict[str, dict] = {}
    for t in trades:
        net = t["net_after_cost_usd"]
        e = "M5" if str(t.get("engine", "")).startswith("M5") else "H1"
        d = by_eng.setdefault(e, {"n": 0, "net": 0.0})
        d["n"] += 1
        d["net"] += net
        h = int(t["opened_at"] // 3600) % 24
        d = by_hour.setdefault(h, {"n": 0, "net": 0.0})
        d["n"] += 1
        d["net"] += net
        er = er_at(t["opened_at"])
        if er is None:
            continue
        b = ("<0.15" if er < 0.15 else "0.15-0.30" if er < 0.30
             else "0.30-0.45" if er < 0.45 else ">=0.45")
        d = by_er.setdefault(b, {"n": 0, "net": 0.0})
        d["n"] += 1
        d["net"] += net

    print(f"variant={a.variant}  trades={len(trades)}")
    print("by engine:")
    for e, d in sorted(by_eng.items()):
        print(f"  {e}: n={d['n']} net={d['net']:.2f}")
    print("by entry hour (UTC):")
    for h in sorted(by_hour):
        print(f"  {h:02d}: n={by_hour[h]['n']} net={by_hour[h]['net']:.2f}")
    print(f"by H1 ER({a.er_n}) at entry:")
    for b in ("<0.15", "0.15-0.30", "0.30-0.45", ">=0.45"):
        if b in by_er:
            print(f"  {b}: n={by_er[b]['n']} net={by_er[b]['net']:.2f}")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps({
            "variant": a.variant, "er_n": a.er_n, "trades": len(trades),
            "by_engine": by_eng,
            "by_hour": {str(h): d for h, d in sorted(by_hour.items())},
            "by_er": by_er,
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"json: {a.json_out}")


if __name__ == "__main__":
    main()
