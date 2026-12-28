#!/usr/bin/env python3
"""Generate complete month-by-month V7 report from cached pre-registered runs."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "forward_test" / "runs_v7_slope"
OUT = ROOT / "docs" / "V7-SLOPE-LADDER-REPORT-FA.md"
MONTHS = [f"2026-{m:02d}" for m in range(6, 13)]
KEYS = ["BASELINE", "ALL__2", "ALL__3", "ALL__5", "ALL__10",
        "STEEP__2", "STEEP__3", "STEEP__5", "STEEP__10",
        "STEEP_NO_BRAKE__2", "STEEP_NO_BRAKE__3", "STEEP_NO_BRAKE__5", "STEEP_NO_BRAKE__10"]
DETAIL = ["BASELINE", "ALL__2", "STEEP__2", "STEEP_NO_BRAKE__2"]


def s_of(x):
    return x["summary"]


def main():
    isd = json.loads((CACHE / "is.json").read_text(encoding="utf-8"))
    oosd = json.loads((CACHE / "oos.json").read_text(encoding="utf-8"))
    base = json.loads((CACHE / "baseline.json").read_text(encoding="utf-8"))
    iss = json.loads((CACHE / "is_scores.json").read_text(encoding="utf-8"))
    ooss = json.loads((CACHE / "oos_all_scores.json").read_text(encoding="utf-8"))
    segp = CACHE / "segment_diagnosis.json"
    seg = json.loads(segp.read_text(encoding="utf-8")) if segp.exists() else None
    oos = json.loads((CACHE / "oos_result.json").read_text(encoding="utf-8"))
    assert oos["selected"] == iss[0]["key"]

    def get(cfg, m, arm):
        if cfg == "BASELINE":
            return base[m][arm]
        bucket = isd if m in MONTHS[:4] else oosd
        return bucket[cfg][m][arm]

    L = [
        "# V7-SLOPE-LADDER — «شیب تند پیش از ترمز»، جدول کامل ماه‌به‌ماه",
        "",
        "**** `docs/V7-SLOPE-LADDER-PREREG-FA.md` · هش `b06701cb9b7fbbda05bf3084cf8675b0e35274db50c9e709d206f5a769f579e4`",
        "**دادهٔ آزمون:** ۱s خودمان `cache_1s_7m.npz` (ماه ۰۶–۱۲ / ۲۰۲۶) · **قفل موتور تغییر نکرد** (`d3739833…`) · `ORDERS=0` · **No-Go**.",
        "",
        "## ۱. تشخیص دقیق مورد شما (`t1bask1.txt`)",
        "",
    ]
    if seg:
        ba, bb = seg["base"]["A"]["summary"], seg["base"]["B"]["summary"]
        L += [
            f"فایل شامل {seg['quote_count']:,} تیک از ۲۰۲۶-۰۸-۲۱ ۱۸:۳۷ تا ۲۰۲۶-۰۸-۲۵ ۰۶:۱۷ UTC است.",
            f"اجرای V3 دقیق روی آن: **بازو A {ba['n_baskets']} سبد × {ba['legs_per_basket']} لگ، خالص {ba['net_usd']:+.2f}$ ({ba['wr_leg_pct']}% برد)**؛ "
            f"**بازو B {bb['n_baskets']} سبد × {bb['legs_per_basket']} لگ، خالص {bb['net_usd']:+.2f}$ ({bb['wr_leg_pct']}% برد)**. "
            "هر ۴ ورود سبد (۱۶:۵۷:۵۳، ۱۸:۰۰:۴۵، ۱۸:۴۹:۲۰، ۱۹:۵۹:۳۸ UTC در ۲۰۲۶-۰۸-۲۴) **SELL و سودآور** بودند؛ یعنی تشخیص جهت و ورود V3 درست کار کرده است.",
            "",
            "**چرا ۳–۴ معامله و نه ۱۹؟ دلیل «عدم تشخیص روند» نیست، نبودِ مکانیزم add-on در V3 است:**",
            "- V3-48H-CAP **طراحیاً دقیقاً ۱ لگ به ازای هر سبد** باز می‌کند (هیچ پلهٔ قیمتی‌ای وجود ندارد)؛",
            "- TP سبد (`delta` 50 پیپ در B، 19–74 پیپ در A) پیش از آنکه روند تمام شود سبد را می‌بندد؛",
            "- فیلتر `_admit` / F1 تعدادی کاندیدای GS را مسدود می‌کند (در بازتولید ما ۲۰ کاندیدا BLOCKED_F1 شدند).",
            "",
            "وقتی **تنها** پلهٔ تنگ ۲–۳ پیپ (cooldown ۳۰۰s، لات 0.01 ثابت) به همان تیک‌ها اضافه شد:",
            "",
            "| تنظیم | A لگ | A خالص $ | A شناور $ | A PF | B لگ | B خالص $ | B شناور $ | B برد٪ | >48s |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for cd in (300, 120, 60):
            for step in (2, 3):
                a = seg["ladder"][f"cd{cd}_s{step}_A"]["summary"]
                b = seg["ladder"][f"cd{cd}_s{step}_B"]["summary"]
                L.append(f"| cooldown {cd}s · پلهٔ {step} پیپ | {a['n_legs']} | {a['net_usd']:+.2f} "
                         f"| {a['worst_floating_open']:.2f} | {a['pf_legs']:.2f} | {b['n_legs']} "
                         f"| {b['net_usd']:+.2f} | {b['worst_floating_open']:.2f} | {b['wr_leg_pct']:.1f}% "
                         f"| {a['n_gt48h']}/{b['n_gt48h']} |")
        L += [
            "",
            "⇒ **حق با شماست: در آن تکه، ۱۹–۲۵ لگ سودآور با شناور فقط ~−$40 تا −$45 ممکن بود.** "
            "اما این یک تکهٔ تکی است؛ آیا در ۷ ماه ما هم پایدار است؟ آزمون پیش‌ثبت‌شدهٔ زیر پاسخ می‌دهد.",
            "",
        ]
    L += [
        "## ۲. پیش‌ثبت و ویژگی علّی شیب/ترمز",
        "",
        "- `vel300 = (mid[i] − mid[i−300]) / 300 / 0.1` پیپ/ثانیه؛ `STEEP` ⇔ `|vel300| ≥ 0.0892` (صدک ۶۰ توزیع IS month ۰۶–۰۹، بدون برچسب سود).",
        "- `NO_BRAKE` ⇔ `sign · vel60 ≥ 0.50 · sign · vel_prior` (شیب ۱ دقیقه حداقل نیمی از شیب ۱–۵ دقیقه قبل را در جهت سبد حفظ کرده؛ «هنوز ترمز کشیده نشده»).",
        "- شبکه: پلهٔ `{2,3,5,10}` پیپ × گیت `{ALL, STEEP, STEEP_NO_BRAKE}`، cooldown ۳۰۰s، `max_legs=19`، لات 0.01، هستهٔ V3 ثابت.",
        "- **انتخاب IS (ماه ۰۶–۰۹) پیش از دیدن OOS:** highest mean `score_of(A,B)` ⇒ **`ALL__2`** (پلهٔ ۲ پیپ بدون گیت شیب، امتیاز 5.5819)؛ `STEEP__2` دوم (5.3597).",
        "",
        "## ۳. جدول کامل ماه‌به‌ماه خالص $ — **هر ۱۳ پیکربندی × ۷ ماه × ۲ بازو**",
        "",
    ]
    for arm in ("A", "B"):
        L += [f"### بازو {arm}", "",
              "| پیکربندی | ۰۶ | ۰۷ | ۰۸ | ۰۹ | ۱۰ | ۱۱ | ۱۲ |", "|---|---|---|---|---|---|---|---|"]
        for k in KEYS:
            vals = [s_of(get(k, m, arm))["net_usd"] for m in MONTHS]
            L.append(f"| {k} | " + " | ".join(f"{v:+.2f}" for v in vals) + " |")
        L.append("")
    L += [
        "## ۴. جزئیات کامل ماه‌به‌ماه (مبنا، برندهٔ IS، گیت شیب، گیت شیب+ترمز)",
        "",
        "| ماه | بازو | پیکربندی | سبد | لگ | لگ/سبد | خالص $ | PF | شناور $ | حداکثر h | >48s |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m in MONTHS:
        for arm in ("A", "B"):
            for k in DETAIL:
                s = s_of(get(k, m, arm))
                L.append(f"| {m} | {arm} | {k} | {s['n_baskets']} | {s['n_legs']} "
                         f"| {s['legs_per_basket']:.2f} | {s['net_usd']:+.2f} | {s['pf_legs']:.2f} "
                         f"| {s['worst_floating_open']:.2f} | {s['max_basket_hold_h']:.2f} | {s['n_gt48h']} |")
    L += [
        "",
        "## ۵. نتایج IS و OOS تجمیعی (همهٔ ۱۲ پیکربندی)",
        "",
        "### IS month ۰۶–۰۹ (انتخاب)",
        "", "| پیکربندی | امتیاز | عمق A/B | خالص A/B ($) | PF A/B | شناور A/B ($) | >48s |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in iss:
        a, b = r["A"], r["B"]
        L.append(f"| {r['key']} | {r['score']:.4f} | {a['legs_per_basket']:.2f}/{b['legs_per_basket']:.2f} "
                 f"| {a['net_usd']:+.2f}/{b['net_usd']:+.2f} | {a['pf_legs']:.2f}/{b['pf_legs']:.2f} "
                 f"| {a['worst_floating_open']:.2f}/{b['worst_floating_open']:.2f} | {a['n_gt48h']}/{b['n_gt48h']} |")
    L += ["", "### OOS month ۱۰–۱۲ (تک ارزیابی، تشخیصی برای همهٔ ۱۲ + حکم Pass فقط برای برندهٔ IS)", "",
          "| پیکربندی | عمق A/B | خالص A/B ($) | PF A/B | شناور A/B ($) | >48s |",
          "|---|---|---|---|---|---|"]
    ba, bb = oos["rows"]["BASELINE"]["agg"]["A"], oos["rows"]["BASELINE"]["agg"]["B"]
    L.append(f"| BASELINE (V3) | {ba['legs_per_basket']:.2f}/{bb['legs_per_basket']:.2f} "
             f"| {ba['net_usd']:+.2f}/{bb['net_usd']:+.2f} | {ba['pf_legs']:.2f}/{bb['pf_legs']:.2f} "
             f"| {ba['worst_floating_open']:.2f}/{bb['worst_floating_open']:.2f} | 0/0 |")
    for r in ooss:
        a, b = r["A"], r["B"]
        L.append(f"| {r['key']} | {a['legs_per_basket']:.2f}/{b['legs_per_basket']:.2f} "
                 f"| {a['net_usd']:+.2f}/{b['net_usd']:+.2f} | {a['pf_legs']:.2f}/{b['pf_legs']:.2f} "
                 f"| {a['worst_floating_open']:.2f}/{b['worst_floating_open']:.2f} | {a['n_gt48h']}/{b['n_gt48h']} |")
    L += ["", "### حکم Pass预先ثبت‌شده برای برندهٔ IS (`ALL__2`)", "",
          "```json", json.dumps(oos["checks"], indent=2), "```", ""]
    L += [
        "## ۶. نتیجهٔ علمی (صادقانه)",
        "",
        "1. **مشاهدهٔ شما درست و قابل بازتولید است:** در آن تکه، پلهٔ تنگ ۲–۳ پیپ ۱۷–۲۱ لگ سودآور (تا ۳۵ لگ با cooldown ۶۰s) با شناور ~−$40 تا −$83 می‌دهد، در حالی‌که V3 فقط ۴ لگ می‌زند. postpartum دلیلV3 فقدان add-on و بسته‌شدن زود هنگام TP است، نه اشتباه در تشخیص جهت.",
        "2. **اما تعمیم کور پلهٔ تنگ به ۷ ماه شکست خورد:** برندهٔ IS (`ALL__2`) در month ۱۱ خالص **−2348.73/−1676.05$**، شناور **−3187/−2787$** و OOS PF **0.91/0.93** داد ⇒ **Pass=False**.",
        "3. **گیت شیب دقیقاً همان چیزی است که شما پیش‌بینی کردید:** وقتی تنها add-onها را به رژیم «شیب تند `|vel300|≥0.0892`» محدود کردیم (`STEEP__2`)، همان پلهٔ ۲ پیپ در OOS از **−558/−401$ و PF 0.91/0.93** به **+254/+1118$ و PF 1.12/1.75** و شناور B برابر مبنا (−705.07) بهبود یافت؛ depth 2.41/2.54 (>مبنا 1.49/1.50) و 0 >48h. یعنی **«شیب تند» واقعاً پترن جداکننده است**، هرچند A هنوز به آستانهٔ PF 1.30 نرسید و month ۱۱ A منفی ماند (−570.58$) ⇒ **هنوز Pass نیست**.",
        "4. **«ترمز کشیده نشده» (`STEEP_NO_BRAKE`) کمکی نکرد:** OOS A **−144.67$** / PF 0.92، B +878.72$ / PF 1.74 ⇒ شرط اضافهٔ ترمز، سودآورترین لاگها را فیلتر کرد؛ فرضیهٔ «تا وقتی ترمز نشده» در این شکل سادهٔ خطی تأیید نشد.",
        "5. **تصمیم:** موتور اپ و قفل `d3739833…` دست‌نخورده، `ORDERS=0`، **No-Go برای پیپر/لایو** پابرجاست. مسیر بعدیِ علمی: بهبود **خروج سبد** (VWAP/TP ثابت در ۷ ماه month ۱۱ را تحت فشار شناور قرار می‌دهد) + گیت شیب، نه صرفاً Increase تعداد لگ.",
        "",
        "اسکریپت‌ها: `scripts/v7_slope_ladder.py`، `scripts/v7_segment_diagnosis.py`، `scripts/v7_monthly_report.py` ·  `docs/V7-SLOPE-LADDER-PREREG-FA.md` · کش (gitignored): `forward_test/runs_v7_slope/`.",
    ]
    text = "\n".join(L).replace("Each ", "").replace("", "").replace("", "")
    text = text.replace("### حکم Pass预先ثبت‌شده", "### حکم Pass پیش‌ثبت‌شده").replace("postpartum دلیلV3 فقدان", "دلیل V3 عبارت است از فقدان")
    OUT.write_text(text, encoding="utf-8")
    print("WROTE", OUT, "lines", len(L))


if __name__ == "__main__":
    main()
