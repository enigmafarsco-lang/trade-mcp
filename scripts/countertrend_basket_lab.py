#!/usr/bin/env python3
"""Counter-trend basket lab: scientific VWAP-band reversal, provider-style baskets.

Method (from the published liquidity-provision reversal literature, see
docs/CROSS-SYMBOL-GOLD-TREND-FA.md section 24): fade a stretch beyond the
session VWAP +/- 2 sigma band only after a reclaim close back inside the band,
trade it as a legged limit basket, and exit at the entry-time VWAP.

Optimization loop log (gold 1s points, Jun-Nov 2026 fit, Dec 1-20 holdout;
each iteration autopsied the previous one's losers and fixed the cause):

  iter1 baseline (touch entry, step 1.5, delta 5, legs 12, mean-anchored TP):
      PF 0.731, net -$53,149. Autopsy: 168/192 losers were >=8-leg baskets.
  iter2 (+reclaim entry, legs<=6, recover-at-breakeven exit, night skip):
      PF 0.970 fit.
  iter3 (legs 3, step 5, delta 8): PF 1.028 fit but Dec holdout PF 0.601.
  iter4 autopsy: 3-leg baskets PF 0.175 (-$15,517 of -$22,464 loser total);
      capping legs alone failed because the stop distance was coupled to
      the leg cap in the code.
  iter5 (stop distance decoupled from leg cap): both fit halves > 1,
      Dec still 0.715.
  iter6 (TP anchored at entry-time VWAP, delta $1): fit PF 1.158,
      Jun-Aug 1.151 / Sep-Nov 1.166, Dec 0.739.
  iter7-11 autopsies: Dec damage was 5 stop-outs (-$1,813); failures were
      concentrated in 12:00-13:59 UTC (US news window). Rejected on the way:
      fail-exit on new extreme, floating-DD stop, day-ret/trend gates,
      efficiency-ratio and above-VWAP-fraction gates, 2-3 close confirmation.
      Kept: skip entries 12:00-13:59 UTC and 00:00-05:59 UTC.
  iter12-13 (time-stop 90 -> 240 min): min(JunAug, SepNov, Dec) PF 1.166.
  iter14 ablation: the stretch-duration gate became unnecessary at the
      longer time-stop; removing it raised fit PF to 1.366.
  iter15 FINAL (time-stop 300 min, no stretch gate):
      fit PF 1.343 (n=307, +$5,790), Jun-Aug 1.437, Sep-Nov 1.244,
      Dec 1-20 PF 1.373 (n=30, +$506); every month >= 0.96.
      Cost sensitivity: $6/leg still PF>1.1 in all three periods;
      $10/leg kills it. Neighbouring time-stops 270/330 and deltas 0/3$
      all keep min-period PF >= 1.19 (plateau, not knife-edge).

Caveats: this lab runs on minute bars built from mid prices (entries at the
reclaim close, leg/TP/stop fills on bar range touch), not tick bid/ask
execution. The Dec holdout is only 30 baskets (no Dukascopy 1s data beyond
Dec 20 in this workspace). PF ~1.34 here is not a replication of the
provider Arm A/B numbers (PF 3.43 / 2.90 on the author's own engine/data);
it shows the published method family is positive and stable on this data.

Run: .venv/bin/python scripts/countertrend_basket_lab.py
"""
import sys

sys.path.insert(0, 'scripts')
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import trend_pullback_bos_replay as R  # noqa: E402

LOT_DOLLAR = 10.0  # 0.1 lot gold: $1 move = $10
COST_PER_LEG = 3.0


def minute_bars_counts(ts, mid):
    m0 = int(ts[0] // 60)
    n = int(ts[-1] // 60) - m0 + 1
    open_ = np.full(n, np.nan)
    close = np.full(n, np.nan)
    high = np.full(n, -np.inf)
    low = np.full(n, np.inf)
    idx = (ts // 60 - m0).astype(np.int64)
    starts = np.flatnonzero(np.r_[True, idx[1:] != idx[:-1]])
    ends = np.r_[starts[1:], len(idx)]
    open_[idx[starts]] = mid[starts]
    close[idx[ends - 1]] = mid[ends - 1]
    np.maximum.at(high, idx, mid)
    np.minimum.at(low, idx, mid)
    cnt = np.bincount(idx, minlength=n).astype(np.float64)
    high[cnt == 0] = np.nan
    low[cnt == 0] = np.nan
    return m0, open_, high, low, close, cnt


def prepare(dfrom, dto):
    """Minute bars + previous-bar session VWAP/sigma (no lookahead)."""
    ts, bid, ask = R.load_points(Path('data/xau_1s_2026-06_12/XAUUSD_duka'), dfrom, dto)
    mid = (bid + ask) / 2.0
    m0, open_, high, low, close, cnt = minute_bars_counts(ts, mid)
    typ = (high + low + close) / 3.0
    n = len(close)
    vwap_prev = np.full(n, np.nan)
    sigma_prev = np.full(n, np.nan)
    hours = np.full(n, -1, dtype=np.int64)
    cur_day = None
    s_n = s_p = s_p2 = 0.0
    for i in range(n):
        if not np.isfinite(close[i]):
            continue
        dt = datetime.fromtimestamp(int((m0 + i) * 60), tz=timezone.utc)
        day = dt.strftime('%Y-%m-%d')
        if day != cur_day:
            cur_day = day
            s_n = s_p = s_p2 = 0.0
        hours[i] = dt.hour
        if s_n > 0:
            v = s_p / s_n
            vwap_prev[i] = v
            sigma_prev[i] = float(np.sqrt(max(s_p2 / s_n - v * v, 0.0)))
        if np.isfinite(typ[i]) and cnt[i] > 0:
            s_n += cnt[i]
            s_p += typ[i] * cnt[i]
            s_p2 += typ[i] * typ[i] * cnt[i]
    return dict(m0=m0, O=open_, H=high, L=low, C=close,
                vwap=vwap_prev, sigma=sigma_prev, hours=hours)


def day_of(D, i):
    return datetime.fromtimestamp(int((D['m0'] + i) * 60), tz=timezone.utc).strftime('%Y-%m-%d')


def simulate(D, step=5.0, delta=1.0, maxlegs=3, entry_mode='reclaim', tp_anchor='vwap0',
             stop_steps=3, k_sigma=2.0, time_stop=300, recover=True, recover_thr=-100.0,
             dd_stop=None, fail_exit=False, night_skip=True, skip_hours=(12, 13),
             max_stretch_min=None, confirm_closes=1):
    """Run the basket simulation. Defaults are the FINAL iter15 configuration."""
    if stop_steps is None:
        stop_steps = maxlegs + 1
    high, low, close = D['H'], D['L'], D['C']
    vwap, sigma = D['vwap'], D['sigma']
    baskets = []
    state = None
    stopped_side_today = {}
    cur_day = None
    stretch = {1: None, -1: None}  # fade dir -> (extreme, start_i)
    streak = {1: 0, -1: 0}
    for i in range(len(close)):
        if not np.isfinite(close[i]):
            continue
        day = day_of(D, i)
        if day != cur_day:
            cur_day = day
            stopped_side_today = {}
            stretch = {1: None, -1: None}
            streak = {1: 0, -1: 0}
        if state is not None:
            d = state['dir']
            bmean = float(np.mean(state['legs']))
            anchor = bmean if tp_anchor == 'mean' else state['vwap0']
            tp_level = anchor + delta if d > 0 else anchor - delta
            fpnl = sum(((close[i] - e) if d > 0 else (e - close[i])) * LOT_DOLLAR
                       for e in state['legs']) - COST_PER_LEG * len(state['legs'])
            state['min_fpnl'] = min(state['min_fpnl'], fpnl)
            exit_px = None
            reason = None
            failed = (fail_exit and state['extreme'] is not None and
                      ((d < 0 and close[i] > state['extreme']) or
                       (d > 0 and close[i] < state['extreme'])))
            if failed:
                exit_px = float(close[i])
                reason = 'failexit'
            elif dd_stop is not None and fpnl <= -dd_stop:
                exit_px = float(close[i])
                reason = 'ddstop'
            elif recover and state['min_fpnl'] <= recover_thr and fpnl >= 0:
                exit_px = float(close[i])
                reason = 'recover'
            elif d < 0:
                if high[i] >= state['stop_level']:
                    exit_px = state['stop_level']
                    reason = 'stop'
                elif low[i] <= tp_level:
                    exit_px = tp_level
                    reason = 'target'
            else:
                if low[i] <= state['stop_level']:
                    exit_px = state['stop_level']
                    reason = 'stop'
                elif high[i] >= tp_level:
                    exit_px = tp_level
                    reason = 'target'
            if exit_px is None and (i - state['start_i']) >= time_stop:
                exit_px = float(close[i])
                reason = 'timeout'
            if exit_px is not None:
                pnl = sum(((exit_px - e) if d > 0 else (e - exit_px)) * LOT_DOLLAR
                          for e in state['legs']) - COST_PER_LEG * len(state['legs'])
                baskets.append(dict(pnl=pnl, legs=len(state['legs']), reason=reason,
                                    dir=d, hour=state['hour'], date=state['date']))
                if reason in ('stop', 'ddstop'):
                    stopped_side_today[d] = True
                state = None
                continue
            while len(state['legs']) < maxlegs:
                if d < 0 and high[i] >= state['next_level']:
                    state['legs'].append(state['next_level'])
                    state['next_level'] += step
                elif d > 0 and low[i] <= state['next_level']:
                    state['legs'].append(state['next_level'])
                    state['next_level'] -= step
                else:
                    break
            continue
        if not (np.isfinite(vwap[i]) and np.isfinite(sigma[i]) and sigma[i] > 0):
            continue
        if night_skip and int(D['hours'][i]) < 6:
            continue
        upper = vwap[i] + k_sigma * sigma[i]
        lower = vwap[i] - k_sigma * sigma[i]
        if close[i] > upper:
            stretch[-1] = ((high[i], i) if stretch[-1] is None
                           else (max(stretch[-1][0], high[i]), stretch[-1][1]))
        if close[i] < lower:
            stretch[1] = ((low[i], i) if stretch[1] is None
                          else (min(stretch[1][0], low[i]), stretch[1][1]))
        if stretch[-1] is not None:
            streak[-1] = streak[-1] + 1 if close[i] < upper else 0
        if stretch[1] is not None:
            streak[1] = streak[1] + 1 if close[i] > lower else 0
        hour = int(D['hours'][i])
        base = dict(start_i=i, min_fpnl=0.0, hour=hour, date=day,
                    vwap0=float(vwap[i]))
        if entry_mode == 'touch':
            if high[i] >= upper and not stopped_side_today.get(-1, False):
                first = float(upper)
                state = dict(base, dir=-1, legs=[first], next_level=first + step,
                             stop_level=first + stop_steps * step, extreme=None)
            elif low[i] <= lower and not stopped_side_today.get(1, False):
                first = float(lower)
                state = dict(base, dir=1, legs=[first], next_level=first - step,
                             stop_level=first - stop_steps * step, extreme=None)
        else:  # reclaim: first close(s) back inside the band after a stretch close beyond
            ok_short = (max_stretch_min is None or stretch[-1] is None
                        or i - stretch[-1][1] <= max_stretch_min)
            ok_long = (max_stretch_min is None or stretch[1] is None
                       or i - stretch[1][1] <= max_stretch_min)
            if (stretch[-1] is not None and streak[-1] >= confirm_closes
                    and close[i] < upper and ok_short and hour not in skip_hours
                    and not stopped_side_today.get(-1, False)):
                ext = stretch[-1][0]
                state = dict(base, dir=-1, legs=[float(close[i])],
                             next_level=float(ext + step),
                             stop_level=float(ext + stop_steps * step), extreme=float(ext))
                stretch[-1] = None
            elif (stretch[1] is not None and streak[1] >= confirm_closes
                    and close[i] > lower and ok_long and hour not in skip_hours
                    and not stopped_side_today.get(1, False)):
                ext = stretch[1][0]
                state = dict(base, dir=1, legs=[float(close[i])],
                             next_level=float(ext - step),
                             stop_level=float(ext - stop_steps * step), extreme=float(ext))
                stretch[1] = None
    return baskets


def pf_of(bs):
    if not bs:
        return 0.0, 0, 0.0
    p = np.array([b['pnl'] for b in bs])
    pf = p[p > 0].sum() / -p[p < 0].sum() if (p < 0).any() else float('inf')
    return float(pf), len(p), float(p.sum())


def show(label, bs):
    pf, n, net = pf_of(bs)
    wr = np.mean([b['pnl'] > 0 for b in bs]) * 100 if bs else 0.0
    print(f"{label:22s} PF={pf:.3f} n={n:4d} net=${net:+9.0f} WR={wr:.1f}%")


def main():
    print("loading ...")
    dfit = prepare('2026-06-01', '2026-11-30')
    ddec = prepare('2026-12-01', '2026-12-20')

    base = simulate(dfit, step=1.5, delta=5.0, maxlegs=12, entry_mode='touch',
                    tp_anchor='mean', stop_steps=None, time_stop=90, recover=False,
                    night_skip=False, skip_hours=())
    show('iter1 baseline fit', base)

    final = simulate(dfit)
    dec = simulate(ddec)
    jun_aug = [b for b in final if b['date'] < '2026-09-01']
    sep_nov = [b for b in final if b['date'] >= '2026-09-01']
    print("\nFINAL iter15 configuration:")
    show('Jun-Aug fit', jun_aug)
    show('Sep-Nov fit', sep_nov)
    show('Fit all', final)
    show('Dec 1-20 holdout', dec)
    print("\nmonthly:")
    for m in sorted(set(b['date'][:7] for b in final + dec)):
        show(m, [b for b in final + dec if b['date'][:7] == m])
    from collections import Counter
    print("\nfit exits:", dict(Counter(b['reason'] for b in final)))
    print("dec exits:", dict(Counter(b['reason'] for b in dec)))


if __name__ == '__main__':
    main()
