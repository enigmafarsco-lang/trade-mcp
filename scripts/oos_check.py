#!/usr/bin/env python3
"""گیت بیرون‌نمونه: ترکیب را روی روزهای اول انتخاب کن، روی روزهای بعد بسنج.

چرا این لازم است
-----------------
runner قبلی برای هر نماد ۳۶ ترکیب را تست می‌کرد و «بهترین» را گزارش می‌داد،
و همان بهترین را روی همان روزهایی که انتخاب شده بود نمره می‌داد. این
in-sample selection است. روی نویز خالص، «بهترین از ۳۶» به‌طور متوسط ۴ روز از
۵ روز مثبت نشان می‌دهد، بدون اینکه هیچ لبه‌ای وجود داشته باشد.

پس «۳ روز از ۵» شاهد نیست. تنها شاهد پاک این است:

    روی روزهای ۱..k انتخاب کن       (انتخاب)
    روی روزهای k+1..n بسنج          (آزمون، دست‌نخورده)

اگر ترکیبِ انتخاب‌شده روی روزهای آزمون هم مثبت بماند، آن یک سیگنال است.
اگر فقط روی روزهای انتخاب مثبت باشد، بخت بوده.

  python3 oos_check.py --m1-dir data/m1 --split 3
  python3 oos_check.py --m1-dir data/m1 --split 3 --symbol DJCJPC_i
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import statistics
import sys
import time
from pathlib import Path


def _load_burst_hold():
    for name in ("burst_hold.py",):
        p = Path(__file__).resolve().parent / name
        if p.exists():
            spec = importlib.util.spec_from_file_location("burst_hold", p)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["burst_hold"] = mod
            spec.loader.exec_module(mod)
            return mod
    raise SystemExit("burst_hold.py باید کنار همین فایل باشد")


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


def split_days(bars):
    """Keep only days that have a decent number of bars, in order."""
    by = {}
    for b in bars:
        by.setdefault(day_key(b[0]), []).append(b)
    days = [(k, v) for k, v in sorted(by.items()) if len(v) >= 120]
    return days


def configs():
    out = []
    for k in (1.5, 2.0, 2.5, 3.0):
        for h in (1, 2, 3, 5, 10, 15, 30, 60):
            out.append(("fixed", k, h))
        for tr in (0.5, 1.0, 1.5, 2.0, 3.0):
            out.append(("trail", k, tr))
        for sl in (0.3, 0.5):
            out.append(("sleep", k, sl))
        for st in (0.0, 4.0, 8.0, 15.0):
            out.append(("session", k, st))
    return out


def run_config(bh, day_bars, cfg):
    kind, k, param = cfg
    evs = bh.burst_events(day_bars, k)
    if kind == "fixed":
        return bh.measure_fixed(day_bars, evs, int(param))
    if kind == "trail":
        return bh.measure_trail(day_bars, evs, float(param), 240)
    if kind == "session":
        return bh.measure_session(day_bars, evs,
                                  float(param) if param > 0 else 10 ** 9)
    return bh.measure_sleep(day_bars, evs, float(param), 240)


def score(bh, days, cfg, spread, idx=None):
    vals = []
    for i, (_, db) in enumerate(days):
        if idx is not None and i not in idx:
            continue
        vals += run_config(bh, db, cfg)
    if len(vals) < 15:
        return None
    return {"n": len(vals), "gross": statistics.mean(vals),
            "net": statistics.mean(vals) - spread,
            "total": sum(vals) - spread * len(vals)}


def label(cfg):
    kind, k, param = cfg
    if kind == "fixed":
        return f"trigger {k:g}× / نگه‌داری {int(param)}m"
    if kind == "trail":
        return f"trigger {k:g}× / تیغه {param:g}"
    if kind == "session":
        return (f"trigger {k:g}× / تا آخر روز حد {param:g}" if param > 0
                else f"trigger {k:g}× / تا آخر روز بی‌حد")
    return f"trigger {k:g}× / خواب {param:g}×"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--m1-dir", default="data/m1")
    p.add_argument("--symbol", default="")
    p.add_argument("--split", type=int, default=3,
                   help="چند روز اول برای انتخاب، بقیه برای آزمون")
    p.add_argument("--min-days", type=int, default=5)
    a = p.parse_args(argv)

    bh = _load_burst_hold()
    root = Path(a.m1_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: {root} نیست", file=sys.stderr)
        return 2

    files = sorted(root.glob("*_m1.jsonl"))
    if a.symbol:
        files = [f for f in files if f.name.startswith(a.symbol)]

    L = []
    L.append("=" * 100)
    L.append("oos_check — انتخاب روی روزهای اول، آزمون روی روزهای بعد")
    L.append("=" * 100)
    L.append("")
    L.append("  چرا: انتخابِ بهترین از ۳۶ ترکیب روی همان روزهایی که سنجیده")
    L.append("  می‌شود، روی نویز خالص هم «۳-۴ روز مثبت» می‌دهد.")
    L.append("  اینجا انتخاب و آزمون از هم جدا شده‌اند.")
    L.append("")

    tried = 0
    survivors = []
    for f in files:
        sym = f.name.replace("_m1.jsonl", "")
        sp_path = f.parent / f"{sym}_spread.txt"
        if not sp_path.exists():
            continue
        spread = float(sp_path.read_text().strip())
        if spread <= 0:
            continue
        bars = load_bars(f)
        days = split_days(bars)
        if len(days) < a.min_days or len(days) <= a.split:
            continue
        tried += 1
        train = set(range(a.split))
        test = set(range(a.split, len(days)))

        # choose on the first `split` days
        best = None
        for cfg in configs():
            r = score(bh, days, cfg, spread, train)
            if r is None:
                continue
            if best is None or r["total"] > best[1]["total"]:
                best = (cfg, r)
        if best is None:
            continue

        cfg, rtr = best
        rte = score(bh, days, cfg, spread, test)
        if rte is None:
            continue

        ok = rte["net"] > 0
        if ok:
            survivors.append((sym, cfg, rtr, rte, len(days)))

        L.append(f"  {sym}")
        L.append(f"    انتخاب (روز ۱..{a.split}): {label(cfg)}")
        L.append(f"      انتخاب‌شده روی  {len(train)} روز: ناخالص "
                 f"{rtr['gross']:+.3f}  خالص {rtr['net']:+.3f}  n={rtr['n']}")
        L.append(f"      آزمون روی      {len(test)} روز: ناخالص "
                 f"{rte['gross']:+.3f}  خالص {rte['net']:+.3f}  n={rte['n']}"
                 f"   {'✅ ماند' if ok else '❌ افتاد'}")
        L.append("")

    L.append("=" * 100)
    L.append("  حکم")
    L.append("=" * 100)
    L.append("")
    L.append(f"  {tried} نماد حداقل {a.min_days} روز داشت و آزمون شد "
             f"(انتخاب روی {a.split} روز، آزمون روی بقیه).")
    L.append("")
    if not survivors:
        L.append("  ❌ هیچ نمادی روی روزهای آزمون مثبت نماند.")
        L.append("")
        L.append("  یعنی هر چه روی روزهای انتخاب خوب بود، روی روزهای بعد")
        L.append("  تکرار نشد. این تعریف «بخت» است، نه لبه.")
    else:
        L.append(f"  ✅ {len(survivors)} نماد روی روزهای آزمون هم مثبت ماند:")
        L.append("")
        L.append(f"  {'نماد':<24}{'ترکیب':<30}{'خالص آزمون':>13}{'n':>7}")
        L.append("  " + "-" * 74)
        for sym, cfg, rtr, rte, nd in survivors:
            L.append(f"  {sym:<24}{label(cfg):<30}"
                     f"{rte['net']:>+13.3f}{rte['n']:>7}")
        L.append("")
        L.append("  این‌ها تنها نامزدهای واقعی‌اند. قدم بعد: تیک واقعی،")
        L.append("  سایز کوچک، و همان ترکیب — بدون تغییر دادنش.")
    L.append("")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
