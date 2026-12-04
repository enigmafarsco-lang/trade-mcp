#!/usr/bin/env python3
"""PEAK CEILING -- why does the favourable excursion never reach 2.2 R?

The ledger is blunt: winners have a median peak of 2.30 R, losers 0.28 R, and the trail
only arms at 2.2 ATR. So the whole outcome is decided by whether the trade travels.

Three mechanical candidates, all measurable from the journal and the engine config:

  1. HOLD     -- the trade is closed by max_hold_bars before it can travel
  2. TARGET   -- the exit distance is so far that 2.2 R needs a move the tape never gives
  3. STOP     -- the stop is so wide that one R is bigger than the tape's typical swing

Read-only. ORDERS=0. No checkout.

  python3 peak_ceiling.py --logs-dir ~/trade-mcp-live/logs
  python3 peak_ceiling.py --logs-dir ~/trade-mcp-live/logs --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from statistics import median
from typing import Any

SCRIPT_VERSION = "2026-12-04.1"

PNL_KEYS = ("net_pnl_usd", "pnl_usd", "pnl", "profit")
ENTRY_KEYS = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
# `stop_initial` is the stop as placed. `stop_at_entry` is the stop as it stood
# at close, which the breakeven lock and the trail have already moved -- using it
# as the risk denominator inflates every winner's R multiple.
STOP_KEYS = ("stop_initial", "stop_at_entry", "stop_final", "stop", "sl")
PEAK_KEYS = ("peak_favorable",)
ATR_KEYS = ("atr_at_entry", "atr")
HOLD_KEYS = ("hold_seconds", "hold_sec")
REASON_KEYS = ("exit_reason", "close_reason", "reason")
SIDE_KEYS = ("side", "direction")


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


def q(vals: list[float], frac: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    return round(s[min(len(s) - 1, int(frac * len(s)))], 3)


def main() -> int:
    ap = argparse.ArgumentParser(description="Why the peak never reaches the trail arm.")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-hold-bars", type=int, default=36, help="M5CandleTrendConfig default")
    ap.add_argument("--bar-sec", type=int, default=300)
    ap.add_argument("--trail-arm-atr", type=float, default=2.2)
    args = ap.parse_args()

    rows: list[dict[str, Any]] = []
    for f in sorted(args.logs_dir.glob("*trades*.jsonl")):
        for line in f.read_text(errors="ignore").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not isinstance(r, dict):
                continue
            peak = pick(r, PEAK_KEYS)
            if peak is None:
                continue
            entry = num(pick(r, ENTRY_KEYS))
            stop = num(pick(r, STOP_KEYS))
            risk = abs(entry - stop)
            if entry <= 0 or risk <= 0:
                continue
            rows.append(
                {
                    "symbol": str(r.get("symbol") or "?"),
                    "pnl": num(pick(r, PNL_KEYS)),
                    "risk": risk,
                    "peak_px": num(peak),
                    "r": num(peak) / risk,
                    "atr": num(pick(r, ATR_KEYS)),
                    "hold": num(pick(r, HOLD_KEYS)),
                    "reason": str(pick(r, REASON_KEYS) or "?"),
                    "side": str(pick(r, SIDE_KEYS) or ""),
                }
            )

    if not rows:
        print("هیچ ردیفی با peak_favorable و استاپ معتبر نیست.", file=sys.stderr)
        return 2

    hold_cap = args.max_hold_bars * args.bar_sec
    rs = [r["r"] for r in rows]
    at_limit = [r for r in rows if r["hold"] >= 0.98 * hold_cap]
    atr_rows = [r for r in rows if r["atr"] > 0]
    stop_in_atr = [r["risk"] / r["atr"] for r in atr_rows]

    # How far would price have to travel, in ATR, for the trail to arm?
    need_atr = [args.trail_arm_atr * r["risk"] / r["atr"] for r in atr_rows]
    reached = [r for r in rows if r["r"] >= args.trail_arm_atr]

    result = {
        "version": SCRIPT_VERSION,
        "n": len(rows),
        "r_peak": {
            "median": q(rs, 0.5),
            "p75": q(rs, 0.75),
            "p90": q(rs, 0.90),
            "max": round(max(rs), 2),
            "share_reaching_trail": round(100.0 * len(reached) / len(rows), 1),
        },
        "hold": {
            "median_min": round(median([r["hold"] for r in rows]) / 60.0, 1),
            "cap_min": round(hold_cap / 60.0, 1),
            "at_cap": len(at_limit),
            "at_cap_pct": round(100.0 * len(at_limit) / len(rows), 1),
            "at_cap_median_r": q([r["r"] for r in at_limit], 0.5),
            "at_cap_pnl": round(sum(r["pnl"] for r in at_limit), 2),
        },
        "stop_geometry": {
            "rows": len(atr_rows),
            "stop_atr_median": q(stop_in_atr, 0.5),
            "stop_atr_p90": q(stop_in_atr, 0.9),
            "need_atr_median": q(need_atr, 0.5),
            "need_atr_p90": q(need_atr, 0.9),
        },
        "by_reason": {
            why: {
                "n": sum(1 for r in rows if r["reason"] == why),
                "pnl": round(sum(r["pnl"] for r in rows if r["reason"] == why), 2),
                "hold_med_min": round(
                    median([r["hold"] for r in rows if r["reason"] == why]) / 60.0, 1
                )
                if any(r["reason"] == why for r in rows)
                else None,
                "r_med": q([r["r"] for r in rows if r["reason"] == why], 0.5),
            }
            for why in sorted({r["reason"] for r in rows})
        },
    }

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    bar = "=" * 82
    print(bar)
    print(f"PEAK CEILING  —  why the favourable excursion never reaches the trail   [v{SCRIPT_VERSION}]")
    print(bar)
    rp = result["r_peak"]
    print(f"  {result['n']} معامله با peak و استاپ معتبر")
    print()
    print(bar)
    print("۱) peak چقدر بود")
    print(bar)
    print(f"  میانه          : {rp['median']} R")
    print(f"  ۷۵٪            : {rp['p75']} R")
    print(f"  ۹۰٪            : {rp['p90']} R")
    print(f"  بیشترین        : {rp['max']} R")
    print(f"  رسید به {args.trail_arm_atr} R : {rp['share_reaching_trail']}%  ← فقط این‌ها تریل را فعال می‌کنند")

    h = result["hold"]
    print()
    print(bar)
    print("۲) آیا معامله قبل از حرکت بسته شد؟")
    print(bar)
    print(f"  سقف نگه‌داری (max_hold_bars) : {h['cap_min']} دقیقه")
    print(f"  میانه نگه‌داری              : {h['median_min']} دقیقه")
    print(f"  بسته‌شده در سقف             : {h['at_cap']}  ({h['at_cap_pct']}%)")
    print(f"  peak میانه در این‌ها        : {h['at_cap_median_r']} R")
    print(f"  سود این‌ها                  : {h['at_cap_pnl']:+.2f}")

    g = result["stop_geometry"]
    print()
    print(bar)
    print("۳) هندسه‌ی استاپ — چرا ۲.۲ ATR دور است")
    print(bar)
    if g["rows"]:
        print(f"  ردیف با ATR                : {g['rows']}")
        print(f"  فاصله استاپ به ATR (میانه)  : {g['stop_atr_median']} ATR")
        print(f"  برای فعال‌شدن تریل لازم است  : {g['need_atr_median']} ATR حرکت")
        print(f"  (p90: استاپ {g['stop_atr_p90']} ATR ⇒ لازم {g['need_atr_p90']} ATR)")
    else:
        print("  هیچ ردیفی atr_at_entry ندارد — این بخش نیاز به داده‌ی جدید دارد")

    print()
    print(bar)
    print("۴) به تفکیک دلیل خروج")
    print(bar)
    print(f"  {'دلیل':24s} {'n':>5s} {'سود':>10s} {'peak میانه':>11s} {'مدت':>9s}")
    print("  " + "-" * 62)
    for why, b in result["by_reason"].items():
        print(f"  {why[:24]:24s} {b['n']:5d} {b['pnl']:+10.2f} {str(b['r_med']):>11s} {str(b['hold_med_min']):>9s}")

    print()
    print(bar)
    print("حکم")
    print(bar)
    if rp["share_reaching_trail"] < 15:
        print(f"  ✗ فقط {rp['share_reaching_trail']}% به {args.trail_arm_atr} R رسیدند.")
        print("    تریل عملاً برای اکثر معامله‌ها وجود ندارد.")
    if h["at_cap_pct"] >= 20:
        print(f"  ✗ {h['at_cap_pct']}% در سقف زمانی بسته شدند با peak میانه {h['at_cap_median_r']} R.")
        print("    این‌ها قبل از حرکت تمام شدند ⇒ سقف زمانی خیلی کوتاه است.")
    if g["rows"] and g["need_atr_median"] and g["need_atr_median"] > 3.0:
        print(f"  ✗ برای فعال‌شدن تریل {g['need_atr_median']} ATR حرکت لازم است.")
        print("    استاپ خیلی پهن است نسبت به نوسان ⇒ ۲.۲ ATR یک حرکت بزرگ است.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
