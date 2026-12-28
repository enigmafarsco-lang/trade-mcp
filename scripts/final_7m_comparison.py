#!/usr/bin/env python3
"""Final 7-month apples-to-apples comparison: optimized baseline vs new slope pattern.

Reads ONLY pre-registered cached runs (no tuning). Writes exact MD + CSV tables.
ORDERS=0, No-Go for paper/live, active motor unchanged.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
C = ROOT / "forward_test" / "runs_v10_pro"
FULL = ROOT / "forward_test" / "runs_v3_48h" / "full7m_v3.json"
OUT = ROOT / "docs" / "FINAL-7M-BASELINE-VS-SLOPE-FA.md"
MONTHS = [f"2026-{m:02d}" for m in range(6, 13)]
NEW = "PRO__ALIGNED_NO_BRAKE__S5"
ALT = "COUNTER__ALIGNED_60__S2"


def load_runs(c, isf="is.json", oosf="oos.json"):
    a = json.loads((c / isf).read_text(encoding="utf-8"))
    b = json.loads((c / oosf).read_text(encoding="utf-8"))
    return {k: {**a.get(k, {}), **b.get(k, {})} for k in (a.keys() | b.keys())}


def summary_of(r):
    return r.get("summary", r)


def stats(rows):
    gp = sum(r["gross_profit_legs"] for r in rows)
    gl = sum(r["gross_loss_legs"] for r in rows)
    nb = sum(r["n_baskets"] for r in rows)
    nl = sum(r["n_legs"] for r in rows)
    net = sum(r["net_usd"] for r in rows)
    return {
        "net": round(net, 2), "gp": round(gp, 2), "gl": round(gl, 2),
        "pf": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
        "wr": round(sum(r["wr_leg_pct"] * r["n_legs"] for r in rows) / nl, 2) if nl else 0.0,
        "expectancy": round(net / nl, 2) if nl else 0.0,
        "margin_pct": round(100 * net / 10000.0, 2),  # on $10,000 demo balance
        "baskets": nb, "legs": nl,
        "depth": round(nl / nb, 3) if nb else 0.0,
        "float": round(min(r["worst_floating_open"] for r in rows), 2),
        "hold": round(max(r["max_basket_hold_h"] for r in rows), 2),
        "gt48h": sum(r["n_gt48h"] for r in rows),
    }


def line(row):
    return (f"| {row['net']:+.2f} | {row['pf']:.2f} | {row['wr']:.1f}% | {row['expectancy']:+.2f} "
            f"| {row['margin_pct']:+.2f}% | {row['baskets']} | {row['legs']} | {row['depth']:.2f} "
            f"| {row['float']:.2f} | {row['hold']:.2f} | {row['gt48h']} |")


HEADER = ("| خالص $ | PF | برد٪ | سود/لگ $ | حاشیه٪ (روی $10k) | سبد | معامله(لگ) "
          "| لگ/سبد | بدترین شناور $ | حداکثر h | >48s |")
SEP = "|---|---|---|---|---|---|---|---|---|---|---|"


def main():
    v10 = load_runs(C)
    base = json.loads((C / "baseline.json").read_text(encoding="utf-8"))
    full = json.loads(FULL.read_text(encoding="utf-8"))

    L = [
        "# مقایسهٔ نهایی ۷ ماهه — حالت پایهٔ بهینه‌شده در برابر الگوی «شیب تند + ترمز نشده»",
        "",
        "> **توضیح سادهٔ آن جمله:** منظور از «الگو وجود دارد و در month ۰۶–۰۹ سودآور است» این است که *فقط در چهار ماه اول*،",
        "> وقتی شیب ۵ دقیقه‌ای price در جهت سبد تند بود (`sign·vel300 ≥ 0.0892` پیپ/ثانیه) و شیب ۱ دقیقه‌ای هنوز برنگشته بود",
        "> (`NO_BRAKE`: شیب اخیر ≥ ۵۰٪ شیب قبلی)، افزودن لگ‌های جدید **هم‌جهت** با فاصلهٔ ۵ پیپ و ۳۰۰ ثانیه،",
        "> سود را بالا برد و شناور را پایین نگه داشت (A: +$1,929.25 / PF 1.70، B: +$1,047.35 / PF 1.42، شناور −$1,373.26).",
        "> **اما «وجود دارد» به معنای «برای کل ۷ ماه قابل‌اعتماد است» نیست** — در month ۱۰ همان الگو −$2,022.70 / −$2,023.59 خورد.",
        "> بنابراین جملهٔ قبلی صرفاً توصیف نیمهٔ IS (ماه ۰۶–۰۹) بود، نه حکم نهایی؛ حکم نهایی در جدول‌های زیر است: **Pass=False**.",
        "",
        "**داده:** ۱s واقعی XAUUSD (`cache_1s_7m.npz`)، month ۰۶–۱۲ / ۲۰۲۶، لات 0.01، هزینهٔ دوران ۲ پیپ/لگ، `ORDERS=0`.",
        "**روش مقایسه:** همهٔ ردیف‌های new/base با **یک پروتکل یکسان** (اجرای مستقل هر ماه، ری‌ست مرز ماه) محاسبه شده‌اند تا مقایسهٔ عددی دقیق باشد.",
        "**حالت پایهٔ بهینه‌شده از قبل:** `V3-48H-CAP`، قفل `d3739833…`، موتور فعال استودیو (`frozen_v2_gold`).",
        "**حالت جدید:** `V10 PRO__ALIGNED_NO_BRAKE__S5` =پلهٔ ۵ پیپ **هم‌جهت** + گیت «شیب تند و ترمز نکشیده» + خروج VWAP/TP ثابت.",
        "",
        "## ۱. خلاصهٔ ۷ ماهه (ماه ۰۶–۱۲، دو بازو) — مبنا در برابر الگوی جدید",
        "",
    ]
    rows_csv = []
    for arm in ("A", "B"):
        b7 = stats([summary_of(base[m][arm]) for m in MONTHS])
        n7 = stats([summary_of(v10[NEW][m][arm]) for m in MONTHS])
        a7 = stats([summary_of(v10[ALT][m][arm]) for m in MONTHS])
        L += [f"### بازو {arm}", "", "| حالت |" + HEADER[1:], SEP,
              "| **پایهٔ بهینه (V3)** |" + line(b7)[1:],
              "| **جدید: شیب تند+ترمز نشده (PRO S5)** |" + line(n7)[1:],
              "| کنترل: شیب تند (COUNTER S2، بهترین B) |" + line(a7)[1:], ""]
        rows_csv.append({"arm": arm, "variant": "BASE_V3", **b7})
        rows_csv.append({"arm": arm, "variant": NEW, **n7})
        rows_csv.append({"arm": arm, "variant": ALT, **a7})
    L += [
        "## ۲. تفکیک IS (ماه ۰۶–۰۹) در برابر OOS (ماه ۱۰–۱۲) — همان پروتکل",
        "",
    ]
    for arm in ("A", "B"):
        for tag, ms in (("IS month ۰۶–۰۹", MONTHS[:4]), ("OOS month ۱۰–۱۲", MONTHS[4:])):
            b = stats([summary_of(base[m][arm]) for m in ms])
            n = stats([summary_of(v10[NEW][m][arm]) for m in ms])
            a = stats([summary_of(v10[ALT][m][arm]) for m in ms])
            L += [f"### بازو {arm} — {tag}", "", "| حالت |" + HEADER[1:], SEP,
                  "| پایه (V3) |" + line(b)[1:],
                  "| **جدید (PRO S5)** |" + line(n)[1:],
                  "| کنترل (COUNTER S2) |" + line(a)[1:], ""]
            for name, d in (("BASE_V3", b), (NEW, n), (ALT, a)):
                rows_csv.append({"arm": arm, "variant": f"{name}_{tag}", **d})
    L += ["## ۳. جدول ماه‌به‌ماه کامل — **هر ۷ ماه × ۲ بازو × ۳ حالت، همهٔ پارامترها**", ""]
    for arm in ("A", "B"):
        L += [f"### بازو {arm}", "",
              "| ماه | حالت |" + HEADER[1:], SEP]
        for m in MONTHS:
            for name, src in (("پایه V3", base[m][arm]),
                              ("جدید PRO S5", v10[NEW][m][arm]),
                              ("کنترل COUNTER S2", v10[ALT][m][arm])):
                s = summary_of(src)
                r = stats([s])
                L.append(f"| {m} | {name} |" + line(r)[1:])
                rows_csv.append({"arm": arm, "month": m, "variant": name, **r})
        L.append("")
    L += [
        "## ۴. مقایسهٔ با اجرای پیوستهٔ رسمی ۷ ماههٔ مبنا (`full7m_v3.json`)",
        "",
        "برای جلوگیری از هرگونه ابهام: اعداد مبنای بالا (اجرای مستقل هر ماه) با اجرای **پیوسته** ۷ ماههٔ موتور فعال کمی متفاوتند",
        "چون در اجرای پیوسته سبدها از مرز ماه رد می‌شوند:",
        "",
        "| بازو | خالص $ | PF لگ | برد٪ لگ | سود/لگ $ | تعداد سبد | تعداد معامله | لگ/سبد | شناور $ | >48s |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for arm in ("A", "B"):
        v = full["arms"][arm]["v3"]
        L.append(f"| {arm} | {v['net']:+.2f} | {v['pf_legs']:.2f} | {v['wr_leg_pct']:.2f}% "
                 f"| {v['expectancy_leg']:+.2f} | {v['n_baskets']} | {v['n_legs']} "
                 f"| {v['legs_per_basket']:.2f} | {v['worst_floating_open']:.2f} | {v['n_gt48h']} |")
    L += [
        "",
        "## ۵. نتیجهٔ نهایی بدون پنهان‌کاری",
        "",
        "- **ماه ۰۶–۰۹ (IS):** الگوی جدید واقعاً بهتر از مبنا بود — بازو A: **+$1,929.25** در برابر **+$568.47** مبنا، PF **1.70** در برابر 1.28؛ بازو B: **+$1,047.35** در برابر **+$670.18**، PF **1.42** در برابر 1.38؛ شناور −$1,373 در برابر −$806/−$806 و تعداد معاملات ~۳ برابر.",
        "- **ماه ۱۰–۱۲ (OOS):** الگوی جدید **شکست خورد** — بازو A **−$1,405.84**، بازو B **−$1,567.98**، PF **0.63 / 0.52**، شناور **−$2,412 / −$2,273**؛ مبنا **+$859.76 / +$488.30**، PF **1.90 / 1.44**، شناور −$918 / −$705.",
        "- **روی تمام ۷ ماه:** مبنا **+$1,428.23 / +$1,158.48** (PF 1.48/1.41) در برابر الگوی جدید **+$523.41 / −$520.63** (PF 1.08/0.91)؛ حتی «کنترل شیب تند» هم با وجود سود خالص بالاتر (+2,216/+3,840)، شناور −$3,187 و month ۱۱ منفی دارد ⇒ **هیچ‌کدام Pass نشدند**.",
        "- **تصمیم:** موتور اپ (`d3739833…`) تغییر نخواهد کرد؛ `ORDERS=0` و **No-Go برای پیپر/لایو** پابرجاست.",
        "",
        "اسکریپت بازتولید: `scripts/final_7m_comparison.py` · پیش‌ثبت‌ها: `docs/V9-ALIGNED-SLOPE-PREREG-FA.md`، `docs/V10-PRO-LADDER-PREREG-FA.md` · گزارش‌های کامل: `docs/V8-SLOPE-EXIT-REPORT-FA.md`، `docs/V9-ALIGNED-SLOPE-REPORT-FA.md`، `docs/V10-PRO-LADDER-REPORT-FA.md`.",
        "",
    ]
    OUT.write_text("\n".join(L), encoding="utf-8")
    csv_p = OUT.parent.parent / "forward_test" / "runs_v10_pro" / "final_comparison.csv"
    with csv_p.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=sorted({k for r in rows_csv for k in r}))
        w.writeheader()
        w.writerows(rows_csv)
    print("WROTE", OUT, "and", csv_p, "rows", len(rows_csv))


if __name__ == "__main__":
    main()
