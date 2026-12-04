#!/usr/bin/env python3
"""آیا راننده بعد از باخت، همان معامله را دوباره می‌گیرد؟

    python3 ./scripts/reentry_anatomy.py --logs-dir ~/trade-mcp-live/logs

فقط می‌خواند. ORDERS=0.

مشاهده: USDJPY ۵ معامله و −۴.۸۸ هر کدام؛ AUDJPY ۶ معامله و −۵.۱۶ هر کدام.
هر کدام تقریباً یک 1R کامل. این یعنی دوباره و دوباره همان ورود، نه
معامله‌های مستقل.

این اسکریپت دو چیز را می‌سنجد:
  ۱) بعد از یک باخت، چقدر طول می‌کشد تا همان نماد دوباره معامله شود؟
  ۲) آن معامله‌ی بعدی چطور می‌شود، در مقایسه با وقتی که بعد از باخت صبر می‌شود؟

اگر «بلافاصله دوباره» بدتر از «بعد از صبر» باشد، یک قاعده‌ی واقعی داری.
اگر نه، این فقط بخت بد یک روز بوده.

صادقانه: تعداد کم است. اسکریپت خودش می‌گوید چه چیزی قابل قضاوت است.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from math import comb
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.1"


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


def load(logs: Path) -> list[dict]:
    rows = []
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
            o = num(pick(r, ("opened_at",)))
            c = num(pick(r, ("closed_at",)))
            pnl = pick(r, ("net_pnl_usd",))
            sym = pick(r, ("symbol",))
            if not sym or not o or not c or pnl is None:
                continue
            rows.append({
                "symbol": str(sym),
                "opened": o, "closed": c, "pnl": num(pnl),
                "reason": str(pick(r, ("exit_reason",)) or "?"),
                "side": str(pick(r, ("side",)) or "?").lower(),
                "clean": pick(r, ("stop_initial",)) is not None,
            })
    rows.sort(key=lambda r: r["closed"])
    return rows


def fisher(a, b, c, d):
    n1, n2 = a + b, c + d
    N, K = n1 + n2, a + c
    if N == 0 or K == 0:
        return 1.0
    ph = lambda x: comb(n1, x) * comb(n2, K - x) / comb(N, K)
    obs = ph(a)
    lo, hi = max(0, K - n2), min(K, n1)
    return sum(ph(x) for x in range(lo, hi + 1) if ph(x) <= obs + 1e-12)


def main() -> int:
    ap = argparse.ArgumentParser(description="re-entry after a loss (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--window-min", type=float, default=30.0,
                    help="تا چند دقیقه بعد از بستن، «دوباره» حساب شود")
    args = ap.parse_args()

    rows = load(args.logs_dir)
    if not rows:
        print("هیچ ردیف معامله‌ای پیدا نشد.", file=sys.stderr)
        return 2

    by_sym: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_sym[r["symbol"]].append(r)

    print("=" * 80)
    print(f"RE-ENTRY ANATOMY  —  بعد از باخت، دوباره همان معامله؟   [v{SCRIPT_VERSION}]")
    print("=" * 80)
    print(f"  {len(rows)} معامله روی {len(by_sym)} نماد")
    print(f"  پنجره‌ی «دوباره»: {args.window_min:.0f} دقیقه")

    # ── ۱) زنجیره‌های باخت پشت سر هم ──
    print()
    print("=" * 80)
    print("۱) پشت سر هم، روی یک نماد")
    print("=" * 80)
    print(f"  {'نماد':14s} {'معامله':>7s} {'سود':>9s} {'باخت پشت‌هم':>13s} {'بلندترین':>9s}")
    print("  " + "-" * 58)
    streak_info = []
    for sym, rs in sorted(by_sym.items(), key=lambda kv: -len(kv[1])):
        cur = best = 0
        for r in rs:
            if r["pnl"] < 0:
                cur += 1
                best = max(best, cur)
            else:
                cur = 0
        streak_info.append((sym, len(rs), round(sum(r["pnl"] for r in rs), 2), best))
    for sym, n, pnl, best in streak_info:
        print(f"  {sym:14s} {n:>7d} {pnl:>+9.2f} {'':>13s} {best:>9d}")

    # ── ۲) بعد از باخت: چقدر سریع دوباره؟ ──
    gaps = []
    for sym, rs in by_sym.items():
        for i in range(len(rs) - 1):
            if rs[i]["pnl"] < 0:
                gap = (rs[i + 1]["opened"] - rs[i]["closed"]) / 60.0
                if gap >= 0:
                    gaps.append((sym, gap, rs[i + 1]["pnl"]))
    if not gaps:
        print()
        print("  هیچ موردی از «باخت و بعد معامله‌ی بعدی روی همان نماد» نیست.")
        return 0

    gaps.sort(key=lambda x: x[1])
    print()
    print("=" * 80)
    print("۲) بعد از باخت، معامله‌ی بعدی روی همان نماد")
    print("=" * 80)
    print(f"  میانه‌ی فاصله: {statistics.median(g[1] for g in gaps):.1f} دقیقه  ({len(gaps)} مورد)")
    fast = [g for g in gaps if g[1] <= args.window_min]
    slow = [g for g in gaps if g[1] > args.window_min]
    print(f"  سریع (≤{args.window_min:.0f} دقیقه): {len(fast)} مورد")
    print(f"  کند  (>{args.window_min:.0f} دقیقه): {len(slow)} مورد")

    def blk(items):
        if not items:
            return None
        return {
            "n": len(items),
            "win": sum(1 for g in items if g[2] > 0),
            "pnl": round(sum(g[2] for g in items), 2),
        }

    fa, sl = blk(fast), blk(slow)
    for label, b in (("سریع", fa), ("کند", sl)):
        if b:
            print(f"    {label}: {b['n']} معامله، {b['win']} برد ({100.0*b['win']/b['n']:.0f}%)، "
                  f"{b['pnl']:+.2f} دلار")

    if fa and sl and fa["n"] >= 5 and sl["n"] >= 5:
        pv = fisher(fa["win"], fa["n"]-fa["win"], sl["win"], sl["n"]-sl["win"])
        print()
        print(f"  آزمون برد: p = {pv:.3f}")
        if pv < 0.05:
            print("  ✓ تفاوت معنادار — «دوباره سریع» واقعاً بدتر است.")
        else:
            print("  ~ معنادار نیست. با این تعداد، «دوباره سریع بد است» ثابت نشد.")
    else:
        print()
        print("  ⓘ یکی از دو دسته کمتر از ۵ مورد دارد — قابل مقایسه نیست.")

    # ── ۳) زنجیره‌ی باخت: هزینه‌اش چقدر است ──
    print()
    print("=" * 80)
    print("۳) هزینه‌ی زنجیره — اگر بلندترین رشته‌ها را می‌بریدیم")
    print("=" * 80)
    worst = max(streak_info, key=lambda x: x[3]) if streak_info else None
    if worst:
        sym, n, pnl, best = worst
        print(f"  بلندترین رشته: {sym} با {best} باخت پشت سر هم")
        print(f"  کل آن نماد: {pnl:+.2f} دلار روی {n} معامله")
    total_neg = sum(p for _, _, p, _ in streak_info if p < 0)
    print(f"  نمادهای منفی: {sum(1 for _,_,p,_ in streak_info if p<0)} از {len(streak_info)}"
          f"   جمع {total_neg:+.2f} دلار")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
