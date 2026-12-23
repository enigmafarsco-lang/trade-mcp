#!/usr/bin/env python3
"""
Builds data/phase33_amir_bundle.json for the Phase 33 vs Amir Replay App.
Exact Phase 33 Soft-KNN numbers + real ReportHistory-amir.csv trades + real 15m candles.
"""
import csv
import json
import math
import os
import pickle
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import phase33_adaptive_density_wf as p33


def parse_amir_csv(csv_path: Path):
    trades = []
    with csv_path.open("r", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        in_positions = False
        for row in reader:
            if not row:
                continue
            if row[0].strip() == "Positions":
                in_positions = True
                next(reader, None)  # skip header
                continue
            if not in_positions:
                continue
            if len(row) < 13:
                continue
            symbol = row[2].strip().upper()
            if not symbol.startswith("XAU"):
                continue
            side = row[3].strip().upper()
            if side not in ("BUY", "SELL"):
                continue
            try:
                t_open = datetime.strptime(row[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                t_close = datetime.strptime(row[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                vol = float(row[4].replace(" ", "").strip())
                p_open = float(row[5].replace(" ", "").strip())
                p_close = float(row[9].replace(" ", "").strip())
                comm = float(row[10].replace(" ", "").strip() or 0.0)
                swap = float(row[11].replace(" ", "").strip() or 0.0)
                profit = float(row[12].replace(" ", "").strip() or 0.0)
            except Exception:
                continue
            dt_open = datetime.fromtimestamp(t_open, tz=timezone.utc)
            m_map = {9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec"}
            month = m_map.get(dt_open.month)
            if dt_open.year != 2026 or month is None:
                continue
            trades.append({
                "month": month,
                "position_id": row[1].strip(),
                "direction": side,
                "volume": vol,
                "entry_ts": round(t_open, 3),
                "exit_ts": round(t_close, 3),
                "entry_price": p_open,
                "exit_price": p_close,
                "commission": comm,
                "swap": swap,
                "pnl": round(profit + comm + swap, 2),
                "pnl_raw": round(profit, 2),
            })
    return trades


def build_candles(ticks, tf_sec=900):
    candles = []
    cur_bucket = None
    o = h = l = c = 0.0
    for t in ticks:
        ts = float(t.ts)
        mid = (float(t.bid) + float(t.ask)) * 0.5
        b = int(ts // tf_sec) * tf_sec
        if cur_bucket is None:
            cur_bucket = b
            o = h = l = c = mid
        elif b != cur_bucket:
            candles.append([cur_bucket, round(o, 3), round(h, 3), round(l, 3), round(c, 3)])
            cur_bucket = b
            o = h = l = c = mid
        else:
            if mid > h:
                h = mid
            if mid < l:
                l = mid
            c = mid
    if cur_bucket is not None:
        candles.append([cur_bucket, round(o, 3), round(h, 3), round(l, 3), round(c, 3)])
    return candles


def simulate_with_exit_idx(pnls, pol):
    tp = pol["tp"]
    sl = pol["sl"]
    trail_act = pol.get("trail_act", 999.0)
    trail_r = pol.get("trail_r", 0.0)
    peak = 0.0
    min_p = 0.0
    for idx, p in enumerate(pnls):
        if p > peak:
            peak = p
        if p < min_p:
            min_p = p
        if p >= tp:
            return tp, min_p, idx, "TP"
        sl_floor = -sl
        if peak >= trail_act:
            sl_floor = max(sl_floor, peak * trail_r)
        if p <= sl_floor:
            return sl_floor, min_p, idx, ("TRAIL" if sl_floor > -sl else "SL")
    return (pnls[-1] if pnls else 0.0), min_p, max(0, len(pnls) - 1), "TIMEOUT"


def calc_stats(pnls):
    n = len(pnls)
    if n == 0:
        return {"n": 0, "wins": 0, "losses": 0, "wr": 0.0, "net": 0.0, "gp": 0.0, "gn": 0.0, "pf": 0.0}
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p <= 0)
    gp = sum(p for p in pnls if p > 0)
    gn = abs(sum(p for p in pnls if p < 0))
    pf = (gp / gn) if gn > 0 else 99.0
    return {
        "n": n,
        "wins": wins,
        "losses": losses,
        "wr": round(wins / n * 100.0, 1),
        "net": round(sum(pnls), 2),
        "gp": round(gp, 2),
        "gn": round(gn, 2),
        "pf": round(pf, 2),
    }


def main():
    monthly_ticks = p33.load_clean_monthly_ticks()
    monthly_trades = {}
    for m in ["Sep", "Oct", "Nov", "Dec"]:
        monthly_trades[m] = p33.extract_canonical_inceptions(m, monthly_ticks[m])
        print(f"[+] Extracted {m}: {len(monthly_trades[m])} Phase 33 inceptions")

    engine = p33.SoftKNNRegimeEngine()
    engine.fit_month_1(monthly_trades["Sep"])
    print(f"[+] Fitted Sep library: {len(engine.clusters)} clusters")

    our_trades = []
    our_monthly_stats = {}
    candles_by_month = {}

    for m in ["Oct", "Nov", "Dec"]:
        ticks = monthly_ticks[m]
        candles_by_month[m] = build_candles(ticks, tf_sec=900)
        m_trades = monthly_trades[m]
        cluster_pnl_map = {c["id"]: [] for c in engine.clusters}
        m_list = []
        for tr in m_trades:
            pol, assigned_c = engine.assign_soft_knn_policy(tr)
            res, mae, ex_off, ex_reason = simulate_with_exit_idx(tr["pnls"], pol)
            if assigned_c is not None:
                assigned_c["members"].append(tr)
                cluster_pnl_map[assigned_c["id"]].append(res)
                cid = assigned_c["id"]
            else:
                cid = 0
            ei = tr["tick_idx"]
            xi = min(len(ticks) - 1, ei + ex_off)
            t_en = ticks[ei]
            t_ex = ticks[xi]
            ep = float(t_en.ask) if tr["direction"] == "BUY" else float(t_en.bid)
            xp = float(t_ex.bid) if tr["direction"] == "BUY" else float(t_ex.ask)
            rec = {
                "id": f"P33-{m}-{len(m_list)+1}",
                "month": m,
                "direction": tr["direction"],
                "volume": 0.01,
                "entry_idx": ei,
                "exit_idx": xi,
                "entry_ts": round(float(t_en.ts), 3),
                "exit_ts": round(float(t_ex.ts), 3),
                "entry_price": round(ep, 3),
                "exit_price": round(xp, 3),
                "pnl_gross": round(res, 2),
                "pnl_b": round(res - 0.05, 2),
                "pnl_t": round(res - 0.50, 2),
                "mae": round(mae, 2),
                "cluster_id": cid,
                "policy": pol["name"],
                "exit_reason": ex_reason,
            }
            m_list.append(rec)
            our_trades.append(rec)

        for c in engine.clusters:
            pnl_list = cluster_pnl_map.get(c["id"], [])
            if len(pnl_list) >= 3 and sum(pnl_list) < 0:
                c["policy"] = p33.evaluate_cluster_best_policy(c["members"])

        our_monthly_stats[m] = {
            "broker": calc_stats([x["pnl_b"] for x in m_list]),
            "ticket": calc_stats([x["pnl_t"] for x in m_list]),
        }

    # Exact equity & Max Floating DD for Phase 33 OOS
    def eq_summary(key, comm):
        bal = 2000.0
        peak = 2000.0
        max_dd = 0.0
        pnls = []
        for x in our_trades:
            net_p = x["pnl_gross"] - comm
            pnls.append(net_p)
            low = bal + x["mae"] - comm
            if peak - low > max_dd:
                max_dd = peak - low
            bal += net_p
            if bal > peak:
                peak = bal
        st = calc_stats(pnls)
        st["final_bal"] = round(bal, 2)
        st["max_float_dd"] = round(max_dd, 2)
        return st

    our_total = {
        "broker": eq_summary("pnl_b", 0.05),
        "ticket": eq_summary("pnl_t", 0.50),
    }

    amir_all = parse_amir_csv(ROOT / "ReportHistory-amir.csv")
    amir_oos = [t for t in amir_all if t["month"] in ("Oct", "Nov", "Dec")]
    amir_monthly_stats = {}
    for m in ["Oct", "Nov", "Dec"]:
        amir_monthly_stats[m] = calc_stats([t["pnl"] for t in amir_oos if t["month"] == m])
    amir_total = calc_stats([t["pnl"] for t in amir_oos])

    out_dir = ROOT / "data"
    out_dir.mkdir(exist_ok=True)
    bundle = {
        "meta": {
            "title": "Phase 33 Soft-KNN (GS=350, 0.01L) vs Amir Real Trades",
            "period": "Oct-Dec 2026 OOS (Sep fit)",
            "initial_capital": 2000.0,
            "ticks_total": 5685013,
            "clusters_sep": len(engine.clusters),
        },
        "our_stats": {"monthly": our_monthly_stats, "total": our_total},
        "amir_stats": {"monthly": amir_monthly_stats, "total": amir_total},
        "our_trades": our_trades,
        "amir_trades": amir_oos,
        "candles_15m": candles_by_month,
    }
    out_path = out_dir / "phase33_amir_bundle.json"
    with out_path.open("w", encoding="utf-8") as f:
        json.dump(bundle, f)
    print(f"[+] Wrote {out_path} ({out_path.stat().st_size / 1024:.1f} KB)")
    print("    Our OOS ($5/Lot):", our_total["broker"])
    print("    Our OOS ($0.50):", our_total["ticket"])
    print("    Amir OOS:", amir_total)


if __name__ == "__main__":
    main()
