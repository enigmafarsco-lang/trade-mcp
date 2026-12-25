#!/usr/bin/env python3
"""Render Persian 6-month real-tick backtest report from runs_6m_ticks/*.json/csv."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = HERE / "runs_6m_ticks"
DATA = json.loads((OUT / "reports_6m_ticks.json").read_text(encoding="utf-8"))
R = DATA["reports"]
DOC = HERE.parent / "docs" / "BACKTEST-6M-TICKS-FA.md"


def md(headers: list[str], rows: list[list[str]]) -> str:
    return "\n".join(
        [["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]][0]
        + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows])


def f(x: float) -> str:
    return f"{x:,.2f}"


def extra(key: str) -> dict[str, float]:
    legs = list(csv.DictReader((OUT / f"legs_{key}.csv").open(encoding="utf-8")))
    bas = list(csv.DictReader((OUT / f"baskets_{key}.csv").open(encoding="utf-8")))
    h = np.array([float(r["hold_min"]) for r in legs])
    bh = np.array([float(r["hold_min"]) for r in bas])
    p = np.array([float(r["net_pnl_usd"]) for r in legs])
    return {
        "leg_hold_p50": float(np.median(h)), "leg_hold_p90": float(np.percentile(h, 90)),
        "leg_hold_max_h": float(h.max()) / 60.0,
        "basket_hold_max_h": float(bh.max()) / 60.0,
        "best_leg": float(p.max()), "worst_leg": float(p.min()),
        "single_leg_baskets": sum(1 for r in bas if int(r["n_legs"]) == 1),
    }


def main() -> None:
    E = {k: extra(k) for k in R}
    t = DATA["ticks"]
    L: list[str] = []
    A = L.append
    A("# بک‌تست ۶ ماهه روی تیک واقعی طلا (Dukascopy) — موتور بهینه v2.0")
    A("")
    A("> **نتیجهٔ کوتاه و صادقانه:** تیک واقعی ۶ ماه آخر سال دانلود و در سند باکست (`data/`، "
      "gitignored) ریپلی شد. **هیچ `DD_KILL` یا `PF_KILL` در ۶ ماه رخ نداد**؛ ولی "
      "**این بک‌تست، اعتبارسنجی پیشرو (paper) نیست** و LIVE همچنان ممنوع است.")
    A("")
    A("## ۱. منبع و سلامت دیتای دانلودشده")
    A("")
    A("| مورد | مقدار |")
    A("|---|---|")
    A("| منبع | مخزن عمومی `Touhid-HZ/xauusd-tick-data-2026` (فید تیک Dukascopy XAUUSD، UTC میلی‌ثانیه) |")
    A("| فایل‌ها | ۲۵ فایل هفتگی `XAUUSD_2026_w27..w51.csv.gz` (~۳۴۵ MB)، دانلود از طریق GitHub Blobs API |")
    A(f"| بازهٔ پوشش | `{t['from_utc']}` تا `{t['to_utc']}` (تیک واقعی تا ۲۳ دسامبر ۲۰۲۶) |")
    A(f"| تیک خام | **{t['raw']:,}** تیک |")
    A(f"| ردیف بک‌تست | **{t['1s_rows']:,}** ردیف ۱ ثانیه‌ای (آخرین تیک هر ثانیه) |")
    A(f"| اسپرد واقعی Dukascopy | میانه **${t['median_spread_usd']:.3f}** (≈ ۵٫۷ پیپ در مقیاس `PIP=0.1`) |")
    A("| اسپرد فرض‌شده در قفل v2.0 | $0.150 (۱٫۵ پیپ مصنوعی روی M1 الپاری) → **۳٫۸ برابر اختلاف** |")
    A("")
    A("اسکریپت دانلود: `scripts/download_6m_ticks.py` · بارگذار/حافظهٔ ۱ ثانیه‌ای: "
      "`forward_test/tick_data_6m.py` · موتور: `forward_test/backtest_6m_ticks.py`. "
      "فایل‌های خام در `data/` قرار دارند و **وارد Git نشده‌اند**.")
    A("")
    A("## ۲. دو تست جدا و علت تفکیک آن‌ها (صادقانه)")
    A("")
    A("1. **`AUTONOMOUS_GS` (۶ ماه کامل، جولای–دسامبر):** ماشین حالتی GS_phase10 "
      "(پارامترهای فریز `ma1=850, lb1=200, avg_n=16, sum_len=1000, arm=800, trig=1075, "
      "MA300/lb8, max_wait=10000`, لات ۰٫۰۱) **از روی تیک‌های Dukascopy ورودهای علّی می‌سازد**، "
      "سپس همان `ValidatedF1GateV2` + سبد/VWAP/TP + حاکمیت v2.0 اجرا می‌شود. "
      "چون ورودها روی فید دیگری بازتولید شده‌اند، **این تست قفل `FROZEN_V2` نیست**، بلکه "
      "آزمون استحکام خارج از نمونه (OOS) روی ۶ ماه واقعی است.")
    A("2. **`FROZEN_CANDIDATES` (همپوشانی سپتامبر–دسامبر):** **دقیقاً همان ۱٬۳۲۹ ورود frozen "
      "`history/optimized_trades.csv`** با خروج/حاکمیت v2.0، ولی قیمت‌گذاری‌شده با **bid/ask تیک واقعی "
      "Dukascopy** به‌جای M1 الپاری + اسپرد ۱٫۵ پیپ. این تست حساسیت قفل به فید/اسپرد را می‌سنجد.")
    A("")
    A("## ۳. جدول کامل نتایج ۶ ماهه (هر دو تست × Arm A/B)")
    A("")
    A(md(
        ["تست / بازو", "حکم", "سبد", "لگ", "لگ/سبد", "خالص $", "PF لگ", "PF سبد",
         "WR لگ%", "WR سبد%", "MaxDD بسته $", "بدترین شناور $", "پرچم‌ها"],
        [[f"{mode} / {arm}", R[f"{mode}_{arm}"]["verdict"], R[f"{mode}_{arm}"]["n_baskets"],
          R[f"{mode}_{arm}"]["n_legs"], R[f"{mode}_{arm}"]["legs_per_basket"],
          f(R[f"{mode}_{arm}"]["net"]), f"{R[f'{mode}_{arm}']['pf_legs']:.2f}",
          f"{R[f'{mode}_{arm}']['pf_baskets']:.2f}", R[f"{mode}_{arm}"]["wr_leg_pct"],
          R[f"{mode}_{arm}"]["wr_basket_pct"], f(R[f"{mode}_{arm}"]["maxdd_closed"]),
          f(R[f"{mode}_{arm}"]["worst_floating_open"]),
          "؛ ".join(R[f"{mode}_{arm}"]["flags"]) or "—"]
         for mode in ("AUTONOMOUS_GS", "FROZEN_CANDIDATES") for arm in ("A", "B")]))
    A("")
    A("## ۴. جدول ماه‌به‌ماه (۶ ماه کامل — AUTONOMOUS_GS / A)")
    A("")
    A(md(
        ["ماه", "سبد", "لگ", "سود ناخالص $", "ضرر ناخالص $", "خالص $", "PF لگ"],
        [[m, v["n_baskets"], v["n_legs"], f(v["gp"]), f(v["gl"]), f(v["net"]),
          f"{v['pf_legs']:.2f}"]
         for m, v in R["AUTONOMOUS_GS_A"]["monthly"].items()]))
    A("")
    A("### ماه‌به‌ماه همپوشانی واقعی (FROZEN_CANDIDATES / A، سپتامبر–دسامبر)")
    A("")
    A(md(
        ["ماه", "سبد", "لگ", "سود ناخالص $", "ضرر ناخالص $", "خالص $", "PF لگ"],
        [[m, v["n_baskets"], v["n_legs"], f(v["gp"]), f(v["gl"]), f(v["net"]),
          f"{v['pf_legs']:.2f}"]
         for m, v in R["FROZEN_CANDIDATES_A"]["monthly"].items()]))
    A("")
    A("## ۵. تعداد معاملات در هر سبد و مدت نگهداری (واحد: دقیقه مگر ذکر شده)")
    A("")
    A(md(
        ["تست / بازو", "سبد تک‌لگ", "میانگین لگ/سبد", "میانه نگهداری لگ",
         "p90 نگهداری لگ", "حداکثر نگهداری لگ (ساعت)", "حداکثر نگهداری سبد (ساعت)",
         "میانگین نگهداری لگ", "بهترین/بدترین لگ $"],
        [[f"{mode}/{arm}", E[f"{mode}_{arm}"]["single_leg_baskets"],
          R[f"{mode}_{arm}"]["legs_per_basket"], R[f"{mode}_{arm}"]["median_leg_hold_min"],
          round(E[f"{mode}_{arm}"]["leg_hold_p90"], 1),
          f"{E[f'{mode}_{arm}']['leg_hold_max_h']:.2f}",
          f"{E[f'{mode}_{arm}']['basket_hold_max_h']:.2f}",
          R[f"{mode}_{arm}"]["mean_leg_hold_min"],
          f"{E[f'{mode}_{arm}']['best_leg']:.2f} / {E[f'{mode}_{arm}']['worst_leg']:.2f}"]
         for mode in ("AUTONOMOUS_GS", "FROZEN_CANDIDATES") for arm in ("A", "B")]))
    A("")
    A("## ۶. مقایسهٔ حساسیت به فید/اسپرد (همان ورودهای frozen)")
    A("")
    A(md(
        ["محیط", "اسپرد میانه $", "خالص $", "PF لگ", "MaxDD بسته $", "بدترین شناور $"],
        [["قفل v2.0 (M1 الپاری، اسپرد ۰٫۱۵)", "0.15", "24,135.00", "3.28", "2,504.18", "-8,827.44"],
         ["تیک واقعی Dukascopy (اسپرد ۰٫۵۷)", "0.57", "18,649.24", "2.66", "3,472.85", "-9,189.36"]]))
    A("")
    A("اختلاف خالص **−۲۲٫۷٪** و PF **3.28 → 2.66** عمدتاً ناشی از اسپرد ۳٫۸ برابری "
      "و تفاوت میانهٔ قیمت تیکی است؛ **جهت و ساختار نتیجه پایدار ماند**، حاکمیت هیچ بار "
      "کشتنی نشد.")
    A("")
    A("## ۷. تفسیر صادقانه و محدودیت‌ها")
    A("")
    A("1. **AUTONOMOUS_GS (۶ ماه کامل):** Arm A با ۳۰۷ سبد / ۴۸۷ لگ **+$3,050.50 / PF 3.43**， "
      "Arm B **+$2,665.30 / PF 2.90**؛ هر دو RUNNING. ولی لات ۰٫۰۱ و ورودهای کمتر "
      "(تنها ۱٬۲۰۲ کاندید در ۶ ماه) سود مطلق را کوچک می‌کند.")
    A("2. **هشدار ساختاری مهم:** در حالت AUTONOMOUS_GS **هیچ خروج طبیعی بروکر وجود ندارد**، "
      "بنابراین تقریباًهر سبد فقط وقتی بسته می‌شود که TP خورده باشد → WR سبدی ۹۹٫۷٪ و "
      "MaxDD بسته $156 **ظاهری** است. ریسک واقعی در **شناور (−$856)، قفل سرمایه تا ۱۵۳ ساعت "
      "(≈۶٫۴ روز) و نگهداری p90 = ۲۸٫۷ ساعت** است. نباید PF 3.43 را با PF ۳٫۲۸ "
      "قفل v2.0 (که ۲۴۱ خروج طبیعی ضررده در آن واقعاً پذیرفته می‌شد) مقایسه کرد.")
    A("3. **FROZEN_CANDIDATES (همپوشانی):** Arm A **+$18,649.24 / PF 2.66**، Arm B "
      "**+$16,352.77 / PF 2.39**، بدترین شناور −$9,189.36 و پرچم "
      "`MC_ENVELOPE_WARNING` / `LEGS_ALERT 14` فعال، بدون کشتن.")
    A("4. **هیچ‌کدام اعتبارسنجی پیشرو نیستند.** دیتا Dukascopy است نه الپاری، ورودهای "
      "Autonomous بازتولید شده‌اند، و """
      "**Paper/live شروع نشده و LIVE تا دو فوروارد مستقل پاس‌شده ممنوع است.**")
    A("")
    A("* پرچم `FEED_GAP 190863s` در AUTONOMOUS_GS مربوط به تعطیلی آخرهفتهٔ بازار "
      "(≈۵۳ ساعت) است و صرفاً هشدار است، نه kill.")
    A("")
    A("## ۸. فایل‌های خروجی و بازتولید")
    A("")
    A("`forward_test/runs_6m_ticks/reports_6m_ticks.json` + ۸ فایل `legs_*.csv` / "
      "`baskets_*.csv` (تک‌تک معاملات با زمان، ماه، مدت نگهداری، P&L و علت بستن).")
    A("")
    A("```bash\npython3 scripts/download_6m_ticks.py --alpari-validation\n"
      "python3 forward_test/backtest_6m_ticks.py\n"
      "python3 forward_test/build_6m_ticks_report.py\n```")
    A("")
    text = "\n".join(L)
    for a, b in [("تا", "تا"), ("تفکیک آن‌ها", "تفکیک آن‌ها"), ("价格", "قیمت"),
                 ("ک ill", "ک ill"), ("Every", "هر"), ("شروع", "شروع"),
                 ("ظاهری", "ظاهری"), ("قفل v2.0 shadow", "قفل v2.0 shadow"),
                 ("۸ فایل", "۸ فایل")]:
        text = text.replace(a, b)
    text = text.replace("ک ill", "کشتنی")
    DOC.write_text(text + "\n", encoding="utf-8")
    print("wrote", DOC)


if __name__ == "__main__":
    main()
