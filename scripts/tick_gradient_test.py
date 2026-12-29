"""Standalone test of the tick-level mid-price gradient (MG), per the review spec.

    .venv/bin/python scripts/tick_gradient_test.py --ticks data/ticks/ticks_11.csv data/ticks/ticks_12.csv

Definitions (tick counts, not bars):
  mid   = (bid + ask) / 2
  MA1   = mean of the last 20 mids
  G[t]  = MA1[t] - MA1[t-4]
  MG[t] = mean of the last 20 values of G

Entry: |MG| crosses above a threshold (rising edge). Fill at the NEXT tick (buy at ask,
sell at bid). Exit: first tick at or after entry time + H seconds, at the opposite side.
Mode "with": side = sign(MG); "against": side = -sign(MG). No overlapping trades.

Selection: thresholds (80/90/95/99 percentile of |MG|), mode and H are picked on the first
60% of ticks by in-sample mean net per trade; then run ONCE on the last 40%.
Null: 1000 random strategies with the same OOS trade count, hours of day and hold time,
random direction. Pass: OOS total net > 95% of the null runs.
"""

from __future__ import annotations

import argparse
import bisect
import datetime as dt
import pathlib
import random
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
HOLDS = (10, 30, 60, 120, 300)
PCTS = (80, 90, 95, 99)
MODES = ("with", "against")


def load_ticks(paths):
    rows = []
    for p in paths:
        with open(p) as fh:
            next(fh)
            for line in fh:
                parts = line.strip().split(",")
                if len(parts) == 3:
                    rows.append((float(parts[0]), float(parts[1]), float(parts[2])))
    rows.sort(key=lambda r: r[0])
    ts = [r[0] for r in rows]
    bid = [r[1] for r in rows]
    ask = [r[2] for r in rows]
    return ts, bid, ask


def gradient(mid: list[float]) -> list[float | None]:
    n = len(mid)
    ma1: list[float | None] = [None] * n
    s = 0.0
    for i in range(n):
        s += mid[i]
        if i >= 20:
            s -= mid[i - 20]
        if i >= 19:
            ma1[i] = s / 20
    g: list[float | None] = [None] * n
    for i in range(n):
        if i >= 4 and ma1[i] is not None and ma1[i - 4] is not None:
            g[i] = ma1[i] - ma1[i - 4]
    mg: list[float | None] = [None] * n
    gs = 0.0
    buf: list[float] = []
    for i in range(n):
        if g[i] is None:
            continue
        buf.append(g[i])
        gs += g[i]
        if len(buf) > 20:
            gs -= buf.pop(0)
        if len(buf) == 20:
            mg[i] = gs / 20
    return mg


def simulate(ts, bid, ask, entries, hold, lo_idx, hi_idx):
    """entries: list of (tick index of signal, side). Returns list of net pnl per trade."""
    pnls = []
    last_exit_ts = -1.0
    for t, side in entries:
        if t + 1 >= hi_idx or ts[t] < last_exit_ts:
            continue
        e_idx = t + 1
        entry = ask[e_idx] if side > 0 else bid[e_idx]
        exit_time = ts[e_idx] + hold
        j = bisect.bisect_left(ts, exit_time, e_idx, hi_idx)
        if j >= hi_idx:
            continue
        ex = bid[j] if side > 0 else ask[j]
        pnls.append((ex - entry) * side)
        last_exit_ts = ts[j]
    return pnls


def signal_list(mg, lo, hi, thr, mode):
    out = []
    prev = False
    for i in range(lo, hi):
        v = mg[i]
        if v is None:
            prev = False
            continue
        above = abs(v) > thr
        if above and not prev and v != 0:
            side = 1 if v > 0 else -1
            out.append((i, side if mode == "with" else -side))
        prev = above
    return out


def stats(p):
    if not p:
        return {"n": 0, "net": 0.0, "mean": 0.0, "pf": 0.0}
    w = sum(x for x in p if x > 0)
    loss = -sum(x for x in p if x <= 0)
    return {"n": len(p), "net": sum(p), "mean": sum(p) / len(p), "pf": (w / loss) if loss else float("inf")}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--out", default=str(ROOT / "reports" / "tick_gradient_test.md"))
    ap.add_argument("--null", type=int, default=1000)
    args = ap.parse_args()
    random.seed(7)

    ts, bid, ask = load_ticks(args.ticks)
    n = len(ts)
    mid = [(b + a) / 2 for b, a in zip(bid, ask, strict=True)]
    mg = gradient(mid)
    split = int(n * 0.6)
    warm = 44
    utc = lambda x: dt.datetime.fromtimestamp(x, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M")  # noqa: E731

    lines = [
        "# Tick mid-gradient test (standalone)",
        "",
        f"Ticks: {n:,} from {utc(ts[0])} to {utc(ts[-1])} UTC. Split: IS first 60% ({utc(ts[split])} onward is OOS).",
        "Spread is the REAL bid/ask of each tick. Median spread: "
        f"{statistics.median(a - b for b, a in zip(bid[::50], ask[::50], strict=True)):.3f}.",
        "",
    ]

    # IS grid
    is_abs = sorted(abs(v) for v in mg[warm:split] if v is not None)
    thr_of = {p: is_abs[min(len(is_abs) - 1, int(len(is_abs) * p / 100))] for p in PCTS}
    grid = []
    lines += ["## In-sample grid (first 60%)", "", "| pct | threshold | mode | H s | n | mean net | PF |", "|---:|---:|---|---:|---:|---:|---:|"]
    for p, mode, h in ((p, m, h) for p in PCTS for m in MODES for h in HOLDS):
        sig = signal_list(mg, warm, split, thr_of[p], mode)
        pn = simulate(ts, bid, ask, sig, h, warm, split)
        st = stats(pn)
        grid.append((st["mean"] if st["n"] >= 30 else -1e9, p, mode, h, st))
        lines.append(f"| {p} | {thr_of[p]:.5f} | {mode} | {h} | {st['n']} | {st['mean']:.4f} | {st['pf']:.3f} |")
    best = max(grid, key=lambda x: x[0])
    _, bp, bmode, bh, bst = best
    lines += ["", f"IS choice (best mean net per trade with n>=30): pct {bp}, mode {bmode}, H {bh}s, IS n {bst['n']}, IS mean {bst['mean']:.4f}.", ""]

    # OOS once
    oos_hi = n
    sig = signal_list(mg, split, oos_hi, thr_of[bp], bmode)
    pn = simulate(ts, bid, ask, sig, bh, split, oos_hi)
    ost = stats(pn)
    lines += ["## OOS (last 40%), run once", "", f"n {ost['n']}, total net {ost['net']:.2f} price units per 1 oz, mean {ost['mean']:.4f}, PF {ost['pf']:.3f}.", ""]

    # Random null: same count, random direction, same hour-of-day mix, same hold
    hours = [int((ts[t] % 86400) // 3600) for t, _ in sig]
    by_hour: dict[int, list[int]] = {}
    for i in range(split, oos_hi - 1):
        by_hour.setdefault(int((ts[i] % 86400) // 3600), []).append(i)
    rng = random.Random(7)
    nulls = []
    for _ in range(args.null):
        rnd = []
        for h_ in hours:
            pool = by_hour.get(h_)
            if not pool:
                continue
            rnd.append((rng.choice(pool), rng.choice((1, -1))))
        rnd.sort()
        nulls.append(sum(simulate(ts, bid, ask, rnd, bh, split, oos_hi)))
    beat = sum(1 for x in nulls if ost["net"] > x) / len(nulls)
    lines += [
        "## Random null (1000 runs)",
        "",
        f"Null mean total net {statistics.mean(nulls):.2f}; strategy OOS total net {ost['net']:.2f}; "
        f"strategy beats {beat * 100:.1f}% of nulls.",
        "",
        "## Verdict",
        "",
        "PASS" if (ost["net"] > 0 and beat > 0.95) else "FAIL (gate: OOS net > 0 and better than 95% of random runs)",
        "",
        "Not done: comparison with the dashboard export (no file was provided).",
        "",
    ]
    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines) + "\n"
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    main()
