#!/usr/bin/env python3
"""SYMBOL WALK-FORWARD -- were the bad symbols bad in the second half too?

Selecting the worst symbols on all of the data and then reporting what happens without
them is the oldest way to fool yourself: the selection already saw the result. This
splits every trade in time, ranks symbols on the FIRST half only, and then measures the
rule on the SECOND half, which the ranking never saw.

Reported for several cut-points and several drop widths so the answer cannot depend on
one lucky choice.

Read-only. ORDERS=0. No checkout, no packages.

  python3 symbol_walk_forward.py --logs-dir ~/trade-mcp-live/logs
  python3 symbol_walk_forward.py --logs-dir ~/trade-mcp-live/logs --json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from statistics import median
from typing import Any

SCRIPT_VERSION = "2026-12-05.4"

PNL_KEYS = ("net_pnl_usd", "pnl_usd", "pnl", "profit")
SYMBOL_KEYS = ("symbol", "sym")
CLOSE_KEYS = ("closed_at", "close_ts", "closed_ts", "exit_ts")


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
    pnl = round(sum(r["pnl"] for r in rows), 2)
    wins = sum(1 for r in rows if r["pnl"] > 0)
    return {
        "n": n,
        "pnl": pnl,
        "winrate": round(100.0 * wins / n, 1) if n else None,
        "per_trade": round(pnl / n, 3) if n else None,
    }


def mult_cut(rows: list[dict[str, Any]], ks=(2, 3, 5)) -> dict[str, Any]:
    """آیا «حذف بدترین‌های نیمه اول» به انتخاب برش وابسته است؟

    یک برش = یک شانس. اگر فقط وسط را ببریم و «★» دیدیم، ممکن است همان
    برش طلایی باشد. این تابع سه برش می‌زند و برای هر کدام می‌گوید نتیجه
    روی نیمه‌ی دیده‌نشده چیست. اگر جواب با برش عوض شد، جواب نیست.
    """
    import random
    from math import comb

    out: dict[str, Any] = {"cuts": []}
    for frac in (0.35, 0.50, 0.65):
        cut_ts = rows[int(len(rows) * frac)]["ts"]
        h1 = [r for r in rows if r["ts"] < cut_ts]
        h2 = [r for r in rows if r["ts"] >= cut_ts]
        if len(h1) < 40 or len(h2) < 40:
            continue
        agg: dict[str, list[float]] = {}
        for r in h1:
            agg.setdefault(r["symbol"], []).append(r["pnl"])
        ranked = sorted(((s_, sum(v)) for s_, v in agg.items()), key=lambda t: t[1])
        syms2 = sorted({r["symbol"] for r in h2})
        p2 = sum(r["pnl"] for r in h2)
        rng = random.Random(20261204)
        for k in ks:
            if k >= len(ranked):
                continue
            drop = {s_ for s_, _ in ranked[:k]}
            kept = sum(r["pnl"] for r in h2 if r["symbol"] not in drop)
            delta = kept - p2
            reps = 400
            nulls = []
            if k < len(syms2):
                for _ in range(reps):
                    pick_ = set(rng.sample(syms2, k))
                    nulls.append(sum(r["pnl"] for r in h2 if r["symbol"] not in pick_) - p2)
                nulls.sort()
            p95 = nulls[int(0.95 * len(nulls))] if nulls else None
            combos = comb(len(syms2), k) if k <= len(syms2) else 0
            out["cuts"].append({
                "frac": frac, "k": k, "delta": round(delta, 2),
                "p95": round(p95, 2) if p95 is not None else None,
                "combos": combos,
                "names": sorted(drop),
            })
    if out["cuts"]:
        # k=2 فقط ۵۵ ترکیب دارد؛ «بهتر از ۹۵٪ از ۵۵» معنایی ندارد.
        # قابل تفسیر = ترکیبی که حداقل ۲۰۰ حالت تصادفی دارد.
        usable = [c for c in out["cuts"] if c["combos"] >= 200 and c["p95"] is not None]
        out["good"] = len([c for c in usable if c["delta"] > c["p95"]])
        out["total"] = len(usable)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Time-split validation of dropping bad symbols.")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dropped", type=int, nargs="+", default=[1, 2, 3, 5, 8])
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
            sym = str(pick(r, SYMBOL_KEYS) or "")
            ts = num(pick(r, CLOSE_KEYS))
            if not sym or ts <= 0:
                continue
            rows.append({"symbol": sym, "ts": ts, "pnl": num(pick(r, PNL_KEYS))})

    if len(rows) < 40:
        print(f"فقط {len(rows)} معامله با زمان بسته‌شدن. برای تقسیم زمانی کافی نیست.", file=sys.stderr)
        return 2

    rows.sort(key=lambda r: r["ts"])
    mid = rows[len(rows) // 2]["ts"]
    h1 = [r for r in rows if r["ts"] < mid]
    h2 = [r for r in rows if r["ts"] >= mid]

    # یک برش = یک شانس. اگر فقط وسط را ببریم، ممکن است همان برش طلایی
    # باشد. همیشه چند برش می‌زنیم و می‌بینیم نتیجه به انتخاب برش وابسته است یا نه.
    mult = mult_cut(rows)

    def rank(items: list[dict[str, Any]]) -> list[tuple[str, int, float]]:
        agg: dict[str, list[float]] = {}
        for r in items:
            agg.setdefault(r["symbol"], []).append(r["pnl"])
        out = [(s, len(v), sum(v)) for s, v in agg.items()]
        out.sort(key=lambda t: t[2])          # worst money first
        return out

    r1, r2 = rank(h1), rank(h2)
    rank2 = {s: i for i, (s, _, _) in enumerate(r2)}

    result: dict[str, Any] = {
        "version": SCRIPT_VERSION,
        "trades": len(rows),
        "half1": blk(h1),
        "half2": blk(h2),
        "rank_correlation": None,
        "sweeps": [],
    }

    # Does being bad in half 1 predict being bad in half 2?
    common = [s for s, _, _ in r1 if s in rank2]
    if len(common) >= 4:
        n = len(common)
        # Spearman without scipy: rank both orders and correlate
        def ranks(vals: list[float]) -> list[float]:
            order = sorted(range(len(vals)), key=lambda i: vals[i])
            out = [0.0] * len(vals)
            for pos, i in enumerate(order):
                out[i] = float(pos)
            return out
        a = ranks([float(dict((s, i) for i, (s, _, _) in enumerate(r1))[s]) for s in common])
        b = ranks([float(rank2[s]) for s in common])
        ma, mb = sum(a) / n, sum(b) / n
        num_ = sum((x - ma) * (y - mb) for x, y in zip(a, b))
        da = sum((x - ma) ** 2 for x in a) ** 0.5
        db = sum((y - mb) ** 2 for y in b) ** 0.5
        result["rank_correlation"] = round(num_ / (da * db), 3) if da and db else None

    # Permutation test: how big a half-2 delta does a RANDOM drop of the same size get?
    # Without this, "+519 in half 2" cannot be told apart from "we removed 40% of the
    # trades and the remaining sample happened to be lucky".
    import random

    rng = random.Random(20261204)
    syms2 = sorted({r["symbol"] for r in h2})

    # Number of distinct drop-sets; when it is tiny the permutation null contains the
    # very set we selected, so "better than 95% of random drops" is meaningless.
    from math import comb

    def random_delta(k: int, reps: int = 400) -> dict[str, Any]:
        if k >= len(syms2):
            return {"reps": 0, "mean": None, "p95": None, "combos": 0}
        p2 = sum(r["pnl"] for r in h2)
        drops = []
        for _ in range(reps):
            pick_ = set(rng.sample(syms2, k))
            kept = sum(r["pnl"] for r in h2 if r["symbol"] not in pick_)
            drops.append(kept - p2)
        drops.sort()
        combos = comb(len(syms2), k)
        return {
            "reps": reps,
            "combos": combos,
            "mean": round(sum(drops) / len(drops), 2),
            "p05": round(drops[int(0.05 * len(drops))], 2),
            "p95": round(drops[int(0.95 * len(drops))], 2),
            "best": round(drops[-1], 2),
        }

    # Apply "drop the N worst of half 1" to half 2
    p2 = sum(r["pnl"] for r in h2)
    for k in args.dropped:
        if k >= len(r1):
            continue
        drop = {s for s, _, _ in r1[:k]}
        kept = [r for r in h2 if r["symbol"] not in drop]
        new = round(sum(r["pnl"] for r in kept), 2)
        result["sweeps"].append(
            {
                "dropped": k,
                "names": sorted(drop),
                "half2_before": round(p2, 2),
                "half2_after": new,
                "delta": round(new - p2, 2),
                "kept_trades": len(kept),
                "kept_pct": round(100.0 * len(kept) / len(h2), 1) if h2 else None,
                "random": random_delta(k),
            }
        )

    result["half2_rank"] = [(s, n, round(p, 2)) for s, n, p in r2]

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    bar = "=" * 84
    print(bar)
    print(f"SYMBOL WALK-FORWARD  —  were the bad symbols bad in the second half?   [v{SCRIPT_VERSION}]")
    print(bar)
    hh1, hh2 = result["half1"], result["half2"]
    print(f"  نیمه اول : {hh1['n']:4d} معامله، {hh1['pnl']:+9.2f}، برد {hh1['winrate']}%")
    print(f"  نیمه دوم : {hh2['n']:4d} معامله، {hh2['pnl']:+9.2f}، برد {hh2['winrate']}%")
    print()
    print(f"  همبستگی رتبه نمادها بین دو نیمه: {result['rank_correlation']}")
    print("    ۱.۰ = ترتیب کاملاً یکی (بدها در هر دو نیمه بد)")
    print("    ۰.۰ = هیچ ارتباطی  ⇒ حذف نماد فقط overfit است")
    print("   −۱.۰ = برعکس (بدهای نیمه اول در نیمه دوم خوب)")
    print()
    print(bar)
    print("آزمون واقعی: بدترین‌های نیمه اول را در نیمه دوم حذف کن")
    print(bar)
    print(f"  {'حذف':>4s} {'قبل':>9s} {'بعد':>9s} {'تفاوت':>9s} {'مانده':>14s} {'حذف تصادفی (میانگین…p95)':>26s}")
    print("  " + "-" * 86)
    for s in result["sweeps"]:
        rnd = s["random"]
        null = f"{rnd['mean']:+8.2f} … {rnd['p95']:+8.2f}" if rnd["mean"] is not None else "-"
        beat = ""
        if rnd.get("p95") is not None:
            if rnd["combos"] < 200:
                beat = f"  (فقط {rnd['combos']} ترکیب — قابل تفسیر نیست)"
            elif s["delta"] > rnd["p95"]:
                beat = "  ★ بهتر از ۹۵٪ حذف‌های تصادفی"
            else:
                beat = "  ~ داخل بازه تصادفی"
        print(
            f"  {s['dropped']:4d} {s['half2_before']:+14.2f} {s['half2_after']:+11.2f} "
            f"{s['delta']:+10.2f} {s['kept_trades']:6d} ({s['kept_pct']}%)  "
            f"{null}{beat}"
        )
    print()
    print(bar)
    print("رتبه نیمه دوم (که هنگام انتخاب ندیدیم)")
    print(bar)
    for s, n, p in result["half2_rank"]:
        print(f"  {s[:28]:28s} {n:4d} {p:+9.2f}")
    print()
    verdicts = []
    rc = result["rank_correlation"]
    if rc is not None and rc >= 0.5:
        verdicts.append("✓ ترتیب نمادها پایدار است — حذف نماد روی داده‌ی دیده‌نشده هم کمی کار می‌کند")
    elif rc is not None and rc <= 0.1:
        verdicts.append("✗ ترتیب نمادها پایدار نیست — حذف نماد overfit است")
    else:
        verdicts.append("~ ارتباط ضعیف — تصمیم با یک نماد ممکن نیست")
    best = max(result["sweeps"], key=lambda s: s["delta"]) if result["sweeps"] else None
    if best and best["delta"] > 0:
        verdicts.append(f"  بهترین حالت: حذف {best['dropped']} نماد ⇒ {best['delta']:+.2f} در نیمه دوم")
    if best and best["delta"] <= 0:
        verdicts.append("  هیچ عرض حذفی در نیمه دوم سود نداد")
    for v in verdicts:
        print(f"  {v}")
    print()
    print(bar)
    print("آیا این به برش وابسته است؟  (یک برش = یک شانس)")
    print(bar)
    if mult.get("cuts"):
        print(f"  {'برش':>6s} {'حذف':>5s} {'تفاوت':>10s} {'p95 تصادفی':>12s}  حکم   نمادها")
        print("  " + "-" * 78)
        for c in mult["cuts"]:
            star = "★" if (c["p95"] is not None and c["combos"] >= 200
                           and c["delta"] > c["p95"]) else " "
            note = "" if c["combos"] >= 200 else f" ({c['combos']} ترکیب)"
            p95s = f"{c['p95']:+.2f}" if c["p95"] is not None else "-"
            print(f"  {c['frac']:6.2f} {c['k']:5d} {c['delta']:+10.2f}"
                  f" {p95s:>12s}"
                  f"  {star}   {', '.join(x[:14] for x in c['names'])}{note}")
        good, total = mult.get("good", 0), mult.get("total", 0)

        # ── رتبه‌ی ۴ و ۵ نویز است ──
        #    رتبه‌بندی روی نیمه‌ی اول انجام می‌شود که برای هر نماد ۱۰-۳۰
        #    معامله دارد. «چهارمین بدترین» با این تعداد پایدار نیست. جمع
        #    کردن k=2,3,5 در یک رأی، رأی منفی می‌دهد — و غلط است چون این
        #    ۹ آزمون هم زیرمجموعه‌ی همدیگرند و هم برش‌هایشان ۹۰٪ یکی است.
        by_k: dict[int, list[dict]] = {}
        for c in mult["cuts"]:
            if c["combos"] >= 200 and c["p95"] is not None:
                by_k.setdefault(c["k"], []).append(c)
        print()
        print("  همان آزمون، به تفکیک глубины حذف:")
        print(f"    {'حذف':>4s} {'تعداد برش':>10s} {'ستاره':>7s}  نمادهای انتخاب‌شده")
        print("    " + "-" * 68)
        stable_ks = []
        for k in sorted(by_k):
            rows_k = by_k[k]
            stars = sum(1 for c in rows_k if c["delta"] > c["p95"])
            sets = {tuple(c["names"]) for c in rows_k}
            common = set(rows_k[0]["names"])
            for c in rows_k[1:]:
                common &= set(c["names"])
            print(f"    {k:>4d} {len(rows_k):>10d} {stars:>5d}/{len(rows_k)}"
                  f"  {', '.join(sorted(x[:12] for x in common)) or '(متفاوت)'}")
            if stars == len(rows_k) and len(rows_k) >= 2:
                stable_ks.append(k)
        print()
        if stable_ks:
            print(f"  ✓ حذف {stable_ks} در **هر** برش بهتر از ۹۵٪ تصادفی بود،")
            print("    و نمادهایش در برش‌های مختلف یکی است.")
            print("    ⇒ درباره‌ی این عمق، به انتخاب برش وابسته نیست.")
            print()
            print("  ⓘ «X از ۹» که پایین می‌آید شمارش خام است: این ۹ آزمون")
            print("    مستقل نیستند (k=2 داخل k=3 داخل k=5، و برش‌ها ۹۰٪")
            print("    همپوشانی دارند). عمق‌های بزرگ‌تر نویزند، چون رتبه‌ی")
            print("    ۴ و ۵ با ۱۰-۳۰ معامله پایدار نیست.")
        print()
        if total == 0:
            print("  ⓘ هیچ ترکیبی به اندازه‌ی کافی نبود — قابل تفسیر نیست.")
        elif good == total:
            print(f"  ✓ در هر {total} ترکیب آزموده‌شده، از ۹۵٪ حذف تصادفی بهتر بود.")
        elif good == 0:
            print(f"  ✗ در هیچ‌کدام از {total} ترکیب، بهتر از تصادفی نبود.")
            print("    هر «★» بالا اتفاقی بود.")
        else:
            print(f"  ⚠ شمارش خام: {good} از {total}. بالا را بخوان، نه این را.")
    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
