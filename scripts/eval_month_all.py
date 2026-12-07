#!/usr/bin/env python3
"""Evaluate ML + AI(v2) gates on the ALL-methods month cache.

- v2 gate (pre-declared 2026-12-07): direction match AND |d5h| >= median|d5h| over prior 90d
  AND UTC hour of entry != 15 (blocked hour discovered from prior-window pyramid_1r only).
- ML gate (pre-declared 2026-12-07): LR model scripts/ml_dir_gate.py, predictions in
  .arena-artifacts/ml_month_preds.json; keep iff buy & p>=0.5, sell & p<0.5.
"""
import csv, json, math, bisect, statistics, sys
from datetime import datetime, timezone

YEAR = "/tmp/arena-coding-uploads/xauusd_m1_year.csv"
WIN_START = datetime(2026, 11, 4, 14, 18, tzinfo=timezone.utc).timestamp()
H5 = int(5 * 3600)
BLOCKED = {15}  # from prior-window pyramid_1r trades only (pre-declared)

TS, CL = [], []
with open(YEAR) as f:
    for row in csv.DictReader(f):
        TS.append(int(datetime.strptime(row['time_utc'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc).timestamp()))
        CL.append(float(row['close']))

def drift(t):
    i = bisect.bisect_right(TS, t) - 1
    j = bisect.bisect_right(TS, t - H5) - 1
    if i < 0 or j < 0:
        return None
    return CL[i] - CL[j]

seg = [abs(CL[k] - CL[k - 300]) for k in range(300, len(CL)) if TS[k] >= WIN_START - 90 * 86400 and TS[k] < WIN_START]
MED = statistics.median(seg) if seg else 0.0
print(f"v2 strength threshold (prior 90d median |d5h|) = {MED:.3f}", file=sys.stderr)

preds = json.load(open(".arena-artifacts/ml_month_preds.json"))
PT = [p[0] for p in preds]; PP = [p[1] for p in preds]
def p_up(t):
    i = bisect.bisect_right(PT, t) - 1
    return PP[i] if i >= 0 else None

def gate_v2(t, open_key, side_key):
    d = drift(float(t[open_key]))
    if d is None:
        return True
    s = str(t[side_key]).lower()
    sgn = 1 if s == "buy" else -1
    return math.copysign(1, d) == sgn if abs(d) >= MED and datetime.fromtimestamp(float(t[open_key]), tz=timezone.utc).hour not in BLOCKED else False

def gate_ml(t, open_key, side_key):
    p = p_up(float(t[open_key]))
    s = str(t[side_key]).lower()
    if p is None:
        return False
    return p >= 0.5 if s == "buy" else p < 0.5

cache = json.load(open(".arena-artifacts/month_all_cache.json"))
print("variant,n,net_script,n_ml,net_ml,n_v2,net_v2")
for r in cache['results']:
    tr = r.get('trades', [])
    if r.get('error'):
        print(f"{r['variant']},ERROR,{r['error']}")
        continue
    ns = sum(float(t['net_after_cost_usd']) for t in tr)
    ml = [float(t['net_after_cost_usd']) for t in tr if gate_ml(t, 'opened_at', 'side')]
    v2 = [float(t['net_after_cost_usd']) for t in tr if gate_v2(t, 'opened_at', 'side')]
    print(f"{r['variant']},{len(tr)},{ns:+.2f},{len(ml)},{sum(ml):+.2f},{len(v2)},{sum(v2):+.2f}")
for name in ['ai_v1_m30', 'ai_v3c_m30']:
    tr = [json.loads(l) for l in open(f'.arena-artifacts/{name}/trades.jsonl') if l.strip()]
    ns = sum(float(t['pnl']) for t in tr)
    ml = [float(t['pnl']) for t in tr if gate_ml(t, 'entry_ts', 'side')]
    v2 = [float(t['pnl']) for t in tr if gate_v2(t, 'entry_ts', 'side')]
    print(f"{name},{len(tr)},{ns:+.2f},{len(ml)},{sum(ml):+.2f},{len(v2)},{sum(v2):+.2f}")
