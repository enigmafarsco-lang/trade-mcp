"""Path analysis of losing no-TP positions against Dukascopy ticks.

For each loser: did price reach the +target (5 pts) during the holding period
(i.e. was a TP missed)? what were MFE/MAE? where does the close sit within the range?
Uses bid for buy exits and ask for sell exits (same as the broker fills).
"""
import bisect, calendar, statistics, sys
from collections import Counter
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from load_trades import load_positions  # noqa: E402

def load(ticks_dir):
    ts, bid, ask = [], [], []
    for m in ["2026-09", "2026-10", "2026-11", "2026-12"]:
        with open(Path(ticks_dir) / f"{m}.csv") as f:
            next(f)
            for line in f:
                a, b, c = line.split(",")
                ts.append(float(a)); bid.append(float(b)); ask.append(float(c))
    return ts, bid, ask

def main(ticks_dir="/tmp/ticks_csv"):
    ts, bid, ask = load(ticks_dir)
    pos = load_positions(HERE / "ReportHistory-amir.csv")
    singles = [p for p in pos if p.tp == 0]
    rows = []
    for p in singles:
        o = calendar.timegm(p.open_time.timetuple()) - 7200   # broker UTC+2 -> UTC
        c = calendar.timegm(p.close_time.timetuple()) - 7200
        i0 = bisect.bisect_left(ts, o); i1 = bisect.bisect_right(ts, c)
        if i1 <= i0 or i1 - i0 < 2:
            continue
        sgn = 1 if p.side == "buy" else -1
        # favourable/adverse excursion measured on the exit side of the quote
        px = bid if p.side == "buy" else ask
        ent = p.open_price
        move = [sgn * (x - ent) for x in px[i0:i1]]
        mfe, mae = max(move), min(move)
        exit_move = sgn * (p.close_price - ent)
        rows.append(dict(side=p.side, pnl=p.profit, exit=exit_move, mfe=mfe, mae=mae,
                         hold=(c - o) / 60, ticks=i1 - i0, won=p.profit >= 0))
    L = [r for r in rows if not r["won"]]
    W = [r for r in rows if r["won"]]
    print(f"singles analysed: losers {len(L)}  winners {len(W)}")
    print(f"LOSERS  exit pts median {statistics.median(r['exit'] for r in L):.2f}  MFE median {statistics.median(r['mfe'] for r in L):.2f}  MAE median {statistics.median(r['mae'] for r in L):.2f}")
    print(f"        reached +5 before closing: {sum(r['mfe']>=5 for r in L)} / {len(L)}")
    print(f"        reached +2 before closing: {sum(r['mfe']>=2 for r in L)} / {len(L)}")
    print(f"        MFE distribution (1-pt bins, 0..10): {sorted(Counter(int(max(0,min(r['mfe'],10))) for r in L).items())}")
    print(f"        exit minus MAE (pts) median: {statistics.median(r['exit']-r['mae'] for r in L):.2f}")
    print(f"        exit == MAE (closed at worst tick) within 0.5 pt: {sum(abs(r['exit']-r['mae'])<=0.5 for r in L)} / {len(L)}")
    print(f"WINNERS exit pts median {statistics.median(r['exit'] for r in W):.2f}  MAE median {statistics.median(r['mae'] for r in W):.2f}")
    print(f"        winners that went below -5 first (MAE<=-5): {sum(r['mae']<=-5 for r in W)} / {len(W)}")
    # relation loser pnl vs hold
    print("LOSERS hold min median %.1f ; WINNERS %.1f" % (statistics.median(r['hold'] for r in L), statistics.median(r['hold'] for r in W)))
    return rows

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ticks_csv")
