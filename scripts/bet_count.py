#!/usr/bin/env python3
"""چند «شرط» واقعی در آن اعداد هست؟

مشکل شمارش
-----------
گزارش‌های قبلی می‌گویند «n=1345 معامله، خالص +1.991، ✅». ولی نگاه کن به
خروج‌ها: وقتی قاعده «تا آخر روز نگه دار» است، *همهٔ* معامله‌های یک روز در
همان کندل آخر بسته می‌شوند. روی طلا ۷۷ پوزیشن هم‌زمان باز است و همه با یک
قیمت بیرون می‌آیند. اسم آن ۱۳۴۵ معامله نیست؛ اسم آن ۴ روز است.

چرا مهم است
-----------
خطای معیار با جذر تعداد *مشاهدهٔ مستقل* کوچک می‌شود. اگر ۵۰۰ ردیف یک روز را
۵۰۰ مشاهده حساب کنی، t مصنوعی ۲۲ برابر بزرگ‌تر می‌شود و هر چیزی «معنادار»
می‌شود. این اسکریپت:

  ۱. تعداد معامله‌های گزارش‌شده را می‌شمارد،
  ۲. تعداد شرط‌های واقعاً مستقل را می‌شمارد (معامله‌ای که با پوزیشن بازِ
     قبلی هم‌پوشانی دارد، همان شرط است، نه شرط جدید)،
  ۳. همان سود را با «روز» به‌عنوان واحد حساب می‌کند و t درست را می‌دهد،
  ۴. می‌گوید چند روز داده لازم است تا اصلاً بتوان چیزی را اثبات کرد.

  python3 bet_count.py --m1-dir data/m1
  python3 bet_count.py --m1-dir data/m1 --symbol XAUUSD_i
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
    bars = []
    with open(path) as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except Exception:
                continue
            bars.append((float(d["ts"]), float(d["open"]), float(d["high"]),
                         float(d["low"]), float(d["close"])))
    return bars


def day_key(ts):
    return time.strftime("%Y%m%d", time.gmtime(ts))


def split_days(bars, min_bars=120):
    by = {}
    for b in bars:
        by.setdefault(day_key(b[0]), []).append(b)
    return [(k, v) for k, v in sorted(by.items()) if len(v) >= min_bars]


# ------------------------------------------------------------------ counting

def independent_bets(bh, bars, cfg, spread):
    """Walk the tape; a trade only counts as a new bet if nothing was open.

    Two positions open at the same moment are one market opinion. With a
    hold-to-the-close exit that collapses a whole day into a single bet.
    """
    kind, k, p = cfg
    evs = bh.burst_events(bars, k)
    rows = []                                   # (entry_i, exit_j, side)
    for i, side, mv, typ in evs:
        if kind == "fixed":
            j = i + int(p)
            if j >= len(bars):
                continue
        elif kind == "trail":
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
        elif kind == "session":
            j = len(bars) - 1
        else:                                   # sleep
            entry = bars[i][4]
            j = None
            for jj in range(i + 2, min(len(bars), i + 241)):
                if abs(bars[jj][4] - bars[jj - 1][4]) < float(p) * typ:
                    j = jj
                    break
            if j is None:
                j = min(len(bars) - 1, i + 240)
        rows.append((i, j, side))

    rows.sort()
    taken = []
    busy_until = -1
    for i, j, side in rows:
        if i <= busy_until:
            continue
        taken.append((i, j, side))
        busy_until = j
    return len(rows), taken


def trade_value(bh, bars, i, j, side, kind, p):
    """Value of one kept bet, honouring the stop where the rule has one."""
    if kind == "session":
        entry = bars[i][4]
        stop = float(p) if p > 0 else 10 ** 9
        val = side * (bars[j][4] - entry)
        for t in range(i + 1, j + 1):
            if side * (bars[t][4] - entry) <= -stop:
                return -stop
        return val
    return side * (bars[j][4] - bars[i][4])


def clustered_t(per_day_net):
    """t computed with the DAY as the unit, not the trade."""
    if len(per_day_net) < 3:
        return None
    m = statistics.mean(per_day_net)
    sd = statistics.stdev(per_day_net)
    if sd == 0:
        return None
    return m / (sd / math.sqrt(len(per_day_net)))


def min_detectable(sd_daily, n_days, t_target=2.0):
    """Smallest per-day edge this many days could ever prove, in the data's units."""
    if n_days <= 0:
        return None
    return t_target * sd_daily / math.sqrt(n_days)


def days_needed(sd_daily, edge_daily, t_target=2.0):
    """How many days of data to see an edge of this size against this noise."""
    if edge_daily <= 0:
        return None
    return (t_target * sd_daily / edge_daily) ** 2


def fmt(x, w=8, d=3):
    return f"{x:>{w}.{d}f}" if x is not None else f"{'-':>{w}}"


# ---------------------------------------------------------------------- main

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1-dir", default="data/m1")
    ap.add_argument("--symbol", default="")
    ap.add_argument("--train", type=int, default=3)
    ap.add_argument("--min-days", type=int, default=5)
    a = ap.parse_args(argv)

    bh = _load("burst_hold", "burst_hold.py")
    oos = _load("oos_check", "oos_check.py")
    root = Path(a.m1_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: {root} نیست", file=sys.stderr)
        return 2

    files = sorted(root.glob("*_m1.jsonl"))
    if a.symbol:
        files = [f for f in files if f.name.startswith(a.symbol)]

    L = []
    L.append("=" * 100)
    L.append("  bet_count — چند شرط واقعی در آن اعداد هست؟")
    L.append("=" * 100)
    L.append("")
    L.append("  «n=1345 معامله» یعنی ۱۳۴۵ تصمیم مستقل؟ نه. اگر همه با یک قیمت")
    L.append("  و در یک لحظه بسته شوند، اسم آن یک شرط است که ۱۳۴۵ بار شمرده شده.")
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
        days = split_days(bars)
        if len(days) < a.min_days or len(days) <= a.train:
            continue

        train = set(range(a.train))
        test = set(range(a.train, len(days)))

        best = None
        for cfg in oos.configs():
            vals = []
            for i, (_, db) in enumerate(days):
                if i not in train:
                    continue
                vals += oos.run_config(bh, db, cfg)
            if len(vals) < 15:
                continue
            tot = sum(vals) - spread * len(vals)
            if best is None or tot > best[0]:
                best = (tot, cfg)
        if best is None:
            continue
        cfg = best[1]

        reported = 0
        kept = 0
        per_day = []
        for i, (dk, db) in enumerate(days):
            if i not in test:
                continue
            n_all, taken = independent_bets(bh, db, cfg, spread)
            reported += n_all
            kept += len(taken)
            if not taken:
                continue
            vals = [trade_value(bh, db, ii, jj, ss, cfg[0], cfg[2])
                    for ii, jj, ss in taken]
            per_day.append(statistics.mean(vals) - spread)
        if kept == 0 or len(per_day) < 3:
            continue

        rows.append({"sym": sym, "cfg": cfg, "spread": spread,
                     "reported": reported, "kept": kept, "days": len(per_day),
                     "per_day": per_day,
                     "mean": statistics.mean(per_day),
                     "t": clustered_t(per_day)})

    L.append(f"  {'نماد':<22}{'قاعده':<34}{'ردیف':>7}{'شرط':>6}"
             f"{'روز':>5}{'خالص/روز':>12}{'÷اسپرد':>9}{'t':>7}{'حداقل‌قابل‌تشخیص':>17}")
    L.append("  " + "-" * 100)
    for r in sorted(rows, key=lambda x: -(x["t"] or -99)):
        L.append(f"  {r['sym']:<22}{oos.label(r['cfg']):<34}{r['reported']:>7}"
                 f"{r['kept']:>6}{r['days']:>5}{r['mean']:>+12.3f}"
                 f"{r['mean'] / r['spread']:>+9.2f}{fmt(r['t'], 7, 2)}"
                 f"{fmt((min_detectable(statistics.stdev(r['per_day']), r['days']) or 0) / r['spread'], 17, 2)}")
    L.append("")

    if rows:
        tot_rep = sum(r["reported"] for r in rows)
        tot_kept = sum(r["kept"] for r in rows)
        L.append(f"  جمع: {tot_rep:,} ردیف گزارش‌شده، ولی {tot_kept:,} شرط مستقل.")
        L.append(f"  نسبت تورم: {tot_rep / max(1, tot_kept):.1f}×")
        L.append("")
        sig = [r for r in rows if r["t"] is not None and abs(r["t"]) >= 2.0]
        L.append("=" * 100)
        L.append("  حکم")
        L.append("=" * 100)
        L.append("")
        if not sig:
            L.append("  ❌ هیچ نمادی حتی روی «روز» t ≥ ۲ ندارد.")
            L.append("     یعنی هیچ‌کدام از آن ✅ها با شمارش درست هم نمی‌ماند.")
        else:
            L.append(f"  {len(sig)} نماد با t ≥ ۲ روی روزها:")
            for r in sig:
                L.append(f"     {r['sym']}  t={r['t']:+.2f}  "
                         f"{r['kept']} شرط روی {r['days']} روز")
            L.append("")
            L.append("  ⚠️ حتی این‌ها با ۳-۶ روز قابل اعتماد نیستند؛")
            L.append("     t≥۲ روی ۶ مشاهده یعنی شانس هم هست.")
        L.append("")

    # ------------------------------------------------ the literal day trade
    L.append("=" * 100)
    L.append("  «صبح بخر، شب بفروش» به معنای واقعی — بدون موج، بدون تریگر")
    L.append("=" * 100)
    L.append("")
    L.append("  هر روز: کندل اول باز، کندل آخر بسته. یک معامله در روز.")
    L.append("")
    L.append(f"  {'نماد':<22}{'روز':>5}{'میانگین/روز':>14}{'÷اسپرد':>9}"
             f"{'sd/روز':>10}{'t':>7}{'حداقل‌قابل‌تشخیص':>17}{'لازم':>8}")
    L.append("  " + "-" * 100)
    sds = []
    for f in files:
        sym = f.name.replace("_m1.jsonl", "")
        spf = f.parent / f"{sym}_spread.txt"
        if not spf.exists():
            continue
        spread = float(spf.read_text().strip())
        if spread <= 0:
            continue
        days = split_days(load_bars(f))
        if len(days) < 5:
            continue
        moves = [db[-1][4] - db[0][4] for _, db in days]
        m = statistics.mean(moves)
        sd = statistics.stdev(moves) if len(moves) > 1 else 0.0
        if sd == 0:
            continue
        t = m / (sd / math.sqrt(len(moves)))
        need = days_needed(sd, m - spread)
        sds.append((sd, spread))
        L.append(f"  {sym:<22}{len(moves):>5}{m:>+14.3f}{m / spread:>+9.2f}"
                 f"{sd / spread:>10.1f}{t:>+7.2f}"
                 f"{(min_detectable(sd, len(moves)) or 0) / spread:>+17.1f}"
                 f"{(f'{need:,.0f}' if need else 'بی‌فایده'):>8}")
    L.append("")

    if sds:
        _sd, _sp = sds[0]
        L.append("  ستون «لازم»: چند روز داده تا یک لبهٔ به این اندازه با t=۲ دیده شود.")
        L.append("  اگر لبه صفر یا منفی باشد، هیچ تعدادی از روزها آن را نمی‌سازد.")
        L.append("")
        L.append("  این همان دلیلی است که «یک سال داده» نجات نمی‌دهد، و همان دلیلی")
        L.append("  که «شش روز» هم نمی‌تواند چیزی را ثابت کند. واحد شمارش روز است،")
        L.append("  نه معامله — و شش روز، شش مشاهده است.")

    L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
