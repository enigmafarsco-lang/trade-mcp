#!/usr/bin/env python3
"""
Phase 42: Macro-Crest & Trough Inversion Laboratory (Low-RAM Streaming)
Repository: enigmafarsco-lang/trade-mcp
Branch: arena/fa14e785-trade-mcp
Tests macro-scale MA900 crest fading and trough exits on Gold (XAUUSD).
"""

import os
import sys
import glob
import pickle
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

CONFIGS = [
    {"id": "C01", "name": "MA900 Crest (Lag=200, Ent=10, Ext=5)",   "lag": 200, "ent_th": 10.0, "ext_th": 5.0,  "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C02", "name": "MA900 Crest (Lag=300, Ent=15, Ext=10)",  "lag": 300, "ent_th": 15.0, "ext_th": 10.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C03", "name": "MA900 Crest (Lag=300, Ent=25, Ext=15)",  "lag": 300, "ent_th": 25.0, "ext_th": 15.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C04", "name": "MA900 Crest (Lag=300, Ent=40, Ext=20)",  "lag": 300, "ent_th": 40.0, "ext_th": 20.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C05", "name": "MA900 Crest (Lag=400, Ent=20, Ext=10)",  "lag": 400, "ent_th": 20.0, "ext_th": 10.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C06", "name": "MA900 Crest (Lag=400, Ent=35, Ext=15)",  "lag": 400, "ent_th": 35.0, "ext_th": 15.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C07", "name": "MA900 Crest (Lag=600, Ent=30, Ext=15)",  "lag": 600, "ent_th": 30.0, "ext_th": 15.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C08", "name": "MA900 Crest (Lag=600, Ent=50, Ext=25)",  "lag": 600, "ent_th": 50.0, "ext_th": 25.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C09", "name": "Crest + Stretch >= $2.00 (Lag=300, E=20)", "lag": 300, "ent_th": 20.0, "ext_th": 10.0, "stretch": 2.0, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C10", "name": "Crest + Stretch >= $3.50 (Lag=300, E=25)", "lag": 300, "ent_th": 25.0, "ext_th": 15.0, "stretch": 3.5, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C11", "name": "Crest + Stretch >= $2.50 (Lag=400, E=30)", "lag": 400, "ent_th": 30.0, "ext_th": 15.0, "stretch": 2.5, "cross": False, "macro_ma": False, "sl": 0.0},
    {"id": "C12", "name": "MA300/MA900 Cross Inversion",             "lag": 300, "ent_th": 10.0, "ext_th": 10.0, "stretch": 0.0, "cross": True,  "macro_ma": False, "sl": 0.0},
    {"id": "C13", "name": "MA300/MA900 Cross + MA2000 Filter",       "lag": 300, "ent_th": 10.0, "ext_th": 10.0, "stretch": 0.0, "cross": True,  "macro_ma": True,  "sl": 0.0},
    {"id": "C14", "name": "MA900 (Lag=300, E=25, X=15) + SL $15",     "lag": 300, "ent_th": 25.0, "ext_th": 15.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 15.0},
    {"id": "C15", "name": "MA900 (Lag=400, E=30, X=15) + SL $20",     "lag": 400, "ent_th": 30.0, "ext_th": 15.0, "stretch": 0.0, "cross": False, "macro_ma": False, "sl": 20.0},
    {"id": "C16", "name": "MA900 (Lag=300, E=20) + MA2000 + SL $15",  "lag": 300, "ent_th": 20.0, "ext_th": 10.0, "stretch": 0.0, "cross": False, "macro_ma": True,  "sl": 15.0},
]


def load_month_ticks(m: str):
    all_pkls = sorted(glob.glob("/tmp/*.pkl"))
    month_configs = {
        '2026-09': ["sep_ticks", "2026_09", "2026-09", "sep"],
        '2026-10': ["oct_ticks", "2026_10", "2026-10", "oct"],
        '2026-11': ["nov_ticks", "2026_11", "2026-11", "nov"],
        '2026-12': ["dec_ticks", "2026_12", "2026-12", "dec"],
    }
    for pat in month_configs[m]:
        for fp in all_pkls:
            fn = os.path.basename(fp).lower()
            if "raw" in fn:
                continue
            if pat in fn:
                with open(fp, "rb") as f:
                    d = pickle.load(f)
                ticks = d if isinstance(d, list) else d.get("ticks", [])
                if ticks:
                    print(f"  Loaded {m}: {len(ticks):,} ticks from {fp}")
                    return ticks
    try:
        from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files
        files = discover_local_tick_files(extra_dirs=[str(Path.home() / "trade-mcp"), "/tmp"], symbol="XAUUSD_i")
        matched = [f for f in files if m in str(f)]
        if matched:
            ticks = load_local_tick_files(matched, max_ticks=3_000_000)
            print(f"  Loaded {m}: {len(ticks):,} ticks from {len(matched)} local file(s)")
            return ticks
    except Exception as e:
        print(f"  [-] Fallback failed for {m}: {e}")
    return []


def extract_ba_mid(t):
    if isinstance(t, dict):
        bid = float(t["bid"])
        ask = float(t["ask"])
    elif hasattr(t, "bid") and hasattr(t, "ask"):
        bid = float(t.bid)
        ask = float(t.ask)
    else:
        bid = float(t[1])
        ask = float(t[2])
    return bid, ask, (bid + ask) * 0.5


def run_month(ticks, month_name, is_oos, state, trades):
    n_cfg = len(CONFIGS)
    armed_dir, arm_tick, in_pos, entry_price, entry_idx, trade_mfe, trade_mae = state
    p_buf300 = deque(maxlen=300)
    p_buf900 = deque(maxlen=900)
    p_buf2000 = deque(maxlen=2000)
    ma900_hist = deque(maxlen=650)
    ma300_hist = deque(maxlen=10)
    grad_buf = deque(maxlen=1000)
    sum300 = 0.0
    sum900 = 0.0
    sum2000 = 0.0
    gs_val = 0.0
    ARM_TIMEOUT = 3000

    for i, t in enumerate(ticks):
        bid, ask, mid = extract_ba_mid(t)

        if len(p_buf300) == 300:
            sum300 -= p_buf300[0]
        p_buf300.append(mid)
        sum300 += mid
        ma300 = sum300 / len(p_buf300)
        ma300_hist.append(ma300)

        if len(p_buf900) == 900:
            sum900 -= p_buf900[0]
        p_buf900.append(mid)
        sum900 += mid
        ma900 = sum900 / len(p_buf900)
        ma900_hist.append(ma900)

        if len(p_buf2000) == 2000:
            sum2000 -= p_buf2000[0]
        p_buf2000.append(mid)
        sum2000 += mid
        ma2000 = sum2000 / len(p_buf2000)

        grad = (ma300 - ma300_hist[0]) / max(1, len(ma300_hist) - 1) * 10000.0 if len(ma300_hist) >= 2 else 0.0
        if len(grad_buf) == 1000:
            gs_val -= grad_buf[0]
        grad_buf.append(grad)
        gs_val += grad

        if len(p_buf900) < 900 or len(ma900_hist) < 620:
            continue

        m9_now = ma900_hist[-1]
        for c_idx, cfg in enumerate(CONFIGS):
            lag = cfg["lag"]
            slope_m900 = (m9_now - ma900_hist[-lag]) / lag * 10000.0

            if in_pos[c_idx] != 0:
                pos = in_pos[c_idx]
                ep = entry_price[c_idx]
                cur_pnl = (bid - ep) if pos == 1 else (ep - ask)
                if cur_pnl > trade_mfe[c_idx]:
                    trade_mfe[c_idx] = cur_pnl
                if cur_pnl < trade_mae[c_idx]:
                    trade_mae[c_idx] = cur_pnl
                hit_exit = (slope_m900 <= -cfg["ext_th"]) if pos == 1 else (slope_m900 >= cfg["ext_th"])
                sl_dist = cfg["sl"]
                hit_sl = (sl_dist > 0.0 and cur_pnl <= -sl_dist)
                if hit_exit or hit_sl:
                    trades[c_idx].append({
                        "month": month_name, "dir": "BUY" if pos == 1 else "SELL",
                        "pnl": cur_pnl, "mfe": trade_mfe[c_idx], "mae": trade_mae[c_idx],
                        "dur": i - entry_idx[c_idx], "is_oos": is_oos,
                    })
                    in_pos[c_idx] = 0
                    armed_dir[c_idx] = 0
            else:
                if gs_val >= 350.0:
                    armed_dir[c_idx] = 1
                    arm_tick[c_idx] = i
                elif gs_val <= -350.0:
                    armed_dir[c_idx] = -1
                    arm_tick[c_idx] = i
                if armed_dir[c_idx] != 0 and (i - arm_tick[c_idx]) > ARM_TIMEOUT:
                    armed_dir[c_idx] = 0
                if armed_dir[c_idx] == 1:
                    ent_th = cfg["ent_th"]
                    if slope_m900 <= -ent_th:
                        rs = cfg["stretch"]
                        if rs > 0.0 and not ((mid - m9_now) >= rs or (ma300 - m9_now) >= rs * 0.5):
                            continue
                        if cfg["cross"] and not (ma300 <= m9_now and ma300_hist[-2] > ma900_hist[-2]):
                            continue
                        if cfg["macro_ma"] and not (mid <= ma2000 or slope_m900 <= -ent_th * 1.5):
                            continue
                        in_pos[c_idx] = -1
                        entry_price[c_idx] = bid
                        entry_idx[c_idx] = i
                        trade_mfe[c_idx] = 0.0
                        trade_mae[c_idx] = 0.0
                        armed_dir[c_idx] = 0
                elif armed_dir[c_idx] == -1:
                    ent_th = cfg["ent_th"]
                    if slope_m900 >= ent_th:
                        rs = cfg["stretch"]
                        if rs > 0.0 and not ((m9_now - mid) >= rs or (m9_now - ma300) >= rs * 0.5):
                            continue
                        if cfg["cross"] and not (ma300 >= m9_now and ma300_hist[-2] < ma900_hist[-2]):
                            continue
                        if cfg["macro_ma"] and not (mid >= ma2000 or slope_m900 >= ent_th * 1.5):
                            continue
                        in_pos[c_idx] = 1
                        entry_price[c_idx] = ask
                        entry_idx[c_idx] = i
                        trade_mfe[c_idx] = 0.0
                        trade_mae[c_idx] = 0.0
                        armed_dir[c_idx] = 0


def print_metrics_table(trades_by_cfg):
    header = (
        f"{'شناسه':<4} | {'پیکربندی':<38} | {'کل N':<5} | {'OOS N':<5} | {'WR %':<6} | "
        f"{'MFE ($)':<7} | {'MAE ($)':<7} | {'مدت (تیک)':<9} | {'سود ($5/L)':<10} | "
        f"{'PF ($5/L)':<9} | {'سود ($0.50)':<11} | {'Max DD ($)':<10}"
    )
    sep = "-" * len(header)
    print(sep)
    print(header)
    print(sep)
    for c_idx, cfg in enumerate(CONFIGS):
        all_tr = trades_by_cfg[c_idx]
        oos_tr = [tr for tr in all_tr if tr["is_oos"]]
        tot_n, oos_n = len(all_tr), len(oos_tr)
        if oos_n == 0:
            print(f"{cfg['id']:<4} | {cfg['name']:<38} | {tot_n:<5} | {0:<5} | {'N/A':<6} | {'N/A':<7} | {'N/A':<7} | {'N/A':<9} | {'$0.00':<10} | {'0.00':<9} | {'$0.00':<11} | {'$0.00':<10}")
            continue
        wr = sum(1 for tr in oos_tr if tr["pnl"] > 0) / oos_n * 100.0
        avg_mfe = sum(tr["mfe"] for tr in oos_tr) / oos_n
        avg_mae = sum(tr["mae"] for tr in oos_tr) / oos_n
        avg_dur = sum(tr["dur"] for tr in oos_tr) / oos_n
        gross_5l = sum(tr["pnl"] - 0.05 for tr in oos_tr)
        pos_5l = sum(max(0.0, tr["pnl"] - 0.05) for tr in oos_tr)
        neg_5l = sum(abs(min(0.0, tr["pnl"] - 0.05)) for tr in oos_tr)
        pf_5l = (pos_5l / neg_5l) if neg_5l > 1e-6 else 99.9
        gross_05 = sum(tr["pnl"] - 0.50 for tr in oos_tr)
        cum = peak = max_dd = 0.0
        for tr in oos_tr:
            cum += (tr["pnl"] - 0.05)
            if cum > peak:
                peak = cum
            dd = cum - peak
            if dd < max_dd:
                max_dd = dd
        print(
            f"{cfg['id']:<4} | {cfg['name']:<38} | {tot_n:<5} | {oos_n:<5} | {wr:5.1f}% | "
            f"${avg_mfe:5.2f} | ${avg_mae:5.2f} | {avg_dur:8.0f} | "
            f"{'+$' if gross_5l>=0 else '-$'}{abs(gross_5l):7.2f} | {pf_5l:7.2f} | "
            f"{'+$' if gross_05>=0 else '-$'}{abs(gross_05):8.2f} | -${abs(max_dd):7.2f}"
        )
    print(sep)


if __name__ == "__main__":
    t0 = time.time()
    n_cfg = len(CONFIGS)
    trades = [[] for _ in range(n_cfg)]
    for m, is_oos in [("2026-09", False), ("2026-10", True), ("2026-11", True), ("2026-12", True)]:
        ticks = load_month_ticks(m)
        if not ticks:
            continue
        mt0 = time.time()
        state = ([0]*n_cfg, [0]*n_cfg, [0]*n_cfg, [0.0]*n_cfg, [0]*n_cfg, [0.0]*n_cfg, [0.0]*n_cfg)
        run_month(ticks, m, is_oos, state, trades)
        print(f"  Processed {m} in {time.time() - mt0:.1f}s")
        del ticks
    print(f"\nTotal time: {time.time() - t0:.2f}s\n")
    print_metrics_table(trades)
