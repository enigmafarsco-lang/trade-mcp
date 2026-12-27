#!/usr/bin/env python3
"""Exploratory scan: can a NEW pre-registered config (smaller TP delta + 48h cap)
keep baskets <= 48h while staying profitable on 7 months of real ticks?

This does NOT touch FROZEN_V2 (delta is passed explicitly as an override and
labelled RESEARCH_V3_* in the output).  Diagnostic only, ORDERS=0.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1]),
                str(Path(__file__).resolve().parents[1] / "forward_test")]

import backtest_6m_ticks as b6  # noqa: E402
import tick_data_7m as td  # noqa: E402

from scripts.v2_entry_filter_7m import OUT  # noqa: E402

DELTAS = (15.0, 25.0, 35.0, 50.0)
CAP_SEC = 48 * 3600


def _monthly_net(bs: list[dict]) -> dict[str, float]:
    acc: dict[str, float] = defaultdict(float)
    for b in bs:
        m = datetime.fromtimestamp(int(b["open_ts"]), timezone.utc).strftime("%Y-%m")
        acc[m] += float(b["net_pnl_usd"])
    return {m: round(v, 2) for m, v in acc.items()}


def main() -> int:
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    trend = b6.tick_h1_trend(ts, mid)
    cands = b6.autonomous_gs_entries(ts, bid, ask, mid)
    out = {"note": "RESEARCH_V3_* (delta override + 48h cap + PF_KILL disabled); "
                   "NOT FROZEN_V2 a4b312c6...", "deltas": {}}
    for delta in DELTAS:
        res = b6.run_tick_engine(ts, bid, ask, trend, cands, "B", mode="AUTONOMOUS_GS",
                                 max_basket_hold_sec=CAP_SEC, disable_pf_kill=True,
                                 delta_override_pips=delta)
        r = res["report"]
        bs = res["baskets"]
        out["deltas"][str(delta)] = {
            "config": f"RESEARCH_V3_DELTA_{delta:g}_CAP48H",
            "n_baskets": r["n_baskets"], "n_legs": r["n_legs"],
            "net": r["net"], "pf_legs": r["pf_legs"], "wr_leg_pct": r["wr_leg_pct"],
            "maxdd_closed": r["maxdd_closed"], "worst_floating_open": r["worst_floating_open"],
            "max_basket_hold_h": round(max((b["hold_min"] / 60.0 for b in bs), default=0.0), 2),
            "n_gt48h": sum(1 for b in bs if b["hold_min"] / 60.0 > 48.0),
            "n_gt24h": sum(1 for b in bs if b["hold_min"] / 60.0 > 24.0),
            "n_time_cap_closed": sum(1 for b in bs if b["close_reason"] == "TIME_CAP_48H"),
            "time_cap_pnl_usd": round(sum(b["net_pnl_usd"] for b in bs
                                          if b["close_reason"] == "TIME_CAP_48H"), 2),
            "monthly_open": dict(sorted(_monthly_net(bs).items())),
        }
        x = out["deltas"][str(delta)]
        print(f"[delta={delta:g}] baskets={x['n_baskets']} legs={x['n_legs']} "
              f"net={x['net']} PF={x['pf_legs']} float={x['worst_floating_open']} "
              f"cap_closed={x['n_time_cap_closed']} cap_pnl={x['time_cap_pnl_usd']} "
              f"maxhold={x['max_basket_hold_h']}h >48h={x['n_gt48h']}", flush=True)
    (OUT / "reports_cap48_delta_scan.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
