#!/usr/bin/env python3
"""Six-month trend-day test of the user's two saved CFAR-tab profiles.

Question (user): "I tested this CFAR technique selectively on some days over
the past six months; every month has days of this kind." So the right lens is
per-day, not full-month: classify each UTC day by regime (MA850/5000 cross
count = sine detector, day range, net move) and report each motor's trades /
PF per day for Jul-Dec 2026 (Dukascopy 1s ticks).

Motors (studio Motors-tab semantics, trade_mcp.motors):
  vc35     : vc-jooon35 verbatim (GS4 lb100 thr1500, align on, GS1 off)
  vc4_lb200: vc-jooon4 verbatim except GS1 lookback = ma3_grad_lookback (200)
             instead of direction_lookback (4) -- the saved per-chart key.

Run:
  .venv/bin/python scripts/shape_six_months.py
"""
from __future__ import annotations

import json
import pickle
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.motors import _ma_array, _prefix, run_motors, summarize  # noqa: E402

MONTH_FILES = {
    "2026-07": "/tmp/2026-07-ticks.pkl",
    "2026-08": "/tmp/2026-08-ticks.pkl",
    "2026-09": "/tmp/sep_ticks.pkl",
    "2026-10": "/tmp/2026-10-ticks.pkl",
    "2026-11": "/tmp/2026-11-ticks.pkl",
    "2026-12": "/tmp/2026-12-ticks.pkl",
}

CONFIGS = {
    "vc35": {"ma1": 700, "ma2": 5000, "dir_lb": 4, "exit_lb": 200, "ma4": 20,
             "gs_thr_on": False, "gs4_thr": 1500, "gs4_lb": 100, "gs4_avg": 4,
             "gs4_sum": 1000, "align": True, "oppose": False,
             "exit_mode": "xflip", "lot": 0.1},
    "vc4_lb200": {"ma1": 850, "ma2": 5000, "dir_lb": 4, "exit_lb": 200, "ma4": 20,
                  "gs_thr_on": True, "gs_thr": 1300, "gs_acc": True, "gs_lb": 200,
                  "gs_avg": 4, "gs_sum": 1000, "gs4_thr": 250, "gs4_lb": 20,
                  "gs4_avg": 4, "gs4_sum": 1000, "align": False, "oppose": False,
                  "exit_mode": "xflip", "lot": 0.1},
}


def day_stats(rows):
    """Per-UTC-day regime stats: range, net move, MA850/5000 cross count."""
    mids = [(b + a) / 2.0 for _ts, b, a in rows]
    n = len(mids)
    pref = _prefix(mids)
    ma_f = _ma_array(pref, 850, n)
    ma_s = _ma_array(pref, 5000, n)
    days = {}
    last_sign = 0
    for i, (ts, _b, _a) in enumerate(rows):
        day = datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
        d = days.get(day)
        if d is None:
            d = days[day] = {"day": day, "n": 0, "hi": mids[i], "lo": mids[i],
                             "first": mids[i], "last": mids[i], "crosses": 0}
        d["n"] += 1
        d["last"] = mids[i]
        if mids[i] > d["hi"]:
            d["hi"] = mids[i]
        if mids[i] < d["lo"]:
            d["lo"] = mids[i]
        mf, ms = ma_f[i], ma_s[i]
        if mf is not None and ms is not None:
            s = 1 if mf > ms else (-1 if mf < ms else 0)
            if s != 0:
                if last_sign != 0 and s != last_sign:
                    d["crosses"] += 1
                last_sign = s
    for d in days.values():
        d["range"] = round(d["hi"] - d["lo"], 2)
        d["net"] = round(d["last"] - d["first"], 2)
        del d["hi"], d["lo"], d["first"], d["last"]
    return days


def regime(d):
    if d["crosses"] >= 10:
        return "sine"
    if d["crosses"] <= 3 and d["range"] >= 40:
        return "trend"
    return "mid"


def main():
    out = {}
    for month, path in MONTH_FILES.items():
        ticks = pickle.loads(Path(path).read_bytes())
        rows = [(float(t.ts), float(t.bid), float(t.ask)) for t in ticks]
        del ticks
        stats = day_stats(rows)
        motors_cfg = [
            {"id": cid, "name": cid, "type": "cfar_user", "enabled": True,
             "priority": i + 1, "params": params}
            for i, (cid, params) in enumerate(CONFIGS.items())
        ]
        results = run_motors(rows, motors_cfg)
        by_day = defaultdict(dict)
        month_out = {"days": stats, "motors": {}}
        for m in results:
            per_day = defaultdict(list)
            for t in m["trades"]:
                day = datetime.fromtimestamp(t["entry_ts"], timezone.utc).date().isoformat()
                per_day[day].append(t)
            month_out["motors"][m["id"]] = {
                "summary": m["summary"], "funnel": m["funnel"],
                "per_day": {d: summarize(ts) for d, ts in sorted(per_day.items())},
                "trades": m["trades"],
            }
            for d, s in month_out["motors"][m["id"]]["per_day"].items():
                by_day[d][m["id"]] = s
        out[month] = month_out
        # regime aggregates
        agg = {}
        for d, dst in stats.items():
            r = regime(dst)
            agg.setdefault(r, {"days": 0})
            agg[r]["days"] += 1
            for cid in CONFIGS:
                s = by_day.get(d, {}).get(cid)
                a = agg[r].setdefault(cid, {"trades": 0, "net": 0.0, "wins": 0})
                if s:
                    a["trades"] += s["trades"]
                    a["net"] += s["net_usd"]
                    a["wins"] += s["wins"]
        month_out["regime_agg"] = agg
        print(f"[{month}] " + " | ".join(
            f"{cid}: n={month_out['motors'][cid]['summary']['trades']} "
            f"net={month_out['motors'][cid]['summary']['net_usd']} "
            f"PF={month_out['motors'][cid]['summary']['pf']}" for cid in CONFIGS), flush=True)
        del rows
    Path("/tmp/shape_six_months.json").write_text(json.dumps(out, ensure_ascii=False))
    print("wrote /tmp/shape_six_months.json")


if __name__ == "__main__":
    main()
