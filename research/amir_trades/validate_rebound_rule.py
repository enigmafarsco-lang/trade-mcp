"""Validate the rebound-from-trough exit on losing singles.

Rule (buy; sell mirrored): track the lowest exit-side price (trough) since entry; close at the
first bucket where price >= trough + R.  Match = rule time within W seconds of the real close.

Null: cyclic shift of close times across losers (each loser is tested against another loser's
real close time), so chance agreement is measured on the same price paths.
"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from exit_rule_search import build_cases  # noqa: E402


def rule_time(cs, R):
    move, t = cs["move"], cs["t"]
    worst = None
    for j in range(len(move)):
        if move[j] < 0:
            worst = move[j] if worst is None else min(worst, move[j])
        if worst is not None and worst < 0 and move[j] - worst >= R:
            return t[j]
    return None


def main(ticks_dir="/tmp/ticks_csv"):
    cases = build_cases(ticks_dir)
    n = len(cases)
    closes = [c["c"] for c in cases]
    print(f"losers {n}")
    print(f"{'R':>3} {'match±120s':>11} {'match±30s':>10} {'null±120s':>10} {'null±30s':>9}  sepoct  novdec")
    for R in range(12, 23):
        times = [rule_time(cs, R) for cs in cases]
        m120 = m30 = n120 = n30 = 0
        so = nd = 0
        for i, tj in enumerate(times):
            if tj is None:
                continue
            real = closes[i]
            hit120 = abs(tj - real) <= 120
            hit30 = abs(tj - real) <= 30
            m120 += hit120; m30 += hit30
            if cases[i]["month"] in (9, 10):
                so += hit120
            else:
                nd += hit120
            # cyclic-shift null: compare with the close of the next loser in the list
            other = closes[(i + 1) % n]
            n120 += abs(tj - other) <= 120
            n30 += abs(tj - other) <= 30
        print(f"{R:3d} {m120:11d} {m30:10d} {n120:10d} {n30:9d}  {so:5d}  {nd:5d}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ticks_csv")
