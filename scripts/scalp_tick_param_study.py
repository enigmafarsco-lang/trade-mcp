#!/usr/bin/env python3
"""آمار پارامترهای MA1 / MA2 / گرادیان (نمودارهای تیک استودیو) — فقط عدد، بدون انتخاب.

    .venv/bin/python scripts/scalp_tick_param_study.py
    .venv/bin/python scripts/scalp_tick_param_study.py --months 2026-11 --n 400000

برای هر پنجره اندازه‌گیری می‌شود:
  * `lag`: چند تیک (و چند ثانیه) خط از قیمت عقب است (بیشترین همبستگی با mid).
  * `turns/h`: چند بار در ساعت خط سقف/کف می‌زند (همان چیزی که سوییچ ۵/۱۴ می‌شمارد).
  * `amp_p50`: دامنهٔ میانهٔ یک سقف تا کف بعدی به دلار (یعنی «این چرخش چقدر ارزش دارد»).
  * `noise`: نسبت انحراف معیار تغییرات خط به تغییرات قیمت (کوچک‌تر = صاف‌تر).
برای گرادیان: `flips/h` (برگشت شیب گرادیان متوسط)، `signs/h` (تغییر علامت)، `|grad|p50`.

خروجی: ترمینال + reports/scalp_tick_params.md و .json
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]

MA1_GRID = (10, 20, 50, 100, 200)
MA2_GRID = (250, 500, 1000, 2000, 4000)
G_GRID = (2, 4, 8)
W_GRID = (20, 50, 100)


def load(month: str) -> tuple[np.ndarray, np.ndarray]:
    path = ROOT / "history" / month / "ticks.csv.gz"
    if not path.exists():
        raise SystemExit(f"{path} پیدا نشد")
    ts: list[float] = []
    mid: list[float] = []
    with gzip.open(path, "rt", newline="") as f:
        r = csv.reader(f)
        next(r, None)
        for row in r:
            if len(row) < 3:
                continue
            try:
                ts.append(float(row[0]))
                mid.append((float(row[1]) + float(row[2])) / 2.0)
            except ValueError:
                continue
    return np.asarray(ts, dtype=np.float64), np.asarray(mid, dtype=np.float64)


def sma(x: np.ndarray, n: int) -> np.ndarray:
    c = np.cumsum(np.insert(x, 0, 0.0))
    out = np.full(x.size, np.nan)
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def rolling_mean(x: np.ndarray, n: int) -> np.ndarray:
    v = np.where(np.isnan(x), 0.0, x)
    cnt = np.where(np.isnan(x), 0, 1)
    c, cc = np.cumsum(np.insert(v, 0, 0.0)), np.cumsum(np.insert(cnt, 0, 0))
    out = np.full(x.size, np.nan)
    s = (c[n:] - c[:-n]) / np.maximum(1, cc[n:] - cc[:-n])
    out[n - 1:] = s
    return out


def turn_points(x: np.ndarray) -> np.ndarray:
    """اندیس کندل‌های سقف/کف محلی خط (تغییر علامت مشتق) — همان چیزی که سوییچ ۵/۱۴ می‌شمارد."""
    d = np.diff(x)
    idx = np.where(~np.isnan(d))[0]
    sgn = np.sign(d[idx])
    keep = sgn != 0
    idx, sgn = idx[keep], sgn[keep]
    if idx.size < 2:
        return np.array([], dtype=int)
    ch = np.where(sgn[1:] != sgn[:-1])[0]
    return idx[ch + 1]


def sign_changes(x: np.ndarray) -> int:
    """تعداد رد شدن مقدار از صفر (+/−) — «تغییر علامت». """
    v = x[~np.isnan(x)]
    if v.size < 2:
        return 0
    s = np.sign(v)
    s = s[s != 0]
    return int(np.sum(s[1:] != s[:-1])) if s.size > 1 else 0


def lag_ticks(x: np.ndarray, ref: np.ndarray, maxlag: int = 4000, window: int = 300_000) -> tuple[int, float]:
    """تأخیر خط نسبت به قیمت: بیشینهٔ همبستگی بین x[t] و ref[t-k] (FFT)."""
    n = min(window, x.size)
    a = x[-n:].copy()
    b = ref[-n:].copy()
    m = np.isnan(a) | np.isnan(b)
    if m.any():
        c = np.cumsum(m)
        first = int(np.argmax(c == 0)) if (c == 0).any() else 0
        a, b = a[first:], b[first:]
        n = a.size
    a = a - a.mean()
    b = b - b.mean()
    size = 1 << int(np.ceil(np.log2(2 * n)))
    fa, fb = np.fft.rfft(a, size), np.fft.rfft(b, size)
    c = np.fft.irfft(fa * np.conj(fb), size)[:maxlag + 1]
    overlap = n - np.arange(maxlag + 1)
    overlap[overlap <= 0] = 1
    sa, sb = np.sqrt((a * a).sum()), np.sqrt((b * b).sum())
    norm = c / overlap / (sa * sb) * n
    k = int(np.argmax(norm))
    return k, round(float(norm[k]), 4)


def cross_per_hour(a: np.ndarray, b: np.ndarray, hours: float) -> float:
    d = a - b
    v = np.sign(d[~np.isnan(d)])
    v = v[v != 0]
    if v.size < 2:
        return 0.0
    return round(float(np.sum(v[1:] != v[:-1])) / hours, 2)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", nargs="+", default=["2026-11", "2026-12"])
    args = ap.parse_args()

    rows_ma1, rows_ma2, rows_grad = [], [], []
    markets = []
    for month in args.months:
        ts, mid = load(month)
        hours = (ts[-1] - ts[0]) / 3600.0
        dt = np.diff(ts)
        dt = dt[dt > 0]
        tick_s = float(np.median(dt)) if dt.size else 0.0
        markets.append({"month": month, "ticks": int(ts.size), "hours": round(hours, 2),
                        "tick_seconds_p50": round(tick_s, 3)})
        print(f"[{month}] تیک {ts.size:,} · ساعت {hours:.1f} · فاصلهٔ میانهٔ تیک {tick_s:.3f}s")

        dmid = np.abs(np.diff(mid))
        ma2_default = sma(mid, 1000)
        ma1_default = sma(mid, 20)
        for n in MA1_GRID:
            x = sma(mid, n)
            lg, corr = lag_ticks(x, mid, maxlag=min(4000, 2 * n + 50))
            tp = turn_points(x)
            amp = np.abs(np.diff(x[tp])) if tp.size > 1 else np.array([])
            rows_ma1.append({
                "month": month, "n": n, "lag_ticks": lg, "lag_seconds": round(lg * tick_s, 1), "corr": corr,
                "turns_per_h": round(tp.size / hours, 1),
                "amp_p50": round(float(np.median(amp)), 3) if amp.size else None,
                "cross_ma2_per_h": cross_per_hour(x, ma2_default, hours),
                "noise": round(float(np.nanstd(np.diff(x)) / np.nanstd(np.diff(mid))), 3),
            })
            print(f"  MA1 n={n:4d}: lag {lg:4d}t ({lg * tick_s:6.1f}s) · چرخش {rows_ma1[-1]['turns_per_h']:6.1f}/h"
                  f" · دامنه {rows_ma1[-1]['amp_p50']}$ · تقاطع با MA2 {rows_ma1[-1]['cross_ma2_per_h']}/h"
                  f" · نویز {rows_ma1[-1]['noise']}")
        for n in MA2_GRID:
            x = sma(mid, n)
            lg, corr = lag_ticks(x, mid, maxlag=min(4000, 2 * n + 50))
            tp = turn_points(x)
            amp = np.abs(np.diff(x[tp])) if tp.size > 1 else np.array([])
            rows_ma2.append({
                "month": month, "n": n, "lag_ticks": lg, "lag_seconds": round(lg * tick_s, 1), "corr": corr,
                "turns_per_h": round(tp.size / hours, 2),
                "amp_p50": round(float(np.median(amp)), 3) if amp.size else None,
                "cross_ma1_per_h": cross_per_hour(x, ma1_default, hours),
                "noise": round(float(np.nanstd(np.diff(x)) / np.nanstd(np.diff(mid))), 3),
            })
            print(f"  MA2 n={n:4d}: lag {lg:4d}t ({lg * tick_s:6.1f}s) · چرخش {rows_ma2[-1]['turns_per_h']:6.2f}/h"
                  f" · دامنه {rows_ma2[-1]['amp_p50']}$ · تقاطع با MA1 {rows_ma2[-1]['cross_ma1_per_h']}/h"
                  f" · نویز {rows_ma2[-1]['noise']}")

        # گرادیان متوسط MA1 (n=20) با G و پنجرهٔ میانگین مختلف
        base = sma(mid, 20)
        for g in G_GRID:
            grad = np.full(base.size, np.nan)
            grad[g:] = base[g:] - base[:-g]
            for w in W_GRID:
                avg = rolling_mean(grad, w)
                flips = int(turn_points(avg).size)
                signs = sign_changes(avg)
                rows_grad.append({
                    "month": month, "g": g, "w": w,
                    "flips_per_h": round(flips / hours, 1),
                    "signs_per_h": round(signs / hours, 1),
                    "grad_abs_p50": round(float(np.median(np.abs(avg[~np.isnan(avg)]))), 3),
                })
                print(f"  گرادیان MA1 G={g} · میانگین {w}: برگشت شیب {flips / hours:6.1f}/h"
                      f" · تغییر علامت {signs / hours:6.2f}/h · |grad| {rows_grad[-1]['grad_abs_p50']}$")

    out = ROOT / "reports"
    out.mkdir(exist_ok=True)
    (out / "scalp_tick_params.json").write_text(
        json.dumps({"markets": markets, "ma1": rows_ma1, "ma2": rows_ma2, "grad": rows_grad},
                   ensure_ascii=False, indent=1), encoding="utf-8")

    L = ["# آمار پارامترهای MA1 / MA2 / گرادیان (تیک)\n",
         "پنجره‌ها بر حسب **تعداد تیک** هستند (همان ورودی‌های استودیو). اعداد میانگین دو ماه است.\n",
         "## بازار\n", "| ماه | تیک | ساعت | فاصلهٔ میانهٔ تیک |", "|---|---:|---:|---:|"]
    for m in markets:
        L.append(f"| {m['month']} | {m['ticks']:,} | {m['hours']} | {m['tick_seconds_p50']}s |")
    for title, rows in (("MA1", rows_ma1), ("MA2", rows_ma2)):
        L += ["", f"## {title}\n",
              "| پنجره (تیک) | تأخیر (تیک) | تأخیر (ثانیه) | همبستگی با قیمت | چرخش در ساعت | دامنهٔ میانهٔ چرخش | تقاطع در ساعت | نویز |",
              "|---:|---:|---:|---:|---:|---:|---:|---:|"]
        agg: dict[int, list[dict]] = {}
        for r in rows:
            agg.setdefault(r["n"], []).append(r)
        for n, rs in agg.items():
            L.append(f"| {n} | {rs[0]['lag_ticks']} | {round(sum(x['lag_seconds'] for x in rs) / len(rs), 1)} "
                     f"| {round(sum(x['corr'] for x in rs) / len(rs), 3)} "
                     f"| {round(sum(x['turns_per_h'] for x in rs) / len(rs), 2)} "
                     f"| {round(sum(x['amp_p50'] for x in rs) / len(rs), 3)}$ "
                     f"| {round(sum(x.get('cross_ma2_per_h', x.get('cross_ma1_per_h', 0)) for x in rs) / len(rs), 2)} "
                     f"| {round(sum(x['noise'] for x in rs) / len(rs), 3)} |")
    L += ["", "## گرادیان متوسط MA1 (روی MA1 با پنجرهٔ ۲۰)\n",
          "| G (تیک) | پنجرهٔ میانگین | برگشت شیب در ساعت | تغییر علامت در ساعت | \\|گرادیان\\| میانه |",
          "|---:|---:|---:|---:|---:|"]
    agg2: dict[tuple[int, int], list[dict]] = {}
    for r in rows_grad:
        agg2.setdefault((r["g"], r["w"]), []).append(r)
    for (g, w), rs in sorted(agg2.items()):
        L.append(f"| {g} | {w} | {round(sum(x['flips_per_h'] for x in rs) / len(rs), 1)} "
                 f"| {round(sum(x['signs_per_h'] for x in rs) / len(rs), 2)} "
                 f"| {round(sum(x['grad_abs_p50'] for x in rs) / len(rs), 3)}$ |")
    (out / "scalp_tick_params.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("→ reports/scalp_tick_params.md")


if __name__ == "__main__":
    main()
