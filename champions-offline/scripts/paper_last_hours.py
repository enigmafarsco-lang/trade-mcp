#!/usr/bin/env python3
"""Paper check of the LIVE champion algorithm over the last N hours.

Uses the same layout the live trader uses (children candles + bad-hour
buckets, from champions_live_trader.compute_layout) and replays ONLY the
last N hours plus a short warm-up, so it finishes in seconds once the
layout exists. Live config: mothers + ten sequential children + bad-hour
removal, 3-loss chain OFF.

Layout source (first match):
  1. --layout FILE
  2. champions-offline/live_state/layout.json        (gold, live state)
  3. champions-offline/live_state_brent/layout.json  (brent, live state)
  4. otherwise computed ONCE from the full CSV and saved to ~/paper_layout_<SYM>.json

Times: the CSV clock is treated as UTC (same convention as the layout).
Tehran = UTC+03:30.
"""
from __future__ import annotations

import argparse
import bisect
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]          # champions-offline/
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT.parent / "src"))
import champions_offline_report as cor  # noqa: E402
import child_no_return_analysis as cna  # noqa: E402
import champions_live_trader as clt  # noqa: E402

TEHRAN = ZoneInfo("Asia/Tehran")


def default_layout_path(symbol: str) -> Path:
    sub = "live_state_brent" if "BRN" in symbol.upper() else "live_state"
    return ROOT / sub / "layout.json"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    ap.add_argument("--csv", required=True, help="M1 CSV of the symbol (full history)")
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--hours", type=float, default=16.0)
    ap.add_argument("--warmup-days", type=float, default=21.0,
                    help="engine needs ~2 weeks of context; 21 days matches the full-history run")
    ap.add_argument("--layout", default=None)
    ap.add_argument("--risk", type=float, default=1.5)
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()

    csv_path = Path(a.csv).expanduser()
    bars, spreads, idx = cna.load_bars(csv_path)
    spec = cor.load_spec(csv_path, None)
    anchor = float(bars[-1][0]) + 60.0            # end of last closed M1 bar
    lo = anchor - a.hours * 3600.0                # window start
    slo = lo - a.warmup_days * 86400.0            # replay start (warm-up)
    print(f"CSV last bar: {datetime.fromtimestamp(anchor - 60, tz=timezone.utc):%Y-%m-%d %H:%M} UTC "
          f"({len(bars):,} bars)", flush=True)
    print(f"window: {datetime.fromtimestamp(lo, tz=timezone.utc):%Y-%m-%d %H:%M} .. "
          f"{datetime.fromtimestamp(anchor, tz=timezone.utc):%Y-%m-%d %H:%M} UTC  "
          f"(Tehran {datetime.fromtimestamp(lo, tz=TEHRAN):%H:%M} .. "
          f"{datetime.fromtimestamp(anchor, tz=TEHRAN):%H:%M})", flush=True)

    # ---- layout (live algorithm) ----------------------------------------
    cached = Path.home() / f"paper_layout_{a.symbol}.json"
    if a.layout:
        lp = Path(a.layout).expanduser()
    else:
        lp = next((c for c in (default_layout_path(a.symbol), cached) if c.exists()),
                  default_layout_path(a.symbol))
    if lp.exists():
        layout = json.loads(lp.read_text(encoding="utf-8"))
        print(f"layout: {lp}  (mothers={layout.get('mothers')})", flush=True)
    else:
        lp = cached
        print("layout: not found -> computing ONCE from full history "
              "(slow, only the first time)…", flush=True)
        layout = clt.compute_layout(bars, spreads, idx, spec, symbol=a.symbol,
                                    risk_pct=a.risk, capital=a.capital,
                                    commission=a.commission)
        lp.write_text(json.dumps(layout, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"layout saved: {lp}", flush=True)
    if layout.get("symbol") and layout["symbol"] != a.symbol:
        print(f"WARNING: layout symbol {layout['symbol']} != {a.symbol}", flush=True)
    candles = sorted((int(k), float(v)) for k, v in layout["candles"].items())
    bad = {s: set(int(b) for b in layout["bad_buckets"].get(s, [])) for s, _tz, _ot in clt.SESSIONS}
    print("children: " + ", ".join(f"c{x}:{m:g}x" for x, m in candles), flush=True)
    print("bad buckets: " + " | ".join(f"{s} {sorted(bad[s])}" for s in bad), flush=True)

    # ---- replay only warm-up + window -----------------------------------
    i0 = bisect.bisect_left(idx, slo)
    sb, ss, sidx = bars[i0:], spreads[i0:], idx[i0:]
    min_h1_atr = 5.0 if "XAU" in a.symbol.upper() else float(bars[-1][4]) * 0.0015
    factory = lambda: cor.ChampionsPaperEngine(  # noqa: E731
        spec=spec, enable_accel_engines=False, risk_pct=a.risk,
        min_h1_atr=min_h1_atr, initial_capital_usd=a.capital)
    res = cor.replay(sb, ss, engine_factory=factory, commission_per_lot=a.commission)

    moms = []
    for t in res.trades:
        op = float(t["opened_at"])
        if op < lo:
            continue
        e = dict(t)
        e["_rel"] = {s: clt.rel_bucket(op, tz, ot) for s, tz, ot in clt.SESSIONS}
        got = cna.r_path(sb, sidx, t)
        stop = t.get("initial_stop_dist_price") or 0.0
        vol = t.get("volume") or 0.0
        e["_conv"] = (t["initial_risk_usd"] / (stop * vol)) if vol and stop else 100.0
        e["_oi"], e["_path"] = got if got else (bisect.bisect_left(sidx, int(op)), None)
        e["_bad"] = any(e["_rel"][s] in bad[s] for s in bad)
        moms.append(e)
    moms.sort(key=lambda t: t["opened_at"])

    def child_net(m, x):
        j = m["_oi"] + x
        sc = (ss[j] if j < len(ss) else 0.30) * (m.get("volume") or 0.0) * m["_conv"]
        return (m["_path"][-1] - m["_path"][x]) * m["initial_risk_usd"] - sc

    # children per mother (sequential rule, same as the stats script)
    for m in moms:
        m["_kids"] = []
        if m["_bad"] or not m["_path"]:
            continue
        last = len(m["_path"]) - 1
        blocked = False
        for x, mult in candles:
            if blocked:
                continue
            if x < last and m["_path"][x] > 0.0:
                m["_kids"].append((x, mult, mult * child_net(m, x)))
            else:
                blocked = True

    # ---- report ----------------------------------------------------------
    print(f"\nmothers replayed (warm-up incl.): {len(res.trades)}  |  "
          f"opened in window: {len(moms)}", flush=True)
    print(f"\n{'open UTC':<12}{'Tehran':<13}{'mother $':>10} {'bad-hour':<9}"
          f"{'status':<18}{'kids':>5}{'kids $':>10}", flush=True)
    for m in moms:
        ut = datetime.fromtimestamp(float(m["opened_at"]), tz=timezone.utc)
        th = ut.astimezone(TEHRAN)
        status = "SKIPPED bad-hour" if m["_bad"] else "TRADED"
        kids_usd = sum(k[2] for k in m["_kids"])
        print(f"{ut:%m-%d %H:%M}    {th:%m-%d %H:%M}    {m['net_after_cost_usd']:>+10.2f} "
              f"{'yes' if m['_bad'] else 'no':<9}{status:<18}{len(m['_kids']):>5}"
              f"{kids_usd:>+10.2f}", flush=True)

    traded = [m for m in moms if not m["_bad"]]
    kids = [k for m in traded for k in m["_kids"]]
    m_net = sum(m["net_after_cost_usd"] for m in traded)
    m_won = sum(1 for m in traded if m["net_after_cost_usd"] > 0)
    k_usd = sum(k[2] for k in kids)
    k_won = sum(1 for k in kids if k[2] > 0)
    summary = {
        "symbol": a.symbol, "hours": a.hours,
        "window_utc": [datetime.fromtimestamp(lo, tz=timezone.utc).isoformat(),
                       datetime.fromtimestamp(anchor, tz=timezone.utc).isoformat()],
        "mothers_in_window": len(moms),
        "mothers_skipped_bad_hour": len(moms) - len(traded),
        "mothers_traded": len(traded),
        "mothers_traded_won": m_won,
        "mothers_traded_lost": len(traded) - m_won,
        "mother_net_usd": round(m_net, 2),
        "child_entries": len(kids),
        "child_entries_won": k_won,
        "child_entries_lost": len(kids) - k_won,
        "child_net_usd": round(k_usd, 2),
        "total_orders": len(traded) + len(kids),
        "total_net_usd": round(m_net + k_usd, 2),
    }
    print("\n=== SUMMARY (live config: bad-hour ON, chain OFF) ===", flush=True)
    print(f"mothers in window : {summary['mothers_in_window']}  "
          f"(skipped bad-hour {summary['mothers_skipped_bad_hour']}, traded {summary['mothers_traded']})", flush=True)
    print(f"traded mothers    : won {m_won} / lost {len(traded) - m_won}  "
          f"(win% = {m_won}/{len(traded)} traded mothers)" if traded else "traded mothers    : 0", flush=True)
    print(f"child entries     : {len(kids)}  won {k_won} / lost {len(kids) - k_won}", flush=True)
    print(f"mother net $      : {m_net:+.2f}", flush=True)
    print(f"child net $       : {k_usd:+.2f}", flush=True)
    print(f"TOTAL net $       : {m_net + k_usd:+.2f}", flush=True)
    print(f"TOTAL ORDERS      : {summary['total_orders']}  (= traded mothers + child entries)", flush=True)

    if a.out:
        Path(a.out).expanduser().write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\nwrote {a.out}", flush=True)


if __name__ == "__main__":
    main()
