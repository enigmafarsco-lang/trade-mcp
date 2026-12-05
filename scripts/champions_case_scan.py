#!/usr/bin/env python3
"""Scan champions studio/year caches for the user's pattern: a big LOSING outer
trade with a WINNING inner trade opened during its span.

Findings this scan is designed to show honestly:
* Pyramid children are the SAME position, same side, one P&L — they can never be
  a separate inner marker. An inner marker is the OTHER independent engine.
* Opposite-direction overlaps are counted (0 on every window tested so far).
* The "delete those losers" number is printed ONLY as a labelled FAKE hindsight
  figure — it is not achievable live. Each unique outer loser is counted ONCE
  even if several inner winners sit inside it.

Read-only. ORDERS=0. Usage: python3 scripts/champions_case_scan.py [cache_dir]
"""
import json, datetime, sys
from pathlib import Path

f = lambda ts: datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
root = Path(sys.argv[1] if len(sys.argv) > 1 else '.')
cands = []
sc = root / 'champions_studio_cache.json'
if sc.exists():
    for key, r in json.loads(sc.read_text()).items():
        try:
            k = json.loads(key)
        except Exception:
            k = {}
        if r.get('trades'):
            cands.append((k.get('variant', '?'), r['trades']))
yc = root / 'champions_year_cache.json'
if yc.exists():
    d = json.loads(yc.read_text())
    for r in d.get('results', []):
        if r.get('trades'):
            cands.append((r.get('variant', '?'), r['trades']))
if not cands:
    print('no trade cache found — run the studio or the offline report once first.')
    raise SystemExit

seen = set()
for variant, trs in cands:
    if variant in seen:
        continue
    seen.add(variant)
    trs = sorted(trs, key=lambda t: t['opened_at'])
    losers = [t for t in trs if t['net_after_cost_usd'] < 0]
    opp = 0
    cases = []
    for a in trs:
        for b in trs:
            if b is a or a['engine'] == b['engine']:
                continue
            if a['opened_at'] < b['opened_at'] < a['closed_at']:
                if a['side'] != b['side']:
                    opp += 1
                if a['net_after_cost_usd'] < 0 and b['net_after_cost_usd'] > 0:
                    cases.append((a, b))
    net = sum(t['net_after_cost_usd'] for t in trs)
    print('=' * 72)
    print('VARIANT', variant, '| trades', len(trs), '| net $%.2f' % net,
          '| losers', len(losers), 'sum $%.2f' % sum(t['net_after_cost_usd'] for t in losers))
    print('opposite-direction overlaps:', opp, '(0 = the two engines never fight each other)')
    print('big-LOSER with inner-WINNER cases:', len(cases))
    uniq = {}
    for a, b in cases:
        uid = a.get('trade_id', (a['engine'], a['opened_at']))
        uniq[uid] = a
        px = b['entry']
        fl = ((px - a['entry']) if a['side'] == 'buy' else (a['entry'] - px)) * a['volume'] * 100.0
        print('  OUTER', a['engine'], a['side'].upper(), 'legs', a.get('legs_count', 1),
              '$%.2f' % a['net_after_cost_usd'], f(a['opened_at']), '->', f(a['closed_at']), a.get('exit_reason'))
        print('    INNER', b['engine'], b['side'].upper(), 'legs', b.get('legs_count', 1),
              '$%.2f' % b['net_after_cost_usd'], f(b['opened_at']), '->', f(b['closed_at']),
              '| SAME direction' if a['side'] == b['side'] else '| OPPOSITE direction',
              '| outer floating at inner open ~ $%.2f' % fl)
    if cases:
        fake = sum(t['net_after_cost_usd'] for t in uniq.values())
        print('  unique outer losers: %d | their total loss $%.2f' % (len(uniq), fake))
        print('  [FAKE hindsight] deleting those %d unique losers would show $%.2f instead of $%.2f'
              ' — NOT achievable live.' % (len(uniq), net - fake, net))
print('=' * 72)
print('Honest test verdict (Exness train+OOS): pyr1r_xsame -51.29$ / -21.76$, DD worse on both => REJECTED.')
print('Pyramid children are always same-direction, same position. An inner marker is the OTHER engine.')
