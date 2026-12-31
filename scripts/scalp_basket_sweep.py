#!/usr/bin/env python3
"""پویش «سبد مقیاس‌پذیر» — راه‌کار ۱ (افت میانگین سود) و راه‌کار ۲ (گارد شیب EMA)

انتخاب روی IS = ۰۶–۰۹، داوری روی OOS = ۱۰–۱۲ (همان قاعدهٔ ضدِاورفیت دورهای قبل).

اجرا:
  python3 scripts/scalp_basket_sweep.py --out /tmp/basket.json
  python3 scripts/scalp_basket_sweep.py --months 2026-07 --out /tmp/basket_july.json
"""
from __future__ import annotations

import argparse
import json
import pickle
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm          # noqa: E402
from trade_mcp import scalp_basket as sb         # noqa: E402

MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
IS_MONTHS = MONTHS[:4]


def settings() -> dict:
    for cand in (Path("/tmp/arena-coding-uploads/set1.json"), ROOT.parent / "trade-mcp" / "set1.json"):
        if cand.exists():
            return json.loads(cand.read_text())["scalp"]
    raise SystemExit("set1.json not found")


def configs() -> list[tuple[str, sb.BasketOpts]]:
    """سه خانواده، همه با موتور یکی: تک‌لایهٔ مبنا، نردبان کاربر، و قاعده‌های راه‌کار ۱."""
    OFF = dict(close_on_avg_drop=False, close_on_last_negative=False)
    out: list[tuple[str, sb.BasketOpts]] = [
        ("مبنا: یک لایه ۰.۰۱ (خروج رنگ)", sb.BasketOpts(lots=(0.01,), max_legs=1, **OFF)),
    ]
    # راه‌کار ۲: گارد شیب، بدون هیچ لایهٔ اضافه
    for g in (0.3, 0.75, 1.0, 2.0):
        out.append((f"گارد شیب {g} · یک لایه ۰.۰۱",
                    sb.BasketOpts(lots=(0.01,), max_legs=1, slope_guard=g, **OFF)))
    # نردبانِ خودِ کاربر با خروج رنگ/گارد
    out.append(("نردبان ۰.۰۷/۰.۶/۰.۰۵ (خروج رنگ)",
                sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6, **OFF)))
    for g in (0.75, 1.0, 2.0):
        out.append((f"نردبان ۰.۰۷/۰.۶/۰.۰۵ + گارد {g}",
                    sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6,
                                  slope_guard=g, **OFF)))
    out.append(("نردبان سه‌لایه ۰.۰۷/۰.۶/۰.۰۵ (خروج رنگ)",
                sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=3, **OFF)))
    # راه‌کار ۱ خالص: قاعدهٔ «افت میانگین سود» و «آخرین لایهٔ منفی»
    out.append(("راه‌کار ۱ · یک لایه ۰.۰۱",
                sb.BasketOpts(lots=(0.01,), max_legs=4, slope_guard=0.0)))
    out.append(("راه‌کار ۱ · نردبان ۰.۰۷/۰.۶/۰.۰۵",
                sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6, slope_guard=0.0)))
    out.append(("راه‌کار ۱ + ۲ · نردبان ۰.۰۷/۰.۶/۰.۰۵ (پیش‌فرض)",
                sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6, slope_guard=1.0)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--out", default="/tmp/basket.json")
    args = ap.parse_args()
    months = args.months or MONTHS
    base = settings()
    data = {}
    for m in months:
        cache = Path(f"/tmp/ticks_{m}.pkl")
        if not cache.exists():
            raise SystemExit(f"missing {cache}")
        ticks = pickle.loads(cache.read_bytes())
        bars = sm.build_bars(ticks, int(base.get("seconds", 120)))
        o = sm.parse_opts({**base, "lot": 0.01})
        run = sm.run_scalp(bars, o, None, None, None)
        data[m] = (bars, o, run, sm.summarize(run["trades"]))
        print(f"[data] {m}: {len(bars):,} کندل · تک‌معامله {data[m][3]['net_points']:+.2f}$",
              flush=True)

    rows = []
    single = {m: data[m][3]["net_points"] for m in months}
    for label, bopts in configs():
        per = {}
        for m in months:
            bars, o, run, _ = data[m]
            r = sb.run_basket(bars, o, bopts, run=run)
            per[m] = sb.basket_summary(r)
        is_net = round(sum(per[m]["net_usd"] for m in months if m in IS_MONTHS), 2)
        oos_net = round(sum(per[m]["net_usd"] for m in months if m not in IS_MONTHS), 2)
        row = {"label": label, "is": is_net, "oos": oos_net, "total": round(is_net + oos_net, 2),
               "baskets": sum(per[m]["baskets"] for m in months),
               "legs": sum(per[m]["legs"] for m in months),
               "pf": per[months[0]]["pf"],
               "spread_usd": round(sum(per[m]["spread_usd"] for m in months), 2),
               "gross_usd": round(sum(per[m]["gross_usd"] for m in months), 2),
               "avg_bars": round(sum(per[m]["avg_bars"] for m in months) / len(months), 1),
               "per_month": {m: per[m]["net_usd"] for m in months},
               "by_reason": {m: per[m]["by_reason"] for m in months}}
        rows.append(row)
        print(json.dumps({k: row[k] for k in ("label", "is", "oos", "total", "baskets", "legs",
                                              "spread_usd", "gross_usd")},
                         ensure_ascii=False), flush=True)

    single_is = round(sum(single[m] for m in months if m in IS_MONTHS), 2)
    single_oos = round(sum(single[m] for m in months if m not in IS_MONTHS), 2)
    out = {"months": months, "is": IS_MONTHS,
           "single": {"is": single_is, "oos": single_oos, "total": round(single_is + single_oos, 2),
                      "per_month": single},
           "rows": rows}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"\nتک‌معامله (مبنا): IS {single_is:+.2f} · OOS {single_oos:+.2f} · کل {single_is+single_oos:+.2f}")
    best = max(rows, key=lambda r: r["total"])
    print(f"بهترین سبد: {best['label']} · IS {best['is']:+.2f} · OOS {best['oos']:+.2f} · کل {best['total']:+.2f}")
    print(f"wrote {args.out} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
