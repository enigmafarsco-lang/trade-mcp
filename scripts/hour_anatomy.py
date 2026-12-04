#!/usr/bin/env python3
"""HOUR ANATOMY -- are some UTC hours systematically bad, for every symbol at once?

Dropping symbols failed the walk-forward test. An hour rule is a different animal: it
does not remove a symbol, it removes a time slice that every symbol shares, so it keeps
all 20+ symbols in the book and cannot overfit to one name.

Read-only. ORDERS=0. No checkout, no packages.

  python3 hour_anatomy.py --logs-dir ~/trade-mcp-live/logs
  python3 hour_anatomy.py --logs-dir ~/trade-mcp-live/logs --json
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any

SCRIPT_VERSION = "2026-12-04.1"

PNL_KEYS = ("net_pnl_usd", "pnl_usd", "pnl", "profit")
OPEN_KEYS = ("opened_at", "open_ts", "opened_ts", "entry_ts")
CLOSE_KEYS = ("closed_at", "close_ts", "closed_ts", "exit_ts")
SYMBOL_KEYS = ("symbol", "sym")
REASON_KEYS = ("exit_reason", "close_reason", "reason")
HOLD_KEYS = ("hold_seconds", "hold_sec")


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


def bucket(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    pnl = round(sum(r["pnl"] for r in rows), 2)
    wins = sum(1 for r in rows if r["pnl"] > 0)
    return {
        "n": n,
        "pnl": pnl,
        "winrate": round(100.0 * wins / n, 1) if n else None,
        "per_trade": round(pnl / n, 2) if n else None,
        "hold_med_min": round(median([r["hold"] for r in rows]) / 60.0, 1) if rows else None,
        "symbols": len({r["symbol"] for r in rows}),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="P&L by UTC hour, with a time-split test.")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--min-trades", type=int, default=4, help="hours thinner than this are shown but not judged")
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
            op = num(pick(r, OPEN_KEYS))
            cl = num(pick(r, CLOSE_KEYS))
            sym = str(pick(r, SYMBOL_KEYS) or "")
            if op <= 0 or not sym:
                continue
            hold = num(pick(r, HOLD_KEYS)) or max(0.0, cl - op)
            rows.append(
                {
                    "symbol": sym,
                    "pnl": num(pick(r, PNL_KEYS)),
                    "reason": str(pick(r, REASON_KEYS) or "?"),
                    "hold": hold,
                    "ts": op,
                    "hour": datetime.fromtimestamp(op, timezone.utc).hour,
                }
            )
    if len(rows) < 60:
        print(f"فقط {len(rows)} معامله با زمان ورود. برای تقسیم ساعتی کافی نیست.", file=sys.stderr)
        return 2

    by_hour = {h: bucket([r for r in rows if r["hour"] == h]) for h in range(24)}

    # Time-split: rank hours on the first half only, test on the second half.
    rows.sort(key=lambda r: r["ts"])
    mid = rows[len(rows) // 2]["ts"]
    h1 = [r for r in rows if r["ts"] < mid]
    h2 = [r for r in rows if r["ts"] >= mid]
    rank1 = sorted(
        {r["hour"] for r in h1},
        key=lambda h: sum(x["pnl"] for x in h1 if x["hour"] == h),
    )

    rng = random.Random(20261204)
    p2 = sum(r["pnl"] for r in h2)
    hours2 = sorted({r["hour"] for r in h2})
    sweeps = []
    for k in (2, 4, 6, 8):
        if k >= len(hours2):
            continue
        drop = set(rank1[:k])
        kept = [r for r in h2 if r["hour"] not in drop]
        delta = round(sum(r["pnl"] for r in kept) - p2, 2)
        null = sorted(
            sum(r["pnl"] for r in h2 if r["hour"] not in set(rng.sample(hours2, k))) - p2
            for _ in range(400)
        )
        from math import comb

        sweeps.append(
            {
                "dropped_hours": k,
                "names": sorted(drop),
                "delta": delta,
                "kept_pct": round(100.0 * len(kept) / len(h2), 1) if h2 else None,
                "null_mean": round(sum(null) / len(null), 2),
                "null_p95": round(null[int(0.95 * len(null))], 2),
                "combos": comb(len(hours2), k),
            }
        )

    # How concentrated is the loss? Top-3 bad hours as a share of the total.
    total = sum(r["pnl"] for r in rows)
    worst3 = sorted(by_hour.items(), key=lambda kv: kv[1]["pnl"])[:3]
    worst3_pnl = sum(b["pnl"] for _, b in worst3)

    result = {
        "version": SCRIPT_VERSION,
        "trades": len(rows),
        "net": round(total, 2),
        "by_hour": {str(h): b for h, b in by_hour.items() if b["n"]},
        "worst3": [{"hour": h, **b} for h, b in worst3],
        "worst3_share": round(100.0 * worst3_pnl / total, 1) if total else None,
        "sweeps": sweeps,
        "half1": bucket(h1),
        "half2": bucket(h2),
    }

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    bar = "=" * 88
    print(bar)
    print(f"HOUR ANATOMY  —  which UTC hours lose money?   [v{SCRIPT_VERSION}]")
    print(bar)
    print(f"  {len(rows)} معامله، {total:+.2f}   (نیمه اول {result['half1']['pnl']:+.2f} / نیمه دوم {result['half2']['pnl']:+.2f})")
    print()
    print(f"  {'ساعت UTC':>9s} {'تهران':>7s} {'n':>5s} {'سود':>10s} {'برد':>7s} {'هر معامله':>10s} {'مدت':>7s} {'نماد':>5s}")
    print("  " + "-" * 70)
    for h in range(24):
        b = by_hour[h]
        if not b["n"]:
            continue
        teh = (h + 3) % 24 + 0  # IRST = UTC+3:30; hour-only approximation
        wr = f"{b['winrate']}%" if b["winrate"] is not None else "-"
        mark = "  ←" if b["pnl"] < 0 and b["n"] >= args.min_trades else ""
        thin = " (کم)" if b["n"] < args.min_trades else ""
        print(
            f"  {h:9d} {teh:6d}h {b['n']:5d} {b['pnl']:+10.2f} {wr:>7s} "
            f"{b['per_trade']:+10.2f} {b['hold_med_min']:6.1f}د {b['symbols']:5d}{thin}{mark}"
        )
    print()
    print(bar)
    print("آزمون: بدترین ساعات نیمه اول را در نیمه دوم حذف کن")
    print(bar)
    print(f"  {'حذف':>4s} {'تفاوت':>10s} {'مانده':>8s} {'تصادفی میانگین':>15s} {'p95':>9s} {'حکم':>10s}")
    print("  " + "-" * 62)
    for s in sweeps:
        if s["combos"] < 200:
            verdict = f"{s['combos']} ترکیب"
        elif s["delta"] > s["null_p95"]:
            verdict = "★ بهتر"
        else:
            verdict = "داخل نویز"
        print(
            f"  {s['dropped_hours']:4d} {s['delta']:+10.2f} {s['kept_pct']:7.1f}% "
            f"{s['null_mean']:+15.2f} {s['null_p95']:+9.2f} {verdict:>10s}"
        )
    print()
    w3 = result["worst3"]
    if w3:
        print(f"  سه ساعت بدتر: {[x['hour'] for x in w3]}  جمع {sum(x['pnl'] for x in w3):+.2f}  "
              f"({result['worst3_share']}% از خالص)")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
