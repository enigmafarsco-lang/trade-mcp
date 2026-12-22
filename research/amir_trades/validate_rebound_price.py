"""Price-level test of the rebound exit: does the REAL close price equal trough + R (within 0.5 pt)?

Compared with a null where the real close price of another loser is used (cyclic shift).
"""
import sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from exit_rule_search import build_cases  # noqa: E402


def trough_at(cs, t_idx):
    move = cs["move"][: t_idx + 1]
    return min(move) if move else None


def main(ticks_dir="/tmp/ticks_csv"):
    cases = build_cases(ticks_dir)
    n = len(cases)
    print("R   real: close within 0.5pt of trough+R   |  null (other loser's close move)")
    for R in range(12, 23):
        real = null = 0
        for i, cs in enumerate(cases):
            move = cs["move"]
            # the real close move (exit-side) = last bucket of the path
            exit_move = move[-1]
            # trough before the real close
            tr = min(move)
            if tr >= 0:
                continue
            ok = abs(exit_move - (tr + R)) <= 0.5
            real += ok
            other = cases[(i + 1) % n]["move"][-1]
            null += abs(other - (tr + R)) <= 0.5
        print(f"{R:2d}  real {real:3d}   null {null:3d}   lift {real-null:+d}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ticks_csv")
