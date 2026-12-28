#!/usr/bin/env python3
"""Time-failure autopsy: baskets that never reversed and died in the red.

Question being answered (user): how many baskets were already underwater when
the first and the last leg were placed, burned more than the expected waiting
time without a reversal (15 minutes, one hour), and then closed at a loss?

Definitions used here (all measured in minutes after the LAST leg fill, so the
clock restarts every time the ladder adds):
  t_last_leg  minutes from the first entry to the final leg fill
  be_wait     minutes from the final leg fill to the first moment the basket is
              back at breakeven (>= 0 after all leg costs); None = never
  waitfail    a basket that never reached breakeven and was closed in the red

It also tests the user's implied rule as an actual exit: "if the basket has not
reversed within W minutes of its last fill and is still negative, close it".
W = 15 / 30 / 60 / 90 minutes are scored on all seven months (Jun 1 - Dec 20),
so the fix is judged on the whole window, not on the halves.

Run: .venv/bin/python scripts/time_failure_autopsy.py
"""

import sys
from collections import Counter

sys.path.insert(0, 'scripts')
import numpy as np  # noqa: E402
import winner_pattern_basket_lab as W  # noqa: E402

MONTHS = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12']
FINAL = dict(W.FINAL, max_entry_z=1.65, step=2.5, maxlegs=6, stop_steps=6)


def counts(bs):
    """Split baskets by whether they ever came back to breakeven after the last fill."""
    losers = [b for b in bs if b['pnl'] <= 0]
    never = [b for b in losers if b['be_wait'] is None]
    over15 = [b for b in never if b['dur'] - b['t_last_leg'] >= 15]
    over60 = [b for b in never if b['dur'] - b['t_last_leg'] >= 60]
    return losers, never, over15, over60


def show_group(label, bs):
    if not bs:
        print(f"  {label:44s} n=0")
        return
    pnl = np.array([b['pnl'] for b in bs])
    print(f"  {label:44s} n={len(bs):3d} ({len(bs) / 361 * 100:4.0f}% of all) "
          f"net=${pnl.sum():+8.0f} ({pnl.sum() / 11769 * 100:+5.0f}% of total) "
          f"avg=${pnl.mean():+7.0f} worst=${pnl.min():+7.0f} "
          f"avg legs={np.mean([b['legs'] for b in bs]):.1f} "
          f"avg MAE=${np.mean([b['mae'] for b in bs]):+.0f}")


def exit_mix(bs):
    return dict(Counter(b['reason'] for b in bs))


def detail_tables(bs):
    losers, never, over15, over60 = counts(bs)
    print("\n== A. how many baskets never came back to breakeven after the last fill ==")
    print(f"  total baskets {len(bs)}, losers {len(losers)} "
          f"({len(losers) / len(bs) * 100:.0f}%), winners {len(bs) - len(losers)}")
    show_group('losing baskets (pnl < 0)', losers)
    show_group('  of which never back to breakeven', never)
    show_group('    never back AND waited >= 15 min', over15)
    show_group('    never back AND waited >= 60 min', over60)
    print(f"  exit mix of the never-reversed group: {exit_mix(never)}")
    print(f"  exit mix of all losers:            {exit_mix(losers)}")

    print("\n== B. waiting time after the last fill for LOSING baskets ==")
    waits = [b['dur'] - b['t_last_leg'] for b in losers]
    tll = [b['t_last_leg'] for b in losers]
    for tag, vals in (('minutes stuck after last fill', waits),
                      ('minutes first->last leg', tll)):
        v = np.array(vals, dtype=float)
        print(f"  {tag:32s} median {np.median(v):5.0f}  p25 {np.quantile(v, .25):5.0f}  "
              f"p75 {np.quantile(v, .75):5.0f}  p90 {np.quantile(v, .9):5.0f}  max {v.max():5.0f}")

    print("\n== C. losing baskets per month, split by 'never reversed' ==")
    print(f"  {'month':8s} {'losers':>6s} {'never':>6s} {'>=15m':>6s} {'>=60m':>6s} "
          f"{'loss all':>10s} {'loss never':>11s}")
    for m in MONTHS:
        sub = [b for b in bs if b['date'][:7] == m]
        lo, nv, o15, o60 = counts(sub)
        print(f"  {m:8s} {len(lo):6d} {len(nv):6d} {len(o15):6d} {len(o60):6d} "
              f"{sum(b['pnl'] for b in lo):+10.0f} {sum(b['pnl'] for b in nv):+11.0f}")

    print("\n== D. the 8 worst 'never reversed' baskets ==")
    for b in sorted(never, key=lambda b: b['pnl'])[:8]:
        print(f"  {b['date']} {b['hour']:02d}h dir={b['dir']:+d} legs={b['legs']} "
              f"first->last {b['t_last_leg']:3.0f}m stuck {b['dur'] - b['t_last_leg']:3.0f}m "
              f"MAE=${b['mae']:+.0f} {b['reason']:8s} pnl=${b['pnl']:+.0f} "
              f"sig0=${b['sig0']:.1f} depth=${b['depth_sig'] * b['sig0']:.1f}")


def test_rule(D):
    """Score 'close if not reversed within W minutes of the last fill' on 7 months."""
    print("\n== E. rule test on the whole window: exit at -1 tick if no reversal "
          "within W minutes of the last fill ==")
    print(f"  {'variant':12s} " + " ".join(f"{m[5:]:>5s}" for m in MONTHS)
          + f" {'TOT':>5s} {'net':>8s} {'m>=1':>5s} {'DD':>8s}")
    for w in (None, 15, 30, 60, 90):
        bs = W.simulate_pattern(D, **FINAL, wait_exit=w)
        row, pos = [], 0
        for m in MONTHS:
            sub = [b for b in bs if b['date'][:7] == m]
            pf = W.cap(W.stats(sub)[0])
            pos += pf >= 1.0
            row.append(f"{pf:5.2f}")
        pf, n, net, wr = W.stats(bs)
        eq = np.cumsum([b['pnl'] for b in bs])
        dd = float((eq - np.maximum.accumulate(eq)).min())
        label = 'baseline' if w is None else f'wait {w}m'
        print(f"  {label:12s} " + " ".join(row) + f" {W.cap(pf):5.2f} {net:+8.0f} "
              f"{pos:4d}/7 {dd:+8.0f}")
        if w is not None:
            print(f"  {'':12s} exits: {exit_mix(bs)} WR={wr:.0f}% n={n}")


def main():
    print("loading full window 2026-06-01 .. 2026-12-20 ...")
    D = W.prepare('2026-06-01', '2026-12-20')
    bs = sorted(W.simulate_pattern(D, **FINAL), key=lambda b: (b['date'], b['hour']))
    print(f"baskets: {len(bs)}, PF {W.stats(bs)[0]:.2f}, net ${W.stats(bs)[2]:+.0f}")
    detail_tables(bs)
    test_rule(D)


if __name__ == '__main__':
    main()
