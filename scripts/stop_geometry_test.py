#!/usr/bin/env python3
"""STOP GEOMETRY TEST -- is a wide stop the reason the trade dies?

The peak report shows two populations, not one: 60 trades that never moved (median
peak 0.29 R, closed in 22 min) and 46 that travelled (median 2.4-7.6 R, closed in 60
min). The median stop is 1.6 ATR, but the 90th percentile is 3.2 ATR -- and at 3.2 ATR
the trail needs 7 ATR of favourable movement, which is not a move the tape makes in a
45-minute hold.

So the question is not "is the stop wide" in general, but whether the trades whose stop
was wide are the ones that lose. This splits the journal by stop width in ATR and prices
each band, with the same time-split + permutation gate used for symbols and hours.

Read-only. ORDERS=0. No checkout, no packages.

  python3 stop_geometry_test.py --logs-dir ~/trade-mcp-live/logs
  python3 stop_geometry_test.py --logs-dir ~/trade-mcp-live/logs --json
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from statistics import median
from typing import Any

SCRIPT_VERSION = "2026-12-04.2"
NEEDED_VERSION = "2026-12-04.2"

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
OPEN_KEYS = ("opened_at", "open_ts", "opened_ts", "entry_ts")

# Cut points chosen BEFORE looking at the money: they come from the engine's own config
# (sl_atr_mult), not from picking the best band afterwards.
BANDS = ((0.0, 1.0), (1.0, 2.0), (2.0, 3.0), (3.0, 99.0))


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


def blk(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if not n:
        return {"n": 0, "pnl": 0.0, "wr": None, "per_trade": None, "peak_r_med": None, "hold_med": None}
    pnl = sum(r["pnl"] for r in rows)
    return {
        "n": n,
        "pnl": round(pnl, 2),
        "wr": round(100.0 * sum(1 for r in rows if r["pnl"] > 0) / n, 1),
        "per_trade": round(pnl / n, 2),
        "peak_r_med": round(median([r["r"] for r in rows]), 2),
        "hold_med": round(median([r["hold"] for r in rows]) / 60.0, 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Does a wide stop predict the loss?")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--wide-atr", type=float, default=2.0, help="width treated as 'wide' for the split test")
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
            atr = num(pick(r, ATR_KEYS))
            entry = num(pick(r, ENTRY_KEYS))
            stop = num(pick(r, STOP_KEYS))
            risk = abs(entry - stop)
            if atr <= 0 or entry <= 0 or risk <= 0:
                continue
            peak = pick(r, PEAK_KEYS)
            rows.append(
                {
                    "symbol": str(r.get("symbol") or "?"),
                    "pnl": num(pick(r, PNL_KEYS)),
                    "reason": str(pick(r, REASON_KEYS) or "?"),
                    "risk": risk,
                    "atr": atr,
                    "units": risk / atr,
                    "clean_stop": pick(r, ("stop_initial",)) is not None,
                    "r": (num(peak) / risk) if peak is not None else None,
                    "hold": num(pick(r, HOLD_KEYS)),
                    "ts": num(pick(r, OPEN_KEYS)),
                }
            )

    # Rows journalled before the stop_initial fix carry a stop the trail had already
    # moved, so their risk denominator is wrong and their ATR band means nothing. They
    # are counted and reported, never silently mixed into the bands.
    clean = [r for r in rows if r.get("clean_stop")]
    legacy = [r for r in rows if not r.get("clean_stop")]
    if clean:
        rows = clean

    if len(rows) < 30:
        print(f"فقط {len(rows)} ردیف سالم (با stop_initial) و atr_at_entry معتبر.", file=sys.stderr)
        if legacy:
            print(
                f"  {len(legacy)} ردیف قدیمی کنار گذاشته شد — استاپشان توسط تریل جابه‌جا شده بود.",
                file=sys.stderr,
            )
        print("  برای تقسیم به ۳۰ ردیف سالم نیاز است. صبر کن تا با کد نو معامله بسته شود.", file=sys.stderr)
        return 2

    bands = []
    for lo, hi in BANDS:
        sub = [r for r in rows if lo <= r["units"] < hi]
        bands.append({"lo": lo, "hi": hi, **blk(sub)})

    # Time-split: find a threshold on the first half, measure it on the second.
    rows.sort(key=lambda r: r["ts"])
    mid = rows[len(rows) // 2]["ts"]
    h1 = [r for r in rows if r["ts"] < mid]
    h2 = [r for r in rows if r["ts"] >= mid]
    w = args.wide_atr
    wide1 = [r for r in h1 if r["units"] >= w]
    narrow1 = [r for r in h1 if r["units"] < w]

    # Permutation null: drop the same NUMBER of trades at random from half 2.
    rng = random.Random(20261204)
    p2 = sum(r["pnl"] for r in h2)
    k = len(wide1)
    null = []
    if 0 < k < len(h2):
        for _ in range(500):
            idx = rng.sample(range(len(h2)), k)
            keep = [r for i, r in enumerate(h2) if i not in set(idx)]
            null.append(sum(r["pnl"] for r in keep) - p2)
        null.sort()

    result = {
        "version": SCRIPT_VERSION,
        "rows": len(rows),
        "legacy_rows_excluded": len(legacy),
        "clean_rows_used": len(clean) if clean else len(rows),
        "units_median": round(median([r["units"] for r in rows]), 2),
        "bands": bands,
        "split": {
            "wide_atr": w,
            "half1_wide_n": len(wide1),
            "half1_wide_p" : blk(wide1),
            "half1_narrow": blk(narrow1),
            "half2_before": round(p2, 2),
            "half2_after_drop": round(sum(r["pnl"] for r in h2 if r["units"] < w), 2) if k else None,
            "null_mean": round(sum(null) / len(null), 2) if null else None,
            "null_p95": round(null[int(0.95 * len(null))], 2) if null else None,
        },
        "by_symbol": {
            s: blk([r for r in rows if r["symbol"] == s])
            for s in sorted({r["symbol"] for r in rows})
        },
    }

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    bar = "=" * 84
    print(bar)
    print(f"STOP GEOMETRY TEST  —  does a wide stop predict the loss?   [v{SCRIPT_VERSION}]")
    if SCRIPT_VERSION < NEEDED_VERSION:
        print()
        print(f"  ⚠ این نسخه {SCRIPT_VERSION} است، ولی برای جدا کردن ردیف‌های سالم")
        print(f"    به {NEEDED_VERSION} نیاز است. جدول زیر ردیف‌های کهنه را هم قاطی می‌کند.")
        print("    اول اسکریپت را به‌روز کن (curl -sSLo a.tgz ...).")
        return 2
    print(bar)
    print(f"  {result['rows']} معامله با atr_at_entry معتبر")
    if clean:
        print(f"  ردیف‌های سالم (با stop_initial): {len(clean)}   کنار گذاشته‌شده (قدیمی): {len(legacy)}")
        print("  ⇒ فقط ردیف‌های سالم تحلیل شدند؛ استاپ قدیمی‌ها توسط تریل جابه‌جا شده بود.")
    else:
        print(f"  ⚠ هیچ ردیفی stop_initial ندارد — همه‌ی این {len(rows)} ردیف قدیمی‌اند")
        print("    و استاپشان توسط تریل جابه‌جا شده. بازه‌های پهنای استاپ برای برنده‌ها بی‌معنی‌اند.")
        print("    صبر کن تا با کد نو معامله بسته شود، بعد دوباره اجرا کن.")
    print(f"  فاصله استاپ میانه: {result['units_median']} ATR")
    print()
    print(bar)
    print("به تفکیک پهنای استاپ")
    print(bar)
    print(f"  {'بازه (ATR)':14s} {'n':>4s} {'سود':>10s} {'برد':>7s} {'هر معامله':>10s} {'peak میانه':>11s} {'مدت':>8s}")
    print("  " + "-" * 70)
    for b in bands:
        if not b["n"]:
            print(f"  {b['lo']:.1f}–{b['hi']:.1f}       0      —")
            continue
        print(
            f"  {b['lo']:.1f}–{b['hi']:.1f}   {b['n']:5d} {b['pnl']:+10.2f} {b['wr']:6.1f}% "
            f"{b['per_trade']:+10.2f} {str(b['peak_r_med']):>11s} {str(b['hold_med']):>8s}"
        )

    sp = result["split"]
    print()
    print(bar)
    print(f"آزمون: معامله‌های با استاپ ≥ {sp['wide_atr']} ATR را حذف کن")
    print(bar)
    hw, hn = sp["half1_wide_p"], sp["half1_narrow"]
    print(f"  نیمه اول — پهن (≥{sp['wide_atr']} ATR) : {hw['n']:3d} معامله  {hw['pnl']:+9.2f}  برد {hw['wr']}%")
    print(f"  نیمه اول — باریک               : {hn['n']:3d} معامله  {hn['pnl']:+9.2f}  برد {hn['wr']}%")
    print()
    print(f"  نیمه دوم قبل   : {sp['half2_before']:+9.2f}")
    if sp["half2_after_drop"] is not None:
        delta = sp["half2_after_drop"] - sp["half2_before"]
        print(f"  نیمه دوم بعد   : {sp['half2_after_drop']:+9.2f}   (تفاوت {delta:+.2f})")
        print(f"  حذف تصادفی همان تعداد: میانگین {sp['null_mean']:+.2f}، p95 {sp['null_p95']:+.2f}")
        print()
        if sp["null_p95"] is not None and delta > sp["null_p95"]:
            print("  ★ بهتر از ۹۵٪ حذف‌های تصادفی ⇒ پهنای استاپ واقعاً اثر دارد")
        else:
            print("  ~ داخل بازه‌ی تصادفی ⇒ پهنای استاپ تفاوت معناداری نمی‌سازد")

    print()
    print(bar)
    print("به تفکیک نماد (استاپ میانه)")
    print(bar)
    print(f"  {'نماد':26s} {'n':>4s} {'سود':>10s} {'برد':>7s} {'peak میانه':>11s}")
    for s, b in result["by_symbol"].items():
        if not b["n"]:
            continue
        print(f"  {s[:26]:26s} {b['n']:4d} {b['pnl']:+10.2f} {b['wr']:6.1f}% {str(b['peak_r_med']):>11s}")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
