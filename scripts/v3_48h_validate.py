#!/usr/bin/env python3
"""Run the two independent pre-registered V3-48H-CAP validation passes.

Pass 1: Dukascopy real-tick holdout Oct–Dec 2026, AUTONOMOUS_GS entries.
Pass 2: Alpari 1s ticks Nov–Dec 2026, both frozen candidate stream and
        autonomous GS entries generated on that independent feed.
Compares V3-48H-CAP against FROZEN_V2 baseline on the exact same data/entries.
ORDERS=0, no paper/live.
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "forward_test"))

import backtest_6m_ticks as b6  # noqa: E402
import frozen_config_v2 as fc2  # noqa: E402
import frozen_config_v3_48h as fc3  # noqa: E402
import tick_data_7m as td  # noqa: E402

from forward_test.v3_48h_engine import evaluate_pass, run_v3  # noqa: E402
from trade_mcp.candle_replay import load_local_tick_files  # noqa: E402
from trade_mcp.motors import _norm_ticks, _resample_1s  # noqa: E402

OUT = ROOT / "forward_test" / "runs_v3_48h"
ALPARI = [ROOT / "history/2026-11/ticks.csv.gz", ROOT / "history/2026-12/ticks.csv.gz"]


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def slice_from(ts: np.ndarray, bid: np.ndarray, ask: np.ndarray, mid: np.ndarray,
               start_utc: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    cut = int(np.datetime64(start_utc, "s").astype(np.int64))
    a = int(np.searchsorted(ts, cut, side="left"))
    return ts[a:], bid[a:], ask[a:], mid[a:]


def monthly_open(bs: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    agg: dict[str, dict[str, float]] = {}
    for b in bs:
        m = datetime.fromtimestamp(int(b["open_ts"]), timezone.utc).strftime("%Y-%m")
        d = agg.setdefault(m, {"n_baskets": 0, "n_legs": 0, "net_usd": 0.0,
                               "gt24h": 0, "max_hold_h": 0.0})
        d["n_baskets"] += 1
        d["n_legs"] += int(b["n_legs"])
        d["net_usd"] += float(b["net_pnl_usd"])
        hold = float(b["hold_min"]) / 60.0
        d["gt24h"] += int(hold > 24.0)
        d["max_hold_h"] = max(d["max_hold_h"], hold)
    return {m: {k: round(v, 2) for k, v in d.items()} for m, d in sorted(agg.items())}


def one(key: str, ts: np.ndarray, bid: np.ndarray, ask: np.ndarray, mid: np.ndarray,
        cands: np.ndarray, arm: str, mode: str) -> dict[str, Any]:
    trend = b6.tick_h1_trend(ts, mid)
    v3 = run_v3(ts, bid, ask, trend, cands, arm, mode=mode)
    base = b6.run_tick_engine(ts, bid, ask, trend, cands, arm, mode=mode)
    for label, res in (("v3", v3), ("base", base)):
        key_out = f"{key}_{label}"
        write_csv(OUT / f"legs_{key_out}.csv", res["legs"])
        write_csv(OUT / f"baskets_{key_out}.csv", res["baskets"])
    v3r = v3["report"]
    br = base["report"]
    br["max_basket_hold_h"] = round(max((b["hold_min"] / 60.0 for b in base["baskets"]), default=0.0), 2)
    br["n_gt48h"] = sum(1 for b in base["baskets"] if b["hold_min"] / 60.0 > 48.0)
    br["n_gt24h"] = sum(1 for b in base["baskets"] if b["hold_min"] / 60.0 > 24.0)
    verdict = evaluate_pass(v3r)
    print(f"[{key}] V3 {v3r['verdict']} | baskets={v3r['n_baskets']} legs={v3r['n_legs']} "
          f"net={v3r['net']} PF={v3r['pf_legs']} float={v3r['worst_floating_open']} "
          f"maxhold={v3r['max_basket_hold_h']}h >48h={v3r['n_gt48h']} "
          f"cap={v3r['n_time_cap_closed']} wknd={v3r['n_weekend_flatten']} "
          f"PASS={verdict['passed']} || BASE net={br['net']} PF={br['pf_legs']} "
          f"maxhold={br['max_basket_hold_h']}h >48h={br['n_gt48h']}", flush=True)
    return {
        "v3": v3r, "baseline": br, "pass_check": verdict,
        "v3_monthly_open": monthly_open(v3["baskets"]),
        "baseline_monthly_open": monthly_open(base["baskets"]),
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    fc3.verify_lock_v3_48h(auto_create=False)
    fc2.verify_lock_v2(auto_create=False)
    out: dict[str, Any] = {
        "engine": "V3-48H-CAP", "config_hash": fc3.HASH_V3,
        "base_v2_hash": fc2.HASH_V2, "orders": 0,
        "prereg": "docs/V3-48H-CAP-PREREG-FA.md", "passes": {},
    }
    # ---- Pass 1: Dukascopy holdout Oct-Dec 2026 ----
    d = td.load_ticks_1s()
    ts, bid, ask, mid = slice_from(d["ts"], d["bid"], d["ask"], d["mid"], "2026-10-01T00:00:00")
    cands = b6.autonomous_gs_entries(ts, bid, ask, mid)
    out["passes"]["pass1_dukascopy_oct_dec"] = {
        "data": "Dukascopy XAUUSD 1s, 2026-10-01..2026-12-23 UTC",
        "1s_rows": len(ts), "n_candidates": len(cands), "arms": {},
    }
    print(f"[Pass 1] Dukascopy Oct-Dec: {len(ts):,} 1s rows, {len(cands):,} candidates", flush=True)
    for arm in ("A", "B"):
        out["passes"]["pass1_dukascopy_oct_dec"]["arms"][arm] = one(
            f"P1_GS_{arm}", ts, bid, ask, mid, cands, arm, "AUTONOMOUS_GS")

    # ---- Pass 2: Alpari 1s ticks Nov-Dec 2026 ----
    ticks = load_local_tick_files(ALPARI, max_ticks=10_000_000)
    rows = _resample_1s(_norm_ticks(ticks))
    ts = np.array([r[0] for r in rows], dtype=np.int64)
    bid = np.array([r[1] for r in rows], dtype=np.float64)
    ask = np.array([r[2] for r in rows], dtype=np.float64)
    mid = 0.5 * (bid + ask)
    print(f"[Pass 2] Alpari Nov-Dec: {len(ts):,} 1s rows", flush=True)
    p2 = {"data": "Alpari XAUUSD 1s (history/2026-11 + 2026-12/ticks.csv.gz)",
          "1s_rows": len(ts), "streams": {}}
    out["passes"]["pass2_alpari_nov_dec"] = p2
    fcand = b6.frozen_candidates(ROOT)
    fcand = fcand[np.array([int(x[0]) for x in fcand], dtype=np.int64) >= int(ts[0])]
    p2["streams"]["FROZEN_CANDIDATES"] = {"n_candidates": len(fcand), "arms": {}}
    for arm in ("A", "B"):
        p2["streams"]["FROZEN_CANDIDATES"]["arms"][arm] = one(
            f"P2_FROZEN_{arm}", ts, bid, ask, mid, fcand, arm, "FROZEN_CANDIDATES")
    gcand = b6.autonomous_gs_entries(ts, bid, ask, mid)
    p2["streams"]["AUTONOMOUS_GS"] = {"n_candidates": len(gcand), "arms": {}}
    for arm in ("A", "B"):
        p2["streams"]["AUTONOMOUS_GS"]["arms"][arm] = one(
            f"P2_GS_{arm}", ts, bid, ask, mid, gcand, arm, "AUTONOMOUS_GS")

    summary = {}
    for pname, pdata in out["passes"].items():
        items = [("main", pdata)] if "arms" in pdata else list(pdata.get("streams", {}).items())
        for sname, sdata in items:
            summary[f"{pname}/{sname}"] = {
                arm: v["pass_check"]["passed"] for arm, v in sdata["arms"].items()}
    out["summary"] = summary
    (OUT / "validation_v3_48h.json").write_text(
        json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[done] {OUT / 'validation_v3_48h.json'}\n[summary] {summary}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
