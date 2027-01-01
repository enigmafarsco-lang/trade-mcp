#!/usr/bin/env python3
"""بهینه‌سازی سبد M1 (نسخهٔ ۲) — تریگر M1 + سبد نزولی + سیاست بستن.

اهداف کاربر:
  ۱) تریگر شروع معامله از کندل M1 (نه بستهٔ M2)
  ۲) سبد چندورودی در هر روند با شرایط نزولی (هر ورود سخت‌تر)
  ۳) سیاست بستن: همه با هم (پیش‌فرض) و استثنای «آخرین معامله» (زوج دم)
  ۴) هدف: سود موتور/سبد **بدون** زوج دم، و کاهش ضرر شناور

جست‌وجو روی ۴ ماه IS (خرداد..شهریور)، ارزیابی نهایی روی ۳ ماه OOS (مهر..آذر).
"""
from __future__ import annotations

import argparse
import copy
import itertools
import json
import pathlib
import sys
import time

ROOT = pathlib.Path("/tmp/optz/unz/trade-mcp")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import engine_eval as E  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402
from trade_mcp import scalp_m1_basket as MB  # noqa: E402

IS_MONTHS = ["khordad", "tir", "mordad", "shahrivar"]
OOS_MONTHS = ["mehr", "aban", "azar"]

# کشبار: هر ماه یک بار بارگذاری شود
_CACHE: dict[str, tuple] = {}


def month_pack(m: str):
    """(ticks, m2, opts) یک ماه — بارگذاری تنبل."""
    if m not in _CACHE:
        ticks = E.month_ticks(m)
        o = sm.parse_opts(E.payload_for({"seconds": 120, "trigger_tf": "m2"}))
        m2 = sm.build_bars(ticks, o.seconds)
        _CACHE[m] = (ticks, m2, o)
    return _CACHE[m]


def ev(over: dict, months: list[str]) -> dict:
    """اجرای یک کانفیگ روی چند ماه؛ خروجی aggregate + per_month."""
    per = {}
    agg = {"net": 0.0, "trades": 0, "wins": 0, "losses": 0, "gp": 0.0, "gl": 0.0,
           "days": 0, "baskets": 0}
    for m in months:
        ticks, m2, o = month_pack(m)
        bo = MB.parse_m1_basket(over)
        r = MB.run_m1_basket(m2, o, bo, ticks=ticks)
        s = r["summary"]
        per[m] = s
        agg["net"] += s["net_usd"]
        agg["trades"] += s["trades"]
        agg["wins"] += s["wins"]
        agg["losses"] += s["losses"]
        agg["gp"] += s["gross_profit"]
        agg["gl"] += s["gross_loss"]
        agg["days"] += s["days"]
        agg["baskets"] += s["baskets"]
    agg["net"] = round(agg["net"], 2)
    agg["pf"] = round(agg["gp"] / agg["gl"], 3) if agg["gl"] > 0 else None
    agg["win_rate"] = round(100 * agg["wins"] / agg["trades"], 2) if agg["trades"] else 0.0
    return {"agg": agg, "per_month": per}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["eval", "search", "validate"])
    ap.add_argument("--payload")
    ap.add_argument("--months", nargs="*", default=IS_MONTHS)
    ap.add_argument("--out")
    ap.add_argument("--grid", default="quick")
    a = ap.parse_args()

    if a.cmd == "eval":
        over = json.loads(pathlib.Path(a.payload).read_text(encoding="utf-8")) if a.payload else {}
        over = over.get("payload", over)
        r = ev(over, a.months)
        print(json.dumps(r, ensure_ascii=False, indent=1))
        if a.out:
            pathlib.Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0

    if a.cmd == "search":
        base = {
            "use_h1": True, "m1_gap_abs": 0.6, "arm_thr": 0.6,
            "max_legs": 4, "exit_modes": ["colour"],
            "m1_ema_fast": 10, "m1_ema_slow": 20,
            "step_bars": [1, 2, 3, 4],
            "arm_mult": [1.0, 1.25, 1.6, 2.0],
            "step_gap_atr": [0.0, 0.3, 0.6, 1.0],
        }
        if a.payload:
            base = json.loads(pathlib.Path(a.payload).read_text(encoding="utf-8"))
            base = base.get("payload", base)
        fam = [
            ("m1_ema_fast", [5, 8, 10, 14]),
            ("m1_ema_slow", [15, 20, 30, 40]),
            ("m1_gap_abs", [0.0, 0.3, 0.6, 1.0, 1.5]),
            ("arm_thr", [0.0, 0.3, 0.6, 1.0, 1.5]),
            ("use_h1", [True, False]),
            ("h1_ema", [10, 21, 50]),
            ("h1_slope_bars", [3, 10, 31]),
            ("use_ma_gate", [True, False]),
            ("use_clear_bars", [0, 1, 2]),
            ("m1_clear_bars", [0, 1, 2]),
            ("max_legs", [2, 3, 4, 5]),
            ("exit_modes", [["colour"], ["ema_grad1_flip"], ["ema_grad2_flip"],
                            ["colour", "ema_grad1_flip"]]),
            ("tail_pair_keep_last", [True, False]),
            ("sl_atr", [4.0, 6.0, 8.4, 12.0]),
        ]
        cur = dict(base)
        best = ev(cur, a.months)
        print(f"START net={best['agg']['net']:,.0f} tr={best['agg']['trades']} "
              f"days={best['agg']['days']}", flush=True)
        for rnd in range(2):
            for k, vals in fam:
                for v in vals:
                    if cur.get(k) == v:
                        continue
                    t = dict(cur); t[k] = v
                    try:
                        sm.parse_opts(E.payload_for({"trigger_tf": "m2"}))
                        MB.parse_m1_basket(t)
                    except (ValueError, TypeError):
                        continue
                    r = ev(t, a.months)
                    a_agg = r["agg"]
                    if a_agg["net"] > best["agg"]["net"] and a_agg["trades"] >= 200:
                        cur, best = t, r
                        print(f"  r{rnd} {k}={v!r} ⇒ net={best['agg']['net']:,.0f} "
                              f"tr={best['agg']['trades']} pf={best['agg']['pf']} "
                              f"days={best['agg']['days']}", flush=True)
            print(f"ROUND {rnd}: net={best['agg']['net']:,.0f} tr={best['agg']['trades']} "
                  f"pf={best['agg']['pf']}", flush=True)
            pathlib.Path("/tmp/optz/g2/m1_cur.json").write_text(
                json.dumps({"payload": cur}, ensure_ascii=False), encoding="utf-8")
        oos = ev(cur, OOS_MONTHS)
        all7 = ev(cur, E.MONTH_NAMES)
        print("OOS:", json.dumps(oos["agg"], ensure_ascii=False))
        print("ALL7:", json.dumps(all7["agg"], ensure_ascii=False))
        print("FINAL:", json.dumps(cur, ensure_ascii=False))
        return 0

    if a.cmd == "validate":
        over = json.loads(pathlib.Path(a.payload).read_text(encoding="utf-8"))
        over = over.get("payload", over)
        for tag, ms in (("IS", IS_MONTHS), ("OOS", OOS_MONTHS), ("ALL7", E.MONTH_NAMES)):
            r = ev(over, ms)
            print(tag, json.dumps(r["agg"], ensure_ascii=False), flush=True)
            print("  per-month:", {k: round(v["net_usd"], 0) for k, v in r["per_month"].items()},
                  flush=True)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
