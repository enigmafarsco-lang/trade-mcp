#!/usr/bin/env python3
"""Optimise the EMA10/EMA20 scalp engine on TRAIN months and test ONCE on the TEST month.

    .venv/bin/python scripts/optimize_scalp.py --data /home/user/xau_1s_data/XAUUSD_duka \
        --train 2026-06 2026-07 2026-08 2026-09 2026-10 2026-11 --test 2026-12

Protocol (fixed before any result was seen):
  * Each calendar month (UTC) is simulated independently with the same bar build as the studio.
  * Grid search runs only on the TRAIN months.
  * Selection score = mean monthly net points - 0.5 * stdev(monthly net), over TRAIN months,
    only configs with >= MIN_TRADES trades in every TRAIN month are eligible.
  * The selected config is run ONCE on the TEST month. No further tuning after that.
  * Baseline (studio default M2) and the user's hand-tuned config are reported on TEST for reference.

Outputs (small, committed): reports/scalp_optimisation.md and reports/scalp_optimisation.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import itertools
import json
import math
import pathlib
import statistics
import sys
import time
from collections import defaultdict

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.candle_replay import Tick  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402

MIN_TRADES = 100

GRID = {
    "seconds": [60, 120, 300],
    "pair": [(10, 20), (12, 20), (8, 21), (5, 13), (9, 21)],
    "touch_mode": ["slow", "fast"],
    "tangle_atr": [0.0, 0.1, 0.2],
    "sl_atr": [1.0, 2.0, 3.0],
    "rr": [1.0, 2.0],
}

USER_TUNED = dict(seconds=60, ema_fast=12, ema_slow=20, touch_mode="slow", pullbacks_needed=1,
                  tangle_atr=0.1, tangle_lookback=11, sl_atr=5.55, rr=1.9, exit_mode="colour",
                  spread_mode="measured")
DEFAULT = dict(seconds=120)


def load_month_ticks(data_dir: pathlib.Path) -> dict[str, list[Tick]]:
    by: dict[str, list[Tick]] = defaultdict(list)
    for f in sorted(data_dir.glob("*.jsonl.gz")):
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                m = dt.datetime.fromtimestamp(r["ts"], tz=dt.timezone.utc).strftime("%Y-%m")
                by[m].append(Tick(float(r["ts"]), float(r["bid"]), float(r["ask"])))
    return by


def opts_for(seconds, pair, touch, tangle, sl, rr) -> sm.ScalpOpts:
    return sm.ScalpOpts(seconds=seconds, ema_fast=pair[0], ema_slow=pair[1], touch_mode=touch,
                        tangle_atr=tangle, sl_atr=sl, rr=rr, exit_mode="colour",
                        spread_mode="measured", block_rollover=True)


def month_stats(trades: list[dict]) -> dict:
    s = sm.summarize(trades)
    return {"trades": s["trades"], "net": s["net_points"], "pf": s["profit_factor"],
            "win": s["win_rate"], "dd": s["max_drawdown_points"]}


def classify_losses(trades: list[dict]) -> dict:
    """Where the points were lost: by exit reason, side, UTC session and spread-to-stop ratio."""
    def bucket(name_fn):
        out: dict[str, dict] = defaultdict(lambda: {"n": 0, "losses": 0, "points": 0.0})
        for t in trades:
            k = name_fn(t)
            out[k]["n"] += 1
            out[k]["points"] += t["points"]
            if t["points"] <= 0:
                out[k]["losses"] += 1
        return {k: {"n": v["n"], "losses": v["losses"], "net": round(v["points"], 2),
                    "loss_rate": round(100 * v["losses"] / v["n"], 1)} for k, v in sorted(out.items())}

    def session(t):
        h = t["hour_utc"]
        if h < 7:
            return "Asia 00-07"
        if h < 13:
            return "London 07-13"
        if h < 21:
            return "NY 13-21"
        return "Late 21-24"

    def spread_ratio(t):
        risk = abs(t["entry"] - t["sl"])
        r = t["spread"] / risk if risk > 0 else 9.9
        if r < 0.05:
            return "a <0.05"
        if r < 0.10:
            return "b 0.05-0.10"
        if r < 0.20:
            return "c 0.10-0.20"
        return "d >=0.20"

    return {
        "by_reason": bucket(lambda t: t["reason"]),
        "by_side": bucket(lambda t: t["side"]),
        "by_session": bucket(session),
        "by_spread_to_stop": bucket(spread_ratio),
    }


def fmt(x, nd=2):
    return "—" if x is None else (f"{x:+.{nd}f}" if isinstance(x, float) else str(x))


def main() -> None:  # noqa
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--train", nargs="+", required=True)
    ap.add_argument("--test", required=True)
    ap.add_argument("--out-md", default=str(ROOT / "reports" / "scalp_optimisation.md"))
    ap.add_argument("--out-json", default=str(ROOT / "reports" / "scalp_optimisation.json"))
    args = ap.parse_args()

    t0 = time.time()
    ticks_by_month = load_month_ticks(pathlib.Path(args.data))
    months = args.train + [args.test]
    print("loaded", {m: len(ticks_by_month[m]) for m in months}, round(time.time() - t0, 1), "s", flush=True)

    # bars per (seconds, month) built once
    bars: dict[tuple[int, str], list] = {}
    for sec in GRID["seconds"]:
        for m in months:
            bars[(sec, m)] = sm.build_bars(ticks_by_month[m], sec)
    del ticks_by_month
    print("bars built", round(time.time() - t0, 1), "s", flush=True)

    # --- grid search on TRAIN only
    results = []
    keys = list(itertools.product(GRID["seconds"], GRID["pair"], GRID["touch_mode"],
                                  GRID["tangle_atr"], GRID["sl_atr"], GRID["rr"]))
    for idx, (sec, pair, touch, tangle, sl, rr) in enumerate(keys):
        o = opts_for(sec, pair, touch, tangle, sl, rr)
        per = {}
        for m in args.train:
            r = sm.run_scalp(bars[(sec, m)], o)
            per[m] = month_stats(r["trades"])
        nets = [per[m]["net"] for m in args.train]
        eligible = all(per[m]["trades"] >= MIN_TRADES for m in args.train)
        score = statistics.mean(nets) - 0.5 * (statistics.pstdev(nets) if len(nets) > 1 else 0.0)
        results.append({"seconds": sec, "pair": list(pair), "touch_mode": touch, "tangle_atr": tangle,
                        "sl_atr": sl, "rr": rr, "eligible": eligible, "score": round(score, 3),
                        "train": per, "train_total": round(sum(nets), 2),
                        "train_positive_months": sum(1 for x in nets if x > 0)})
        if idx % 50 == 0:
            print(f"grid {idx}/{len(keys)} · {round(time.time() - t0)} s", flush=True)

    eligible = [r for r in results if r["eligible"]]
    eligible.sort(key=lambda r: -r["score"])
    best = eligible[0]
    print("selected", {k: best[k] for k in ("seconds", "pair", "touch_mode", "tangle_atr", "sl_atr", "rr", "score")}, flush=True)

    # --- ONE test run for the frozen configs
    def run_test(o):
        return month_stats(sm.run_scalp(bars[(o.seconds, args.test)], o)["trades"])

    best_o = opts_for(best["seconds"], tuple(best["pair"]), best["touch_mode"], best["tangle_atr"],
                      best["sl_atr"], best["rr"])
    test_best = run_test(best_o)
    default_o = sm.ScalpOpts(**DEFAULT, spread_mode="measured", block_rollover=True)
    user_o = sm.ScalpOpts(**USER_TUNED, block_rollover=True)
    test_default = run_test(default_o)
    test_user = run_test(user_o)

    # --- loss analysis for the frozen config (train + test)
    loss_train = []
    for m in args.train:
        loss_train += sm.run_scalp(bars[(best_o.seconds, m)], best_o)["trades"]
    loss_test = sm.run_scalp(bars[(best_o.seconds, args.test)], best_o)["trades"]
    losses = {"train": classify_losses(loss_train), "test": classify_losses(loss_test)}

    top = eligible[:10]
    out = {
        "protocol": {"train": args.train, "test": args.test, "min_trades": MIN_TRADES,
                     "score": "mean monthly net - 0.5*stdev", "grid_size": len(keys),
                     "eligible": len(eligible)},
        "selected": {k: best[k] for k in ("seconds", "pair", "touch_mode", "tangle_atr", "sl_atr", "rr")},
        "selected_train": best["train"],
        "test_selected": test_best,
        "test_default_m2": test_default,
        "test_user_tuned": test_user,
        "top10_train": [{k: r[k] for k in ("seconds", "pair", "touch_mode", "tangle_atr", "sl_atr", "rr",
                                             "score", "train_total", "train_positive_months")} for r in top],
        "losses": losses,
        "seconds_total": round(time.time() - t0, 1),
    }
    pathlib.Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    pathlib.Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

    L = []
    L.append("# بهینه‌سازی موتور اسکالپ EMA10/EMA20 (آموزش: ژوئن–نوامبر ۲۰۲۶، آزمون: دسامبر)\n")
    L.append("پروتکل از قبل تعیین شد: هر ماه جدا (UTC)، جست‌وجوی شبکه‌ای فقط روی ماه‌های آموزش، معیار = میانگین خالص ماهانه − ۰٫۵ انحراف‌معیار، حداقل "
             f"{MIN_TRADES} معامله در هر ماه. تنظیم منتخب **یک‌بار** روی دسامبر اجرا شد. اندازهٔ شبکه: {len(keys)} ترکیب؛ قابل‌قبول: {len(eligible)}.\n")
    L.append("## تنظیم منتخب\n")
    L.append("`" + json.dumps(out["selected"], ensure_ascii=False) + "`\n")
    L.append("| ماه | معامله | برد٪ | خالص (امتیاز) | PF | بیشترین افت |\n|---|---:|---:|---:|---:|---:|")
    for m in args.train:
        s = best["train"][m]
        L.append(f"| {m} (آموزش) | {s['trades']} | {s['win']} | {fmt(s['net'])} | {s['pf']} | {s['dd']} |")
    L.append(f"| **{args.test} (آزمون، یک‌بار)** | {test_best['trades']} | {test_best['win']} | **{fmt(test_best['net'])}** | {test_best['pf']} | {test_best['dd']} |\n")
    L.append("## مرجع روی همان ماه آزمون\n")
    L.append("| تنظیم | معامله | خالص | PF |\n|---|---:|---:|---:|")
    L.append(f"| پیش‌فرض M2 | {test_default['trades']} | {fmt(test_default['net'])} | {test_default['pf']} |")
    L.append(f"| تنظیم دستی شما (M1) | {test_user['trades']} | {fmt(test_user['net'])} | {test_user['pf']} |")
    L.append(f"| منتخب آموزش | {test_best['trades']} | {fmt(test_best['net'])} | {test_best['pf']} |\n")
    L.append("## ده ترکیب برتر روی آموزش (برای بررسی پایداری)\n")
    L.append("| ثانیه | EMA | لمس | تنگی ATR | SL ATR | R:R | امتیاز | مجموع آموزش | ماه‌های مثبت |\n|---:|---|---|---:|---:|---:|---:|---:|---:|")
    for r in top:
        L.append(f"| {r['seconds']} | {r['pair'][0]}/{r['pair'][1]} | {r['touch_mode']} | {r['tangle_atr']} | {r['sl_atr']} | {r['rr']} | {r['score']} | {r['train_total']} | {r['train_positive_months']}/{len(args.train)} |")
    L.append("")
    L.append("## علت زیان‌ها (ترکیب منتخب)\n")
    for part in ("train", "test"):
        L.append(f"### {'آموزش' if part == 'train' else 'آزمون (دسامبر)'}\n")
        for dim, data in losses[part].items():
            L.append(f"**{dim}**\n\n| گروه | معامله | باخت | نرخ باخت٪ | خالص |\n|---|---:|---:|---:|---:|")
            for k, v in data.items():
                L.append(f"| {k} | {v['n']} | {v['losses']} | {v['loss_rate']} | {fmt(v['net'])} |")
            L.append("")
    L.append(f"\nزمان کل: {out['seconds_total']} ثانیه.")
    pathlib.Path(args.out_md).write_text("\n".join(L) + "\n", encoding="utf-8")
    print("written", args.out_md, flush=True)
    print("TEST selected:", test_best, flush=True)
    print("TEST default:", test_default, flush=True)
    print("TEST user:", test_user, flush=True)


if __name__ == "__main__":
    main()
