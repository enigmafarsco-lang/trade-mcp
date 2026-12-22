"""Test: does a losing single close at the first tick where price rebounds R points off its trough?

For each losing no-TP single (UTC times, broker offset removed):
  trough = worst exit-side price during the hold (buy: min bid; sell: max ask)
  first  = first tick after the trough where the exit-side price has moved R points back
           toward entry (buy: bid >= trough+R; sell: ask <= trough-R)
  match  = |broker close price - price at first| <= 0.6 and the close is not later than first+2 ticks
Prints match rate per R. A real rule should show a clear peak; a random one stays flat.
"""
import bisect, calendar, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from load_trades import load_positions  # noqa: E402
from loser_exit_paths import load  # noqa: E402

ticks_dir = sys.argv[1] if len(sys.argv) > 1 else "/tmp/ticks_csv"
ts, bid, ask = load(ticks_dir)
pos = [p for p in load_positions(HERE / "ReportHistory-amir.csv") if p.tp == 0 and p.profit < 0]
cases = []
for p in pos:
    o = calendar.timegm(p.open_time.timetuple()) - 7200
    c = calendar.timegm(p.close_time.timetuple()) - 7200
    i0 = bisect.bisect_left(ts, o); i1 = bisect.bisect_right(ts, c)
    if i1 - i0 < 3:
        continue
    cases.append((p, i0, i1))
print("losers with tick path:", len(cases))

def run(R):
    hit = 0
    for p, i0, i1 in cases:
        buy = p.side == "buy"
        px = bid if buy else ask
        seg = px[i0:i1]
        k = (min(range(len(seg)), key=lambda j: seg[j]) if buy else max(range(len(seg)), key=lambda j: seg[j]))
        trough = seg[k]
        target = trough + R if buy else trough - R
        first = None
        for j in range(k, len(seg)):
            if (seg[j] >= target) if buy else (seg[j] <= target):
                first = j
                break
        if first is None:
            continue
        if abs(seg[first] - p.close_price) <= 0.6 and (len(seg) - 1 - first) <= 2 + 0 * 0:
            hit += 1
    return hit

best = []
for R in range(1, 41):
    h = run(R)
    best.append((h, R))
    print(f"R={R:2d}  matches={h:3d} / {len(cases)}  ({100*h/len(cases):.1f}%)")
print("best:", max(best))
