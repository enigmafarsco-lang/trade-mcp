#!/usr/bin/env python3
"""STALE SYMBOLS -- which symbols sit frozen long enough to trip the freeze guard?

`NormalizedAllWeatherV5.on_tick` closes an open position with reason
`market_freeze_halt` when the symbol's quote has not changed for 300 seconds. That is
the right thing to do with a dead feed, but it is the wrong thing to do to a live
position: it converts "no change" into "close at whatever we last saw".

This measures, from the tick files the recorder already writes
(`logs/s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl`), how often each symbol actually goes
300s without a quote change -- and when that happens inside that symbol's local
session hours.

Read-only. ORDERS=0. Runs from a plain folder, no checkout, no packages.

  python3 stale_symbols.py --logs-dir ~/trade-mcp-live/logs
  python3 stale_symbols.py --logs-dir ~/trade-mcp-live/logs --freeze-sec 300
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any

SCRIPT_VERSION = "2026-12-04.2"

# The broker shuts every instrument for a while each UTC day, so the 00:00-01:59 UTC
# pins appear on ALL symbols including the ones that never trade above 0.2%. Counting
# them as "this symbol freezes" inflates the small symbols and hides the real ones.
DAILY_HALT_UTC_HOURS = (0, 1)


def bars(path: Path, *, freeze_sec: float) -> dict[str, Any] | None:
    """Longest run of identical quotes, and how often one reaches freeze_sec."""
    last: tuple[float, float] | None = None
    last_change = 0.0
    first = 0.0
    ts_last = 0.0
    n = 0
    stalls: list[float] = []
    crossing_hours: list[int] = []
    for line in path.read_text(errors="ignore").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        bid = float(row.get("bid") or 0.0)
        ask = float(row.get("ask") or 0.0)
        ts = float(row.get("ts") or row.get("now_ts") or row.get("epoch") or 0.0)
        if bid <= 0.0 or ask <= 0.0 or ts <= 0.0:
            continue
        n += 1
        q = (bid, ask)
        if last is None:
            last, last_change, first = q, ts, ts
        elif q == last:
            if (ts - last_change) >= freeze_sec:
                stalls.append(ts - last_change)
                crossing_hours.append(datetime.fromtimestamp(ts, timezone.utc).hour)
                last_change = ts          # count one stall, not one per tick
        else:
            last, last_change = q, ts
        ts_last = ts
    if n == 0:
        return None
    return {
        "ticks": n,
        "span_sec": round(ts_last - first, 1),
        "stalls": len(stalls),
        "stall_hours_utc": sorted(set(crossing_hours)),
        "stall_hours_live": sorted({h for h in crossing_hours if h not in DAILY_HALT_UTC_HOURS}),
        "stalls_live": sum(1 for h in crossing_hours if h not in DAILY_HALT_UTC_HOURS),
        "worst_stall_sec": round(max(stalls), 1) if stalls else 0.0,
        "median_stall_sec": round(median(stalls), 1) if stalls else 0.0,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Which symbols freeze long enough to trip the guard.")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--freeze-sec", type=float, default=300.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    files = sorted(args.logs_dir.glob("s1_ticks_*.jsonl"))
    if not files:
        print(f"هیچ فایل s1_ticks_*.jsonl در {args.logs_dir} نیست.", file=sys.stderr)
        print("راننده باید با --record اجرا شود تا این فایل‌ها ساخته شوند.", file=sys.stderr)
        return 2

    by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in files:
        # s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl
        parts = f.stem.split("_")
        sym = "_".join(parts[2:-1]) if len(parts) >= 4 else f.stem
        b = bars(f, freeze_sec=args.freeze_sec)
        if b:
            b["file"] = f.name
            by_symbol[sym].append(b)

    rows = []
    for sym, items in by_symbol.items():
        ticks = sum(i["ticks"] for i in items)
        stalls = sum(i["stalls"] for i in items)
        span = sum(i["span_sec"] for i in items)
        stalls_live = sum(i["stalls_live"] for i in items)
        frozen_frac = (stalls * args.freeze_sec / span) if span > 0 else 0.0
        rows.append(
            {
                "symbol": sym,
                "days": len(items),
                "ticks": ticks,
                "span_h": round(span / 3600.0, 2),
                "stalls": stalls,
                "stalls_live": stalls_live,
                "frozen_frac": round(frozen_frac, 3),
                "stalls_per_hour": round(stalls / (span / 3600.0), 3) if span > 0 else None,
                "worst_stall_sec": max(i["worst_stall_sec"] for i in items),
                "stall_hours_utc": sorted({h for i in items for h in i["stall_hours_utc"]}),
                "stall_hours_live": sorted({h for i in items for h in i["stall_hours_live"]}),
            }
        )
    rows.sort(key=lambda r: (-r["stalls"], r["symbol"]))

    if args.json:
        print(json.dumps({"version": SCRIPT_VERSION, "freeze_sec": args.freeze_sec, "symbols": rows}, indent=2, ensure_ascii=False))
        return 0

    bar = "=" * 88
    print(bar)
    print(f"STALE SYMBOLS  —  who sits {args.freeze_sec:.0f}s without a quote change?   [v{SCRIPT_VERSION}]")
    print(bar)
    print(f"  {'نماد':22s} {'تیک/س':>7s} {'یخ‌زدگی':>8s} {'سهم زمان':>9s} {'بدترین':>8s} {'ساعت زنده':>22s}")
    print("  " + "-" * 82)
    for r in rows:
        worst = f"{r['worst_stall_sec']:.0f}s"
        frac = f"{100.0 * r['frozen_frac']:.1f}%"
        hrs = r["stall_hours_live"]
        hstr = ",".join(str(h) for h in hrs[:7]) + ("…" if len(hrs) > 7 else "")
        flag = "  ★" if r["frozen_frac"] >= 0.20 else ""
        print(
            f"  {r['symbol'][:22]:22s} {r['ticks'] / max(r['span_h'], 1e-9):7.0f} "
            f"{r['stalls']:8d} {frac:>9s} {worst:>8s} {hstr:>22s}{flag}"
        )
    print()
    print("  «سهم زمان» = حداقل سهمی از دوره که قیمت ثابت بوده،")
    print("  با فرض ۳۰۰ ثانیه برای هر دوره. واقعیت بیشتر است، نه کمتر.")
    print(f"  ساعت‌های ۰۰ و ۰۱ UTC (وقفه روزانه بروکر) از ستون «ساعت زنده» حذف شده‌اند.")
    print()
    total = sum(r["stalls"] for r in rows)
    hot = [r for r in rows if r["frozen_frac"] >= 0.20]
    dead = [r for r in rows if r["frozen_frac"] >= 0.50]
    print(f"  کل دوره‌های یخ‌زدگی: {total}")
    if hot:
        print()
        print(f"  ★ {len(hot)} نماد بیش از ۲۰٪ زمان یخ‌زده‌اند ({len(dead)} نماد بیش از ۵۰٪):")
        for r in hot:
            print(f"    {r['symbol'][:24]:24s} {100.0*r['frozen_frac']:5.1f}%  ساعت‌های زنده: {r['stall_hours_live'][:8]}")
        print()
        print("  این‌ها همان نمادهایی هستند که با پوزیشن باز، guard آن‌ها را")
        print("  با market_freeze_halt می‌بندد. تا وقتی یخ‌زده‌اند، ورود ممنوع.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
