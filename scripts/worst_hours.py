#!/usr/bin/env python3
"""Per-symbol loss hours with statistics, session labels and adjacent-hour blocks.

Reads a replay JSON (``backtest_v5_csv.py`` or ``replay_recorded_ticks.py``) and
answers, separately for every symbol:

  * which entry hour has the largest net loss,
  * which hour has the worst average per trade,
  * whether that loss is statistically significant (t-test on per-trade P&L),
  * which adjacent hours form a losing block,
  * which US session the hour belongs to (pre-market, open, midday, power hour,
    after-hours, overnight), computed in America/New_York so DST is handled.

    python scripts/worst_hours.py --json out/ticks_5d.json --min-trades 5
    python scripts/worst_hours.py --json out/v5_6m.json --md out/worst_hours.md
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")
NEW_YORK = ZoneInfo("America/New_York")

SESSION_FA = {
    "premarket": "پیش‌بازار (۰۴:۰۰–۰۹:۳۰ ET)",
    "open": "بازگشایی وال‌استریت (۰۹:۳۰–۱۰:۳۰ ET)",
    "midday": "میانهٔ روز (۱۰:۳۰–۱۵:۰۰ ET)",
    "power_hour": "ساعت آخر (۱۵:۰۰–۱۶:۰۰ ET)",
    "after_hours": "پس از بازار (۱۶:۰۰–۲۰:۰۰ ET)",
    "overnight": "شبانه/آسیا (بیرون سشن آمریکا)",
}


def _epoch(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _session(ts: float) -> str:
    et = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NEW_YORK)
    minutes = et.hour * 60 + et.minute
    if 4 * 60 <= minutes < 9 * 60 + 30:
        return "premarket"
    if 9 * 60 + 30 <= minutes < 10 * 60 + 30:
        return "open"
    if 10 * 60 + 30 <= minutes < 15 * 60:
        return "midday"
    if 15 * 60 <= minutes < 16 * 60:
        return "power_hour"
    if 16 * 60 <= minutes < 20 * 60:
        return "after_hours"
    return "overnight"


def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, 100 * (c - h)), min(100.0, 100 * (c + h))


def _stats(pnls: list[float]) -> dict[str, float]:
    n = len(pnls)
    wins = sum(1 for p in pnls if p > 0)
    net = sum(pnls)
    avg = net / n if n else 0.0
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    t = avg / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
    lo, hi = _wilson(wins, n)
    return {"n": n, "wins": wins, "losses": sum(1 for p in pnls if p < 0),
            "net": net, "avg": avg, "sd": sd, "t": t, "win": 100 * wins / n if n else 0.0,
            "lo": lo, "hi": hi}


def _load(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return [data]
    return [row for row in data if isinstance(row, dict)]


def _analyze(result: dict[str, Any], min_trades: int) -> dict[str, Any]:
    symbol = str(result.get("symbol") or "?")
    waves = []
    for wave in result.get("waves") or []:
        ts = _epoch(wave.get("opened_at") or 0.0)
        if ts <= 0:
            continue
        waves.append((ts, float(wave.get("net_pnl_usd") or 0.0)))
    overall = _stats([p for _, p in waves])

    by_hour: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for ts, pnl in waves:
        by_hour[datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TEHRAN).hour].append((ts, pnl))

    hours = []
    for hour, rows in by_hour.items():
        stats = _stats([p for _, p in rows])
        labels = Counter(_session(ts) for ts, _ in rows)
        stats["hour"] = hour
        stats["session"] = labels.most_common(1)[0][0]
        hours.append(stats)
    hours.sort(key=lambda r: r["net"])

    # adjacent losing hours: both below zero and each with enough trades
    blocks = []
    ordered = sorted((r for r in hours if r["n"] >= min_trades and r["net"] < 0), key=lambda r: r["hour"])
    run: list[dict[str, float]] = []
    for row in ordered:
        if run and row["hour"] == run[-1]["hour"] + 1:
            run.append(row)
        else:
            if len(run) >= 2:
                blocks.append(run)
            run = [row]
    if len(run) >= 2:
        blocks.append(run)

    block_rows = []
    for run in blocks:
        hours_set = {int(r["hour"]) for r in run}
        pnls = [p for h in hours_set for _, p in by_hour[h]]
        stats = _stats(pnls)
        stats["from"] = min(hours_set)
        stats["to"] = max(hours_set)
        stats.setdefault("session", SESSION_FA[run[0]["session"]])
        block_rows.append(stats)
    block_rows.sort(key=lambda r: r["net"])

    sessions = []
    by_session: dict[str, list[float]] = defaultdict(list)
    for ts, pnl in waves:
        by_session[_session(ts)].append(pnl)
    for name, pnls in by_session.items():
        stats = _stats(pnls)
        stats["session"] = name
        sessions.append(stats)
    sessions.sort(key=lambda r: r["net"])

    return {"symbol": symbol, "overall": overall, "hours": hours,
            "blocks": block_rows, "sessions": sessions}


def _table(rows: list[dict[str, Any]]) -> str:
    out = [
        "| ساعت تهران | معامله | برد | باخت | نرخ برد | CI ۹۵٪ | خالص $ | میانگین $ | t | سشن (ET) |",
        "|---:|---:|---:|---:|---:|---|---:|---:|---:|---|",
    ]
    for r in rows:
        mark = " **↓**" if r["t"] <= -1.96 else ""
        out.append(
            f"| {int(r['hour']):02d}:00 | {int(r['n'])} | {int(r['wins'])} | {int(r['losses'])} | "
            f"{r['win']:.1f}% | {r['lo']:.1f}–{r['hi']:.1f}% | {r['net']:+,.2f} | {r['avg']:+.2f} | "
            f"{r['t']:+.2f}{mark} | {SESSION_FA.get(r['session'], r['session'])} |"
        )
    return "\n".join(out)


def _report(result: dict[str, Any], min_trades: int) -> str:
    a = _analyze(result, min_trades)
    o = a["overall"]
    lines = [
        f"## {a['symbol']}",
        "",
        f"کل: {int(o['n'])} معامله، نرخ برد {o['win']:.1f}%، خالص {o['net']:+,.2f}$، "
        f"میانگین {o['avg']:+.2f}$، t={o['t']:+.2f}",
        "",
        "### ساعت‌ها (بدترین خالص اول)",
        "",
        _table(a["hours"]),
        "",
    ]
    sig = [r for r in a["hours"] if r["t"] <= -1.96 and r["n"] >= min_trades]
    if sig:
        lines.append("**ساعت‌های با ضرر معنادار (t ≤ −۱٫۹۶):** " +
                     "، ".join(f"{int(r['hour']):02d}:00 ({r['net']:+,.0f}$)" for r in sig))
    else:
        lines.append("هیچ ساعتی با این حجم، ضرر معنادار (t ≤ −۱٫۹۶) ندارد.")
    lines.append("")

    if a["blocks"]:
        lines += ["### بلوک‌های ساعت‌های مجاور (همه منفی)", "",
                  "| بازه | معامله | خالص $ | میانگین $ | t |", "|---|---:|---:|---:|---:|"]
        for b in a["blocks"]:
            lines.append(f"| {int(b['from']):02d}:00–{int(b['to']):02d}:59 | {int(b['n'])} | "
                         f"{b['net']:+,.2f} | {b['avg']:+.2f} | {b['t']:+.2f} |")
        lines.append("")

    lines += ["### سشن‌ها (ET)", "", "| سشن | معامله | خالص $ | میانگین $ | t |", "|---|---:|---:|---:|---:|"]
    for s in a["sessions"]:
        lines.append(f"| {SESSION_FA.get(s['session'], s['session'])} | {int(s['n'])} | "
                     f"{s['net']:+,.2f} | {s['avg']:+.2f} | {s['t']:+.2f} |")
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="append", required=True)
    parser.add_argument("--min-trades", type=int, default=5)
    parser.add_argument("--md", default="")
    args = parser.parse_args(argv)

    sections = [
        "# ساعت‌های ضررده — هر نماد جدا",
        "",
        f"ساعت‌ها Asia/Tehran؛ سشن‌ها America/New_York. t ≤ −۱٫۹۶ یعنی میانگین ضرر آن ساعت "
        f"با ۹۵٪ اطمینان منفی است. حداقل {args.min_trades} معامله برای ورود به جدول.",
        "",
    ]
    for raw in args.json:
        for result in _load(Path(raw).expanduser()):
            if not result.get("ok", True):
                print(f"[SKIP] {result.get('symbol')}: {result.get('reason')}", file=sys.stderr)
                continue
            sections.append(_report(result, args.min_trades))

    text = "\n".join(sections)
    if args.md:
        path = Path(args.md).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"[INFO] wrote {path}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
