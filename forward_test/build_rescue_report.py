#!/usr/bin/env python3
"""Render Persian test report for AbandonedBasketRescue on 6-month real ticks."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
D = json.loads((HERE / "runs_rescue_ticks" / "reports_rescue_ticks.json").read_text(encoding="utf-8"))
R = D["results"]
P = D["rescue_params"]
DOC = ROOT / "docs" / "ABANDONED-BASKET-RESCUE-FA.md"


def md(headers: list[str], rows: list[list[object]]) -> str:
    return "\n".join(
        ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
        + ["| " + " | ".join(str(x) for x in r) + " |" for r in rows])


def short(k: str) -> str:
    return (k.replace("AUTONOMOUS_GS", "GS خودمختار")
             .replace("FROZEN_CANDIDATES", "ورودهای frozen")
             .replace("AMIR_SEP", "Amir سپتامبر"))


def counterfactuals() -> list[list[object]]:
    import sys
    sys.path.insert(0, str(HERE))
    import abandoned_basket_rescue as abr  # noqa: PLC0415
    import backtest_6m_ticks as b6  # noqa: PLC0415
    import backtest_v3_ticks as b3  # noqa: PLC0415
    import tick_data_6m as td  # noqa: PLC0415

    t = td.load_ticks_1s()
    ts, bid, ask, mid = t["ts"], t["bid"], t["ask"], t["mid"]
    bars = b3.build_bars(ts, mid)
    trend = b6.tick_h1_trend(ts, mid)
    cands = b6.autonomous_gs_entries(ts, bid, ask, mid)
    base = b6.run_tick_engine(ts, bid, ask, trend, cands, "A", mode="AUTONOMOUS_GS")
    resc = b6.run_tick_engine(ts, bid, ask, trend, cands, "A", mode="AUTONOMOUS_GS",
                              rescue=abr.AbandonedBasketRescue(),
                              h4_grad=bars["h4_grad"], h4_idx=bars["h4_idx"])
    def key(r: dict) -> tuple[int, str]:
        return (r["open_ts"], r["direction"])
    bm = {key(r): r for r in base["baskets"]}
    rows: list[list[object]] = []
    for r in resc["baskets"]:
        if r["close_reason"] != "ABANDONED_RESCUE":
            continue
        o = bm.get(key(r))
        rows.append([
            datetime.fromtimestamp(int(r["open_ts"]), timezone.utc).strftime("%Y-%m-%d %H:%M"),
            r["direction"], r["n_legs"], f"{r['hold_min'] / 60:.1f}",
            f"{r['net_pnl_usd']:.2f}",
            f"{o['net_pnl_usd']:.2f}" if o else "—",
            f"{o['hold_min'] / 60:.1f}" if o else "—",
            o["close_reason"] if o else "—",
        ])
    return rows


def main() -> None:
    cf = counterfactuals()
    L: list[str] = []
    A = L.append
    A("# آزمون «Abandoned Basket Rescue» روی ۴۶ میلیون تیک واقعی (بدون تغییر ورود)")
    A("")
    A("> **حکم صادقانه و قطعی:** ماژول ارسالی دقیقاً پیاده‌سازی و روی همان تیک‌های "
      "Dukascopy اجرا شد. **Rescue در جریان frozen و Amir صفر بار فعال شد** و در جریان "
      "GS خودمختار **۶ بار فعال شد و نتیجه را بدتر کرد** (PF 3.43 → 2.34، خالص "
      "+$3,050 → +$2,228، MaxDD $156 → $297). **۵ از ۶ سبد نجات‌داده‌شده در اصل "
      "بعداً به TP رسیده و سوددار بسته می‌شدند**؛ پس فرض «هزینهٔ ~۰٪ و صرفه‌جویی "
      "$25K–$110K» روی دیتای واقعی **رد شد**. **پیش‌ثبت مستقل نباید انجام شود.**")
    A("")
    A("## ۱. آنچه اجرا شد")
    A("")
    A("| مورد | مقدار |")
    A("|---|---|")
    A("| ماژول | `forward_test/abandoned_basket_rescue.py` (منطق `should_close` / `evaluate_all` عیناً حفظ شد، فقط تایپینگ ruff-پاک) |")
    A("| دیتا | ۴۶٬۲۹۷٬۳۳۴ تیک Dukascopy XAUUSD، ۲۰۲۶-07-02 → 2026-12-23 UTC، ۸٬۸۱۸٬۱۲۶ ردیف ۱ ثانیه‌ای |")
    A("| ورود و TP | **کاملاً ثابت** (`ValidatedF1GateV2` + سبد/VWAP/TP + حاکمیت v2.0 + خروج طبیعی که وجود دارد) |")
    A("| پارامترهای Rescue | سن > ۴۸ ساعت، شناور < −۱۰۰ پیپ، H4 \|grad\| > ۲٫۰ خلاف، گرادیان بستهٔ H4، بررسی هر ۱ دقیقه |")
    A("| مقایسه | ۳ جریان × ۲ بازو × (پایه / Rescue) = ۱۲ اجرا؛ تنها تفاوت، قانون Rescue است |")
    A("")
    A("## ۲. جدول کامل مقایسه (پایه در برابر Rescue)")
    A("")
    A(md(["جریان / بازو / حالت", "سبد", "لگ", "خالص $", "PF لگ", "MaxDD بسته $",
          "بدترین شناور $", "Rescue", "سایر بستن‌ها"],
         [[short(k) + " / " + ("پایه" if k.endswith("BASELINE") else "Rescue"),
           R[k]["n_baskets"], R[k]["n_legs"], f"{R[k]['net']:,.2f}",
           f"{R[k]['pf_legs']:.2f}", f"{R[k]['maxdd_closed']:,.2f}",
           f"{R[k]['worst_floating_open']:,.2f}",
           R[k]["close_reasons"].get("ABANDONED_RESCUE", 0),
           ", ".join(f"{kk}={vv}" for kk, vv in R[k]["close_reasons"].items()
                     if kk != "ABANDONED_RESCUE")]
          for k in R]))
    A("")
    A("### خلاصهٔ تأثیر")
    A("")
    A(md(["جریان / بازو", "Δ خالص $", "Δ PF لگ", "Δ MaxDD $", "Δ بدترین شناور $", "تعداد Rescue"],
         [[short(s + "_A"),
           f"{R[s + '_A_RESCUE']['net'] - R[s + '_A_BASELINE']['net']:+,.2f}",
           f"{R[s + '_A_RESCUE']['pf_legs'] - R[s + '_A_BASELINE']['pf_legs']:+.2f}",
           f"{R[s + '_A_RESCUE']['maxdd_closed'] - R[s + '_A_BASELINE']['maxdd_closed']:+,.2f}",
           f"{R[s + '_A_RESCUE']['worst_floating_open'] - R[s + '_A_BASELINE']['worst_floating_open']:+,.2f}",
           R[s + "_A_RESCUE"]["close_reasons"].get("ABANDONED_RESCUE", 0)]
          for s in ("AUTONOMOUS_GS", "FROZEN_CANDIDATES", "AMIR_SEP")]))
    A("")
    A("## ۳. چرا «هزینهٔ ~۰٪» غلط بود؟ (شاهد ضدّ مستقیم)")
    A("")
    A("۶ سبدی که Rescue در جریان `AUTONOMOUS_GS / A` بست، در اجرای **پایه** (همان ورودها، "
      "همان TP، بدون Rescue) چنین ارزیابی شدند:")
    A("")
    A(md(["باز شدن (UTC)", "جهت", "لگ", "سن هنگام Rescue (ساعت)", "P&L با Rescue $",
          "P&L در اجرای پایه $", "مدت تا بستن در پایه (ساعت)", "علت بستن در پایه"], cf))
    A("")
    A("**۵ از ۶ سبد در اجرای پایه با `LIMIT_ARM` (TP) و با سود بسته شدند**، از جمله "
      "سبدی که ۱۵۲٫۹ ساعت نگه‌داشته‌شده و سرانجام **+$163.11** سود داده است. "
      "یعنی «شناور < −۱۰۰ پیپ + H4 خلاف در ساعت ۴۸» **دلیلی بر نجات‌ناپذیری نبود**: "
      "سبدهای پیرامیدی با لات ۰٫۰۱ در آن عمق ضررUSDی کوچکی دارند (~$25–$300) و "
      "روند H4 می‌تواند بعد از ۴۸ ساعت برگردد. بستن زودهنگام آن‌ها هم ضرر تحقق داد "
      "و هم با آزاد کردن جایگاه جهت، ورودهای جدیدی را که در پایه مسدود بودند وارد کرد "
      "(۳۴۲ سبد در برابر ۳۰۷ سبد)؛ بنابراین حتی «ورودها ثابت ماند» از نظر تعداد "
      "معاملات پذیرفته‌شده هم دقیق نیست.")
    A("")
    A("## ۴. چرا در جریان frozen و Amir صفر بار فعال شد؟")
    A("")
    A("- در `FROZEN_CANDIDATES` و `AMIR_SEP` بدترین شناور **−$9,189 / −$13,409** عمدتاً "
      "در سبدهایی رخ داد که **جوان‌تر از ۴۸ ساعت** بودند یا هنگام رسیدن به ۴۸ ساعت، "
      "گرادیان H4 هم‌جهت با آن‌ها نبود؛ بنابراین سه شرط **هرگز هم‌زمان** برقرار نشدند.")
    A("- سبد ۱۶۴ ساعته‌ای که در ارزیابی v3 دیده شد، متعلق به **موتور تحقیقاتی v3** "
      "(با قواعد ورود/خروج متفاوت و بدون خروج طبیعی) بود، نه به جریان frozen v2. "
      "بنابراین برآورد «صرفه‌جویی $5K–$11K به ازای هر سبد / مجموع $25K–$110K» بر "
      "اساس آن سبد، ** روی سیستم frozen قابل تعمیم نیست**.")
    A("")
    A("## ۵. حکم و وضعیت حاکمیت")
    A("")
    A(md(["معیار پیشنهادشده", "نتیجهٔ واقعی", "حکم"], [
        ["«فقط ۳–۵٪ سبدها تحت تأثیر»", "۶/۳۰۷ ≈ ۲٪ در GS خودمختار، ۰٪ در frozen و Amir",
         "تأیید تقریبی در یک جریان"],
        ["«PF و MaxDD بهتر می‌شود»", "PF 3.43 → 2.34 و MaxDD $156 → $297 (A)؛ بدون تغییر در frozen",
         "**رد**"],
        ["«هزینه ~۰٪»", "۵ از ۶ سبد بسته‌شده بعداً به TP رسیدند؛ خالص −$822", "**رد قاطع**"],
        ["«صرفه‌جویی $25K–$110K»", "۰ دلار صرفه‌جویی؛ بدترین شناور تنها $151 بهتر و PF بدتر",
         "**رد**"],
    ]))
    A("")
    A("**گام بعدی مطابق برنامهٔ کاربر متوقف می‌شود:** چون PF و MaxDD بهتر نشدند، "
      "**پیش‌ثبت مستقل انجام نمی‌شود** و وارد paper / فوروارد نمی‌شویم. "
      "`FROZEN_V2` (`a4b312c6…`) تغییری نکرده؛ LIVE تا دو فوروارد مستقل ممنوع است.")
    A("")
    A("## ۶. بازتولید")
    A("")
    A("```bash\npython3 forward_test/backtest_rescue_ticks.py\n"
      "python3 forward_test/build_rescue_report.py\n"
      "python3 -m pytest -q\n```")
    A("")
    DOC.write_text("\n".join(L) + "\n", encoding="utf-8")
    print("wrote", DOC)


if __name__ == "__main__":
    main()
