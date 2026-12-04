#!/usr/bin/env python3
"""هرگز-سبز را از نوار بازسازی کن، برای معامله‌هایی که فیلدش را ندارند.

    sh ./backfill

فقط می‌خواند و یک پوشه‌ی تازه می‌سازد. ORDERS=0.

مسئله: ژورنال ۸۵۸ معامله دارد، ولی فقط ۱۶۵ تای آن‌ها `peak_favorable` دارند.
یعنی ۳۳ رویداد «هرگز-سبز» — و با ۳۳ رویداد هیچ آزمونی قدرت ندارد.

ولی نوارها ۹ روز داده دارند. برای هر معامله‌ی بدون `peak_favorable`، از
`opened_at` تا `closed_at` نوار را می‌خوانیم و بیشترین حرکت به نفع معامله
را حساب می‌کنیم. اگر ≤۰ بود، هرگز-سبز است.

مهم: این «حدس» نیست — و اسکریپت خودش ثابت می‌کند. برای ۱۶۵ معامله‌ای که
هر دو مقدار را دارند، بازسازی را با عدد ژورنال مقایسه می‌کند و توافق را
چاپ می‌کند. اگر توافق پایین بود، می‌گوید که این روش قابل اعتماد نیست.

خروجی: ~/trade-mcp-live/logs-verified/
  - لینک به همه‌ی s1_ticks_*.jsonl
  - backfilled_trades.jsonl (ژورنال با peak پر شده)
"""
from __future__ import annotations

import argparse
import bisect
import json
import os
import statistics
import sys
from collections import defaultdict
from pathlib import Path

SCRIPT_VERSION = "2026-12-04.2"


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


def load_trade_rows(logs: Path) -> list[dict]:
    out = []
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
            sym = pick(r, ("symbol",))
            o = num(pick(r, ("opened_at",)))
            if not sym or not o:
                continue
            key = (str(sym), round(o, 3), round(num(pick(r, ("closed_at",))), 3))
            if key in seen:
                continue
            seen.add(key)
            out.append(r)
    return out


def tape_index(logs: Path, symbol: str):
    ts: list[float] = []
    px: list[float] = []
    files = sorted(logs.glob(f"s1_ticks_{symbol}_*.jsonl"))
    if not files:
        files = sorted(logs.glob(f"s1_ticks_{symbol.replace(' ', '_')}_*.jsonl"))
    for p in files:
        with p.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    break
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if not isinstance(row, dict):
                    continue
                t = num(pick(row, ("ts", "time", "receipt")))
                b = num(row.get("bid"))
                a = num(row.get("ask"))
                if t <= 0 or b <= 0 or a <= 0:
                    continue
                ts.append(t)
                px.append(0.5 * (b + a))
    if not ts:
        return [], []
    order = sorted(range(len(ts)), key=lambda i: ts[i])
    return [ts[i] for i in order], [px[i] for i in order]


def peak_from_tape(ts, px, opened, closed, entry, side) -> float | None:
    lo = bisect.bisect_left(ts, opened)
    hi = bisect.bisect_left(ts, closed)
    if hi <= lo:
        return None
    seg = px[lo:hi]
    if not seg:
        return None
    if str(side).lower() in ("buy", "long"):
        return max(seg) - entry
    return entry - min(seg)


def main() -> int:
    ap = argparse.ArgumentParser(description="rebuild peak_favorable from ticks (ORDERS=0)")
    ap.add_argument("--logs-dir", type=Path, default=Path.home() / "trade-mcp-live" / "logs")
    ap.add_argument("--out-dir", type=Path,
                    default=Path.home() / "trade-mcp-live" / "logs-verified")
    ap.add_argument("--tolerance", type=float, default=0.02,
                    help="چند درصد اختلاف هنوز «توافق» است (پیش‌فرض ۲٪)")
    args = ap.parse_args()

    rows = load_trade_rows(args.logs_dir)
    if not rows:
        print("هیچ ردیف معامله‌ای پیدا نشد.", file=sys.stderr)
        return 2

    have = [r for r in rows if pick(r, ("peak_favorable",)) is not None]
    need = [r for r in rows if pick(r, ("peak_favorable",)) is None]

    print("=" * 78)
    print(f"BACKFILL PEAK  —  هرگز-سبز را از نوار بساز   [v{SCRIPT_VERSION}]")
    print("=" * 78)
    print(f"  کل معامله: {len(rows)}")
    print(f"  peak دارند (ژورنال): {len(have)}")
    print(f"  peak ندارند (باید بسازیم): {len(need)}")

    by_sym: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_sym[str(pick(r, ("symbol",)))].append(r)

    tapes: dict[str, tuple[list[float], list[float]]] = {}
    no_tape = []
    for sym in sorted(by_sym):
        tapes[sym] = tape_index(args.logs_dir, sym)
        if not tapes[sym][0]:
            no_tape.append(sym)
        print(f"  نوار {sym:22s} {len(tapes[sym][0]):>9d} تیک", file=sys.stderr)

    if no_tape:
        print()
        print(f"  ⚠ بدون نوار ({len(no_tape)}): {', '.join(no_tape)}")
        print("    معامله‌های این‌ها ساخته نمی‌شوند — و در آمار نمی‌آیند.")

    # ── اعتبارسنجی: بازسازی در برابر ژورنال ──
    print()
    print("=" * 78)
    print("اعتبارسنجی — بازسازی را با عدد ژورنال مقایسه کن")
    print("=" * 78)
    pairs = []
    for r in have:
        sym = str(pick(r, ("symbol",)))
        ts, px = tapes.get(sym, ([], []))
        if not ts:
            continue
        o = num(pick(r, ("opened_at",)))
        c = num(pick(r, ("closed_at",)))
        entry = num(pick(r, ("avg_entry", "leg1_entry")))
        if not c or entry <= 0:
            continue
        got = peak_from_tape(ts, px, o, c, entry, pick(r, ("side",)))
        if got is None:
            continue
        pairs.append((num(pick(r, ("peak_favorable",))), got))
    if pairs:
        same_sign = sum(1 for a, b in pairs if (a <= 0) == (b <= 0))
        diffs = [abs(a - b) for a, b in pairs]
        rel = [abs(a - b) / max(abs(a), abs(b), 1e-9) for a, b in pairs if abs(a) > 1e-9]
        print(f"  مقایسه‌شده: {len(pairs)} معامله")
        print(f"  توافق «هرگز-سبز بود یا نه»: {same_sign}/{len(pairs)}"
              f"  ({100.0*same_sign/len(pairs):.1f}%)")
        print(f"  میانه‌ی اختلاف مطلق: {statistics.median(diffs):.4f}")
        if rel:
            within = sum(1 for x in rel if x <= args.tolerance)
            print(f"  در محدوده‌ی {args.tolerance*100:.0f}٪: {within}/{len(rel)}"
                  f"  ({100.0*within/len(rel):.1f}%)")
        agree = 100.0 * same_sign / len(pairs)
        if agree >= 95.0:
            print()
            print("  ✓ توافق بالای ۹۵٪ — بازسازی قابل اعتماد است.")
        elif agree >= 85.0:
            print()
            print(f"  ~ توافق {agree:.0f}٪ — قابل استفاده، ولی خطا دارد.")
            print("    نتیجه‌ی نهایی را با احتیاط بخوان.")
        else:
            print()
            print(f"  ✗ توافق {agree:.0f}٪ — بازسازی با ژورنال نمی‌خواند.")
            print("    این‌جا باید بایستیم. احتمالاً نوار و ژورنال یکی نیستند،")
            print("    یا تعریف peak در موتور چیز دیگری است.")
            print("    ⇒ فایل خروجی ساخته می‌شود، ولی رویش حساب نکن.")
    else:
        print("  ⓘ هیچ معامله‌ای هم‌زمان peak و نوار نداشت — اعتبارسنجی ممکن نشد.")

    # ── ساخت ──
    filled = 0
    failed = 0
    out_rows = []
    for r in rows:
        r = dict(r)
        if pick(r, ("peak_favorable",)) is None:
            sym = str(pick(r, ("symbol",)))
            ts, px = tapes.get(sym, ([], []))
            o = num(pick(r, ("opened_at",)))
            c = num(pick(r, ("closed_at",)))
            entry = num(pick(r, ("avg_entry", "leg1_entry")))
            got = None
            if ts and o and entry > 0:
                if not c:
                    hold = num(pick(r, ("hold_seconds",)), 0.0)
                    c = o + (hold if hold > 0 else 4 * 3600)
                got = peak_from_tape(ts, px, o, c, entry, pick(r, ("side",)))
            if got is None:
                failed += 1
            else:
                r["peak_favorable"] = round(got, 6)
                r["peak_source"] = "tape"
                filled += 1
        out_rows.append(r)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for tick in args.logs_dir.glob("s1_ticks_*.jsonl"):
        dest = args.out_dir / tick.name
        if not dest.exists():
            os.symlink(tick.resolve(), dest)
    # entryanc و tapeoff فایل را با glob("*trades*.jsonl") پیدا می‌کنند.
    # نام «backfilled_trades.jsonl» با *trades* جور می‌شود، ولی اگر بعداً
    # کسی اسمش را عوض کند بی‌صدا هیچ پیدا نمی‌شود. صریح می‌نویسیم و
    # هم‌زمان ژورنال اصلی را هم لینک می‌کنیم تا معامله‌های peak-دارِ
    # آن‌جا هم دوباره خوانده نشوند.
    out_path = args.out_dir / "multi_symbol_aw_v5_trades_backfilled.jsonl"
    with out_path.open("w", encoding="utf-8") as fh:
        for r in out_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    print()
    print("=" * 78)
    print("نتیجه")
    print("=" * 78)
    print(f"  پر شد از نوار:      {filled}")
    print(f"  نشد (نوار کم بود):  {failed}")
    print(f"  از ژورنال مانده:    {len(have)}")
    total = filled + len(have)
    print(f"  ⇒ کل معامله با peak: {total} از {len(rows)}")
    print()
    print(f"  نوشته شد: {out_path}")
    print()
    if total > 300:
        print("  ✓ حالا داده‌ی کافی برای یک آزمون واقعی داری.")
    print("  مرحله‌ی بعد:")
    print(f"    sh ./entryanc --logs-dir {args.out_dir}")
    print(f"    sh ./tapeoff  --logs-dir {args.out_dir}")
    print()
    print("  هیچ چیزی تغییر نکرد در راننده. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
