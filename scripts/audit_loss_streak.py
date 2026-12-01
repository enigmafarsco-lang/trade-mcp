#!/usr/bin/env python3
"""LOSS-STREAK circuit-breaker audit — the one 12-01-shaped lever left untried.

The 12-01 tape: five hard SL stops inside ~65 minutes, all BUY, in two symbols,
before the morning was over. The impulse family and the hour filter both failed
the user's own data; the BE/trail sweep helps overall but HURTS 12-01 itself for
gold. This script asks the remaining question, post-hoc, with zero engine changes:

    If, per symbol per day, after N consecutive LOSING closed trades the engine had
    STOOD ASIDE for C minutes, what would that day have looked like?

Rules (labelled honestly as post-hoc / hindsight — NOT causal by itself):
  * walks the replayed trades of each UTC day in opened_at order;
  * consecutive loss = net_pnl_usd < 0 (a "blocked" trade is NOT entered, so it does
    not count toward the streak);
  * after N consecutive losses, blocks every NEW entry for C minutes;
  * resets at day boundaries;
  * reports, per symbol and day: how many trades would have been blocked and what
    Σ P&L they carried (negative = money you would NOT have lost).

Outputs a per-day table and week/month totals + a sensitivity pass at (N, 2N).
Only if this is clearly net-positive on his days (including the 11-27 gold trend day)
should it be wired into the engine (default-OFF) and validated walk-forward; it is
NOT deployed, and this script changes nothing live.

Usage (on the user's machine):
    PYTHONPATH=src python3 scripts/audit_loss_streak.py \\
        --logs-dir /media/joshua/SATA500/Trade/trade-mcp/logs ~/trade-mcp-live/logs
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_m1_slope_examples import discover, replay_symbol  # noqa: E402


def streak_pass(trades, after_streak: int, cooldown_min: float):
    """Returns (blocked_list, n_blocked, sum_blocked_pnl)."""
    day_groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        day = datetime.fromtimestamp(float(t.get("opened_at") or 0.0), tz=timezone.utc).strftime("%Y-%m-%d")
        day_groups[day].append(t)

    blocked_all = []
    for day, seq in sorted(day_groups.items()):
        losses_in_row = 0
        block_until = 0.0
        for t in sorted(seq, key=lambda x: float(x.get("opened_at") or 0.0)):
            ts = float(t.get("opened_at") or 0.0)
            if ts < block_until:
                t = dict(t)
                t["_blocked_on"] = day
                blocked_all.append(t)
                continue
            if float(t.get("net_pnl_usd") or 0.0) < 0.0:
                losses_in_row += 1
                if losses_in_row >= after_streak:
                    block_until = ts + cooldown_min * 60.0
            else:
                losses_in_row = 0
    s = sum(float(t.get("net_pnl_usd") or 0.0) for t in blocked_all)
    return blocked_all, len(blocked_all), s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="+", default=[str(ROOT / "logs")])
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i", "US30_i", "NAS100_i"])
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--after-streak", type=int, default=2)
    ap.add_argument("--cooldown-min", type=float, default=120.0)
    args = ap.parse_args()

    logs = [Path(d) for d in args.logs_dir]
    for after_streak, cooldown_min in ((args.after_streak, args.cooldown_min),
                                       (args.after_streak, 2 * args.cooldown_min),
                                       (args.after_streak * 2 - 1, args.cooldown_min)):
        print(f"\n########## پس از {after_streak} باخت متوالی → ایستادن به‌مدت {cooldown_min:.0f} دقیقه ##########")
        grand_blocked, grand_sum, grand_base = [], 0.0, 0.0
        for symbol in args.symbols:
            files = discover(logs, symbol)
            if not files:
                print(f"{symbol}: فایلی نیست\n")
                continue
            res = replay_symbol(symbol, files, "S_OLD", args.risk_mult)
            per_day_pnl = defaultdict(float)
            for t in res["trades"]:
                d = datetime.fromtimestamp(float(t.get("opened_at") or 0.0), tz=timezone.utc).strftime("%Y-%m-%d")
                per_day_pnl[d] += float(t.get("net_pnl_usd") or 0.0)
            blocked, n_blocked, sum_blocked = streak_pass(res["trades"], after_streak, cooldown_min)
            by_day = defaultdict(float)
            cnt_day = defaultdict(int)
            for t in blocked:
                d = t["_blocked_on"]
                by_day[d] += float(t.get("net_pnl_usd") or 0.0)
                cnt_day[d] += 1
            print(f"--- {symbol} (S_OLD baseline) ---")
            for d in sorted(set(per_day_pnl) | set(by_day)):
                base = per_day_pnl.get(d, 0.0)
                b, nb = by_day.get(d, 0.0), cnt_day.get(d, 0)
                print(f"  {d}  base {base:+8.2f}$  blocked n={nb:d} Σ{b:+8.2f}$  → صرفنظر از ورود {(-b):+.2f}$")
            print(f"  {symbol}: بلاک {n_blocked} معامله، مجموع P&L بلاک‌شده {sum_blocked:+.2f}$ "
                  f"(مثبت = جلوگیری از ضرر) base total {res['total']:+.2f}$")
            grand_blocked += blocked; grand_sum += sum_blocked; grand_base += float(res["total"])
        print(f"### همهٔ نمادها: بلاک {len(grand_blocked)} معامله، مجموع {grand_sum:+.2f}$ "
              f"→ تقریب صرفه/هزینه در برابر baseline {grand_base:+.2f}$")
        blocked_wins = sum(float(t.get('net_pnl_usd') or 0.0) for t in grand_blocked if float(t.get('net_pnl_usd') or 0.0) > 0.0)
        print(f"### از آن میان بردهای ازدست‌رفته: {blocked_wins:+.2f}$  (اگر زیاد است، این قانون برنده‌ها را هم می‌کشد)")

    print("\nتوجه‌ها: post-hoc/hindsight است؛ قانون فقط وقتی ارزش بررسی engine-ای دارد که net مثبت باشد "
          "و روزهای قوی (مثل طلای ۱۱-۲۷) را ناقص نکند؛ هیچ چیزی deploy نمی‌شود.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
