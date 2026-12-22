"""Markdown tables from the result files (standard library only).

  python3 scripts/af_report.py --out docs/af-results-tables.md
"""
from __future__ import annotations

import argparse
import json
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MONTHS = {"2026-09": "Sep", "2026-10": "Oct", "2026-11": "Nov", "2026-12": "Dec"}
NEXT = {"2026-09": "2026-10", "2026-10": "2026-11", "2026-11": "2026-12"}
FAMILY_FA = {"cross": "کراس MA", "breakout": "شکست نوسان (M001–M014)",
             "snapback": "برگشت سریع (M004/M006)", "speed": "سرعت"}


def table(head: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def pfn(row: dict) -> str:
    pf = row["pf"]
    txt = "∞" if pf >= 999 else f"{pf:.2f}"
    return f"{txt} ({row['n']})"


def rnd(oos: dict) -> list[str]:
    r = oos.get("random")
    return [f"{r['median_pf']:.2f}", f"{r['p_value']:.2f}"] if r else ["—", "—"]


def pooled_days(rows: list[dict]) -> tuple[float, int]:
    """PF and trade count of several periods together (from their per-day sums)."""
    gp = sum(v[0] for r in rows for v in r["days"].values())
    gl = sum(v[1] for r in rows for v in r["days"].values())
    n = sum(v[2] for r in rows for v in r["days"].values())
    return (gp / gl if gl else 0.0), n


def audit_table(a: dict) -> str:
    names = [("v0", "V0 — منتشرشده"), ("v1", "V1 — استاپ شکسته با قیمت واقعی"),
             ("v2", "V2 — bid/ask روی هر تیک"), ("flip_v0", "V0 با جهت معکوس"),
             ("rand_v0", "ورود تصادفی، V0"), ("rand_v2", "ورود تصادفی، V2")]
    rows = [[label] + [f"{a['books'][m][key]['pf']:.2f}" for m in ("sep", "oct", "nov", "dec")]
            for key, label in names]
    return table(["PF دفتر منتخب قبلی", "Sep", "Oct", "Nov", "Dec"], rows)


def motor_rows(o: dict) -> list[list]:
    rows = []
    items = [(0, "قانون اصلی + خروج تنظیم‌شده", r) for r in o["base"] if r["exits"] == "tuned"]
    items += [(1, "آموزش گرادیانی (پنجرهٔ روند)", r) if r["mode"] == "trend"
              else (2, "آموزش گرادیانی (کل ماه)", r) for r in o["runs"]]
    order = list(FAMILY_FA)
    items.sort(key=lambda it: (order.index(it[2]["family"]), it[0], it[2]["train"]))
    for _, label, r in items:
        per, tm = r["periods"], r["train"]
        others = " / ".join(f"{MONTHS[m]} {pfn(per[m])}" for m in MONTHS if m != tm)
        rows.append([FAMILY_FA[r["family"]], label, MONTHS[tm], pfn(per["fit"]), pfn(per["same_month_unseen"]),
                     others, pfn(r["oos"])] + rnd(r["oos"]))
    return rows


MOTOR_HEAD = ["موتور", "روش", "ماه آموزش", "آموزش PF(n)", "همان ماه، ۳۰٪ آخر", "ماه‌های دیگر",
              "همهٔ دیده‌نشده‌ها", "تصادفی (میانه)", "p"]


def motor_native(o: dict) -> str:
    rows = [[FAMILY_FA[r["family"]]] + [pfn(r["test"][m]) for m in MONTHS]
            for r in o["base"] if r["exits"] == "native"]
    return table(["موتور (خروج ذاتی خودش)"] + list(MONTHS.values()), rows)


def windows_table(o: dict) -> str:
    rows = []
    for r in o["runs"]:
        w = r["windows"]
        if r["mode"] != "trend":
            continue
        rows.append([FAMILY_FA[r["family"]], MONTHS[r["train"]], f"{w['trends_caught']}/{w['trends']}",
                     w["median_trend_min"], w["median_trend_usd"], f"{100 * w['share_of_fit']:.0f}%",
                     f"{r['soft_pf_first']:.2f} → {r['soft_pf_last']:.2f}"])
    return table(["موتور", "ماه", "روندهایی که موتور رویشان فعال شد", "طول میانهٔ روند (دقیقه)",
                  "حرکت میانه ($)", "سهم پنجره‌ها از دادهٔ آموزش", "PF نرم: شروع → پایان"], rows)


def engine_summary(rs: list[dict]) -> str:
    groups: dict[tuple, list] = {}
    for r in rs:
        groups.setdefault((r["model"], r["L"]), []).append(r)
    rows = []
    for (model, length), g in sorted(groups.items()):
        rows.append([model, length, f"{st.median(x['oos']['pf'] for x in g):.2f}",
                     f"{st.median(x['oos']['random']['median_pf'] for x in g):.2f}",
                     f"{st.mean(x['oos']['auc'] for x in g):.3f}",
                     f"{sum(x['oos']['pf'] > 1 for x in g)}/{len(g)}",
                     f"{sum(x['oos']['random']['p_value'] <= 0.05 for x in g)}/{len(g)}",
                     f"{st.median(pooled_days([x['periods']['same_month_unseen'], x['periods'][NEXT[x['train']]]])[0] for x in g):.2f}"])
    return table(["مدل", "L", "PF دیده‌نشده (میانه)", "تصادفی (میانه)", "AUC", "PF>1", "p≤0.05",
                  "PF فقط رو به جلو (میانه)"], rows)


def chosen_on_fit(rs: list[dict]) -> str:
    best: dict[tuple, dict] = {}
    for r in rs:
        key, fit = (r["model"], r["L"]), r["periods"]["fit"]
        if fit["n"] >= 40 and (key not in best or fit["t"] > best[key]["periods"]["fit"]["t"]):
            best[key] = r
    rows = []
    for (model, length), r in sorted(best.items()):
        per, tm = r["periods"], r["train"]
        rows.append([model, length, r["N"], r["variant"], MONTHS[tm], pfn(per["fit"]),
                     pfn(per["same_month_unseen"]),
                     " / ".join(f"{MONTHS[m]} {pfn(per[m])}" for m in MONTHS if m != tm),
                     pfn(r["oos"])] + rnd(r["oos"]) + [f"{r['oos']['auc']:.3f}"])
    return table(["مدل", "L", "N نمونه", "نوع", "ماه آموزش", "آموزش PF(n)", "همان ماه، ۳۰٪ آخر",
                  "ماه‌های دیگر", "همهٔ دیده‌نشده‌ها", "تصادفی", "p", "AUC"], rows)


def all_engines(rs: list[dict]) -> str:
    rows = []
    for r in sorted(rs, key=lambda r: (r["model"], r["L"], r["N"], r["variant"], r["train"])):
        per, tm = r["periods"], r["train"]
        rows.append([r["model"], r["L"], r["N"], r["variant"], MONTHS[tm], pfn(per["fit"]),
                     pfn(per["same_month_unseen"])]
                    + ["(آموزش)" if m == tm else pfn(per[m]) for m in MONTHS]
                    + [pfn(r["oos"])] + rnd(r["oos"]) + [f"{r['oos']['auc']:.3f}"])
    return table(["مدل", "L", "N", "نوع", "آموزش", "PF آموزش", "همان ماه ۳۰٪"] + list(MONTHS.values())
                 + ["همهٔ دیده‌نشده", "تصادفی", "p", "AUC"], rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--results", default=str(ROOT / "docs" / "results"))
    ap.add_argument("--out", default=str(ROOT / "docs" / "af-results-tables.md"))
    args = ap.parse_args(argv)
    res = Path(args.results)
    audit = json.loads((res / "af_audit_previous.json").read_text())
    motors = json.loads((res / "af_motor_fit.json").read_text())
    engines = json.loads((res / "af_filter_engines.json").read_text())["results"]
    parts = ["<!-- generated by scripts/af_report.py -->", "# جدول‌های کامل نتایج\n",
             "PF با پر شدن واقعی bid/ask روی هر تیک؛ عدد داخل پرانتز تعداد معامله است.\n",
             "## ۱. بازبینی کامیت قبلی\n", audit_table(audit),
             "## ۲. بخش A — موتورها با خروج ذاتی خودشان (بدون آموزش)\n", motor_native(motors),
             "## ۳. بخش A — پنجره‌های روند\n", windows_table(motors),
             "## ۴. بخش A — نتایج\n", table(MOTOR_HEAD, motor_rows(motors)),
             "## ۵. بخش B — خلاصه به تفکیک مدل و طول فیلتر\n", engine_summary(engines),
             "## ۶. بخش B — بهترین پیکربندی هر مدل/طول، انتخاب فقط با دادهٔ آموزش\n", chosen_on_fit(engines),
             "## ۷. بخش B — همهٔ موتورها\n", all_engines(engines)]
    Path(args.out).write_text("\n".join(parts), encoding="utf-8")
    print(f"[write] {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
