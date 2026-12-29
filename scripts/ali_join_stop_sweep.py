#!/usr/bin/env python3
"""Give the second leg its own stop, and show every trade parameter before/after.

The second leg of section ۳۲.۳۵/۳۲.۳۶ was closed with the basket, so a single bad leg
could lose ‎−$۳۴۸. Here the leg gets an **independent stop** ``S`` (dollars against the
leg, on the tick mid). The stop is chosen on the training months only, frozen, and then
compared with "no own stop" month by month on the unseen months.

Everything about the trade is printed before and after the change: the basket engine
settings, the probability rule of the leg, the leg's money, and every statistics column
(trades, win rate, margin, net, PF, total loss, worst, lots, profit per lot).

    python scripts/ali_join_stop_sweep.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \\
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
SPREAD = 0.30
NO_STOP = 999.0


def pct(xs: list[bool]) -> float:
    return 100.0 * sum(1 for x in xs if x) / len(xs) if xs else 0.0


def block(legs: list[dict[str, Any]]) -> dict[str, Any]:
    st = hedge.stats([x["pnl"] for x in legs])
    lots = sum(x["lot"] for x in legs)
    st["lot"] = round(lots, 2)
    st["per_lot"] = round(st["net"] / lots, 2) if lots else 0.0
    st["loss"] = round(-st["gross_loss"], 2)
    return st


def row(label: str, st: dict[str, Any]) -> str:
    return (f"| {label} | {st['n']} | {st['win_rate']:.1f}% | {hedge.money(st['avg'])} | "
            f"{hedge.money(st['net'])} | {hedge.pf_text(st['pf'])} | "
            f"{hedge.money(st['loss'])} | {hedge.money(st['worst'])} | {st['lot']:.2f} | "
            f"${st['per_lot']:,.2f} |")


def main() -> int:
    ap = argparse.ArgumentParser(description="Own stop for the second leg + before/after parameters")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--delay", type=int, default=10, help="delay of the second leg, seconds")
    ap.add_argument("--edge", type=float, default=1.4, help="r = |avgG|/ref threshold")
    ap.add_argument("--stops", default="2,3,5,8,12,20,999",
                    help="own stop of the leg in dollars (999 = exit with the basket)")
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--time-stop", type=int, default=2880)
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    args = ap.parse_args()

    months = list(args.months)
    train, test = months[:args.train], months[args.train:]
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg,
              "slope_n": args.slope}
    stops = [float(x) for x in args.stops.split(",")]
    cost = SPREAD * args.lot * OUNCES

    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    bars = chart_bars.build_bars(rows_all)
    settings = {"time_stop": args.time_stop}
    trades = basket.simulate(bars, settings)
    cfg = basket._settings(settings)                       # the parameters actually used
    print(f"… {len(trades)} baskets (nothing dropped)", file=sys.stderr)

    baskets: list[dict[str, Any]] = []
    joined: list[dict[str, Any]] = []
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
            baskets.append({"month": month, "win": float(trade["pnl"]) > 0,
                            "pnl": float(trade["pnl"]), "lot": float(trade.get("lots") or 0.1)})
            i0 = bisect_right(ts, int(trade["entry_ts"])) - 1
            i1 = bisect_right(ts, int(trade["entry_ts"]) + args.delay) - 1
            i2 = bisect_right(ts, int(trade["exit_ts"])) - 1
            if i0 < 0 or i1 <= i0 or i1 >= i2:
                continue
            a1 = float(avg[i1])
            if a1 != a1:
                continue
            if a1 * d <= 0 or (abs(a1) / float(ref[i1]) if ref[i1] > 0 else 0.0) < args.edge:
                continue
            px_in = float(mid[i1])
            legs = {}
            for s in stops:
                exit_px, why = float(trade["exit_px"]), "basket"
                if s < NO_STOP:
                    level = px_in - d * s
                    hit = None
                    for j in range(i1 + 1, i2 + 1):
                        if (d > 0 and mid[j] <= level) or (d < 0 and mid[j] >= level):
                            hit = j
                            break
                    if hit is not None:
                        exit_px, why = level, "stop"
                pnl = d * (exit_px - px_in) * args.lot * OUNCES - cost
                legs[s] = {"pnl": pnl, "win": pnl > 0, "why": why, "lot": args.lot}
            joined.append({"month": month, "legs": legs, "dir": d})

    train_legs = [x for x in joined if x["month"] in train]
    test_legs = [x for x in joined if x["month"] in test]

    print(f"\n## پارامترهای معامله — قبل و بعد از تغییر\n")
    print("| پارامتر | قبل (بند ۳۲.۳۵/۳۲.۳۶) | بعد (این بند) |")
    print("|---|---|---|")
    print(f"| موتور سبد | {len(cfg)} پارامتر، زمان‌استاپ {cfg['time_stop']} دقیقه (دو روز) | همان، بدون تغییر |")
    for key in ("lot", "cost_per_leg", "k_sigma", "entry_mode", "confirm_closes",
                "max_sig0", "max_depth_dollars", "max_entry_z", "step", "maxlegs",
                "stop_steps", "delta", "recover", "recover_thr"):
        print(f"| {key} | {cfg[key]} | {cfg[key]} (بدون تغییر) |")
    print(f"| فیلتر | عدد احتمال، هیچ سبدی حذف نمی‌شود | همان |")
    print(f"| شرط پلهٔ دوم | گرادیان هم‌جهت سبد و r ≥ {args.edge:g} | همان |")
    print(f"| تأخیر پله | {args.delay} ثانیه | {args.delay} ثانیه |")
    print(f"| لات پله | {args.lot} | {args.lot} |")
    print(f"| خروج پله | با خود سبد (بدون استاپ مستقل) | **استاپ مستقل S** یا خروج سبد، "
          f"هرکدام اول |")
    print(f"| هزینهٔ هر پله | ${cost:.2f} | ${cost:.2f} |")

    print(f"\n## انتخاب استاپ مستقل — فقط روی ماه‌های تمرین ({', '.join(train)})\n")
    print("| استاپ S | پله | نرخ برد | حاشیه | خالص | PF | مجموع ضرر | بدترین | لات | $/لات |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    scored = []
    for s in stops:
        legs = [x["legs"][s] for x in train_legs]
        st = block(legs)
        scored.append((s, st))
        label = "بدون استاپ (با سبد)" if s >= NO_STOP else f"${s:g}"
        print(row(label, st))
    best_s, best_st = max(scored, key=lambda t: t[1]["per_lot"])
    print(f"\n**انتخاب‌شده:** استاپ مستقل "
          f"{'بدون استاپ' if best_s >= NO_STOP else f'${best_s:g}'} — "
          f"{best_st['n']} پله · {best_st['win_rate']:.1f}% · "
          f"{hedge.money(best_st['net'])} · ${best_st['per_lot']:,.2f} به ازای هر لات.")

    print(f"\n### همان جدول استاپ‌ها روی ماه‌های تست (فقط برای خواندن، انتخاب این‌جا نیست)\n")
    print("| استاپ S | پله | نرخ برد | حاشیه | خالص | PF | مجموع ضرر | بدترین | لات | $/لات |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for s_ in stops:
        legs_te = [x["legs"][s_] for x in test_legs]
        label = "بدون استاپ (با سبد)" if s_ >= NO_STOP else f"${s_:g}"
        print(row(label, block(legs_te)))

    print(f"\n## ماه‌به‌ماه — قبل (بدون استاپ) در برابر بعد (استاپ مستقل "
          f"{'—' if best_s >= NO_STOP else f'${best_s:g}'})\n")
    print("| ماه | فاز | مدل | پله | نرخ برد | حاشیه | خالص | PF | مجموع ضرر | بدترین | لات | $/لات |")
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for month in months:
        mine = [x for x in joined if x["month"] == month]
        for label, s in (("قبل", NO_STOP), ("بعد", best_s)):
            st = block([x["legs"][s] for x in mine])
            print(row(f"{month} | {'train' if month in train else '**test**'} | {label}", st))

    print(f"\n### جمع ماه‌های تست — پله‌ها و پورتفوی\n")
    print("| مدل | معامله | نرخ برد | حاشیه | خالص | PF | مجموع ضرر | بدترین | لات | $/لات |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    base = [x for x in baskets if x["month"] in test]
    st_base = block(base)
    before = [x["legs"][NO_STOP] for x in test_legs]
    after = [x["legs"][best_s] for x in test_legs]
    st_before, st_after = block(before), block(after)
    print(row("سبدها تنها (بدون پله)", st_base))
    print(row("پله‌ها — قبل (بدون استاپ)", st_before))
    print(row("پله‌ها — بعد (استاپ مستقل)", st_after))
    combined = base + after
    lots = st_base["lot"] + st_after["lot"]
    st_all = hedge.stats([x["pnl"] for x in combined])
    st_all.update({"lot": round(lots, 2),
                   "per_lot": round(st_all["net"] / lots, 2),
                   "loss": round(-st_all["gross_loss"], 2)})
    print(row("سبدها + پله‌ها (بعد)", st_all))
    stopped = sum(1 for x in after if x["why"] == "stop")
    print(f"\n- از {len(after)} پلهٔ تست، {stopped} پله با استاپ مستقل بسته شد و "
          f"{len(after) - stopped} پله با خود سبد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
