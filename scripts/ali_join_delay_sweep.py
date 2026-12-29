#!/usr/bin/env python3
"""Find the **optimal delay** for the second leg (2 s … 10 min), then check it month by month.

The 10-second rule of section ۳۲.۳۵ was a guess. Here the delay is a parameter:

* for every delay ``Δ`` (2, 5, 10, 20, 30, 45, 60, 90, 120, 180, 300, 600 s) and every
  strength edge ``r*`` (1.2, 1.4, 1.6, 2.0), each basket that is still open at ``t0 + Δ``
  gets the floating result of a second leg opened there and closed with the basket,
* the buckets are the two features known at that instant: agreement of ``avgG`` with the
  basket direction, and ``r = |avgG| / ref``,
* a bucket qualifies when it has ≥ ``--min-train`` samples **in the training months** and
  a win rate ≥ ``--min-prob``; the winner ``(Δ, r*)`` is the one whose qualifying buckets
  give the best average profit per leg **on the training months only**,
* the frozen rule is then run month by month on the unseen months, next to the plain
  basket engine, so the effect of adding the leg is visible per month.

Nothing is dropped: the baskets always trade exactly as the engine says.

    python scripts/ali_join_delay_sweep.py --tick-dir data/xau_1s_2026-06_12/XAUUSD_duka \\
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


def pct(xs: list[bool]) -> float:
    return 100.0 * sum(1 for x in xs if x) / len(xs) if xs else 0.0


def main() -> int:
    ap = argparse.ArgumentParser(description="Sweep the delay of the second leg, test month by month")
    ap.add_argument("--tick-dir", required=True)
    ap.add_argument("--months", nargs="+", required=True)
    ap.add_argument("--train", type=int, default=2)
    ap.add_argument("--deltas", default="2,5,10,20,30,45,60,90,120,180,300,600")
    ap.add_argument("--edges", default="1.2,1.4,1.6,2.0")
    ap.add_argument("--time-stop", type=int, default=2880)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--min-prob", type=float, default=70.0)
    ap.add_argument("--min-train", type=int, default=10)
    ap.add_argument("--recommend", type=int, default=10,
                    help="delay reported month by month as the stable choice")
    ap.add_argument("--edge-fixed", type=float, default=1.4,
                    help="fixed r threshold for the pure delay scan")
    ap.add_argument("--min-legs", type=int, default=15,
                    help="qualifying legs the chosen rule needs on the training months")
    ap.add_argument("--ma2", type=int, default=200)
    ap.add_argument("--g2", type=int, default=4)
    ap.add_argument("--avg", type=int, default=1000)
    ap.add_argument("--slope", type=int, default=100)
    args = ap.parse_args()

    months = list(args.months)
    train, test = months[:args.train], months[args.train:]
    params = {"ma2_n": args.ma2, "g2_n": args.g2, "ga2_w": args.avg,
              "slope_n": args.slope}
    deltas = [int(x) for x in args.deltas.split(",")]
    edges = [float(x) for x in args.edges.split(",")]
    cost = SPREAD * args.lot * OUNCES

    month_data, rows_all = grid.load_months(Path(args.tick_dir), months)
    bars = chart_bars.build_bars(rows_all)
    trades = basket.simulate(bars, {"time_stop": args.time_stop})
    print(f"… {len(trades)} baskets (nothing dropped)", file=sys.stderr)

    baskets: list[dict[str, Any]] = []
    legs: dict[int, list[dict[str, Any]]] = {d: [] for d in deltas}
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
            baskets.append({"month": month, "win": float(trade["pnl"]) > 0,
                            "pnl": float(trade["pnl"]), "lot": float(trade.get("lots") or 0.1)})
            for delta in deltas:
                i1 = bisect_right(ts, int(trade["entry_ts"]) + delta) - 1
                if i1 <= i0 or i1 >= i2:
                    continue
                a1 = float(avg[i1])
                if a1 != a1:
                    continue
                r = abs(a1) / float(ref[i1]) if ref[i1] > 0 else 0.0
                px = float(mid[i1])
                move = d * (float(trade["exit_px"]) - px) * args.lot * OUNCES - cost
                legs[delta].append({"month": month, "agree": 1 if a1 * d > 0 else -1,
                                    "r": r, "pnl": move, "win": move > 0,
                                    "lot": args.lot})

    # ---- (A) delay only: the rule of ۳۲.۳۵ frozen, only the delay moves ---------------
    keep = lambda xs, months_=None: [x for x in xs if months_ is None or x["month"] in months_]
    print(f"\n## اسکن فقط تأخیر (قاعدهٔ ثابت: گرادیان هم‌جهت سبد و r ≥ {args.edge_fixed:g})\n")
    print("| تأخیر | پله 06 | میانگین 06 | پله 07 | میانگین 07 | پلهٔ تست | برد تست | "
          "میانگین تست | خالص تست |")
    print("|---|---|---|---|---|---|---|---|---|")
    delay_only = []
    for delta in deltas:
        tr = [x for x in legs[delta] if x["month"] in train
              and x["agree"] == 1 and x["r"] >= args.edge_fixed]
        te = [x for x in legs[delta] if x["month"] in test
              and x["agree"] == 1 and x["r"] >= args.edge_fixed]
        if not tr or not te:
            continue
        avg_tr = sum(x["pnl"] for x in tr) / len(tr)
        avg_te = sum(x["pnl"] for x in te) / len(te)
        m1 = [x for x in tr if x["month"] == train[0]]
        m2 = [x for x in tr if x["month"] == train[-1]]
        a1 = (sum(x["pnl"] for x in m1) / len(m1)) if m1 else 0.0
        a2 = (sum(x["pnl"] for x in m2) / len(m2)) if m2 else 0.0
        delay_only.append((delta, len(tr), pct([x["win"] for x in tr]), avg_tr,
                           len(te), pct([x["win"] for x in te]), avg_te,
                           sum(x["pnl"] for x in te), a1, a2))
        print(f"| {delta} s | {len(m1)} | {hedge.money(round(a1, 2))} | {len(m2)} | "
              f"{hedge.money(round(a2, 2))} | {len(te)} | "
              f"{pct([x['win'] for x in te]):.0f}% | {hedge.money(round(avg_te, 2))} | "
              f"{hedge.money(round(sum(x['pnl'] for x in te), 2))} |")
    if delay_only:
        best_tr = max(delay_only, key=lambda r: r[3])
        best_te = max(delay_only, key=lambda r: r[6])
        print(f"\n- بهترین روی تمرین: **{best_tr[0]} s** (میانگین "
              f"{hedge.money(round(best_tr[3], 2))}) — و همان تأخیر در تست "
              f"{hedge.money(round(best_tr[6], 2))} بود.")
        print(f"- بهترین روی تست: **{best_te[0]} s** (میانگین "
              f"{hedge.money(round(best_te[6], 2))}).")
        first = max(delay_only, key=lambda r: r[8])
        print(f"- **اعتبارسنجی درون‌تمرینی:** اگر تأخیر را فقط روی {train[0]} انتخاب "
              f"کنیم، برندهٔ آن ماه **{first[0]} s** است؛ همان تأخیر در {train[-1]} "
              f"میانگین {hedge.money(round(first[9], 2))} و در تست "
              f"{hedge.money(round(first[6], 2))} می‌دهد.")

    # ---- the sweep, scored on the training months only -------------------------------
    sweep = []
    for delta in deltas:
        for edge in edges:
            train_legs = [x for x in legs[delta] if x["month"] in train]
            picked = []
            for agree in (1, -1):
                for high in (False, True):
                    bucket = [x for x in train_legs
                              if x["agree"] == agree and (x["r"] >= edge) == high]
                    if len(bucket) < args.min_train:
                        continue
                    if pct([x["win"] for x in bucket]) >= args.min_prob:
                        picked += bucket
            if len(picked) < args.min_legs:
                continue
            sweep.append({"delta": delta, "edge": edge, "n": len(picked),
                          "prob": pct([x["win"] for x in picked]),
                          "avg": sum(x["pnl"] for x in picked) / len(picked),
                          "net": sum(x["pnl"] for x in picked)})
    sweep.sort(key=lambda r: r["avg"], reverse=True)
    if not sweep:
        print("no rule qualified on the training months")
        return 1
    best = sweep[0]

    print(f"\n## اسکن تأخیرِ پلهٔ دوم — فقط روی ماه‌های تمرین ({', '.join(train)})\n")
    print("| تأخیر | آستانهٔ r | پله‌های واجد شرط (تمرین) | احتمال تمرین | میانگین تمرین | خالص تمرین |")
    print("|---|---|---|---|---|---|")
    for row in sweep[:12]:
        print(f"| {row['delta']} s | {row['edge']:g} | {row['n']} | {row['prob']:.0f}% | "
              f"{hedge.money(round(row['avg'], 2))} | {hedge.money(round(row['net'], 2))} |")
    print("\n### همان ۱۰ کاندید برتر، این‌بار روی ماه‌های تست (آیا رتبهٔ تمرین منتقل می‌شود؟)\n")
    print("| رتبهٔ تمرین | تأخیر | آستانهٔ r | میانگین تمرین | پلهٔ تست | برد تست | "
          "میانگین تست | خالص تست |")
    print("|---|---|---|---|---|---|---|---|")
    for i, row in enumerate(sweep[:10], 1):
        d_, e_ = row["delta"], row["edge"]
        test_legs = [x for x in legs[d_] if x["month"] in test]
        # rebuild the same qualifying buckets from the training months
        q = []
        for agree in (1, -1):
            for high in (False, True):
                b = [x for x in legs[d_] if x["month"] in train and x["agree"] == agree
                     and (x["r"] >= e_) == high]
                if len(b) >= args.min_train and pct([x["win"] for x in b]) >= args.min_prob:
                    q.append((agree, high))
        te = [x for x in test_legs
              if any(x["agree"] == a and (x["r"] >= e_) == h for a, h in q)]
        avg_te = (sum(x["pnl"] for x in te) / len(te)) if te else 0.0
        print(f"| {i} | {d_} s | {e_:g} | {hedge.money(round(row['avg'], 2))} | {len(te)} | "
              f"{pct([x['win'] for x in te]):.0f}% | {hedge.money(round(avg_te, 2))} | "
              f"{hedge.money(round(sum(x['pnl'] for x in te), 2))} |")

    print(f"\n**انتخاب‌شده (فقط از تمرین):** تأخیر **{best['delta']} ثانیه** · آستانهٔ "
          f"**r ≥ {best['edge']:g}** · سطل‌های واجد شرط: "
          f"{best['n']} پله با احتمال {best['prob']:.0f}% و میانگین "
          f"{hedge.money(round(best['avg'], 2))}.")

    delta, edge = best["delta"], best["edge"]
    train_legs = [x for x in legs[delta] if x["month"] in train]
    chosen_ids = {(x["month"], id(x)) for x in train_legs}
    buckets = []
    for agree in (1, -1):
        for high in (False, True):
            bucket = [x for x in train_legs
                      if x["agree"] == agree and (x["r"] >= edge) == high]
            if len(bucket) >= args.min_train and pct([x["win"] for x in bucket]) >= args.min_prob:
                buckets.append((agree, high))

    def selected(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for x in items:
            for agree, high in buckets:
                if x["agree"] == agree and (x["r"] >= edge) == high:
                    out.append(x)
                    break
        return out

    names = {(1, True): "هم‌جهت · r بالا", (1, False): "هم‌جهت · r پایین",
             (-1, True): "خلاف · r بالا", (-1, False): "خلاف · r پایین"}
    print(f"\n**سطل‌های واجد شرط:** "
          + " · ".join(names[b] for b in buckets) + f"  ({len(chosen_ids)} پله در تمرین)")

    print(f"\n## ماه‌به‌ماه با تأخیر {delta} ثانیه (ماه‌های تست)\n")
    print("| ماه | فاز | پلهٔ اضافه | برد پله | خالص پله | $/لات پله | سبدها تنها | "
          "سبد + پله | لات کل | $/لات کل |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    pooled_base: list[dict[str, Any]] = []
    pooled_legs: list[dict[str, Any]] = []
    for month in months:
        base = [x for x in baskets if x["month"] == month]
        legs_m = selected([x for x in legs[delta] if x["month"] == month])
        if month in test:
            pooled_base += base
            pooled_legs += legs_m
        b_lot = sum(x["lot"] for x in base)
        l_lot = sum(x["lot"] for x in legs_m)
        net = sum(x["pnl"] for x in base)
        net_all = net + sum(x["pnl"] for x in legs_m)
        print(f"| {month} | {'train' if month in train else '**test**'} | {len(legs_m)} | "
              f"{pct([x['win'] for x in legs_m]):.0f}% | "
              f"{hedge.money(round(sum(x['pnl'] for x in legs_m), 2))} | "
              f"{(sum(x['pnl'] for x in legs_m) / l_lot) if l_lot else 0:,.2f} | "
              f"{hedge.money(round(net, 2))} | {hedge.money(round(net_all, 2))} | "
              f"{b_lot + l_lot:.2f} | {(net_all / (b_lot + l_lot)):,.2f} |")

    b_lot = sum(x["lot"] for x in pooled_base)
    l_lot = sum(x["lot"] for x in pooled_legs)
    b_net = sum(x["pnl"] for x in pooled_base)
    l_net = sum(x["pnl"] for x in pooled_legs)
    if args.recommend and args.recommend != delta:
        rc = args.recommend
        rtrain = [x for x in legs[rc] if x["month"] in train
                  and x["agree"] == 1 and x["r"] >= args.edge_fixed]
        print(f"\n## همان بررسی ماه‌به‌ماه برای تأخیر کوتاه {rc} ثانیه "
              f"(قاعدهٔ ثابت r ≥ {args.edge_fixed:g})\n")
        print("| ماه | فاز | پلهٔ اضافه | برد پله | خالص پله | سبدها تنها | سبد + پله | "
              "لات کل | $/لات کل |")
        print("|---|---|---|---|---|---|---|---|---|")
        for month in months:
            base = [x for x in baskets if x["month"] == month]
            lm = [x for x in legs[rc] if x["month"] == month
                  and x["agree"] == 1 and x["r"] >= args.edge_fixed]
            rb = sum(x["lot"] for x in base)
            rl = sum(x["lot"] for x in lm)
            rnet = sum(x["pnl"] for x in base)
            rnet_all = rnet + sum(x["pnl"] for x in lm)
            print(f"| {month} | {'train' if month in train else '**test**'} | {len(lm)} | "
                  f"{pct([x['win'] for x in lm]):.0f}% | "
                  f"{hedge.money(round(sum(x['pnl'] for x in lm), 2))} | "
                  f"{hedge.money(round(rnet, 2))} | {hedge.money(round(rnet_all, 2))} | "
                  f"{rb + rl:.2f} | {rnet_all / (rb + rl):,.2f} |")
        lt = [x for x in legs[rc] if x["month"] in test
              and x["agree"] == 1 and x["r"] >= args.edge_fixed]
        bt = [x for x in baskets if x["month"] in test]
        nb = sum(x["pnl"] for x in bt)
        nl = sum(x["pnl"] for x in lt)
        lb = sum(x["lot"] for x in bt)
        ll = sum(x["lot"] for x in lt)
        st = hedge.stats([x["pnl"] for x in lt])
        print(f"\n- پله‌های {rc}s در تست: {len(lt)} · برد {pct([x['win'] for x in lt]):.0f}% · "
              f"خالص {hedge.money(round(nl, 2))} · PF {hedge.pf_text(st['pf'])} · "
              f"بدترین {hedge.money(st['worst'])} · ${nl / ll:,.2f} به ازای هر لات")
        print(f"- جمع تست با این تأخیر: {hedge.money(round(nb + nl, 2))} · "
              f"{lb + ll:.2f} لات · ${(nb + nl) / (lb + ll):,.2f} به ازای هر لات "
              f"(سبدها تنها: {hedge.money(round(nb, 2))} · ${nb / lb:,.2f})")

    print(f"\n### جمع ماه‌های تست\n")
    print("| مدل | معامله | نرخ برد | خالص | لات کل | $/لات |")
    print("|---|---|---|---|---|---|")
    print(f"| سبدها تنها | {len(pooled_base)} | {pct([x['win'] for x in pooled_base]):.1f}% | "
          f"{hedge.money(round(b_net, 2))} | {b_lot:.2f} | ${b_net / b_lot:,.2f} |")
    print(f"| پله‌های اضافه ({delta}s) | {len(pooled_legs)} | "
          f"{pct([x['win'] for x in pooled_legs]):.1f}% | {hedge.money(round(l_net, 2))} | "
          f"{l_lot:.2f} | ${(l_net / l_lot) if l_lot else 0:,.2f} |")
    print(f"| سبدها + پله‌ها | {len(pooled_base) + len(pooled_legs)} | "
          f"{pct([x['win'] for x in pooled_base + pooled_legs]):.1f}% | "
          f"{hedge.money(round(b_net + l_net, 2))} | {b_lot + l_lot:.2f} | "
          f"${(b_net + l_net) / (b_lot + l_lot):,.2f} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
