"""Compare two M1 wave-rider JSON reports from the SAME input snapshot, per trade.

    python3 scripts/m1_wave_compare.py aligned.json control.json

Entry counts differ between the rule and the control, so totals are not comparable;
net per trade and wave reach percentages are.
"""

from __future__ import annotations

import json
import sys


def load(path):
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    sym = {r["symbol"]: r for r in d["by_symbol"]}
    w = d["wave"]
    n = w["entries"]
    wave = {k: {"reach1": v["reach_usd"]["1"] / n * 100, "reach2": v["reach_usd"]["2"] / n * 100,
                "reach3": v["reach_usd"]["3"] / n * 100, "stop": v["stop"] / n * 100,
                "turn": v["turn"] / n * 100} for k, v in w["by_candles"].items()}
    return d, sym, n, wave

aligned_path, control_path = sys.argv[1], sys.argv[2]
ad, asym, an, awave = load(aligned_path)
cd, csym, cn, cwave = load(control_path)
print(f"entries: aligned {an:,}   control {cn:,}   (per-trade figures below are the fair comparison)")
print(f"{'symbol':20s} {'a_trades':>9s} {'a_net/tr':>9s} {'c_trades':>9s} {'c_net/tr':>9s}")
for s in sorted(set(asym) | set(csym)):
    a, c = asym.get(s), csym.get(s)
    fa = f"{a['trades']:9d} {a['net'] / a['trades']:9.2f}" if a and a["trades"] else f"{'-':>9s} {'-':>9s}"
    fc = f"{c['trades']:9d} {c['net'] / c['trades']:9.2f}" if c and c["trades"] else f"{'-':>9s} {'-':>9s}"
    print(f"{s:20s} {fa} {fc}")
print("\nwave quality, % of entries (candles = M1 candles after entry)")
print(f"{'candles':>7s} {'':>3s} {'reach+$1':>9s} {'reach+$2':>9s} {'reach+$3':>9s} {'stop':>7s} {'turn':>7s}")
for k in sorted(awave, key=int):
    for tag, wv in (("A", awave), ("C", cwave)):
        r = wv[k]
        print(f"{k:>7s} {tag:>3s} {r['reach1']:8.1f}% {r['reach2']:8.1f}% {r['reach3']:8.1f}% {r['stop']:6.1f}% {r['turn']:6.1f}%")
