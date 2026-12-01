#!/usr/bin/env python3
"""Pack a minimal, credential-free data slice for an outside reviewer.

Extracts ±N minutes of merged ticks around the flagged example trades and writes
a README documenting the rules of engagement. Tick rows are ts/bid/ask only —
NO account ids, tickets, balances, server names or credentials. The live trade
journal (gold_demo_v5_trades.jsonl, which carries ticket ids) is NOT included.

Run on the machine that holds the frozen logs:

    PYTHONPATH=src python3 scripts/pack_review_data.py \
        --logs-dir ~/trade-mcp-freeze-20261202/logs --out ~/trade-mcp-review-pack

The output folder is data YOU choose to share. Decide consciously; do not
upload anything from your live tree, and never share passwords/.env/balances.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_m1_slope_examples import EXAMPLES, discover, load_ticks  # noqa: E402

README = """# بستهٔ بررسی بیرونی — قواعد بازی (برای بازبین/مدل زبانی)

**این بسته چه دارد:** پنجره‌های ±۳۰ دقیقه‌ای تیکِ خام (ts/bid/ask) برای پنج مثالِ پرچم‌زده — GOLD_1055، US30_1000، NAS_2210، NAS_0425، NAS_1910 (فایل‌های `*_±30m.jsonl`) + `MANIFEST.txt` با تعداد و زمان‌بندی هر فایل. هیچ چیز دیگری نیست.

**این بسته چه ندارد (عمداً):** ژورنال لایو (`gold_demo_v5_trades.jsonl` — شناسهٔ تیکت دارد)، شناسهٔ حساب، موجودی، سرور/رمز MT5، فایل‌های `.env`، پیکربندی. هیچ‌کدام نباید اضافه شوند.

## قواعد (غیرقابل‌مذاکره)

1. فقط **arm آفلاین، پیش‌فرض‌خاموش، داخل `scripts/audit_m1_slope_examples.py`**. هیچ تغییری در موتور production، استودیو، یا لایو؛ هیچ commit/push بدون بازبینی توسط مالک شاخه.
2. قانون و **معیار قبول را پیش از اجرا ثابت کنید و بعدش تغییر ندهید**. پیشنهاد مالک (همان گیت‌های ریپو): ۱۱-۲۶ و ۱۱-۲۷ بدتر نشوند؛ ۱۲-۰۱ بدتر نشود؛ تعداد fire و جمع روزانه گزارش شود؛ **یک‌بار اجرا** روی `~/trade-mcp-freeze-20261202/logs` — تنظیم بعد از دیدن نتیجه ممنوع.
3. حتی اگر نتیجه مثبت شد: هیندسایت روی همان روزهاست؛ برای deploy نیاز به تست default-OFF در سطح موتور + walk-forward + گزارش کپی ۲۴–۴۸h + **«بله»ی صریح مالک** است. تا آن موقع هیچ چیز به لایو نمی‌آید.
4. هیچ دسترسی به لایو/MT5/شبکه از این بسته ساخته نشود؛ داده به همین پنجره‌ها محدود است.
5. همان تله‌های مستندشده که نباید تکرار شوند: هیندسایت-Selection (۵ مثال بعد از دیدن ضرر)، TSLOPE (≤−69$، روز ترند ۱۱-۲۷ را نابود کرد)، قانون streak (سود تقریباً تماماً از ۱۲-۰۱ US30؛ XAU منفی)، حدود ۲۰ variantٔ قبلی — احتمال اتفاق مثبت شانسی بالاست.

**اعتمادپذیری ریپلی:** برای US30 و NAS ریپلی روی همین فریز ۴/۵ مثال را بازتولید کرد؛ برای طلا هنوز صحیح نیست (ریپلی ۱۲-۰۱ طلا +۳۲ در برابر دمو −۱۶۲) — تا این فاصله بسته نشود، هر A/B روی طلا بی‌معناست.
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--logs-dir", nargs="+",
                    default=[str(Path.home() / "trade-mcp-freeze-20261202" / "logs")])
    ap.add_argument("--out", default=str(Path.home() / "trade-mcp-review-pack"))
    ap.add_argument("--minutes", type=float, default=30.0)
    args = ap.parse_args()

    logs = [Path(d).expanduser() for d in args.logs_dir]
    out = Path(args.out).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    manifest: list[str] = []

    for ex_name, (symbol, day_iso, secs, side) in EXAMPLES.items():
        files = discover(logs, symbol)
        if not files:
            print(f"skip {ex_name}: no tick files for {symbol} in given dirs")
            continue
        ticks = load_ticks(files)
        day0 = datetime(int(day_iso[:4]), int(day_iso[5:7]), int(day_iso[8:10]),
                        tzinfo=timezone.utc).timestamp()
        center = day0 + secs
        lo, hi = center - args.minutes * 60.0, center + args.minutes * 60.0
        win = [(ts, bid, ask) for ts, bid, ask in ticks if lo <= ts <= hi]
        fname = f"{ex_name}_{symbol}_+-{int(args.minutes)}m.jsonl"
        with (out / fname).open("w", encoding="utf-8") as fh:
            for ts, bid, ask in win:
                fh.write(json.dumps({"ts": ts, "bid": bid, "ask": ask}) + "\n")
        hhmm = f"{int(secs // 3600):02d}:{int((secs % 3600) // 60):02d}"
        manifest.append(f"{fname}\t{len(win)} ticks\t{symbol} {day_iso} ~{hhmm} {side}\t±{int(args.minutes)}m")
        print(f"packed {fname}: {len(win)} ticks")

    (out / "README.md").write_text(README, encoding="utf-8")
    (out / "MANIFEST.txt").write_text("\n".join(manifest) + ("\n" if manifest else ""), encoding="utf-8")
    print(f"\nPack written: {out}")
    print("Contents: 5 windows (if found) + README.md + MANIFEST.txt — nothing else.")
    print("ژورنال لایو عمداً در بسته نیست. هر فایلی را فقط با انتخاب خودت به اشتراک بگذار.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
