#!/usr/bin/env python3
"""Audit the exported MT5 tick files *before* any backtest number is quoted.

The 6-month export (``scripts/export_bridge_ticks.py``) writes one gzip file per
symbol per day.  This script reads those files and answers, with numbers:

  1. coverage per symbol and per month (which days really have ticks),
  2. zero-tick weekdays -- and whether they are US market holidays or real gaps,
  3. row quality (duplicates, ``ask < bid``, non-monotonic time, dead hours),
  4. a **timezone / DST test**: the exporter subtracted one fixed
     ``wall_minus_utc`` for the whole half-year, but an EET/EEST broker is
     UTC+3 in summer and UTC+2 in winter.  Early-close days (13:00 ET) pin the
     truth: if the last tick of 2026-07-03 lands at 18:00 "UTC" in the files
     while 13:00 ET is 17:00 UTC, the summer rows are one hour late.

Everything is stdlib, so it runs on the Linux box without the MT5 package.

    python3 scripts/audit_tick_data.py --data-dir data_ticks \
        --symbols NAS100_i "MICRON TECH CFD_i" CRUDEF7_i \
        --md out/DATA-AUDIT-FA.md --json out/data_audit.json

Exit code is 0 even when gaps are found (the report is the product); the
machine-readable verdict is in ``--json``.
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
TEHRAN = ZoneInfo("Asia/Tehran")

# ---------------------------------------------------------------------------
# US equity-market calendar helpers (rule based, no network, no packages)
# ---------------------------------------------------------------------------


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """n-th (1-based) ``weekday`` of a month; weekday: Monday=0."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    day = date(year, month, 31 if month in (1, 3, 5, 7, 8, 10, 12) else 30)
    while day.month != month:
        day -= timedelta(days=1)
    while day.weekday() != weekday:
        day -= timedelta(days=1)
    return day


def _easter(year: int) -> date:
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _observed(day: date) -> date:
    """NYSE observance: Saturday -> Friday before, Sunday -> Monday after."""
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def us_market_holidays(year: int) -> dict[date, str]:
    table = {
        _observed(date(year, 1, 1)): "New Year",
        _nth_weekday(year, 1, 0, 3): "MLK Day",
        _nth_weekday(year, 2, 0, 3): "Presidents' Day",
        _easter(year) - timedelta(days=2): "Good Friday",
        _last_weekday(year, 5, 0): "Memorial Day",
        _observed(date(year, 6, 19)): "Juneteenth",
        _observed(date(year, 7, 4)): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving",
        _observed(date(year, 12, 25)): "Christmas",
    }
    return {k: v for k, v in table.items() if k.year == year}


def _holiday_name(day: date) -> str:
    return us_market_holidays(day.year).get(day, "")


# ---------------------------------------------------------------------------
# EU DST (broker EET/EEST) helpers
# ---------------------------------------------------------------------------


def _last_sunday(year: int, month: int) -> date:
    return _last_weekday(year, month, 6)


def eu_dst_active(day: date) -> bool:
    """True when EET servers are on EEST (UTC+3) on ``day``."""
    start = _last_sunday(day.year, 3)
    end = _last_sunday(day.year, 10)
    return start <= day < end


SERVER_OFFSET_WINTER = 7200   # EET  = UTC+2
SERVER_OFFSET_SUMMER = 10800  # EEST = UTC+3


# ---------------------------------------------------------------------------
# File reading
# ---------------------------------------------------------------------------


def _safe(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _files(data_dir: Path, symbol: str) -> list[Path]:
    folder = data_dir / _safe(symbol)
    if not folder.is_dir():
        return []
    names = sorted(set(folder.glob("*.jsonl.gz")) | set(folder.glob("*.jsonl")))
    return names


def _iter_rows(path: Path) -> Iterator[dict[str, Any]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as handle:  # type: ignore[operator]
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                yield {"__bad__": True}


def _day_of(path: Path) -> date:
    stem = path.name.split(".")[0]
    try:
        return datetime.strptime(stem[-10:], "%Y-%m-%d").date()
    except ValueError:
        return date(1970, 1, 1)


def audit_symbol(data_dir: Path, symbol: str) -> dict[str, Any]:
    files = _files(data_dir, symbol)
    days: dict[date, dict[str, Any]] = {}
    for path in files:
        day = _day_of(path)
        rows = raw_rows = bad_json = bad_price = inverted = dup = nonmono = 0
        first_ts: float | None = None
        last_ts: float | None = None
        seen: set[tuple[int, float, float]] = set()
        hours: set[int] = set()
        prev = -1.0
        for row in _iter_rows(path):
            raw_rows += 1
            if row.get("__bad__"):
                bad_json += 1
                continue
            try:
                ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                bid = float(row["bid"])
                ask = float(row["ask"])
            except (KeyError, TypeError, ValueError):
                bad_json += 1
                continue
            if ts <= 0 or bid <= 0 or ask <= 0:
                bad_price += 1
                continue
            if ask < bid:
                inverted += 1
                continue
            key = (int(ts), round(bid, 5), round(ask, 5))
            if key in seen:
                dup += 1
                continue
            seen.add(key)
            if ts < prev:
                nonmono += 1
            prev = ts
            rows += 1
            first_ts = ts if first_ts is None else min(first_ts, ts)
            last_ts = ts if last_ts is None else max(last_ts, ts)
            hours.add(int((ts // 3600) % 24))
        days[day] = {
            "date": day.isoformat(),
            "file": path.name,
            "rows": rows,
            "raw": raw_rows,
            "bad_json": bad_json,
            "bad_price": bad_price,
            "inverted": inverted,
            "dup": dup,
            "nonmono": nonmono,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "span_h": round((last_ts - first_ts) / 3600.0, 2) if first_ts and last_ts else 0.0,
            "hours": sorted(hours),
            "bytes": path.stat().st_size,
        }

    # days that the export touched but produced nothing still deserve a row
    all_days = dict(days)
    if files:
        start, end = min(all_days), max(all_days)
        cursor = start
        while cursor <= end:
            all_days.setdefault(cursor, {"date": cursor.isoformat(), "file": "",
                                         "rows": 0, "raw": 0, "bad_json": 0, "bad_price": 0,
                                         "inverted": 0, "dup": 0, "nonmono": 0, "first_ts": None,
                                         "last_ts": None, "span_h": 0.0, "hours": [], "bytes": 0})
            cursor += timedelta(days=1)

    ordered = [all_days[d] for d in sorted(all_days)]
    live = [row for row in ordered if row["rows"] > 0]
    trading_days = [d for d in sorted(all_days) if d.weekday() < 5 and not _holiday_name(d)]
    # The newest day was exported while the session was still running; a zero or
    # short span there is not a data gap, so it is reported separately.
    last_day = date.fromisoformat(ordered[-1]["date"]) if ordered else None
    zero_weekdays = [d for d in trading_days if all_days[d]["rows"] == 0 and d != last_day]

    # monthly aggregation
    months: dict[str, dict[str, Any]] = {}
    for row in ordered:
        key = row["date"][:7]
        bucket = months.setdefault(key, {"month": key, "days_with_data": 0, "trading_days": 0,
                                         "rows": 0, "hours_sum": 0, "zero_weekdays": 0,
                                         "first": None, "last": None})
        bucket["rows"] += row["rows"]
        if row["rows"] > 0:
            bucket["days_with_data"] += 1
            bucket["hours_sum"] += len(row["hours"])
            bucket["first"] = bucket["first"] or row["first_ts"]
            bucket["last"] = row["last_ts"] or bucket["last"]
        day = date.fromisoformat(row["date"])
        if day.weekday() < 5 and not _holiday_name(day):
            bucket["trading_days"] += 1
            if row["rows"] == 0:
                bucket["zero_weekdays"] += 1

    month_rows = []
    for key in sorted(months):
        bucket = months[key]
        month_rows.append({
            "month": key,
            "days_with_data": bucket["days_with_data"],
            "trading_days": bucket["trading_days"],
            "rows": bucket["rows"],
            "avg_rows_per_day": round(bucket["rows"] / bucket["days_with_data"], 0)
            if bucket["days_with_data"] else 0,
            "avg_hours_per_day": round(bucket["hours_sum"] / bucket["days_with_data"], 1)
            if bucket["days_with_data"] else 0,
            "zero_weekdays": bucket["zero_weekdays"],
            "first_utc": _iso(bucket["first"]),
            "last_utc": _iso(bucket["last"]),
        })

    spans = [row["span_h"] for row in live if row["span_h"] > 0]
    median_span = statistics.median(spans) if spans else 0.0
    short_days = [row for row in live if median_span and row["span_h"] < 0.92 * median_span]
    short_days.sort(key=lambda r: r["date"])

    partial_days = []
    if last_day is not None:
        row = all_days[last_day]
        if last_day.weekday() < 5 and not _holiday_name(last_day):
            if row["rows"] == 0 or (median_span and row["span_h"] < 0.92 * median_span):
                partial_days.append({
                    "date": last_day.isoformat(),
                    "rows": row["rows"],
                    "span_h": row["span_h"],
                    "last_utc": _iso(row["last_ts"]),
                })

    quality = {
        "files": len(files),
        "days": len(ordered),
        "days_with_data": len(live),
        "days_empty": len(ordered) - len(live),
        "zero_weekdays": len(zero_weekdays),
        "holiday_zero_days": sum(1 for d in sorted(all_days)
                                 if all_days[d]["rows"] == 0 and _holiday_name(d)),
        "rows": sum(row["rows"] for row in ordered),
        "raw_rows": sum(row["raw"] for row in ordered),
        "dup": sum(row["dup"] for row in ordered),
        "inverted": sum(row["inverted"] for row in ordered),
        "bad_price": sum(row["bad_price"] for row in ordered),
        "bad_json": sum(row["bad_json"] for row in ordered),
        "nonmono": sum(row["nonmono"] for row in ordered),
        "median_rows_per_live_day": statistics.median([r["rows"] for r in live]) if live else 0,
        "median_span_h": round(median_span, 2),
    }

    return {
        "symbol": symbol,
        "first_day": ordered[0]["date"] if ordered else None,
        "last_day": ordered[-1]["date"] if ordered else None,
        "first_ts_utc": _iso(live[0]["first_ts"]) if live else None,
        "last_ts_utc": _iso(live[-1]["last_ts"]) if live else None,
        "months": month_rows,
        "quality": quality,
        "zero_weekdays": [{"date": d.isoformat(), "holiday": _holiday_name(d)} for d in zero_weekdays],
        "short_days": [
            {"date": row["date"],
             "rows": row["rows"],
             "first_utc": _iso(row["first_ts"]),
             "last_utc": _iso(row["last_ts"]),
             "last_et": _et_time(row["last_ts"]),
             "last_tehran": _tehran_time(row["last_ts"]),
             "span_h": row["span_h"]}
            for row in short_days if row["date"] != (last_day.isoformat() if last_day else "")
        ],
        "dead_hours": _dead_hours(live),
        "partial_days": partial_days,
    }


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _et_time(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ET).strftime("%Y-%m-%d %H:%M ET")


def _tehran_time(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TEHRAN).strftime("%H:%M")


def _dead_hours(live: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """UTC hours *inside* the symbol's own session that never contain a tick.

    Only the window between the first and the last active hour is examined, so a
    stock CFD that trades 13:30-20:00 UTC does not report 18 "dead hours".
    """
    if not live:
        return []
    counts = defaultdict(int)
    for row in live:
        for hour in row["hours"]:
            counts[hour] += 1
    total = len(live)
    active = [hour for hour in range(24) if counts[hour] / total >= 0.4]
    if not active:
        return []
    low, high = min(active), max(active)
    out = []
    for hour in range(low, high + 1):
        share = counts[hour] / total
        if share < 0.05:
            out.append({"utc_hour": hour, "coverage_pct": round(100 * share, 1)})
    return out


# ---------------------------------------------------------------------------
# Offset / DST verdict
# ---------------------------------------------------------------------------


def dst_verdict(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Use early-close days (13:00 ET) to test the fixed-offset assumption.

    ``exported_last = true_utc_last + (server_offset - 7200)``.
    A 13:00 ET close is 17:00 UTC in summer (EDT) and 18:00 UTC in winter (EST).
    If summer short days end at ~18:00 in the files, the exporter was 1h late.
    """
    rows = []
    for result in results:
        for short in result["short_days"]:
            day = date.fromisoformat(short["date"])
            if day.month not in (6, 7, 8, 9, 10, 11, 12):
                continue
            ts = datetime.fromisoformat(short["last_utc"]).timestamp()  # exported "UTC"
            et = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ET)
            # how far the exported timestamp sits from a 13:00 ET close
            minutes = et.hour * 60 + et.minute
            rows.append({
                "symbol": result["symbol"],
                "date": short["date"],
                "last_exported_utc": short["last_utc"],
                "last_exported_et": et.strftime("%H:%M"),
                "minutes_after_13et": minutes - 13 * 60,
                "eu_dst": eu_dst_active(day),
            })
    summer = [r for r in rows if r["eu_dst"]]
    winter = [r for r in rows if not r["eu_dst"]]
    verdict = "unknown"
    detail = "روز کوتاه کافی برای آزمون آفست پیدا نشد."
    if summer and winter:
        s = statistics.median([r["minutes_after_13et"] for r in summer])
        w = statistics.median([r["minutes_after_13et"] for r in winter])
        if abs(s - w) <= 15:
            verdict = "fixed"
            detail = (f"روزهای کوتاه تابستان و زمستان هر دو حدود {s:+.0f} دقیقه بعد از ۱۳:۰۰ ET "
                      f"بسته می‌شوند ⇒ آفست سرور ثابت است (UTC+2) و اکسپورت درست بوده.")
        else:
            verdict = "eet_dst"
            detail = (f"روزهای کوتاه تابستان {s:+.0f} دقیقه و زمستان {w:+.0f} دقیقه بعد از ۱۳:۰۰ ET "
                      f"بسته می‌شوند ⇒ سرور EET/EEST است و ردیف‌های تابستان یک ساعت دیرتر برچسب "
                      f"خورده‌اند؛ گزارش باید با تصحیح DST برچسب بزند.")
    elif summer or winter:
        verdict = "partial"
        detail = "فقط یک فصل روز کوتاه دارد؛ حکم قطعی نیست."
    return {"verdict": verdict, "detail": detail, "rows": rows}


# ---------------------------------------------------------------------------
# Persian markdown
# ---------------------------------------------------------------------------


def _table(header: list[str], rows: Iterable[list[str]]) -> str:
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join(["---"] * len(header)) + "|"]
    for row in rows:
        out.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(out)


def _fmt(n: float, digits: int = 0) -> str:
    if digits == 0:
        return f"{int(round(n)):,}"
    return f"{n:,.{digits}f}"


def render(results: list[dict[str, Any]], offset: dict[str, Any]) -> str:
    lines = [
        "# تشخیص داده — تیک واقعی MT5 (پیش از هر عدد معاملاتی)",
        "",
        "این گزارش فقط داده را می‌سنجد: پوشش، روزهای خالی، کیفیت ردیف و آفست زمانی. "
        "هیچ سود/زیانی اینجا گزارش نمی‌شود.",
        "",
        "## ۱) پوشش کلی هر نماد",
        "",
        _table(
            ["نماد", "اولین روز", "آخرین روز", "روز با داده", "روز خالی", "روز کاری خالی",
             "ردیف معتبر", "میانهٔ ردیف/روز", "میانهٔ طول روز (ساعت)"],
            [[r["symbol"], r["first_day"] or "—", r["last_day"] or "—",
              _fmt(r["quality"]["days_with_data"]), _fmt(r["quality"]["days_empty"]),
              _fmt(r["quality"]["zero_weekdays"]), _fmt(r["quality"]["rows"]),
              _fmt(r["quality"]["median_rows_per_live_day"]),
              f"{r['quality']['median_span_h']:.1f}"] for r in results],
        ),
        "",
        "## ۲) کیفیت ردیف‌ها",
        "",
        _table(
            ["نماد", "ردیف خام", "معتبر", "تکراری", "ask<bid", "bid≤0", "زمان نزولی", "JSON خراب"],
            [[r["symbol"], _fmt(r["quality"]["raw_rows"]), _fmt(r["quality"]["rows"]),
              _fmt(r["quality"]["dup"]), _fmt(r["quality"]["inverted"]),
              _fmt(r["quality"]["bad_price"]), _fmt(r["quality"]["nonmono"]),
              _fmt(r["quality"]["bad_json"])] for r in results],
        ),
        "",
    ]

    for idx, result in enumerate(results, 1):
        lines += [
            f"### ۳.{idx}) {result['symbol']} — ماه‌به‌ماه",
            "",
            _table(
                ["ماه", "روز با داده", "روز کاری", "روز کاری خالی", "ردیف",
                 "میانگین ردیف/روز", "میانگین ساعت/روز", "اولین تیک (UTC)", "آخرین تیک (UTC)"],
                [[m["month"], m["days_with_data"], m["trading_days"], m["zero_weekdays"],
                  _fmt(m["rows"]), _fmt(m["avg_rows_per_day"]), f"{m['avg_hours_per_day']:.1f}",
                  (m["first_utc"] or "—").replace("T", " ").replace("+00:00", ""),
                  (m["last_utc"] or "—").replace("T", " ").replace("+00:00", "")] for m in result["months"]],
            ),
            "",
        ]
        gaps = [z for z in result["zero_weekdays"] if not z["holiday"]]
        if gaps:
            by_month: dict[str, int] = defaultdict(int)
            for gap in gaps:
                by_month[gap["date"][:7]] += 1
            lines += [
                f"**{len(gaps)} روز کاری بدون هیچ تیک** (بدون تعطیلی رسمی): "
                + "، ".join(f"{k}: {v} روز" for k, v in sorted(by_month.items())),
                "",
            ]
        else:
            lines += ["همهٔ روزهای کاری، تیک دارند (روزهای خالی فقط تعطیلی/آخر هفته).", ""]
        for part in result.get("partial_days") or []:
            lines += [f"**روز ناقص (اکسپورت وسط روز):** {part['date']} — {part['rows']:,} ردیف، "
                      f"آخرین تیک {str(part['last_utc']).replace('T', ' ')[:19]} UTC. "
                      f"این روز در شمارش «روز کاری خالی» نیامده.", ""]
        if result["dead_hours"]:
            lines += ["**ساعت‌های UTC بدون پوشش:** " + "، ".join(
                f"{h['utc_hour']:02d}:00 ({h['coverage_pct']}%)" for h in result["dead_hours"]), ""]
        if result["short_days"]:
            lines += [
                "**روزهای کوتاه (تعطیلی نیم‌روز بازار آمریکا):**",
                "",
                _table(["تاریخ", "ردیف", "اولین تیک UTC", "آخرین تیک UTC", "آخرین تیک ET", "طول (ساعت)"],
                       [[s["date"], _fmt(s["rows"]),
                         (s["first_utc"] or "").replace("T", " ").replace("+00:00", ""),
                         (s["last_utc"] or "").replace("T", " ").replace("+00:00", ""),
                         (s["last_et"] or ""), f"{s['span_h']:.1f}"] for s in result["short_days"]]),
                "",
            ]

    lines += [
        "## ۴) آزمون آفست / DST (مهم برای ساعت‌بندی گزارش)",
        "",
        offset["detail"],
        "",
        f"حکم: `{offset['verdict']}`",
        "",
    ]
    if offset["rows"]:
        lines += [
            _table(["نماد", "تاریخ", "آخرین تیک (برچسب UTC فایل)", "به وقت ET", "دقیقه بعد از ۱۳:۰۰ ET", "EU DST"],
                   [[r["symbol"], r["date"], r["last_exported_utc"].replace("T", " ").replace("+00:00", ""),
                     r["last_exported_et"], f"{r['minutes_after_13et']:+.0f}",
                     "بله" if r["eu_dst"] else "خیر"] for r in offset["rows"][:14]]),
            "",
        ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", default="data_ticks")
    parser.add_argument("--symbols", nargs="+", default=["NAS100_i", "MICRON TECH CFD_i", "CRUDEF7_i"])
    parser.add_argument("--md", default="out/DATA-AUDIT-FA.md")
    parser.add_argument("--json", default="out/data_audit.json")
    args = parser.parse_args(argv)

    data_dir = Path(args.data_dir).expanduser()
    if not data_dir.is_dir():
        print(f"[ERROR] پوشهٔ داده نیست: {data_dir}", file=sys.stderr)
        return 2

    results = []
    for symbol in args.symbols:
        print(f"[AUDIT] {symbol} ...", file=sys.stderr, flush=True)
        results.append(audit_symbol(data_dir, symbol))
    offset = dst_verdict(results)

    payload = {"symbols": results, "offset": offset,
               "generated_utc": datetime.now(tz=timezone.utc).isoformat(timespec="seconds")}
    json_path = Path(args.json).expanduser()
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    text = render(results, offset)
    md_path = Path(args.md).expanduser()
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(text, encoding="utf-8")
    print(f"[INFO] {md_path}", file=sys.stderr)
    print(f"[INFO] {json_path}", file=sys.stderr)

    for result in results:
        q = result["quality"]
        print(f"{result['symbol']:22s} rows={q['rows']:>10,}  days={q['days_with_data']:>4}"
              f"  zero_weekdays={q['zero_weekdays']:>3}  first={result['first_day']}"
              f"  last={result['last_day']}", flush=True)
    print(f"offset verdict: {offset['verdict']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
