#!/usr/bin/env python3
"""build_tick_log.py — جمع‌آوری همهٔ لاگ‌های تیک ثانیه از هر پوشهای که میشود،
ادغامشان، حذف تکراریها، و ساختِ **یک تک فایل** برای چند روز.

چرا این فایل
-----------
روی کامپیوتر مالک، لاگهای تیک طلا (\t`s1_ticks_XAUUSD_i_*.jsonl`) در چند جا پخشاند
و خیلیهایشان چند بار ضبط شدهاند. هدف: **یک فایل واحد** به نام خودتوضیح که
میگوید تیک ثانیه برای چه بازهای و چند روز است — برای اینکه بعد بشود روی آن
روش مالک (شتاب ۲ ثانیهای) را تست کرد. این ابزار هیچ سفارش، هیچ شبکهای،
هیچ فایل دیگری را عوض نمیکند — فقط میخواند و یک فایل جدید میسازد.

چه کارهایی میکند
----------------
۱. هر پوشهای که بگویی را میگردد (زیرشاخهها هم) و فایلی به نام
   `s1_ticks_<SYMBOL>_<TAG>.jsonl[.gz]` پیدا می‌کند.
۲. هر فایل را **اعتبارسنجی** میکند: خط آخر نیمهننوشته را نمیخواند، فایل
   صفر بایتی یا خراب را جدا گزارش میکند و **وارد ترکیب نمیکند**.
۳. تیکهای تکراری بین فایلها (هم‌پوشانی ضبطهای چندباره) را با کلید
   (میلی‌ثانیه، bid، ask) حذف میکند.
۴. همه را مرتب و یک فایل مینویسد:
   `gold-second-ticks-<شروع>_to_<پایان>_<N>days.jsonl`
   و کنارش یک گزارش `.txt` با جزئیات چه استفاده شد و چه رد شد.

کاربرد
------
    python3 build_tick_log.py
    python3 build_tick_log.py --roots /media/joshua/SATA500/Trade/trade-mcp/logs,~/trade-mcp-live/logs
    python3 build_tick_log.py --symbol XAUUSD_i --outdir ~/gold-second-ticks-XAUUSD
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

TICK_NAME = re.compile(
    r"^s1_ticks_(?P<sym>[A-Za-z0-9._-]+)_(?P<tag>\d{8}(?:T\d{6}Z?)?)\.jsonl(?:\.gz)?$"
)

DEFAULT_ROOTS = [
    "/media/joshua/SATA500/Trade/trade-mcp/logs",
    "/media/joshua/SATA500/Trade/trade-mcp-live/logs",
    "~/trade-mcp-live/logs",
    "~/trade-mcp/logs",
    "~/logs",
    "~/gold-test",
    "~/tf-data",
]

MIN_TS = 1577836800.0   # 2020-01-01
MAX_BYTES = 600 * 1024 * 1024


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def scan(root: Path, symbol: str):
    """همهٔ فایل‌های مطابق نام. فقط بر اساس نام، هیچ فایلی باز نمی‌شود."""
    found, seen = [], set()
    if not root.exists():
        return found, [f"{root}  ← وجود ندارد، رد شد"]
    if root.is_file():
        candidates = [root]
    else:
        try:
            candidates = list(root.rglob("s1_ticks_*.jsonl"))
            candidates += list(root.rglob("s1_ticks_*.jsonl.gz"))
        except PermissionError as e:
            return found, [f"{root}  ← دسترسی رد شد: {e}"]
    notes = []
    for p in candidates:
        try:
            rp = p.resolve()
        except Exception:
            rp = p
        if rp in seen:
            continue
        m = TICK_NAME.match(p.name)
        if not m:
            notes.append(f"{p}  ← نام مطابق قرارداد نیست (مثلاً .bad/.bak)، رد شد")
            continue
        if m.group("sym") != symbol:
            continue
        seen.add(rp)
        found.append(p)
    return found, notes


def read_ticks(path: Path):
    """برمی‌گرداند (ts[], bid[], ask[], خطاها, بایت‌ها). فایل خراب → None."""
    rows, errs = [], 0
    try:
        size = path.stat().st_size
    except OSError as e:
        return None, f"stat شکست: {e}", 0
    if size == 0:
        return None, "فایل صفر بایتی (ضبط قطع شده)", size
    if size > MAX_BYTES:
        return None, f"بزرگ‌تر از حد مجاز ({size} بایت)", size
    opener = gzip.open if path.suffix == ".gz" else open
    try:
        fh = opener(path, "rt", encoding="utf-8", errors="replace")
    except Exception as e:
        return None, f"باز نشد: {e}", size
    with fh:
        for i, line in enumerate(fh):
            # خط آخر ممکن است نیمه‌نوشته باشد؛ هرگز خوانده نمی‌شود
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except Exception:
                errs += 1
                continue
            ts = obj.get("ts", obj.get("t"))
            bid = obj.get("bid", obj.get("b"))
            ask = obj.get("ask", obj.get("a"))
            if ts is None or bid is None or ask is None:
                errs += 1
                continue
            try:
                ts = float(ts)
                bid = float(bid)
                ask = float(ask)
            except (TypeError, ValueError):
                errs += 1
                continue
            if ts > 1e12:          # میلی‌ثانیه بود، ثانیه‌اش کنیم
                ts /= 1000.0
            if not (MIN_TS < ts < 4e9) or bid <= 0 or ask <= 0:
                errs += 1
                continue
            rows.append((ts, bid, ask))
    if not rows:
        return None, f"هیچ تیک سالمی نداشت ({errs} خط خراب)", size
    t = [r[0] for r in rows]; b = [r[1] for r in rows]; a = [r[2] for r in rows]
    return (t, b, a, errs), None, size


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--roots", default=",".join(DEFAULT_ROOTS),
                    help="پوشه‌ها، با کاما جدا کنید")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--outdir", default="~/gold-second-ticks-XAUUSD")
    ap.add_argument("--dry-run", action="store_true",
                    help="فقط گزارش بده، فایلی نساز")
    a = ap.parse_args(argv)

    outdir = Path(a.outdir).expanduser()
    roots = [Path(r.strip()).expanduser() for r in a.roots.split(",") if r.strip()]
    print("=" * 92)
    print(f"ساختن لاگ واحد تیک ثانیه برای {a.symbol}")
    print("=" * 92)
    print("پوشه‌هایی که می‌گردم:")
    files, notes = [], []
    for r in roots:
        f, n = scan(r, a.symbol)
        files += f
        notes += n
        print(f"  {r}  →  {len(f)} فایل")
    if notes:
        print("\nیادداشت (ردشده‌ها):")
        for n in notes:
            print(" ", n)
    if not files:
        print("\nهیچ فایل تیکی پیدا نشد. کاری نکردم.")
        return 1

    per_file = []
    all_rows = []
    skipped = []
    for p in files:
        res, err, size = read_ticks(p)
        if res is None:
            skipped.append((p, err, size))
            print(f"\n[رد شد] {p.name}\n        {err}")
            continue
        t, b, al, errs = res
        days = sorted({fmt_ts(x) for x in t})
        per_file.append(dict(path=p, n=len(t), bytes=size, errs=errs,
                             first=t[0], last=t[-1], days=days))
        all_rows.append((t, b, al))
        print(f"[ok] {p.name}\n      {len(t):>9,} تیک | {len(days)} روز\n"
              f"      از {fmt_ts(min(t))} تا {fmt_ts(max(t))}"
              + (f" | {errs} خط خراب رد شد" if errs else ""))

    if not all_rows:
        print("\nهمهٔ فایلها خراب بودند. چیزی ساخته نشد.")
        return 1

    # ادغام و حذف تکراری‌ها
    rows = []
    for t, b, al in all_rows:
        rows.extend(zip(t, b, al))
    n_before = len(rows)
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    uniq, prev = [], None
    for r in rows:
        key = (int(r[0] * 1000), r[1], r[2])
        if key == prev:
            continue
        prev = key
        uniq.append(r)
    n_dupe = n_before - len(uniq)

    days = Counter(fmt_ts(r[0]) for r in uniq)
    d_sorted = sorted(days)
    start, end, ndays = d_sorted[0], d_sorted[-1], len(d_sorted)

    print()
    print("=" * 92)
    print("نتیجهٔ جمع‌آوری")
    print("=" * 92)
    print(f"  فایل‌های سالم: {len(per_file)} | ردشده: {len(skipped)}")
    print(f"  تیک‌های خام: {n_before:,} | تکراری حذف‌شده: {n_dupe:,}"
          f" | یکتا: {len(uniq):,}")
    print(f"  بازه: {start} تا {end}  →  {ndays} روز")
    for d in d_sorted:
        print(f"    {d}   {days[d]:>10,} تیک")
    if ndays < 7:
        print()
        print(f"  ⚠ فقط {ndays} روز داده هست — ۷ تا ۹ روز نیست.")
        print("  روزهایی که اصلاً ضبط نشده‌اند را نمی‌شود ساخت؛ باید رکوردر")
        print("  برای روزهای آینده روشن بماند. هر روز تیک را جمع می‌کند.")

    if a.dry_run:
        print("\n--dry-run: هیچ فایلی ساخته نشد.")
        return 0

    outdir.mkdir(parents=True, exist_ok=True)
    out_file = outdir / f"gold-second-ticks-{start}_to_{end}_{ndays}days.jsonl"
    report = outdir / f"gold-second-ticks-{start}_to_{end}_{ndays}days-REPORT.txt"
    with out_file.open("w", encoding="utf-8") as fh:
        for ts, bid, ask in uniq:
            fh.write(f'{{"ts": {ts:.3f}, "bid": {bid:.5f}, "ask": {ask:.5f}}}\n')
    with report.open("w", encoding="utf-8") as fh:
        fh.write(f"gold second ticks — {start} تا {end} — {ndays} روز\n")
        fh.write(f"منبع: {a.symbol}\n")
        fh.write(f"یکتا: {len(uniq):,} تیک | تکراری حذف‌شده: {n_dupe:,}\n\n")
        fh.write("فایل‌های استفاده‌شده:\n")
        for pf in sorted(per_file, key=lambda x: x['first']):
            fh.write(f"  {pf['path']}\n"
                     f"      {pf['n']:,} تیک | از {fmt_ts(pf['first'])} تا {fmt_ts(pf['last'])}"
                     + (f" | {pf['errs']} خط خراب رد شد" if pf['errs'] else "") + "\n")
        if skipped:
            fh.write("\nفایل‌های ردشده (داخل ترکیب نیستند):\n")
            for p, err, size in skipped:
                fh.write(f"  {p}\n      {err}\n")
        fh.write("\nروزها:\n")
        for d in d_sorted:
            fh.write(f"  {d}   {days[d]:,} تیک\n")

    print()
    print("=" * 92)
    print("ساخته شد — یک تک فایل:")
    print(f"  {out_file}")
    print(f"  گزارش: {report}")
    print("=" * 92)
    print("هیچ سفارشی فرستاده نشد. هیچ فایل دیگری دست نخورد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
