#!/usr/bin/env python3
"""Optimise the 'widen' entry mode (enter on the first bar of a widening EMA gap in the colour direction).
Train = 2026-06..2026-11, held-out test = 2026-12. Score = mean monthly net - 0.5*stdev, >=100 trades/month in train.
"""
import itertools, json, pathlib, statistics, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts")); sys.path.insert(0, str(ROOT / "src"))
from optimize_scalp import load_month_ticks  # noqa: E402
from trade_mcp import scalp_motor as sm  # noqa: E402
TRAIN = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11"]
TEST = "2026-12"; months = TRAIN + [TEST]
t0 = time.time()
ticks = load_month_ticks(pathlib.Path("/home/user/xau_1s_data/XAUUSD_duka"))
bars = {m: sm.build_bars(ticks[m], 120) for m in months}
del ticks
GRID = list(itertools.product((0.5, 1.0), (5, 10), (0.1, 0.2, 0.3), (0.0, 0.7), (1.0, 2.0)))
def mk(gap, wb, wa, rf, sl):
    return sm.ScalpOpts(seconds=120, ema_fast=5, ema_slow=13, touch_mode="slow", tangle_atr=0.0, sl_atr=sl, rr=2.0,
                        exit_mode="colour", spread_mode="measured", block_rollover=True, min_gap_atr=gap,
                        widen_bars=wb, widen_atr=wa, retreat_frac=rf, entry_mode="widen")
res = []
for cfg in GRID:
    o = mk(*cfg)
    per = {}
    for m in months:
        s = sm.summarize(sm.run_scalp(bars[m], o)["trades"])
        per[m] = {k: s[k] for k in ("trades", "net_points", "profit_factor", "win_rate")}
    tr = [per[m]["net_points"] for m in TRAIN]
    res.append(dict(cfg=cfg, eligible=all(per[m]["trades"] >= 100 for m in TRAIN),
                    min_trades=min(per[m]["trades"] for m in TRAIN),
                    score=round(statistics.mean(tr) - 0.5 * statistics.pstdev(tr), 2),
                    train_mean=round(statistics.mean(tr), 1), per_month=per))
res.sort(key=lambda r: -r["score"])
print("GRID", len(res), round(time.time() - t0), "s")
for r in res[:8]:
    print(r["cfg"], "elig", r["eligible"], "min_tr", r["min_trades"], "train_mean", r["train_mean"],
          {m[5:]: (r["per_month"][m]["trades"], round(r["per_month"][m]["net_points"])) for m in months})
(ROOT / "reports" / "widen_entry_optimisation.json").write_text(json.dumps({"train": TRAIN, "test": TEST, "top": res[:10]},
    ensure_ascii=False, indent=1, default=str), encoding="utf-8")
