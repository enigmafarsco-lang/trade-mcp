#!/usr/bin/env python3
"""The filter as a **probability**, not a deletion: how likely is this trade to pay?

۲۴۰ معامله در ۷ ماه کم است، پس هدف حذف کردن نیست؛ هدف این است که فیلتر یک **عدد
احتمال** بدهد و آن عدد به شرط ورود تبدیل شود. این اسکریپت دو حالت را اندازه می‌گیرد:

* **حالت ۱ — لحظهٔ ورود:** در همان تیکی که سبد باز می‌شود، از وضعیت گرادیان
  (هم‌جهت بودن `avgG` با جهت سبد و نسبت `|avgG| / ref`) احتمال سودده بودن *همین سبد*
  را برآورد می‌کند.
* **حالت ۲ — بعد از ورود:** ۱۰ ثانیه، ۱ دقیقه و ۵ دقیقه بعد از ورود سبد، همان احتمال
  را برای **یک معاملهٔ دوم داخل همان سبد** برآورد می‌کند (پلهٔ اضافه که با خود سبد
  بسته می‌شود).

احتمال‌ها فقط روی ماه‌های تمرین برآورد می‌شوند (نرخ برد مشاهده‌شدهٔ هر سطل = همان عدد
احتمال)، بعد روی ماه‌های تست فقط **مقایسه** می‌شوند: اگر سطل می‌گوید ۸۴٪، در تست چند
درصد شد؟ هیچ سبدی حذف نمی‌شود.

    python scripts/ali_entry_probability.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \\
        --months 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 2026-12 --train 2
"""

from __future__ import annotations

import argparse
import sys
from bisect import bisect_right
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import basket_gradient, chart_bars  # noqa: E402
from trade_mcp import countertrend_basket as basket  # noqa: E402

import ali_grid_report as grid  # noqa: E402
import ali_hedge_report as hedge  # noqa: E402

OUNCES = 100.0
SPREAD = 0.30                       # $/oz round turn, Alpari Standard, no commission
EDGES: tuple[float, ...] = (1.4,)      # tiers of |avgG| / ref
TIER_NAMES: tuple[str, ...] = ("<1.4", "≥1.4")


def set_edges(spec: str) -> None:
    """Buckets of |avgG| / ref, e.g. ``1.4`` (two tiers) or ``0.8,1.4,2.2``."""
    global EDGES, TIER_NAMES
    EDGES = tuple(float(x) for x in spec.split(",") if x.strip())
    names, prev = [], "0"
    for edge in EDGES:
        names.append(f"{prev}-{edge:g}")
        prev = f"{edge:g}"
    names.append(f">{prev}")
    TIER_NAMES = tuple(names)


def tier(r: float) -> int:
    for i, edge in enumerate(EDGES):
        if r < edge:
            return i
    return len(EDGES)


def pct(xs: list[bool]) -> float:
    return 100.0 * sum(1 for x in xs if x) / len(xs) if xs else 0.0


def bucket_table(title: str, rows: dict[tuple[int, int], list[dict[str, Any]]],
                 train: list[str], test: list[str]) -> None:
    print(f"\n{title}")
    print("| سطل | n تمرین | احتمال تمرین | n تست | واقعی تست | اختلاف | میانگین تست |")
    print("|---|---|---|---|---|---|---|")
    for agree in (1, -1):
        for t in range(len(TIER_NAMES)):
            items = rows.get((agree, t), [])
            tr = [x for x in items if x["month"] in train]
            te = [x for x in items if x["month"] in test]
            if not tr:
                continue
            p_tr = pct([x["win"] for x in tr])
            p_te = pct([x["win"] for x in te]) if te else 0.0
            avg_te = (sum(x["pnl"] for x in te) / len(te)) if te else 0.0
            label = ("گرادیان هم‌جهت سبد" if agree > 0 else "گرادیان خلاف سبد")
            print(f"| {label} · r {TIER_NAMES[t]} | {len(tr)} | {p_tr:.0f}% | "
                  f"{len(te)} | {p_te:.0f}% | {p_te - p_tr:+.0f} | "
                  f"{hedge.money(round(avg_te, 2))} |")


def main() -> int:
    ap = argparse.ArgumentParser(description="Probability of profit instead of a filter")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--deltas", default="10,60,300")
    ap.add_argument("--time-stop", type=int, default=2880)
    ap.add_argument("--lot", type=float, default=0.1, help="lot of the extra leg")
    ap.add_argument("--min-prob", type=float, default=70.0,
                    help="train probability a bucket must have before we add a leg")
    ap.add_argument("--edges", default="1.4", help="buckets of |avgG| / ref")
    ap.add_argument("--min-train", type=int, default=10)
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    args = ap.parse_args()
    set_edges(args.edges)

    months = list(args.months)
    train, test = months[:args.train], months[args.train:]
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg,
              "slope_n": args.slope}
    cost = SPREAD * args.lot * OUNCES

    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(bars, {"time_stop": args.time_stop})
    print(f"… {len(trades)} baskets (nothing dropped) · time stop {args.time_stop} min",
          file=sys.stderr)

    entry_buckets: dict[tuple[int, int], list[dict[str, Any]]] = {}
    join_buckets: dict[int, dict[tuple[int, int], list[dict[str, Any]]]] = {
        d: {} for d in [int(x) for x in args.deltas.split(",")]}
    join_all: dict[int, list[dict[str, Any]]] = {d: [] for d in join_buckets}
    basket_all: list[dict[str, Any]] = []

    for month in months:
        ts = [float(x) for x in month_data[month][0]]
        mid = np.asarray([(float(b) + float(a)) / 2.0
                          for b, a in zip(month_data[month][1], month_data[month][2])])
        avg, _ = basket_gradient.gradient_series(month_data[month][1],
                                                 month_data[month][2], params)
        ref = hedge.running_abs(avg)
        for trade in trades:
            if str(trade["date"])[:7] != month:
                continue
            d = int(trade["dir"])
            i0 = bisect_right(ts, int(trade["entry_ts"])) - 1
            i2 = bisect_right(ts, int(trade["exit_ts"])) - 1
            if i0 < 0:
                continue
            a0 = float(avg[i0])
            r0 = abs(a0) / float(ref[i0]) if ref[i0] > 0 else 0.0
            item = {"month": month, "win": float(trade["pnl"]) > 0,
                    "pnl": float(trade["pnl"]), "lot": float(trade.get("lots") or 0.1),
                    "dir": d, "entry_ts": int(trade["entry_ts"]),
                    "exit_ts": int(trade["exit_ts"]), "entry_px": float(trade["entry_px"]),
                    "exit_px": float(trade["exit_px"])}
            basket_all.append(item)
            if a0 == a0:
                entry_buckets.setdefault((1 if a0 * d > 0 else -1, tier(r0)), []).append(item)
            for delta in join_buckets:
                i1 = bisect_right(ts, int(trade["entry_ts"]) + delta) - 1
                if i1 <= i0 or i1 >= i2:
                    continue
                px = float(mid[i1])
                a1 = float(avg[i1])
                if a1 != a1:
                    continue
                r1 = abs(a1) / float(ref[i1]) if ref[i1] > 0 else 0.0
                pnl = d * (float(trade["exit_px"]) - px) * args.lot * OUNCES - cost
                leg = dict(item, win=pnl > 0, pnl=pnl, lot=args.lot,
                           prog=(px - float(trade["entry_px"])) * d)
                join_all[delta].append(leg)
                join_buckets[delta].setdefault((1 if a1 * d > 0 else -1, tier(r1)),
                                               []).append(leg)

    print(f"\n## حالت ۱ — احتمال سودده بودن همین سبد، در لحظهٔ ورود\n")
    print(f"پایه: {len(basket_all)} سبد در ۷ ماه · نرخ برد کل "
          f"{pct([x['win'] for x in basket_all]):.1f}%")
    bucket_table("", entry_buckets, train, test)

    for delta in join_buckets:
        legs = join_all[delta]
        still_open = len(legs)
        wins = pct([x["win"] for x in legs])
        b = basket_all
        print(f"\n## حالت ۲ — معاملهٔ دوم در همان سبد، {delta} ثانیه بعد از ورود\n")
        print(f"سبدهایی که در این لحظه باز بودند: {still_open} از {len(b)} · "
              f"نرخ برد پلهٔ اضافه {wins:.1f}% · میانگین "
              f"{hedge.money(round(np.mean([x['pnl'] for x in legs]), 2))}")
        bucket_table("", join_buckets[delta], train, test)

        good = []
        for key, items in join_buckets[delta].items():
            tr = [x for x in items if x["month"] in train]
            if len(tr) < args.min_train or pct([x["win"] for x in tr]) < args.min_prob:
                continue
            good.append((key, items))
        print(f"\n**قاعدهٔ ورود:** پلهٔ اضافه فقط در سطل‌هایی که در تمرین "
              f"≥ {args.min_prob:.0f}٪ برد داشتند و ≥ {args.min_train} نمونه:\n")
        print("| سطل | p تمرین | پله‌های تست | برد تست | خالص تست | میانگین |")
        print("|---|---|---|---|---|---|")
        chosen: list[dict[str, Any]] = []
        for key, items in sorted(good):
            tr = [x for x in items if x["month"] in train]
            te = [x for x in items if x["month"] in test]
            chosen += te
            label = (("هم‌جهت" if key[0] > 0 else "خلاف") + f" · r {TIER_NAMES[key[1]]}")
            print(f"| {label} | {pct([x['win'] for x in tr]):.0f}% | {len(te)} | "
                  f"{pct([x['win'] for x in te]):.0f}% | "
                  f"{hedge.money(round(sum(x['pnl'] for x in te), 2))} | "
                  f"{hedge.money(round(np.mean([x['pnl'] for x in te]), 2)) if te else '—'} |")
        if chosen:
            lots = sum(x["lot"] for x in chosen)
            print(f"\nمجموع پله‌های اضافهٔ انتخاب‌شده در تست: {len(chosen)} معامله · "
                  f"برد {pct([x['win'] for x in chosen]):.0f}% · خالص "
                  f"{hedge.money(round(sum(x['pnl'] for x in chosen), 2))} · "
                  f"{lots:.2f} لات · ${sum(x['pnl'] for x in chosen) / lots:,.2f} به ازای هر لات")

    base_te = [x for x in basket_all if x["month"] in test]
    base_lot = sum(x["lot"] for x in base_te)
    print(f"\n## جمع تست — سبدها تنها، بدون هیچ فیلتری\n")
    print("| مدل | معامله | نرخ برد | خالص | لات کل | $/لات |")
    print("|---|---|---|---|---|---|")
    print(f"| همهٔ سبدها | {len(base_te)} | {pct([x['win'] for x in base_te]):.1f}% | "
          f"{hedge.money(round(sum(x['pnl'] for x in base_te), 2))} | {base_lot:.2f} | "
          f"${sum(x['pnl'] for x in base_te) / base_lot:,.2f} |")
    for delta in join_buckets:
        chosen = []
        for key, items in join_buckets[delta].items():
            tr = [x for x in items if x["month"] in train]
            if len(tr) < args.min_train or pct([x["win"] for x in tr]) < args.min_prob:
                continue
            chosen += [x for x in items if x["month"] in test]
        if not chosen:
            continue
        net = sum(x["pnl"] for x in base_te) + sum(x["pnl"] for x in chosen)
        lots = base_lot + sum(x["lot"] for x in chosen)
        print(f"| سبدها + پلهٔ اضافهٔ {delta}s (قاعدهٔ ≥{args.min_prob:.0f}%) | "
              f"{len(base_te) + len(chosen)} | "
              f"{pct([x['win'] for x in base_te + chosen]):.1f}% | {hedge.money(round(net, 2))} | "
              f"{lots:.2f} | ${net / lots:,.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
