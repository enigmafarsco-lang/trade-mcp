#!/usr/bin/env python3
"""Full 7-month (Jun–Dec 2026) month-by-month comparison: FROZEN_V2 baseline vs V3-48H-CAP.

Uses the same gitignored 7-month Dukascopy 1s cache as the earlier studies
(data/dukascopy_2026/cache_1s_7m.npz, built from the 29 weekly files w23..w51).
No paper/live, ORDERS=0; FROZEN_V2 config untouched.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "forward_test"))

import backtest_6m_ticks as b6  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import frozen_config_v3_48h as fc3  # noqa: E402
import tick_data_7m as td  # noqa: E402

from forward_test.v3_48h_engine import evaluate_pass, run_v3  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v3_48h"


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def monthly(legs: list[dict[str, Any]], baskets: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Month-of-open breakdown: basket/leg counts, net, leg PF, >24h/>48h, max hold."""
    bm: dict[str, dict[str, float]] = defaultdict(
        lambda: {"n_baskets": 0, "n_legs": 0, "net_usd": 0.0,
                 "gt24h": 0, "gt48h": 0, "max_hold_h": 0.0})
    lm: dict[str, dict[str, float]] = defaultdict(lambda: {"gp": 0.0, "gl": 0.0, "win": 0, "n": 0})
    for b in baskets:
        m = datetime.fromtimestamp(int(b["open_ts"]), timezone.utc).strftime("%Y-%m")
        d = bm[m]
        d["n_baskets"] += 1
        d["n_legs"] += int(b["n_legs"])
        d["net_usd"] += float(b["net_pnl_usd"])
        h = float(b["hold_min"]) / 60.0
        d["gt24h"] += int(h > 24.0)
        d["gt48h"] += int(h > 48.0)
        d["max_hold_h"] = max(d["max_hold_h"], h)
    for lg in legs:
        m = datetime.fromtimestamp(int(lg["entry_ts"]), timezone.utc).strftime("%Y-%m")
        p = float(lg["net_pnl_usd"])
        lm[m]["n"] += 1
        lm[m]["gp"] += max(p, 0.0)
        lm[m]["gl"] += max(-p, 0.0)
        lm[m]["win"] += int(p > 0)
    out = {}
    for m, d in sorted(bm.items()):
        pf = lm[m]["gp"] / lm[m]["gl"] if lm[m]["gl"] > 0 else 99.0
        out[m] = {
            "n_baskets": int(d["n_baskets"]), "n_legs": int(d["n_legs"]),
            "net_usd": round(d["net_usd"], 2), "pf_legs": round(pf, 2),
            "wr_leg_pct": round(100.0 * lm[m]["win"] / lm[m]["n"], 2) if lm[m]["n"] else 0.0,
            "gt24h": int(d["gt24h"]), "gt48h": int(d["gt48h"]),
            "max_hold_h": round(d["max_hold_h"], 2),
        }
    return out


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    fc3.verify_lock_v3_48h(auto_create=False)
    fc2.verify_lock_v2(auto_create=False)
    d = td.load_ticks_1s()
    ts, bid, ask, mid = d["ts"], d["bid"], d["ask"], d["mid"]
    trend = b6.tick_h1_trend(ts, mid)
    cands = b6.autonomous_gs_entries(ts, bid, ask, mid)
    print(f"[7m] {len(ts):,} 1s rows, {len(cands):,} AUTONOMOUS_GS candidates", flush=True)
    out: dict[str, Any] = {
        "engine": "V3-48H-CAP", "config_hash": fc3.HASH_V3, "base_v2_hash": fc2.HASH_V2,
        "data": "Dukascopy XAUUSD 1s, 2026-06-04..2026-12-23 UTC (29 weekly files w23..w51)",
        "1s_rows": len(ts), "raw_ticks": d["raw_ticks"], "orders": 0, "arms": {},
    }
    for arm in ("A", "B"):
        v3 = run_v3(ts, bid, ask, trend, cands, arm, mode="AUTONOMOUS_GS")
        base = b6.run_tick_engine(ts, bid, ask, trend, cands, arm, mode="AUTONOMOUS_GS")
        write_csv(OUT / f"baskets_FULL7M_{arm}_v3.csv", v3["baskets"])
        write_csv(OUT / f"legs_FULL7M_{arm}_v3.csv", v3["legs"])
        write_csv(OUT / f"baskets_FULL7M_{arm}_base.csv", base["baskets"])
        write_csv(OUT / f"legs_FULL7M_{arm}_base.csv", base["legs"])
        br = base["report"]
        br["max_basket_hold_h"] = round(max((b["hold_min"] / 60.0 for b in base["baskets"]), default=0.0), 2)
        br["n_gt48h"] = sum(1 for b in base["baskets"] if b["hold_min"] / 60.0 > 48.0)
        br["n_gt24h"] = sum(1 for b in base["baskets"] if b["hold_min"] / 60.0 > 24.0)
        out["arms"][arm] = {
            "v3": v3["report"], "baseline": br, "pass_check": evaluate_pass(v3["report"]),
            "v3_monthly": monthly(v3["legs"], v3["baskets"]),
            "baseline_monthly": monthly(base["legs"], base["baskets"]),
        }
        x, y = br, v3["report"]
        print(f"[{arm}] BASE {x['n_baskets']} baskets net={x['net']} PF={x['pf_legs']} "
              f">48h={x['n_gt48h']} maxh={x['max_basket_hold_h']}h || "
              f"V3 {y['n_baskets']} baskets net={y['net']} PF={y['pf_legs']} "
              f">48h={y['n_gt48h']} maxh={y['max_basket_hold_h']}h "
              f"float={y['worst_floating_open']} PASS={out['arms'][arm]['pass_check']['passed']}", flush=True)
    (OUT / "full7m_v3.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[done] {OUT / 'full7m_v3.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
