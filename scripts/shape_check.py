#!/usr/bin/env python3
"""گیت پنجم — آیا آن سود از جهت است، یا از حد ضرر؟

سؤال
----
هر معامله را برگردان (لانگ↔شورت) و دوباره بسنج:

    اگر سود از «جهت را درست حدس زدن» می‌آید، برگرداندن باید منفی‌اش کند.
    اگر هر دو طرف سود بدهند، آن سود در بازار نیست.

و یک هویت ریاضی که رایگان به دست می‌آید: با خروجِ **متقارن**
(بدون حد ضرر، در همان کندل آخر)، هر معامله و قرینه‌اش دقیقاً صفر جمع می‌شوند.
پس هر فاصله‌ای از صفر، **ساختهٔ خودِ حد ضرر** است.

چرا حد ضرر می‌سازد
-------------------
روزی که ۵۴ امتیاز بالا می‌رود:
  · لانگِ اشتباه تا آخر روز می‌ماند    → ضرر بزرگ
  · شورتِ اشتباه در ۴ امتیاز قطع می‌شود → ضرر کوچک
نامتقارن است، ولی به نفع جهت روز، نه به نفع تو. پس هر دو طرف
می‌توانند هم‌زمان سود بدهند، بدون هیچ اطلاعاتی.

سه دام در خودِ همین گزارش (اصلاح‌شده)
------------------------------------
۱. ستون «اثر ساختگی» قبلاً اختلافِ اصلی−برگشته را چاپ می‌کرد که
   اسمش لبه است، نه اثر ساختگی. اثر ساختگی **جمع** است.
۲. اگر حد ضرر در یک نماد **هرگز** فعال نشود (نوسان روز از آن کمتر
   باشد)، جمع دقیقاً صفر است. آن «✅ متقارن است» نیست — یعنی
   حد ضرر اصلاً در معامله نبوده.
۳. جمع دو عدد ۱۰⁻³ روی نمادی با اسپرد ۰.۰۴۳، یک اسپرد نیست.

  python3 shape_check.py --m1 data/m1/XAUUSD_i_m1.jsonl --spread 0.42
  python3 shape_check.py --m1-dir data/m1
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import statistics
import sys
import time
from pathlib import Path


def _load(name, filename):
    p = Path(__file__).resolve().parent / filename
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_bars(path: Path):
    out = []
    with open(path) as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except Exception:
                continue
            out.append((float(d["ts"]), float(d["open"]), float(d["high"]),
                        float(d["low"]), float(d["close"])))
    return out


def by_day(bars, min_bars=120):
    g = {}
    for b in bars:
        g.setdefault(time.strftime("%Y%m%d", time.gmtime(b[0])), []).append(b)
    return [(k, v) for k, v in sorted(g.items()) if len(v) >= min_bars]


def flip(evs):
    """Same entries, same times, opposite side."""
    return [(i, -side, mv, typ) for i, side, mv, typ in evs]


def paired(bh, days, evs_of, stop):
    """Every trade and its mirror image, matched one to one."""
    orig, flipd = [], []
    for _, db in days:
        evs = evs_of(db)
        orig += bh.measure_session(db, evs, stop)
        flipd += bh.measure_session(db, flip(evs), stop)
    return orig, flipd


def stop_ever_hit(days, evs_of, stop):
    """Did the stop actually fire anywhere? If not, the test proves nothing."""
    if stop >= 10 ** 8:
        return None
    hits = 0
    total = 0
    for _, db in days:
        for i, side, mv, typ in evs_of(db):
            total += 1
            entry = db[i][4]
            for t in range(i + 1, len(db)):
                if side * (db[t][4] - entry) <= -stop:
                    hits += 1
                    break
    return hits, total


def summarise(orig, flipd, spread):
    """All quantities in spreads, so a threshold means the same thing everywhere."""
    if not orig or len(orig) != len(flipd):
        return None
    sums = [a + b for a, b in zip(orig, flipd)]
    m_o = statistics.mean(orig) / spread
    m_f = statistics.mean(flipd) / spread
    m_s = statistics.mean(sums) / spread                     # manufactured
    sd = statistics.stdev(sums) if len(sums) > 1 else 0.0
    se = sd / math.sqrt(len(sums)) if sd else 0.0
    return {"orig": m_o, "flip": m_f, "sum": m_s,
            "ci": (1.96 * se / spread) if se else 0.0,
            "n": len(orig)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", default="")
    ap.add_argument("--m1-dir", default="")
    ap.add_argument("--spread", type=float, default=0.0)
    ap.add_argument("--trigger", type=float, nargs="+", default=[1.5, 2.5])
    ap.add_argument("--stop", type=float, nargs="+", default=[0, 4.0, 8.0])
    ap.add_argument("--symbol", default="")
    a = ap.parse_args(argv)

    bh = _load("burst_hold", "burst_hold.py")

    targets = []
    if a.m1_dir:
        for f in sorted(Path(a.m1_dir).expanduser().glob("*_m1.jsonl")):
            sym = f.name.replace("_m1.jsonl", "")
            if a.symbol and not sym.startswith(a.symbol):
                continue
            spf = f.parent / f"{sym}_spread.txt"
            sp = float(spf.read_text().strip()) if spf.exists() else a.spread
            targets.append((sym, f, sp or 0.42))
    elif a.m1:
        p = Path(a.m1).expanduser()
        targets.append((p.stem.replace("_m1", ""), p, a.spread or 0.42))
    if not targets:
        print("ERROR: نه --m1 نه --m1-dir", file=sys.stderr)
        return 2

    L = []
    L.append("=" * 104)
    L.append("  گیت پنجم — سود از جهت است، یا از شکلِ حد ضرر؟")
    L.append("=" * 104)
    L.append("")
    L.append("  همهٔ ستون‌ها برحسب اسپرد. «جمع» = موج + برگشته.")
    L.append("  با حد ضرر بی‌حد این همیشه ۰ است (هویت ریاضی)،")
    L.append("  پس هر فاصله‌ای از ۰ ساختهٔ حد ضرر است، نه لبهٔ بازار.")
    L.append("")

    flagged = []
    for sym, path, spread in targets:
        days = by_day(load_bars(path))
        if len(days) < 2:
            continue
        L.append("─" * 104)
        L.append(f"  {sym}   ({len(days)} روز، اسپرد {spread:g})")
        L.append("─" * 104)
        L.append(f"  {'تریگر':>6}{'حد ضرر':>8}{'n':>7}{'موج':>9}{'برگشته':>10}"
                 f"{'جمع':>9}{'±':>7}{'ضربه‌های حد ضرر':>15}")
        L.append("  " + "-" * 96)
        shown = False
        for k in a.trigger:
            evs_of = lambda db, _k=k: bh.burst_events(db, _k)   # noqa: E731
            for st in a.stop:
                stop = st if st > 0 else 10 ** 9
                v = summarise(*paired(bh, days, evs_of, stop), spread)
                if not v or v["n"] < 10:
                    continue
                hit = stop_ever_hit(days, evs_of, stop)
                if hit is None:
                    hits = "—"
                else:
                    h, t = hit
                    hits = "هرگز" if h == 0 else f"{h:,} از {t:,}"
                lab = "بی‌حد" if st <= 0 else f"{st:g}"
                L.append(f"  {k:>6.1f}{lab:>8}{v['n']:>7}{v['orig']:>+9.2f}"
                         f"{v['flip']:>+10.2f}{v['sum']:>+9.2f}"
                         f"{v['ci']:>7.2f}{hits:>15}")
                shown = True
                # only a row where the stop actually fires can say anything
                if hit and hit[0] > 0 and v["ci"] > 0:
                    lo = abs(v["sum"]) - v["ci"]
                    if lo > 1.0:
                        flagged.append((sym, k, st, v))
        if not shown:
            L.append("  نمونهٔ کافی نبود")
        L.append("")

    L.append("=" * 104)
    L.append("  حکم")
    L.append("=" * 104)
    L.append("")
    if not flagged:
        L.append("  ✅ هیچ نمادی اثر ساختگیِ بزرگ‌تر از ۱ اسپرد (با احتساب فاصلهٔ اطمینان) نشان نداد.")
        L.append("     یعنی در این داده، حد ضرر سودی از خودش نساخته.")
    else:
        L.append(f"  ❌ {len(flagged)} ترکیب، سودِ ساختهٔ خودِ حد ضرر داشتند")
        L.append("     (بزرگ‌تر از ۱ اسپرد، بعد از کسر فاصلهٔ اطمینان):")
        L.append("")
        for sym, k, st, v in sorted(flagged, key=lambda x: -abs(x[3]["sum"])):
            lab = "بی‌حد" if st <= 0 else f"{st:g}"
            L.append(f"     {sym:<22} تریگر {k:g}، حد {lab:<5} "
                     f"جمع {v['sum']:+.2f} ± {v['ci']:.2f} اسپرد")
        L.append("")
        L.append("  این سود را در بازار نمی‌شود پیدا کرد؛ از بستهٔ نامتقارن می‌آید.")
    L.append("")
    L.append("  ⚠️ ستون «ضربه‌های حد ضرر» را نگاه کن. اگر «هرگز» باشد، حد ضرر")
    L.append("     در آن ترکیب اصلاً وارد معامله نشده — پس صفر بودنِ جمع یعنی")
    L.append("     «آزمون انجام نشد»، نه «قاعده سالم است».")
    L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
