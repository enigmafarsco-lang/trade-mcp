#!/usr/bin/env python3
"""Backtest Champions V2 on real M1 gold data (aggregated to M5). Paper only, ORDERS=0.

Loads the same reference M1 files the champion branches use
(time_utc,open,high,low,close,tick_volume,spread_points — 1 point = $0.001),
aggregates them to M5 bars with a per-bar median spread, and replays named
V2 configurations.  Use the fixed-lot pair (baseline_fixed vs v2_kids_fixed)
for clean attribution of the children effect: with dynamic risk sizing, one
variant's child P&L changes the next mothers' sizes and the delta stops
being the child effect alone (the confound found in the audit).

    python3 scripts/champions_v2_backtest.py --data XAUUSDm_M1_2025.csv.gz \
        --only baseline_fixed v2_kids_fixed --warmup-days 45 --out v2_2025.json
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trade_mcp.champions_v2 import ChampionsV2Config, run_replay  # noqa: E402

CONFIGS: dict[str, dict] = {
    # clean-attribution pair: identical fixed mothers, children on/off
    "baseline_fixed": dict(sizing_mode="fixed", fixed_lot=0.05, enable_children=False),
    "v2_kids_fixed": dict(sizing_mode="fixed", fixed_lot=0.05, enable_children=True),
    # realistic pair: 1.0% risk sizing (the user-year frontier), children on/off
    "baseline_risk": dict(sizing_mode="risk", risk_pct=1.0, enable_children=False),
    "v2_kids_risk": dict(sizing_mode="risk", risk_pct=1.0, enable_children=True),
    # children-rule ablation on fixed mothers
    "v2_kids_x3_fixed": dict(sizing_mode="fixed", fixed_lot=0.05, enable_children=True,
                             max_children=2, child_fracs=(1.0, 0.5, 0.35)),
    # fast kids: spawn at the milestone + re-acceleration bar, NO pullback wait —
    # tests whether the pullback delay (not the child idea) is what hurts
    "v2_kids_fast_fixed": dict(sizing_mode="fixed", fixed_lot=0.05, enable_children=True,
                               pullback_atr=0.0, min_add_interval_bars=1),
    "v2_mother_only_check": dict(sizing_mode="fixed", fixed_lot=0.05, enable_children=False,
                                 enable_h1=False),
}


def load_m1(path: Path) -> tuple[list[list[float]], list[float]]:
    """M1 bars + per-bar spread in USD. spread_points are $0.001 each."""
    opener = gzip.open if str(path).endswith(".gz") else open
    bars: list[list[float]] = []
    spreads: list[float] = []
    with opener(path, "rt") as f:
        rdr = csv.DictReader(f)
        cols = {c.lower().strip(): c for c in (rdr.fieldnames or [])}
        tcol = cols.get("time_utc") or cols.get("time") or cols.get("datetime")
        spcol = cols.get("spread_points")
        for row in rdr:
            try:
                ts = datetime.strptime(row[tcol].strip(), "%Y-%m-%d %H:%M:%S") \
                    .replace(tzinfo=timezone.utc).timestamp()
                o, h, low, c = (float(row[cols[k]]) for k in ("open", "high", "low", "close"))
                sp = float(row[spcol]) * 0.001 if spcol else 0.30
            except (ValueError, KeyError, TypeError):
                continue
            bars.append([ts, o, h, low, c, float(row.get(cols.get("tick_volume", ""), 0) or 0)])
            spreads.append(max(0.05, min(sp, 2.0)))
    order = sorted(range(len(bars)), key=lambda i: bars[i][0])
    return [bars[i] for i in order], [spreads[i] for i in order]


def aggregate_m5(bars: list[list[float]], spreads: list[float]) -> tuple[list[list[float]], list[float]]:
    """M1 -> M5. Only buckets fully covered by the input are kept."""
    out_b: list[list[float]] = []
    out_s: list[float] = []
    if not bars:
        return out_b, out_s
    last_close = bars[-1][0] + 60
    cur: list[float] | None = None
    sps: list[float] = []
    key: int | None = None

    def flush() -> None:
        if cur is not None and key is not None and key + 300 <= last_close:
            srt = sorted(sps)
            out_b.append(cur)
            out_s.append(srt[len(srt) // 2] if srt else 0.30)

    for bar, sp in zip(bars, spreads, strict=True):
        k = int(bar[0]) // 300 * 300
        if k != key:
            flush()
            cur = [float(k), bar[1], bar[2], bar[3], bar[4], bar[5]]
            sps = [sp]
            key = k
        else:
            assert cur is not None
            cur[2] = max(cur[2], bar[2])
            cur[3] = min(cur[3], bar[3])
            cur[4] = bar[4]
            cur[5] += bar[5]
            sps.append(sp)
    flush()
    return out_b, out_s


def main() -> int:
    ap = argparse.ArgumentParser(description="Champions V2 backtest on M1->M5 gold data (ORDERS=0)")
    ap.add_argument("--data", required=True, help="M1 .csv[.gz] (time_utc,...,spread_points)")
    ap.add_argument("--only", nargs="*", default=["baseline_fixed", "v2_kids_fixed"],
                    help=f"configs from {sorted(CONFIGS)}")
    ap.add_argument("--warmup-days", type=float, default=45.0,
                    help="leading bars with entries disabled (HTF context warmup)")
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    for name in args.only:
        if name not in CONFIGS:
            ap.error(f"unknown config {name!r}; choose from {sorted(CONFIGS)}")

    print(f"loading {args.data} ...", flush=True)
    m1, m1_spreads = load_m1(Path(args.data))
    m5, m5_spreads = aggregate_m5(m1, m1_spreads)
    warmup_bars = int(args.warmup_days * 288)
    print(f"M1 bars={len(m1)} -> M5 bars={len(m5)} warmup_bars={warmup_bars}", flush=True)

    results = []
    for name in args.only:
        cfg = ChampionsV2Config(initial_capital_usd=args.capital, **CONFIGS[name])
        t0 = time.time()
        print(f"[{name}] running ...", flush=True)
        res = run_replay(m5, m5_spreads, cfg=cfg, warmup_bars=warmup_bars)
        el = round(time.time() - t0, 1)
        s = res["summary"]
        print(f"[{name}] done {el}s baskets={s['baskets']} legs={s['legs']} "
              f"net={s['net_usd']} pf={s['pf']} wr={s['win_rate_pct']} "
              f"dd_usd={s['max_dd_usd']} expR={s['expectancy_r']} "
              f"censored={s['censored_baskets']}", flush=True)
        results.append({"config": name, "elapsed_s": el, "fingerprint": res["fingerprint"],
                        "summary": s, "baskets": res["baskets"], "legs": res["legs"]})

    if args.out:
        Path(args.out).write_text(json.dumps(
            {"data": str(args.data), "m1_bars": len(m1), "m5_bars": len(m5),
             "warmup_bars": warmup_bars, "results": results}, indent=1))
        print(f"saved -> {args.out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
