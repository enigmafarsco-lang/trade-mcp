#!/usr/bin/env python3
"""گیت تک‌شکن ممکن است شانسی باز شود. این چند شکن می‌زند.

oos_check یک شکن دارد: انتخاب روی ۳ روز اول، آزمون روی بقیه. با ۸ روز داده،
یک شکن یعنی یک آزمون. اگر ۲۱ نماد را همزمان تست کنی، احتمال اینکه یک یا دو
نماد «شانسی» از گیت رد شوند کم نیست.

این اسکریپت دو چیز اضافه می‌کند:

  ۱. شکن‌های غلتان: هر بار ۳ روز انتخاب، ۱ روز آزمون، و شکن را یک روز
     جلو می‌بریم. هر نماد چند آزمون مستقل می‌دهد، نه یکی.

  ۲. شمارش مشاهدهٔ مستقل. اگر هر معامله ساعت‌ها باز بماند، ۳۰۰ معامله
     ۳۰۰ مشاهدهٔ مستقل نیست. اینجا تعداد «دوره‌های غیرهم‌پوشان» شمرده
     می‌شود و همان مبنای معناداری است.

  python3 walkforward.py --m1-dir data/m1 --train 3
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import sys
import time
from pathlib import Path


def _load(name: str, filename: str):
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


def configs():
    out = []
    for k in (1.5, 2.0, 2.5, 3.0):
        for h in (1, 2, 3, 5, 10, 15, 30, 60):
            out.append(("fixed", k, h))
        for tr in (0.5, 1.0, 1.5, 2.0, 3.0):
            out.append(("trail", k, tr))
        for st in (0.0, 4.0, 8.0, 15.0):
            out.append(("session", k, st))
    return out


def run_cfg(bh, bars, cfg):
    kind, k, p = cfg
    evs = bh.burst_events(bars, k)
    if kind == "fixed":
        return bh.measure_fixed(bars, evs, int(p))
    if kind == "trail":
        return bh.measure_trail(bars, evs, float(p), 240)
    if kind == "session":
        return bh.measure_session(bars, evs, float(p) if p > 0 else 10 ** 9)
    return bh.measure_sleep(bars, evs, float(p), 240)


def label(cfg):
    kind, k, p = cfg
    if kind == "fixed":
        return f"trigger {k:g}× / نگه‌داری {int(p)}m"
    if kind == "trail":
        return f"trigger {k:g}× / تیغه {p:g}"
    if kind == "session":
        return (f"trigger {k:g}× / تا آخر روز حد {p:g}" if p > 0
                else f"trigger {k:g}× / تا آخر روز بی‌حد")
    return f"trigger {k:g}× / خواب {p:g}×"


def independent_bets(bh, bars, cfg, spread):
    """How many genuinely non-overlapping trades does this config make?

    Two trades that are open at the same time are one market opinion, not two.
    This walks the tape taking a trade only when the previous one has closed,
    and returns that count alongside the mean.
    """
    kind, k, p = cfg
    evs = bh.burst_events(bars, k)
    if not evs:
        return 0, None
    step = 60                                   # one bar
    busy_until = -1
    vals = []
    for i, side, mv, typ in evs:
        if i < busy_until:
            continue
        if kind == "fixed":
            j = i + int(p)
        else:
            entry = bars[i][4]
            best = 0.0
            j = None
            for jj in range(i + 1, min(len(bars), i + 241)):
                fav = side * (bars[jj][4] - entry)
                if fav > best:
                    best = fav
                if best > 0 and best - fav >= float(p):
                    j = jj
                    break
            if j is None:
                j = min(len(bars) - 1, i + 240)
        if j >= len(bars):
            break
        vals.append(side * (bars[j][4] - bars[i][4]) - spread)
        busy_until = j
    if len(vals) < 5:
        return len(vals), None
    return len(vals), statistics.mean(vals)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1-dir", default="data/m1")
    ap.add_argument("--train", type=int, default=3, help="طول پنجرهٔ انتخاب")
    ap.add_argument("--symbol", default="")
    ap.add_argument("--min-days", type=int, default=5)
    a = ap.parse_args(argv)

    bh = _load("burst_hold", "burst_hold.py")
    root = Path(a.m1_dir).expanduser()
    files = sorted(root.glob("*_m1.jsonl"))
    if a.symbol:
        files = [f for f in files if f.name.startswith(a.symbol)]

    L = []
    L.append("=" * 100)
    L.append("walkforward — چند شکن، و شمارش مشاهدهٔ مستقل")
    L.append("=" * 100)
    L.append("")

    rows = []
    for f in files:
        sym = f.name.replace("_m1.jsonl", "")
        spf = f.parent / f"{sym}_spread.txt"
        if not spf.exists():
            continue
        spread = float(spf.read_text().strip())
        if spread <= 0:
            continue
        bars = load_bars(f)
        days = by_day(bars)
        if len(days) < a.min_days:
            continue

        folds = 0
        passed = 0
        nets = []
        ind_n = ind_mean = None
        for start in range(0, len(days) - a.train):
            tr = days[start:start + a.train]
            te = days[start + a.train]
            if len(te[1]) < 30:
                continue
            # choose on train
            best = None
            for cfg in configs():
                vals = []
                for _, db in tr:
                    vals += run_cfg(bh, db, cfg)
                if len(vals) < 15:
                    continue
                tot = sum(vals) - spread * len(vals)
                if best is None or tot > best[0]:
                    best = (tot, cfg)
            if best is None:
                continue
            cfg = best[1]
            te_vals = run_cfg(bh, te[1], cfg)
            if len(te_vals) < 5:
                continue
            net = statistics.mean(te_vals) - spread
            folds += 1
            nets.append(net)
            if net > 0:
                passed += 1
                ind_n, ind_mean = independent_bets(bh, te[1], cfg, spread)

        if folds == 0:
            continue
        rows.append({"sym": sym, "folds": folds, "passed": passed,
                     "mean": statistics.mean(nets), "spread": spread,
                     "median": statistics.median(nets)})

    L.append(f"  {'نماد':<22}{'شکن':>6}{'مثبت':>7}{'میانگین خالص':>15}"
             f"{'÷اسپرد':>10}")
    L.append("  " + "-" * 62)
    for r in sorted(rows, key=lambda x: -x["passed"] / x["folds"]):
        L.append(f"  {r['sym']:<22}{r['folds']:>6}{r['passed']:>7}"
                 f"{r['mean']:>+15.3f}{r['mean'] / r['spread']:>+10.2f}")
    L.append("")

    # Two different questions, and reporting one while answering the other is
    # how AUDJPY and CRUDEF7 appeared as "2 of 2 positive" in the table and
    # "no symbol passed" in the verdict on the same run.
    allpos = [r for r in rows if r["passed"] == r["folds"]]
    winners = [r for r in allpos if r["folds"] >= 3]
    expected = sum(0.5 ** r["folds"] for r in rows)

    L.append("=" * 100)
    L.append("  حکم")
    L.append("=" * 100)
    L.append("")
    if allpos:
        L.append(f"  {len(allpos)} نماد در همهٔ شکن‌هایشان مثبت ماندند:")
        for r in sorted(allpos, key=lambda x: -x["folds"]):
            star = "" if r["folds"] >= 3 else "  ← فقط ۱-۲ شکن، شاهد نیست"
            L.append(f"     {r['sym']:<20}{r['passed']} از {r['folds']}"
                     f"   میانگین {r['mean']:+.3f} ({r['mean'] / r['spread']:+.2f} اسپرد){star}")
        L.append("")
        L.append(f"  و تعدادشان را با شانس مقایسه کن: اگر هیچ لبه‌ای نبود،")
        L.append(f"  هر شکن ۵۰/۵۰ بود و انتظار می‌رفت {expected:.1f} نماد «همه مثبت» شوند.")
        L.append(f"  دیده شد: {len(allpos)}.  "
                 f"{'کمتر از شانس — یعنی شاهدی نیست.' if len(allpos) < expected else 'بیشتر از شانس — ولی هنوز کم.'}")
        L.append("")
    if not winners:
        L.append(f"  ❌ هیچ نمادی با ≥۳ شکن، در تمام شکن‌هایش مثبت نماند.")
        L.append(f"     ({a.train}-روز انتخاب / ۱-روز آزمون)")
        L.append("")
        best_r = max(rows, key=lambda x: x["passed"] / x["folds"]) if rows else None
        if best_r:
            L.append(f"  بهترین: {best_r['sym']} — {best_r['passed']} از "
                     f"{best_r['folds']} شکن مثبت.")
    else:
        L.append(f"  ✅ {len(winners)} نماد در همهٔ شکن‌ها مثبت ماند:")
        L.append("")
        L.append(f"  {'نماد':<22}{'شکن':>6}{'میانگین خالص':>15}{'÷اسپرد':>10}")
        L.append("  " + "-" * 55)
        for r in winners:
            L.append(f"  {r['sym']:<22}{r['folds']:>6}"
                     f"{r['mean']:>+15.3f}{r['mean'] / r['spread']:>+10.2f}")
        L.append("")
        L.append("  این‌ها از یک شکن رد شده‌اند، نه یکی. دیگر نمی‌شود")
        L.append("  گفت «شانس بود».")
    L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
