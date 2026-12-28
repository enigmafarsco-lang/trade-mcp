#!/usr/bin/env python3
"""Generate complete month-by-month reports for V9 and V10."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONTHS = [f"2026-{m:02d}" for m in range(6, 13)]


def agg(rs):
    gp = sum(r["summary"]["gross_profit_legs"] for r in rs)
    gl = sum(r["summary"]["gross_loss_legs"] for r in rs)
    nb = sum(r["summary"]["n_baskets"] for r in rs)
    nl = sum(r["summary"]["n_legs"] for r in rs)
    return {
        "depth": round(nl / nb, 3) if nb else 0.0,
        "net": round(sum(r["summary"]["net_usd"] for r in rs), 2),
        "pf": round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0),
        "float": round(min(r["summary"]["worst_floating_open"] for r in rs), 2),
        "gt": sum(r["summary"]["n_gt48h"] for r in rs),
    }


def net_matrix(raw, base, keys, arm):
    lines = ["| پیکربندی | ۰۶ | ۰۷ | ۰۸ | ۰۹ | ۱۰ | ۱۱ | ۱۲ |", "|---|---|---|---|---|---|---|---|"]
    for k in ["BASELINE"] + keys:
        vals = [round((base[m][arm] if k == "BASELINE" else raw[k][m][arm])["summary"]["net_usd"], 2)
                for m in MONTHS]
        lines.append(f"| {k} | " + " | ".join(f"{v:+.2f}" for v in vals) + " |")
    return lines


def detail_table(raw, base, keys):
    lines = ["| ماه | بازو | پیکربندی | سبد | لگ | لگ/سبد | خالص $ | PF | شناور $ | >48s |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for m in MONTHS:
        for arm in ("A", "B"):
            for k in ["BASELINE"] + keys:
                s = (base[m][arm] if k == "BASELINE" else raw[k][m][arm])["summary"]
                lines.append(f"| {m} | {arm} | {k} | {s['n_baskets']} | {s['n_legs']} "
                             f"| {s['legs_per_basket']:.2f} | {s['net_usd']:+.2f} | {s['pf_legs']:.2f} "
                             f"| {s['worst_floating_open']:.2f} | {s['n_gt48h']} |")
    return lines


def summary_table(scores, months, header="### خلاصه"):
    lines = [header, "", "| پیکربندی | امتیاز | عمق A/B | خالص A/B | PF A/B | شناور A/B | >48s |",
             "|---|---|---|---|---|---|---|"]
    for r in scores:
        if "A" not in r:
            continue
        a, b = r["A"], r["B"]
        lines.append(f"| {r['key']} | {r['score']:.4f} | {a['legs_per_basket']:.2f}/{b['legs_per_basket']:.2f} "
                     f"| {a['net_usd']:+.2f}/{b['net_usd']:+.2f} | {a['pf_legs']:.2f}/{b['pf_legs']:.2f} "
                     f"| {a['worst_floating_open']:.2f}/{b['worst_floating_open']:.2f} "
                     f"| {a['n_gt48h']}/{b['n_gt48h']} |")
    return lines


def merge_is_oos(c):
    a = json.loads((c / "is.json").read_text(encoding="utf-8"))
    b = json.loads((c / "oos.json").read_text(encoding="utf-8"))
    return {k: {**a.get(k, {}), **b.get(k, {})} for k in (a.keys() | b.keys())}


def main():
    # V9
    c9 = ROOT / "forward_test" / "runs_v9_aligned"
    r9 = merge_is_oos(c9)
    b9 = json.loads((c9 / "baseline.json").read_text(encoding="utf-8"))
    v9 = json.loads((c9 / "verdict.json").read_text(encoding="utf-8"))
    k9 = sorted(r9)
    L9 = [
        "# V9-ALIGNED-SLOPE — جدول کامل ماه‌به‌ماه (گیت شیب هم‌جهت، پلهٔ برخلاف سبد)",
        "",
        "**پیش‌ثبت:** `docs/V9-ALIGNED-SLOPE-PREREG-FA.md` · هش `50f9b3b837af51056e1156a9caf0cc1c8a74858e3be1b8b665c6c526a79ee02e`",
        "**داده:** ۱s خودمان (ماه ۰۶–۱۲) · `ORDERS=0` · قفل `d3739833…` دست‌نخورده · **No-Go**.",
        "",
        "## نتیجه: گیت «هم‌جهت» دقیقاً همان نتایج V7/V8 با `|vel300|` داد (Pass=False)",
        "",
        "علت علّی در `docs/V8-SLOPE-EXIT-REPORT-FA.md` و `docs/V10-PRO-LADDER-REPORT-FA.md` توضیح داده شده:",
        "محرّک پلهٔ V4–V9 خود **برخلاف سبد** است، بنابراین هم‌جهت‌کردن شیب تأثیری در تعیین لحظهٔ add-on نداشت.",
        "",
        "## جدول کامل خالص $ ماه‌به‌ماه — ۹ پیکربندی + مبنا",
        "",
    ]
    for arm in ("A", "B"):
        L9 += [f"### بازو {arm}", ""] + net_matrix(r9, b9, k9, arm) + [""]
    L9 += ["## جزئیات کامل ماه‌به‌ماه (همهٔ ۱۰ پیکربندی × ۷ ماه × ۲ بازو)", ""] + detail_table(r9, b9, k9) + [""]
    L9 += summary_table(json.loads((c9 / "is_scores.json").read_text(encoding="utf-8")), MONTHS[:4], "### IS month ۰۶–۰۹") + [""]
    L9 += summary_table(json.loads((c9 / "oos_scores.json").read_text(encoding="utf-8")), MONTHS[4:], "### OOS month ۱۰–۱۲") + [""]
    L9 += ["### حکم Pass پیش‌ثبت‌شده", "", "```json", json.dumps(v9["checks"], indent=2), "```", ""]
    (ROOT / "docs" / "V9-ALIGNED-SLOPE-REPORT-FA.md").write_text("\n".join(L9), encoding="utf-8")

    # V10
    c10 = ROOT / "forward_test" / "runs_v10_pro"
    r10 = merge_is_oos(c10)
    b10 = json.loads((c10 / "baseline.json").read_text(encoding="utf-8"))
    v10 = json.loads((c10 / "verdict.json").read_text(encoding="utf-8"))
    k10 = sorted(r10)
    L10 = [
        "# V10-PRO-LADDER — جدول کامل ماه‌به‌ماه: سبدسازی *هم‌جهت* با روند",
        "",
        "**پیش‌ثبت:** `docs/V10-PRO-LADDER-PREREG-FA.md` · هش `9b4274f48f99488556ee8e54f929de2c6ca740f234d0c92bb4022118662410f5`",
        "**داده:** ۱s خودمان (ماه ۰۶–۱۲) · `ORDERS=0` · قفل `d3739833…` دست‌نخورده · **No-Go**.",
        "",
        "## نتیجهٔ کوتاه",
        "",
        f"انتخاب IS (ماه ۰۶–۰۹): **`{v10['selected']}`** (کنترل `COUNTER` بدون گیت، امتیاز 5.5819) ⇒ **Pass=False**.",
        "**پلهٔ هم‌جهت (`PRO`) در IS با گیت «ترمز نشده» امیدوارکننده بود** (`PRO__ALIGNED_NO_BRAKE__S5`: A +1929.25$/PF 1.70، B +1047.35$/PF 1.42، شناور −1373، عمق 3.00/2.67)،",
        "ولی در **OOS month ۱۰ به‌شدت شکست خورد** (A −2022.70$ / B −2023.59$) چون add-on هم‌جهت در برگشت تند month ۱۰ ضرر را تقویت کرد.",
        "یعنی «شیب تند و ترمز نکشیده» در month ۰۶–۰۹ کار می‌کند، ولی در month ۱۰ ترمز ناگهانی می‌زند و این پترن هنوز ایمن نیست.",
        "",
        "## جدول کامل خالص $ ماه‌به‌ماه — ۱۱ پیکربندی + مبنا",
        "",
    ]
    for arm in ("A", "B"):
        L10 += [f"### بازو {arm}", ""] + net_matrix(r10, b10, k10, arm) + [""]
    L10 += ["## جزئیات کامل ماه‌به‌ماه (همهٔ ۱۲ پیکربندی × ۷ ماه × ۲ بازو)", ""] + detail_table(r10, b10, k10) + [""]
    L10 += summary_table(json.loads((c10 / "is_scores.json").read_text(encoding="utf-8")), MONTHS[:4], "### IS month ۰۶–۰۹") + [""]
    L10 += summary_table(json.loads((c10 / "oos_scores.json").read_text(encoding="utf-8")), MONTHS[4:], "### OOS month ۱۰–۱۲") + [""]
    L10 += ["### حکم Pass پیش‌ثبت‌شده", "", "```json", json.dumps(v10["checks"], indent=2), "```", ""]
    (ROOT / "docs" / "V10-PRO-LADDER-REPORT-FA.md").write_text("\n".join(L10), encoding="utf-8")
    print("WROTE V9 and V10 reports", len(L9), len(L10))


if __name__ == "__main__":
    main()
