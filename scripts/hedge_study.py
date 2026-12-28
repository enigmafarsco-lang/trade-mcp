#!/usr/bin/env python3
"""Hedging study: can the counter-trend baskets be hedged, and should they?

Philosophy (published, not invented here)
-----------------------------------------
1. Minimum-variance hedging (Johnson 1960, Ederington 1979): the optimal hedge
   ratio is h* = rho * sigma_exposure / sigma_hedge and the share of variance it
   removes is exactly rho^2. For a cross-hedge, most of the residual risk is the
   *spread between the two instruments*, not the futures mechanics, so "the first
   decision is not the hedge ratio but the instrument" (cross-hedging/basis-risk
   literature). A 1:1 hedge when rho < 1 is an OVER-hedge: it adds uncompensated
   noise from the hedging instrument.
2. Liquidity-provision P&L decomposition (market-making literature): expected P&L
   = gross spread capture - adverse selection - inventory/hedging cost - fees.
   Hedging does not create edge; it converts directional variance into a paid
   cost (hedge spread + fees + basis risk). Constant delta-hedging is explicitly
   described as "too costly" by practitioners, who keep residual exposure.
3. Therefore the question is not "can we hedge" but "does removing directional
   variance raise risk-adjusted P&L, given that this strategy's edge IS the
   directional mean reversion we would be hedging away".

Data
----
Gold minute bars come from the section 25 lab. The only correlated instrument
with overlapping local data is silver (Dukascopy XAGUSD, median 1-minute
correlation with gold of 0.83 in this window), which limits the test to
2026-08-21 .. 2026-11-20. Any conclusion is therefore a three-month conclusion.

Run: .venv/bin/python scripts/hedge_study.py
"""

import glob
import sys
from collections import Counter

sys.path.insert(0, 'scripts')
import numpy as np  # noqa: E402
import winner_pattern_basket_lab as W  # noqa: E402

SILVER_DIR = '/home/user/xag_duka/data/xagusd'
WIN_FROM, WIN_TO = '2026-08-21', '2026-11-20'
LEG_OZ = 10.0  # 0.1 lot gold = 10 oz
CONFIG = dict(W.FINAL, max_entry_z=1.65, step=2.5, maxlegs=6, stop_steps=6)


def silver_minutes():
    """Minute mid/spread series for silver inside the window."""
    ts, ask, bid = [], [], []
    for path in sorted(glob.glob(f'{SILVER_DIR}/*.csv')):
        day = path.split('/')[-1][:10]
        if not (WIN_FROM <= day <= WIN_TO):
            continue
        arr = np.genfromtxt(path, delimiter=',', skip_header=1)
        if arr.ndim == 1:
            arr = arr[None, :]
        ts.append(arr[:, 0] / 1000.0)
        ask.append(arr[:, 1])
        bid.append(arr[:, 2])
    ts = np.concatenate(ts)
    ask = np.concatenate(ask)
    bid = np.concatenate(bid)
    order = np.argsort(ts, kind='stable')
    ts, ask, bid = ts[order], ask[order], bid[order]
    mid = (ask + bid) / 2.0
    m0 = int(ts[0] // 60)
    n = int(ts[-1] // 60) - m0 + 1
    px = np.full(n, np.nan)
    sp = np.full(n, np.nan)
    idx = (ts // 60 - m0).astype(np.int64)
    px[idx] = mid
    sp[idx] = (ask - bid) / mid
    return m0, px, sp


def rolling_hedge_ratio(gold, silver, win=120):
    """h* = cov(r_g, r_s) / var(r_s) on trailing ``win`` minutes (no lookahead)."""
    rg = np.full(len(gold), np.nan)
    rs = np.full(len(gold), np.nan)
    rg[1:] = np.diff(np.log(np.where(np.isfinite(gold), gold, np.nan)))
    rs[1:] = np.diff(np.log(np.where(np.isfinite(silver), silver, np.nan)))
    h = np.full(len(gold), np.nan)
    rho = np.full(len(gold), np.nan)
    for i in range(win + 2, len(gold)):
        a, b = rg[i - win:i], rs[i - win:i]
        m = np.isfinite(a) & np.isfinite(b)
        if m.sum() < 40:
            continue
        a, b = a[m], b[m]
        vb = b.var()
        if vb <= 0 or a.var() <= 0:
            continue
        cov = float(np.cov(a, b)[0, 1])
        h[i] = cov / vb
        rho[i] = cov / np.sqrt(a.var() * vb)
    return h, rho


def report(label, bs, base_net=None):
    pf, n, net, wr = W.stats(bs)
    mae = np.array([b['mae'] for b in bs])
    comb = np.array([b['min_combined'] for b in bs]) if bs and 'min_combined' in bs[0] else mae
    hedge_pnl = sum(b.get('hedge_pnl', 0.0) for b in bs)
    hedge_cost = sum(b.get('hedge_cost', 0.0) for b in bs)
    months = sorted(set(b['date'][:7] for b in bs))
    pfs = {m: round(W.cap(W.stats([b for b in bs if b['date'][:7] == m])[0]), 2) for m in months}
    print(f"{label:26s} PF={W.cap(pf):5.2f} n={n:3d} net=${net:+8.0f} WR={wr:3.0f}% "
          f"avgMAE=${mae.mean():+6.0f} worstMAE=${mae.min():+6.0f} "
          f"avgCombined=${comb.mean():+6.0f} worstCombined=${comb.min():+6.0f} "
          f"hedgeP&L=${hedge_pnl:+7.0f} hedgeCost=${hedge_cost:+6.0f} months={pfs}")
    return pf, net


def main():
    print("loading gold + silver ...")
    D = W.prepare(WIN_FROM, WIN_TO)
    m0s, spx, sspread = silver_minutes()
    gold = D['C']
    si = np.arange(len(gold)) + D['m0'] - m0s
    silver = np.full(len(gold), np.nan)
    ok = (si >= 0) & (si < len(spx))
    silver[ok] = spx[si[ok]]
    h, rho = rolling_hedge_ratio(gold, silver)
    spread_bps = float(np.nanmedian(sspread)) * 1e4
    print(f"aligned minutes {int(np.isfinite(gold).sum())}, gold {WIN_FROM}..{WIN_TO}")
    print(f"rho median {np.nanmedian(rho):.3f} (effectiveness rho^2={np.nanmedian(rho) ** 2:.3f}), "
          f"h* median {np.nanmedian(h):.3f}, silver spread {spread_bps:.1f} bps")
    print(f"hedge notional per gold leg with h*~{np.nanmedian(h):.2f}: "
          f"${np.nanmedian(h) * LEG_OZ * np.nanmedian(gold):,.0f} vs leg notional "
          f"${LEG_OZ * np.nanmedian(gold):,.0f}")

    base = W.simulate_pattern(D, **CONFIG)
    print("\n== no hedge / hedge variants (2026-08-21 .. 2026-11-20) ==")
    base_pf, base_net = report('no hedge (baseline)', base)

    print("\n-- same-instrument 'lock' proxy: cap the ladder (lock = exit) --")
    for legs in (4, 5):
        bs = W.simulate_pattern(D, **{**CONFIG, 'maxlegs': legs})
        report(f'lock/cap at {legs} legs', bs)

    print("\n-- cross-hedge with silver (h* from trailing 120 min, no lookahead) --")
    for lam in (0.25, 0.5, 1.0):
        for min_legs in (1, 3, 5):
            hedge = dict(px=silver, h=h, spread_bps=spread_bps, lam=lam,
                         min_legs=min_legs, leg_oz=LEG_OZ)
            bs = W.simulate_pattern(D, **CONFIG, hedge=hedge)
            report(f'hedge lam={lam} from leg {min_legs}', bs)

    print("\n-- cost sensitivity: how cheap would silver have to be? --")
    for bps in (0.0, 1.0, 2.0, 6.6):
        hedge = dict(px=silver, h=h, spread_bps=bps, lam=1.0, min_legs=1, leg_oz=LEG_OZ)
        bs = W.simulate_pattern(D, **CONFIG, hedge=hedge)
        report(f'full hedge, spread {bps:.1f} bps', bs)

    print("\n== verdict diagnostics ==")
    bs = W.simulate_pattern(D, **CONFIG)
    wins = [b for b in bs if b['pnl'] > 0]
    losses = [b for b in bs if b['pnl'] <= 0]
    print(f"  winners {len(wins)} avg ${np.mean([b['pnl'] for b in wins]):+.0f}, "
          f"losers {len(losses)} avg ${np.mean([b['pnl'] for b in losses]):+.0f}")
    hedged = W.simulate_pattern(D, **CONFIG,
                                hedge=dict(px=silver, h=h, spread_bps=spread_bps,
                                           lam=1.0, min_legs=1, leg_oz=LEG_OZ))
    hw = [b for b in hedged if b['pnl'] > 0]
    hl = [b for b in hedged if b['pnl'] <= 0]
    print(f"  fully hedged: winners {len(hw)} avg ${np.mean([b['pnl'] for b in hw]):+.0f}, "
          f"losers {len(hl)} avg ${np.mean([b['pnl'] for b in hl]):+.0f}")
    print(f"  gold-only pnl of the same baskets: ${sum(b['pnl_gold'] for b in hedged):+.0f} "
          f"vs hedged total ${sum(b['pnl'] for b in hedged):+.0f}")
    print(f"  total hedge cost paid ${sum(b['hedge_cost'] for b in hedged):+.0f}, "
          f"hedge P&L ${sum(b['hedge_pnl'] for b in hedged):+.0f}")
    deep = [b for b in bs if b['legs'] >= 5]
    print(f"  deep baskets (>=5 legs): {len(deep)} ({len(deep) / len(bs) * 100:.0f}%), "
          f"net ${sum(b['pnl'] for b in deep):+.0f}, avg MAE "
          f"${np.mean([b['mae'] for b in deep]):+.0f}, "
          f"exits {dict(Counter(b['reason'] for b in deep))}")


if __name__ == '__main__':
    main()
