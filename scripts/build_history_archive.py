#!/usr/bin/env python3
"""
Build history/2026-09 .. history/2026-12 archive with:
  - settings.json        (optimized Phase 10 GS parameters + monthly stats)
  - amir_trades.csv      (raw Amir trades for that month)
  - optimized_trades.csv (Phase 10 GS-confirmed trades using Amir's exit model)
  - chart_1m.csv.gz      (compact 1-minute OHLC + GS summary chart for that month)
"""
import bisect
import csv
import gzip
import json
import os
import pickle
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = ROOT / "history"
CSV_PATH = ROOT / "ReportHistory-amir.csv"

MONTHS = [
    ("2026-09", "2026.09.", -3 * 3600, "/tmp/sep_ticks.pkl"),
    ("2026-10", "2026.10.", -3 * 3600, "/tmp/2026-10-ticks.pkl"),
    ("2026-11", "2026.11.", -2 * 3600, "/tmp/2026-11-ticks.pkl"),
    ("2026-12", "2026.12.", -2 * 3600, "/tmp/2026-12-ticks.pkl"),
]

PARAMS = {
    "motor": "phase10_amir_gs",
    "ma1_win": 850,
    "lb1": 200,
    "avg_n": 16,
    "sum_len": 1000,
    "thr": 1075.0,
    "ma2_win": 300,
    "lb2": 8,
    "max_wait": 10000,
    "contract_value": 100.0,
    "cost_per_lot": 0.0,
    "exit_model": "amir_csv_exit",
}


def extract_tba(t):
    if isinstance(t, dict):
        return float(t["ts"]), float(t["bid"]), float(t["ask"])
    if hasattr(t, "ts"):
        return float(t.ts), float(t.bid), float(t.ask)
    return float(t[0]), float(t[1]), float(t[2])


def load_amir_month(prefix, offset):
    rows = []
    with CSV_PATH.open("r", encoding="utf-8-sig", errors="replace") as f:
        for r in csv.reader(f):
            if len(r) < 13 or not r[0].startswith(prefix):
                continue
            side = r[3].strip().lower()
            if side not in ("buy", "sell"):
                continue
            try:
                t_in = datetime.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() + offset
                t_out = datetime.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() + offset
                lot = float(r[4].replace(" ", ""))
                p_in = float(r[5].replace(" ", ""))
                p_out = float(r[9].replace(" ", ""))
                pnl = float(r[12].replace(" ", ""))
            except Exception:
                continue
            rows.append({
                "open_time": r[0].strip(),
                "close_time": r[8].strip(),
                "t_in": t_in,
                "t_out": t_out,
                "side": side,
                "lot": lot,
                "p_in": p_in,
                "p_out": p_out,
                "csv_pnl": pnl,
            })
    return rows


def build_month(ym, prefix, offset, pkl_path):
    mdir = OUT_ROOT / ym
    mdir.mkdir(parents=True, exist_ok=True)
    with open(pkl_path, "rb") as f:
        ticks = pickle.load(f)
    n = len(ticks)
    ts_list = [0.0] * n
    bids = [0.0] * n
    asks = [0.0] * n
    mids = [0.0] * n
    for i, t in enumerate(ticks):
        ts, b, a = extract_tba(t)
        ts_list[i] = ts
        bids[i] = b
        asks[i] = a
        mids[i] = 0.5 * (b + a)
    del ticks

    # Exact Phase 10 GS computation
    ma1_win, lb1, avg_n, sum_len = PARAMS["ma1_win"], PARAMS["lb1"], PARAMS["avg_n"], PARAMS["sum_len"]
    thr, ma2_win, lb2, max_wait = PARAMS["thr"], PARAMS["ma2_win"], PARAMS["lb2"], PARAMS["max_wait"]

    pref = [0.0] * (n + 1)
    for i in range(n):
        pref[i + 1] = pref[i] + mids[i]
    ma1 = [0.0] * n
    for i in range(ma1_win - 1, n):
        ma1[i] = (pref[i + 1] - pref[i + 1 - ma1_win]) / ma1_win
    ma2 = [0.0] * n
    for i in range(ma2_win - 1, n):
        ma2[i] = (pref[i + 1] - pref[i + 1 - ma2_win]) / ma2_win

    grad = [0.0] * n
    for i in range(ma1_win - 1 + lb1, n):
        grad[i] = ma1[i] - ma1[i - lb1]
    gpref = [0.0] * (n + 1)
    for i in range(n):
        gpref[i + 1] = gpref[i] + grad[i]
    ok_from = ma1_win - 1 + lb1 + avg_n - 1
    gavg = [0.0] * n
    for i in range(ok_from, n):
        gavg[i] = (gpref[i + 1] - gpref[i + 1 - avg_n]) / avg_n
    gapref = [0.0] * (n + 1)
    for i in range(n):
        gapref[i + 1] = gapref[i] + gavg[i]
    gs = [None] * n
    for i in range(ok_from + sum_len - 1, n):
        gs[i] = gapref[i + 1] - gapref[i + 1 - sum_len]

    # Write 1-minute chart_1m.csv.gz (matching single-file monthly layout)
    chart_path = mdir / "chart_1m.csv.gz"
    with gzip.open(chart_path, "wt", encoding="utf-8", newline="") as cf:
        cw = csv.writer(cf)
        cw.writerow(["minute_ts", "open", "high", "low", "close", "ticks", "gs_close", "ma1_close", "ma2_close"])
        cur_m = None
        o = h = l = c = 0.0
        cnt = 0
        gs_c = m1_c = m2_c = 0.0
        for i in range(n):
            m = int(ts_list[i] // 60) * 60
            p = mids[i]
            if cur_m is None:
                cur_m, o, h, l, c, cnt = m, p, p, p, p, 1
            elif m == cur_m:
                if p > h:
                    h = p
                if p < l:
                    l = p
                c = p
                cnt += 1
            else:
                cw.writerow([cur_m, round(o, 4), round(h, 4), round(l, 4), round(c, 4), cnt, round(gs_c, 2), round(m1_c, 4), round(m2_c, 4)])
                cur_m, o, h, l, c, cnt = m, p, p, p, p, 1
            gs_c = gs[i] if gs[i] is not None else 0.0
            m1_c, m2_c = ma1[i], ma2[i]
        if cur_m is not None:
            cw.writerow([cur_m, round(o, 4), round(h, 4), round(l, 4), round(c, 4), cnt, round(gs_c, 2), round(m1_c, 4), round(m2_c, 4)])

    # Amir trades & Phase 10 GS-confirmed trades
    amir_rows = load_amir_month(prefix, offset)
    with (mdir / "amir_trades.csv").open("w", encoding="utf-8", newline="") as af:
        aw = csv.writer(af)
        aw.writerow(["open_time", "close_time", "side", "lot", "open_price", "close_price", "pnl_usd"])
        for r in amir_rows:
            aw.writerow([r["open_time"], r["close_time"], r["side"], r["lot"], r["p_in"], r["p_out"], round(r["csv_pnl"], 2)])

    opt_rows = []
    t_min, t_max = ts_list[0], ts_list[-1]
    for r in amir_rows:
        if r["t_in"] < t_min or r["t_in"] > t_max:
            continue
        i_open = bisect.bisect_left(ts_list, r["t_in"])
        if i_open >= n or gs[i_open] is None:
            continue
        i_close = min(n - 1, bisect.bisect_left(ts_list, r["t_out"]))
        d = 1 if r["side"] == "buy" else -1
        en_idx = None
        lim = min(i_close, i_open + max_wait)
        for k in range(i_open, lim):
            gv = gs[k]
            if gv is None or d * gv < thr:
                continue
            if k < ma2_win + lb2 or d * (ma2[k] - ma2[k - lb2]) <= 0:
                continue
            en_idx = k
            break
        if en_idx is None:
            continue
        e_ts = ts_list[en_idx]
        e_px = asks[en_idx] if d == 1 else bids[en_idx]
        ex_ts = ts_list[i_close]
        ex_px = bids[i_close] if d == 1 else asks[i_close]
        pnl = d * (ex_px - e_px) * r["lot"] * 100.0
        opt_rows.append({
            "entry_ts": round(e_ts, 3),
            "exit_ts": round(ex_ts, 3),
            "side": r["side"],
            "lot": r["lot"],
            "entry": round(e_px, 4),
            "exit": round(ex_px, 4),
            "net_usd": round(pnl, 2),
            "wait_ticks": en_idx - i_open,
        })

    with (mdir / "optimized_trades.csv").open("w", encoding="utf-8", newline="") as of:
        ow = csv.writer(of)
        ow.writerow(["entry_ts", "exit_ts", "side", "lot", "entry", "exit", "net_usd", "wait_ticks"])
        for r in opt_rows:
            ow.writerow([r["entry_ts"], r["exit_ts"], r["side"], r["lot"], r["entry"], r["exit"], r["net_usd"], r["wait_ticks"]])

    wins = sum(1 for r in opt_rows if r["net_usd"] > 0)
    net = sum(r["net_usd"] for r in opt_rows)
    gp = sum(r["net_usd"] for r in opt_rows if r["net_usd"] > 0)
    gl = -sum(r["net_usd"] for r in opt_rows if r["net_usd"] < 0)
    pf = round(gp / gl, 2) if gl > 0 else 99.9

    settings = {
        **PARAMS,
        "month": ym,
        "tick_source_file": os.path.basename(pkl_path),
        "tick_count": n,
        "chart_file": "chart_1m.csv.gz",
        "amir_trades_count": len(amir_rows),
        "optimized_stats": {
            "trades": len(opt_rows),
            "wins": wins,
            "win_rate_pct": round(wins / len(opt_rows) * 100.0, 2) if opt_rows else 0.0,
            "net_usd": round(net, 2),
            "profit_factor": pf,
        },
    }
    with (mdir / "settings.json").open("w", encoding="utf-8") as sf:
        json.dump(settings, sf, indent=2)

    print(f"[+] {ym}: ticks={n:,} | amir={len(amir_rows)} | opt={len(opt_rows)} | WR={settings['optimized_stats']['win_rate_pct']}% | Net=${net:,.2f} | PF={pf}")


if __name__ == "__main__":
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    for ym, prefix, offset, pkl_path in MONTHS:
        build_month(ym, prefix, offset, pkl_path)
