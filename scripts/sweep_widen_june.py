#!/usr/bin/env python3
"""Empirical sweep on ONE month (2026-06): entry = first bar where |EMA gap| grew by >= thr (USD)
over the last k bars, in the colour direction, with close beyond both EMAs.
k = 1..100 candles, thr = USD. Prints the best by net, then checks the same setting on the other months."""
import itertools, pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT / "src"))
from optimize_scalp import load_month_ticks  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402
t0 = time.time()
T = load_month_ticks(pathlib.Path("/home/user/xau_1s_data/XAUUSD_duka"))
bars = {m: sm.build_bars(T[m], 120) for m in sorted(T)}
def mk(k, thr, sl):
    return sm.ScalpOpts(seconds=120, ema_fast=5, ema_slow=13, touch_mode="slow", tangle_atr=0.0, sl_atr=sl, rr=2.0,
                        exit_mode="colour", spread_mode="measured", block_rollover=True, min_gap_atr=0.0,
                        widen_bars=k, widen_abs=thr, widen_atr=0.0, retreat_frac=0.0, entry_mode="widen")
rows = []
for k, thr, sl in itertools.product((1, 2, 3, 5, 8, 10, 15, 20, 30, 50, 75, 100), (0.2, 0.3, 0.5, 0.8, 1.0, 1.5, 2.0), (1.0, 2.0)):
    s = sm.summarize(sm.run_scalp(bars["2026-06"], mk(k, thr, sl))["trades"])
    rows.append((s["net_points"], k, thr, sl, s["trades"], s["profit_factor"], s["win_rate"]))
rows.sort(reverse=True)
print("JUNE sweep", len(rows), round(time.time() - t0), "s")
print("top by net (net, k, thr_usd, sl, trades, PF, win%):")
for r in rows[:12]:
    print("  ", tuple(round(x, 2) if isinstance(x, float) else x for x in r))
print("trade-count >=30 only:")
for r in [r for r in rows if r[4] >= 30][:8]:
    print("  ", tuple(round(x, 2) if isinstance(x, float) else x for x in r))
