#!/usr/bin/env python3
"""AI overlay v2 — pre-declared (2026-12-07) BEFORE seeing this month's results.

Gate for any candidate trade opened at time t (M1 series, /tmp/alpari-3m/datasets/3month.csv
is row-identical to the owner's year CSV - verified 107,999/107,999 identical closes):
  1. DIRECTION: sign(close(t) - close(t-5h)) == sign of trade side (buy/sell); else skip.
  2. STRENGTH:  |delta_5h| >= median(|delta_5h|) computed over the 90 days BEFORE the
     test window (2026-08-06 .. 2026-11-04); else skip.
  3. HOUR:      UTC hour of entry must NOT be in the blocked-hours set, discovered ONLY
     from trades closed BEFORE the test window (2025-12-04 .. 2026-11-04):
     block hour h if n(h) >= 10 and net(h) < 0 and PF(h) < 1.0 (entry hour, pyramid_1r).
No other parameters. If no hour qualifies, the hour gate blocks nothing.
"""
import json, bisect, statistics, sys
from datetime import datetime, timezone

CSV = "/tmp/alpari-3m/datasets/3month.csv"
WIN_START = datetime(2026, 11, 4, 14, 18, tzinfo=timezone.utc).timestamp()
H5 = 5 * 3600

TS, CL = [], []
with open(CSV) as f:
    for line in f:
        if line.startswith("ts,"):
            continue
        p = line.split(",")
        TS.append(int(p[0])); CL.append(float(p[6]))

def drift(t):
    i = bisect.bisect_right(TS, t) - 1
    j = bisect.bisect_right(TS, t - H5) - 1
    if i < 0 or j < 0:
        return None
    return CL[i] - CL[j]

# 2) strength threshold from 90 days BEFORE the window
seg = [abs(CL[k] - CL[k - 300]) for k in range(len(CL)) if TS[k] >= int(WIN_START) - 90 * 86400 and TS[k] < WIN_START and k >= 300]
MED = statistics.median(seg)
print(f"strength: median |d5h| over prior 90d = {MED:.3f} USD")

# 3) blocked hours from pyramid_1r trades closed BEFORE the window
_all = json.load(open("/tmp/champions_full_backup.json"))["results"]
_pyr = next(r for r in _all if r["variant"] == "pyramid_1r")["trades"]
prior = [t for t in _pyr if float(t.get("closed_at", 0)) < WIN_START]
import collections
by_h = collections.defaultdict(list)
for t in prior:
    h = datetime.fromtimestamp(float(t["opened_at"]), tz=timezone.utc).hour
    by_h[h].append(float(t["net_after_cost_usd"]))
blocked = set()
for h, pnls in by_h.items():
    if len(pnls) >= 10:
        gp = sum(p for p in pnls if p > 0); gl = -sum(p for p in pnls if p <= 0)
        pf = gp / gl if gl else (99.0 if gp else 0.0)
        if sum(pnls) < 0 and pf < 1.0:
            blocked.add(h)
print("blocked hours (from prior data only):", sorted(blocked) or "none")

def apply_gate(t, open_key, side_key, net_key):
    d = drift(float(t[open_key]))
    s = str(t[side_key]).lower()
    if d is None:
        return False, ()
    reasons = []
    direction_ok = (d > 0 and s.startswith("buy")) or (d < 0 and s.startswith("sell"))
    strength_ok = abs(d) >= MED
    hour_ok = datetime.fromtimestamp(float(t[open_key]), tz=timezone.utc).hour not in blocked
    if not direction_ok: reasons.append("direction")
    if not strength_ok: reasons.append("strength")
    if not hour_ok: reasons.append("hour")
    return (direction_ok and strength_ok and hour_ok), tuple(reasons)

def report(trades, open_key, side_key, net_key):
    kept, reasons_count = [], collections.Counter()
    for t in trades:
        ok, reasons = apply_gate(t, open_key, side_key, net_key)
        if ok:
            kept.append(float(t[net_key]))
        else:
            reasons_count.update(reasons)
    return kept, reasons_count

mode = sys.argv[1]
if mode == "champions":
    cache = json.load(open(sys.argv[2]))
    for r in cache["results"]:
        tr = r["trades"]
        kept, rc = report(tr, "opened_at", "side", "net_after_cost_usd")
        print(f"{r['variant']},{len(tr)},{sum(float(t['net_after_cost_usd']) for t in tr):.2f},{len(kept)},{sum(kept):.2f},{dict(rc)}")
elif mode == "tradejsonl":
    tr = [json.loads(l) for l in open(sys.argv[2]) if l.strip()]
    kept, rc = report(tr, "entry_ts", "side", "pnl")
    print(f"{sys.argv[2]},{len(tr)},{sum(float(t['pnl']) for t in tr):.2f},{len(kept)},{sum(kept):.2f},{dict(rc)}")
