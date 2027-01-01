#!/usr/bin/env python3
"""Optimise the gap-widening + pullback-lockout rules.

Train = 2026-06..2026-11 (selection), held-out test = 2026-12 (reported once, not used for selection).
Score = mean monthly net points - 0.5 * stdev, requiring >= 100 trades in every training month.
"""
import itertools, json, pathlib, statistics, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT / "src"))
from optimize_scalp import load_month_ticks  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402
TRAIN = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
TEST = "2026-12"
t0 = time.time()
ticks = load_month_ticks(pathlib.Path("/home/user/xau_1s_data/XAUUSD_duka"))
months = TRAIN + [TEST]
bars = {(sec, m): sm.build_bars(ticks[m], sec) for sec in (120, 300) for m in months}
del ticks
GRID = list(itertools.product((120, 300), ((5, 13), (10, 20)), (0.5, 1.0), (0, 5, 10), (0.0, 0.1, 0.2), (0.0, 0.5, 0.7), (1.0, 2.0)))
def mk(sec, pair, gap, wb, wa, rf, sl):
    return sm.ScalpOpts(seconds=sec, ema_fast=pair[0], ema_slow=pair[1], touch_mode="slow", tangle_atr=0.0,
                        sl_atr=sl, rr=2.0, exit_mode="colour", spread_mode="measured", block_rollover=True,
                        min_gap_atr=gap, widen_bars=wb, widen_atr=wa, retreat_frac=rf)
res = []
for cfg in GRID:
    sec, pair, gap, wb, wa, rf, sl = cfg
    if wb == 0 and (wa > 0):
        continue
    o = mk(*cfg)
    per = {}
    for m in months:
        s = sm.summarize(sm.run_scalp(bars[(sec, m)], o)["trades"])
        per[m] = {k: s[k] for k in ("trades", "net_points", "profit_factor", "win_rate")}
    tr = [per[m]["net_points"] for m in TRAIN]
    ok = all(per[m]["trades"] >= 100 for m in TRAIN)
    score = statistics.mean(tr) - 0.5 * statistics.pstdev(tr)
    res.append(dict(seconds=sec, pair=pair, min_gap_atr=gap, widen_bars=wb, widen_atr=wa, retreat_frac=rf, sl_atr=sl,
                    eligible=ok, score=round(score, 2), per_month=per))
elig = sorted([r for r in res if r["eligible"]], key=lambda r: -r["score"])
print("GRID", len(res), "eligible", len(elig), round(time.time() - t0), "s")
for r in elig[:8]:
    print("TRAIN-TOP", r["seconds"], r["pair"], r["min_gap_atr"], r["widen_bars"], r["widen_atr"], r["retreat_frac"], r["sl_atr"], "score", r["score"],
          {m: round(r["per_month"][m]["net_points"], 1) for m in months})
best = elig[0]
print("SELECTED", {k: best[k] for k in ("seconds", "pair", "min_gap_atr", "widen_bars", "widen_atr", "retreat_frac", "sl_atr")})
print("TEST-DEC (held out)", best["per_month"][TEST])
print("DEFAULT-no-new-rules", {m: round(sm.summarize(sm.run_scalp(bars[(120, m)], mk(120,(5,13),0.5,0,0.0,0.0,2.0))["trades"])["net_points"],1) for m in months})
(ROOT / "reports" / "gap_rules_optimisation.json").write_text(json.dumps({"train": TRAIN, "test": TEST, "selected": best,
    "top10": elig[:10], "n_configs": len(res), "n_eligible": len(elig)}, ensure_ascii=False, indent=1), encoding="utf-8")
