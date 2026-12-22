"""Exhaustive (global over the grid) search of basket parameters on real ticks.

Why exhaustive: the previous optimizer converged to local optima. Every point of the
grid is evaluated, so the answer is the best grid point, not a local hill-climb.

Split by time to limit overfitting:
  TRAIN = baskets opened Sep–Oct 2026 (UTC)  -> pick the best configuration
  TEST  = baskets opened Nov–Dec 2026 (UTC) -> reported for the chosen config only
Every grid point's train and test numbers are written, so no point is hidden.

Entry source: amir's real first-entry times/sides (same as run_basket_on_ticks trader mode).

Usage: python3 research/amir_trades/global_search.py --ticks-dir /tmp/ticks_csv --workers 2 \
          --out-json research/amir_trades/results/global_search.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import multiprocessing as mp
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from basket_strategy import BasketParams, full_stats, simulate_quotes  # noqa: E402
from run_basket_on_ticks import events_to_index, load_ticks, trader_events  # noqa: E402

CUT_TS = datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp()

GRID = {
    "step": [3.0, 5.0, 8.0, 10.0],
    "target": [3.0, 5.0, 8.0],
    "multiplier": [1.5, 2.0],
    "max_levels": [3, 4, 6, 9],
    "cap_exit": [True, False],
    "rebound": [None, 15.0, 17.0, 19.0],   # loss exit: close after rebound R pts off trough
}

_STATE = {}


def _init(ticks_dir, csv_path, entry_source, engine_src, settings):
    ts, quotes = load_ticks(Path(ticks_dir))
    _STATE["ts"] = ts
    _STATE["quotes"] = quotes
    if entry_source == "trader":
        ev = trader_events(Path(csv_path))
    else:
        from run_basket_on_ticks import engine_events
        ev, _ = engine_events(Path(engine_src), Path(engine_src) / settings, ts, quotes)
    _STATE["idx"] = events_to_index(ts, ev)


REAL_MAX_DD_USD = 8109.93  # amir's real account: max balance drawdown (MT5 report)


def _split_stats(results, ts):
    """Stats per split. Open-at-end floating P&L is counted in net (it is real exposure)."""
    out = []
    for lo, hi in ((0, CUT_TS), (CUT_TS, float("inf"))):
        part = [r for r in results if lo <= ts[r.open_index] < hi]
        st = full_stats(part)
        st["net_incl_open"] = round(st["net_profit"] + st["open_floating_usd"], 2)
        st["risk_ok"] = st["worst_floating_usd"] >= -REAL_MAX_DD_USD
        out.append(st)
    return out[0], out[1]


def _run(cfg):
    p = BasketParams(step=cfg["step"], target=cfg["target"], multiplier=cfg["multiplier"],
                     max_levels=cfg["max_levels"], cap_exit=cfg["cap_exit"],
                     rebound_r=cfg["rebound"])
    idx = _STATE["idx"]
    res = simulate_quotes(_STATE["quotes"], lambda i, b, a: idx.get(i), p, one_per_side=True)
    train, test = _split_stats(res, _STATE["ts"])
    return {"config": cfg, "train": train, "test": test}


def _keep(stats):
    # drop non-finite PF before ranking; keep numbers readable in JSON
    out = dict(stats)
    if out["profit_factor"] == float("inf"):
        out["profit_factor"] = "inf"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks-dir", required=True)
    ap.add_argument("--csv", default=str(HERE / "ReportHistory-amir.csv"))
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--out-json", type=Path, required=True)
    ap.add_argument("--entry-source", choices=["trader", "engine"], default="trader")
    ap.add_argument("--engine-src", default="/tmp/fa14e785")
    ap.add_argument("--settings", default="presets/cfar-user/vc-jooon35.json")
    args = ap.parse_args(argv)

    keys = list(GRID)
    configs = [dict(zip(keys, vals)) for vals in itertools.product(*(GRID[k] for k in keys))]
    print(f"grid points: {len(configs)}", file=sys.stderr, flush=True)

    ctx = mp.get_context("fork")
    init = (args.ticks_dir, args.csv, args.entry_source, args.engine_src, args.settings)
    with ctx.Pool(args.workers, initializer=_init, initargs=init) as pool:
        rows = []
        for n, row in enumerate(pool.imap_unordered(_run, configs), 1):
            rows.append(row)
            print(f"[{n}/{len(configs)}] {row['config']} train_net_incl_open={row['train']['net_incl_open']} "
                  f"test_net_incl_open={row['test']['net_incl_open']}", file=sys.stderr, flush=True)

    # choose on TRAIN only: must satisfy the risk limit, then best net incl. open floating
    def train_key(r):
        t = r["train"]
        return (t["risk_ok"], t["net_incl_open"])

    rows.sort(key=train_key, reverse=True)
    eligible = [r for r in rows if r["train"]["risk_ok"]]
    best = eligible[0] if eligible else rows[0]
    report = {
        "grid": GRID,
        "entry_source": args.entry_source,
        "split": {"train": "opened 2026-09-01..2026-10-31 UTC", "test": "opened 2026-11-01..2026-12-20 UTC"},
        "selection": ("among TRAIN configs with worst floating loss >= -8109.93 (amir's real max DD), "
                      "the best TRAIN net_incl_open; TEST shown for the chosen config only"),
        "risk_limit_usd": -REAL_MAX_DD_USD,
        "chosen": {"config": best["config"], "train": _keep(best["train"]), "test": _keep(best["test"])},
        "top10_by_train": [{"config": r["config"], "train": _keep(r["train"]), "test": _keep(r["test"])}
                           for r in rows[:10]],
        "all": [{"config": r["config"], "train": _keep(r["train"]), "test": _keep(r["test"])} for r in rows],
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"chosen": report["chosen"]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
