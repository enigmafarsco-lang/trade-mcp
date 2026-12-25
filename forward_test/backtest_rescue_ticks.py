#!/usr/bin/env python3
"""Test AbandonedBasketRescue on 6-month real ticks WITHOUT changing entries or normal TP.

Baseline = exact frozen v2.0 engine (ValidatedF1GateV2, Arm A/B VWAP TP, v2 governance,
natural exits where present) replayed on Dukascopy 1s ticks.
Rescue  = identical run plus AbandonedBasketRescue (age>48h, float<-100p, H4 |grad|>2.0
          against basket) evaluated at 1-minute cadence on strictly closed H4 bars.

FROZEN_V2 untouched; research only; no paper/live.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import abandoned_basket_rescue as abr  # noqa: E402
import backtest_6m_ticks as b6  # noqa: E402
import backtest_v3_ticks as b3  # noqa: E402
import tick_data_6m as td  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "runs_rescue_ticks"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    print("[bars] causal closed H1/H4 gradients...", flush=True)
    bars = b3.build_bars(ts, mid)
    h4_grad, h4_idx = bars["h4_grad"], bars["h4_idx"]
    trend = b6.tick_h1_trend(ts, mid)
    rescue = abr.AbandonedBasketRescue()
    streams = {
        "AUTONOMOUS_GS": b6.autonomous_gs_entries(ts, bid, ask, mid),
        "FROZEN_CANDIDATES": b6.frozen_candidates(ROOT),
        "AMIR_SEP": b3.amir_sep_candidates(),
    }
    results: dict[str, Any] = {}
    for sname, cands in streams.items():
        for arm in ("A", "B"):
            for variant, use_rescue in (("BASELINE", False), ("RESCUE", True)):
                key = f"{sname}_{arm}_{variant}"
                r = b6.run_tick_engine(
                    ts, bid, ask, trend, cands, arm, mode=sname,
                    rescue=rescue if use_rescue else None,
                    h4_grad=h4_grad if use_rescue else None,
                    h4_idx=h4_idx if use_rescue else None,
                )["report"]
                results[key] = r
                print(f"[{key}] net={r['net']} PF={r['pf_legs']} baskets={r['n_baskets']} "
                      f"legs={r['n_legs']} MaxDD={r['maxdd_closed']} "
                      f"float={r['worst_floating_open']} reasons={r['close_reasons']}", flush=True)
    (OUT / "reports_rescue_ticks.json").write_text(
        json.dumps({"ticks": {"raw": d["raw_ticks"], "1s_rows": len(ts)},
                    "rescue_params": {"min_age_hours": rescue.min_age_hours,
                                      "abandonment_pips": rescue.abandonment_pips,
                                      "gradient_threshold": rescue.gradient_threshold,
                                      "pip_size": rescue.pip_size,
                                      "cadence": "1 minute"},
                    "results": results}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
