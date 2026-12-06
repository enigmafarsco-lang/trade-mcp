"""آزمون نظریه روی M1 واقعی طلا — سه چیزی که هیچ‌کس با هم تست نکرده بود.

منبع نظریه (arXiv 2501.16772، ۱۴ سال تیک فیوچرز، ۱۶ بازار، شامل طلا):
  ۱. در مقیاس دقیقه، قیمت **برمی‌گردد**، نه ادامه.
  ۲. ولی هرچه روند قوی‌تر، برگشت **ضعیف‌تر** (جملهٔ مکعبی مثبت).
  ۳. خبر/رویداد، برگشت را ضعیف می‌کند.

و از تاریخچهٔ خود این ریپو (کامیت‌های bet_count و wave_gate):
  ۴. واحد استقلال **روز** است، نه معامله. اگر ۵۰۰ ردیف یک روز را ۵۰۰ مشاهده
     بشماری، t مصنوعی ۲۲ برابر بزرگ‌تر می‌شود.
  ۵. کنترل درست، **ورود تصادفی همان روز با همان سمت** است. بدون آن، رانش
     خود طلا به‌جای لبه فروخته می‌شود.

اجرا:
    python3 research/waves_audit/wave_theory_test.py --dir /tmp/ex25 --years 2023-2026

هیچ چیزی اجرا نمی‌کند. ORDERS=0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wave_audit import load_exness_csv, spread_series  # noqa: E402

LOOK = 15          # دقیقهٔ نگاه برای سنجش موج
BIG = 8.0          # آستانهٔ موج بزرگ، بر حسب σ یک‌دقیقه
HOLDS = (5, 15, 60)


def _ols(y: list[float], X: list[list[float]]) -> list[float] | None:
    k, n = len(X[0]), len(y)
    A = [[sum(X[i][a] * X[i][b] for i in range(n)) for b in range(k)] for a in range(k)]
    B = [sum(X[i][a] * y[i] for i in range(n)) for a in range(k)]
    for c in range(k):
        p = max(range(c, k), key=lambda r: abs(A[r][c]))
        A[c], A[p] = A[p], A[c]
        B[c], B[p] = B[p], B[c]
        if abs(A[c][c]) < 1e-12:
            return None
        for r in range(c + 1, k):
            f = A[r][c] / A[c][c]
            for cc in range(c, k):
                A[r][cc] -= f * A[c][cc]
            B[r] -= f * B[c]
    x = [0.0] * k
    for r in range(k - 1, -1, -1):
        x[r] = (B[r] - sum(A[r][c] * x[c] for c in range(r + 1, k))) / A[r][r]
    return x


def _load(path: Path):
    bars = load_exness_csv(path)
    sp = spread_series(bars)
    rets = [bars[i]["c"] - bars[i - 1]["c"] for i in range(1, len(bars))]
    sd = statistics.pstdev(rets) or 1e-9
    return bars, sp, sd


def events(bars, sp, sd, hold: int, thr: float = BIG):
    """(تاریخ، سود خالص در جهت موج، سود خالص در جهت برعکس) — نان‌هم‌پوشان."""
    out, i = [], LOOK
    while i + hold < len(bars):
        phi = (bars[i]["c"] - bars[i - LOOK]["c"]) / sd
        if abs(phi) >= thr:
            side = 1 if phi > 0 else -1
            g = side * (bars[i + hold]["c"] - bars[i]["c"])
            d = dt.datetime.utcfromtimestamp(bars[i]["ts"]).date()
            out.append((d, g - sp[i], -g - sp[i]))
            i += hold
        else:
            i += 1
    return out


def drift_events(bars, sp, hold: int, seed: int = 11):
    """کنترل رانش: همان نگهداری، لحظهٔ تصادفی، سمت شیر یا خط."""
    rnd = random.Random(seed)
    out, i = [], LOOK
    while i + hold < len(bars):
        side = 1 if rnd.random() < 0.5 else -1
        g = side * (bars[i + hold]["c"] - bars[i]["c"])
        d = dt.datetime.utcfromtimestamp(bars[i]["ts"]).date()
        out.append((d, g - sp[i]))
        i += hold
    return out


def always_long(bars, sp, hold: int):
    """رانش خالص: خرید در هر لحظه، بدون هیچ سیگنالی."""
    out, i = [], LOOK
    while i + hold < len(bars):
        d = dt.datetime.utcfromtimestamp(bars[i]["ts"]).date()
        out.append((d, (bars[i + hold]["c"] - bars[i]["c"]) - sp[i]))
        i += hold
    return out


def day_stats(ev) -> tuple[int, int, float, float, float]:
    """(n، تعداد روز، میانگین روزانه، t روی روز، درصد روزهای مثبت)."""
    by: dict = {}
    for d, v in ev:
        by.setdefault(d, []).append(v)
    days = [statistics.mean(v) for v in by.values() if len(v) >= 2]
    if len(days) < 10:
        return (len(ev), len(days), 0.0, 0.0, 0.0)
    m = statistics.mean(days)
    sd = statistics.pstdev(days) or 1e-9
    return (len(ev), len(days), m, m / (sd / len(days) ** 0.5),
            100.0 * sum(1 for d in days if d > 0) / len(days))


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dir", default="/tmp/ex25")
    p.add_argument("--years", default="2023-2026")
    p.add_argument("--json", default="")
    a = p.parse_args(argv)

    y0, _, y1 = a.years.partition("-")
    years = list(range(int(y0), int(y1 or y0) + 1))
    root = Path(a.dir).expanduser()
    files = {y: root / f"ex{y}.csv" for y in years}
    missing = [str(f) for f in files.values() if not f.exists()]
    if missing:
        print(f"ERROR: نیست: {', '.join(missing)}", file=sys.stderr)
        return 2

    report: dict = {"years": years, "look": LOOK, "big_sigma": BIG}
    L: list[str] = []
    L.append("=" * 96)
    L.append("آزمون نظریه روی M1 واقعی طلا — برگشت، مکعبی، رانش، و واحد روز")
    L.append("=" * 96)

    # ---------- ۱) جملهٔ مکعبی ----------
    L.append("")
    L.append("۱) رگرسیون  fwd = a + b·φ + c·φ³   (φ = حرکت ۱۵ دقیقه ÷ σ یک‌دقیقه، fwd = ۵ دقیقهٔ بعد)")
    L.append("   نظریه: در دقیقه b منفی (برگشت) و c مثبت (موج قوی برگشت کمتر).")
    L.append(f"   {'سال':>6}{'a':>11}{'b':>11}{'c':>13}{'b<0?':>7}{'c>0?':>7}")
    cubic = {}
    for y in years:
        bars, sp, sd = _load(files[y])
        ys, xs = [], []
        for i in range(LOOK, len(bars) - 5):
            ys.append((bars[i + 5]["c"] - bars[i]["c"]) / sd)
            xs.append((bars[i]["c"] - bars[i - LOOK]["c"]) / sd)
        co = _ols(ys, [[1.0, x, x ** 3] for x in xs])
        if co is None:
            continue
        cubic[y] = {"a": co[0], "b": co[1], "c": co[2]}
        L.append(f"   {y:>6}{co[0]:>+11.5f}{co[1]:>+11.5f}{co[2]:>+13.7f}"
                 f"{'بله' if co[1] < 0 else 'نه':>7}{'بله' if co[2] > 0 else 'نه':>7}")
    report["cubic"] = cubic

    # ---------- ۲) کف موج بزرگ ----------
    L.append("")
    L.append("۲) موج بزرگ (|φ| ≥ ۸σ) در برابر کنترل تصادفی و کنترل برعکس — واحد = روز")
    L.append(f"   {'سال':>6}{'نگهداری':>9}{'n':>7}{'روز':>6}"
             f"{'موج$':>9}{'t':>7}{'تصادفی$':>10}{'t':>7}{'برعکس$':>9}{'t':>7}")
    grid = {}
    for y in years:
        bars, sp, sd = _load(files[y])
        for hold in HOLDS:
            ev = events(bars, sp, sd, hold)
            n, nd, mw, tw, _ = day_stats([(d, w) for d, w, _ in ev])
            _, _, mr, tr, _ = day_stats([(d, w) for d, w in drift_events(bars, sp, hold)])
            _, _, mf, tf, _ = day_stats([(d, f) for d, _, f in ev])
            if nd < 10:
                continue
            grid[f"{y}_{hold}"] = {"n": n, "days": nd, "wave": round(mw, 4),
                                    "t_wave": round(tw, 2), "rand": round(mr, 4),
                                    "t_rand": round(tr, 2), "flip": round(mf, 4),
                                    "t_flip": round(tf, 2)}
            L.append(f"   {y:>6}{hold:>9}{n:>7}{nd:>6}{mw:>+9.4f}{tw:>+7.2f}"
                     f"{mr:>+10.4f}{tr:>+7.2f}{mf:>+9.4f}{tf:>+7.2f}")
    report["grid"] = grid

    # ---------- ۳) کنترل رانش — قاتل ----------
    L.append("")
    L.append("۳) کنترل رانش: خرید در موج بزرگ  در برابر  خرید در لحظهٔ تصادفی")
    L.append("   اگر این دو یکی باشند، سودِ «خرید» از رانش طلاست، نه از موج.")
    L.append(f"   {'سال':>6}{'خرید در موج':>14}{'همان روز، هر دقیقه':>19}"
             f"{'تفاوت جفتی':>12}{'روز':>7}")
    drift = {}
    for y in years:
        bars, sp, sd = _load(files[y])
        # کنترل جفتی: فقط روزهایی که موج صعودی بزرگ دارند، و فقط آن روز.
        wave_buy: dict = {}
        i = LOOK
        while i + 60 < len(bars):
            phi = (bars[i]["c"] - bars[i - LOOK]["c"]) / sd
            if phi >= BIG:
                d = dt.datetime.utcfromtimestamp(bars[i]["ts"]).date()
                wave_buy.setdefault(d, []).append(
                    (bars[i + 60]["c"] - bars[i]["c"]) - sp[i])
                i += 60
            else:
                i += 1
        # همهٔ دقیقه‌های همان روز، با همان نگهداری
        every: dict = {}
        i = LOOK
        while i + 60 < len(bars):
            d = dt.datetime.utcfromtimestamp(bars[i]["ts"]).date()
            every.setdefault(d, []).append((bars[i + 60]["c"] - bars[i]["c"]) - sp[i])
            i += 1
        diffs = []
        for d, w in wave_buy.items():
            if len(w) >= 2 and len(every.get(d, ())) >= 20:
                diffs.append(statistics.mean(w) - statistics.mean(every[d]))
        if not diffs:
            continue
        m_buy = statistics.mean([statistics.mean(v) for v in wave_buy.values() if len(v) >= 2])
        m_drift = m_buy - statistics.mean(diffs)
        m_diff = statistics.mean(diffs)
        drift[y] = {"wave_buy": round(m_buy, 4), "same_days_buy": round(m_drift, 4),
                     "paired_diff": round(m_diff, 4), "days": len(diffs)}
        L.append(f"   {y:>6}{m_buy:>+14.4f}{m_drift:>+14.4f}{m_diff:>+10.4f}{len(diffs):>7}")
    report["drift"] = drift

    # ---------- ۴) حکم ----------
    L.append("")
    L.append("۴) حکم")
    pos_cells = [k for k, v in grid.items() if v["wave"] > 0]
    strong = [k for k, v in grid.items() if v["t_wave"] > 2.0]
    better_than_rand = [k for k, v in grid.items() if v["wave"] > v["rand"]]
    L.append(f"   خانه‌های مثبت: {len(pos_cells)} از {len(grid)}")
    L.append(f"   خانه‌هایی با t(روز) > ۲: {len(strong)} از {len(grid)}")
    L.append(f"   خانه‌هایی که بهتر از ورود تصادفی بودند: {len(better_than_rand)} از {len(grid)}")
    gaps = [v["paired_diff"] for v in drift.values()]
    L.append(f"   فاصلهٔ «موج» از «رانش»: میانه {statistics.median(gaps):.4f} دلار "
             f"روی اسپردی که ۰.۱۶ تا ۰.۲۶ است")
    report["verdict"] = {"positive_cells": len(pos_cells), "cells": len(grid),
                          "t_above_2": len(strong),
                          "beat_random": len(better_than_rand),
                          "median_wave_minus_drift": round(statistics.median(gaps), 4)}

    print("\n".join(L))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
