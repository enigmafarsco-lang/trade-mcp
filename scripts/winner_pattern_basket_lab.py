#!/usr/bin/env python3
"""Winner-pattern basket lab: mine profitable trades, then step them.

Section 25 (``scripts/countertrend_basket_lab.py``) optimised the counter-trend
basket by *removing losses*: run, autopsy the losers, find the cause, fix, repeat.
This lab does the other half of the job: it looks only at the trades that made
money, finds which entry-time features repeat in winners across BOTH fit halves
(Jun-Aug and Sep-Nov), and turns those patterns into a rule that is traded as a
step-wise ladder, so one setup becomes several stepped entries instead of a
single all-in order.

Mining on the section-25 trades (win rate per fit half, and Dec 1-20):

  feature bucket                Jun-Aug           Sep-Nov           Dec
  depth <= $2 behind band       82% WR PF 1.79    82% WR PF 1.30    73% PF 1.17
  entry sigma0 <= $6            93% WR PF 2.98    86% WR PF 1.62    67% PF 9.99*
  reclaim z <= 1.8              79% WR PF 1.59    80% WR PF 1.28    81% PF 1.12
  day-return against >= 4 sig   86% WR PF 2.81    93% WR PF 4.22    83% PF 1.17
  22:00-23:59 UTC entries       94% WR PF 4.78    87% WR PF 1.33    75% PF 43.0*
  12:00-13:59 UTC entries       67% WR PF 0.47    67% WR PF 0.78    (already skipped)
  (* tiny n in December)

The exhaustive two-feature search over every bucket pair (fit n >= 25, WR >= 78%
in both fit halves, PF >= 1.4 in both) kept returning the same three ideas:
shallow stretch depth, low entry volatility, and a reclaimed close that is still
deep inside the band. Those three became the pattern gate.

Laddering methods tested on top of the gate (each is a real laddering idea):

  S0 fine 6-leg       $2.5 steps, 6 legs, stop 6 steps behind the extreme (FINAL)
  S1 fine 5-leg       $2.5 steps, 5 legs, same stop
  S2 profit pyramid   S0 plus a new leg every $50 of open profit (anti-martingale)
  S3 volatility step  step = 0.5 * entry sigma, clamped to $2..$10
  S4 ICDF offsets     legs at the 50/75/90th percentile of the mined stretch-depth
                      distribution beyond the band, stop 1.5x p90

Results (fit Jun-Nov / Dec 1-20 holdout, cost $3 per leg, commission included):

  section-25 base              PF 1.343 (WR 80%, +$5,790) / 1.373
  gate + S0  FINAL             PF 1.513 (WR 85%, +$10,513) / 1.437
      Jun-Aug 1.30, Sep-Nov 1.80, Dec 1.44 -> min-period PF 1.300
  gate + S1 5-leg              PF 1.423 (WR 84%, +$8,855) / 1.397, min 1.207
  gate + S4 ICDF offsets       PF 1.242 (WR 85%, +$5,009) / 2.650, min 1.084
      -> best December of the family, weakest fit; runner-up, not the pick
  gate + S2 profit pyramid     PF 1.163 (WR 84%, +$5,832) / 1.030, min 1.034
      -> adding on strength cuts the average loser count but also the edge;
         it cannot beat a fixed fine ladder here
  gate + S3 volatility step    reason rejected: min-period PF 0.790

Single-pattern ablations ($2.5 / 6-leg ladder, one pattern at a time):
  sigma0 <= $6 only     PF 1.837, WR 91%, min-period 1.664, but only 70 fit and
                        4 December baskets -> too thin to trade alone
  depth <= $2 only      PF 1.040, min 0.694  (needs the other patterns)
  reclaim z <= 1.8 only PF 1.497, WR 86%, min 0.928
  union of the three    PF 1.513, WR 85%, min 1.300 -> the stable combination

That is the answer to "make the high-win-rate patterns into baskets": the edge
lives in the union of the three shallow/reclaimed patterns, and it is realised
only when the single entry is spread over a six-step ladder behind the extreme
instead of one all-in order at the reclaim close.

Caveats: minute bars from mid prices, fills checked against the bar range, not
tick bid/ask execution. December is 33 baskets and no 1s data exists past Dec 20
here, so it is a third test, not a large holdout. The fine $2.5 ladder is more
cost-sensitive than section 25: at $6/leg all three periods stay above 1.0 but
only just (min 1.01), so it needs a cheap provider. PF ~1.5 here is not a
reproduction of the author's Arm A/B engine numbers.

Run: .venv/bin/python scripts/winner_pattern_basket_lab.py
"""

import sys
from collections import Counter

sys.path.insert(0, 'scripts')
import countertrend_basket_lab as lab  # noqa: E402
import numpy as np  # noqa: E402

LOT_DOLLAR = lab.LOT_DOLLAR
COST_PER_LEG = lab.COST_PER_LEG


def prepare(dfrom, dto):
    """Minute bars with session VWAP/sigma (from lab) plus the session open."""
    D = lab.prepare(dfrom, dto)
    n = len(D['C'])
    day_open = np.full(n, np.nan)
    cur = None
    running = np.nan
    for i in range(n):
        if not np.isfinite(D['C'][i]):
            continue
        day = lab.day_of(D, i)
        if day != cur:
            cur = day
            running = float(D['O'][i]) if np.isfinite(D['O'][i]) else float(D['C'][i])
        day_open[i] = running
    D = dict(D, day_open=day_open)
    return D


def pattern_gate(depth, direction, sigma_now, z_against, pattern_any,
                 max_sig0, max_depth_dollars, max_entry_z):
    """True when the entry matches a mined winner pattern.

    ``pattern_any`` ORs the three mined conditions (sigma0 <= $6, stretch depth
    <= $2 behind the band, reclaimed close within z of the band). With it off,
    every bound that is not None must hold (single-pattern ablation).
    """
    sig_ok = max_sig0 is not None and sigma_now <= max_sig0
    depth_ok = max_depth_dollars is not None and depth <= max_depth_dollars
    z_ok = max_entry_z is not None and z_against <= max_entry_z
    if pattern_any:
        return sig_ok or depth_ok or z_ok
    if max_sig0 is None and max_depth_dollars is None and max_entry_z is None:
        return True
    return ((max_sig0 is None or sig_ok) and (max_depth_dollars is None or depth_ok)
            and (max_entry_z is None or z_ok))


def simulate_pattern(D, step=2.5, delta=1.0, maxlegs=6, stop_steps=6, k_sigma=2.0,
                     time_stop=300, recover=True, recover_thr=-100.0,
                     night_skip=True, skip_hours=(0, 1, 2, 3, 4, 5, 12, 13),
                     step_mode='fixed', vol_step_c=0.5, leg_offsets=None,
                     stop_dollars=None, profit_add_thr=None,
                     pattern_any=True, max_sig0=6.0, max_depth_dollars=2.0,
                     max_entry_z=1.8, wait_exit=None, hedge=None, recovery=None):
    """Counter-trend basket with a winner-pattern entry gate and laddered legs.

    The gate accepts an entry when ANY of the three mined conditions holds
    (``pattern_any``) or, when it is off, only when every provided bound holds.
    Ladders: ``fixed`` (constant ``step``), ``vol`` (step scaled by entry sigma)
    or ``icdf`` (offsets taken from ``leg_offsets``, measured beyond the extreme).
    ``profit_add_thr`` adds a leg each time open profit advances by that amount.

    ``recovery`` (optional dict) is the same-symbol "reduce the loss" hedge the
    author described: while a basket is underwater and the move keeps going
    against it, open an opposite-side trade in the SAME instrument to offset the
    loss. Keys: ``mode`` ('time' = minutes since the last leg fill, 'loss' =
    floating loss in dollars), ``thr``, ``ratio`` (size vs the basket's legs at
    trigger) and ``tp`` (optional dollar gain at which the offset trade is closed
    on its own). The offset trade is always closed when the basket closes.

    ``hedge`` (optional dict) overlays a cross-hedge in a correlated instrument:
    keys are ``px`` (hedge price series aligned to the gold bars), ``h`` (rolling
    minimum-variance ratio), ``spread_bps``, ``lam`` (fraction of h* to use),
    ``min_legs`` (start hedging once the ladder reaches this many legs) and
    ``leg_oz`` (ounces per gold leg). The hedge is always opposite to the basket
    and is rebalanced on every leg fill, paying half the spread each time.
    """
    high, low, close = D['H'], D['L'], D['C']
    vwap, sigma = D['vwap'], D['sigma']
    baskets = []
    state = None
    stopped_side_today = {}
    cur_day = None
    stretch = {1: None, -1: None}
    streak = {1: 0, -1: 0}
    carried = []
    hret = np.zeros(len(close))
    if hedge is not None:
        px = hedge['px']
        prev = np.nan
        for k in range(len(close)):
            cur = px[k]
            if np.isfinite(cur) and np.isfinite(prev) and prev > 0:
                hret[k] = cur / prev - 1.0
            prev = cur if np.isfinite(cur) else prev
    for i in range(len(close)):
        if not np.isfinite(close[i]):
            continue
        day = lab.day_of(D, i)
        if carried:
            still = []
            for c in carried:
                gain = c['dir'] * (float(close[i]) - c['px']) * c['units']
                tp = recovery.get('tp')
                sl = recovery.get('sl')
                mm = recovery.get('max_min')
                done = ((tp is not None and gain >= tp) or (sl is not None and gain <= -sl)
                        or (mm is not None and (i - c['t0']) >= mm))
                if done:
                    baskets.append(dict(pnl=gain - COST_PER_LEG, legs=1, reason='offset',
                                        dir=c['dir'], hour=int(D['hours'][i]), date=c['date'],
                                        sig0=np.nan, entry_z=np.nan, depth_sig=np.nan,
                                        stretch_dur=0, day_ret_against_sig=np.nan,
                                        mae=0.0, mfe=0.0, dur=i - c['t0'], lots=c['lots'],
                                        t_last_leg=0, be_wait=None, pnl_gold=gain,
                                        hedge_pnl=0.0, hedge_cost=0.0, min_combined=0.0,
                                        rec_pnl=0.0, rec_cost=0.0, rec_used=True,
                                        entry0=c['px'], exit_px=float(close[i]),
                                        vwap0=np.nan, tp_at_exit=np.nan, carried=True,
                                        src=c['src']))
                else:
                    still.append(c)
            carried = still
        if day != cur_day:
            cur_day = day
            stopped_side_today = {}
            stretch = {1: None, -1: None}
            streak = {1: 0, -1: 0}
        if state is not None:
            d = state['dir']
            tp_level = state['vwap0'] + delta if d > 0 else state['vwap0'] - delta
            fpnl = sum(((close[i] - e) if d > 0 else (e - close[i])) * LOT_DOLLAR
                       for e in state['legs']) - COST_PER_LEG * len(state['legs'])
            state['min_fpnl'] = min(state['min_fpnl'], fpnl)
            state['max_fpnl'] = max(state['max_fpnl'], fpnl)
            if hedge is not None:
                state['hedge_pnl'] += -float(state['dir']) * state['hedge_notional'] * hret[i]
                state['min_combined'] = min(state['min_combined'],
                                            fpnl + state['hedge_pnl'] - state['hedge_cost'])
            if recovery is not None and state['rec_on'] and state['prev_close'] is not None:
                # the offset trade is opposite to the basket, so it gains when the
                # basket keeps losing
                state['rec_pnl'] += (-float(state['dir']) * (float(close[i]) - state['prev_close'])
                                     * state['rec_units'])
                if (recovery.get('tp') is not None
                        and state['rec_pnl'] >= recovery['tp']):
                    state['rec_cost'] += COST_PER_LEG
                    state['rec_on'] = False
            if recovery is not None and not state['rec_on']:
                trig = False
                mode = recovery['mode']
                if mode == 'afterstop':
                    trig = False
                elif mode == 'time':
                    trig = (fpnl < 0 and (i - state['last_leg_i']) >= recovery['thr'])
                elif mode == 'loss':
                    trig = fpnl <= -abs(recovery['thr'])
                elif mode == 'extreme':
                    # the trend keeps running past the stretch extreme: exactly the
                    # condition that will trigger the basket stop
                    ext = state['extreme']
                    trig = (fpnl < 0 and ext is not None and
                            ((state['dir'] < 0 and close[i] > ext)
                             or (state['dir'] > 0 and close[i] < ext)))
                else:  # 'trend': the session VWAP slope ran against the basket
                    k = recovery['thr']
                    trig = (fpnl < 0 and i >= 60 and np.isfinite(vwap[i]) and np.isfinite(vwap[i - 60])
                            and ((state['dir'] > 0 and vwap[i] - vwap[i - 60] <= -k)
                                 or (state['dir'] < 0 and vwap[i] - vwap[i - 60] >= k)))
                if trig and len(state['legs']) < recovery.get('min_legs', 1):
                    trig = False
                if trig:
                    state['rec_on'] = True
                    state['rec_units'] = recovery['ratio'] * len(state['legs']) * LOT_DOLLAR
                    state['rec_px'] = float(close[i])
                    state['rec_cost'] += COST_PER_LEG
            state['prev_close'] = float(close[i])
            exit_px = None
            reason = None
            if (wait_exit is not None and state['be_i'] is None
                    and i - state['last_leg_i'] >= wait_exit and fpnl < 0):
                exit_px = float(close[i])
                reason = 'waitfail'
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
                pnl_gold = pnl
                if recovery is not None and recovery.get('mode') == 'afterstop' and reason == 'stop':
                    carried.append(dict(units=recovery['ratio'] * len(state['legs']) * LOT_DOLLAR,
                                        dir=-d, px=float(exit_px), t0=i, date=day,
                                        lots=recovery['ratio'] * len(state['legs']) * 0.1,
                                        src=len(baskets)))
                    pnl -= COST_PER_LEG
                if recovery is not None:
                    pnl = pnl + state['rec_pnl'] - state['rec_cost']
                    if state['rec_on']:
                        pnl -= COST_PER_LEG
                        if recovery.get('carry'):
                            carried.append(dict(units=state['rec_units'], dir=-d,
                                                px=state['rec_px'], t0=i, date=day,
                                                lots=state['rec_units'] / 100.0,
                                                src=len(baskets)))
                hedge_cost = state['hedge_cost'] + (state['hedge_notional']
                                                    * hedge['spread_bps'] / 1e4 / 2.0
                                                    if hedge is not None else 0.0)
                if hedge is not None:
                    pnl = pnl_gold + state['hedge_pnl'] - hedge_cost
                baskets.append(dict(pnl=pnl, legs=len(state['legs']), reason=reason,
                                    dir=d, hour=state['hour'], date=state['date'],
                                    sig0=state['sig0'], entry_z=state['entry_z'],
                                    depth_sig=state['depth_sig'],
                                    stretch_dur=state['stretch_dur'],
                                    day_ret_against_sig=state['day_ret_against_sig'],
                                    mae=state['min_fpnl'], mfe=state['max_fpnl'],
                                    dur=i - state['start_i'], lots=0.1 * len(state['legs']),
                                    pnl_gold=pnl_gold, hedge_pnl=state['hedge_pnl'],
                                    rec_pnl=state['rec_pnl'], rec_cost=state['rec_cost'],
                                    rec_used=state['rec_units'] > 0,
                                    hedge_cost=hedge_cost, min_combined=state['min_combined'],
                                    entry0=state['legs'][0], exit_px=float(exit_px),
                                    vwap0=state['vwap0'], tp_at_exit=float(tp_level),
                                    t_last_leg=state['last_leg_i'] - state['start_i'],
                                    be_wait=(None if state['be_i'] is None
                                             else state['be_i'] - state['last_leg_i'])))
                if reason == 'stop':
                    stopped_side_today[d] = True
                state = None
                continue
            while len(state['legs']) < maxlegs:
                if step_mode == 'icdf':
                    k = len(state['legs']) - 1
                    if k >= len(leg_offsets):
                        break
                    level = (state['extreme'] + leg_offsets[k] if d < 0
                             else state['extreme'] - leg_offsets[k])
                    if (high[i] >= level) if d < 0 else (low[i] <= level):
                        state['legs'].append(float(level))
                    else:
                        break
                elif d < 0 and high[i] >= state['next_level']:
                    state['legs'].append(state['next_level'])
                    state['next_level'] += state['step_eff']
                elif d > 0 and low[i] <= state['next_level']:
                    state['legs'].append(state['next_level'])
                    state['next_level'] -= state['step_eff']
                else:
                    break
            if profit_add_thr is not None:
                while len(state['legs']) < maxlegs and fpnl >= state['next_profit']:
                    state['legs'].append(float(close[i]))
                    state['next_profit'] += profit_add_thr
            if len(state['legs']) > state['legs_seen']:
                state['legs_seen'] = len(state['legs'])
                state['last_leg_i'] = i
                state['be_i'] = None  # a fresh fill restarts the "wait for reversal" clock
            if hedge is not None and len(state['legs']) >= hedge['min_legs']:
                target = (hedge['lam'] * hedge['h'][i] * hedge['leg_oz']
                          * float(close[i]) * len(state['legs']))
                if not np.isfinite(target):
                    target = state['hedge_notional']
                delta = abs(target - state['hedge_notional'])
                if delta > 0:
                    state['hedge_cost'] += delta * hedge['spread_bps'] / 1e4 / 2.0
                state['hedge_notional'] = target
                state['hedge_on'] = True
            if state['be_i'] is None and i > state['last_leg_i']:
                now = sum(((close[i] - e) if d > 0 else (e - close[i])) * LOT_DOLLAR
                          for e in state['legs']) - COST_PER_LEG * len(state['legs'])
                if now >= 0:
                    state['be_i'] = i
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
        if hour in skip_hours:
            continue
        step_eff = step
        if step_mode == 'vol':
            step_eff = float(min(max(vol_step_c * sigma[i], 2.0), 10.0))
        stop_wide = stop_dollars if stop_dollars is not None else stop_steps * step_eff
        base = dict(start_i=i, min_fpnl=0.0, max_fpnl=0.0, hour=hour, date=day,
                    vwap0=float(vwap[i]), step_eff=step_eff, sig0=float(sigma[i]),
                    entry_z=float((close[i] - vwap[i]) / sigma[i]),
                    next_profit=(profit_add_thr if profit_add_thr else 10 ** 18),
                    day_ret_against_sig=float(-(1) * (close[i] - D['day_open'][i]) / sigma[i]),
                    legs_seen=1, last_leg_i=i, be_i=None,
                    hedge_notional=0.0, hedge_pnl=0.0, hedge_cost=0.0,
                    min_combined=0.0, hedge_on=False,
                    rec_on=False, rec_units=0.0, rec_px=0.0, rec_pnl=0.0,
                    rec_cost=0.0, prev_close=None)


        # fade entries must still sit on the fade side of the VWAP: a reclaim
        # close that gapped THROUGH the anchor is no longer a counter-trend fade
        # and would put the entry-VWAP target on the wrong side (instant loss).
        if (stretch[-1] is not None and streak[-1] >= 1 and close[i] < upper
                and close[i] > vwap[i] and not stopped_side_today.get(-1, False)):
            ext, s0 = stretch[-1]
            depth = ext - upper
            if pattern_gate(depth, -1, sigma[i], (close[i] - vwap[i]) / sigma[i],
                            pattern_any, max_sig0, max_depth_dollars, max_entry_z):
                state = dict(base, dir=-1, legs=[float(close[i])],
                             next_level=float(ext + step_eff),
                             stop_level=float(ext + stop_wide), extreme=float(ext),
                             depth_sig=float(depth / sigma[i]), stretch_dur=i - s0)
                stretch[-1] = None
        elif (stretch[1] is not None and streak[1] >= 1 and close[i] > lower
                and close[i] < vwap[i] and not stopped_side_today.get(1, False)):
            ext, s0 = stretch[1]
            depth = lower - ext
            if pattern_gate(depth, 1, sigma[i], (vwap[i] - close[i]) / sigma[i],
                            pattern_any, max_sig0, max_depth_dollars, max_entry_z):
                state = dict(base, dir=1, legs=[float(close[i])],
                             next_level=float(ext - step_eff),
                             stop_level=float(ext - stop_wide), extreme=float(ext),
                             depth_sig=float(depth / sigma[i]), stretch_dur=i - s0)
                stretch[1] = None
    return baskets


def stats(bs):
    if not bs:
        return 0.0, 0, 0.0, 0.0
    pnl = np.array([b['pnl'] for b in bs])
    pf = pnl[pnl > 0].sum() / -pnl[pnl < 0].sum() if (pnl < 0).any() else float('inf')
    return float(pf), len(pnl), float(pnl.sum()), float(np.mean(pnl > 0) * 100)


def cap(pf):
    return 9.99 if pf == float('inf') else float(pf)


def report(label, kw, dfit, ddec):
    bf = simulate_pattern(dfit, **kw)
    bd = simulate_pattern(ddec, **kw)
    ja = [b for b in bf if b['date'] < '2026-09-01']
    sn = [b for b in bf if b['date'] >= '2026-09-01']
    pja, nja, _, wja = stats(ja)
    psn, nsn, _, wsn = stats(sn)
    pbd, nbd, netbd, wbd = stats(bd)
    pfit, nfit, netfit, wrfit = stats(bf)
    min3 = min(cap(pja), cap(psn), cap(pbd))
    print(f"{label:24s} min3={min3:.3f} fit={pfit:.3f} WR={wrfit:.0f}% "
          f"(n={nfit}, ${netfit:+.0f}) | JunAug {pja:.2f}/{wja:.0f}% "
          f"SepNov {psn:.2f}/{wsn:.0f}% Dec {pbd:.2f}/{wbd:.0f}% (n={nbd}, ${netbd:+.0f})")
    return bf, bd


BUCKETS = {
    'depth_dollars': [(0, 2), (2, 4), (4, 7), (7, 12), (12, 10 ** 9)],
    'sig0': [(0, 6), (6, 9), (9, 12), (12, 16), (16, 10 ** 9)],
    'entry_against_z': [(0, 0.5), (0.5, 1.0), (1.0, 1.5), (1.5, 1.8), (1.8, 2.1)],
    'stretch_dur': [(0, 2), (2, 6), (6, 16), (16, 31), (31, 10 ** 9)],
    'day_ret_against_sig': [(0, 1), (1, 2), (2, 3), (3, 4), (4, 10 ** 9)],
}

FINAL = dict(pattern_any=True, max_sig0=6.0, max_depth_dollars=2.0, max_entry_z=1.8)


def mine(bf, bd):
    """Print win rate / PF per feature bucket for both fit halves and December."""
    for b in bf + bd:
        b['depth_dollars'] = b['depth_sig'] * b['sig0'] if np.isfinite(b['sig0']) else np.nan
        b['entry_against_z'] = -b['dir'] * b['entry_z']
    ja = [b for b in bf if b['date'] < '2026-09-01']
    sn = [b for b in bf if b['date'] >= '2026-09-01']
    for feat, edges in BUCKETS.items():
        for lo, hi in edges:
            cells = []
            for tag, bs in (('JunAug', ja), ('SepNov', sn), ('Dec', bd)):
                sub = [b for b in bs if np.isfinite(b[feat]) and lo <= b[feat] < hi]
                pf, n, _, wr = stats(sub)
                cells.append(f"{tag} WR={wr:.0f}% PF={cap(pf):.2f} n={n}")
            print(f"  {feat}[{lo},{hi})".ljust(36) + " | ".join(cells))


def main():
    print("loading ...")
    dfit = prepare('2026-06-01', '2026-11-30')
    ddec = prepare('2026-12-01', '2026-12-20')

    print("\nsection-25 reference (no pattern gate, $5 ladder / 3 legs):")
    bf_ref, bd_ref = report('sec25 base', dict(step=5.0, maxlegs=3, stop_steps=3,
                                               pattern_any=False, max_sig0=None,
                                               max_depth_dollars=None, max_entry_z=None),
                            dfit, ddec)
    print("\nmined patterns on those trades:")
    mine(bf_ref, bd_ref)

    print("\npattern gate x laddering method:")
    for label, over in [
        ('gate + S0 fine 6leg', dict(step=2.5, maxlegs=6, stop_steps=6)),
        ('gate + S1 fine 5leg', dict(step=2.5, maxlegs=5, stop_steps=6)),
        ('gate + S2 pyramid', dict(step=2.5, maxlegs=6, stop_steps=6, profit_add_thr=50.0)),
        ('gate + S3 vol step', dict(step_mode='vol', vol_step_c=0.5, maxlegs=4, stop_steps=3)),
        ('gate + S4 icdf', dict(step_mode='icdf', leg_offsets=[3.7, 8.7, 15.0], maxlegs=4,
                                stop_dollars=22.5)),
    ]:
        report(label, {**FINAL, **over}, dfit, ddec)

    print("\nsingle-pattern baskets (each pattern alone, $2.5 / 6-leg ladder):")
    for label, over in [
        ('sigma0<=6 only', dict(max_sig0=6.0, max_depth_dollars=None, max_entry_z=None)),
        ('depth<=$2 only', dict(max_sig0=None, max_depth_dollars=2.0, max_entry_z=None)),
        ('z<=1.8 only', dict(max_sig0=None, max_depth_dollars=None, max_entry_z=1.8)),
    ]:
        report(label, {**over, 'pattern_any': False, 'step': 2.5, 'maxlegs': 6,
                       'stop_steps': 6}, dfit, ddec)

    print("\nFINAL configuration, exits and leg mix:")
    bf, bd = report('FINAL', {**FINAL, 'step': 2.5, 'maxlegs': 6, 'stop_steps': 6}, dfit, ddec)
    print("  fit exits:", dict(Counter(b['reason'] for b in bf)),
          "| Dec exits:", dict(Counter(b['reason'] for b in bd)))
    print("  fit legs:", dict(sorted(Counter(b['legs'] for b in bf).items())),
          "| Dec legs:", dict(sorted(Counter(b['legs'] for b in bd).items())))
    months = sorted(set(b['date'][:7] for b in bf + bd))
    print("  monthly PF:", {m: round(cap(stats([b for b in bf + bd if b['date'][:7] == m])[0]), 2)
                            for m in months})

    print("\ncost sensitivity (final configuration):")
    global COST_PER_LEG
    for cost in (4.5, 6.0):
        COST_PER_LEG = cost
        report(f'cost ${cost}/leg', {**FINAL, 'step': 2.5, 'maxlegs': 6, 'stop_steps': 6},
               dfit, ddec)
    COST_PER_LEG = lab.COST_PER_LEG


if __name__ == '__main__':
    main()
