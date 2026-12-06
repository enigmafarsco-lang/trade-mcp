"""آزمون «عدد رُند» روی M1 واقعی — ۸۵۵ کامیت ما این را هرگز تست نکرده بودند.

چرا این فایل وجود دارد
----------------------
`src/trade_mcp/analysis.py` سطوح رُند را فقط به‌عنوان «سطح» به UI می‌داد.
هیچ کامیتی در هیچ شاخه‌ای نپرسیده بود: «آیا عبور از یک سطح رُند، سیگنال
است؟» منابع بیرونی این را مطرح می‌کنند («طلا به $۵۰ و $۱۰۰ احترام می‌گذارد»).

چطور اندازه می‌گیریم
--------------------
هر باری که قیمت از یک سطح به بالا رد می‌شود، در جهت عبور معامله می‌کنیم،
`hold` دقیقه نگه می‌داریم، یک اسپرد واقعی می‌دهیم. کنترل: **همان فاصله،
ولی سطوح جابه‌جا شده** (آفست ۰.۳۷ دلار = سطحی که هیچ‌کس آن را رُند نمی‌داند).

و سه واحد را کنار هم می‌دهیم، چون این تفاوت، همهٔ نتیجه است:
  * معامله   — اشتباه (همان اشتباهی که t ما را ۲۲ برابر بزرگ کرد)
  * روز      — بهتر، ولی هنوز هم‌بسته
  * **سطح**  — درست: هر سطح یکتای رُند، یک مشاهده

اجرا:
    python3 research/waves_audit/round_number_test.py --csv /tmp/ex25/ex2025.csv --step 50
    python3 research/waves_audit/round_number_test.py --dir /tmp/ex25 --step 50 --holds 5,15,60

هیچ چیزی اجرا نمی‌کند. ORDERS=0.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wave_audit import load_exness_csv, spread_series  # noqa: E402

OFFSET = 0.37          # سطح کنترل: همان فاصله، جای غیررُند


def crossings(bars, sp, step: float, offset: float, hold: int, flip: int = 1):
    """{سطح: [سود خالص]} برای هر عبورِ رو به بالا."""
    per: dict[float, list[float]] = {}
    for i in range(1, len(bars) - hold):
        p0, p1 = bars[i - 1]["c"], bars[i]["c"]
        if p1 <= p0:
            continue
        k = int((p1 - offset) // step)
        lvl = None
        for j in (k, k + 1):
            L = j * step + offset
            if p0 < L <= p1:
                lvl = L
        if lvl is None:
            continue
        gain = flip * (bars[i + hold]["c"] - p1) - sp[i]
        per.setdefault(round(lvl, 3), []).append(gain)
    return per


def by_day(per):
    """{تاریخ: [سود]} برای واحد روز."""
    return per


def unit_stats(per: dict, unit: str, per_day=None):
    """(n واحد، میانگین، t، درصد واحد مثبت)"""
    if unit == "trade":
        vals = [v for vs in per.values() for v in vs]
    elif unit == "level":
        vals = [statistics.mean(vs) for vs in per.values() if len(vs) >= 2]
    else:
        vals = [statistics.mean(v) for v in per_day.values() if len(v) >= 2]
    if len(vals) < 8:
        return (len(vals), 0.0, 0.0, 0.0)
    m = statistics.mean(vals)
    sd = statistics.pstdev(vals) or 1e-9
    return (len(vals), m, m / (sd / len(vals) ** 0.5),
            100.0 * sum(1 for x in vals if x > 0) / len(vals))


def day_map(bars, sp, step, offset, hold, flip=1):
    out: dict = {}
    for i in range(1, len(bars) - hold):
        p0, p1 = bars[i - 1]["c"], bars[i]["c"]
        if p1 <= p0:
            continue
        k = int((p1 - offset) // step)
        hit = False
        for j in (k, k + 1):
            if p0 < j * step + offset <= p1:
                hit = True
        if not hit:
            continue
        d = dt.datetime.utcfromtimestamp(bars[i]["ts"]).date()
        out.setdefault(d, []).append(flip * (bars[i + hold]["c"] - p1) - sp[i])
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", default="")
    p.add_argument("--dir", default="")
    p.add_argument("--years", default="2023-2026")
    p.add_argument("--step", type=float, default=50.0)
    p.add_argument("--holds", default="5,15,60")
    p.add_argument("--json", default="")
    a = p.parse_args(argv)

    files: list[Path] = []
    if a.csv:
        files = [Path(a.csv).expanduser()]
    elif a.dir:
        y0, _, y1 = a.years.partition("-")
        for y in range(int(y0), int(y1 or y0) + 1):
            f = Path(a.dir).expanduser() / f"ex{y}.csv"
            if f.exists():
                files.append(f)
    if not files:
        print("ERROR: نه --csv نه --dir با فایل", file=sys.stderr)
        return 2

    holds = [int(x) for x in a.holds.split(",")]
    L = ["=" * 92,
         f"عدد رُند — فاصلهٔ سطوح {a.step:.0f} دلار، کنترل با آفست {OFFSET}",
         "=" * 92]

    report: dict = {"step": a.step, "offset": OFFSET, "files": [f.name for f in files]}

    for hold in holds:
        L.append("")
        L.append(f"--- نگهداری {hold} دقیقه")
        L.append(f"   {'واحد':>16}{'n':>7}{'رُند$':>10}{'کنترل$':>10}{'تفاوت':>10}{'t':>8}{'واحد+':>8}")
        per_r, per_c = {}, {}
        for f in files:
            bars = load_exness_csv(f)
            sp = spread_series(bars)
            for lvl, v in crossings(bars, sp, a.step, 0.0, hold).items():
                per_r.setdefault(lvl, []).extend(v)
            for lvl, v in crossings(bars, sp, a.step, OFFSET, hold).items():
                per_c.setdefault(lvl, []).extend(v)

        for unit in ("trade", "level"):
            nr, mr, tr, pr = unit_stats(per_r, unit)
            nc, mc, tc, pc = unit_stats(per_c, unit)
            gap_t = ""
            L.append(f"   {unit:>16}{nr:>7}{mr:>+10.4f}{mc:>+10.4f}{mr - mc:>+10.4f}"
                     f"{tr:>+8.2f}{pr:>7.0f}%{gap_t}")
            report[f"{hold}_{unit}"] = {"n": nr, "round": round(mr, 4),
                                          "control": round(mc, 4), "t": round(tr, 2),
                                          "pos": round(pr)}

        # واحد روز (جفتی روی همان روز)
        dr, dc = {}, {}
        for f in files:
            bars = load_exness_csv(f)
            sp = spread_series(bars)
            for d, v in day_map(bars, sp, a.step, 0.0, hold).items():
                dr.setdefault(d, []).extend(v)
            for d, v in day_map(bars, sp, a.step, OFFSET, hold).items():
                dc.setdefault(d, []).extend(v)
        diffs = [statistics.mean(dr[d]) - statistics.mean(dc[d])
                 for d in dr if d in dc and len(dr[d]) >= 2 and len(dc[d]) >= 2]
        if len(diffs) >= 8:
            m = statistics.mean(diffs)
            sd = statistics.pstdev(diffs) or 1e-9
            t = m / (sd / len(diffs) ** 0.5)
            L.append(f"   {'day (جفتی)':>16}{len(diffs):>7}{'':>10}{'':>10}"
                     f"{m:>+10.4f}{t:>+8.2f}"
                     f"{100 * sum(1 for x in diffs if x > 0) / len(diffs):>7.0f}%")
            report[f"{hold}_day_paired"] = {"n": len(diffs), "diff": round(m, 4),
                                             "t": round(t, 2)}

        # فِید: همان عبور، جهت برعکس
        fr = {}
        for f in files:
            bars = load_exness_csv(f)
            sp = spread_series(bars)
            for lvl, v in crossings(bars, sp, a.step, 0.0, hold, flip=-1).items():
                fr.setdefault(lvl, []).extend(v)
        nf, mf, tf, pf = unit_stats(fr, "level")
        L.append(f"   {'فِید (سطح)':>16}{nf:>7}{mf:>+10.4f}{'':>10}{'':>10}{tf:>+8.2f}{pf:>7.0f}%")
        report[f"{hold}_fade"] = {"n": nf, "net": round(mf, 4), "t": round(tf, 2)}

    L.append("")
    L.append("  خواندن: اگر «رُند» و «کنترل» یکی باشند، سطح رُند چیزی نیست.")
    L.append("  اگر «سطح» مثبت ولی «معامله» مثبت‌تر باشد، آن سود از تکرار است، نه از سطح.")
    L.append("  واحد درست «سطح» است: هر سطح یکتای رُند = یک مشاهده.")
    print("\n".join(L))
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=1, ensure_ascii=False),
                                encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
