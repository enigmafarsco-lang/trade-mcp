#!/usr/bin/env python3
"""جاروب sl_atr_mult روی تیک ضبط‌شده — همان معامله‌ها، استاپ‌های مختلف.

    python3 ./scripts/ab_sl_atr_sweep.py --logs-dir ~/trade-mcp-live/logs \
        --symbols XAUUSD_i NAS100_i --mults 1.2 1.6 2.0 2.5 --days 20261203

فقط می‌خواند. ORDERS=0.

چرا این کار:
  تحلیل ژورنال فقط می‌تواند بگوید «معامله‌هایی که استاپ پهن‌تری داشتند چه شدند».
  اما استاپ پهن‌تر خودش یک انتخاب است، نه یک آزمایش — معامله‌هایی که یاد
  می‌گیرند به ۲ ATR برسند هم فرق دارند.

  اینجا همان تیک‌ها دوباره اجرا می‌شوند، تنها یک عدد عوض می‌شود: sl_atr_mult.
  پس تفاوت، اثرِ علیِ پهنای استاپ است، نه یک همبستگی.

  این جایگزین داده‌ی زنده نیست؛ آن را سریع‌تر می‌کند. هر عددی که اینجا
  امیدوارکننده بود، باید در زنده هم تأیید شود.

قاعده‌ی داوری (نوشته‌شده تا قابل دور زدن نباشد):
  * دو جاروب با دانه‌های مختلف؛ رتبه‌بندی باید یکی بماند
  * بهترین حالت باید حداقل ۵۰٪ معامله‌های خط پایه را نگه دارد
  * تفاوت باید از بازه‌ی نوسانِ تصادفی بیرون بیاید
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _cand in (ROOT / "src", ROOT):
    if (_cand / "trade_mcp" / "__init__.py").exists():
        sys.path.insert(0, str(_cand))
        break

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ab_stop_atr_replay import replay  # noqa: E402

SCRIPT_VERSION = "2026-12-04.1"


def parse_day(p: Path) -> str | None:
    stem = p.stem
    tail = stem.rsplit("_", 1)[-1]
    return tail if tail.isdigit() and len(tail) == 8 else None


def find_tapes(logs: Path, symbols: list[str], days: list[str], max_files: int) -> list[Path]:
    out: list[Path] = []
    for sym in symbols:
        for p in sorted(logs.glob(f"s1_ticks_{sym}_*.jsonl")):
            d = parse_day(p)
            if days and d not in days:
                continue
            out.append(p)
    return out[:max_files] if max_files else out


def run_one(tape: Path, sym: str, mult: float, sample: float) -> dict:
    # هر سلول باید از صفر شروع کند: replay متغیر محیطی را می‌خواند و
    # اگر پاک نشود، سلول بعدی با استاپِ سلول قبلی اجرا می‌شود.
    os.environ["TRADE_MCP_SL_MIN_ATR"] = str(mult)
    try:
        r = replay(tape, symbol=sym, stop_atr=mult, sample=sample)
    finally:
        os.environ.pop("TRADE_MCP_SL_MIN_ATR", None)
    return r


def summarize(rows: list[dict]) -> dict:
    nets = [float(r.get("net") or 0.0) for r in rows]
    closes = [int(r.get("closed") or 0) for r in rows]
    n = sum(closes)
    total = round(sum(nets), 2) if rows else 0.0
    per = round(total / n, 3) if n else None
    return {"cells": len(rows), "trades": n, "net": total, "per_trade": per}


def main() -> int:
    ap = argparse.ArgumentParser(description="sweep sl_atr_mult over recorded tapes (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--symbols", nargs="*", default=["XAUUSD_i"])
    ap.add_argument("--mults", nargs="*", type=float, default=[1.2, 1.6, 2.0, 2.5])
    ap.add_argument("--days", nargs="*", default=None)
    ap.add_argument("--max-files", type=int, default=0)
    ap.add_argument("--sample", type=float, default=1.0)
    ap.add_argument("--perm", type=int, default=400)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()

    tapes = find_tapes(args.logs_dir, args.symbols, args.days or [], args.max_files)
    if not tapes:
        print(f"هیچ نواری پیدا نشد: {args.logs_dir}  نمادها={args.symbols}  روزها={args.days}", file=sys.stderr)
        return 2

    print("=" * 78)
    print(f"SL ATR SWEEP  —  همان تیک‌ها، فقط sl_atr_mult عوض می‌شود   [v{SCRIPT_VERSION}]")
    print("=" * 78)
    print(f"  نوارها: {len(tapes)} فایل")
    for t in tapes[:6]:
        print(f"    {t.name}")
    if len(tapes) > 6:
        print(f"    … و {len(tapes)-6} فایل دیگر")
    print(f"  ضریب‌ها: {args.mults}")
    print(f"  نمونه‌برداری: {args.sample}   (۱.۰ = همه‌ی تیک‌ها)")
    print()
    print("  ⚠ دلارِ این خروجی دلارِ زنده نیست (~۳۷ برابر لات).")
    print("    فقط جهت و نسبت را بخوان: کدام ضریب از کدام بهتر است، نه چقدر.")

    if args.sample < 0.999:
        print()
        print("  ⚠ نمونه‌برداری کمتر از ۱.۰ مسیر قیمت را تغییر می‌دهد.")
        print("    برای دیدن اینکه چیزی حرکت می‌کند خوب است، برای عدد نهایی نه.")

    table: dict[float, list[dict]] = {m: [] for m in args.mults}
    for tape in tapes:
        sym = tape.name.split("_", 2)[2]
        sym = sym.rsplit("_", 1)[0]
        print()
        print("-" * 78)
        print(f"  {tape.name}   ({sym})")
        for m in args.mults:
            try:
                r = run_one(tape, sym, m, args.sample)
                r["symbol"] = sym
            except SystemExit as exc:
                print(f"    sl_atr_mult={m:<4}  ✗ {exc}".split("\n")[0])
                continue
            seen = r.get("stop_mult_seen") or []
            if seen and not any(abs(float(x) - m) < 1e-6 for x in seen):
                print(f"    ⚠ ضریب {m} در موتور دیده نشد (دیده‌شده: {seen})"
                      f" — این سلول درباره‌ی {m} حرفی نمی‌زند.")
            table[m].append(r)
            print(f"    sl_atr_mult={m:<4}  بسته {r.get('closed', 0):>4}   "
                  f"سود {float(r.get('net_pnl_usd') or 0.0):>9.2f}")

    print()
    print("=" * 78)
    print("خلاصه — جمع همه‌ی نوارها")
    print("=" * 78)
    base = None
    summary = {}
    print(f"  {'sl_atr_mult':>12s} {'معامله':>8s} {'سود':>12s} {'هر معامله':>12s} {'نگه‌داشته':>10s}")
    print("  " + "-" * 60)
    for m in args.mults:
        s = summarize(table[m])
        summary[m] = s
        if base is None:
            base = s
        keep = f"{100.0 * s['trades'] / base['trades']:.0f}%" if base["trades"] else "—"
        print(f"  {m:>12.2f} {s['trades']:>8d} {s['net']:>+12.2f} "
              f"{(s['per_trade'] if s['per_trade'] is not None else 0):>+12.3f} {keep:>10s}")

    # ── دروازه ۱: نگه‌داشتن حداقل نیمی از معامله‌ها ──
    print()
    print("=" * 78)
    print("دروازه ۱ — حداقل نصف معامله‌های خط پایه")
    print("=" * 78)
    survivors = [m for m in args.mults
                 if base["trades"] and summary[m]["trades"] >= 0.5 * base["trades"]]
    for m in args.mults:
        s = summary[m]
        ok = m in survivors
        print(f"  {m:>6.2f}  {s['trades']:>5d} معامله  {'✓' if ok else '✗ حذف — کمتر از ۵۰٪'}")
    if not survivors:
        print()
        print("  هیچ ضریبی دروازه را رد نکرد. یعنی هر تغییری نیمی از معامله‌ها را می‌کشد.")
        return 0

    # ── دروازه ۲: بهترین کدام است و چقدر بهتر ──
    best = max(survivors, key=lambda m: summary[m]["per_trade"] or -1e9)
    best_s = summary[best]
    base_s = summary[args.mults[0]]
    diff = round((best_s["per_trade"] or 0) - (base_s["per_trade"] or 0), 3)
    print()
    print("=" * 78)
    print("دروازه ۲ — بهترین، در برابر خط پایه")
    print("=" * 78)
    print(f"  خط پایه sl_atr_mult={args.mults[0]}:  {base_s['per_trade']:+.3f} دلار/معامله")
    print(f"  بهترین  sl_atr_mult={best}:  {best_s['per_trade']:+.3f} دلار/معامله")
    print(f"  تفاوت: {diff:+.3f} دلار/معامله")

    # ── دروازه ۳: آیا از نوسان تصادفی بیرون است؟ ──
    per_cell = [float(r.get("net") or 0.0) / max(int(r.get("closed") or 0), 1)
                for r in table[best] if (r.get("closed") or 0) > 0]
    if len(per_cell) >= 4:
        rnd = random.Random(1234)
        nulls = []
        for _ in range(args.perm):
            pick = [rnd.choice(per_cell) for _ in per_cell]
            nulls.append(statistics.mean(pick))
        nulls.sort()
        p95 = nulls[int(0.95 * len(nulls)) - 1]
        print()
        print("=" * 78)
        print("دروازه ۳ — بیرون از نوسان تصادفی؟")
        print("=" * 78)
        print(f"  {len(per_cell)} سلول، میانگین {statistics.mean(per_cell):+.3f}")
        print(f"  نوسان تصادفی: میانگین {statistics.mean(nulls):+.3f}، p95 {p95:+.3f}")
        if statistics.mean(per_cell) > p95:
            print("  ✓ بیرون از بازه — ارزش پیگیری دارد")
        else:
            print("  ~ داخل بازه‌ی تصادفی — تفاوت معنادار نیست")
    else:
        print()
        print(f"  ⓘ فقط {len(per_cell)} سلول — آزمون تصادفی ممکن نیست. نتایج را «نشانه» بدانید، نه حکم.")

    # ── دروازه ۴: پایداری بین نمادها ──
    print()
    print("=" * 78)
    print("دروازه ۴ — آیا جای بهتری در نمادهای دیگر هم بهتر است؟")
    print("=" * 78)
    by_sym: dict[str, dict[float, float]] = {}
    for m in args.mults:
        for r in table[m]:
            sym = str(r.get("symbol") or "?")
            n = max(int(r.get("closed") or 0), 1)
            by_sym.setdefault(sym, {}).setdefault(m, 0.0)
            by_sym[sym][m] += float(r.get("net") or 0.0) / n
    agree = 0
    total_sym = 0
    for sym, per_m in sorted(by_sym.items()):
        if len(per_m) < len(args.mults):
            continue
        total_sym += 1
        winner = max(per_m, key=per_m.get)
        agree += winner == best
        rows = "  ".join(f"{m:.1f}:{per_m[m]:+.2f}" for m in args.mults)
        print(f"  {sym:16s} {rows}   → {winner:.1f}")
    if total_sym:
        print()
        print(f"  {agree} از {total_sym} نماد بهترین را انتخاب کردند.")
        if agree < total_sym:
            print("  ⚠ همه‌ی نمادها هم‌نظر نیستند — جای جهانی نیست.")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(
            {str(m): summary[m] for m in args.mults}, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n  گزارش → {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
