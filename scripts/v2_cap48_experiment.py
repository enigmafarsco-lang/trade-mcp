#!/usr/bin/env python3
"""Independent pre-registered experiment: guarantee basket hold <= 48 hours.

Uses the 7-month real-tick Dukascopy harness (10,274,587 1s rows) with the
frozen F1 gate / VWAP / TP / governance intact; only adds the external
48h hard basket cap and optional entry/pyramid restrictions. ORDERS=0.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "forward_test"))
import backtest_6m_ticks as b6  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import tick_data_7m as td  # noqa: E402

from scripts.v2_entry_filter_7m import (  # noqa: E402
    OUT,
    h4_bars,
    make_filters,
    per_second_h4,
    summarize,
    write_csv,
)
from scripts.v2_hold_diagnostic import _bars  # noqa: E402

CAP_SEC = 48 * 3600
VARIANTS = {
    "CAP48": {},
    "CAP48_PYR3": {"pyramid_cap": 3},
    "CAP48_PYR2": {"pyramid_cap": 2},
    "CAP48_H4F": {"filter": "H4_COUNTER_1USD"},
    "CAP48_GAP0": {"filter": "H1_H4_GAP_LT0"},
    "CAP48_H4F_PYR3": {"filter": "H4_COUNTER_1USD", "pyramid_cap": 3},
    # Diagnostic only: isolate pure cap P&L from the frozen PF_KILL governance.
    "CAP48_NOKILL": {"disable_pf_kill": True},
    "CAP48_H4F_PYR3_NOKILL": {"filter": "H4_COUNTER_1USD", "pyramid_cap": 3,
                              "disable_pf_kill": True},
    # Causal weekend flatten (Friday >= 16:00 UTC) removes calendar gap-slips.
    "CAP48_WKND": {"weekend_flatten": True},
    "CAP48_WKND_NOKILL": {"weekend_flatten": True, "disable_pf_kill": True},
    "CAP48_WKND_H4F_PYR3": {"weekend_flatten": True, "filter": "H4_COUNTER_1USD",
                            "pyramid_cap": 3},
    "CAP48_WKND_H4F_PYR3_NOKILL": {"weekend_flatten": True, "filter": "H4_COUNTER_1USD",
                                   "pyramid_cap": 3, "disable_pf_kill": True},
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--variants", default=",".join(VARIANTS))
    ap.add_argument("--modes", default="AUTONOMOUS_GS,FROZEN_CANDIDATES")
    ap.add_argument("--arms", default="A,B")
    args = ap.parse_args()
    variants = [v for v in args.variants.split(",") if v in VARIANTS]
    modes = args.modes.split(",")
    arms = args.arms.split(",")
    OUT.mkdir(parents=True, exist_ok=True)
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    trend = b6.tick_h1_trend(ts, mid)
    h4 = h4_bars(ts, mid)
    h4_diff, h4_atr = per_second_h4(ts, h4)
    h1 = _bars(ts, mid, 3600)
    h1_diff, _ = per_second_h4(ts, h1)
    gap = np.full(len(ts), np.nan, dtype=np.float64)
    ok = np.isfinite(h1_diff) & np.isfinite(h4_diff) & np.isfinite(h4_atr) & (h4_atr > 0)
    gap[ok] = (h1_diff[ok] - h4_diff[ok]) / h4_atr[ok]
    fmap = make_filters(h4_diff, h4_atr, gap)

    out_path = OUT / "reports_cap48.json"
    all_reports: dict[str, Any] = (
        json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {
            "config_hash": fc2.HASH_V2, "cap_sec": CAP_SEC,
            "ticks": {"raw": d["raw_ticks"], "1s_rows": len(ts),
                      "from_utc": datetime.fromtimestamp(int(ts[0]), timezone.utc).isoformat(),
                      "to_utc": datetime.fromtimestamp(int(ts[-1]), timezone.utc).isoformat(),
                      "median_spread_usd": round(float(np.median(ask - bid)), 3)},
            "prereg": "docs/V2-48H-CAP-PREREG-FA.md", "results": {},
        })
    all_reports.setdefault("results", {})
    for mode in modes:
        cands = b6.autonomous_gs_entries(ts, bid, ask, mid) if mode == "AUTONOMOUS_GS" else b6.frozen_candidates(ROOT)
        print(f"[cands] {mode}: {len(cands):,}", flush=True)
        for arm in arms:
            for vname in variants:
                spec = VARIANTS[vname]
                key = f"{mode}_{arm}_{vname}"
                ef = fmap[spec["filter"]] if "filter" in spec else None
                res = b6.run_tick_engine(ts, bid, ask, trend, cands, arm, mode=mode,
                                         entry_filter=ef, max_basket_hold_sec=CAP_SEC,
                                         pyramid_cap=spec.get("pyramid_cap"),
                                         disable_pf_kill=spec.get("disable_pf_kill", False),
                                         weekend_flatten=spec.get("weekend_flatten", False))
                rep = summarize(res, ts, bid, ask)
                rep["variant"] = vname
                # Every >48h calendar hold must be caused solely by a feed gap
                # (market closed: no executable tick between the 48h deadline and close).
                gap_slips = 0
                for b in res["baskets"]:
                    if b["hold_min"] / 60.0 > 48.0:
                        dl = b["open_ts"] + CAP_SEC
                        nxt = int(ts[min(np.searchsorted(ts, dl, side="left"), len(ts) - 1)])
                        if nxt >= b["close_ts"]:
                            gap_slips += 1
                rep["n_gt48h_feed_gap_only"] = gap_slips
                if spec.get("weekend_flatten"):
                    assert rep["n_gt48h"] == 0 and rep["max_basket_hold_h"] <= 48.01, key
                else:
                    assert rep["n_gt48h"] == gap_slips, f"cap missed an executable tick in {key}"
                all_reports["results"][key] = rep
                write_csv(OUT / f"baskets_{key}.csv", res["baskets"])
                write_csv(OUT / f"legs_{key}.csv", res["legs"])
                print(f"[{key}] {rep['verdict']} | baskets={rep['n_baskets']} legs={rep['n_legs']} "
                      f"net={rep['net']} PF={rep['pf_legs']} float={rep['worst_floating_open']} "
                      f"cap_closed={rep['n_time_cap_closed']} cap_pnl={rep['time_cap_pnl_usd']} "
                      f"maxhold={rep['max_basket_hold_h']}h pyr_blocked={rep['n_pyramid_blocked']}",
                      flush=True)
    out_path.write_text(json.dumps(all_reports, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[done] {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
