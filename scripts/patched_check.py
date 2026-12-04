#!/usr/bin/env python3
"""قاعده را روی روزهای واقعی، یکی‌یکی بردار و ببین چی می‌ماند.

    sh ./patched --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

چرا: `sessiongive` گفت ✓ روی آستانه ۱۰۰. ولی آن ✓ روی ۱ روز انتخاب شد و
روی ۱ روز امتحان شد. این اسکریپت همان قاعده را روی هر روز حذف می‌کند
(leave-one-day-out) و می‌گوید جواب به چند روز وابسته است.

این یک rule-of-thumb است، نه اثبات. با ۸ روز هیچ چیز اثبات نمی‌شود.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.1"
THRESHOLDS = (20, 30, 40, 50, 75, 100)


def num(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def pick(r, keys):
    for k in keys:
        if r.get(k) is not None:
            return r[k]
    return None


def load_days(logs: Path) -> dict[str, list[float]]:
    by_day: dict[str, list[tuple[float, float]]] = defaultdict(list)
    seen = set()
    for f in sorted(logs.glob("*trades*.jsonl")):
        for line in f.open(encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if not isinstance(r, dict) or r.get("event") not in (None, "TRADE_CLOSED"):
                continue
            c, sym = num(pick(r, ("closed_at",))), pick(r, ("symbol",))
            if not c or not sym:
                continue
            key = (str(sym), round(c, 3), round(num(pick(r, ("net_pnl_usd",))), 4))
            if key in seen:
                continue
            seen.add(key)
            day = datetime.fromtimestamp(c, tz=timezone.utc).strftime("%Y-%m-%d")
            by_day[day].append((c, num(pick(r, ("net_pnl_usd",)))))
    out = {}
    for d, rs in by_day.items():
        rs.sort()
        out[d] = [p for _, p in rs]
    return out


def stop_profit(pnls, x):
    """آستانه‌ی سود: به‌محض رسیدن به +x، بقیه‌ی روز را رها کن."""
    cur = 0.0
    for p in pnls:
        cur += p
        if cur >= x:
            return cur
    return cur


def stop_loss(pnls, x):
    """آستانه‌ی ضرر: به‌محض رسیدن به -x، بقیه‌ی روز را رها کن."""
    cur = 0.0
    for p in pnls:
        cur += p
        if cur <= -x:
            return cur
    return cur


def no_rule(pnls):
    return sum(pnls)


def evaluate(days, fn, x):
    return sum(fn(p, x) for p in days.values())


def base_of(days):
    return sum(no_rule(p) for p in days.values())


def short(d):
    return d[5:]


def main() -> int:
    ap = argparse.ArgumentParser(description="leave-one-day-out on the stop-for-today rule")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    args = ap.parse_args()

    days = load_days(args.logs_dir)
    keys = sorted(days)
    if len(keys) < 5:
        print("روز کافی نیست.", file=sys.stderr)
        return 2
    base = base_of(days)

    print("=" * 80)
    print(f"PATCHED  —  قاعده به چند روز وابسته است؟   [v{SCRIPT_VERSION}]")
    print("=" * 80)
    print(f"  {len(keys)} روز، {sum(len(v) for v in days.values())} معامله، پایه {base:+.2f}")
    print()

    rows = []
    for fn, label in ((stop_profit, "سقف سود"), (stop_loss, "سقف ضرر")):
        print("=" * 80)
        print(f"  {label}: «وقتی سود روز به X رسید، امروز بس کن»"
              if fn is stop_profit else
              f"  {label}: «وقتی ضرر روز به -X رسید، امروز بس کن»")
        print("=" * 80)
        print(f"  {'X':>5s} {'تفاوت':>9s} {'نجات/هزینه':>13s} {'روز فعال':>9s} {'LOO':>6s}")
        print("  " + "-" * 48)
        for x in THRESHOLDS:
            delta = evaluate(days, fn, x) - base
            active = [d for d in keys if abs(fn(days[d], x) - no_rule(days[d])) > 1e-9]
            if not active:
                print(f"  {x:>5d} {delta:>+9.2f} {'—':>13s} {0:>9d}   —")
                continue
            # حذف هر روزِ فعال یکی‌یکی
            holds = 0
            for drop in active:
                sub = {d: v for d, v in days.items() if d != drop}
                d2 = evaluate(sub, fn, x) - base_of(sub)
                if d2 > 0:
                    holds += 1
            # سود/هزینه تفکیک‌شده: روی روزهای ضررده چقدر نجات داد، روی روزهای سودده چقدر خورد
            saved = cost = 0.0
            nsave = ncost = 0
            for d in keys:
                before = no_rule(days[d])
                after = fn(days[d], x)
                diff = after - before
                if abs(diff) < 1e-9:
                    continue
                if before < 0:
                    saved += diff; nsave += 1
                else:
                    cost += diff; ncost += 1
            cost_str = f"{saved:+.0f} / {cost:+.0f}"
            mark = "✓" if holds == len(active) else ("~" if holds else "✗")
            print(f"  {x:>5d} {delta:>+9.2f} {cost_str:>13s} {len(active):>9d}   "
                  f"{mark} {holds}/{len(active)}")
            rows.append((label, x, delta, len(active), holds))

    print()
    print("=" * 80)
    print("حکم")
    print("=" * 80)
    weak = [r for r in rows if r[3] <= 2]
    if weak:
        print("  ⚠ این آستانه‌ها به ۱ یا ۲ روز وابسته‌اند — قابل اعتماد نیستند:")
        for label, x, delta, n, _ in weak:
            print(f"      {label} {x}: تفاوت {delta:+.2f}، فقط {n} روز آن را ساختند")
        print()
    robust = [r for r in rows if r[3] >= 4 and r[4] == r[3]]
    if robust:
        print("  ✓ این آستانه‌ها روی ۴ روز یا بیشتر کار می‌کنند و با حذف")
        print("    هر یک از آن روزها هم کار می‌کنند:")
        for label, x, delta, n, _ in robust:
            print(f"      {label} {x}: تفاوت {delta:+.2f}، {n} روز")
    else:
        print("  ✗ هیچ آستانه‌ای نیست که روی ۴ روز یا بیشتر کار کند و با حذف")
        print("    هر یک از آن روزها هم پایدار بماند.")

    print()
    print("  ⓘ ۸ روز = ۸ مشاهده، و آن‌ها هم به هم وابسته‌اند (همان نمادها،")
    print("    همان رژیم بازار). این آزمون حدس را ضعیف می‌کند، ثابت نمی‌کند.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
