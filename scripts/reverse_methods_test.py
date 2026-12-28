#!/usr/bin/env python3
"""Formulated reverse-direction methods (R1-R7) on Alpari raw ticks (Nov-Dec 2026).

Source formulations: docs/METHODS-CATALOG-FA.md (U0-4, U0-7, sections 5/11/13,
U2 vc-jooon4/35 settings) and docs/shape-ma-gradient.md (sampled cross motor).
Two engines share the mode logic:
  A) sampled motor (shape-ma-gradient section B replication):
     every-10th-tick samples, MA100/400 samples, grad lookback 4 samples,
     gradsum gate = mean-grad(50) summed over 1000 samples, pct85 threshold from fit.
  B) vc-style raw-tick motor (U2 core of vc-jooon4/35 cfars):
     raw ticks, MA850/5000 ticks, grad lookback 4 ticks, gradsum = mean-grad(4)
     accumulated (acc mode) over 1000 ticks, exit grad lookback 200 ticks.
Modes evaluated on the same gated cross events:
  none / align / oppose / invert_all / invert_oppose_subset / studio_opp_grads
Threshold: 85th percentile of |gradsum| on the fit month (Nov); Dec is test.
PnL in bp, executable bid/ask at entry/exit ticks. PF from bp wins/losses.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import math
from pathlib import Path

import numpy as np


def load_ticks(path: Path):
    ts_l, bid_l, ask_l = [], [], []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        next(reader, None)
        for row in reader:
            if len(row) < 3:
                continue
            try:
                t, b, a = float(row[0]), float(row[1]), float(row[2])
            except ValueError:
                continue
            if b > 0 and a > 0:
                ts_l.append(t)
                bid_l.append(b)
                ask_l.append(a)
    ts = np.asarray(ts_l, dtype=np.float64)
    bid = np.asarray(bid_l, dtype=np.float64)
    ask = np.asarray(ask_l, dtype=np.float64)
    order = np.argsort(ts, kind="stable")
    return ts[order], bid[order], ask[order]


def ma_series(x, w):
    n = len(x)
    out = np.full(n, np.nan)
    if n >= w:
        cs = np.concatenate([[0.0], np.cumsum(x)])
        out[w - 1:] = (cs[w:] - cs[:-w]) / w
    return out


def grad_series(ma, lb):
    g = np.full(len(ma), np.nan)
    if lb > 0 and len(ma) > lb:
        g[lb:] = ma[lb:] - ma[:-lb]
    return g


def _roll(x, w, mean=True):
    n = len(x)
    out = np.full(n, np.nan)
    finite = np.isfinite(x)
    xf = np.where(finite, x, 0.0)
    cs = np.concatenate([[0.0], np.cumsum(xf)])
    cc = np.concatenate([[0], np.cumsum(finite.astype(np.int64))])
    idx = np.arange(n)
    lo = np.maximum(idx - w + 1, 0)
    cnt = cc[idx + 1] - cc[lo]
    s = cs[idx + 1] - cs[lo]
    ok = cnt >= w
    out[ok] = s[ok] / cnt[ok] if mean else s[ok]
    return out


def roll_mean(x, w):
    return _roll(x, w, mean=True)


def roll_sum(x, w):
    return _roll(x, w, mean=False)


def acc_sum(gavg):
    """Accumulated sum of gavg since its last sign change (zero segments skipped)."""
    n = len(gavg)
    out = np.full(n, np.nan)
    s = np.sign(np.where(np.isfinite(gavg), gavg, 0.0))
    change = np.flatnonzero(np.r_[True, s[1:] != s[:-1], True])
    cs = np.concatenate([[0.0], np.cumsum(np.where(np.isfinite(gavg), gavg, 0.0))])
    for a, b in zip(change[:-1], change[1:], strict=False):
        if s[a] == 0:
            continue
        out[a:b] = cs[a + 1:b + 1] - cs[a]
    return out


def pnl_bp(side, bid_e, ask_e, bid_x, ask_x):
    if side > 0:
        return math.log(bid_x / ask_e) * 1e4
    return math.log(bid_e / ask_x) * 1e4


def build_events(ts, bid, ask, w_fast, w_slow, grad_lb, exit_grad_lb,
                 ga_mean_w, gs_w, acc_mode, cap):
    mid = (bid + ask) / 2.0
    maf = ma_series(mid, w_fast)
    mas = ma_series(mid, w_slow)
    diff = maf - mas
    g_fast = grad_series(maf, grad_lb)
    g_slow = grad_series(mas, exit_grad_lb)
    gavg = roll_mean(g_fast, ga_mean_w)
    gradsum = acc_sum(gavg) if acc_mode else roll_sum(gavg, gs_w)
    sd = np.sign(diff)
    cross = np.flatnonzero(
        (sd[1:] != sd[:-1]) & np.isfinite(diff[1:]) & np.isfinite(diff[:-1]) & (sd[1:] != 0)
    ) + 1
    # exit-signal indices: reverse cross OR slow-grad sign flip
    sg = np.sign(np.where(np.isfinite(g_slow), g_slow, 0.0))
    gflip = np.flatnonzero((sg[1:] != sg[:-1]) & (sg[1:] != 0)) + 1
    exits_sorted = np.unique(np.concatenate([cross, gflip]))
    events = []
    for i in cross:
        if not (np.isfinite(gradsum[i]) and np.isfinite(g_fast[i]) and np.isfinite(g_slow[i])):
            continue
        j_candidates = [i + cap, len(mid) - 1]
        k = int(np.searchsorted(exits_sorted, i + 1))
        if k < len(exits_sorted):
            j_candidates.append(int(exits_sorted[k]))
        j = min(j_candidates)
        if j <= i:
            continue
        side_cross = 1 if diff[i] > 0 else -1
        events.append({
            "i": int(i), "j": int(j), "side_cross": side_cross,
            "gradsum": float(gradsum[i]), "g_fast": float(g_fast[i]), "g_slow": float(g_slow[i]),
            "pnl_buy": pnl_bp(+1, bid[i], ask[i], bid[j], ask[j]),
            "pnl_sell": pnl_bp(-1, bid[i], ask[i], bid[j], ask[j]),
            "ts": float(ts[i]),
        })
    return events, gradsum


def mode_pnl(ev, mode):
    sc = ev["side_cross"]
    gs = ev["gradsum"]
    aligned = (gs > 0) == (sc > 0) if gs != 0 else False
    if mode == "none":
        return ev["pnl_buy"] if sc > 0 else ev["pnl_sell"]
    if mode == "align":
        return (ev["pnl_buy"] if sc > 0 else ev["pnl_sell"]) if aligned else None
    if mode == "oppose":
        return (ev["pnl_buy"] if sc > 0 else ev["pnl_sell"]) if not aligned else None
    if mode == "invert_all":
        return ev["pnl_sell"] if sc > 0 else ev["pnl_buy"]
    if mode == "invert_oppose_subset":
        if aligned:
            return ev["pnl_buy"] if sc > 0 else ev["pnl_sell"]
        return ev["pnl_sell"] if sc > 0 else ev["pnl_buy"]
    if mode == "studio_opp_grads":
        gf, gx = ev["g_fast"], ev["g_slow"]
        if gf == 0 or gx == 0 or (gf > 0) == (gx > 0):
            return None
        return ev["pnl_buy"] if gf > 0 else ev["pnl_sell"]
    raise ValueError(mode)


def stats(pnls):
    if not pnls:
        return "n=0"
    a = np.asarray(pnls, dtype=np.float64)
    wins = a[a > 0].sum()
    losses = -a[a < 0].sum()
    pf = wins / losses if losses > 0 else float("inf")
    return f"n={len(a):>5} win={(a > 0).mean():.1%} PF={pf:.3f} mean={a.mean():+.2f}bp sum={a.sum():+.0f}bp"


def run_engine(name, months_ts, w_fast, w_slow, grad_lb, exit_grad_lb,
               ga_mean_w, gs_w, acc_mode, cap, sample_step=1):
    print(f"\n### Engine {name}: fast={w_fast} slow={w_slow} grad_lb={grad_lb} "
          f"exit_lb={exit_grad_lb} ga_mean={ga_mean_w} gs={gs_w} acc={acc_mode} cap={cap} step={sample_step}")
    per_month = {}
    for label, (ts, bid, ask) in months_ts.items():
        if sample_step > 1:
            sl = slice(None, None, sample_step)
            ts, bid, ask = ts[sl], bid[sl], ask[sl]
        ev, gradsum = build_events(ts, bid, ask, w_fast, w_slow, grad_lb,
                                   exit_grad_lb, ga_mean_w, gs_w, acc_mode, cap)
        per_month[label] = (ev, gradsum)
    fit_label = next(iter(per_month))
    fit_gs = per_month[fit_label][1]
    thr = float(np.nanpercentile(np.abs(fit_gs), 85))
    print(f"fit threshold |gradsum| pct85 ({fit_label}) = {thr:.4f}")
    for label, (ev, _) in per_month.items():
        gated = [e for e in ev if abs(e["gradsum"]) >= thr]
        print(f"-- {label} (gated events={len(gated)}):")
        for mode in ("none", "align", "oppose", "invert_all", "invert_oppose_subset", "studio_opp_grads"):
            pnls = [p for p in (mode_pnl(e, mode) for e in gated) if p is not None]
            print(f"   {mode:<22} {stats(pnls)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--nov", default="history/2026-11/ticks.csv.gz")
    ap.add_argument("--dec", default="history/2026-12/ticks.csv.gz")
    args = ap.parse_args()

    months = {}
    for label, path in (("NOV(fit)", args.nov), ("DEC(test)", args.dec)):
        ts, bid, ask = load_ticks(Path(path))
        months[label] = (ts, bid, ask)
        print(f"{label}: ticks={len(ts):,} {path}")

    # Engine A: sampled motor (shape-ma-gradient B): MA100/400 samples, grad_lb 4,
    # gradavg mean 50, gradsum sum 1000, cap 720 samples.
    run_engine("A sampled100/400", months, 100, 400, 4, 40, 50, 1000, False, 720, sample_step=10)
    # Engine B: vc-style raw ticks (U2 core): MA850/5000 ticks, grad_lb 4,
    # gradavg mean 4, acc sum over 1000 ticks, exit grad lookback 200, cap 20000 ticks.
    run_engine("B raw850/5000", months, 850, 5000, 4, 200, 4, 1000, True, 20000, sample_step=1)


if __name__ == "__main__":
    main()
