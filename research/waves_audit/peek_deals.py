#!/usr/bin/env python3
"""peek_deals.py — فقط می‌خواند، هیچ‌چیز را عوض نمی‌کند.

هدف: مالک این ریپو می‌خواهد معاملات واقعی XAUUSD خودش را (۳ معامله در ۳ هفته)
پیدا کند. فایل‌های احتمالی روی دیسکت او (logs، Downloads، پوشه‌های معامله)
JSON یا JSONL هستند و ساختار هرکدام فرق دارد. این اسکریپت:

  ۱. فایل را باز می‌کند (فقط خواندن)؛
  ۲. اگر JSON است: کلیدهای سطح اول را نشان می‌دهد؛
  ۳. اگر JSONL است: چند خط اول را نشان می‌دهد؛
  ۴. در همهٔ سطوح فایل می‌گردد و هر دیکشنری‌ای که شبیه «یک معامله» باشد
     را جدا می‌کند (نماد XAU/GOLD یا میدان‌های profit/pnl/pl/lots/volume
     یا action buy/sell) و آن‌ها را مرتب چاپ می‌کند.

هیچ چیزی نوشته نمی‌شود، هیچ فایلی ساخته نمی‌شود، در شبکه فرستاده نمی‌شود.
خروجی را کپی کن و برای من بفرست.

اجرا
----
    python3 peek_deals.py /path/to/file.json
    python3 peek_deals.py /path/to/file.jsonl
    python3 peek_deals.py /path/to/folder/   ← همهٔ فایل‌های .json/.jsonl آن پوشه
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HINTS = ("profit", "pnl", "pl", "volume", "lots", "lot", "symbol", "deal",
         "order", "entry", "exit", "open_price", "close_price", "side",
         "buy", "sell", "trade", "deal_id", "ticket", "action")

MAX_PRINT = 60


def walk(obj, path="$", out=None):
    if out is None:
        out = []
    if isinstance(obj, dict):
        keys = " ".join(str(k).lower() for k in obj)
        if any(h in keys for h in HINTS):
            out.append((path, obj))
        for k, v in obj.items():
            p = f"{path}.{k}" if isinstance(k, str) else f"{path}[{k}]"
            if isinstance(v, (dict, list)):
                walk(v, p, out)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if isinstance(v, (dict, list)):
                walk(v, f"{path}[{i}]", out)
    return out


def show_json(path: Path) -> None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except Exception as e:
        print(f"  [خطا در خواندن JSON: {e}]")
        return
    print(f"  نوع فایل: {type(data).__name__}")
    if isinstance(data, dict):
        print(f"  کلیدهای سطح اول: {list(data)[:30]}")
    elif isinstance(data, list):
        print(f"  طول لیست سطح اول: {len(data)}")
        if data:
            print(f"  کلیدهای اولین مورد: "
                  f"{list(data[0]) if isinstance(data[0], dict) else type(data[0]).__name__}")
    cand = walk(data)
    # ریشهٔ فایل معمولاً فقط ظرف است (مثلاً "deals" دارد ولی خودش معامله نیست)؛
    # اگر زیر آن موردهای واقعی هستند، ریشه را چاپ نکن
    deep = [c for c in cand if c[0] != "$"]
    if deep:
        cand = deep
    print(f"  {len(cand)} دیکشنری شبیه «معامله» پیدا شد:")
    shown = 0
    for p, obj in cand:
        if shown >= MAX_PRINT:
            print("  ... (بقیه نادیده گرفته شد)")
            break
        s = json.dumps(obj, ensure_ascii=False, default=str)
        if len(s) > 400:
            s = s[:400] + " …"
        print(f"\n  {p}:\n    {s}")
        shown += 1


def show_jsonl(path: Path) -> None:
    try:
        n = 0
        shown = 0
        print("  چند خط اول:")
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.rstrip()
                if not line:
                    continue
                n += 1
                if shown < 5:
                    print(f"    خط {n}: {line[:400]}")
                    shown += 1
                if n > 100000:
                    break
        print(f"  کل خط‌ها (حداکثر ۱۰۰٬۰۰۰ شمرده شد): {n}")
    except Exception as e:
        print(f"  [خطا در خواندن JSONL: {e}]")


def handle(path: Path) -> None:
    print("=" * 92)
    print(path)
    print("=" * 92)
    lower = path.suffix.lower()
    if lower == ".jsonl":
        show_jsonl(path)
    else:
        show_json(path)
    print()


def main(argv):
    if len(argv) < 2:
        print("اجرا: python3 peek_deals.py <فایل-یا-پوشه> [بیشتر...]")
        return 2
    targets = []
    for arg in argv[1:]:
        p = Path(arg).expanduser()
        if p.is_dir():
            targets += sorted(p.glob("*.json")) + sorted(p.glob("*.jsonl"))
        elif p.is_file():
            targets.append(p)
        else:
            print(f"[پیدا نشد] {p}")
    if not targets:
        print("هیچ فایلی پیدا نشد.")
        return 2
    for t in targets:
        handle(t)
    print("هیچ سفارشی فرستاده نشد. هیچ فایلی تغییر نکرد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
