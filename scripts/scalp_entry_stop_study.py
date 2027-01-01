#!/usr/bin/env python3
"""«کجای روند وارد می‌شویم؟» و «حد ضرر چقدر باید باشد؟» — اندازه‌گیری، بدون انتخاب تنظیم.

    .venv/bin/python scripts/scalp_entry_stop_study.py
    .venv/bin/python scripts/scalp_entry_stop_study.py --months 2026-11 2026-12

دو چیز اندازه‌گیری می‌شود و هیچ‌کدام حدس نیست:

۱) زمان ورود در پای رنگی
   برای هر سیگنال (مستقل از خروج) دو عدد حساب می‌شود:
     * `bars_from_cross`: چند کندل از تقاطع گذشته.
     * `pre_frac`: چه سهمی از حرکت پای رنگی **قبل از ورود** تمام شده
       (برای خرید: (close_signal - close_leg_start) / (leg_max - close_leg_start)).
       pre_frac نزدیک ۱ = ورود در انتهای روند؛ نزدیک ۰ = ورود در آغاز روند.
     * `room`: چند دلار تا سقف/کف همان پای رنگی باقی مانده.
   شبکهٔ ورودی از شل به سنگین اجرا می‌شود تا اثر «سخت‌ترکردن شرط» دیده شود.

۲) اندازهٔ نویز و حد ضرر
   نویز = ATR همان کندل‌ها (دلار) و MAE واقعی معامله‌ها (حداکثر حرکت مخالف تا لحظهٔ خروج قانونی).
   بعد برای چند حد ضرر (۲×ATR تا ۱۰ دلار) شبیه‌سازی می‌شود که چند معامله با حد ضرر بسته می‌شود؛
   اگر حد ضرر عامل خروج باشد یعنی «سفت» است.

خروجی: ترمینال + reports/scalp_entry_stop.md + .json
"""
from __future__ import annotations

import argparse
import csv
import dataclasses
import gzip
import json
import pathlib
import statistics
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp.candle_replay import Tick  # noqa: E402

MONTHS = ("2026-11", "2026-12")


def load_ticks(path: pathlib.Path) -> list[Tick]:
    ticks: list[Tick] = []
    with gzip.open(path, "rt", newline="") as f:
        reader = csv.reader(f)
        next(reader, None)
        for row in reader:
            if len(row) < 3:
                continue
            try:
                ticks.append(Tick(float(row[0]), float(row[1]), float(row[2])))
            except ValueError:
                continue
    return ticks


def month_bars(month: str, root: pathlib.Path) -> list[sm.Bar]:
    p = root / "history" / month / "ticks.csv.gz"
    if not p.exists():
        raise SystemExit(f"{p} پیدا نشد")
    return sm.build_bars(load_ticks(p), 120)


def pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    k = min(len(v) - 1, max(0, int(round((len(v) - 1) * q))))
    return v[k]


# ------------------------------------------------------------------ ۱) زمان ورود

def leg_bounds(bars: list[sm.Bar], leg_of: list[int], colour: list[int]) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for i, lg in enumerate(leg_of):
        if lg <= 0:
            continue
        b = bars[i]
        d = out.get(lg)
        if d is None:
            out[lg] = {"start": i, "end": i, "hi": b.high, "lo": b.low,
                       "start_close": b.close, "colour": colour[i], "bars": 1}
        else:
            d["end"] = i
            d["hi"] = max(d["hi"], b.high)
            d["lo"] = min(d["lo"], b.low)
            d["bars"] += 1
    return out


def entry_timing(bars: list[sm.Bar], opts: sm.ScalpOpts) -> dict[str, Any]:
    """برای هر پای رنگی «اولین ورود ممکن» را جدا از ورودهای بعدی اندازه می‌گیرد.

    ورودهای بعدی (re-entry) به‌طور طبیعی وسط/انتهای پا می‌افتند، پس معیار اصلی
    «جای اولین ورود هر پا» است: pre_frac نزدیک ۱ = ورود در انتهای روند.
    """
    res = sm.run_scalp(bars, opts)
    legs = leg_bounds(bars, res["leg"], res["colour"])
    ef, es = res["ema_fast"], res["ema_slow"]

    def place(i: int) -> tuple[float | None, float] | None:
        d = legs.get(res["leg"][i])
        if not d:
            return None
        c = bars[i].close
        if d["colour"] > 0:
            span = d["hi"] - d["start_close"]
            pre = (c - d["start_close"]) / span if span > 0 else None
            room = d["hi"] - c
        else:
            span = d["start_close"] - d["lo"]
            pre = (d["start_close"] - c) / span if span > 0 else None
            room = c - d["lo"]
        return (None if pre is None else max(0.0, min(1.5, pre)), room)

    sigs = [i for i, v in enumerate(res["signals"]) if v]
    first: dict[int, int] = {}
    for i in sigs:
        first.setdefault(res["leg"][i], i)

    def collect(idxs: list[int]) -> dict[str, Any]:
        pre, room, bfc, dist, dist_atr, far, cut = [], [], [], [], [], 0, 0
        for i in idxs:
            r = place(i)
            if r is None:
                continue
            if r[0] is not None:
                pre.append(r[0])
            room.append(r[1])
            bfc.append(res["bars_from_cross"][i] or 0)
            if ef[i] is not None:
                dd = abs(bars[i].close - ef[i])
                dist.append(dd)
                if res["atr"][i]:
                    dist_atr.append(dd / res["atr"][i])
                    if dd > res["atr"][i]:
                        far += 1
            if es[i] is not None and ((res["colour"][i] > 0 and bars[i].low <= es[i])
                                      or (res["colour"][i] < 0 and bars[i].high >= es[i])):
                cut += 1
        n = max(1, len(pre))
        return {
            "n": len(pre),
            "pre_frac_p50": round(pct(pre, 0.5) or 0.0, 3),
            "late_share": round(100 * sum(1 for p in pre if p > 0.7) / n, 1),
            "early_share": round(100 * sum(1 for p in pre if p < 0.3) / n, 1),
            "room_p50": round(pct(room, 0.5) or 0.0, 2),
            "bars_from_cross_p50": pct(bfc, 0.5),
            "dist_p50": round(pct(dist, 0.5) or 0.0, 2),
            "dist_atr_p50": round(pct(dist_atr, 0.5) or 0.0, 2),
            "far_share": round(100 * far / max(1, len(dist)), 1),
            "cut_share": round(100 * cut / n, 1),
        }

    allm = collect(sigs)
    firstm = collect(list(first.values()))
    return {
        "signals": len(sigs),
        "legs": len(legs),
        "legs_with_entry": len(first),
        "first": firstm,
        "all": allm,
    }


def _mean(rows: list[dict[str, Any]], key: str) -> float:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(statistics.mean(vals), 3) if vals else 0.0


def entry_grid(bars_by_month: dict[str, list[sm.Bar]]) -> list[dict[str, Any]]:
    base = dataclasses.asdict(sm.ScalpOpts())
    grid = [
        # (برچسب, تغییرها) — از شل‌ترین به سخت‌ترین
        ("فاصله ۰٫۲ · ۳ کندل پاک", dict(gap_abs=0.2, clear_bars=3)),
        ("فاصله ۰٫۳ · ۳ کندل پاک", dict(gap_abs=0.3, clear_bars=3)),
        ("فاصله ۰٫۴ · ۳ کندل پاک", dict(gap_abs=0.4, clear_bars=3)),
        ("شل‌ترین: فاصله ۰٫۶ · بدون کندل پاک · بدون «بالای میانگین»",
         dict(gap_abs=0.6, clear_bars=0, gap_above_avg=False)),
        ("شل: فاصله ۰٫۶ · ۱ کندل پاک", dict(gap_abs=0.6, clear_bars=1)),
        ("شل: فاصله ۰٫۶ · ۳ کندل پاک", dict(gap_abs=0.6, clear_bars=3)),
        ("فاصله ۱٫۲ · ۳ کندل پاک · بدون «بالای میانگین»",
         dict(gap_abs=1.2, clear_bars=3, gap_above_avg=False)),
        ("پیش‌فرض قبلی: فاصله ۱٫۲ · کف ۱$ · بدون سقف", dict(gap_abs=1.2, min_gap_abs=1.0, max_dist_abs=0.0)),
        ("پیش‌فرض جدید: فاصله ۰٫۶ · کف ۰٫۵$ · سقف ۴$", dict()),
        ("سخت: فاصله ۲٫۰ · ۳ کندل پاک", dict(gap_abs=2.0, clear_bars=3)),
        ("سخت‌تر: فاصله ۳٫۰ · ۳ کندل پاک", dict(gap_abs=3.0, clear_bars=3)),
        ("سخت: فاصله ۱٫۲ · ۵ کندل پاک", dict(gap_abs=1.2, clear_bars=5)),
        ("سخت: فاصله ۱٫۲ + پولبک", dict(gap_abs=1.2, clear_bars=3, require_pullback=True)),
        ("فاصله ۱٫۲ + بازشدن فاصله (widen 0.5$)", dict(gap_abs=1.2, clear_bars=3, widen_abs=0.5, widen_bars=3)),
        ("فاصله ۰٫۶ · ۳ پاک · سقف ۲$ (نزدیک خط)", dict(gap_abs=0.6, clear_bars=3, max_dist_abs=2.0)),
        ("فاصله ۰٫۶ · ۳ پاک · سقف ۳$ (نزدیک خط)", dict(gap_abs=0.6, clear_bars=3, max_dist_abs=3.0)),
        ("فاصله ۰٫۶ · ۳ پاک · سقف ۴$", dict(gap_abs=0.6, clear_bars=3, max_dist_abs=4.0)),
        ("فاصله ۰٫۶ · ۳ پاک · سقف ۵$", dict(gap_abs=0.6, clear_bars=3, max_dist_abs=5.0)),
        ("فاصله ۰٫۶ · ۳ پاک · بدون «بالای میانگین» · سقف ۳$",
         dict(gap_abs=0.6, clear_bars=3, gap_above_avg=False, max_dist_abs=3.0)),
        ("فاصله ۱٫۲ · ۳ پاک · سقف فاصله از خط ۳$", dict(gap_abs=1.2, clear_bars=3, max_dist_abs=3.0)),
        ("یک‌معامله‌در‌پا (۱٫۲ · ۳ پاک)", dict(gap_abs=1.2, clear_bars=3, one_per_leg=True)),
        ("یک‌معامله‌در‌پا + فاصله ۰٫۶", dict(gap_abs=0.6, clear_bars=3, one_per_leg=True)),
    ]
    rows: list[dict[str, Any]] = []
    for label, over in grid:
        merged = dict(base)
        merged.update(over)
        merged["exit_modes"] = ("colour",)
        opts = sm.ScalpOpts(**merged)
        per_month = [entry_timing(bars, opts) for bars in bars_by_month.values()]
        tot_sig = sum(m["signals"] for m in per_month)
        tot_legs = sum(m["legs"] for m in per_month)
        tot_first = sum(m["legs_with_entry"] for m in per_month)
        f_first = [m["first"] for m in per_month]
        f_all = [m["all"] for m in per_month]
        row = {
            "label": label,
            "params": over,
            "signals": tot_sig,
            "legs": tot_legs,
            "legs_with_entry": tot_first,
            "signals_per_leg": round(tot_sig / max(1, tot_legs), 3),
            "pre_frac_first_p50": round(statistics.median([m["pre_frac_p50"] for m in f_first]), 3),
            "late_first_share": _mean(f_first, "late_share"),
            "early_first_share": _mean(f_first, "early_share"),
            "room_first_p50": round(statistics.median([m["room_p50"] for m in f_first]), 2),
            "bfc_first_p50": statistics.median([m["bars_from_cross_p50"] for m in f_first]),
            "dist_p50": round(statistics.median([m["dist_p50"] for m in f_first]), 2),
            "dist_atr_p50": round(statistics.median([m["dist_atr_p50"] for m in f_first]), 2),
            "far_share": _mean(f_first, "far_share"),
            "cut_share": _mean(f_first, "cut_share"),
            "pre_frac_all_p50": round(statistics.median([m["pre_frac_p50"] for m in f_all]), 3),
        }
        rows.append(row)
        print(f"[entry] {label[:44]:44s} سیگنال {tot_sig:5d} · اولین‌ورود/پا {tot_first}/{tot_legs} "
              f"· pre_frac {row['pre_frac_first_p50']} · دیر {row['late_first_share']}% "
              f"· فاصله از خط {row['dist_p50']}$ ({row['dist_atr_p50']}×ATR) · اتاق {row['room_first_p50']}$")
    return rows


# ------------------------------------------------------------------ ۲) نویز و حد ضرر

def noise_and_stops(bars_by_month: dict[str, list[sm.Bar]]) -> dict[str, Any]:
    atr_pool: list[float] = []
    mae_pool: list[float] = []
    no_stop_rows: list[dict[str, Any]] = []
    for _m, bars in bars_by_month.items():
        o = sm.ScalpOpts(exit_modes=("colour",))          # بدون حد ضرر: خروج فقط با قاعده
        res = sm.run_scalp(bars, o)
        atr_pool += [v for v in res["atr"] if v]
        mae_pool += [t["mae"] for t in res["trades"]]
        no_stop_rows += res["trades"]
    atr_p50 = statistics.median(atr_pool)
    out: dict[str, Any] = {
        "atr_p10": round(pct(atr_pool, 0.10), 3),
        "atr_p50": round(atr_p50, 3),
        "atr_p90": round(pct(atr_pool, 0.90), 3),
        "mae_p50": round(pct(mae_pool, 0.50), 2),
        "mae_p90": round(pct(mae_pool, 0.90), 2),
        "mae_p99": round(pct(mae_pool, 0.99), 2),
        "mae_max": round(max(mae_pool), 2),
        "trades_no_stop": len(no_stop_rows),
        "stops": [],
    }
    # حد ضررهای نامزد: ۲×ATR (رفتار قبلی) تا ۵/۶ برابر نویز و چند عدد ثابت دلاری
    cands: list[tuple[str, dict[str, Any]]] = [
        ("۲×ATR (سفت، رفتار قبلی)", dict(sl_atr=2.0, sl_abs=0.0)),
        ("۴×ATR", dict(sl_atr=4.0, sl_abs=0.0)),
        ("۵×ATR", dict(sl_atr=5.0, sl_abs=0.0)),
        ("۶×ATR (پیش‌فرض جدید)", dict(sl_atr=6.0, sl_abs=0.0)),
        ("۸×ATR", dict(sl_atr=8.0, sl_abs=0.0)),
        ("۴ $ ثابت", dict(sl_atr=6.0, sl_abs=4.0)),
        ("۶ $ ثابت", dict(sl_atr=6.0, sl_abs=6.0)),
        ("۸ $ ثابت", dict(sl_atr=6.0, sl_abs=8.0)),
        ("۱۰ $ ثابت", dict(sl_atr=6.0, sl_abs=10.0)),
    ]
    for label, over in cands:
        trades: list[dict[str, Any]] = []
        for _m, bars in bars_by_month.items():
            kw = dict(exit_modes=("colour", "stop"))
            kw.update(over)
            trades += sm.run_scalp(bars, sm.ScalpOpts(**kw))["trades"]
        n = len(trades)
        stops = sum(1 for t in trades if t["reason"] == "stop")
        atr_risk = (over["sl_abs"] if over["sl_abs"] > 0 else over["sl_atr"] * atr_p50)
        out["stops"].append({
            "label": label,
            "risk_usd_p50": round(atr_risk, 2),
            "trades": n,
            "stop_share": round(100 * stops / max(1, n), 1),
            "target_share": round(100 * sum(1 for t in trades if t["reason"] == "target") / max(1, n), 1),
            "rule_share": round(100 * sum(1 for t in trades if t["reason"] not in ("stop", "target")) / max(1, n), 1),
            "avg_bars": round(statistics.mean([t["bars"] for t in trades]), 1) if trades else None,
        })
        r = out["stops"][-1]
        print(f"[stop] {label:26s} ریسک≈{r['risk_usd_p50']:5.2f}$ · حد ضرر "
              f"{r['stop_share']:5.1f}% · هدف {r['target_share']:4.1f}% · قاعده {r['rule_share']:5.1f}%")
    return out


def write_md(entry_rows: list[dict[str, Any]], stop: dict[str, Any], path: pathlib.Path) -> None:
    L: list[str] = []
    L.append("# زمان ورود در پای رنگی و اندازهٔ حد ضرر\n")
    L.append("اندازه‌گیری خام روی تیک‌های داخل مخزن (نوامبر + دسامبر ۲۰۲۶، کندل M2). "
             "هیچ تنظیمی اینجا «انتخاب» نشده؛ فقط اعداد است.\n")
    L.append("## ۱) کجای روند وارد می‌شویم؟\n")
    L.append("همهٔ ردیف‌ها روی **پیش‌فرض جدید** (فاصله ۰٫۶ · کف ۰٫۵$ · سقف ۴$) اجرا شده‌اند و فقط همان ستونِ "
             "نام‌برده تغییر می‌کند.\n")
    L.append("`pre_frac` = سهم حرکتی که **قبل از ورود** تمام شده (۱ = انتهای روند، ۰ = آغاز روند). "
             "اعداد روی **اولین ورود هر پای رنگی** است؛ ورودهای بعدی ذاتاً وسط/انتهای پا می‌افتند.\n")
    L.append("| تنظیم ورود | سیگنال | پا با ورود | سیگنال/پا | کندل از تقاطع | pre_frac میانه "
             "| ورود در ۳۰٪ آخر | ورود در ۳۰٪ اول | جای باقی‌مانده | فاصلهٔ کندل از EMA10 | ×ATR | دور از خط |")
    L.append("|" + "---|" * 12)
    for r in entry_rows:
        L.append(f"| {r['label']} | {r['signals']} | {r['legs_with_entry']}/{r['legs']} | {r['signals_per_leg']} "
                 f"| {r['bfc_first_p50']} | {r['pre_frac_first_p50']} | {r['late_first_share']}% "
                 f"| {r['early_first_share']}% | {r['room_first_p50']}$ | {r['dist_p50']}$ "
                 f"| {r['dist_atr_p50']} | {r['far_share']}% |")
    L.append("\n## ۲) نویز و حد ضرر\n")
    L.append(f"نویز (ATR کندل M2): میانه **{stop['atr_p50']}$** · صدک۱۰ {stop['atr_p10']}$ · صدک۹۰ {stop['atr_p90']}$\n")
    L.append(f"حرکت مخالف واقعی معامله (MAE، بدون حد ضرر): میانه {stop['mae_p50']}$ · "
             f"صدک۹۰ {stop['mae_p90']}$ · صدک۹۹ {stop['mae_p99']}$ · بیشترین {stop['mae_max']}$\n")
    L.append("| حد ضرر | ریسک≈ | معامله | حد ضرر عامل خروج | هدف | قاعده | کندل |")
    L.append("|---" + "|---:" * 6 + "|")
    for r in stop["stops"]:
        L.append(f"| {r['label']} | {r['risk_usd_p50']}$ | {r['trades']} | {r['stop_share']}% | "
                 f"{r['target_share']}% | {r['rule_share']}% | {r['avg_bars']} |")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", nargs="+", default=list(MONTHS))
    ap.add_argument("--dir", default=str(ROOT))
    args = ap.parse_args()
    bars_by_month = {m: month_bars(m, pathlib.Path(args.dir)) for m in args.months}
    print("کندل‌ها:", {m: len(b) for m, b in bars_by_month.items()})
    entry_rows = entry_grid(bars_by_month)
    stop = noise_and_stops(bars_by_month)
    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    write_md(entry_rows, stop, out / "scalp_entry_stop.md")
    (out / "scalp_entry_stop.json").write_text(
        json.dumps({"months": args.months, "entry": entry_rows, "stop": stop}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    print("→ reports/scalp_entry_stop.md")


if __name__ == "__main__":
    main()
