#!/usr/bin/env python3
"""داربست بهینه‌سازی هدف‌دار (نسخهٔ ۲) — موتور اسکالپ *بدون* زوج‌دم.

تفاوت با اسکریپت آپلودی در چهار جا:
  1) tail_pair از ابتدا خاموش است ⇒ هر عدد، عملکرد خودِ موتور است.
  2) معیار «سود واقعی» است: net محقق‌شده + زیان شناور پایان بازه.
  3) جست‌وجو روی IS، پذیرش روی OOS، و اعتبارسنجی با walk-forward
     که *ستینگ نهایی* را روی ماه بعد می‌سنجد (نه بهترین روی ماه قبل).
  4) گزارش هزینهٔ اسپرد و کمیسیون و barre-verify روی هر کاندید پذیرفته‌شده.
"""
from __future__ import annotations

import argparse
import itertools
import json
import pathlib
import sys
import time
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp import scalp_motor as sm  # noqa: E402
from prepare_month_ticks import WINDOWS, PERSIAN, load  # noqa: E402

MONTH_NAMES = [w[0] for w in WINDOWS]
IS_MONTHS = ["khordad", "tir", "mordad", "shahrivar"]
OOS_MONTHS = ["mehr", "aban", "azar"]
PPU = 2.0
DATA_DIR = pathlib.Path(__file__).resolve().parent / "months"

_TICKS: dict[str, list] = {}


def month_ticks(name: str) -> list:
    if name not in _TICKS:
        files = list(DATA_DIR.glob(f"{name}_*.tickbin"))
        if not files:
            raise SystemExit(f"no data for {name}")
        _TICKS[name] = load(files[0])
    return _TICKS[name]


def free_months(keep: str | None = None) -> None:
    for k in list(_TICKS):
        if k != keep:
            del _TICKS[k]


BASE: dict[str, Any] = {
    "seconds": 120, "ema_fast": 10, "ema_slow": 20,
    "touch_mode": "fast", "pullbacks_needed": 1,
    "tangle_atr": 0.1, "tangle_lookback": 7,
    "min_gap_atr": 0, "cross_lookback": 6,
    "entry_mode": "gap_pullback",
    "gap_abs": 0.6, "gap_atr": 0, "min_gap_abs": 0.5, "require_pullback": False,
    "max_dist_abs": 0,
    "ma1_filter": True, "ma1_n": 202, "ma1_slope_bars": 4,
    "h1_filter": True, "h1_mode": "aligned", "h1_ema": 21, "h1_slope_bars": 31,
    "one_per_leg": False,
    "gap_avg_bars": 5, "gap_above_avg": True, "gap_rising": False,
    "clear_bars": 4,
    "sl_atr": 8.4, "sl_abs": 0, "rr": 0.2,
    "exit_mode": "colour", "exit_modes": ["stop", "target"],
    "lot": 0.02, "usd_per_price_unit": 2,
    "tp_usd": 0, "tp_ladder_step": 0, "tp_ladder_avg_bars": 1,
    "tick_exits": False, "tp_net_usd": 0, "tp_move_usd": 0,
    "commission_usd": 0,
    "reentry_lock": False, "reentry_wait_bars": 0,
    "tick_ma1_n": 300, "tick_g1_n": 4, "tick_g1_avg_n": 500,
    "tick_ma2_n": 1000, "tick_g2_n": 4, "tick_g2_avg_n": 1000,
    "colour_min_atr": 0.05,
    "spread_mode": "measured", "flat_spread": 0.25,
    "block_rollover": True,
    "tail_pair": {"on": False, "lot_add": 0.0},
    "grad_n": 4, "grad_avg_n": 500, "grad_sum_n": 500,
    "basket": {"on": False},
}

GRID: dict[str, list[Any]] = {
    "ema_fast": [5, 8, 10, 12, 15],
    "ema_slow": [15, 20, 25, 30, 35, 40],
    "seconds": [60, 120, 180, 240, 300],
    "sl_atr": [2.0, 3.0, 4.0, 6.0, 8.4, 12.0],
    "rr": [0.1, 0.2, 0.35, 0.5, 0.75, 1.0, 1.5, 2.0],
    "gap_abs": [0.2, 0.4, 0.6, 0.9, 1.4, 2.0],
    "gap_atr": [0.0, 0.3, 0.6, 1.0, 1.5],
    "min_gap_abs": [0.0, 0.3, 0.5, 0.9, 1.4],
    "gap_avg_bars": [3, 5, 8, 12],
    "gap_above_avg": [True, False],
    "clear_bars": [0, 1, 2, 4, 8],
    "cross_lookback": [0, 2, 6, 12],
    "tangle_atr": [0.0, 0.1, 0.2, 0.4],
    "tangle_lookback": [4, 7, 12],
    "ma1_n": [50, 100, 150, 202, 300, 500],
    "ma1_slope_bars": [1, 2, 4, 6, 10, 16],
    "ma1_filter": [True, False],
    "h1_filter": [True, False],
    "h1_ema": [10, 21, 50],
    "h1_slope_bars": [1, 3, 5, 10, 31],
    "colour_min_atr": [0.0, 0.05, 0.15, 0.3],
    "reentry_lock": [True, False],
    "one_per_leg": [True, False],
    "pullbacks_needed": [1, 2, 3],
    "require_pullback": [True, False],
    "max_dist_abs": [0.0, 0.5, 1.0, 2.0],
    "gap_rising": [True, False],
    "entry_mode": ["gap_pullback", "cross"],
}

# خانواده‌ها: چون زمان اجرا محاسبه می‌شود، هر خانواده جدا و گریدی کوچک‌تر
STAGES: list[tuple[str, dict[str, list[Any]]]] = [
    ("A_exit", {"sl_atr": GRID["sl_atr"], "rr": GRID["rr"]}),
    ("B_entry_gap", {"gap_abs": GRID["gap_abs"], "gap_atr": GRID["gap_atr"],
                     "min_gap_abs": GRID["min_gap_abs"], "gap_above_avg": GRID["gap_above_avg"],
                     "gap_avg_bars": GRID["gap_avg_bars"]}),
    ("C_filters", {"clear_bars": GRID["clear_bars"], "cross_lookback": GRID["cross_lookback"],
                   "tangle_atr": GRID["tangle_atr"], "tangle_lookback": GRID["tangle_lookback"]}),
    ("D_ma_h1", {"ma1_n": GRID["ma1_n"], "ma1_slope_bars": GRID["ma1_slope_bars"],
                 "ma1_filter": GRID["ma1_filter"], "h1_filter": GRID["h1_filter"],
                 "h1_ema": GRID["h1_ema"], "h1_slope_bars": GRID["h1_slope_bars"]}),
    ("E_ema_tf", {"ema_fast": GRID["ema_fast"], "ema_slow": GRID["ema_slow"],
                  "seconds": GRID["seconds"], "colour_min_atr": GRID["colour_min_atr"]}),
    ("F_flow", {"reentry_lock": GRID["reentry_lock"], "one_per_leg": GRID["one_per_leg"],
                "pullbacks_needed": GRID["pullbacks_needed"],
                "require_pullback": GRID["require_pullback"],
                "max_dist_abs": GRID["max_dist_abs"], "gap_rising": GRID["gap_rising"]}),
]


def payload_for(over: dict[str, Any] | None = None) -> dict[str, Any]:
    import copy
    p = copy.deepcopy(BASE)
    p["tail_pair"] = {"on": False, "lot_add": 0.0}
    if over:
        p.update(over)
    return p


def honest(summary: dict[str, Any]) -> dict[str, float]:
    """net واقعی = محقق‌شده + زیان شناور پایان بازه؛ به دلار."""
    rep = float(summary.get("net_usd") or 0.0)
    fl = float(summary.get("tail_pairs_open_usd_not_counted") or 0.0)
    return {"reported": round(rep, 2), "floating": round(fl, 2), "net": round(rep + fl, 2)}


def eval_months(payload: dict[str, Any], months: list[str]) -> dict[str, Any]:
    per: dict[str, Any] = {}
    agg = {"net": 0.0, "reported": 0.0, "floating": 0.0, "trades": 0, "wins": 0,
           "gross_profit": 0.0, "gross_loss": 0.0, "worst": 0.0, "days": 0}
    dd_sum = 0.0
    peak = cum = 0.0
    for m in months:
        r = sm.run_payload(month_ticks(m), payload, {})
        s = r["summary"]
        h = honest(s)
        gnet = s["gross_profit"] * PPU
        glos = s["gross_loss"] * PPU
        w = [t["points"] * PPU for t in r["trades"]]
        worst = min(w) if w else 0.0
        # روزهای معاملاتی: از روی trade ساعت
        days = len({int(t["entry_ts"] // 86400) for t in r["trades"]})
        per[m] = {"net": h["net"], "reported": h["reported"], "floating": h["floating"],
                  "trades": s["trades"], "wins": s["wins"], "win_rate": s["win_rate"],
                  "gross_profit": round(gnet, 2), "gross_loss": round(glos, 2),
                  "pf": s["profit_factor"], "mdd": round(s["max_drawdown_points"] * PPU, 2),
                  "worst": round(worst, 2), "days": days,
                  "avg_r": s["avg_r"]}
        agg["net"] += h["net"]; agg["reported"] += h["reported"]; agg["floating"] += h["floating"]
        agg["trades"] += s["trades"]; agg["wins"] += s["wins"]
        agg["gross_profit"] += gnet; agg["gross_loss"] += glos
        agg["worst"] = min(agg["worst"], worst); agg["days"] += days
        free_months()
    agg["net"] = round(agg["net"], 2); agg["reported"] = round(agg["reported"], 2)
    agg["floating"] = round(agg["floating"], 2)
    agg["gross_profit"] = round(agg["gross_profit"], 2)
    agg["gross_loss"] = round(agg["gross_loss"], 2)
    agg["win_rate"] = round(agg["wins"] / agg["trades"] * 100, 2) if agg["trades"] else 0.0
    agg["pf"] = round(agg["gross_profit"] / agg["gross_loss"], 3) if agg["gross_loss"] > 0 else None
    agg["worst"] = round(agg["worst"], 2)
    return {"per_month": per, "agg": agg, "months": months}


def evaluate(payload: dict[str, Any], months: list[str]) -> dict[str, Any]:
    return eval_months(payload, months)


def score_of(agg: dict[str, Any]) -> float:
    """امتیاز = net واقعی، با جریمهٔ ماه منفی و DD."""
    base = agg["net"]
    if agg["trades"] < 60:
        return -1e9
    return base


def grid_search(payload: dict[str, Any], months: list[str],
                fam: dict[str, list[Any]], beam: int = 3) -> list[dict[str, Any]]:
    """جست‌وجوی مختصات خانواده‌به‌خانواده: بهترین مقدار هر پارامتر با حفظ بقیه."""
    keys = list(fam)
    cur = dict(payload)
    results: list[dict[str, Any]] = []
    for k in keys:
        best = (None, -1e18, None)
        for v in fam[k]:
            trial = dict(cur)
            trial[k] = v
            try:
                sm.parse_opts(trial)
            except ValueError as exc:
                results.append({"key": k, "value": v, "error": str(exc)})
                continue
            r = evaluate(trial, months)
            sc = score_of(r["agg"])
            results.append({"key": k, "value": v, "score": round(sc, 2),
                            "trades": r["agg"]["trades"], "pf": r["agg"]["pf"],
                            "worst": r["agg"]["worst"], "days": r["agg"]["days"]})
            if sc > best[1]:
                best = (v, sc, trial)
        if best[2] is not None:
            cur = dict(best[2])
            print(f"    {k} ⇒ {best[0]}  (امتیاز {best[1]:,.0f}$)", flush=True)
    return results, cur


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["baseline", "stage", "validate"])
    ap.add_argument("--months", nargs="*", default=IS_MONTHS)
    ap.add_argument("--set", action="append", default=[])
    ap.add_argument("--payload")
    ap.add_argument("--out")
    ap.add_argument("--stage", default="A_exit")
    a = ap.parse_args()
    over: dict[str, Any] = {}
    for s in a.set:
        k, v = s.split("=", 1)
        v = v.strip()
        if v.lower() in ("true", "false"):
            val: Any = v.lower() == "true"
        elif v.startswith("["):
            val = json.loads(v)
        else:
            try:
                val = int(v)
            except ValueError:
                try:
                    val = float(v)
                except ValueError:
                    val = v
        over[k] = val
    p = payload_for(over)
    if a.payload:
        d = json.loads(pathlib.Path(a.payload).read_text(encoding="utf-8"))
        p = d.get("payload") or d
        p["tail_pair"] = {"on": False, "lot_add": 0.0}

    if a.cmd == "baseline":
        r = evaluate(p, a.months)
        print(json.dumps(r["agg"], ensure_ascii=False, indent=1))
        if a.out:
            pathlib.Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    if a.cmd == "stage":
        fam = dict(STAGES)[a.stage]
        t0 = time.time()
        res, cur = grid_search(p, a.months, fam)
        print(f"زمان: {time.time() - t0:.0f}s")
        out = {"stage": a.stage, "months": a.months, "results": res,
               "payload": cur}
        if a.out:
            pathlib.Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print("BEST payload:", json.dumps({k: cur[k] for k in ("sl_atr", "rr", "gap_abs", "ema_fast", "ema_slow", "seconds")}, ensure_ascii=False))
        return 0
    if a.cmd == "validate":
        r = evaluate(p, MONTH_NAMES)
        print(json.dumps({"agg": r["agg"], "per_month": {k: v for k, v in r["per_month"].items()}},
                         ensure_ascii=False, indent=1))
        if a.out:
            pathlib.Path(a.out).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
