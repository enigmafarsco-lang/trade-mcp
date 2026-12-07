#!/usr/bin/env python3
"""Evaluate the pre-registered Exp1 (monthly candidate selection) and Exp2 (hour filter).

Implements EXACTLY the rules frozen in docs/AI-ADAPTIVE-PROTOCOL.md and
docs/HOURS-ANALYSIS.md (2026-12-07). No tuning is allowed after the fact.

Input: the champions-offline year-replay cache JSON produced by
`champions_offline_report.py --breakdown monthly --variants ...`
(default: /tmp/champions-kit/champions-offline/champions_year_cache.json)

Selection window: trades with closed_at < 2026-07-01 UTC
Confirmation window: trades with closed_at >= 2026-07-01 UTC
"""
from __future__ import annotations
import argparse
import collections
import json
import math
from datetime import datetime, timezone

SEL_END = 1782864000.0   # 2026-07-01 00:00:00 UTC (calendar.timegm(2026,7,1))
MONTHS = ["2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06",
          "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
CONFIRM = MONTHS[MONTHS.index("2026-07"):]
FIRST_DECISION = "2026-02"   # needs two trailing months of selection history
CANDIDATES = ["baseline", "pyramid_1r", "pyramid_05r", "pyramid15r", "pyramid1r_arm12",
              "pyramid1r_frac05", "adx_no_cap", "trail_arm12", "nocap_pyr1r_arm12",
              "nocap_arm12_chand25", "adx_min15", "adx_cap45"]



def _net(t):
    if "net_after_cost_usd" in t and t["net_after_cost_usd"] is not None:
        return float(t["net_after_cost_usd"])
    n = float(t.get("net_pnl_usd", 0.0))
    return n - float(t.get("commission_usd", 0.0))

def _ts(tr, key):
    v = tr.get(key)
    if v is None:
        return None
    return float(v) if isinstance(v, (int, float)) else datetime.strptime(str(v), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()

def month_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")

def month_stats(trades):
    by = collections.defaultdict(list)
    for t in trades:
        ct = _ts(t, "closed_at") or _ts(t, "opened_at") or _ts(t, "entry_ts") or _ts(t, "exit_ts")
        if ct is None:
            continue
        by[month_of(ct)].append(_net(t))
    out = {}
    for m, pnls in by.items():
        gp = sum(p for p in pnls if p > 0)
        gl = -sum(p for p in pnls if p <= 0)
        out[m] = {"n": len(pnls), "net": round(sum(pnls), 2),
                  "pf": round(gp / gl, 3) if gl else (99.0 if gp else None),
                  "green": sum(1 for p in pnls if p > 0)}
    return out

def dd_usd(pnls):
    eq = peak = 0.0
    mdd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    return round(mdd, 2)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default="/tmp/champions-kit/champions-offline/champions_year_cache.json")
    args = ap.parse_args()
    d = json.load(open(args.cache, encoding="utf-8"))
    results = {r["variant"]: r for r in d.get("results", [])}
    print("cached variants:", sorted(results))

    trades_by = {v: r.get("trades", []) for v, r in results.items()}
    stats_by = {v: month_stats(trs) for v, trs in trades_by.items()}

    # ---------- per-variant monthly table ----------
    print("\n=== per-month net (all variants) ===")
    for v in CANDIDATES:
        if v not in stats_by:
            print(f"{v}: MISSING from cache")
            continue
        ms = stats_by[v]
        line = " ".join(f"{m}:{ms.get(m,{}).get('net',0.0):+.0f}" for m in MONTHS)
        tot = sum(ms.get(m, {}).get("net", 0.0) for m in MONTHS)
        print(f"{v:22s} {line} | YEAR {tot:+.2f}")

    # ---------- Exp1: monthly candidate selection (pre-registered rule) ----------
    print("\n=== Exp1: monthly selection (PF>=1.2 & n>=10 in trailing 2 months, else abstain) ===")
    sim_months = MONTHS[MONTHS.index(FIRST_DECISION):]
    totals = {"AI": 0.0, "always_pyramid_1r": 0.0, "always_baseline": 0.0, "oracle_best": 0.0}
    picks = []
    for m in sim_months:
        i = MONTHS.index(m)
        prev = MONTHS[i-2:i]
        perf = {}
        for v in CANDIDATES:
            if v not in stats_by:
                continue
            n = sum(stats_by[v].get(p, {}).get("n", 0) for p in prev)
            net = sum(stats_by[v].get(p, {}).get("net", 0.0) for p in prev)
            gp = 0.0; gl = 0.0
            for p in prev:
                # recompute pf from raw trades in those months (need trades, not monthly summary)
                gp += sum(max(0.0, _net(t)) for t in trades_by[v]
                          if (_ts(t, "closed_at") or _ts(t, "opened_at") or _ts(t, "entry_ts") or _ts(t, "exit_ts")) and month_of(_ts(t, "closed_at") or _ts(t, "opened_at") or _ts(t, "entry_ts") or _ts(t, "exit_ts")) == p)
                gl += sum(-min(0.0, _net(t)) for t in trades_by[v]
                          if (_ts(t, "closed_at") or _ts(t, "opened_at") or _ts(t, "entry_ts") or _ts(t, "exit_ts")) and month_of(_ts(t, "closed_at") or _ts(t, "opened_at") or _ts(t, "entry_ts") or _ts(t, "exit_ts")) == p)
            pf = gp / gl if gl else (99.0 if gp else 0.0)
            perf[v] = (n, net, pf)
        eligible = {v: p for v, p in perf.items() if p[0] >= 10 and p[2] >= 1.2 and p[1] > 0}
        if eligible:
            choice = max(eligible, key=lambda v: eligible[v][1])
        else:
            choice = None  # abstain
        pnl = stats_by.get(choice, {}).get(m, {}).get("net", 0.0) if choice else 0.0
        totals["AI"] += pnl
        totals["always_pyramid_1r"] += stats_by.get("pyramid_1r", {}).get(m, {}).get("net", 0.0)
        totals["always_baseline"] += stats_by.get("baseline", {}).get(m, {}).get("net", 0.0)
        totals["oracle_best"] += max((stats_by.get(v, {}).get(m, {}).get("net", 0.0) for v in CANDIDATES), default=0.0)
        picks.append((m, choice, round(pnl, 2)))
    for p in picks:
        print(p)
    for k, v in totals.items():
        print(f"{k:18s} total({FIRST_DECISION}..2026-12): {v:+.2f}")

    # ---------- Exp2: hour filter from selection, applied to confirmation ----------
    print("\n=== Exp2: selection-derived hour block vs unfiltered (confirmation 2026-07..2026-12) ===")
    for v in CANDIDATES:
        trs = trades_by.get(v)
        if not trs:
            continue
        sel_by_hour = collections.defaultdict(list)
        conf = []
        for t in trs:
            ct = _ts(t, "closed_at") or _ts(t, "opened_at") or _ts(t, "entry_ts") or _ts(t, "exit_ts")
            if ct is None:
                continue
            ot = _ts(t, "opened_at") or _ts(t, "entry_ts") or ct
            h = datetime.fromtimestamp(ot, tz=timezone.utc).hour
            p = _net(t)
            if ct < SEL_END:
                sel_by_hour[h].append(p)
            else:
                conf.append((h, p))
        blocked = []
        for h, pnls in sel_by_hour.items():
            if len(pnls) >= 15:
                gp = sum(p for p in pnls if p > 0); gl = -sum(p for p in pnls if p <= 0)
                pf = gp / gl if gl else (99.0 if gp else 0.0)
                if sum(pnls) < 0 and pf < 1.0:
                    blocked.append(h)
        net_u = sum(p for _, p in conf)
        net_f = sum(p for h, p in conf if h not in blocked)
        dd_u = dd_usd([p for _, p in conf])
        dd_f = dd_usd([p for h, p in conf if h not in blocked])
        print(f"{v:22s} blocked_h={sorted(blocked)} | unfiltered {net_u:+.2f} (DD {dd_u}) | filtered {net_f:+.2f} (DD {dd_f}) | n={len(conf)}")

if __name__ == "__main__":
    raise SystemExit(main())
