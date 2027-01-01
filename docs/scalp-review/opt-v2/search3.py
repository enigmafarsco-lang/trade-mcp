#!/usr/bin/env python3
"""جست‌وجوی مقید و کوچک: موتور تنها، ثانیه=۳۰ و rr=۱٫۰ (برای حفظ تعداد معاملات)."""
from __future__ import annotations
import copy, json, pathlib, sys, time

ROOT = pathlib.Path("/tmp/optz/unz/trade-mcp")
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
import engine_eval as E  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402

MIN_DAYS = 0.8 * 90  # 72: ۸۰٪ روزهای ۴ ماه IS در ستینگ شروع (sec30,rr1,opl)

FAM = [
    ("sl_atr", [3.0, 4.0, 6.0, 8.4, 12.0]),
    ("gap_abs", [0.1, 0.2, 0.4, 0.6, 1.0]),
    ("gap_atr", [0.0, 0.2, 0.4]),
    ("min_gap_abs", [0.0, 0.2, 0.5]),
    ("clear_bars", [0, 1, 2, 4]),
    ("cross_lookback", [0, 2, 6]),
    ("ema_fast", [4, 5, 8, 10]),
    ("ema_slow", [15, 20, 25]),
    ("tangle_atr", [0.0, 0.1, 0.3]),
    ("tangle_lookback", [4, 7, 12]),
    ("ma1_filter", [True, False]),
    ("ma1_slope_bars", [1, 4, 10]),
    ("h1_filter", [True, False]),
    ("h1_ema", [10, 21, 50]),
    ("h1_slope_bars", [5, 10, 31]),
    ("gap_avg_bars", [5, 12]),
    ("gap_above_avg", [True, False]),
    ("one_per_leg", [True, False]),
    ("colour_min_atr", [0.0, 0.05]),
    ("max_dist_abs", [0.0, 1.0]),
]


def run(p):
    try:
        sm.parse_opts(p)
    except ValueError:
        return None
    return E.evaluate(p, E.IS_MONTHS)["agg"]


def main():
    cur = E.payload_for({"seconds": 30, "rr": 1.0, "one_per_leg": True})
    best = run(cur)
    print("START", json.dumps({k: cur[k] for k in ("seconds", "rr", "one_per_leg")}),
          "net", best["net"], "days", best["days"], "tr", best["trades"], flush=True)
    for rnd in range(2):
        for key, vals in FAM:
            ch = None
            for v in vals:
                if cur[key] == v:
                    continue
                t = copy.deepcopy(cur); t[key] = v
                a = run(t)
                if a is None or a["days"] < MIN_DAYS:
                    continue
                if a["net"] > best["net"]:
                    cur, best, ch = t, a, (key, v, a)
            if ch:
                print(f"  r{rnd} {ch[0]}={ch[1]} ⇒ net={best['net']:,.0f} tr={best['trades']} "
                      f"pf={best['pf']} days={best['days']}", flush=True)
        print(f"ROUND {rnd}: net={best['net']:,.0f} tr={best['trades']} pf={best['pf']} "
              f"days={best['days']}", flush=True)
        pathlib.Path("/tmp/optz/g2/cur_b.json").write_text(
            json.dumps({"payload": cur}, ensure_ascii=False), encoding="utf-8")
    a7 = E.evaluate(cur, E.MONTH_NAMES)["agg"]
    print("7-MONTH:", json.dumps(a7, ensure_ascii=False), flush=True)
    print("OVERRIDES:", json.dumps({k: cur[k] for k in cur if cur[k] != E.BASE.get(k)},
                                   ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
