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
LONDON = ZoneInfo("Europe/London")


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


def broker_time(ts: float, mode: str) -> datetime:
    """MT5 server clock: EET = UTC+2, EEST = UTC+3 (same EU switches as London)."""
    day = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    offset = 2 if (mode != "eet_dst" or not _eu_dst(day)) else 3
    return datetime.fromtimestamp(ts + offset * 3600, tz=timezone.utc)


SESSIONS = [
    ("آسیا", 0, 7 * 60),
    ("پیش‌بازار لندن", 7 * 60, 8 * 60),
    ("بازگشایی لندن", 8 * 60, 9 * 60),
    ("لندن (تا بازگشایی نیویورک)", 9 * 60, 14 * 60 + 30),
    ("بازگشایی نیویورک (۰۹:۳۰–۱۰:۳۰ NY)", 14 * 60 + 30, 15 * 60 + 30),
    ("میانهٔ نیویورک (۱۰:۳۰–۱۵:۰۰ NY)", 15 * 60 + 30, 20 * 60),
    ("ساعت آخر نیویورک (۱۵:۰۰–۱۶:۰۰ NY)", 20 * 60, 21 * 60),
    ("پس از بازار نیویورک (۱۶:۰۰–۲۰:۰۰ NY)", 21 * 60, 24 * 60),
]


def session_of(ts: float) -> tuple[str, int, int]:
    """Sessions are anchored in London time; NY is London + 5h."""
    lon = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(LONDON)
    minutes = lon.hour * 60 + lon.minute
    for name, start, end in SESSIONS:
        if start <= minutes < end:
            return name, start, end
    return SESSIONS[0][0], SESSIONS[0][1], SESSIONS[0][2]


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


def _span(start: int, end: int, shift_min: int) -> str:
    a = (start + shift_min) % (24 * 60)
    b = (end + shift_min) % (24 * 60)
    return f"{a // 60:02d}:{a % 60:02d}–{b // 60:02d}:{b % 60:02d}"


def _table(header: list[str], rows: Iterable[list[Any]], total: list[Any] | None) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    if total is not None:
        out.append("| " + " | ".join(str(c) for c in total) + " |")
    return "\n".join(out)


MONTHS = ["معامله", "برد", "باخت", "وین‌ریت", "سود $", "ضرر $", "خالص $", "میانگین $", "PF", "t"]
HOURS = ["ساعت بروکر", "لندن", "نیویورک (زمستان/تابستان)", "معامله", "برد", "باخت",
         "وین‌ریت", "سود $", "ضرر $", "خالص $", "میانگین $", "PF", "t"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", default="out/ticks_6m.json")
    parser.add_argument("--md", default="")
    parser.add_argument("--symbols", nargs="*", default=[])
    parser.add_argument("--from", dest="day_from", default="", help="broker date YYYY-MM-DD (inclusive)")
    parser.add_argument("--to", dest="day_to", default="", help="broker date YYYY-MM-DD (inclusive)")
    parser.add_argument("--last-days", type=int, default=0,
                        help="keep only the last N calendar days present in the data")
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
            broker = broker_time(ts, mode)
            trades.append({"pnl": float(wave["pnl"]),
                           "broker_hour": broker.hour,
                           "session": session_of(ts)[0],
                           "date": broker.strftime("%Y-%m-%d"),
                           "month": broker.strftime("%Y-%m")})
        if args.last_days and trades:
            last = max(t["date"] for t in trades)
            start = (datetime.strptime(last, "%Y-%m-%d").date()
                     - timedelta(days=args.last_days - 1)).isoformat()
            trades = [t for t in trades if t["date"] >= start]
        if args.day_from:
            trades = [t for t in trades if t["date"] >= args.day_from]
        if args.day_to:
            trades = [t for t in trades if t["date"] <= args.day_to]
        if not trades:
            continue

        dates = sorted(t["date"] for t in trades)
        lines = [f"## {sym['symbol']}", "",
                 f"بازه (تاریخ بروکر): {dates[0]} تا {dates[-1]}", ""]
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
        for trade in trades:
            by_hour[trade["broker_hour"]].append(trade["pnl"])
        hour_rows = []
        for hour in sorted(by_hour):
            london = (hour - 2) % 24
            ny_win, ny_sum = (hour - 7) % 24, (hour - 6) % 24
            hour_rows.append([f"{hour:02d}:00",
                              f"{london:02d}–{(london + 1) % 24:02d}",
                              f"{ny_win:02d}/{ny_sum:02d}"] + _fmt(agg(by_hour[hour])))
        lines += ["### ساعت‌به‌ساعت (ساعت بروکر)", "",
                  _table(HOURS, hour_rows, ["**جمع**", "", ""] + _fmt(overall)), ""]

        by_session: dict[tuple[int, str], list[float]] = defaultdict(list)
        for trade in trades:
            by_session[trade["session"]].append(trade["pnl"])
        order = {name: (start, end) for name, start, end in SESSIONS}
        session_rows = []
        for name in [s[0] for s in SESSIONS]:
            pnls = by_session.get(name) or []
            if not pnls:
                continue
            start, end = order[name]
            session_rows.append([
                name,
                _span(start, end, 0),
                _span(start, end, -5 * 60),
                _span(start, end, 2 * 60),
            ] + _fmt(agg(pnls)))
        lines += ["### سشن‌ها", "",
                  _table(["سشن", "لندن", "نیویورک", "بروکر"] + MONTHS, session_rows,
                         ["**جمع**", "", "", ""] + _fmt(overall)), ""]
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
