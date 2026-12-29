#!/usr/bin/env python3
"""Tune the EMA-gap / no-cross rule on the TRAINING month only (default 2026-06, UTC).

Selection: highest net points on the training month among configs with >= 100 trades.
Other months are reported AFTER selection for reference only (never used to choose).
"""
import itertools, json, pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT / "src"))
from optimize_scalp import load_month_ticks  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402
import argparse
ap = argparse.ArgumentParser()
ap.add_argument("--data", default="/home/user/xau_1s_data/XAUUSD_duka")
ap.add_argument("--train", default="2026-06")
ap.add_argument("--report", default=str(ROOT / "reports" / "gap_rule_june.json"))
a = ap.parse_args()
t0 = time.time()
ticks = load_month_ticks(pathlib.Path(a.data))
months = sorted(ticks)
bars = {}
for sec in (60, 120, 300):
    for m in months:
        bars[(sec, m)] = sm.build_bars(ticks[m], sec)
del ticks
GRID = itertools.product((60, 120, 300), ((10, 20), (5, 13)), (0.0, 0.1, 0.2, 0.3, 0.5), (0, 5, 10, 20), (1.0, 2.0))
res = []
for sec, pair, gap, cl, sl in GRID:
    o = sm.ScalpOpts(seconds=sec, ema_fast=pair[0], ema_slow=pair[1], touch_mode="slow", tangle_atr=0.0,
                     sl_atr=sl, rr=2.0, exit_mode="colour", spread_mode="measured", block_rollover=True,
                     min_gap_atr=gap, cross_lookback=cl)
    s = sm.summarize(sm.run_scalp(bars[(sec, a.train)], o)["trades"])
    res.append(dict(seconds=sec, pair=pair, min_gap_atr=gap, cross_lookback=cl, sl_atr=sl,
                    trades=s["trades"], net=s["net_points"], pf=s["profit_factor"], win=s["win_rate"]))
elig = [r for r in res if r["trades"] >= 100]
elig.sort(key=lambda r: -r["net"])
best = elig[0]
print("GRID", len(res), "eligible", len(elig), round(time.time() - t0), "s")
for r in elig[:10]:
    print(r)
b = dict(seconds=best["seconds"], ema_fast=best["pair"][0], ema_slow=best["pair"][1], touch_mode="slow",
         tangle_atr=0.0, sl_atr=best["sl_atr"], rr=2.0, exit_mode="colour", spread_mode="measured",
         block_rollover=True, min_gap_atr=best["min_gap_atr"], cross_lookback=best["cross_lookback"])
o = sm.ScalpOpts(**b)
ref = {}
for m in months:
    s = sm.summarize(sm.run_scalp(bars[(o.seconds, m)], o)["trades"])
    ref[m] = {k: s[k] for k in ("trades", "net_points", "profit_factor", "win_rate")}
print("SELECTED", best)
for m in months:
    print("ref", m, ref[m])
pathlib.Path(a.report).write_text(json.dumps({"train": a.train, "selected": best, "top10": elig[:10],
                                              "reference_all_months": ref}, ensure_ascii=False, indent=1), encoding="utf-8")
