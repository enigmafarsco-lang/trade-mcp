#!/usr/bin/env python3
"""Cross-symbol gold-trend confirmation check: XAUUSD vs XAGUSD (stdlib only).

Question (from the trend motors built so far): a short bullish/bearish move in
gold alone does not reliably become a long trend (e.g. a 20-minute trend).
Can another gold-related symbol confirm the gold trend?

Candidate tested here: XAGUSD (silver) — same precious-metals complex, mined
together, normally the most correlated liquid symbol to gold.

Data (both Dukascopy, true UTC, so the clocks align second by second):
  - Gold:   1-second files made by scripts/prepare_xau_1s.py
            <gold-dir>/XAUUSD_duka_YYYY-MM-DD.jsonl.gz  rows {ts, bid, ask}
  - Silver: raw tick CSVs from
            https://github.com/YoussefMaximous/XAUUSD-XAGUSD-AUG21-NOV20
            <silver-dir>/YYYY-MM-DD.csv  rows timestamp(ms),askPrice,bidPrice,...
            aggregated here to 1-second last-tick mid (no invented seconds).

Metrics (all on common seconds, sampled every 60s):
  1. Pearson correlation of log returns at horizons 60/300/1200/3600s.
  2. Lead-lag: corr(silver 60s return at t, gold 60s return at t+k).
  3. 20-minute trend agreement and continuation:
       trend_H(t)  = log(P[t]/P[t-H])
       future_H(t) = log(P[t+H]/P[t])
     base continuation rate vs conditional on silver trend agreeing/disagreeing.

This is exploratory evidence, not a trading rule: overlapping windows are
correlated samples, and correlation is not causation. See
docs/CROSS-SYMBOL-GOLD-TREND-FA.md for the write-up.

Examples:
  python3 scripts/cross_symbol_trend_check.py --from 2026-09-01 --to 2026-09-30
  python3 scripts/cross_symbol_trend_check.py --from 2026-09-01 --to 2026-09-30 --json out.json
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
from pathlib import Path

HORIZONS = (60, 300, 1200, 3600)
LEADLAG_STEPS = (-600, -300, -120, -60, 0, 60, 120, 300, 600)
SAMPLE_EVERY = 60


def load_gold_1s(gold_dir: Path, date_from: str, date_to: str) -> dict[int, float]:
    out: dict[int, float] = {}
    for path in sorted(gold_dir.glob("XAUUSD_duka_*.jsonl.gz")):
        day = path.stem.split("_")[-1].replace(".jsonl", "")
        if not (date_from <= day <= date_to):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    bid, ask, ts = float(row["bid"]), float(row["ask"]), int(row["ts"])
                except (ValueError, KeyError, TypeError):
                    continue
                if bid > 0 and ask > 0:
                    out[ts] = (bid + ask) / 2.0
    return out


def load_silver_1s(silver_dir: Path, date_from: str, date_to: str) -> dict[int, float]:
    out: dict[int, float] = {}
    for path in sorted(silver_dir.glob("*.csv")):
        day = path.stem
        if not (date_from <= day <= date_to):
            continue
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                try:
                    sec = int(float(row["timestamp"])) // 1000
                    bid, ask = float(row["bidPrice"]), float(row["askPrice"])
                except (ValueError, KeyError, TypeError):
                    continue
                if bid > 0 and ask > 0:
                    out[sec] = (bid + ask) / 2.0  # last tick of the second wins
    return out


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def logret(series: dict[int, float], ts: int, horizon: int) -> float | None:
    a, b = series.get(ts), series.get(ts - horizon)
    if a is None or b is None or a <= 0 or b <= 0:
        return None
    return math.log(a / b)


def _sign(v: float) -> int:
    return (v > 0) - (v < 0)


def analyse(gold: dict[int, float], silver: dict[int, float]) -> dict:
    common = sorted(set(gold) & set(silver))
    sampled = [t for t in common if t % SAMPLE_EVERY == 0]

    report: dict = {
        "common_seconds": len(common),
        "sampled_seconds": len(sampled),
        "horizons": {},
        "leadlag_60s": {},
        "trend_continuation": {},
    }

    for h in HORIZONS:
        rg, rs = [], []
        for t in sampled:
            a, b = logret(gold, t, h), logret(silver, t, h)
            if a is not None and b is not None:
                rg.append(a)
                rs.append(b)
        report["horizons"][str(h)] = {"n": len(rg), "corr": pearson(rg, rs)}

    # silver return at t vs gold return at t+k (k>0 means silver moves first)
    silver60 = {t: logret(silver, t, 60) for t in sampled}
    gold60 = {t: logret(gold, t, 60) for t in sampled}
    for k in LEADLAG_STEPS:
        xs, ys = [], []
        for t in sampled:
            a, b = silver60.get(t), gold60.get(t + k)
            if a is not None and b is not None:
                xs.append(a)
                ys.append(b)
        report["leadlag_60s"][str(k)] = {"n": len(xs), "corr": pearson(xs, ys)}

    for h in (300, 1200):
        agree = dis = cont_base = cont_agree = cont_dis = total = 0
        for t in sampled:
            tg, ts_ = logret(gold, t, h), logret(silver, t, h)
            fut = None
            a, b = gold.get(t + h), gold.get(t)
            if a is not None and b is not None and a > 0 and b > 0:
                fut = math.log(a / b)
            if tg is None or ts_ is None or fut is None:
                continue
            sg, ss, sf = _sign(tg), _sign(ts_), _sign(fut)
            if sg == 0 or ss == 0 or sf == 0:
                continue
            total += 1
            same = sf == sg
            cont_base += same
            if ss == sg:
                agree += 1
                cont_agree += same
            else:
                dis += 1
                cont_dis += same
        report["trend_continuation"][str(h)] = {
            "n": total,
            "trend_agreement_rate": (agree / total) if total else None,
            "base_continuation_rate": (cont_base / total) if total else None,
            "continuation_when_silver_agrees": (cont_agree / agree) if agree else None,
            "n_agree": agree,
            "continuation_when_silver_disagrees": (cont_dis / dis) if dis else None,
            "n_disagree": dis,
        }
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gold-dir", default="data/xau_1s_2026-06_12/XAUUSD_duka")
    ap.add_argument("--silver-dir", default="~/xag_duka/data/xagusd")
    ap.add_argument("--from", dest="date_from", default="2026-09-01")
    ap.add_argument("--to", dest="date_to", default="2026-09-30")
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    gold = load_gold_1s(Path(args.gold_dir), args.date_from, args.date_to)
    silver = load_silver_1s(Path(os.path.expanduser(args.silver_dir)), args.date_from, args.date_to)
    report = analyse(gold, silver)
    report["from"], report["to"] = args.date_from, args.date_to
    report["gold_seconds"], report["silver_seconds"] = len(gold), len(silver)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"XAUUSD vs XAGUSD  {args.date_from}..{args.date_to} (Dukascopy, UTC)")
    print(f"common seconds: {report['common_seconds']:,}  sampled(60s): {report['sampled_seconds']:,}")
    print("\nreturn correlation by horizon:")
    for h, v in report["horizons"].items():
        c = v["corr"]
        print(f"  {int(h)//60:>3} min  n={v['n']:>7,}  corr={c:+.3f}" if c is not None else f"  {h}s  n={v['n']}  corr=n/a")
    print("\nlead-lag (silver 60s ret at t vs gold 60s ret at t+k; k>0 = silver leads):")
    for k, v in report["leadlag_60s"].items():
        c = v["corr"]
        print(f"  k={int(k):>+5}s  n={v['n']:>7,}  corr={c:+.3f}" if c is not None else f"  k={k}  n/a")
    print("\ntrend continuation (silver as confirmation filter):")
    for h, v in report["trend_continuation"].items():
        def pct(x):
            return f"{x:.1%}" if x is not None else "n/a"
        print(f"  horizon {int(h)//60} min: agreement={pct(v['trend_agreement_rate'])}"
              f"  base continuation={pct(v['base_continuation_rate'])}"
              f"  agree->{pct(v['continuation_when_silver_agrees'])} (n={v['n_agree']:,})"
              f"  disagree->{pct(v['continuation_when_silver_disagrees'])} (n={v['n_disagree']:,})")


if __name__ == "__main__":
    main()
