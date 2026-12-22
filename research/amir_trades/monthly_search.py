"""Full grid (768 points, trader entries) with per-month stats.

Selection (overfit allowed): maximise PF (open-inclusive) on TRAIN = Sep+Oct, with risk limit and >=30 closed baskets.
Out-of-sample: Nov (month 3) = TEST, Dec reported as a second holdout. Nothing is chosen on Nov or Dec.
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

import global_search as gs  # noqa: E402
from basket_strategy import BasketParams, full_stats, simulate_quotes  # noqa: E402

MONTHS = {
    "sep": (datetime(2026, 9, 1, tzinfo=timezone.utc), datetime(2026, 10, 1, tzinfo=timezone.utc)),
    "oct": (datetime(2026, 10, 1, tzinfo=timezone.utc), datetime(2026, 11, 1, tzinfo=timezone.utc)),
    "nov": (datetime(2026, 11, 1, tzinfo=timezone.utc), datetime(2026, 12, 1, tzinfo=timezone.utc)),
    "dec": (datetime(2026, 12, 1, tzinfo=timezone.utc), datetime(2027, 1, 1, tzinfo=timezone.utc)),
}
_B = {k: (a.timestamp(), b.timestamp()) for k, (a, b) in MONTHS.items()}
_STATE: dict = {}


def _init(ticks_dir, csv_path):
    from run_basket_on_ticks import events_to_index, load_ticks, trader_events
    ts, quotes = load_ticks(Path(ticks_dir))
    _STATE.update(ts=ts, quotes=quotes, idx=events_to_index(ts, trader_events(Path(csv_path))))


def _run(cfg):
    p = BasketParams(step=cfg["step"], target=cfg["target"], multiplier=cfg["multiplier"],
                     max_levels=cfg["max_levels"], cap_exit=cfg["cap_exit"], rebound_r=cfg["rebound"])
    idx = _STATE["idx"]
    res = simulate_quotes(_STATE["quotes"], lambda i, b, a: idx.get(i), p, one_per_side=True)
    out = {}
    for k, (lo, hi) in _B.items():
        part = [r for r in res if lo <= _STATE["ts"][r.open_index] < hi]
        st = full_stats(part)
        st["net_incl_open"] = round(st["net_profit"] + st["open_floating_usd"], 2)
        st["risk_ok"] = st["worst_floating_usd"] >= -gs.REAL_MAX_DD_USD
        out[k] = st
    return {"config": cfg, "months": out}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticks-dir", default="/tmp/ticks_csv")
    ap.add_argument("--csv", default=str(HERE / "ReportHistory-amir.csv"))
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--out-json", type=Path, required=True)
    args = ap.parse_args(argv)
    keys = list(gs.GRID)
    configs = [dict(zip(keys, v)) for v in itertools.product(*(gs.GRID[k] for k in keys))]
    print(f"grid points: {len(configs)}", file=sys.stderr, flush=True)
    rows = []
    with mp.get_context("fork").Pool(args.workers, initializer=_init,
                                     initargs=(args.ticks_dir, args.csv)) as pool:
        for n, row in enumerate(pool.imap_unordered(_run, configs), 1):
            rows.append(row)
            print(f"[{n}/{len(configs)}] done", file=sys.stderr, flush=True)
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps({"grid": gs.GRID, "months": list(MONTHS), "rows": rows},
                                        ensure_ascii=False, indent=1), encoding="utf-8")
    print("wrote", args.out_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
