#!/usr/bin/env python3
"""جدول مقایسهٔ واحد (R33) — همهٔ حالت‌ها با یک موتور و یک دیتاست، هفت ماه + IS/OOS.

خروجی: /tmp/basket_compare.json  (و چاپ جدول مارک‌داون فارسی روی stdout)

  python3 scripts/scalp_basket_compare.py
"""
from __future__ import annotations

import json
import pickle
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from trade_mcp import scalp_motor as sm   # noqa: E402
from trade_mcp import scalp_basket as sb  # noqa: E402

MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
IS_M = MONTHS[:4]
OFF = dict(close_on_avg_drop=False, close_on_last_negative=False)


def configs() -> list[tuple[str, dict]]:
    L: list[tuple[str, dict]] = [
        ("سبد: یک لایه ۰.۰۱ (خروج رنگ)", dict(b=sb.BasketOpts(lots=(0.01,), max_legs=1, **OFF))),
    ]
    for g in (0.3, 0.5, 0.75, 1.0, 2.0):
        L.append((f"سبد: یک لایه ۰.۰۱ + گارد {g:g}$",
                  dict(b=sb.BasketOpts(lots=(0.01,), max_legs=1, slope_guard=g, **OFF))))
    L.append(("سبد: نردبان ۰.۰۷/۰.۶/۰.۰۵ (خروج رنگ)",
              dict(b=sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6, **OFF))))
    for g in (0.75, 1.0, 2.0):
        L.append((f"سبد: نردبان ۰.۰۷/۰.۶/۰.۰۵ + گارد {g:g}$",
                  dict(b=sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6,
                                       slope_guard=g, **OFF))))
    L.append(("سبد: نردبان سه‌لایه (۰.۷۲ لات کل)",
              dict(b=sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=3, **OFF))))
    for g in (0.0, 0.75):
        L.append((f"سبد: سه لایه ۰.۱ (کل ۰.۳ لات) + گارد {g:g}$",
                  dict(b=sb.BasketOpts(lots=(0.1, 0.1, 0.1), add_every=2, max_legs=3,
                                       slope_guard=g, **OFF))))
    L.append(("سبد: راه‌کار ۱ (افت میانگین) یک لایه ۰.۰۱",
              dict(b=sb.BasketOpts(lots=(0.01,), max_legs=4, slope_guard=0.0))))
    L.append(("سبد: راه‌کار ۱ + نردبان ۰.۰۷/۰.۶/۰.۰۵",
              dict(b=sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6, slope_guard=0.0))))
    L.append(("سبد: راه‌کار ۱ + ۲ + نردبان (پیش‌فرض اپ)",
              dict(b=sb.BasketOpts(lots=(0.07, 0.6, 0.05), add_every=2, max_legs=6, slope_guard=1.0))))
    return L


def main() -> int:
    base = json.loads(Path("/tmp/arena-coding-uploads/set1.json").read_text())["scalp"]
    data = {}
    for m in MONTHS:
        ticks = pickle.loads(Path(f"/tmp/ticks_{m}.pkl").read_bytes())
        bars = sm.build_bars(ticks, int(base.get("seconds", 120)))
        o = sm.parse_opts({**base, "lot": 0.01})
        run = sm.run_scalp(bars, o, None, None, None)
        s = sm.summarize(run["trades"])
        data[m] = (bars, o, run, s, sum(t["spread_paid"] for t in run["trades"]))
        print(f"[data] {m} · تک‌معامله {s['net_points']:+.2f}$ · {s['trades']} معامله", flush=True)

    rows = []
    # ردیف‌های موتور اصلی (خارج از موتور سبد، برای مرجع)
    for name, extra in (("موتور اصلی: تک‌معامله ۰.۰۱ لات", {}),
                        ("موتور اصلی: تک‌معامله + هدف ۳$", {"tp_usd": 3})):
        per = {}
        for m in MONTHS:
            bars, o, run, s, sp = data[m]
            if extra:
                o2 = sm.parse_opts({**base, "lot": 0.01, **extra})
                r2 = sm.run_scalp(bars, o2, None, None, None)
                s2 = sm.summarize(r2["trades"])
                per[m] = {"net": s2["net_points"], "trades": s2["trades"],
                          "spread": sum(t["spread_paid"] for t in r2["trades"])}
            else:
                per[m] = {"net": s["net_points"], "trades": s["trades"], "spread": sp}
        is_n = round(sum(per[m]["net"] for m in IS_M), 2)
        oos_n = round(sum(per[m]["net"] for m in MONTHS if m not in IS_M), 2)
        rows.append({"label": name, "engine": "main",
                     "is": is_n, "oos": oos_n, "total": round(is_n + oos_n, 2),
                     "gross": round(sum(per[m]["net"] + per[m]["spread"] for m in MONTHS), 2),
                     "spread": round(sum(per[m]["spread"] for m in MONTHS), 2),
                     "baskets": sum(per[m]["trades"] for m in MONTHS),
                     "legs": sum(per[m]["trades"] for m in MONTHS),
                     "avg_legs": 1.0, "avg_bars": None, "wins": None, "losses": None, "pf": None,
                     "per_month": {m: round(per[m]["net"], 2) for m in MONTHS}})
        print(f"[main] {name}: IS {is_n:+.2f} OOS {oos_n:+.2f}", flush=True)

    for name, cfg in configs():
        per = {}
        for m in MONTHS:
            bars, o, run, _, _ = data[m]
            s = sb.basket_summary(sb.run_basket(bars, o, cfg["b"], run=run))
            per[m] = s
        is_n = round(sum(per[m]["net_usd"] for m in IS_M), 2)
        oos_n = round(sum(per[m]["net_usd"] for m in MONTHS if m not in IS_M), 2)
        rows.append({"label": name, "engine": "basket",
                     "is": is_n, "oos": oos_n, "total": round(is_n + oos_n, 2),
                     "gross": round(sum(per[m]["gross_usd"] for m in MONTHS), 2),
                     "spread": round(sum(per[m]["spread_usd"] for m in MONTHS), 2),
                     "baskets": sum(per[m]["baskets"] for m in MONTHS),
                     "legs": sum(per[m]["legs"] for m in MONTHS),
                     "avg_legs": round(sum(per[m]["legs"] for m in MONTHS)
                                       / max(1, sum(per[m]["baskets"] for m in MONTHS)), 2),
                     "avg_bars": round(sum(per[m]["avg_bars"] for m in MONTHS) / len(MONTHS), 1),
                     "wins": sum(per[m]["wins"] for m in MONTHS),
                     "losses": sum(per[m]["losses"] for m in MONTHS),
                     "pf": round(sum(per[m]["gross_win"] for m in MONTHS)
                                 / max(1e-9, sum(per[m]["gross_loss"] for m in MONTHS)), 3),
                     "per_month": {m: per[m]["net_usd"] for m in MONTHS}})
        print(f"[basket] {name}: IS {is_n:+.2f} OOS {oos_n:+.2f} کل {is_n+oos_n:+.2f}", flush=True)

    out = {"months": MONTHS, "is_months": IS_M, "rows": rows}
    Path("/tmp/basket_compare.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"\nwrote /tmp/basket_compare.json ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
