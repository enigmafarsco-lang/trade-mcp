#!/usr/bin/env python3
"""Tune the EMA-widening rule on the TRAINING month only (default 2026-06, Dukascopy 1s).

Rule: trade only when |EMA_fast-EMA_slow| has grown by >= widen_atr*ATR over the last widen_bars bars,
and the gap is >= min_gap_atr*ATR. Selection = highest net on the training month with >= 100 trades.
Other months are printed AFTER selection, for reference only.
"""
import itertools, json, pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT / "src"))
from optimize_scalp import load_month_ticks  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402
TRAIN = "2026-06"
t0 = time.time()
ticks = load_month_ticks(pathlib.Path("/home/user/xau_1s_data/XAUUSD_duka"))
months = sorted(ticks)
bars = {(sec, m): sm.build_bars(ticks[m], sec) for sec in (60, 120, 300) for m in months}
del ticks
GRID = itertools.product((60, 120, 300), ((5, 13), (10, 20)), (0.5, 1.0, 1.5), (0, 3, 5, 10), (0.0, 0.1, 0.2), (1.0, 2.0))
def mk(sec, pair, gap, wb, wa, sl):
    return sm.ScalpOpts(seconds=sec, ema_fast=pair[0], ema_slow=pair[1], touch_mode="slow", tangle_atr=0.0,
                        sl_atr=sl, rr=2.0, exit_mode="colour", spread_mode="measured", block_rollover=True,
                        min_gap_atr=gap, widen_bars=wb, widen_atr=wa)
res = []
for sec, pair, gap, wb, wa, sl in GRID:
    if wb == 0 and wa > 0:
        continue
    o = mk(sec, pair, gap, wb, wa, sl)
    s = sm.summarize(sm.run_scalp(bars[(sec, TRAIN)], o)["trades"])
    res.append(dict(seconds=sec, pair=pair, min_gap_atr=gap, widen_bars=wb, widen_atr=wa, sl_atr=sl,
                    trades=s["trades"], net=s["net_points"], pf=s["profit_factor"], win=s["win_rate"]))
elig = sorted([r for r in res if r["trades"] >= 100], key=lambda r: -r["net"])
best = elig[0]
print("GRID", len(res), "eligible", len(elig), round(time.time() - t0), "s")
for r in elig[:8]:
    print(r)
o = mk(best["seconds"], best["pair"], best["min_gap_atr"], best["widen_bars"], best["widen_atr"], best["sl_atr"])
ref = {}
for m in months:
    s = sm.summarize(sm.run_scalp(bars[(o.seconds, m)], o)["trades"])
    ref[m] = {k: s[k] for k in ("trades", "net_points", "profit_factor", "win_rate")}
print("SELECTED", best)
for m in months:
    print("ref", m, ref[m])
(ROOT / "reports" / "widen_rule_june.json").write_text(json.dumps({"train": TRAIN, "selected": best, "top8": elig[:8],
    "reference_all_months": ref}, ensure_ascii=False, indent=1), encoding="utf-8")
