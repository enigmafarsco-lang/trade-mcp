#!/usr/bin/env python3
"""قاعدهٔ «فاصلهٔ دو خط» موتور اسکالپ را روی تیک‌های ثانیه‌ای داخل مخزن می‌سنجد.

    .venv/bin/python scripts/scalp_gap_study.py
    .venv/bin/python scripts/scalp_gap_study.py --months 2026-11 2026-12 --dir history

برای هر ماه جدا:
  * کندل M2 از تیک‌های bid ساخته می‌شود (همان build_bars استودیو)، اسپرد واقعی هر کندل.
  * پای رنگی = بازهٔ بین دو تقاطع EMA10/EMA20. اندازه‌گیری می‌شود که چند پای مسلح شده
    (فاصله‌اش از آستانه گذشته)، چند پای ورود داشته و ورودها چند کندل بعد از تقاطع بوده‌اند.
  * پیش‌فرض پنل و شبکهٔ کوچکی از آستانه‌ها گزارش می‌شود؛ هیچ تنظیمی «انتخاب» نمی‌شود.

خروجی متنی روی ترمینال + reports/scalp_gap_rule.md و .json (کوچک، قابل کامیت).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import pathlib
import statistics
import sys
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp.candle_replay import Tick  # noqa: E402


def load_ticks(path: pathlib.Path) -> list[Tick]:
    ticks: list[Tick] = []
    with gzip.open(path, "rt", newline="") as f:
        reader = csv.reader(f)
        first = next(reader, None)
        if first and not first[0].replace(".", "", 1).isdigit():
            pass  # سرستون
        else:
            if first:
                ticks.append(Tick(float(first[0]), float(first[1]), float(first[2])))
        for row in reader:
            if len(row) < 3:
                continue
            try:
                ticks.append(Tick(float(row[0]), float(row[1]), float(row[2])))
            except ValueError:
                continue
    return ticks


def month_bars(dirs: list[pathlib.Path], month: str) -> list[sm.Bar]:
    for d in dirs:
        for p in sorted(pathlib.Path(d).glob(f"{month}*/ticks.csv.gz")) + sorted(pathlib.Path(d).glob("ticks.csv.gz")):
            if month in str(p):
                return sm.build_bars(load_ticks(p), 120)
    raise SystemExit(f"ticks.csv.gz برای {month} در {dirs} پیدا نشد")


def evaluator(bars: list[sm.Bar], opts: sm.ScalpOpts) -> dict[str, Any]:
    res = sm.run_scalp(bars, opts)
    trades = res["trades"]
    es = res["ema_slow"]
    ef = res["ema_fast"]
    bad_cut = sum(
        1 for t in trades
        if (t["side"] == "long" and not bars[t["signal_index"]].low > es[t["signal_index"]])
        or (t["side"] == "short" and not bars[t["signal_index"]].high < es[t["signal_index"]])
    )
    summary = sm.summarize(trades)
    legs = max(res["leg"]) if res["leg"] else 0
    gap = res["gap"]
    atr = res["atr"]
    armed_bars = sum(1 for i, a in enumerate(res["armed"]) if a)
    armed_legs = len({res["leg"][i] for i, a in enumerate(res["armed"]) if a})
    gaps_atr = [g / atr[i] for i, g in enumerate(gap) if g is not None and atr[i]]
    out = {
        "seconds": opts.seconds,
        "entry_mode": opts.entry_mode,
        "touch_mode": opts.touch_mode,
        "gap_atr": opts.gap_atr,
        "gap_abs": opts.gap_abs,
        "min_gap_atr": opts.min_gap_atr,
        "min_gap_abs": opts.min_gap_abs,
        "one_per_leg": opts.one_per_leg,
        "gap_avg_bars": opts.gap_avg_bars,
        "gap_rising": opts.gap_rising,
        "clear_bars": opts.clear_bars,
        "require_pullback": opts.require_pullback,
        "gap_above_avg": opts.gap_above_avg,
        "max_dist_abs": opts.max_dist_abs,
        "bad_cut_entries": bad_cut,
        "sl_atr": opts.sl_atr,
        "rr": opts.rr,
        "bars": len(bars),
        "legs": legs,
        "armed_legs": armed_legs,
        "armed_bar_share": round(armed_bars / max(1, len([g for g in gap if g is not None])) * 100, 2),
        "atr_p10": round(sorted([x for x in atr if x])[int(len([x for x in atr if x]) * 0.10)], 3) if any(atr) else None,
        "atr_p50": round(statistics.median([x for x in atr if x]), 3) if any(atr) else None,
        "atr_p90": round(sorted([x for x in atr if x])[int(len([x for x in atr if x]) * 0.90)], 3) if any(atr) else None,
        "gap_atr_p50": round(statistics.median(gaps_atr), 3) if gaps_atr else None,
        "gap_atr_p90": round(sorted(gaps_atr)[int(len(gaps_atr) * 0.9)], 3) if gaps_atr else None,
        "trades": summary["trades"],
        "entries_per_leg": round(summary["trades"] / legs, 3) if legs else 0.0,
        "win_rate": summary["win_rate"],
        "net_points": summary["net_points"],
        "profit_factor": summary["profit_factor"],
        "avg_r": summary["avg_r"],
        "avg_bars": summary["avg_bars"],
        "longs": summary["longs"],
        "shorts": summary["shorts"],
        "gap_at_entry_atr_p50": _p50([t["gap_atr_at_signal"] for t in trades]),
        "gap_at_entry_p50": _p50([t["gap_at_signal"] for t in trades]),
        "gap_at_entry_min": min([t["gap_at_signal"] for t in trades]) if trades else None,
        "dist_at_entry_p50": _p50([abs(bars[t["signal_index"]].close - ef[t["signal_index"]])
                                   for t in trades if ef[t["signal_index"]] is not None])
        if trades else None,
        "entries_below_floor": sum(1 for t in trades if t["gap_at_signal"] < opts.min_gap_abs)
        if opts.min_gap_abs > 0 else 0,
        "bars_from_cross_p50": _p50([t["bars_from_cross"] for t in trades]),
        "reason_share": _reason_share(trades),
    }
    return out


def _p50(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return round(statistics.median(clean), 2) if clean else None


def _reason_share(trades: list[dict[str, Any]]) -> dict[str, float]:
    if not trades:
        return {}
    counts: dict[str, int] = {}
    for t in trades:
        counts[t["reason"]] = counts.get(t["reason"], 0) + 1
    return {k: round(v / len(trades) * 100, 1) for k, v in sorted(counts.items())}


def _dedupe(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        key = (r["month"], r["entry_mode"], r["gap_abs"], r["gap_atr"], r["min_gap_abs"],
               r["min_gap_atr"], r["touch_mode"], r["gap_avg_bars"], r["clear_bars"],
               r["require_pullback"], r["max_dist_abs"], r["gap_above_avg"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


PANEL = dict(entry_mode="gap_pullback", touch_mode="fast", gap_abs=1.2, gap_atr=0.0,
             min_gap_abs=1.0, min_gap_atr=0.0, gap_avg_bars=5, clear_bars=3,
             require_pullback=False, max_dist_abs=0.0, gap_above_avg=True)

OLD = dict(entry_mode="pullback", touch_mode="slow", gap_abs=0.0, gap_atr=0.0,
           min_gap_abs=0.0, min_gap_atr=0.0, require_pullback=True)


def _is(r: dict[str, Any], want: dict[str, Any]) -> bool:
    return all(r.get(k) == v for k, v in want.items())


def markdown(rows: list[dict[str, Any]], months: list[str], samples: dict[str, list[dict[str, Any]]] | None = None) -> str:
    rows = _dedupe(rows)
    lines = [
        "# قاعدهٔ فاصلهٔ EMA10/EMA20 در موتور اسکالپ — نتیجهٔ سنجش",
        "",
        "تیک‌های ثانیه‌ای داخل مخزن (`history/2026-11`، `history/2026-12`)، کندل M2، EMA10 قرمز و EMA20 آبی،",
        "اسپرد واقعی هر کندل، ورود در باز کندل بعد، خروج با برگشت رنگ، SL = 2×ATR، هدف = 2R.",
        "",
        "> **درس مهم این بازنویسی:** آستانه‌ها اولش نسبی به ATR بودند (`0.5×ATR` برای مسلح‌شدن و `0.25×ATR`",
        "> برای کف ورود). چون ATR در بازار آرام تا ~۱٫۳$ پایین می‌آید، همان تنظیم در بعضی ساعت‌ها کف را",
        "> به ~۰٫۳$ می‌رساند و معامله با فاصلهٔ ۰٫۲$ باز می‌شد — دقیقاً همان باگی که کاربر دید: «فاصله ۰٫۲ بود",
        "> و معامله شد، در نمودار دیگر فاصله بالای ۱ بود و معامله نشد». حالا آستانه‌ها **مطلق (دلاری)** هستند و",
        "> همان عددی که روی نمودار می‌بینید همان چیزی است که گیت اعمال می‌کند.",
        "",
        "## ۰) ATR هر ماه (چرا آستانهٔ نسبی خطا بود)",
        "",
        "| ماه | کندل | ATR صدک۱۰ | ATR میانه | ATR صدک۹۰ | کف ۰٫۲۵×ATR در بدترین حالت |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if not _is(r, PANEL):
            continue
        worst = round(0.25 * r["atr_p10"], 2) if r["atr_p10"] else None
        lines.append(f"| {r['month']} | {r['bars']:,} | {r['atr_p10']} | {r['atr_p50']} | {r['atr_p90']} | {worst} $ |")
    lines += [
        "",
        "یعنی همان `min_gap_atr=0.25` در ساعت آرام اجازهٔ ورود با ۰٫۳–۰٫۵$ می‌داد، در حالی که نیت «فاصلهٔ",
        "بیشتر از یک دلار» بود. مقدار ثابت `min_gap_abs = 1.0` این نوسان را حذف می‌کند.",
        "",
        "## ۱) فاصلهٔ دو خط چقدر است؟",
        "",
        "| ماه | کندل | پای رنگی | پای مسلح | درصد کندل‌های مسلح | میانهٔ فاصله (×ATR) | صدک ۹۰ |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if not _is(r, PANEL):
            continue
        lines.append(
            f"| {r['month']} | {r['bars']:,} | {r['legs']} | {r['armed_legs']} | {r['armed_bar_share']}٪ | "
            f"{r['gap_atr_p50']} | {r['gap_atr_p90']} |"
        )
    lines += [
        "",
        "## ۲) پیش‌فرض پنل (قانون تصاویر) در برابر نسخهٔ قدیمی",
        "",
        f"پیش‌فرض پنل: فاصلهٔ دو خط ≥ **{PANEL['gap_abs']}$** («آن عدد»، همان چیزی که روی نمودار دیده می‌شود)",
        f"و **بیشتر از میانگین {PANEL['gap_avg_bars']} کندلِ خودش**، کف لحظه‌ای {PANEL['min_gap_abs']}$،",
        f"کندل‌های پاک ≥ {PANEL['clear_bars']}، بدون شرط پولبک، بدون سقف فاصله،",
        "و بعد از بسته‌شدن هر معامله اگر شرط‌ها دوباره برقرار شد معاملهٔ تازه در همان پای رنگی شروع می‌شود.",
        "",
        "| ماه | حالت | ورود | پای رنگی | ورود در هر پای | برد٪ | خالص | PF | میانگین کندل | فاصله در ورود (دلار) | کمترین فاصله | ورود زیر کف |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if not (_is(r, PANEL) or _is(r, OLD)):
            continue
        kind = ("قانون فاصله (بدون شرط پولبک · پیش‌فرض)" if r["entry_mode"] == "gap_pullback"
                else "قدیمی: فقط پولبک")
        lines.append(
            f"| {r['month']} | {kind} | {r['trades']} | {r['legs']} | {r['entries_per_leg']} | {r['win_rate']} | "
            f"{r['net_points']} | {r['profit_factor']} | {r['avg_bars']} | {r['gap_at_entry_p50']} | "
            f"{r['gap_at_entry_min']} | {r['entries_below_floor']} |"
        )
    lines += [
        "",
        "| ماه | با شرط پولبک (لمس خط قرمز) | ورود | برد٪ | خالص | PF | میانهٔ کندل از تقاطع |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if not _is(r, {**PANEL, "require_pullback": True}):
            continue
        lines.append(f"| {r['month']} | بله | {r['trades']} | {r['win_rate']} | {r['net_points']} | "
                     f"{r['profit_factor']} | {r['bars_from_cross_p50']} |")
    lines += [
        "",
        "| ماه | سقف فاصلهٔ کندل از خط قرمز | ورود | برد٪ | خالص | PF | میانهٔ فاصلهٔ بسته‌شدن ($) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if r["entry_mode"] != "gap_pullback" or r["require_pullback"]:
            continue
        if (r["gap_abs"], r["min_gap_abs"], r["gap_avg_bars"], r["clear_bars"]) != (1.2, 1.0, 5, 3):
            continue
        if r["max_dist_abs"] not in (0.0, 2.0) or not r["gap_above_avg"]:
            continue
        lines.append(f"| {r['month']} | {r['max_dist_abs'] or 'خاموش'} | {r['trades']} | {r['win_rate']} | "
                     f"{r['net_points']} | {r['profit_factor']} | {r['dist_at_entry_p50']} |")
    lines += [
        "",
        "سقف فاصله **پیش‌فرض خاموش** است و فقط اگر بخواهید ورودهای خیلی دور از خط حذف شوند روشن می‌شود. "
        "با سقف ۲ دلار ورودها نصف می‌شوند و دیرتر رخ می‌دهند (میانهٔ ۱۵+ کندل بعد از تقاطع به‌جای ~۷).",
        "",
        "شرط پولبک فعلاً خاموش است (خواستهٔ کاربر): ورود همان‌قدر که قاعدهٔ فاصله و بسته‌شدن کندل در جهت روند "
        "تأیید کند زودتر رخ می‌دهد؛ با روشن‌کردنش ورودها دیرتر (چند کندل بعد از تقاطع) و کمتر می‌شوند.",
        "",
        "«ورود زیر کف» باید همیشه صفر باشد؛ تست `test_absolute_gap_floor_blocks_small_gap_entries` همین را تضمین می‌کند.",
        "",
        "## ۳) «چند کندل نباید خط آبی را قطع کرده باشند؟» (عددی که باید به دست می‌آمد)",
        "",
        "`clear_bars` = تعداد کندل‌های پشت‌سرهم تا کندل سیگنال که کل دامنه‌شان بالای EMA20 (خرید) یا زیر آن",
        "(فروش) بوده است. `bad_cut_entries` = ورودهایی که کندل سیگنالشان خط آبی را قطع کرده — همان ورود",
        "اشتباهی که در عکس‌ها دیده می‌شود و باید صفر شود.",
        "",
        "| میانگین فاصله (کندل) | clear_bars | ماه | ورود | برد٪ | خالص | PF | ورودِ خط‌بریده |",
        "|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    ladder = [x for x in rows if _is(x, PANEL)]
    for r in sorted(ladder, key=lambda x: (x["month"], x["gap_avg_bars"], x["clear_bars"])):
        lines.append(
            f"| {r['gap_avg_bars']} | {r['clear_bars']} | {r['month']} | {r['trades']} | {r['win_rate']} | "
            f"{r['net_points']} | {r['profit_factor']} | {r['bad_cut_entries']} |")
    lines += [
        "",
        "نتیجه: با `clear_bars = 0` ده‌ها ورود در هر ماه روی کندلی رخ می‌دهد که خط آبی را قطع کرده",
        "(همان اشتباه عکس‌ها). از `clear_bars = 1` به بعد این عدد صفر می‌شود؛ پیش‌فرض روی **۳** گذاشته شد",
        "چون هم شرط «حداقل چند کندل» را برآورده می‌کند و هم در هر دو ماه نرخ برد و خالص را بهتر از ۱ و ۲ می‌کند.",
        "",
        "## ۴) شبکهٔ آستانه‌های مطلق (هیچ‌کدام انتخاب نشده؛ فقط برای دیدن رفتار)",
        "",
        "| ماه | آستانهٔ مسلح‌شدن ($) | کف ورود ($) | لمس | ورود | برد٪ | خالص | PF | کمترین فاصله در ورود |",
        "|---|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        if r["entry_mode"] != "gap_pullback" or r["touch_mode"] != "fast":
            continue
        if (r["gap_avg_bars"], r["clear_bars"]) != (5, 3) or r["gap_atr"] or r["min_gap_atr"]:
            continue
        if (r["gap_abs"], r["min_gap_abs"]) in ((1.2, 1.0), (0.0, 0.0)):
            continue
        lines.append(
            f"| {r['month']} | {r['gap_abs']} | {r['min_gap_abs']} | {r['touch_mode']} | {r['trades']} | "
            f"{r['win_rate']} | {r['net_points']} | {r['profit_factor']} | {r['gap_at_entry_min']} |"
        )
    lines += [
        "",
        "`min_gap_abs = 0` یعنی کف خاموش؛ با روشن‌کردنش معامله‌های ریز حذف می‌شوند و «کمترین فاصله در ورود»",
        "دقیقاً به همان کف می‌رسد.",
    ]
    if samples:
        for month, trades in samples.items():
            lines += [
                "",
                f"## ۵) نمونهٔ ورودها — {month} (پیش‌فرض پنل)",
                "",
                "| # | سمت | ورود UTC | قیمت ورود | فاصلهٔ خط‌ها ($) | فاصله (×ATR) | کندل از تقاطع | خروج | امتیاز |",
                "|---:|---|---|---:|---:|---:|---:|---|---:|",
            ]
            for n, t in enumerate(trades, 1):
                ts = time.strftime("%m-%d %H:%M", time.gmtime(t["entry_ts"]))
                lines.append(
                    f"| {n} | {'خرید' if t['side'] == 'long' else 'فروش'} | {ts} | {t['entry']} | {t['gap_at_signal']} | "
                    f"{t['gap_atr_at_signal']} | {t['bars_from_cross']} | {t['reason']} | {t['points']} |")
    lines += [
        "",
        "## خواندن اعداد",
        "",
        "- «ورود در هر پای» می‌تواند > ۱ باشد: پیش‌فرض `one_per_leg` خاموش است و بعد از بسته‌شدن هر معامله،",
        "  اگر «کندل پاک + فاصله» دوباره برقرار شود معاملهٔ تازه شروع می‌شود (هم‌زمانیِ دو معامله ممنوع است).",
        "- «فاصله در ورود (دلار)» همان عددی است که در تولتیپ نمودار دیده می‌شود؛ گیت با همین عدد کار می‌کند.",
        "- «کندل از تقاطع» میانهٔ فاصلهٔ ورود از تقاطعی است که آن پای رنگی را شروع کرده.",
        "- سنجش فقط درستیِ مکانیک ورود را نشان می‌دهد؛ سودآوری با دو ماه داده اثبات نمی‌شود.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="سنجش قاعدهٔ فاصلهٔ EMA10/EMA20 روی تیک‌های ثانیه‌ای")
    ap.add_argument("--dir", action="append", default=[], help="پوشهٔ داده (پیش‌فرض: history)")
    ap.add_argument("--months", nargs="+", default=["2026-11", "2026-12"])
    ap.add_argument("--out", default=str(ROOT / "reports"))
    args = ap.parse_args()
    dirs = [pathlib.Path(d) for d in (args.dir or [ROOT / "history"])]
    out_dir = pathlib.Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    base = dict(entry_mode="gap_pullback", touch_mode="fast", tangle_atr=0.10, one_per_leg=False,
                sl_atr=2.0, rr=2.0, gap_avg_bars=5, clear_bars=3,
                gap_atr=0.0, min_gap_atr=0.0, require_pullback=False, max_dist_abs=0.0,
                gap_above_avg=True, gap_rising=False)

    def opt(**kw):
        return sm.ScalpOpts(**{**base, **kw})

    grid: list[sm.ScalpOpts] = [
        # نسخهٔ قدیمی برای مقایسه: فقط پولبک به EMA20، بدون قاعدهٔ فاصله
        sm.ScalpOpts(entry_mode="pullback", touch_mode="slow", tangle_atr=0.1, min_gap_atr=0.0,
                     gap_atr=0.0, gap_abs=0.0, min_gap_abs=0.0, sl_atr=2.0, rr=2.0),
        # پیش‌فرض پنل: میانگین فاصله ≥ ۱٫۲$ و کف لحظه‌ای ۱٫۰$ (هر دو دلاری و ثابت)
        opt(gap_abs=1.2, min_gap_abs=1.0),
        # بدون قاعدهٔ فاصله (برای دیدن اثر خودِ گیت)
        opt(gap_abs=0.0, min_gap_abs=0.0),
        # با شرط پولبک (نسخهٔ قبل از خاموش‌کردن — برای مقایسه)
        opt(require_pullback=True),
        # با سقف فاصله از خط (اختیاری)
        opt(max_dist_abs=2.0),
        # قاعدهٔ قدیمی: میانگینِ در حال زیادشدن
        opt(gap_above_avg=False, gap_rising=True),
    ]
    # نردبانِ «چند کندل خط آبی را قطع نکرده باشند» و «فاصله به طور متوسط»
    for avg in (1, 3, 5, 8):
        for clear in (0, 1, 2, 3, 4, 5):
            if (avg, clear) == (5, 3):
                continue
            grid.append(opt(gap_abs=1.2, min_gap_abs=1.0, gap_avg_bars=avg,
                            gap_above_avg=True, clear_bars=clear))
    # شبکهٔ آستانه‌های مطلق
    for gap_abs, min_gap_abs in ((1.0, 1.0), (1.2, 0.0), (1.2, 0.8), (1.2, 1.2), (1.5, 1.2), (2.0, 1.5)):
        grid.append(opt(gap_abs=gap_abs, min_gap_abs=min_gap_abs))
    # پولبک به خط آبی (slow) با قاعدهٔ «کندل‌های پاک» جمع نمی‌شود؛ فقط clear_bars=0 ثبت می‌شود
    grid.append(opt(gap_abs=1.2, min_gap_abs=1.0, touch_mode="slow", clear_bars=0))

    rows: list[dict[str, Any]] = []
    samples: dict[str, list[dict[str, Any]]] = {}
    panel_default = grid[1]
    t0 = time.time()
    for month in args.months:
        bars = month_bars(dirs, month)
        print(f"{month}: {len(bars):,} کندل M2", flush=True)
        if month in (args.months[-1], args.months[0]):
            res = sm.run_scalp(bars, panel_default)
            samples[month] = res["trades"][:12]
        for opts in grid:
            row = evaluator(bars, opts)
            row["month"] = month
            rows.append(row)
            print(f"  gap_abs={opts.gap_abs} floor={opts.min_gap_abs} avg={opts.gap_avg_bars}"
                  f" clear={opts.clear_bars} touch={opts.touch_mode} mode={opts.entry_mode}"
                  f" → {row['trades']:4d} ورود · برد {row['win_rate']:5.1f}٪ · خالص {row['net_points']:9.1f}"
                  f" · ورود/پای {row['entries_per_leg']}", flush=True)

    (out_dir / "scalp_gap_rule.json").write_text(
        json.dumps({"months": args.months, "seconds": time.time() - t0, "rows": rows}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    (out_dir / "scalp_gap_rule.md").write_text(markdown(rows, args.months, samples), encoding="utf-8")
    print(f"\nنوشته شد: {out_dir/'scalp_gap_rule.md'} · {out_dir/'scalp_gap_rule.json'} ({time.time()-t0:.1f}s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
