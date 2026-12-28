#!/usr/bin/env python3
"""Recovery-hedge lab: cover a losing basket with opposite trades in the SAME symbol.

This is the mechanic the author described, not a cross-instrument hedge:

  "while a basket is underwater and the trend has turned against it, open trades
   in the opposite direction so the loss gets smaller instead of waiting for a
   reversal that is not coming."

Three trigger families are tested, all on gold, all requiring the basket to be
underwater first:

  extreme  the move keeps running beyond the stretch extreme (the same condition
           that eventually fires the basket stop)
  trend    the session VWAP has moved against the basket by $k over the last hour
  time     the basket has been underwater for N minutes since its last leg fill
  loss     floating loss on the basket is worse than $X

Sizing is ``ratio`` times the basket's exposure at trigger time (0.5x, 1.0x).
Two exits for the offset trade:
  basket-life only  it closes when the basket closes (it can only offset the
                    last part of the move, because the stop ends the basket)
  carried           it survives the basket and runs to its own target/stop/time,
                    which is the only way it can pay back a stopped basket

Reporting: baskets and offset trades are also grouped so one basket plus the
offset trades it spawned counts as ONE decision (group PF / group win rate), so
the comparison with the unhedged baseline is apples to apples.

Run: .venv/bin/python scripts/recovery_hedge_lab.py
"""

import sys

sys.path.insert(0, 'scripts')
import numpy as np  # noqa: E402
import winner_pattern_basket_lab as W  # noqa: E402

MONTHS = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12']
CONFIG = dict(W.FINAL, max_entry_z=1.65, step=2.5, maxlegs=6, stop_steps=6)

VARIANTS = [
    ('baseline (no offset)', None),
    ('extreme 1.0x, basket-life', dict(mode='extreme', thr=0.0, ratio=1.0)),
    ('extreme 1.0x, carried tp/sl 200', dict(mode='extreme', thr=0.0, ratio=1.0, tp=200.0,
                                             sl=200.0, max_min=240, carry=True)),
    ('extreme 0.5x, carried tp/sl 200', dict(mode='extreme', thr=0.0, ratio=0.5, tp=200.0,
                                             sl=200.0, max_min=240, carry=True)),
    ('trend $2 1.0x, basket-life', dict(mode='trend', thr=2.0, ratio=1.0)),
    ('trend $2 1.0x, carried tp/sl 200', dict(mode='trend', thr=2.0, ratio=1.0, tp=200.0,
                                              sl=200.0, max_min=240, carry=True)),
    ('trend $3 1.0x, carried tp/sl 200', dict(mode='trend', thr=3.0, ratio=1.0, tp=200.0,
                                              sl=200.0, max_min=240, carry=True)),
    ('time 30m 1.0x, carried tp/sl 200', dict(mode='time', thr=30, ratio=1.0, tp=200.0,
                                              sl=200.0, max_min=240, carry=True)),
    ('time 60m 1.0x, basket-life', dict(mode='time', thr=60, ratio=1.0)),
    ('loss $300 1.0x, carried tp/sl 200', dict(mode='loss', thr=300.0, ratio=1.0, tp=200.0,
                                               sl=200.0, max_min=240, carry=True)),
    ('deep(>=5 legs) extreme 0.5x carried', dict(mode='extreme', thr=0.0, ratio=0.5, min_legs=5,
                                                 tp=200.0, sl=200.0, max_min=240, carry=True)),
    ('deep(>=5 legs) extreme 1.0x carried', dict(mode='extreme', thr=0.0, ratio=1.0, min_legs=5,
                                                 tp=200.0, sl=200.0, max_min=240, carry=True)),
    ('after stop 0.5x, carried tp/sl 200', dict(mode='afterstop', ratio=0.5, tp=200.0,
                                                sl=200.0, max_min=240, carry=True)),
    ('after stop 1.0x, carried tp/sl 200', dict(mode='afterstop', ratio=1.0, tp=200.0,
                                                sl=200.0, max_min=240, carry=True)),
]


def grouped(bs):
    """Group each basket with the offset trades it spawned."""
    baskets = [b for b in bs if not b.get('carried')]
    offsets = [b for b in bs if b.get('carried')]
    extra = {}
    for o in offsets:
        extra[o['src']] = extra.get(o['src'], 0.0) + o['pnl']
    combined = [b['pnl'] + extra.get(i, 0.0) for i, b in enumerate(baskets)]
    pnl = np.array(combined) if combined else np.array([0.0])
    gross_w = pnl[pnl > 0].sum()
    gross_l = -pnl[pnl < 0].sum()
    pf = W.cap(gross_w / gross_l) if gross_l else 9.99
    return dict(n=len(baskets), offsets=len(offsets), pf=pf, net=float(pnl.sum()),
                wr=float((pnl > 0).mean() * 100), worst=float(pnl.min()),
                pf_raw=W.cap(W.stats(bs)[0]))


def monthly(bs, key='net'):
    baskets = [b for b in bs if not b.get('carried')]
    extra = {}
    for o in bs:
        if o.get('carried'):
            extra[o['src']] = extra.get(o['src'], 0.0) + o['pnl']
    out = {}
    for m in MONTHS:
        vals = [b['pnl'] + extra.get(i, 0.0)
                for i, b in enumerate(baskets) if b['date'][:7] == m]
        arr = np.array(vals) if vals else np.array([0.0])
        gross_w = arr[arr > 0].sum()
        gross_l = -arr[arr < 0].sum()
        out[m] = (W.cap(gross_w / gross_l) if gross_l else 9.99, float(arr.sum()))
    return out


def main():
    print("loading full window 2026-06-01 .. 2026-12-20 ...")
    D = W.prepare('2026-06-01', '2026-12-20')
    print(f"{'variant':36s} {'groupPF':>8s} {'net':>9s} {'groupWR':>8s} {'worst':>8s} "
          f"{'offsets':>8s} {'rawPF':>6s}")
    best = None
    for label, rec in VARIANTS:
        bs = W.simulate_pattern(D, **CONFIG) if rec is None else \
            W.simulate_pattern(D, **CONFIG, recovery=rec)
        g = grouped(bs)
        print(f"{label:36s} {g['pf']:8.2f} {g['net']:+9.0f} {g['wr']:7.0f}% "
              f"{g['worst']:+8.0f} {g['offsets']:8d} {g['pf_raw']:6.2f}")
        if best is None or g['net'] > best[1]['net']:
            best = (label, g, bs)

    print(f"\nbest by net: {best[0]}")
    m = monthly(best[2])
    print("  monthly (PF, net):", {k: (round(v[0], 2), round(v[1])) for k, v in m.items()})
    base = W.simulate_pattern(D, **CONFIG)
    mb = monthly(base)
    print("  baseline monthly :", {k: (round(v[0], 2), round(v[1])) for k, v in mb.items()})

    print("\n== why: what happens to the baskets that get an offset trade ==")
    for label, rec in VARIANTS[1:]:
        if rec is None:
            continue
        bs = W.simulate_pattern(D, **CONFIG, recovery=rec)
        baskets = [b for b in bs if not b.get('carried')]
        offsets = [b for b in bs if b.get('carried')]
        by_src = {}
        for o in offsets:
            by_src.setdefault(o['src'], []).append(o['pnl'])
        hit = [i for i in range(len(baskets)) if i in by_src]
        if not hit:
            print(f"  {label:42s} no offset trades")
            continue
        base_pnl = sum(baskets[i]['pnl_gold'] for i in hit)
        off_pnl = sum(sum(v) for v in by_src.values())
        win_base = sum(1 for i in hit if baskets[i]['pnl_gold'] > 0)
        net_after = sum(baskets[i]['pnl'] for i in hit)
        print(f"  {label}: {len(hit)} baskets offset | gold-only on them ${base_pnl:+.0f} "
              f"({win_base} were winners) | offset P&L ${off_pnl:+.0f} | "
              f"baskets+offsets ${net_after + off_pnl:+.0f}")


if __name__ == '__main__':
    main()
