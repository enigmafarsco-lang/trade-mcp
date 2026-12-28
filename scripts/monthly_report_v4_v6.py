#!/usr/bin/env python3
"""Generate complete month-by-month comparison tables for V4/V5/V6 research."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "forward_test" / "runs_monthly_comp"
OUT = ROOT / "docs" / "MONTHLY-COMPARISON-ALL-RESEARCH-FA.md"
MONTHS = [f"2026-{m:02d}" for m in range(6, 13)]
CONFIGS = ["V3_BASE", "V6_PATTERN_STEP15", "V5_BLIND_STEP15", "V5_BLIND_STEP50", "V4_P2_STEP50_L10"]


def load_rows():
    rows = []
    for part in (1, 2):
        p = CACHE / f"rows_{part}.json"
        if p.exists():
            rows.extend(json.loads(p.read_text(encoding="utf-8")))
    return {(r["config"], r["arm"], r["month"]): r for r in rows}


def main():
    idx = load_rows()
    lines = [
        "# جدول مقایسهٔ کامل ماه‌به‌ماه — پژوهش‌های V3 / V4 / V5 / V6",
        "",
        "**داده:** `cache_1s_7m.npz` (ماه ۰۶–۱۲ / ۲۰۲۶، ۱۰٬۲۷۴٬۵۸۷ ردیف ۱s) · **هر دو بازو** · `ORDERS=0`.",
        "",
        "**نکتهٔ مهم:** جدول‌های زیر runoff مستقلِ هر ماه هستند (وضعیت سبد در مرز ماه ری‌ست می‌شود)،",
        "بنابراین با جدول اجرای پیوستهٔ ۷ ماههٔ `docs/V3-48H-CAP-7M-COMPARISON-FA.md` (که سبدها از مرز ماه رد می‌شوند) متفاوت‌اند.",
        "جمع خالص هر ستون در جدولLog زیر برابر همان چیزی است که در آزمون‌های IS/OOS گزارش شد.",
        "",
    ]
    for arm in ("A", "B"):
        lines += [f"## بازو {arm} — خالص $ ماه‌به‌ماه", "",
                  "| پیکربندی | ۰۶ | ۰۷ | ۰۸ | ۰۹ | ۱۰ | ۱۱ | ۱۲ | جمع IS (۰۶–۰۹) | جمع OOS (۱۰–۱۲) |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for cid in CONFIGS:
            vals = [idx[(cid, arm, m)]["net_usd"] for m in MONTHS]
            lines.append(f"| {cid} | " + " | ".join(f"{v:+.2f}" for v in vals)
                         + f" | {sum(vals[:4]):+.2f} | {sum(vals[4:]):+.2f} |")
        lines += ["", f"### بازو {arm} — جزئیات کامل (لگ/سبد، PF، شناور، >48s، پله)",
                  "", "| ماه | پیکربندی | سبد | لگ | لگ/سبد | خالص $ | PF | شناور $ | حداکثر h | >48s | لگ پله |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for m in MONTHS:
            for cid in CONFIGS:
                r = idx[(cid, arm, m)]
                lines.append(f"| {m} | {cid} | {r['n_baskets']} | {r['n_legs']} | {r['legs_per_basket']:.2f} "
                             f"| {r['net_usd']:+.2f} | {r['pf_legs']:.2f} | {r['worst_floating_open']:.2f} "
                             f"| {r['max_basket_hold_h']:.2f} | {r['n_gt48h']} | {r['pyramid_legs']} |")
        lines.append("")
    # pattern month-by-month
    legs = json.loads((ROOT / "forward_test" / "runs_v6_pattern" / "legs_features.json").read_text())
    lines += ["## الگوی `pull_900 ≤ $0.50` — ماه‌به‌ماه (لگ‌های ورودی V3)",
              "", "| ماه | بازو | n الگو | n کل | برد٪ الگو | PF الگو | خالص $ الگو |",
              "|---|---|---|---|---|---|---|"]
    for m in MONTHS:
        for arm in ("A", "B"):
            sel = [r for r in legs if r["month"] == m and r["arm"] == arm and r["pull_900"] <= 0.5]
            allr = [r for r in legs if r["month"] == m and r["arm"] == arm]
            gp = sum(r["net"] for r in sel if r["net"] > 0)
            gl = sum(-r["net"] for r in sel if r["net"] < 0)
            pf = round(gp / gl, 2) if gl > 0 else (99.0 if gp > 0 else 0.0)
            win = round(100 * sum(r["win"] for r in sel) / len(sel), 1) if sel else 0.0
            lines.append(f"| {m} | {arm} | {len(sel)} | {len(allr)} | {win:.1f}% | {pf:.2f} "
                         f"| {sum(r['net'] for r in sel):+.2f} |")
    lines.append("")
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print("WROTE", OUT, "lines", len(lines))


if __name__ == "__main__":
    main()
