#!/usr/bin/env python3
"""گیت پنجم — آیا سودی که می‌بینی جهت است، یا شکلِ حد ضرر؟

مسئله
------
قاعدهٔ برنده این بود: «تا آخر روز نگه دار، حد ضرر ۴». و ✅ گرفت.

ولی یک کنترل ساده آن را می‌کشد. هر معامله را برگردان (لانگ↔شورت) و دوباره
بسنج:

    اگر سود از «جهت را درست حدس زدن» می‌آید، برگرداندن باید آن را منفی کند.
    اگر برگرداندن هم سود بدهد، سود از جهت نیست.

چه چیزی می‌مانَد
----------------
با حد ضرر ۴ و نگه‌داری تا آخر روز، روی روزی که ۵۴ امتیاز بالا می‌رود:

  · لانگِ اشتباه، در ۴ امتیاز قطع می‌شود              → ضرر کوچک
  · شورتِ اشتباه، تا آخر روز می‌ماند و ۵۴ امتیاز می‌دهد → ضرر بزرگ

نامتقارن است، ولی به نفع *جهت روز* است، نه به نفع تو. پس هر دو طرف
می‌توانند هم‌زمان سود بدهند در حالی که هیچ اطلاعاتی وجود ندارد.

اثبات، نه شبیه‌سازی: با حد ضرر بی‌حد، main(a) + main(flip) = 0 است
(هویت ریاضی، تا ۱۰⁻⁹). با حد ضرر، همان جمع مثبت می‌شود. آن مقدار مثبت
«لبه» نیست — اثرِ بسته‌شدن نامتقارن است.

  python3 shape_check.py --m1 data/m1/XAUUSD_i_m1.jsonl --spread 0.42
  python3 shape_check.py --m1-dir data/m1
"""

from __future__ import annotations

import argparse
import importlib.util
import json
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
    """Every trade and its mirror image, matched one to one.

    Returns (original, flipped). Their mean must sum to zero when the rule is
    symmetric; anything above zero is manufactured by the exit, not found in
    the market, and a matched-pairs t on the difference says how big it is.
    """
    orig, flipd = [], []
    for _, db in days:
        evs = evs_of(db)
        orig += bh.measure_session(db, evs, stop)
        flipd += bh.measure_session(db, flip(evs), stop)
    return orig, flipd


def verdict_line(orig, flipd, spread):
    if not orig or len(orig) != len(flipd):
        return None
    m_o = statistics.mean(orig)
    m_f = statistics.mean(flipd)
    diffs = [a - b for a, b in zip(orig, flipd)]
    m_d = statistics.mean(diffs)
    sd = statistics.stdev(diffs) if len(diffs) > 1 else 0.0
    t = m_d / (sd / (len(diffs) ** 0.5)) if sd else 0.0
    return {"orig": m_o, "flip": m_f, "sum": m_o + m_f, "diff": m_d,
            "t": t, "n": len(orig), "spread": spread}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", default="")
    ap.add_argument("--m1-dir", default="")
    ap.add_argument("--spread", type=float, default=0.0)
    ap.add_argument("--trigger", type=float, nargs="+", default=[1.5, 2.5, 3.0])
    ap.add_argument("--stop", type=float, nargs="+", default=[0, 4.0, 8.0, 15.0])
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
    L.append("=" * 96)
    L.append("  گیت پنجم — سود از جهت است، یا از شکلِ حد ضرر؟")
    L.append("=" * 96)
    L.append("")
    L.append("  هر معامله را برگردان (لانگ↔شورت) و دوباره بسنج.")
    L.append("  اگر سود از جهت می‌آید، برگرداندن باید آن را منفی کند.")
    L.append("  اگر هر دو سود بدهند، آن سود در بازار نیست — در بسته‌شدن است.")
    L.append("")

    any_sym = False
    for sym, path, spread in targets:
        days = by_day(load_bars(path))
        if len(days) < 2:
            continue
        any_sym = True
        L.append("─" * 96)
        L.append(f"  {sym}   ({len(days)} روز، اسپرد {spread:g})")
        L.append("─" * 96)
        L.append(f"  {'تریگر':>7}{'حد ضرر':>8}{'n':>7}{'موج':>11}{'برگشته':>11}"
                 f"{'جمع':>11}{'اثر ساختگی':>14}{'t':>8}")
        L.append("  " + "-" * 92)
        worst = None
        for k in a.trigger:
            for st in a.stop:
                stop = st if st > 0 else 10 ** 9
                orig, flipd = paired(bh, days, lambda db: bh.burst_events(db, k), stop)
                v = verdict_line(orig, flipd, spread)
                if not v or v["n"] < 10:
                    continue
                lab = "بی‌حد" if st <= 0 else f"{st:g}"
                L.append(f"  {k:>7.1f}{lab:>8}{v['n']:>7}"
                         f"{v['orig']:>+11.3f}{v['flip']:>+11.3f}{v['sum']:>+11.3f}"
                         f"{v['diff'] / spread:>+13.2f}‎×{v['t']:>+7.1f}")
                if worst is None or abs(v["sum"]) > abs(worst[1]["sum"]):
                    worst = ((k, st), v)
        L.append("")
        if worst:
            (k, st), v = worst
            L.append(f"  بدترین حالت: تریگر {k:g}، حد ضرر "
                     f"{'بی‌حد' if st <= 0 else f'{st:g}'}")
            if abs(v["sum"]) < 0.02 * spread:
                L.append("    ✅ اثر ساختگی ≈ صفر. قاعده متقارن است، سود قابل اعتماد.")
            else:
                L.append(f"    ❌ {(v['sum']) / spread:+.2f} اسپرد از سود فقط از برگرداندنِ"
                         " معامله برمی‌گردد.")
                L.append("       یعنی آن سود در بازار نیست؛ در نامتقارنی حد ضرر است.")
        L.append("")

    L.append("=" * 96)
    L.append("  چگونه بخوانیم")
    L.append("=" * 96)
    L.append("")
    L.append("  ستون «جمع» = میانگین(موج) + میانگین(برگشته).")
    L.append("  با حد ضرر بی‌حد این همیشه صفر است (هویت ریاضی) — پس هر چیزی")
    L.append("  که با حد ضرر از صفر فاصله بگیرد، ساختهٔ خودِ حد ضرر است.")
    L.append("")
    L.append("  ستون «اثر ساختگی» آن مقدار است، برحسب اسپرد.")
    L.append("  ستون t روی اختلاف جفت‌به‌جفت حساب شده، نه روی میانگین‌های جدا.")
    L.append("")
    print("\n".join(L))
    return 0 if any_sym else 2


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
