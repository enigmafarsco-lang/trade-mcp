"""Where does a LEGACY FX tape's clock run backwards? Read-only diagnostic.

Reads only the untagged prefix of a tape (the rows the LEGACY_CHART domain uses), and
prints the first backwards steps plus how many fall in each UTC hour.

    python3 scripts/fx_backwards_check.py "$HOME/trade-mcp-live/logs/s1_ticks_USDJPY_i_20261201.jsonl"

--all also reads the tagged (VERIFIED) rows, which the default stops before.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import datetime, timezone

TOLERANCE = 1.5  # seconds, the same as the LEGACY as-of series


def main(argv: list[str]) -> int:
    read_all = "--all" in argv
    argv = [a for a in argv if a != "--all"]
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    prev: float | None = None
    rows = bad = 0
    jumps: list[tuple[float, float]] = []
    by_hour: Counter[str] = Counter()
    try:
        fh = open(argv[1], encoding="utf-8")  # noqa: SIM115 - closed in the finally below
    except OSError as exc:
        print(f"cannot read {argv[1]}: {exc}", file=sys.stderr)
        return 2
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
                if prev is not None and ts < prev - TOLERANCE:
                    jumps.append((prev, ts))
                    by_hour[datetime.fromtimestamp(ts, timezone.utc).strftime("%H:00")] += 1
                if prev is None or ts >= prev:
                    prev = ts
    finally:
        fh.close()
    print(f"rows {rows:,}  unreadable {bad:,}  backwards steps {len(jumps):,}")
    for before, after in jumps[:8]:
        print(f"  from {datetime.fromtimestamp(before, timezone.utc):%Y-%m-%d %H:%M:%S} "
              f"back to {datetime.fromtimestamp(after, timezone.utc):%Y-%m-%d %H:%M:%S}  "
              f"step {before - after:,.1f}s")
    print("by UTC hour of the backwards row:", dict(sorted(by_hour.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
