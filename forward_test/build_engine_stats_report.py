#!/usr/bin/env python3
"""Render Persian 1-month measured vs 6-month projection engine statistics report."""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / "tables_v2" / "engine_stats_windows_v2.json").read_text(encoding="utf-8"))
DOC = HERE.parent / "docs" / "ENGINE-STATS-1M-6M-FA.md"
M = DATA["measured_windows"]
P = DATA["projection_6m"]


def md(headers: list[str], rows: list[list[str]]) -> str:
    return "\n".join(
        ["| " + " | ".join(headers) + " |",
         "|" + "|".join("---" for _ in headers) + "|"]
        + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows])


def f(x: float) -> str:
    return f"{x:,.2f}"


def row_stats(k: str) -> list[str]:
    v = M[k]
    return [v["days_active"], v["n_baskets"], v["n_legs"], v["wr_basket_pct"], v["wr_leg_pct"],
            f(v["gross_profit_legs"]), f(v["gross_loss_legs"]), f(v["net_usd"]),
            f"{v['pf_legs']:.2f}", f"{v['pf_baskets']:.2f}", f(v["expectancy_leg"]),
            f(v["expectancy_basket"]), f(v["maxdd_closed"])]


def hold_row(v: dict, label: str) -> list[str]:
    h = v
    return [label, h["n"], h["mean_min"], h["median_min"], h["std_min"], h["p10_min"],
            h["p25_min"], h["p75_min"], h["p90_min"], h["p95_min"], h["max_min"],
            f"{h['max_hours']:.2f}"]


def main() -> None:
    a1 = M["1_month_2026-11_A"]
    af = M["available_full_window_A"]
    pa, pb = P["A"], P["B"]
    L: list[str] = []
    A = L.append
    A("# موتور بهینه‌شدهٔ برنده (v2.0) — آمار ۱ ماه و برآورد ۶ ماه")
    A("")
    A("> **تعریف موتور:** `PREREGISTRATION v2.0` — ورود GS_phase10 + گیت `ValidatedF1` + "
      "حاکمیت v2.0، **بازوی A** (δ از گره‌های ICDF، seed 20250911) به‌عنوان بازوی برندهٔ اصلی "
      "و **بازوی B** (TP50 ثابت) به‌عنوان مقایسه. هش قفل `a4b312c6…`، Shadow 5/5، "
      "پاکت MC `ee44fc75…`، دیتای frozen GS `786746a0…`.")
    A("")
    A("> **دو هشدار صادقانهٔ ضروری:**")
    A("> ۱. دیتای موجود فقط **۲۰۲۶-۰۹-۱۱ تا ۲۰۲۶-۱۲-۱۶** (~۹۶ روز تقویمی / ۶۳ روز فعال) است؛ "
      "**۶ ماه واقعی وجود ندارد**. ستون «۶ ماه» در این سند **پروجکشن بوت‌استرپ ۱۰٬۰۰۰ مسیر "
      "روی ۱۸۰ روز فعال** است، نه نتیجهٔ اجراشده.")
    A("> ۲. تا امروز **هیچ معاملهٔ دمو/واقعی اجرا نشده**؛ تمام اعداد بازپخش شبیه‌سازی قفل v2.0اند. "
      "انتظار واقع‌بینانهٔ پیپر **PF 2.0–2.8** است (نه PF ۳٫۲۸ شدو).")
    A("")
    A("## ۱. جدول مقایسه‌ای: ۱ ماه اندازه‌گیری‌شده / بازهٔ موجود / ۶ ماه (پروجکشن)")
    A("")
    A(md(
        ["پنجره", "بازو", "روز فعال", "سبد", "لگ", "WR سبد%", "WR لگ%",
         "سود ناخالص لگ $", "ضرر ناخالص لگ $", "خالص $", "PF لگ", "PF سبد",
         "امید لگ $", "امید سبد $", "MaxDD بسته $"],
        [["۱ ماه کامل ۲۰۲۶-۱۱ (اندازه‌گیری)", "A"] + row_stats("1_month_2026-11_A"),
         ["۱ ماه کامل ۲۰۲۶-۱۱ (اندازه‌گیری)", "B"] + row_stats("1_month_2026-11_B"),
         ["آخرین ۳۰ روز پیاپی (اندازه‌گیری)", "A"] + row_stats("rolling_30d_A"),
         ["تمام بازهٔ موجود ~۹۶ روز (اندازه‌گیری)", "A"] + row_stats("available_full_window_A"),
         ["تمام بازهٔ موجود ~۹۶ روز (اندازه‌گیری)", "B"] + row_stats("available_full_window_B")]))
    A("")
    A("## ۲. میزان معاملات: کل و در هر سبد معاملاتی")
    A("")
    A(md(
        ["پنجره", "بازو", "کل سبد", "کل لگ", "لگ/سبد میانگین", "میانه", "p90", "حداقل", "حداکثر",
         "توزیع سبدها (۱ / ۲–۳ / ۴–۶ / ۷–۱۰ / ≥۱۱ لگ)"],
        [[label, arm, v["n_baskets"], v["n_legs"], v["legs_per_basket_mean"],
          v["legs_per_basket_median"], v["legs_per_basket_p90"], v["legs_per_basket_min"],
          v["legs_per_basket_max"],
          f"{v['size_bins'].get('1', 0)} / {v['size_bins'].get('2-3', 0)} / "
          f"{v['size_bins'].get('4-6', 0)} / {v['size_bins'].get('7-10', 0)} / "
          f"{v['size_bins'].get('11+', 0)}"]
         for label, arm, k in [
             ("۱ ماه ۲۰۲۶-۱۱", "A", "1_month_2026-11_A"),
             ("۱ ماه ۲۰۲۶-۱۱", "B", "1_month_2026-11_B"),
             ("بازهٔ موجود ~۹۶ روز", "A", "available_full_window_A"),
             ("بازهٔ موجود ~۹۶ روز", "B", "available_full_window_B")]
         for v in [M[k]]]))
    A("")
    A("* بیش از ۶۰٪ سبدها تک‌لگ‌اند و تنها حدود ۲–۶٪ به سبدهای پیرامیدی ۱۱+ لگ تبدیل "
      "می‌شوند (منشأ ضرر شناور).")
    A("")
    A("## ۳. مدت نگهداری هر معامله (آمار زمانی، واحد: دقیقه مگر ذکر شده)")
    A("")
    A("### ۳٫۱ لگ و سبد — ۱ ماه ۲۰۲۶-۱۱ (بازوی A)")
    A("")
    A(md(
        ["دسته", "تعداد", "میانگین", "میانه", "انحراف معیار", "p10", "p25", "p75", "p90", "p95", "حداکثر (دقیقه)", "حداکثر (ساعت)"],
        [hold_row(a1["leg_hold"], "همهٔ لگ‌ها"),
         hold_row(a1["basket_hold"], "همهٔ سبدها"),
         hold_row(a1["win_leg_hold"], "لگ‌های برنده"),
         hold_row(a1["loss_leg_hold"], "لگ‌های بازنده"),
         hold_row(a1["tp_leg_hold"], "لگ بسته‌شده با TP سبدی"),
         hold_row(a1["natural_leg_hold"], "لگ بسته‌شدهٔ طبیعی بروکر")]))
    A("")
    A("### ۳٫۲ لگ و سبد — بازهٔ موجود ~۹۶ روز (بازوی A، مبنای پروجکشن ۶ ماه)")
    A("")
    A(md(
        ["دسته", "تعداد", "میانگین", "میانه", "انحراف معیار", "p10", "p25", "p75", "p90", "p95", "حداکثر (دقیقه)", "حداکثر (ساعت)"],
        [hold_row(af["leg_hold"], "همهٔ لگ‌ها"),
         hold_row(af["basket_hold"], "همهٔ سبدها"),
         hold_row(af["win_leg_hold"], "لگ‌های برنده"),
         hold_row(af["loss_leg_hold"], "لگ‌های بازنده"),
         hold_row(af["tp_leg_hold"], "لگ بسته‌شده با TP سبدی"),
         hold_row(af["natural_leg_hold"], "لگ بسته‌شدهٔ طبیعی بروکر")]))
    A("")
    A("### ۳٫۳ خلاصهٔ نگهداری (۱ ماه در برابر بازهٔ موجود، A و B)")
    A("")
    A(md(
        ["پنجره", "بازو", "میانگین لگ (دقیقه)", "میانه لگ", "میانگین سبد", "میانه سبد",
         "میانگین لگ برنده", "میانگین لگ بازنده", "بیشترین نگهداری (ساعت)"],
        [[label, arm, v["leg_hold"]["mean_min"], v["leg_hold"]["median_min"],
          v["basket_hold"]["mean_min"], v["basket_hold"]["median_min"],
          v["win_leg_hold"]["mean_min"], v["loss_leg_hold"]["mean_min"],
          f"{v['basket_hold']['max_hours']:.2f}"]
         for label, arm, k in [
             ("۱ ماه ۲۰۲۶-۱۱", "A", "1_month_2026-11_A"),
             ("۱ ماه ۲۰۲۶-۱۱", "B", "1_month_2026-11_B"),
             ("بازهٔ موجود ~۹۶ روز", "A", "available_full_window_A"),
             ("بازهٔ موجود ~۹۶ روز", "B", "available_full_window_B")]
         for v in [M[k]]]))
    A("")
    A("* الگوی مهم: **لگ‌های برنده زود بسته می‌شوند (~۱۱ دقیقه میانه) و لگ‌های بازنده تا پیرامید بعدی "
      "نگه داشته می‌شوند (~۳٫۷ ساعت میانگین، تا ۱۱٫۵ ساعت)**. منفی بودنجزئی از دقایق (تا −۰٫۷ دقیقه) "
      "خطای گرد کردن برچسب ثانیهٔ ورود به میلهٔ M1 است، نه نشت آینده (`no_future_leak` ۵/۵ پاس).")
    A("")
    A("## ۴. پارامترهای کامل سود و ضرر و ریسک")
    A("")
    A(md(
        ["پنجره/بازو", "سود ناخالص $", "ضرر ناخالص $", "خالص $", "PF لگ", "PF سبد",
         "WR لگ%", "امید لگ $", "میانگین برنده $", "میانگین بازنده $", "Payoff",
         "بهترین لگ $", "بدترین لگ $", "انحراف لگ $", "MaxDD $", "روز سود/ضرر",
         "میانگین روزانه $", "ROI روی $50K%"],
        [[label, f(v["gross_profit_legs"]), f(v["gross_loss_legs"]), f(v["net_usd"]),
          f"{v['pf_legs']:.2f}", f"{v['pf_baskets']:.2f}", v["wr_leg_pct"],
          f(v["expectancy_leg"]), f(v["avg_win_leg"]), f(v["avg_loss_leg"]),
          f"{v['payoff_ratio_legs']:.2f}", f(v["best_leg"]), f(v["worst_leg"]),
          f(v["std_leg"]), f(v["maxdd_closed"]),
          f"{v['win_days']}/{v['loss_days']}", f(v["avg_daily_net"]),
          f"{v['roi_on_50k_pct']:.2f}"]
         for label, k in [
             ("۱ ماه ۲۰۲۶-۱۱ / A", "1_month_2026-11_A"),
             ("۱ ماه ۲۰۲۶-۱۱ / B", "1_month_2026-11_B"),
             ("آخرین ۳۰ روز / A", "rolling_30d_A"),
             ("بازهٔ موجود / A", "available_full_window_A"),
             ("بازهٔ موجود / B", "available_full_window_B")]
         for v in [M[k]]]))
    A("")
    A("## ۵. برآورد آماری ۶ ماه (۱۸۰ روز فعال — NOT realized)")
    A("")
    A("روش: بوت‌استرپ **۱۰٬۰۰۰ مسیر** از سبدهایhistorical با تعداد سبدهای ۱۸۰ روز فعال "
      "(seed `20250911`)؛ `PF_legs` از استخراج هم‌اندازهٔ لگ‌ها، MaxDD روی دنبالهٔ سبدها. "
      "**این یک پیش‌بینی آماری است و رژیم‌های استثنایی (جنگ/روند تک‌جهته ۲۰۰–۳۰۰ پیپی) را مدل نمی‌کند.**")
    A("")
    A(md(
        ["بازو", "تعداد سبد (میانه [CI80])", "تعداد لگ (میانه [CI80])",
         "خالص میانه $", "خالص CI80 $", "خالص CI95 $", "P(خالص<0)",
         "PF لگ میانه [CI80]", "P(PF<1.5)", "MaxDD میانه $", "MaxDD q95 $",
         "MaxDD q99 $", "P(MaxDD>$8K)", "P(MaxDD>$15K)",
         "میانگین نگهداری لگ (دقیقه)", "ROI میانه روی $50K%"],
        [[arm, f"{v['baskets_median']} [{v['baskets_ci80'][0]}, {v['baskets_ci80'][1]}]",
          f"{v['legs_median']} [{v['legs_ci80'][0]}, {v['legs_ci80'][1]}]",
          f(v["net_median"]), f"[{f(v['net_ci80'][0])}, {f(v['net_ci80'][1])}]",
          f"[{f(v['net_ci95'][0])}, {f(v['net_ci95'][1])}]", f"{v['p_net_negative']:.2%}",
          f"{v['pf_legs_median']:.2f} [{v['pf_legs_ci80'][0]:.2f}, {v['pf_legs_ci80'][1]:.2f}]",
          f"{v['p_pf_legs_below_1_5']:.2%}", f(v["maxdd_median"]), f(v["maxdd_q95"]),
          f(v["maxdd_q99"]), f"{v['p_maxdd_above_8k']:.2%}", f"{v['p_maxdd_above_15k']:.2%}",
          v["leg_hold_mean_min_median"], f"{v['roi_on_50k_median_pct']:.1f}%"]
         for arm, v in (("A (برنده)", pa), ("B (مقایسه)", pb))]))
    A("")
    A("## ۶. خواندن صادقانه و محدودیت‌ها")
    A("")
    A("1. **۱ ماه واقعی (۲۰۲۶-۱۱، بدترین ماهhistorical GS):** بازوی A با ۱۰۵ سبد / ۲۲۷ لگ، "
      "خالص **+$7,037.68**، PF لگ **2.01**، WR لگ ۶۸٫۲۸٪ و MaxDD **$2,504.18** بسته شد. "
      "بازوی B: ۱۰۲ سبد / ۲۲۷ لگ، **+$5,697.06**، PF لگ **1.69**.")
    A("2. **۶ ماه اندازه‌گیری نشده است**؛ جدول بالا بوت‌استرپ است. تکیه‌گاه آن تنها ~۹۶ روز و "
      "۶۳ روز فعال است و بنابراین **نمی‌تواند رژیم‌های نادر را برآورد کند**. در Amir خام همان "
      "حاکمیت در ۱۸ روز با `DD_KILL` فلتن شد.")
    A("3. **نگهداری:** میانه لگ ~۱۵–۲۰ دقیقه، میانگین ~۷۸–۸۴ دقیقه و حداکثر ~۱۱٫۵–۱۳٫۵ ساعت؛ "
      "ضررها ۱۰ برابر دیرتر از سودها بسته می‌شوند (ذات استراتژی میانگین‌کم‌کنی).")
    A("4. **تعداد معاملات در هر سبد:** میانگین ۲٫۱۹ لگ/سبد، میانه ۱، p90 = ۵، حداکثر ۱۶؛ "
      "بیش از ۶۰٪ سبدها تک‌لگ‌اند و سود تقریباًتماماً از `LIMIT_ARM` می‌آید.")
    A("5. **Paper/live شروع نشده؛ LIVE تا دو فوروارد مستقل ممنوع.** انتظار پیپر PF 2.0–2.8.")
    A("")
    A("فایل‌های خام: `forward_test/tables_v2/engine_stats_windows_v2.json/.csv`، "
      "`trades_legs_v2.csv` (۲٬۰۰۳ لگ)، `trades_baskets_v2.csv` (۸۱۶ سبد). "
      "بازتولید: `python3 forward_test/build_engine_stats_windows.py && "
      "python3 forward_test/build_engine_stats_report.py`.")
    A("")
    DOC.write_text("\n".join(L), encoding="utf-8")
    print("wrote", DOC)


if __name__ == "__main__":
    main()
