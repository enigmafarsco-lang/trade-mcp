#!/usr/bin/env python3
"""Full-period report: run every accepted/rejected config across all 7 months.

Sections 25 and 26 split the fit into Jun-Aug and Sep-Nov and only looked at
Dec 1-20 separately, which hides month-to-month behaviour. This script loads the
whole window (2026-06-01 .. 2026-12-20, ~6.7 months) in one pass and reports,
for every configuration, the per-month PF / net / baskets / win rate plus
portfolio-level risk numbers (max drawdown of the trade-sequence equity,
longest losing streak, best and worst month). Use it for any future pattern:
the rule is that a candidate is only "found" once it has been shown on all
months, not on the two halves it was tuned on.

Run: .venv/bin/python scripts/full_period_report.py
"""

import sys
from collections import Counter

sys.path.insert(0, 'scripts')
import countertrend_basket_lab as lab  # noqa: E402
import numpy as np  # noqa: E402
import winner_pattern_basket_lab as W  # noqa: E402

MONTHS = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12']

# Section 27: the section-26 gate tightened from z<=1.8 to z<=1.65 after the
# seven-month test showed June/November were being paid for by whipsaw stops
# that only the looser gate admitted.
FINAL_FULL = dict(W.FINAL, max_entry_z=1.65, step=2.5, maxlegs=6, stop_steps=6)

CONFIGS = [
    ('sec25 base (no gate, $5/3leg)',
     lambda D: lab.simulate(D)),
    ('sec26 FINAL (gate z<=1.8)',
     lambda D: W.simulate_pattern(D, **W.FINAL, step=2.5, maxlegs=6, stop_steps=6)),
    ('sec27 FINAL_FULL (gate z<=1.65)',
     lambda D: W.simulate_pattern(D, **FINAL_FULL)),
    ('sec26 S1 (gate, $2.5/5leg)',
     lambda D: W.simulate_pattern(D, **W.FINAL, step=2.5, maxlegs=5, stop_steps=6)),
    ('sec26 S4 icdf (gate)',
     lambda D: W.simulate_pattern(D, **W.FINAL, step_mode='icdf',
                                  leg_offsets=[3.7, 8.7, 15.0], maxlegs=4, stop_dollars=22.5)),
    ('sec26 S2 pyramid (gate)',
     lambda D: W.simulate_pattern(D, **W.FINAL, step=2.5, maxlegs=6, stop_steps=6,
                                  profit_add_thr=50.0)),
    ('sec26 S3 vol step (gate)',
     lambda D: W.simulate_pattern(D, **W.FINAL, step_mode='vol', vol_step_c=0.5,
                                  maxlegs=4, stop_steps=3)),
    ('pattern: sigma0<=$6 only',
     lambda D: W.simulate_pattern(D, pattern_any=False, max_sig0=6.0,
                                  max_depth_dollars=None, max_entry_z=None,
                                  step=2.5, maxlegs=6, stop_steps=6)),
    ('pattern: depth<=$2 only',
     lambda D: W.simulate_pattern(D, pattern_any=False, max_sig0=None,
                                  max_depth_dollars=2.0, max_entry_z=None,
                                  step=2.5, maxlegs=6, stop_steps=6)),
    ('pattern: z<=1.8 only',
     lambda D: W.simulate_pattern(D, pattern_any=False, max_sig0=None,
                                  max_depth_dollars=None, max_entry_z=1.8,
                                  step=2.5, maxlegs=6, stop_steps=6)),
]


def pf_net(bs):
    pf, n, net, wr = W.stats(bs)
    return W.cap(pf), n, net, wr


def drawdown(bs):
    """Max drawdown of cumulative basket pnl in trade order."""
    if not bs:
        return 0.0
    eq = np.cumsum([b['pnl'] for b in bs])
    peak = np.maximum.accumulate(eq)
    return float((eq - peak).min())


def longest_streak(bs):
    best = cur = 0
    for b in bs:
        cur = cur + 1 if b['pnl'] < 0 else 0
        best = max(best, cur)
    return best


def day_table(bs):
    by_day = {}
    for b in bs:
        by_day[b['date']] = by_day.get(b['date'], 0.0) + b['pnl']
    if not by_day:
        return None, None, {}
    best = max(by_day.items(), key=lambda kv: kv[1])
    worst = min(by_day.items(), key=lambda kv: kv[1])
    return best, worst, by_day


SWEEP = [
    ('FINAL', {}),
    ('stop_steps=7', dict(stop_steps=7)),
    ('stop_steps=8', dict(stop_steps=8)),
    ('maxlegs=5', dict(maxlegs=5)),
    ('step=$3', dict(step=3.0)),
    ('delta=$0', dict(delta=0.0)),
    ('delta=$3', dict(delta=3.0)),
    ('k_sigma=2.2', dict(k_sigma=2.2)),
    ('time_stop=240', dict(time_stop=240)),
    ('time_stop=360', dict(time_stop=360)),
    ('sig0<=4', dict(max_sig0=4.0)),
    ('depth<=$1.5', dict(max_depth_dollars=1.5)),
    ('z<=1.7', dict(max_entry_z=1.7)),
    ('z<=1.65', dict(max_entry_z=1.65)),
    ('z<=1.75', dict(max_entry_z=1.75)),
    ('z<=1.7 + t240', dict(max_entry_z=1.7, time_stop=240)),
    ('z<=1.7 + t360', dict(max_entry_z=1.7, time_stop=360)),
    ('z<=1.7 + maxlegs5', dict(max_entry_z=1.7, maxlegs=5)),
    ('z<=1.7 + stop7', dict(max_entry_z=1.7, stop_steps=7)),
    ('z<=1.7 + delta3', dict(max_entry_z=1.7, delta=3.0)),
    ('z<=1.7 + sig0<=8', dict(max_entry_z=1.7, max_sig0=8.0)),
]


def sweep(D):
    """Neighbourhood of the FINAL config, each scored on all seven months."""
    print("\nneighbourhood sweep on the full window "
          "(monthly PF, then total):")
    header = f"  {'variant':16s} " + " ".join(f"{m[5:]:>5s}" for m in MONTHS) + f" {'TOT':>6s} {'net':>8s} {'m>=1':>5s}"
    print(header)
    base_kw = dict(FINAL_FULL)
    for label, over in SWEEP:
        bs = W.simulate_pattern(D, **{**base_kw, **over})
        row = []
        pos = 0
        for m in MONTHS:
            sub = [b for b in bs if b['date'][:7] == m]
            pf = W.cap(W.stats(sub)[0])
            pos += pf >= 1.0
            row.append(f"{pf:5.2f}")
        pf, n, net, wr = W.stats(bs)
        print(f"  {label:16s} " + " ".join(row) + f" {W.cap(pf):6.2f} {net:+8.0f} {pos:4d}/7")


def june_autopsy(D):
    """June is the only losing month for the FINAL config: dissect it."""
    bs = sorted(W.simulate_pattern(D, **FINAL_FULL), key=lambda b: (b['date'], b['hour']))
    jun = [b for b in bs if b['date'][:7] == '2026-06']
    print("\nJune autopsy (FINAL config):")
    pf, n, net, wr = W.stats(jun)
    print(f"  June: PF={W.cap(pf):.2f} n={n} net=${net:+.0f} WR={wr:.0f}%")
    print("  exits:", dict(Counter(b['reason'] for b in jun)))
    print("  legs:", dict(sorted(Counter(b['legs'] for b in jun).items())))
    losers = [b for b in jun if b['pnl'] <= 0]
    print(f"  losers: {len(losers)} | total loss ${sum(b['pnl'] for b in losers):+.0f} "
          f"| worst ${min(b['pnl'] for b in losers):+.0f}")
    for tag, sel in (('loser', losers), ('winner', [b for b in jun if b['pnl'] > 0])):
        if not sel:
            continue
        print(f"  {tag}s: sig0 median ${np.median([b['sig0'] for b in sel]):.1f}, "
              f"depth median ${np.median([b['depth_sig'] * b['sig0'] for b in sel]):.1f}, "
              f"legs median {np.median([b['legs'] for b in sel]):.0f}")
    for b in sorted(losers, key=lambda b: b['pnl'])[:8]:
        print(f"    {b['date']} {b['hour']:02d}h dir={b['dir']:+d} legs={b['legs']} "
              f"{b['reason']:8s} pnl=${b['pnl']:+7.0f} sig0=${b['sig0']:.1f} "
              f"depth=${b['depth_sig'] * b['sig0']:.1f}")


def monthly_detail(D):
    """Month-by-month P/L, gross, PF, win rate, floating loss and lot usage."""
    bs = sorted(W.simulate_pattern(D, **FINAL_FULL), key=lambda b: (b['date'], b['hour']))
    lots = np.array([b['lots'] for b in bs])
    print("\n--- month-by-month detail, sec27 FINAL_FULL ---")
    print(f"lot size: 0.1 per leg ($1 move = $10), max 6 legs = 0.6 lot; "
          f"mean legs {lots.mean() / 0.1:.2f}, median {np.median(lots) / 0.1:.0f}, "
          f"max {lots.max() / 0.1:.0f} legs, baskets at max legs "
          f"{np.mean(np.isclose(lots, 0.6)) * 100:.0f}%")
    print(f"  {'month':8s} {'n':>3s} {'WR':>4s} {'gross+':>7s} {'gross-':>7s} {'net':>7s} "
          f"{'PF':>5s} {'margin':>6s} {'avgWin':>6s} {'avgLoss':>7s} "
          f"{'worstMAE':>8s} {'avgMAE':>7s} {'worstDay':>8s} {'maxDD':>7s}")
    rows = []
    for m in MONTHS:
        sub = [b for b in bs if b['date'][:7] == m]
        pnl = np.array([b['pnl'] for b in sub])
        gross_w, gross_l = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
        pf = min(gross_w / gross_l, 9.99) if gross_l else 9.99
        mae = np.array([b['mae'] for b in sub])
        by_day = {}
        for b in sub:
            by_day[b['date']] = by_day.get(b['date'], 0.0) + b['pnl']
        eq = np.cumsum(pnl)
        dd = float((eq - np.maximum.accumulate(eq)).min())
        margin = pnl.sum() / gross_w * 100 if gross_w else 0.0
        print(f"  {m:8s} {len(sub):3d} {(pnl > 0).mean() * 100:3.0f}% {gross_w:7.0f} {gross_l:7.0f} "
              f"{pnl.sum():+7.0f} {pf:5.2f} {margin:5.0f}% {pnl[pnl > 0].mean():6.0f} "
              f"{pnl[pnl <= 0].mean():7.0f} {mae.min():8.0f} {mae.mean():7.0f} "
              f"{min(by_day.values()):+8.0f} {dd:+7.0f}")
        rows += sub
    pnl = np.array([b['pnl'] for b in rows])
    gross_w, gross_l = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    eq = np.cumsum(pnl)
    mae = np.array([b['mae'] for b in rows])
    print(f"  {'TOTAL':8s} {len(rows):3d} {(pnl > 0).mean() * 100:3.0f}% {gross_w:7.0f} {gross_l:7.0f} "
          f"{pnl.sum():+7.0f} {gross_w / gross_l:5.2f} {pnl.sum() / gross_w * 100:5.0f}% "
          f"{pnl[pnl > 0].mean():6.0f} {pnl[pnl <= 0].mean():7.0f} {mae.min():8.0f} "
          f"{mae.mean():7.0f} {'':8s} {float((eq - np.maximum.accumulate(eq)).min()):+7.0f}")
    print("  mean floating loss by leg count: "
          + ", ".join(f"{k}leg ${np.mean([b['mae'] for b in rows if b['legs'] == k]):.0f}"
                      f"(n={sum(1 for b in rows if b['legs'] == k)})" for k in range(1, 7)))
    worst = sorted(rows, key=lambda b: b['mae'])[:5]
    print("  worst floating loss baskets:")
    for b in worst:
        print(f"    {b['date']} {b['hour']:02d}h dir={b['dir']:+d} legs={b['legs']} "
              f"MAE=${b['mae']:+.0f} MFE=${b['mfe']:+.0f} {b['reason']:8s} "
              f"pnl=${b['pnl']:+.0f} {b['dur']}m")


def main():
    print("loading full window 2026-06-01 .. 2026-12-20 ...")
    D = W.prepare('2026-06-01', '2026-12-20')
    first_day = lab.day_of(D, int(np.flatnonzero(np.isfinite(D['C']))[0]))
    last_day = lab.day_of(D, int(np.flatnonzero(np.isfinite(D['C']))[-1]))
    print(f"bars: {int(np.isfinite(D['C']).sum())} minutes, {first_day} .. {last_day}")

    for name, run in CONFIGS:
        bs = run(D)
        bs = sorted(bs, key=lambda b: (b['date'], b['hour']))
        pf, n, net, wr = pf_net(bs)
        months = {}
        print(f"\n=== {name} ===")
        print(f"  {'month':8s} {'PF':>6s} {'n':>4s} {'net':>9s} {'WR':>6s}  {'cum':>9s}")
        cum = 0.0
        for m in MONTHS:
            sub = [b for b in bs if b['date'][:7] == m]
            p, k, nt, w = pf_net(sub)
            cum += nt
            months[m] = (p, k, nt, w)
            print(f"  {m:8s} {p:6.2f} {k:4d} {nt:+9.0f} {w:5.0f}%  {cum:+9.0f}")
        print(f"  {'TOTAL':8s} {pf:6.2f} {n:4d} {net:+9.0f} {wr:5.0f}%")
        pos = sum(1 for m in MONTHS if months[m][0] >= 1.0)
        best_m = max(MONTHS, key=lambda m: months[m][2])
        worst_m = min(MONTHS, key=lambda m: months[m][2])
        best_d, worst_d, _ = day_table(bs)
        print(f"  months with PF>=1: {pos}/7 | best month {best_m} {months[best_m][2]:+.0f} "
              f"| worst month {worst_m} {months[worst_m][2]:+.0f}")
        print(f"  max DD ${drawdown(bs):+.0f} | longest losing streak {longest_streak(bs)} "
              f"| best day {best_d[0]} {best_d[1]:+.0f} | worst day {worst_d[0]} {worst_d[1]:+.0f}")
        if name.startswith('sec27'):
            print("  exits:", dict(Counter(b['reason'] for b in bs)),
                  "| legs:", dict(sorted(Counter(b['legs'] for b in bs).items())))
            wins = [b['pnl'] for b in bs if b['pnl'] > 0]
            losses = [b['pnl'] for b in bs if b['pnl'] <= 0]
            print(f"  avg win ${np.mean(wins):.0f} / avg loss ${np.mean(losses):.0f} "
                  f"| expectancy ${np.mean([b['pnl'] for b in bs]):.0f}/basket")

    if '--monthly' in sys.argv or '--all' in sys.argv:
        monthly_detail(D)
    if '--sweep' in sys.argv or '--all' in sys.argv:
        sweep(D)
        june_autopsy(D)


if __name__ == '__main__':
    main()
