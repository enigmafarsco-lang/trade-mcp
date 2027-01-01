#!/usr/bin/env python3
"""R55 — چگالی ورود تابع سن روند: جدول کامل ماه‌به‌ماه با همهٔ ستون‌های گزارش.

ستون‌ها (ملاک: روز بسته‌شدن معامله): ماه | معامله | برد/باخت | نرخ برد٪ | سود ناخالص |
ضرر ناخالص | خالص$ | PF | میانگین R | MDD | بهترین روز | بدترین روز | روز معاملاتی.
«میانگین R» همان قرارداد جدول‌های قبلی است: خالص$ تقسیم بر تعداد معامله (دلار بر معامله).
MDD = بیشترین افت منحنی سود انباشته بر حسب دلار، به ترتیب زمان بسته‌شدن لگ‌ها.

اجرا:
    ENGINE_ROOT=/path/to/trade-mcp python3 run_b5_metrics.py '<json over>' [month]

هر (کانفیگ × ماه) در یک پردازش جدا اجرا می‌شود تا حافظه آزاد بماند.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

MONTHS = ["khordad", "tir", "mordad", "shahrivar", "mehr", "aban", "azar"]
IS = MONTHS[:4]
OOS = MONTHS[4:]

BASE_OVER = {
    "leg_rules": ["colour"] * 6, "arm_lo": 0.6, "m1_tangle_atr": 0.3,
    "max_basket_bars": 20, "max_legs": 6, "gap_bars": [1, 3, 6, 9, 12],
    "lots": [0.02] * 6,
}

_WORKER = r'''
import json, sys
ENGINE = sys.argv[3]
sys.path.insert(0, ENGINE + "/src"); sys.path.insert(0, ENGINE + "/scripts")
import engine_eval as E
from trade_mcp import scalp_motor as sm
import importlib
MOD = sys.argv[4]
B = importlib.import_module("trade_mcp." + MOD)
job = json.loads(sys.argv[1]); month = sys.argv[2]
ticks = E.month_ticks(month)
m2 = sm.build_bars(ticks, 120)
o = sm.parse_opts(E.payload_for({}))
res = B.run_b3(m2, o, B.parse_b3(job["over"]), ticks=ticks)
legs = res["legs"]
print("RESULT " + json.dumps({
    "month": month, "summary": res["summary"], "legs": legs,
}, ensure_ascii=False))
'''


def one(over: dict, month: str, module: str = "scalp_m1_basket5",
        engine: str | None = None) -> dict:
    engine = engine or os.environ.get("ENGINE_ROOT", "/tmp/rt/engine")
    job = {"over": {**BASE_OVER, **over}}
    p = subprocess.run([sys.executable, "-c", _WORKER, json.dumps(job), month,
                        engine, module],
                       capture_output=True, text=True, timeout=900)
    for ln in p.stdout.splitlines():
        if ln.startswith("RESULT "):
            return metrics(json.loads(ln[7:]))
    raise RuntimeError(p.stdout[-1500:] + p.stderr[-1500:])


def metrics(raw: dict) -> dict:
    """از legs خام، همهٔ ستون‌های گزارش را می‌سازد."""
    legs = raw["legs"]
    s = raw["summary"]
    by_exit = sorted(legs, key=lambda x: (x["exit_ts"], x["leg_index"]))
    cum = peak = dd = 0.0
    for x in by_exit:
        cum += x["usd"]
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    day: dict[int, float] = {}
    for x in by_exit:
        d = int(x["exit_ts"] // 86400)
        day[d] = day.get(d, 0.0) + x["usd"]
    usd = [x["usd"] for x in legs]
    nt = [x for x in legs if not x["tail_pair_last"]]
    return {
        "month": raw["month"],
        "trades": s["trades"], "wins": s["wins"], "losses": s["losses"],
        "win_rate": s["win_rate"], "gross_profit": s["gross_profit"],
        "gross_loss": s["gross_loss"], "net": s["net_usd"],
        "pf": s["profit_factor"], "avg_r": round(s["net_usd"] / s["trades"], 2),
        "mdd": round(dd, 2),
        "best": round(max(usd), 2) if usd else 0.0,
        "worst": round(min(usd), 2) if usd else 0.0,
        "best_day": round(max(day.values()), 2) if day else 0.0,
        "worst_day": round(min(day.values()), 2) if day else 0.0,
        "days": len(day),
        "baskets": s["baskets"], "lpb": s["avg_legs_per_basket"],
        "tail_legs": s["tail_pair_legs"],
        "open_end": sum(1 for x in legs if x["reason"] == "open_end"),
        "tail_free": {"trades": len(nt), "net": round(sum(x["usd"] for x in nt), 2)},
    }


def all_months(over: dict, months=None, module: str = "scalp_m1_basket5",
               workers: int = 2) -> dict[str, dict]:
    months = months or MONTHS
    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, over, m, module) for m in months]
        for f in futs:
            r = f.result()
            out[r["month"]] = r
    return out


def total(res: dict[str, dict]) -> dict:
    tr = sum(res[m]["trades"] for m in res)
    gp = sum(res[m]["gross_profit"] for m in res)
    gl = sum(res[m]["gross_loss"] for m in res)
    net = sum(res[m]["net"] for m in res)
    return {"trades": tr, "net": round(net, 2), "gp": round(gp, 2),
            "gl": round(gl, 2), "pf": round(gp / gl, 3) if gl else None,
            "avg_r": round(net / tr, 2) if tr else 0.0,
            "days": sum(res[m]["days"] for m in res),
            "tail_free_net": round(sum(res[m]["tail_free"]["net"] for m in res), 2)}


def report(res: dict[str, dict]) -> str:
    head = ("| ماه | معامله | برد/باخت | نرخ برد٪ | سود ناخالص | ضرر ناخالص | خالص$ | "
            "PF | میانگین R | MDD | بهترین | بدترین | روز معاملاتی |")
    lines = [head, "|" + "---|" * 13]
    for m in MONTHS:
        if m not in res:
            continue
        r = res[m]
        lines.append(
            f"| {m} | {r['trades']} | {r['wins']}/{r['losses']} | {r['win_rate']:.1f} | "
            f"{r['gross_profit']:,.0f} | {r['gross_loss']:,.0f} | {r['net']:,.0f} | "
            f"{r['pf']:.3f} | {r['avg_r']:.2f} | {r['mdd']:,.0f} | "
            f"{r['best']:,.0f} | {r['worst']:,.0f} | {r['days']} |")
    t = total(res)
    lines.append(f"| **جمع** | **{t['trades']}** | | | {t['gp']:,.0f} | {t['gl']:,.0f} | "
                 f"**{t['net']:,.0f}** | {t['pf']:.3f} | {t['avg_r']:.2f} | | | | "
                 f"**{t['days']}** |")
    return "\n".join(lines)


if __name__ == "__main__":
    over = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    mod = os.environ.get("MODULE", "scalp_m1_basket5")
    if len(sys.argv) > 2:
        print(json.dumps(one(over, sys.argv[2], mod), ensure_ascii=False))
    else:
        res = all_months(over, module=mod)
        print(report(res))
        print(json.dumps({"total": total(res),
                          "is": round(sum(res[m]["net"] for m in IS), 2),
                          "oos": round(sum(res[m]["net"] for m in OOS), 2),
                          "open_end": sum(res[m]["open_end"] for m in res)},
                         ensure_ascii=False))
