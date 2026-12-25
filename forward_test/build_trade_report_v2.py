#!/usr/bin/env python3
"""Render the Persian complete trade-table report from tables_v2 CSVs."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
T = HERE / "tables_v2"
DOC = HERE.parent / "docs" / "FORWARD-TEST-TRADE-TABLES-V2-FA.md"


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |",
           "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def fmt(x: float) -> str:
    return f"{x:,.2f}"


def main() -> None:
    summary = list(csv.DictReader((T / "summary_stats_v2.csv").open(encoding="utf-8")))
    monthly = list(csv.DictReader((T / "monthly_stats_v2.csv").open(encoding="utf-8")))
    legs = list(csv.DictReader((T / "trades_legs_v2.csv").open(encoding="utf-8")))
    baskets = list(csv.DictReader((T / "trades_baskets_v2.csv").open(encoding="utf-8")))
    finals = {f"{ds}_{arm}": json.loads(
        (HERE / "runs_v2" / f"{ds}_{arm}" / f"final_{arm}_v2.json").read_text(encoding="utf-8"))
        for ds in ("gs", "amir") for arm in ("A", "B")}

    lines: list[str] = []
    A = lines.append
    A("# جدول کامل معاملاتی نسخهٔ v2.0 (شبیه‌سازی قفل‌شده، نه معاملهٔ واقعی)")
    A("")
    A("> **هشدار صادقانه:** تا امروز **هیچ معاملهٔ واقعی، دمو یا لایو اجرا نشده است**.")
    A("> تمام ردیف‌های زیر حاصل **بازپخش شبیه‌سازی (shadow/backtest) قفل v2.0** روی دیتای "
      "تاریخی M1 سپتامبر–دسامبر ۲۰۲۶ است. هش قفل: "
      "`a4b312c6780db745efeebbe434aa03ecf25c62a82bcf23fb43a74dbf888e4bfa`، "
      "پاکت MC: `ee44fc75…`، دیتای GS: `786746a0…`.")
    A("")
    A("## ۱. جدول کامل آمار کل (هر ران × سطح لگ / سبد)")
    A("")
    A(md_table(
        ["دیتا", "بازو", "سطح", "تعداد", "برنده", "بازنده", "WR%",
         "سود ناخالص $", "ضرر ناخالص $", "سود خالص $", "PF", "امید ریاضی $/واحد",
         "میانگین برنده $", "میانگین بازنده $", "بهترین $", "بدترین $", "MaxDD بسته $"],
        [[r["dataset"], r["arm"], r["level"], r["n"], r["n_wins"], r["n_losses"], r["wr_pct"],
          fmt(float(r["gross_profit_usd"])), fmt(float(r["gross_loss_usd"])),
          fmt(float(r["net_usd"])), r["pf"], fmt(float(r["expectancy_usd"])),
          fmt(float(r["avg_win_usd"])), fmt(float(r["avg_loss_usd"])),
          fmt(float(r["best_usd"])), fmt(float(r["worst_usd"])),
          fmt(float(r["maxdd_closed_usd"]))] for r in summary]))
    A("")
    A("* MaxDD رسمی همان **MaxDD سطح سبد** است (GS: $2,504.18، Amir خام: $15,147.14 / $15,458.05)؛ "
      "MaxDD سطح لگ به ترتیب بستن تک‌لگ‌ها متفاوت محاسبه می‌شود و صرفاً مرجع آماری است.")
    A("* `PF = سود ناخالص / ضرر ناخالص`، هزینهٔ ۲ پیپ ($20/lot) از هر لگ کسر شده است.")
    A("")
    A("## ۲. جدول ماه‌به‌ماه کامل (تعداد معاملات، سود/ضرر، PF و پارامترها)")
    A("")
    A(md_table(
        ["دیتا", "بازو", "ماه", "سبد", "لگ", "خالص $", "PF سبد", "PF لگ",
         "WR سبد%", "WR لگ%", "سود ناخالص $", "ضرر ناخالص $", "امید سبد $",
         "بهترین سبد $", "بدترین سبد $", "MaxDD ماه $"],
        [[r["dataset"], r["arm"], r["month"], r["n_baskets"], r["n_legs"],
          fmt(float(r["net_usd"])), r["pf_baskets"], r["pf_legs"],
          r["wr_basket_pct"], r["wr_leg_pct"], fmt(float(r["gross_profit_usd"])),
          fmt(float(r["gross_loss_usd"])), fmt(float(r["expectancy_basket_usd"])),
          fmt(float(r["best_basket_usd"])), fmt(float(r["worst_basket_usd"])),
          fmt(float(r["maxdd_closed_usd"]))] for r in monthly]))
    A("")
    A("## ۳. تجزیهٔ علت بسته‌شدن لگ‌ها (کجا سود و کجا ضرر تولید شد)")
    A("")
    by_reason: dict[tuple[str, str], Counter] = defaultdict(Counter)
    pnl_reason: dict[tuple[str, str], dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in legs:
        k = (r["dataset"], r["arm"])
        by_reason[k][r["close_reason"]] += 1
        pnl_reason[k][r["close_reason"]] += float(r["net_pnl_usd"])
    A(md_table(
        ["دیتا", "بازو", "علت بستن", "تعداد لگ", "خالص $"],
        [[ds, arm, reason, str(by_reason[(ds, arm)][reason]),
          fmt(pnl_reason[(ds, arm)][reason])]
         for ds in ("gs", "amir") for arm in ("A", "B")
         for reason in ("LIMIT_ARM", "Natural_Exit", "KILL_FLATTEN")
         if by_reason[(ds, arm)][reason]]))
    A("")
    A("## ۴. وضعیت حاکمیت و پارامترهای خطر هر ران")
    A("")
    A(md_table(
        ["دیتا/بازو", "حکم", "Net $", "PF لگ", "سبد", "لگ", "WR لگ%",
         "MaxDD بسته $", "بدترین لگ $", "بدترین شناور $", "پاکت شناور $", "پرچم‌ها"],
        [[f"{ds}/{arm}", finals[f"{ds}_{arm}"]["verdict"],
          fmt(finals[f"{ds}_{arm}"]["net"]), f"{finals[f'{ds}_{arm}']['pf_legs']:.2f}",
          finals[f"{ds}_{arm}"]["n_baskets"], finals[f"{ds}_{arm}"]["n_closed_legs"],
          finals[f"{ds}_{arm}"]["wr_leg_pct"], fmt(finals[f"{ds}_{arm}"]["maxdd_closed"]),
          fmt(finals[f"{ds}_{arm}"]["worst_trade_usd"]),
          fmt(finals[f"{ds}_{arm}"]["worst_floating_open_pnl_usd"]),
          fmt(finals[f"{ds}_{arm}"]["mc_float_dd_envelope"]),
          "؛ ".join(finals[f"{ds}_{arm}"]["flags"]) or "—"]
         for ds in ("gs", "amir") for arm in ("A", "B")]))
    A("")
    A("## ۵. فایل‌های جدول کامل (تک‌تک معاملات)")
    A("")
    A(f"- `forward_test/tables_v2/trades_legs_v2.csv` — **{len(legs):,} ردیف**، "
      "تک‌تک لگ‌ها: دیتا، بازو، شمارهٔ سبد، شمارهٔ لگ، جهت، حجم، زمان/ماه ورود و خروج (UTC)، "
      "علت بستن، δ سبد، VWAP، قیمت ورود، قیمت خروج مؤثر، سود ناخالص، هزینهٔ ۲ پیپ، سود خالص، WIN/LOSS، هش قفل.")
    A(f"- `forward_test/tables_v2/trades_baskets_v2.csv` — **{len(baskets):,} ردیف**، "
      "تک‌تک سبدها: تعداد لگ، تعداد خروج طبیعی، δ، VWAP، زمان/ماه باز و بست، علت بست، "
      "سود/ضرر ناخالص، خالص، equity بعد از بستن، نتیجه.")
    A("- `forward_test/tables_v2/monthly_stats_v2.csv` — آمار ماهانهٔ کامل.")
    A("- `forward_test/tables_v2/summary_stats_v2.csv` و `.json` — آمار کل.")
    A("- منبع بازتولید: `python3 forward_test/build_trade_tables_v2.py` "
      "(هش منحنی هر ران با `forward_test/runs_v2/*/final_*_v2.json` تطابق داده می‌شود).")
    A("")
    A("## ۶. خواندن صادقانهٔ اعداد")
    A("")
    A("1. **سود GS عمدتاً از خروج TP سبدی (`LIMIT_ARM`) می‌آید** (+$23,122 در A و +$21,670 در B)؛ "
      "خروج طبیعیbroker تقریباً خنثی است (+$1,013 / −$1,090).")
    A("2. **Amir خام با `DD_KILL` بسته شد**: ضرر فلتن اجباری −$15,133 (A) و −$15,450 (B) "
      "(EQ کل را منفی کرد)؛ این تست فشار حاکمیت است، نه نتیجهٔ استراتژی GS.")
    A("3. **ماه ۲۰۲۶-۱۱ بدترین ماه GS** است (MaxDD $2,504.18، PF لگ ۲٫۰۱ در A و ۱٫۶۹ در B)؛ "
      "ماه ۲۰۲۶-۰۹ به‌دلیل cold-start بالاترین PF را دارد و نباید به‌عنوان عملکرد معمول تعمیم داده شود.")
    A("4. هزینهٔ استقلال خروج در برابر خروج طبیعی امیر بر GS (+$45,246 / PF 3.99): "
      "حدود ۴۷٪ (A) و ۵۵٪ (B) کاهش سود؛ انتظار واقع‌بینانهٔ پیپر **PF 2.0–2.8** است.")
    A("5. **Paper/live هنوز شروع نشده‌اند**؛ LIVE تا دو فوروارد مستقل پاس‌شده ممنوع است.")
    A("")
    DOC.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("wrote", DOC)


if __name__ == "__main__":
    main()
