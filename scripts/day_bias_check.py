#!/usr/bin/env python3
"""آیا آن ✅ طلا از موج می‌آید، یا فقط از جهت آن روز؟

«تا آخر روز نگه‌دار» یعنی عملاً یک پوزیشن یک‌روزه. روی روزی که طلا
+۱۴ می‌رود، هر ورود لانگ سود می‌دهد — موج یا تصادفی، فرقی نمی‌کند.

این اسکریپت همان خروج را با ورود تصادفی مقایسه می‌کند. اگر یکی باشند،
«تشخیص موج» هیچ چیزی به سود اضافه نمی‌کند و آن سود از جهت روز است.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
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


def load_bars(path):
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


def random_entries(bars, n, seed, side_mode="random"):
    rnd = random.Random(seed)
    out = []
    for _ in range(n):
        if len(bars) < 12:
            break
        i = rnd.randrange(5, len(bars) - 5)
        if side_mode == "random":
            side = 1 if rnd.random() < 0.5 else -1
        else:
            side = 1
        out.append((i, side, 0.0, 1.0))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", default="data/m1/XAUUSD_i_m1.jsonl")
    ap.add_argument("--spread", type=float, default=0.42)
    ap.add_argument("--trigger", type=float, default=1.5)
    ap.add_argument("--stop", type=float, default=4.0)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args(argv)

    bh = _load("burst_hold", "burst_hold.py")
    path = Path(a.m1).expanduser()
    if not path.exists():
        print(f"ERROR: {path} نیست", file=sys.stderr)
        return 2
    days = by_day(load_bars(path))
    if len(days) < 2:
        print("ERROR: کمتر از ۲ روز", file=sys.stderr)
        return 2

    L = []
    L.append("=" * 92)
    L.append("day_bias_check — سود از موج است یا از جهت روز؟")
    L.append("=" * 92)
    L.append("")
    L.append(f"  خروج: نگه‌داری تا آخر روز، حد ضرر {a.stop:g}")
    L.append(f"  اسپرد: {a.spread:g}")
    L.append("")

    L.append(f"  {'روز':<12}{'حرکت روز':>11}{'موج n':>8}{'موج میانگین':>14}"
             f"{'تصادفی میانگین':>17}{'تفاوت':>12}")
    L.append("  " + "-" * 74)

    tot_wave, tot_rand = [], []
    per_day_diff = []
    for name, db in days:
        evs = bh.burst_events(db, a.trigger)
        w = bh.measure_session(db, evs, a.stop)
        r = bh.measure_session(db, random_entries(db, max(20, len(evs)),
                                                  a.seed), a.stop)
        if len(w) < 5 or len(r) < 5:
            continue
        daymove = db[-1][4] - db[0][4]
        tot_wave += w
        tot_rand += r
        # the difference has to be taken WITHIN the day: both columns share the
        # same drift, so only their difference isolates the wave detection.
        per_day_diff.append(statistics.mean(w) - statistics.mean(r))
        L.append(f"  {name:<12}{daymove:>+11.2f}{len(w):>8}"
                 f"{statistics.mean(w):>+14.3f}{statistics.mean(r):>+17.3f}"
                 f"{per_day_diff[-1]:>+12.3f}")

    if not tot_wave:
        L.append("  نمونهٔ کافی نبود")
        print("\n".join(L))
        return 0

    L.append("")
    L.append("=" * 92)
    L.append("  حکم")
    L.append("=" * 92)
    L.append("")
    mw = statistics.mean(tot_wave) - a.spread
    mr = statistics.mean(tot_rand) - a.spread
    L.append(f"  موج واقعی    : {len(tot_wave):>6} معامله  خالص "
             f"{mw:+.3f} = {mw / a.spread:+.2f} اسپرد")
    L.append(f"  ورود تصادفی  : {len(tot_rand):>6} معامله  خالص "
             f"{mr:+.3f} = {mr / a.spread:+.2f} اسپرد")
    L.append("")
    # The verdict uses the within-day difference, not the pooled means.
    diff = statistics.mean(per_day_diff) if per_day_diff else 0.0
    sd = statistics.pstdev(per_day_diff) if len(per_day_diff) > 1 else 0.0
    se = sd / (len(per_day_diff) ** 0.5) if per_day_diff else 0.0
    t = diff / se if se else 0.0
    L.append(f"  تفاوت درون‌روزی (میانگین {len(per_day_diff)} روز): "
             f"{diff:+.3f} = {diff / a.spread:+.2f} اسپرد   "
             f"(t = {t:+.1f})")
    L.append(f"  (همین تفاوت اگر روی ستون‌های جمع‌شده حساب شود: "
             f"{(mw - mr) / a.spread:+.2f} اسپرد — گمراه‌کننده است)")
    L.append("")
    if abs(t) < 2.0 or abs(diff) < 0.15 * a.spread:
        L.append("  ❌ تفاوت ناچیز. «تشخیص موج» چیزی به سود اضافه نمی‌کند.")
        L.append("     هر سودی که دیده شد از جهت خودِ روز بوده، نه از موج.")
        L.append("     یعنی استراتژی واقعی این است: «صبح یک طرف بخر، شب بفروش»")
        L.append("     — که ربطی به موج ندارد و به تشخیص جهت روز نیاز دارد.")
    elif diff > 0:
        L.append(f"  ✅ موج {diff / a.spread:.2f} اسپرد بهتر از تصادفی است.")
        L.append("     یعنی تشخیص موج واقعاً چیزی اضافه می‌کند.")
    else:
        L.append("  ⚠️ موج از تصادفی بدتر است.")
    L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
