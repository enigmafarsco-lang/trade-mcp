#!/usr/bin/env python3
"""FROZEN TRADES -- were the losing trades opened or closed while the quote was stuck?

`stale_symbols.py` proves a symbol spends most of its clock with an unchanged quote.
That is a property of the feed. This script connects it to the money: for every closed
trade it looks up the symbol's own tick file and measures what the quote was doing
around the open, around the close, and for how long it had already been stuck.

Read-only. ORDERS=0. No checkout, no packages.

  python3 frozen_trades.py --logs-dir ~/trade-mcp-live/logs
  python3 frozen_trades.py --logs-dir ~/trade-mcp-live/logs --window 300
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

SCRIPT_VERSION = "2026-12-04.1"
DAILY_HALT_UTC_HOURS = (0, 1)

ENTRY_KEYS = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
PNL_KEYS = ("net_pnl_usd", "pnl_usd", "pnl", "profit")
SYMBOL_KEYS = ("symbol", "sym")
OPEN_KEYS = ("opened_at", "open_ts", "opened_ts", "entry_ts")
CLOSE_KEYS = ("closed_at", "close_ts", "closed_ts", "exit_ts")
REASON_KEYS = ("exit_reason", "close_reason", "reason")


def pick(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if row.get(k) is not None:
            return row[k]
    return None


def num(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def safe_sym(symbol: str) -> str:
    return "".join(c if (c.isalnum() or c in ("_", "-")) else "_" for c in symbol)


def load_ticks(logs: Path, symbol: str) -> list[tuple[float, float, float]]:
    """(ts, bid, ask) sorted, from every daily file for that symbol."""
    out: list[tuple[float, float, float]] = []
    for f in logs.glob(f"s1_ticks_{safe_sym(symbol)}_*.jsonl"):
        for line in f.read_text(errors="ignore").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            ts = num(r.get("ts"))
            bid = num(r.get("bid"))
            ask = num(r.get("ask"))
            if ts > 0 and bid > 0 and ask > 0:
                out.append((ts, bid, ask))
    out.sort()
    return out


def state_at(ticks: list[tuple[float, float, float]], ts: float) -> dict[str, Any] | None:
    """How long the quote had been unchanged at `ts`, and whether it moved after."""
    lo, hi = 0, len(ticks) - 1
    idx = -1
    while lo <= hi:
        mid = (lo + hi) // 2
        if ticks[mid][0] <= ts:
            idx = mid
            lo = mid + 1
        else:
            hi = mid - 1
    if idx < 0:
        return None
    q = (ticks[idx][1], ticks[idx][2])
    stuck_for = 0.0
    j = idx
    while j > 0 and (ticks[j - 1][1], ticks[j - 1][2]) == q:
        j -= 1
    stuck_for = ticks[idx][0] - ticks[j][0]
    moved_after = None
    for k in range(idx + 1, min(idx + 400, len(ticks))):
        if (ticks[k][1], ticks[k][2]) != q:
            moved_after = ticks[k][0] - ticks[idx][0]
            break
    return {"stuck_for": stuck_for, "moved_after": moved_after, "hour": datetime.fromtimestamp(ts, timezone.utc).hour}


def main() -> int:
    ap = argparse.ArgumentParser(description="Did losing trades happen on a frozen quote?")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--frozen-sec", type=float, default=300.0)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    trades: list[dict[str, Any]] = []
    for f in sorted(args.logs_dir.glob("*trades*.jsonl")):
        for line in f.read_text(errors="ignore").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                trades.append(r)
    if not trades:
        print(f"هیچ ردیف معامله‌ای در {args.logs_dir} نیست.", file=sys.stderr)
        return 2

    syms = {str(pick(t, SYMBOL_KEYS) or "") for t in trades}
    cache = {s: load_ticks(args.logs_dir, s) for s in syms if s}
    have = {s: c for s, c in cache.items() if c}
    print(f"  نماد با فایل تیک: {len(have)} از {len(syms)}", file=sys.stderr)

    rows: list[dict[str, Any]] = []
    for t in trades:
        sym = str(pick(t, SYMBOL_KEYS) or "")
        ticks = have.get(sym)
        if not ticks:
            continue
        op = num(pick(t, OPEN_KEYS))
        cl = num(pick(t, CLOSE_KEYS))
        if op <= 0 or cl <= 0:
            continue
        s_open = state_at(ticks, op)
        s_close = state_at(ticks, cl)
        if s_open is None or s_close is None:
            continue
        pnl = num(pick(t, PNL_KEYS))
        rows.append(
            {
                "symbol": sym,
                "pnl": pnl,
                "reason": str(pick(t, REASON_KEYS) or "?"),
                "hold_sec": round(cl - op, 1),
                "stuck_at_open": round(s_open["stuck_for"], 1),
                "stuck_at_close": round(s_close["stuck_for"], 1),
                "open_hour": s_open["hour"],
                "close_hour": s_close["hour"],
                "frozen_open": s_open["stuck_for"] >= args.frozen_sec,
                "frozen_close": s_close["stuck_for"] >= args.frozen_sec,
                "at_halt": s_open["hour"] in DAILY_HALT_UTC_HOURS or s_close["hour"] in DAILY_HALT_UTC_HOURS,
            }
        )

    if not rows:
        print("  هیچ معامله‌ای با فایل تیک جفت نشد.", file=sys.stderr)
        print("  یعنی فایل‌های تیک فقط از امروز هستند و معامله‌های قدیمی تیک ندارند.", file=sys.stderr)
        return 2

    def blk(items: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "n": len(items),
            "pnl": round(sum(i["pnl"] for i in items), 2),
            "wr": round(100.0 * sum(1 for i in items if i["pnl"] > 0) / len(items), 1) if items else None,
            "hold_med_min": round(median([i["hold_sec"] for i in items]) / 60.0, 1) if items else None,
        }

    hi = [r for r in rows if r["frozen_open"] or r["frozen_close"] or r["at_halt"]]
    lo = [r for r in rows if not (r["frozen_open"] or r["frozen_close"] or r["at_halt"])]
    result = {
        "version": SCRIPT_VERSION,
        "matched": len(rows),
        "frozen_or_halt": blk(hi),
        "clean": blk(lo),
        "by_symbol": {
            s: blk([r for r in rows if r["symbol"] == s])
            for s in sorted({r["symbol"] for r in rows})
        },
    }

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    bar = "=" * 78
    print(bar)
    print(f"FROZEN TRADES  —  was the quote stuck at the open or the close?   [v{SCRIPT_VERSION}]")
    print(bar)
    print(f"  معامله‌های جفت‌شده با تیک: {len(rows)}")
    print()
    print(f"  {'گروه':28s} {'n':>5s} {'سود':>10s} {'برد':>7s} {'مدت (دقیقه)':>12s}")
    print("  " + "-" * 66)
    for label, b in (("یخ‌زده یا وقفه", result["frozen_or_halt"]), ("تمیز", result["clean"])):
        wr = f"{b['wr']}%" if b["wr"] is not None else "-"
        print(f"  {label:28s} {b['n']:5d} {b['pnl']:+10.2f} {wr:>7s} {b['hold_med_min']:>12}")
    print()
    print("  «یخ‌زده» = قیمت در لحظه ورود یا خروج ≥ ۳۰۰ ثانیه ثابت بوده.")
    print("  «وقفه»   = ورود یا خروج در ساعت ۰۰ یا ۰۱ UTC (توقف روزانه بروکر).")
    print()
    if result["by_symbol"]:
        print(bar)
        print("به تفکیک نماد")
        print(bar)
        print(f"  {'نماد':26s} {'n':>5s} {'سود':>10s} {'برد':>7s}")
        for s, b in sorted(result["by_symbol"].items(), key=lambda kv: kv[1]["pnl"]):
            wr = f"{b['wr']}%" if b["wr"] is not None else "-"
            print(f"  {s[:26]:26s} {b['n']:5d} {b['pnl']:+10.2f} {wr:>7s}")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
