"""Loader for the CPTMarkets/MT5 ReportHistory CSV (friend 'amir' real trades).

Pure stdlib. Parses the "Positions" section, groups positions into baskets
(same close second + direction + TP = one basket closed together), and
exposes helpers used for reverse-engineering the trader's method.

Usage:  python3 research/amir_trades/load_trades.py [path/to/csv]
"""
from __future__ import annotations

import calendar
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

DEFAULT_CSV = Path(__file__).with_name("ReportHistory-amir.csv")
_DATE_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2} \d{2}:\d{2}:\d{2}")
_TS = "%Y.%m.%d %H:%M:%S"


def _num(s: str) -> float:
    # The broker uses a SPACE as thousands separator: "4 355.87" == 4355.87
    s = s.strip().replace(" ", "")
    return float(s) if s not in ("", "-") else 0.0


@dataclass(frozen=True)
class Position:
    open_time: datetime
    ticket: str
    symbol: str
    side: str          # "buy" | "sell"
    volume: float
    open_price: float
    sl: float
    tp: float
    close_time: datetime
    close_price: float
    profit: float


# The broker's server clock follows US DST: UTC+3 until the weekend of 2026-10-31,
# UTC+2 after it (verified per day: Oct 26-30 match at +3, Nov 2-3 at +2; the
# trader has no trades on the switch weekend). Using one offset for the whole
# period misaligned all September-October trades by one hour.
_DST_SWITCH_UTC = calendar.timegm((2026, 11, 1, 0, 0, 0, 0, 0, 0))


def broker_to_utc_epoch(dt: datetime) -> int:
    """Naive broker server time -> UTC epoch seconds."""
    naive = calendar.timegm(dt.timetuple())          # dt treated as UTC
    offset_h = 3 if naive < _DST_SWITCH_UTC else 2   # server clock = UTC + offset
    return naive - offset_h * 3600


def load_positions(path: Path = DEFAULT_CSV) -> List[Position]:
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    out: List[Position] = []
    in_positions = False
    for line in lines:
        if line.startswith("Positions"):
            in_positions = True
            continue
        if line.startswith("Orders"):
            break
        if not in_positions or not _DATE_RE.match(line):
            continue
        p = line.split(",")
        if len(p) < 13:
            continue
        out.append(Position(
            open_time=datetime.strptime(p[0].strip(), _TS),
            ticket=p[1].strip(),
            symbol=p[2].strip(),
            side=p[3].strip().lower(),
            volume=_num(p[4]),
            open_price=_num(p[5]),
            sl=_num(p[6]),
            tp=_num(p[7]),
            close_time=datetime.strptime(p[8].strip(), _TS),
            close_price=_num(p[9]),
            profit=_num(p[12]),
        ))
    return out


def group_baskets(positions: List[Position]) -> Dict[Tuple, List[Position]]:
    """Basket = positions closed in the same second, same side, same TP."""
    baskets: Dict[Tuple, List[Position]] = defaultdict(list)
    for pos in positions:
        baskets[(pos.close_time, pos.side, pos.tp)].append(pos)
    for members in baskets.values():
        members.sort(key=lambda x: x.open_time)
    return dict(baskets)


def levels(members: List[Position]) -> List[Tuple[float, int]]:
    """Run-length of equal volumes = grid levels: [(lot, count), ...]."""
    out: List[List] = []
    for m in members:
        if out and abs(out[-1][0] - m.volume) < 1e-9:
            out[-1][1] += 1
        else:
            out.append([m.volume, 1])
    return [(v, c) for v, c in out]


def summarize(path: Path = DEFAULT_CSV) -> None:
    pos = load_positions(path)
    bk = group_baskets(pos)
    print(f"positions={len(pos)} symbols={sorted({p.symbol for p in pos})}")
    print(f"sides={dict(Counter(p.side for p in pos))}")
    print(f"with_sl={sum(1 for p in pos if p.sl)} with_tp={sum(1 for p in pos if p.tp)}")
    print(f"sum_profit={sum(p.profit for p in pos):.2f}")
    print(f"baskets={len(bk)} singletons={sum(1 for m in bk.values() if len(m) == 1)}")

    wins = sum(1 for m in bk.values() if sum(p.profit for p in m) > 0)
    print(f"basket_win_rate={100 * wins / len(bk):.1f}%")

    lvl_counts = Counter(len(levels(m)) for m in bk.values())
    print(f"levels_per_basket={dict(sorted(lvl_counts.items()))}")
    print(f"max_entries_in_basket={max(len(m) for m in bk.values())}")

    mults = []
    for m in bk.values():
        lv = levels(m)
        for (a, _), (b, _) in zip(lv, lv[1:]):
            if a > 0:
                mults.append(b / a)
    if mults:
        print(f"level_lot_multiplier median={statistics.median(mults):.3f} "
              f"n={len(mults)} top={Counter(round(x, 2) for x in mults).most_common(5)}")

    # TP relative to volume-weighted average entry, signed in trade direction.
    # Positive = TP beyond the average in the profit direction.
    rel = []
    for m in bk.values():
        vol = sum(p.volume for p in m)
        wavg = sum(p.open_price * p.volume for p in m) / vol
        tp = m[0].tp
        if not tp:
            continue
        sign = 1 if m[0].side == "buy" else -1
        rel.append(sign * (tp - wavg))
    if rel:
        print(f"TP_minus_wavg_entry (profit dir) median={statistics.median(rel):.2f} "
              f"min={min(rel):.2f} max={max(rel):.2f} n={len(rel)}")


if __name__ == "__main__":
    summarize(Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_CSV)
