"""Where does a tape's clock run backwards, and where would the simulator cut it? Read-only.

For each row, compares its timestamp with the PREVIOUS row, the same way the simulator
does: a row that is more than 1.5 s behind the previous row, or in an earlier minute than
it, ends the current segment ("cut"). Open trades are then censored and the candle chain
restarts. Also reports the plain backwards steps against the highest timestamp so far.

    python3 scripts/fx_backwards_check.py "$HOME/m1-snapshot/s1_ticks_USDJPY_i_20261201.jsonl"

By default only the untagged LEGACY prefix is read, which is what the LEGACY_CHART domain
uses. --all also reads the tagged (VERIFIED) rows.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone

TOLERANCE = 1.5  # seconds; the same as the simulator and the LEGACY as-of series
# After a cut the simulator clears its candle history (warm_m1 = 15 closed M1 candles by
# default), so no entry is possible for about this long. Approximate: it ignores the M5 sign.
WARMUP_AFTER_CUT_S = 16 * 60


def _stamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def main(argv: list[str]) -> int:
    read_all = "--all" in argv
    argv = [a for a in argv if a != "--all"]
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        fh = open(argv[1], encoding="utf-8")  # noqa: SIM115 - closed in the finally below
    except OSError as exc:
        print(f"cannot read {argv[1]}: {exc}", file=sys.stderr)
        return 2
    rows = bad = 0
    highest: float | None = None  # highest timestamp so far
    last: float | None = None  # previous row, as the simulator compares
    steps: list[tuple[float, float]] = []
    cut_stamps: list[tuple[float, float]] = []
    cut_times: list[float] = []
    first_ts: float | None = None
    cut_hours: Counter[str] = Counter()
    try:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                bad += 1
                continue
            if not read_all and ("ts_basis" in row or "received_ts_utc" in row):
                break  # the LEGACY prefix ends at the first tagged row
            try:
                ts = float(row["ts"])
            except (KeyError, TypeError, ValueError):
                bad += 1
                continue
            rows += 1
            if highest is not None and ts < highest - TOLERANCE:
                steps.append((highest, ts))
            if first_ts is None:
                first_ts = ts
            if last is not None and (ts < last - TOLERANCE or int(ts // 60) < int(last // 60)):
                cut_stamps.append((last, ts))
                cut_times.append(ts)
                cut_hours[_stamp(ts)[11:13] + ":00"] += 1
            last = ts
            if highest is None or ts > highest:
                highest = ts
    finally:
        fh.close()
    print(f"rows {rows:,}  unreadable {bad:,}  segment cuts {len(cut_stamps):,}  "
          f"backwards steps vs highest so far {len(steps):,}")
    for before, after in cut_stamps[:6]:
        print(f"  cut: from {_stamp(before)} to {_stamp(after)}  ({before - after:,.1f}s behind)")
    print("cuts by UTC hour of the row that caused them:", dict(sorted(cut_hours.items())))
    if cut_times and highest is not None and first_ts is not None:
        blocked = _blocked_seconds(cut_times)
        span = highest - first_ts
        print(f"warm-up after cuts blocks about {blocked / 60:,.0f} min of a {span / 3600:,.1f} h span "
              f"({100 * blocked / span:.0f}%, approximate)")
    return 0


def _blocked_seconds(cut_times: list[float]) -> float:
    """Total length of the union of [cut, cut + warm-up) intervals."""
    total = 0.0
    end = -1.0
    for start in sorted(cut_times):
        stop = start + WARMUP_AFTER_CUT_S
        if start >= end:
            total += WARMUP_AFTER_CUT_S
        else:
            total += stop - end
        end = max(end, stop)
    return total


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
