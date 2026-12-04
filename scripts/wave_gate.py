#!/usr/bin/env python3
"""گیت ششم — آن منطقهٔ سبز در جدول موج، واقعی است یا از یک تلهٔ ساده؟

مسئله
------
سرشماری موج روی دادهٔ واقعی، برای طلا ۲۴ خانه از ۴۸ را مثبت نشان داد،
و یک منطقهٔ منظم در H=60 و H=120. این اولین باری است که چیزی شبیه لبه
دیده می‌شود و باید جدی گرفته شود — ولی سه تله وجود دارد که هر سه
می‌توانند همین الگو را بسازند بدون اینکه هیچ لبه‌ای باشد:

  ۱. انتخاب. بهترینِ ۴۸ خانه روی نویز، تیغه را بالا می‌برد.
     راه‌حل: انتخاب روی روزهای اول، آزمون روی روزهای دست‌نخورده.

  ۲. جهت روز. اگر موج معمولاً هم‌جهت با روند روز باشد، «موج‌سواری»
     در واقع «هم‌جهت شدن با روند» است. راه‌حل: همان ورود، بدون موج —
     یعنی از هر جای تصادفی همان روز، به همان سمت. اگر جواب یکی بود،
     موج چیزی اضافه نکرده.

  ۳. تعداد کندل به‌ازای هر معامله. اگر در دو روز ۲٬۰۰۰ معامله کنی،
     «چند درصد خانه‌ها مثبت است» نه به لبه ربط دارد نه به بازار —
     به تعداد قرعه‌کشی. راه‌حل: همان تعداد معامله در یک روز.

  python3 wave_gate.py --m1-dir data/m1 --symbol XAUUSD
  python3 wave_gate.py --m1 data/m1/XAUUSD_i_m1.jsonl --spread 0.42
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


def grid():
    return [(k, t, h)
            for k in (5, 15, 30)
            for t in (1.0, 2.0, 4.0, 8.0)
            for h in (15, 30, 60, 120)]


# ----------------------------------------------------------- the day control

def same_side_random(db, entries, hold, seed):
    """Same day, same sides, same count -- random moments instead of waves.

    This is the control that kills the 'it is just the day's drift' story:
    if picking the wave moment adds nothing over picking any moment and
    matching the wave's direction, the wave is not information.
    """
    rnd = random.Random(seed)
    sides = [e[1] for e in entries]
    rnd.shuffle(sides)
    lo, hi = 5, len(db) - hold - 1
    if hi <= lo:
        return []
    out = []
    for side in sides:
        i = rnd.randrange(lo, hi)
        out.append(side * (db[i + hold][4] - db[i][4]))
    return out


def clustered_t(per_day):
    if len(per_day) < 3:
        return None
    m = statistics.mean(per_day)
    sd = statistics.stdev(per_day)
    if sd == 0:
        return None
    return m / (sd / math.sqrt(len(per_day)))


# ------------------------------------------------------- selection vs reality

def evaluate(day_list, spread, cfg, wc):
    k, t, h = cfg
    vals, per_day = [], []
    for _, db in day_list:
        evs = wc.wave_events(db, k, t * spread, h, spacing=max(k, 5))
        if not evs:
            continue
        v = [e[2] for e in evs]
        vals += v
        per_day.append(statistics.mean(v))
    if len(vals) < 15:
        return None
    return {"n": len(vals), "net": statistics.mean(vals) - spread,
            "per_day": per_day, "t": clustered_t(per_day),
            "days": len(per_day)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--m1", default="")
    ap.add_argument("--m1-dir", default="")
    ap.add_argument("--spread", type=float, default=0.0)
    ap.add_argument("--symbol", default="",
                   help="خالی = همهٔ نمادها")
    ap.add_argument("--split", type=int, default=0,
                    help="چند روز اول برای انتخاب (۰ = نصف)")
    a = ap.parse_args(argv)

    wc = _load("wave_census", "wave_census.py")

    if a.m1:
        p = Path(a.m1).expanduser()
        sym = p.stem.replace("_m1", "")
        spread = a.spread or float(
            (p.parent / f"{sym}_spread.txt").read_text().strip())
        targets = [(sym, p, spread)]
    else:
        targets = []
        for f in sorted(Path(a.m1_dir).expanduser().glob("*_m1.jsonl")):
            sym = f.name.replace("_m1.jsonl", "")
            if a.symbol and not sym.startswith(a.symbol):
                continue
            spf = f.parent / f"{sym}_spread.txt"
            sp = float(spf.read_text().strip()) if spf.exists() else a.spread
            targets.append((sym, f, sp or 0.42))
    if not targets:
        print("ERROR: نه --m1 نه --m1-dir", file=sys.stderr)
        return 2

    L = []
    L.append("=" * 100)
    L.append("  گیت ششم — آن منطقهٔ سبز، واقعی است؟")
    L.append("=" * 100)
    L.append("")
    L.append("  سه تله: انتخاب / جهت روز / تعداد قرعه. هر سه اینجا بسته می‌شوند.")
    L.append("")

    for sym, path, spread in targets:
        days = by_day(load_bars(path))
        if len(days) < 6:
            L.append(f"  {sym}: فقط {len(days)} روز — برای این گیت کم است "
                     f"(حداقل ۶ لازم است)، رد شد.")
            continue
        split = a.split or max(2, len(days) // 2)
        train, test = days[:split], days[split:]
        if len(test) < 2:
            L.append(f"  {sym}: روز آزمون کافی نیست.")
            continue

        L.append("─" * 100)
        L.append(f"  {sym}   ({len(days)} روز = {len(train)} انتخاب + "
                 f"{len(test)} آزمون، اسپرد {spread:g})")
        L.append("─" * 100)

        # ---- 1. selection on train
        scored = []
        for cfg in grid():
            r = evaluate(train, spread, cfg, wc)
            if r:
                scored.append((r["net"], cfg, r))
        if not scored:
            L.append("  نمونهٔ کافی در روزهای انتخاب نبود.")
            L.append("")
            continue
        scored.sort(reverse=True)
        best_net, best_cfg, _ = scored[0]
        k, t, h = best_cfg
        L.append(f"  انتخاب روی {len(train)} روز: K={k} T={t:g}اسپرد H={h}")
        L.append(f"    خالص روی روزهای انتخاب: {best_net / spread:+.2f} اسپرد")

        rte = evaluate(test, spread, best_cfg, wc)
        if not rte:
            L.append("    روزهای آزمون نمونهٔ کافی نداشتند.")
            L.append("")
            continue
        t_txt = f"{rte['t']:+.2f}" if rte["t"] is not None else "ندارد"
        weak = rte["days"] < 5
        L.append(f"    همان ترکیب روی {rte['days']} روز آزمون: "
                 f"{rte['net'] / spread:+.2f} اسپرد   n={rte['n']}   t={t_txt}")
        if weak:
            L.append(f"    ⚠️ فقط {rte['days']} روز آزمون. t روی این تعداد قابل "
                     f"اعتماد نیست — این حکم نمی‌تواند «رد» باشد، فقط «هنوز نه».")
        L.append("")

        # ---- 2. how many of the 48 cells stayed positive out of sample
        tr_pos, tr_tot, te_pos, te_tot = 0, 0, 0, 0
        for cfg in grid():
            rtr = evaluate(train, spread, cfg, wc)
            if not rtr:
                continue
            rte2 = evaluate(test, spread, cfg, wc)
            if not rte2:
                continue
            tr_tot += 1
            te_tot += 1
            if rtr["net"] > 0:
                tr_pos += 1
            if rte2["net"] > 0:
                te_pos += 1
        L.append(f"  خانه‌های مثبت — انتخاب: {tr_pos}/{tr_tot} "
                 f"({tr_pos / max(1, tr_tot) * 100:.0f}%)   "
                 f"آزمون: {te_pos}/{te_tot} ({te_pos / max(1, te_tot) * 100:.0f}%)")
        if te_tot and tr_tot:
            tr_share = tr_pos / tr_tot
            te_share = te_pos / te_tot
            if te_share > 0.45 and tr_share > 0.45:
                L.append("    ⇒ الگو در هر دو نیمه ماند. نامزد واقعی است.")
            elif tr_share <= 0.45:
                # There was never a pattern to lose. Saying 'it was selection'
                # here would imply a bigger dataset might rescue it, which the
                # selection window itself already contradicts.
                L.append("    ⇒ از اول هم الگویی نبود — در روزهای انتخاب هم")
                L.append(f"      فقط {tr_pos}/{tr_tot} خانه مثبت بود. این «انتخاب بوده»")
                L.append("      نیست؛ یعنی موج در این افق‌ها اصلاً جهت نمی‌دهد.")
            else:
                L.append("    ⇒ الگو در آزمون فرو ریخت. انتخاب بوده.")
                L.append(f"      (در انتخاب {tr_pos}/{tr_tot} مثبت بود، "
                         f"در آزمون {te_pos}/{te_tot}.)")
        L.append("")

        # ---- 3. the day-direction control on the test days
        vals_w, vals_r, per_day_diff = [], [], []
        for _, db in test:
            evs = wc.wave_events(db, k, t * spread, h, spacing=max(k, 5))
            if len(evs) < 3:
                continue
            w = [e[2] for e in evs]
            r = same_side_random(db, evs, h, seed=11)
            if len(r) != len(w):
                continue
            vals_w += w
            vals_r += r
            per_day_diff.append(statistics.mean(w) - statistics.mean(r))
        if vals_w and len(per_day_diff) >= 2:
            mw = statistics.mean(vals_w) - spread
            mr = statistics.mean(vals_r) - spread
            d = statistics.mean(per_day_diff)
            sd = statistics.pstdev(per_day_diff)
            se = sd / math.sqrt(len(per_day_diff)) if sd else 0.0
            tt = d / se if se else 0.0
            L.append("  کنترل جهت روز (همان ساعت تصادفی، همان سمت):")
            L.append(f"    موج واقعی     : {mw / spread:+.2f} اسپرد  (n={len(vals_w)})")
            L.append(f"    ورود هم‌سمت تصادفی: {mr / spread:+.2f} اسپرد")
            L.append(f"    تفاوت درون‌روزی: {d / spread:+.2f} اسپرد   (t = {tt:+.1f})")
            if abs(tt) < 2:
                if abs(mw) < 0.5 * spread:
                    L.append("    ❌ نه موج چیزی اضافه کرد، نه از جهتی سود داد —")
                    L.append(f"       خودِ این ترکیب روی روزهای آزمون صفر است "
                             f"({mw / spread:+.2f} اسپرد).")
                else:
                    L.append("    ❌ «تشخیص موج» چیزی اضافه نکرد. "
                             "هر چه بود از جهت روز بود.")
            else:
                L.append("    ✅ تشخیص موج واقعاً چیزی اضافه کرد.")
            L.append("")

        # ---- 4. trade-count trap
        per_day_n = rte["n"] / max(1, rte["days"])
        L.append(f"  تعداد معامله در هر روز: {per_day_n:,.0f}")
        L.append("    (با این تعداد، «چند درصد خانه مثبت است» به قرعه ربط دارد،")
        L.append("     نه به بازار. برای همین حکم را روی روزها می‌دهیم، نه ردیف‌ها.)")
        L.append("")

    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
