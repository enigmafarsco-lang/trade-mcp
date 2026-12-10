#!/usr/bin/env python3
"""Print ONLY the tables: per symbol -- monthly and hourly.

No commentary, no verdicts. Columns requested: trades, wins, losses, win rate,
gross profit, gross loss, net, PF.

    python3 scripts/ticks_tables.py --json out/ticks_6m.json
    python3 scripts/ticks_tables.py --json out/ticks_6m.json --md out/TABLES-FA.md

Reads ``waves_min`` from ``out/ticks_6m.json`` (written by
``scripts/ticks_6m_report.py``), so nothing is replayed.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
TEHRAN = ZoneInfo("Asia/Tehran")


def _last_sunday(year: int, month: int) -> date:
    day = date(year, month, 31)
    while day.month != month or day.weekday() != 6:
        day -= timedelta(days=1)
    return day


def _eu_dst(day: date) -> bool:
    return _last_sunday(day.year, 3) <= day < _last_sunday(day.year, 10)


def _true_utc(ts: float, mode: str) -> float:
    if mode != "eet_dst":
        return ts
    return ts - 3600 if _eu_dst(datetime.fromtimestamp(ts, tz=timezone.utc).date()) else ts


def agg(pnls: list[float]) -> dict[str, float]:
    n = len(pnls)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    net = sum(pnls)
    avg = net / n if n else 0.0
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    t = avg / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
    return {"n": n, "wins": len(wins), "losses": len(losses), "scratch": n - len(wins) - len(losses),
            "win": 100 * len(wins) / n if n else 0.0, "gw": gross_win, "gl": gross_loss,
            "net": net, "avg": avg, "pf": gross_win / gross_loss if gross_loss else 0.0, "t": t}


def _fmt(row: dict[str, float]) -> list[str]:
    return [int(row["n"]), int(row["wins"]), int(row["losses"]), f"{row['win']:.1f}%",
            f"{row['gw']:+,.2f}", f"{-row['gl']:+,.2f}", f"{row['net']:+,.2f}",
            f"{row['avg']:+.2f}", f"{row['pf']:.2f}", f"{row['t']:+.2f}"]


def _table(header: list[str], rows: Iterable[list[Any]], total: list[Any] | None) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    if total is not None:
        out.append("| " + " | ".join(str(c) for c in total) + " |")
    return "\n".join(out)


MONTHS = ["معامله", "برد", "باخت", "وین‌ریت", "سود $", "ضرر $", "خالص $", "میانگین $", "PF", "t"]
HOURS = ["ساعت ET", "ساعت تهران", "معامله", "برد", "باخت", "وین‌ریت",
         "سود $", "ضرر $", "خالص $", "میانگین $", "PF", "t"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", default="out/ticks_6m.json")
    parser.add_argument("--md", default="")
    parser.add_argument("--symbols", nargs="*", default=[])
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.json).expanduser().read_text(encoding="utf-8"))
    mode = str(payload.get("shift_mode") or "fixed")
    symbols = [s for s in payload.get("symbols") or [] if s.get("ok")]
    if args.symbols:
        symbols = [s for s in symbols if s["symbol"] in args.symbols]

    blocks: list[str] = []
    for sym in symbols:
        trades = []
        for wave in sym.get("waves_min") or []:
            ts = _true_utc(float(wave["ts"]), mode)
            trades.append({"pnl": float(wave["pnl"]),
                           "et_hour": datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NY).hour,
                           "tehran_hour": datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TEHRAN).hour,
                           "month": datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TEHRAN).strftime("%Y-%m")})
        if not trades:
            continue

        lines = [f"## {sym['symbol']}", ""]
        overall = agg([t["pnl"] for t in trades])
        lines += [f"کل: {int(overall['n'])} معامله | برد {overall['win']:.1f}% | "
                  f"سود {overall['gw']:,.2f}$ | ضرر {-overall['gl']:,.2f}$ | "
                  f"خالص {overall['net']:+,.2f}$ | PF {overall['pf']:.2f}", ""]

        by_month: dict[str, list[float]] = defaultdict(list)
        for trade in trades:
            by_month[trade["month"]].append(trade["pnl"])
        month_rows = [[m] + _fmt(agg(by_month[m])) for m in sorted(by_month)]
        lines += ["### ماهانه", "",
                  _table(["ماه"] + MONTHS, month_rows, ["**جمع**"] + _fmt(overall)), ""]

        by_hour: dict[int, list[float]] = defaultdict(list)
        tehran_of: dict[int, Counter] = defaultdict(Counter)
        for trade in trades:
            by_hour[trade["et_hour"]].append(trade["pnl"])
            tehran_of[trade["et_hour"]][trade["tehran_hour"]] += 1
        hour_rows = []
        for hour in sorted(by_hour):
            row = agg(by_hour[hour])
            tehran = "، ".join(f"{h:02d}" for h, _ in sorted(tehran_of[hour].items()))
            hour_rows.append([f"{hour:02d}:00 ET", tehran] + _fmt(row))
        lines += ["### ساعت‌به‌ساعت", "",
                  _table(HOURS, hour_rows, ["**جمع**", ""] + _fmt(overall)), ""]
        blocks.append("\n".join(lines))

    text = "\n".join(blocks)
    print(text)
    if args.md:
        path = Path(args.md).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"[INFO] {path}", file=__import__("sys").stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
