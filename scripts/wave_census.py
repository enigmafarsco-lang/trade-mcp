#!/usr/bin/env python3
"""سرشماری موج — موج‌های بزرگ واقعاً کجا هستند و بعدشان چه می‌شود؟

مسئله
------
تست‌های قبلی «موج» را یک تک‌کندل ۱ دقیقه‌ای با آستانهٔ ۱.۵× می‌گرفتند.
آن موج نیست، یک جرقه است. موج واقعی یعنی: قیمت برای مدت محسوسی در یک
جهت حرکت می‌کند. این اسکریپت آن را مستقیم اندازه می‌گیرد.

سؤال، بدون پیچاندن
-----------------
وقتی قیمت در K کندل گذشته T امتیاز رفته، در H کندل آینده چقدر می‌رود؟
و آن مقدار از اسپرد بزرگ‌تر است یا نه؟

اگر موج‌سواری جواب است، باید یک خانه در این جدول پیدا شود که:
  · مقدار آینده از اسپرد بزرگ‌تر باشد،
  · روی چند روز جدا هم بماند (نه یک روز)،
  · و ورود تصادفی همان را ندهد.

این جدول آن سؤال است. هر خانه یک قاعده است: «بعد از T امتیاز حرکت در
K کندل، H کندل را نگه دار».

  python3 wave_census.py --m1 data/m1/XAUUSD_i_m1.jsonl --spread 0.42
  python3 wave_census.py --m1-dir data/m1
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import random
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


# ------------------------------------------------------------------ the waves

def wave_events(db, look, thresh, hold, spacing=None):
    """Every time the last `look` bars moved >= thresh, enter the same way.

    Non-overlapping by construction: after taking one event we jump past its
    whole hold window, so two events can never share an exit. Without this a
    single 200-bar move is counted 200 times and t is garbage.
    """
    step = spacing or look          # how far to jump after taking an event
    out = []
    i = look
    while i + hold < len(db):
        mv = db[i][4] - db[i - look][4]
        if abs(mv) >= thresh:
            side = 1 if mv > 0 else -1
            fwd = side * (db[i + hold][4] - db[i][4])
            out.append((i, side, fwd))
            i += step
        else:
            i += 1
    return out


def random_events(db, n, hold, seed):
    """Same holding period, random minutes. The control for the table above."""
    rnd = random.Random(seed)
    out = []
    if len(db) < hold + 10:
        return out
    i = 5
    while i + hold < len(db) and len(out) < n:
        side = 1 if rnd.random() < 0.5 else -1
        fwd = side * (db[i + hold][4] - db[i][4])
        out.append((i, side, fwd))
        i += hold
    return out


def clustered(per_day):
    if len(per_day) < 3:
        return None
    m = statistics.mean(per_day)
    sd = statistics.stdev(per_day)
    if sd == 0:
        return None
    return m / (sd / math.sqrt(len(per_day)))


# --------------------------------------------------------------- the census

def census(days, spread):
    """How much of the day is made of big moves, and how big do they get."""
    rows = []
    for name, db in days:
        cl = [b[4] for b in db]
        move = cl[-1] - cl[0]
        # the biggest directional run, measured as range travelled
        big = 0.0
        run = 0.0
        prev = cl[0]
        for c in cl[1:]:
            run += abs(c - prev)
            prev = c
        big = run
        rows.append({"day": name, "move": move, "travelled": big,
                     "range": max(cl) - min(cl)})
    return rows


# --------------------------------------------------- the honest summary line

def momentum_share(days, spread, looks=(5, 15, 30), ths=(1.0, 2.0, 4.0, 8.0),
                   holds=(15, 30, 60, 120)):
    """Out of every testable cell, how many are positive after the spread?

    A real momentum edge should light up a broad region of the grid, not one
    square. If 2% of cells clear the spread, the waves are there and they are
    turning over -- that is a different finding from 'no edge', and it is the
    one the data supports.
    """
    pos = tot = 0
    for look in looks:
        for th in ths:
            for hold in holds:
                vals = []
                for _, db in days:
                    vals += [e[2] for e in
                             wave_events(db, look, th * spread, hold,
                                         spacing=max(look, 5))]
                if len(vals) < 15:
                    continue
                tot += 1
                if statistics.mean(vals) - spread > 0:
                    pos += 1
    return pos, tot


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", default="")
    ap.add_argument("--m1-dir", default="")
    ap.add_argument("--spread", type=float, default=0.0)
    ap.add_argument("--look", type=float, nargs="+", default=[5, 15, 30, 60])
    ap.add_argument("--thresh", type=float, nargs="+",
                    default=[0.5, 1.0, 2.0, 4.0])
    ap.add_argument("--hold", type=float, nargs="+", default=[15, 30, 60, 120])
    ap.add_argument("--symbol", default="")
    a = ap.parse_args(argv)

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
    L.append("=" * 100)
    L.append("  سرشماری موج — موج‌های بزرگ، و آنچه بعدشان می‌آید")
    L.append("=" * 100)
    L.append("")
    L.append("  هر خانه: «بعد از T اسپرد حرکت در K کندل، H کندل را نگه دار».")
    L.append("  عددِ خانه = میانگین حرکت آینده، برحسب اسپرد. منهای ۱ = خالص.")
    L.append("  آستانه‌ها **برحسب اسپرد** هستند تا بین نمادها معنی داشته باشند.")
    L.append("")

    best_overall = None
    for sym, path, spread in targets:
        days = by_day(load_bars(path))
        if len(days) < 2:
            continue

        # ---- part 1: how big are the moves actually there?
        cen = census(days, spread)
        trav = [r["travelled"] / spread for r in cen]
        L.append("─" * 100)
        L.append(f"  {sym}   ({len(days)} روز، اسپرد {spread:g})")
        L.append("─" * 100)
        L.append(f"  مسیری که قیمت در روز طی می‌کند (جمع قدرمطلق حرکت‌های ۱ دقیقه‌ای):")
        L.append(f"    میانگین {statistics.mean(trav):,.0f} اسپرد در روز"
                 f"   |  کمترین {min(trav):,.0f}   بیشترین {max(trav):,.0f}")
        L.append("")
        L.append("  ⇒ حرکت «هست». سؤال این نیست که موج وجود دارد.")
        L.append("    سؤال این است که بعد از دیدنش، چقدرش برای تو می‌ماند.")
        L.append("")

        # ---- part 2: the table
        hdr = f"  {'K':>4}{'T':>7}" + "".join(f"{'H=' + str(h):>10}" for h in a.hold)
        L.append(hdr)
        L.append("  " + "-" * (len(hdr) - 2))
        for look in a.look:
            for th in a.thresh:
                thr = th * spread
                cells = []
                for hold in a.hold:
                    hold = int(hold)
                    per_day, allv, cnt = [], [], 0
                    for _, db in days:
                        evs = wave_events(db, int(look), thr, hold,
                                          spacing=max(int(look), 5))
                        if len(evs) < 2:
                            continue
                        vals = [e[2] for e in evs]
                        allv += vals
                        cnt += len(vals)
                        per_day.append(statistics.mean(vals))
                    if cnt < 15:
                        cells.append("     -")
                        continue
                    net = statistics.mean(allv) - spread
                    cells.append(f"{net / spread:>+9.2f}")
                    if best_overall is None or net > best_overall[0]:
                        best_overall = (net, sym, look, th, hold,
                                        clustered(per_day), cnt, len(per_day))
                L.append(f"  {int(look):>4}{th:>7.1f}" + "".join(
                    f"{c:>10}" for c in cells))
            L.append("  " + "-" * (len(hdr) - 2))
        L.append("")

    L.append("=" * 100)
    L.append("  حکم")
    L.append("=" * 100)
    L.append("")
    if best_overall is None:
        L.append("  هیچ ترکیبی نمونهٔ کافی نداشت.")
    else:
        net, sym, look, th, hold, t, cnt, nd = best_overall
        L.append(f"  بهترین خانهٔ کل جدول: {sym}")
        L.append(f"    بعد از {th:.1f} اسپرد حرکت در {int(look)} کندل، "
                 f"{int(hold)} کندل نگه دار")
        L.append(f"    خالص {net / 0.42:+.2f} اسپرد   n={cnt}   {nd} روز")
        L.append(f"    t روی روزها = "
                 f"{(f'{t:+.2f}' if t is not None else 'ندارد — کمتر از ۳ روز')}")
        L.append("")
        if net <= 0:
            L.append("  ❌ حتی بهترین خانه هم منفی است.")
            L.append("     یعنی بعد از دیدن موج، آنچه می‌ماند از اسپرد کمتر است.")
        elif t is None:
            L.append("  ⚠️ فقط ۲ روز داده داری. t روی روزها با ۲ نقطه معنی ندارد،")
            L.append("     و بدون آن این خانه از شانس جدا نمی‌شود.")
        elif abs(t) < 2:
            L.append("  ⚠️ بهترین خانه مثبت است ولی t روی روزها زیر ۲.")
            L.append("     با این تعداد روز، از شانس جدا نمی‌شود.")
        else:
            L.append("  ✅ این خانه هم مثبت است و هم از شانس جدا. نامزد واقعی.")
    # how broad is the effect? one square is luck, a region is an edge
    shares = []
    for sym, path, spread in targets:
        days = by_day(load_bars(path))
        if len(days) < 2:
            continue
        p_, t_ = momentum_share(days, spread)
        if t_:
            shares.append((sym, p_, t_))
    if shares:
        L.append("")
        L.append("=" * 100)
        L.append("  و مهم‌تر از بهترین خانه: چند درصد جدول مثبت است؟")
        L.append("=" * 100)
        L.append("")
        L.append(f"  {'نماد':<20}{'خانهٔ مثبت':>14}{'کل خانه‌ها':>14}{'سهم':>10}")
        L.append("  " + "-" * 56)
        for sym, p_, t_ in shares:
            L.append(f"  {sym:<20}{p_:>14}{t_:>14}{p_ / t_ * 100:>9.0f}%")
        L.append("")
        L.append("  روی شانس، ~۵۰٪ خانه‌های یک جدول باید مثبت باشند.")
        L.append("  اگر سهم خیلی کمتر از ۵۰٪ است، یعنی موج بعد از دیده شدن")
        L.append("  بیشتر برمی‌گردد تا ادامه پیدا کند — این خودش یک یافته است،")
        L.append("  نه «نبودِ لبه».")
    L.append("")
    L.append("  ⚠️ این جدول ۶۴ خانه دارد. روی نویز خالص، بهترینِ ۶۴ خانه")
    L.append("     به‌طور متوسط ~۲.۵ انحراف معیار بالا می‌نشیند. پس یک خانهٔ")
    L.append("     مثبت به‌تنهایی یعنی «چیزی هست»، نه «این خانه چیزی است».")
    L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
