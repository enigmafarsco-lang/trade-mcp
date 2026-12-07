#!/usr/bin/env python3
"""Build the full transparency tables for the month (script + AI(v3))."""
import json, sys, math
from datetime import datetime, timezone

def stats(trades, net_key):
    if not trades:
        return dict(n=0, wins=0, losses=0, wr=0.0, gw=0.0, gl=0.0, net=0.0, pf=None,
                    avg_w=0.0, avg_l=0.0, dd=0.0, comm=0.0)
    pnls = [float(t[net_key]) for t in trades]
    wins = [p for p in pnls if p > 0]; losses = [p for p in pnls if p <= 0]
    gw = sum(wins); gl = -sum(losses); net = sum(pnls)
    eq = peak = 0.0; dd = 0.0
    for p in pnls:
        eq += p; peak = max(peak, eq); dd = max(dd, peak - eq)
    comm = sum(float(t.get('commission_usd', 0.0)) for t in trades)
    return dict(n=len(pnls), wins=len(wins), losses=len(losses), wr=100.0*len(wins)/len(pnls),
                gw=gw, gl=gl, net=net, pf=(gw/gl if gl > 0 else (99.0 if gw > 0 else None)),
                avg_w=(gw/len(wins) if wins else 0.0), avg_l=(-gl/len(losses) if losses else 0.0),
                dd=dd, comm=comm)

def row(name, s, note=""):
    pf = f"{s['pf']:.2f}" if s['pf'] is not None else "∞"
    print(f"| {name} | {s['n']} | {s['wins']} | {s['losses']} | {s['wr']:.0f}% | {s['gw']:+.2f} | {-s['gl']:+.2f} | {s['net']:+.2f} | {pf} | {s['avg_w']:+.2f} | {s['avg_l']:+.2f} | {s['dd']:.2f} | {s['comm']:.2f} | {note} |")

cache = json.load(open('/home/user/trade-mcp/.arena-artifacts/month_all_cache.json'))
ai_v3 = {}
try:
    for r in json.load(open('/home/user/trade-mcp/.arena-artifacts/month_all_ai_v3.json'))['results']:
        ai_v3[r['variant']] = r['trades']
except FileNotFoundError:
    print("WARN: ai_v3 json not found", file=sys.stderr)

cols = "الگوریتم | n | برد | باخت | WR | جمعِ برد | جمعِ باخت | خالص (برد−باخت) | PF | میانگین برد | میانگین باخت | DD$ | کمیسیون | با AI(v3)"
print("| " + cols + " |")
print("|" + "---|" * 14)

rows_out = []
for r in cache['results']:
    v = r['variant']; tr = r.get('trades', [])
    s = stats(tr, 'net_after_cost_usd')
    v3_tr = ai_v3.get(v)
    v3_s = stats(v3_tr, 'net_after_cost_usd') if v3_tr is not None else None
    if v3_s is not None:
        note = f"n={v3_s['n']} خالص {v3_s['net']:+.2f} PF {v3_s['pf'] if v3_s['pf'] is None else format(v3_s['pf'],'.2f')}"
    else:
        note = "بدون تغییر (بدون هرم/بِچه)"
    rows_out.append((v, s, note))

# ai_trader rows from journals
for name in ['ai_v1_m30', 'ai_v3c_m30']:
    tr = [json.loads(l) for l in open(f'/home/user/trade-mcp/.arena-artifacts/{name}/trades.jsonl') if l.strip()]
    for t in tr:
        t['net_after_cost_usd'] = float(t['pnl'])  # already net of costs? pnl from report
        t.setdefault('commission_usd', 0.0)
    s = stats(tr, 'net_after_cost_usd')
    rows_out.append((name, s, "AI ی کرسی‌شده در خود موتور؛ v3 اعمال نمی‌شود"))

rows_out.sort(key=lambda x: x[1]['net'], reverse=True)
for v, s, note in rows_out:
    row(v, s, note)

print()
print("=== تجزیهٔ مادر/بچه (فقط واریانت‌های kids) ===")
for r in cache['results']:
    v = r['variant']
    if not v.startswith('kids'):
        continue
    tr = r['trades']
    mothers = [t for t in tr if '#KID' not in str(t.get('engine', ''))]
    kids = [t for t in tr if '#KID' in str(t.get('engine', ''))]
    ms = stats(mothers, 'net_after_cost_usd'); ks = stats(kids, 'net_after_cost_usd')
    print(f"{v}: مادر n={ms['n']} خالص {ms['net']:+.2f} | بِچه n={ks['n']} خالص {ks['net']:+.2f} "
          f"(برد {ks['wins']}/{ks['n']}, جمع برد {ks['gw']:+.2f}, جمع باخت {-ks['gl']:+.2f})")
    by_idx = {}
    for t in kids:
        by_idx.setdefault(int(t.get('lab_kid_index', 0)), []).append(t)
    for k in sorted(by_idx):
        ks2 = stats(by_idx[k], 'net_after_cost_usd')
        pf = f"{ks2['pf']:.2f}" if ks2['pf'] is not None else "∞"
        print(f"    kid {k}: n={ks2['n']} برد {ks2['wins']} باخت {ks2['losses']} جمع برد {ks2['gw']:+.2f} جمع باخت {-ks2['gl']:+.2f} خالص {ks2['net']:+.2f} PF {pf}")
