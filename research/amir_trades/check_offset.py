"""Verify broker->UTC alignment: median |tick mid - broker entry price| per month (should be ~0.1-0.3)."""
import bisect, statistics, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from load_trades import broker_to_utc_epoch, load_positions  # noqa: E402
from loser_exit_paths import load  # noqa: E402


def main(ticks_dir="/tmp/ticks_csv"):
    ts, bid, ask = load(ticks_dir)
    mid = [(b + a) / 2 for b, a in zip(bid, ask)]
    pos = load_positions(HERE / "ReportHistory-amir.csv")
    for month in (9, 10, 11, 12):
        errs = []
        for p in [q for q in pos if q.open_time.month == month][::5]:
            t = broker_to_utc_epoch(p.open_time)
            i = bisect.bisect_left(ts, t)
            cand = [j for j in (i - 1, i) if 0 <= j < len(ts)]
            j = min(cand, key=lambda k: abs(ts[k] - t))
            if abs(ts[j] - t) <= 120:
                errs.append(abs(mid[j] - p.open_price))
        print(f"2026-{month:02d}: n={len(errs)} median |tick mid - entry| = {statistics.median(errs):.3f}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/ticks_csv")
