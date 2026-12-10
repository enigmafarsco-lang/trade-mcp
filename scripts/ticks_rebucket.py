#!/usr/bin/env python3
"""Re-bucket the finished 6-month run by **New York** hour, and simulate cuts.

Why this exists: the market events (pre-open, cash open, lunch, power hour, settle)
are fixed in *New York* time.  A Tehran-hour bucket drifts by one hour when the two
DST rules disagree, so "18:00 Tehran" is 10:30 ET in summer and 09:30 ET in winter.
That drift splits one real event across two buckets and hides the pattern.

This script reads ``out/ticks_6m.json`` (it needs ``waves_min`` only), so it runs in
a second without replaying 14 million ticks:

    python3 scripts/ticks_rebucket.py --json out/ticks_6m.json --md out/TICKS-6M-ET-FA.md

For every symbol it prints / writes:

  * the ET hour table (n, win%, net, avg, t, Tehran label),
  * the worst ET hour and the worst adjacent 2-hour block, with monthly split,
  * **cut simulations**: "if this hour/block were skipped, what would the rest do?" —
    the only honest test of whether an hour filter can rescue the system.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
TEHRAN = ZoneInfo("Asia/Tehran")

SESSION_FA = {
    "premarket": "پیش‌بازار (۰۴:۰۰–۰۹:۳۰ ET)",
    "open": "بازگشایی (۰۹:۳۰–۱۰:۳۰ ET)",
    "midday": "میانهٔ روز (۱۰:۳۰–۱۵:۰۰ ET)",
    "power_hour": "ساعت آخر (۱۵:۰۰–۱۶:۰۰ ET)",
    "after_hours": "پس از بازار (۱۶:۰۰–۲۰:۰۰ ET)",
    "overnight": "شبانه/آسیا",
    "closed": "آخر هفته",
}


# --------------------------------------------------------------------------
# clock
# --------------------------------------------------------------------------


def _last_sunday(year: int, month: int) -> date:
    day = date(year, month, 31)
    while day.month != month or day.weekday() != 6:
        day -= timedelta(days=1)
    return day


def eu_dst_active(day: date) -> bool:
    return _last_sunday(day.year, 3) <= day < _last_sunday(day.year, 10)


def to_true_utc(ts: float, mode: str) -> float:
    """The exporter subtracted a fixed 2h; EEST summer rows are one hour late."""
    if mode != "eet_dst":
        return ts
    day = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    return ts - 3600 if eu_dst_active(day) else ts


def _et(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(NY)


def _tehran(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TEHRAN)


def session_of(et: datetime) -> str:
    if et.weekday() >= 5:
        return "closed"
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


# --------------------------------------------------------------------------
# stats
# --------------------------------------------------------------------------


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, 100 * (c - h)), min(100.0, 100 * (c + h))


def stats(pnls: list[float]) -> dict[str, float]:
    n = len(pnls)
    if not n:
        return {"n": 0, "wins": 0, "losses": 0, "net": 0.0, "avg": 0.0, "t": 0.0,
                "win": 0.0, "pf": 0.0, "lo": 0.0, "hi": 0.0}
    wins = sum(1 for p in pnls if p > 0)
    net = sum(pnls)
    avg = net / n
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    t = avg / (sd / math.sqrt(n)) if n > 1 and sd > 0 else 0.0
    gw = sum(p for p in pnls if p > 0)
    gl = abs(sum(p for p in pnls if p < 0))
    lo, hi = wilson(wins, n)
    return {"n": n, "wins": wins, "losses": n - wins, "net": net, "avg": avg, "t": t,
            "win": 100 * wins / n, "pf": gw / gl if gl > 0 else 0.0, "lo": lo, "hi": hi}


def bonferroni_z(tests: int) -> float:
    from statistics import NormalDist

    return NormalDist().inv_cdf(1 - 0.05 / (2 * max(1, tests)))


# --------------------------------------------------------------------------
# analysis
# --------------------------------------------------------------------------


def analyse(symbol: dict[str, Any], mode: str, min_trades: int) -> dict[str, Any]:
    trades = []
    for wave in symbol.get("waves_min") or []:
        ts = to_true_utc(float(wave["ts"]), mode)
        et = _et(ts)
        trades.append({"ts": ts, "pnl": float(wave["pnl"]), "et_hour": et.hour,
                       "et_minutes": et.hour * 60 + et.minute,
                       "tehran_hour": _tehran(ts).hour,
                       "session": session_of(et),
                       "month": _tehran(ts).strftime("%Y-%m"),
                       "et_date": et.date().isoformat()})

    by_hour: dict[int, list[float]] = defaultdict(list)
    country: dict[int, Counter] = defaultdict(Counter)
    for trade in trades:
        by_hour[trade["et_hour"]].append(trade["pnl"])
        country[trade["et_hour"]][trade["tehran_hour"]] += 1

    hours = []
    for hour, pnls in by_hour.items():
        row = stats(pnls)
        row["et_hour"] = hour
        row["tehran_hours"] = country[hour].most_common(2)
        row["session"] = Counter(t["session"] for t in trades if t["et_hour"] == hour).most_common(1)[0][0]
        hours.append(row)
    hours.sort(key=lambda r: r["net"])

    blocks = []
    for start in range(23):
        pnls = by_hour.get(start, []) + by_hour.get(start + 1, [])
        if len(pnls) < min_trades:
            continue
        row = stats(pnls)
        row["from"], row["to"] = start, start + 1
        blocks.append(row)
    blocks.sort(key=lambda r: r["net"])

    sessions: dict[str, list[float]] = defaultdict(list)
    for trade in trades:
        sessions[trade["session"]].append(trade["pnl"])
    session_rows = sorted(({**stats(v), "session": k} for k, v in sessions.items()),
                          key=lambda r: r["net"])

    tested = [h for h in hours if h["n"] >= min_trades]
    z_crit = bonferroni_z(len(tested))
    significant = [h for h in tested if h["t"] <= -z_crit]

    overall = stats([t["pnl"] for t in trades])
    total = overall["net"]

    cuts = []

    def add_cut(label: str, predicate) -> None:
        kept = [t["pnl"] for t in trades if not predicate(t)]
        removed = [t["pnl"] for t in trades if predicate(t)]
        if not kept:
            return
        row = stats(kept)
        cuts.append({"label": label, "removed_n": len(removed),
                     "removed_net": sum(removed), "n": row["n"], "win": row["win"],
                     "net": row["net"], "avg": row["avg"], "t": row["t"], "pf": row["pf"]})

    if tested:
        worst = tested[0]
        add_cut(f"حذف ساعت {worst['et_hour']:02d}:00 ET (بدترین)",
                lambda t, h=worst["et_hour"]: t["et_hour"] == h)
    if blocks:
        block = blocks[0]
        add_cut(f"حذف بلوک {block['from']:02d}:00–{block['to']:02d}:59 ET",
                lambda t, a=block["from"]: a <= t["et_hour"] <= a + 1)
    if significant:
        sig_hours = {h["et_hour"] for h in significant}
        add_cut("حذف همهٔ ساعت‌های معنادار (t ≤ −آستانه)",
                lambda t, s=sig_hours: t["et_hour"] in s)
    add_cut("حذف ۰۴:۰۰–۱۱:۳۰ ET (پیش‌بازار + بازگشایی + ساعت اول)",
            lambda t: 4 * 60 <= t["et_minutes"] < 11 * 60 + 30)
    add_cut("حذف ۰۹:۳۰–۱۱:۳۰ ET (بازگشایی + ساعت اول)",
            lambda t: 9 * 60 + 30 <= t["et_minutes"] < 11 * 60 + 30)

    worst_month = None
    if tested:
        hour = tested[0]["et_hour"]
        by_month: dict[str, list[float]] = defaultdict(list)
        for trade in trades:
            if trade["et_hour"] == hour:
                by_month[trade["month"]].append(trade["pnl"])
        worst_month = {m: stats(v) | {"month": m} for m, v in by_month.items()}

    return {"symbol": symbol["symbol"], "trades": len(trades), "overall": overall,
            "hours": hours, "blocks": blocks, "sessions": session_rows,
            "z_crit": z_crit, "significant": significant, "cuts": cuts,
            "worst": tested[0] if tested else None, "worst_by_month": worst_month,
            "total_net": total, "min_trades": min_trades}


# --------------------------------------------------------------------------
# printing
# --------------------------------------------------------------------------


def table(header: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join(["---"] * len(header)) + "|"]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


def render(results: list[dict[str, Any]], mode: str) -> str:
    lines = [
        "# گزارش ۶ ماهه بر حسب ساعت نیویورک (ET) + آزمون حذف ساعت",
        "",
        f"سبدبندی روی ساعت **ET** است چون رویدادهای بازار (پیش‌بازار، بازگشایی ۰۹:۳۰، "
        f"ناهار، power hour، تسویه) در نیویورک ثابت‌اند. آفست بروکر: `{mode}`. "
        "معاملات از `out/ticks_6m.json` بازخوانی شده‌اند؛ هیچ ری‌پلی دوباره اجرا نشده.",
        "",
        "«حذف» یعنی همان معاملات انجام نشوند؛ ستون آخر نشان می‌دهد باقی معاملات چه می‌کردند. "
        "اگر بعد از حذف هم خالص منفی بماند، فیلتر ساعتی نجات‌دهنده نیست.",
        "",
    ]
    for res in results:
        o = res["overall"]
        lines += [
            f"## {res['symbol']}",
            "",
            f"کل: **{int(o['n'])}** معامله، برد {o['win']:.1f}%، خالص **{o['net']:+,.2f}$**، "
            f"t={o['t']:+.2f} | آستانهٔ بونفرونی روی {len([h for h in res['hours'] if h['n'] >= res['min_trades']])} "
            f"ساعت: |t| ≥ {res['z_crit']:.2f}",
            "",
            "### ساعت‌به‌ساعت ET (بدترین خالص اول)",
            "",
            table(["ساعت ET", "تهران (غالب)", "سشن", "معامله", "برد", "CI", "خالص $",
                   "میانگین $", "t"],
                  [[f"{h['et_hour']:02d}:00",
                    "، ".join(f"{hh:02d}" for hh, _ in h["tehran_hours"]) or "—",
                    SESSION_FA.get(h["session"], h["session"]), int(h["n"]),
                    f"{h['win']:.1f}%", f"{h['lo']:.0f}–{h['hi']:.0f}%",
                    f"{h['net']:+,.2f}", f"{h['avg']:+.2f}",
                    f"{h['t']:+.2f}" + (" ↓" if h["t"] <= -res["z_crit"] else "")]
                   for h in res["hours"]]),
            "",
        ]
        if res["worst"]:
            w = res["worst"]
            lines += [
                f"**بدترین ساعت ET:** {w['et_hour']:02d}:00 ({SESSION_FA.get(w['session'], w['session'])}) — "
                f"{int(w['n'])} معامله، برد {w['win']:.1f}%، خالص {w['net']:+,.2f}$، "
                f"میانگین {w['avg']:+.2f}$، t={w['t']:+.2f}",
                "",
            ]
        if res["worst_by_month"]:
            lines += [
                table(["ماه", "معامله", "برد", "خالص $"],
                      [[f"{v['month']}", int(v["n"]), f"{v['win']:.1f}%", f"{v['net']:+,.2f}"]
                       for v in res["worst_by_month"].values()]),
                "",
            ]
        if res["blocks"]:
            lines += [
                "**سه بلوک دو ساعتهٔ بدترین (ET):**",
                "",
                table(["بلوک ET", "معامله", "خالص $", "میانگین $", "t"],
                      [[f"{b['from']:02d}:00–{b['to']:02d}:59", int(b["n"]),
                        f"{b['net']:+,.2f}", f"{b['avg']:+.2f}", f"{b['t']:+.2f}"]
                       for b in res["blocks"][:3]]),
                "",
            ]
        lines += [
            "### آزمون حذف (اگر این معاملات انجام نمی‌شدند)",
            "",
            table(["فیلتر", "حذف‌شده (معامله)", "خالص حذف‌شده $", "باقی (معامله)",
                   "برد باقی", "خالص باقی $", "میانگین باقی $", "PF باقی", "t باقی"],
                  [[c["label"], c["removed_n"], f"{c['removed_net']:+,.2f}", int(c["n"]),
                    f"{c['win']:.1f}%", f"{c['net']:+,.2f}", f"{c['avg']:+.2f}",
                    f"{c['pf']:.2f}", f"{c['t']:+.2f}"] for c in res["cuts"]]),
            "",
            "### سشن‌ها (ET)",
            "",
            table(["سشن", "معامله", "خالص $", "میانگین $", "t"],
                  [[SESSION_FA.get(s["session"], s["session"]), int(s["n"]),
                    f"{s['net']:+,.2f}", f"{s['avg']:+.2f}", f"{s['t']:+.2f}"]
                   for s in res["sessions"]]),
            "",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", default="out/ticks_6m.json")
    parser.add_argument("--md", default="out/TICKS-6M-ET-FA.md")
    parser.add_argument("--min-trades", type=int, default=6)
    parser.add_argument("--symbols", nargs="*", default=[])
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.json).expanduser().read_text(encoding="utf-8"))
    mode = str(payload.get("shift_mode") or "fixed")
    symbols = [s for s in payload.get("symbols") or [] if s.get("ok")]
    if args.symbols:
        symbols = [s for s in symbols if s["symbol"] in args.symbols]
    if not symbols:
        print("[ERROR] هیچ نماد موفقی در JSON نیست", file=sys.stderr)
        return 2
    if any(not s.get("waves_min") for s in symbols):
        print("[WARN] این JSON فیلد waves_min ندارد؛ با نسخهٔ جدید ticks_6m_report.py "
              "دوباره اجرا کن.", file=sys.stderr)

    results = [analyse(symbol, mode, args.min_trades) for symbol in symbols]
    text = render(results, mode)
    path = Path(args.md).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    for res in results:
        o = res["overall"]
        print(f"{res['symbol']:20s} n={int(o['n']):5d} net={o['net']:+9.2f}$ "
              f"t={o['t']:+5.2f}")
        if res["worst"]:
            w = res["worst"]
            print(f"   worst ET hour {w['et_hour']:02d}:00  n={int(w['n']):4d} "
                  f"net={w['net']:+8.2f}$ avg={w['avg']:+.2f}$ t={w['t']:+.2f} "
                  f"({'SIGNIFICANT' if w['t'] <= -res['z_crit'] else 'not significant'}, "
                  f"|t|>={res['z_crit']:.2f})")
        for cut in res["cuts"]:
            print(f"   cut[{cut['label'][:46]:46s}] -> rest n={int(cut['n']):4d} "
                  f"net={cut['net']:+9.2f}$ avg={cut['avg']:+.2f}$ t={cut['t']:+.2f}")
        print()
    print(f"[INFO] {path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
