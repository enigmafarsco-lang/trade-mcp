#!/usr/bin/env python3
"""بهترین نماد از میان ۱۹ تا: لبه است یا برنده‌ی قرعه‌کشی؟

    sh ./edgecheck --logs-dir ~/trade-mcp-live/logs --exclude AUDJPY_i US30_i USDJPY_i GBPJPY_i EURJPY_i DJCJPC_i

فقط می‌خواند. ORDERS=0.

مسئله: از ۱۵ نماد، دو تا در هر دو نیمه سودده بودند. ولی ما **۱۹ نماد را
نگاه کردیم و بهترین را برداشتیم**. با ۱۹ قرعه، یکی برنده می‌شود حتی اگر
همه‌شان صفر باشند.

این اسکریپت همان کار را می‌کند: برچسب نمادها را هزاران بار قاطی می‌کند
و می‌بیند «بهترین نماد» به‌طور تصادفی چقدر بزرگ می‌شود. اگر بهترین نماد
واقعی از آن توزیع بیرون بزند، لبه است. اگر نه، برنده‌ی قرعه است.

توجه: قاطی کردن برچسب‌ها، وابستگی زمانی داخل هر نماد را حفظ می‌کند
(معامله‌های یک نماد با هم جابه‌جا می‌شوند). این درست است — چون
سؤال «آیا این نماد خوب است» است، نه «آیا این معامله خوب است».
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.1"
TRIALS = 5000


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


def load(logs: Path, drop: set[str]):
    by_sym = defaultdict(list)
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
            if str(sym) in drop:
                continue
            key = (str(sym), round(c, 3), round(num(pick(r, ("net_pnl_usd",))), 4))
            if key in seen:
                continue
            seen.add(key)
            by_sym[str(sym)].append(num(pick(r, ("net_pnl_usd",))))
    return dict(by_sym)


def max_mean(sizes: list[int], pool: list[float], rng: random.Random) -> tuple[float, float]:
    """برچسب‌ها را قاطی کن: چند تا از معامله‌ها به هر نماد می‌رسد."""
    shuffled = pool[:]
    rng.shuffle(shuffled)
    i = 0
    best_tot, best_mean = -1e18, -1e18
    for n in sizes:
        chunk = shuffled[i:i + n]
        i += n
        if not chunk:
            continue
        t = sum(chunk)
        m = t / len(chunk)
        if t > best_tot:
            best_tot = t
        if m > best_mean:
            best_mean = m
    return best_tot, best_mean


def main() -> int:
    ap = argparse.ArgumentParser(description="best-of-N symbol edge test (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--exclude", nargs="*", default=[])
    ap.add_argument("--trials", type=int, default=TRIALS)
    args = ap.parse_args()

    by_sym = load(args.logs_dir, set(args.exclude))
    if len(by_sym) < 4:
        print("نماد کافی نیست.", file=sys.stderr)
        return 2

    syms = sorted(by_sym, key=lambda s: -sum(by_sym[s]))
    pool = [p for s in by_sym for p in by_sym[s]]
    total = sum(pool)

    print("=" * 84)
    print(f"EDGECHECK  —  بهترین از میان {len(syms)} نماد: لبه یا قرعه؟  [v{SCRIPT_VERSION}]")
    print("=" * 84)
    print(f"  {len(pool)} معامله، {len(syms)} نماد، جمع {total:+.2f}")
    print()
    print(f"  {'نماد':24s} {'معامله':>6s} {'جمع':>10s} {'میانگین':>10s}")
    print("  " + "-" * 56)
    for s in syms:
        v = by_sym[s]
        print(f"  {s:24s} {len(v):>6d} {sum(v):>+10.2f} {sum(v)/len(v):>+10.2f}")

    best = syms[0]
    best_v = by_sym[best]
    best_tot = sum(best_v)
    best_mean = best_tot / len(best_v)

    rng = random.Random(20261204)
    sizes = [len(by_sym[s]) for s in syms]
    null_tot, null_mean = [], []
    for _ in range(args.trials):
        t, m = max_mean(sizes, pool, rng)
        null_tot.append(t)
        null_mean.append(m)

    null_tot.sort()
    null_mean.sort()

    def pct_above(arr, v):
        import bisect
        return 1.0 - bisect.bisect_left(arr, v) / len(arr)

    p_tot = pct_above(null_tot, best_tot)
    p_mean = pct_above(null_mean, best_mean)
    p95_tot = null_tot[int(0.95 * len(null_tot))]
    p95_mean = null_mean[int(0.95 * len(null_mean))]

    print()
    print("=" * 84)
    print(f"  بهترین نماد: {best}")
    print("=" * 84)
    print(f"  جمع {best_tot:+.2f}  ({len(best_v)} معامله)، میانگین {best_mean:+.2f}")
    print()
    print(f"  اگر برچسب نمادها تصادفی بود، «بهترین از {len(syms)}» معمولاً چقدر می‌شد:")
    print(f"    میانه‌ی جمع:  {null_tot[len(null_tot)//2]:+.2f}")
    print(f"    ۹۵٪:          {p95_tot:+.2f}")
    print(f"    بیشترین در {args.trials} بار: {null_tot[-1]:+.2f}")
    print()
    print(f"  p(جمع)  = {p_tot:.4f}")
    print(f"  p(میانگین) = {p_mean:.4f}")
    print()
    if p_tot < 0.05:
        print(f"  ✓ {best} از توزیع بیرون زد. ولی:")
        print(f"    جمع {best_tot:+.2f} روی {total:+.2f} کل — یعنی باقی نمادها")
        print(f"    {total-best_tot:+.2f} ساختند. یک نماد کل دفتر را مثبت نمی‌کند.")
    else:
        print(f"  ✗ {best} از توزیع بیرون نزد. برنده‌ی قرعه است.")
        print(f"    با {len(syms)} نماد، یکی همیشه بالا می‌آید — حتی اگر همه صفر باشند.")

    # نیمه‌ها
    print()
    print("=" * 84)
    print("  و ثبات: همان نماد در نیمه‌ی دوم هم")
    print("=" * 84)
    print("  ⓘ این آزمون فقط روی مجموع است. نمادی که در یک نیمه ساخته")
    print("    و در نیمه‌ی دیگر پس داده، همان‌جا هم رد می‌شود.")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
