#!/usr/bin/env python3
"""Generate complete month-by-month V8 report from cached pre-registered runs."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "forward_test" / "runs_v8_slope_exit"
OUT = ROOT / "docs" / "V8-SLOPE-EXIT-REPORT-FA.md"
MONTHS = [f"2026-{m:02d}" for m in range(6, 13)]
EXITS = ["BASE_TP", "FSTOP_100", "FSTOP_200", "FSTOP_300", "BRAKE_EXIT"]


def main():
    isd = json.loads((CACHE / "is.json").read_text(encoding="utf-8"))
    oosd = json.loads((CACHE / "oos.json").read_text(encoding="utf-8"))
    sens = json.loads((CACHE / "sens.json").read_text(encoding="utf-8"))
    base = json.loads((CACHE / "baseline.json").read_text(encoding="utf-8"))
    iss = json.loads((CACHE / "is_scores.json").read_text(encoding="utf-8"))
    ooss = json.loads((CACHE / "oos_scores.json").read_text(encoding="utf-8"))
    v = json.loads((CACHE / "verdict.json").read_text(encoding="utf-8"))
    sel = v["selected"]

    def get(cfg, m, arm):
        if cfg == "BASELINE":
            return base[m][arm]
        bucket = isd if m in MONTHS[:4] else oosd
        return bucket[f"STEEP__{cfg}__S2"][m][arm]

    L = [
        "# V8-SLOPE-EXIT — جدول کامل ماه‌به‌ماه: گیت شیب + بازطراحی خروج سبد",
        "",
        "**پیش‌ثبت:** `docs/V8-SLOPE-EXIT-PREREG-FA.md` · هش `e3b397233b21d20b2f16486fcfa708b322d0aac2d2ecf18f6047bbf69ad47eb9`",
        "**داده:** ۱s خودمان `cache_1s_7m.npz` (ماه ۰۶–۱۲) · `ORDERS=0` · موتور اپ و قفل `d3739833…` دست‌نخورده · **No-Go**.",
        "",
        "## ۱. نتیجهٔ کوتاه",
        "",
        f"انتخاب IS (ماه ۰۶–۰۹) طبق قانون پیش‌ثبت: **`{sel}`** (کنترل بدون stop اضافی، امتیاز 5.3597)؛ "
        "**هر ۴ بازطراحی خروج در IS بدتر از کنترل بودند** و در OOS هم شکست خوردند ⇒ **Pass=False**.",
        "حد شناور با stopها برآورده شد (−$109 تا −$309)، ولی سود شیب‌های تند را هم برید و مبلغ خالص منفی شد.",
        "",
        "## ۲. جدول کامل ماه‌به‌ماه خالص $ — مبنا + ۵ گزینهٔ خروج (هر دو بازو، ۷ ماه)",
        "",
    ]
    for arm in ("A", "B"):
        L += [f"### بازو {arm}", "",
              "| پیکربندی | ۰۶ | ۰۷ | ۰۸ | ۰۹ | ۱۰ | ۱۱ | ۱۲ |", "|---|---|---|---|---|---|---|---|"]
        for k in ["BASELINE"] + EXITS:
            vals = [round(get(k, m, arm)["summary"]["net_usd"], 2) for m in MONTHS]
            L.append(f"| {k} | " + " | ".join(f"{x:+.2f}" for x in vals) + " |")
        L.append("")
    L += ["## ۳. جزئیات کامل ماه‌به‌ماه (مبنا، کنترل، FSTOP_300، BRAKE_EXIT)", "",
          "| ماه | بازو | پیکربندی | سبد | لگ | لگ/سبد | خالص $ | PF | شناور $ | >48s | خروج اصلی |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for m in MONTHS:
        for arm in ("A", "B"):
            for k in ["BASELINE", "BASE_TP", "FSTOP_300", "BRAKE_EXIT"]:
                r = get(k, m, arm)
                s = r["summary"]
                cr = r["close_reasons"]
                top = ",".join(f"{kk}:{vv}" for kk, vv in sorted(cr.items(), key=lambda x: -x[1])[:2])
                L.append(f"| {m} | {arm} | {k} | {s['n_baskets']} | {s['n_legs']} "
                         f"| {s['legs_per_basket']:.2f} | {s['net_usd']:+.2f} | {s['pf_legs']:.2f} "
                         f"| {s['worst_floating_open']:.2f} | {s['n_gt48h']} | {top} |")
    L += ["", "## ۴. IS (۰۶–۰۹) و OOS (۱۰–۱۲) تجمیعی — همهٔ ۵ گزینه", "",
          "### IS", "", "| پیکربندی | امتیاز | عمق A/B | خالص A/B | PF A/B | شناور A/B |",
          "|---|---|---|---|---|---|"]
    for r in iss:
        a, b = r["A"], r["B"]
        L.append(f"| {r['key']} | {r['score']:.4f} | {a['legs_per_basket']:.2f}/{b['legs_per_basket']:.2f} "
                 f"| {a['net_usd']:+.2f}/{b['net_usd']:+.2f} | {a['pf_legs']:.2f}/{b['pf_legs']:.2f} "
                 f"| {a['worst_floating_open']:.2f}/{b['worst_floating_open']:.2f} |")
    L += ["", "### OOS", "", "| پیکربندی | امتیاز | عمق A/B | خالص A/B | PF A/B | شناور A/B | >48s |",
          "|---|---|---|---|---|---|---|"]
    for r in ooss:
        a, b = r["A"], r["B"]
        L.append(f"| {r['key']} | {r['score']:.4f} | {a['legs_per_basket']:.2f}/{b['legs_per_basket']:.2f} "
                 f"| {a['net_usd']:+.2f}/{b['net_usd']:+.2f} | {a['pf_legs']:.2f}/{b['pf_legs']:.2f} "
                 f"| {a['worst_floating_open']:.2f}/{b['worst_floating_open']:.2f} | {a['n_gt48h']}/{b['n_gt48h']} |")
    L += ["", "### حکم Pass پیش‌ثبت‌شده برای برندهٔ IS", "", "```json",
          json.dumps(v["checks"], indent=2), "```", ""]
    L += ["## ۵. حساسیت (`STEEP_STRICT` ≥0.1267 و پلهٔ ۳ پیپ، خروج منتخب BASE_TP)", "",
          "| پیکربندی | عمق A/B | خالص OOS A/B | PF A/B | شناور A/B |", "|---|---|---|---|---|"]
    for k in ("STEEP_STRICT__BASE_TP__S2", "STEEP_STRICT__BASE_TP__S3", "STEEP__BASE_TP__S3"):
        if k not in sens or "2026-10" not in sens[k]:
            continue
        def agg(arm, key):
            rs = [sens[key][m][arm] for m in MONTHS[4:]]
            gp = sum(x["summary"]["gross_profit_legs"] for x in rs)
            gl = sum(x["summary"]["gross_loss_legs"] for x in rs)
            nb = sum(x["summary"]["n_baskets"] for x in rs)
            nl = sum(x["summary"]["n_legs"] for x in rs)
            return (round(nl / nb, 2) if nb else 0,
                    round(sum(x["summary"]["net_usd"] for x in rs), 2),
                    round(gp / gl, 2) if gl > 0 else 99.0,
                    round(min(x["summary"]["worst_floating_open"] for x in rs), 2))
        a, b = agg("A", k), agg("B", k)
        L.append(f"| {k} | {a[0]}/{b[0]} | {a[1]:+.2f}/{b[1]:+.2f} | {a[2]}/{b[2]} | {a[3]}/{b[3]} |")
    L += ["", "## ۶. تشخیص علّی مهم (`STEEP` با `abs` اشتباه جهت‌گیری داشت)", "",
          "بدترین سبد month ۱۱ A در `STEEP__BASE_TP__S2`، **سبد ۴۱ BUY** (۱۱-۲۴ ۱۲:۴۲ ← ۱۱-۲۶ ۱۲:۴۲ UTC، ۱۶ لگ، "
          "شناور −$3,186.83، خالص −$865.71، خروج `TIME_CAP_48H`) است. قیمت از ۳,۶۳۹٫۴۴۵ به ۳,۵۷۱٫۸۶۵ سقوط کرد، "
          "در حالی‌که **۱۶ لگ BUY پیاپی** در افت تند اضافه شدند. دلیل: گیت V7/V8 از `|vel300|` ( قدرمطلق شیب) "
          "استفاده می‌کند و **جهت شیب را با جهت سبد مقایسه نمی‌کند**؛ یعنی اجازهٔ «چاقو افتادن» را می‌دهد.",
          "",
          "⇒ فرضیهٔ کاربر در نسخهٔ دقیق‌تر: **شیب تند *هم‌جهت* با سبد** (`sign·vel300 ≥ θ`)، نه صرفاً شیب تند. "
          "این فرضیهٔ جدید باید در پیش‌ثبت جداگانه (V9) با IS/OOS تازه آزموده شود؛ یافتهٔ بالا صرفاً تشخیص علّی است و "
          "نباید به‌عنوان تأیید OOS تلقی شود.",
          "",
          "**تصمیم فعلی:** V3 (`d3739833…`) و `ORDERS=0` و No-Go پابرجا؛ اسکریپت `scripts/v8_slope_exit.py`، "
          "`scripts/v8_monthly_report.py`، پیش‌ثبت `docs/V8-SLOPE-EXIT-PREREG-FA.md`، کش gitignored `forward_test/runs_v8_slope_exit/`.",
          ""]
    text = "\n".join(L).replace(" قدرمطلق", "قدرمطلق")
    OUT.write_text(text, encoding="utf-8")
    print("WROTE", OUT, "lines", len(L))


if __name__ == "__main__":
    main()
