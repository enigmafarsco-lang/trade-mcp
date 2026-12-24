#!/usr/bin/env python3
"""
Phase 44: Kinetic Trend-Aligned Pullback Engine (Low-RAM Streaming)
===================================================================
Uses real MA300 gradient-sum GS1000 impulse + MA900/MA2000 macro regime,
buys local MA100/MA300 dips in uptrends / sells rallies in downtrends,
with asymmetric SL/TP and dynamic profit ratchet.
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
    {"id": "C01", "name": "MA100 Dip (D=$0.15, SL=$10, TP=$20)",  "fast_ma": 100, "d_rev": 0.15, "min_dip": 0.50, "sl": 10.0, "tp": 20.0, "ratchet": True, "macro_2k": False},
    {"id": "C02", "name": "MA100 Dip (D=$0.25, SL=$10, TP=$25)",  "fast_ma": 100, "d_rev": 0.25, "min_dip": 0.80, "sl": 10.0, "tp": 25.0, "ratchet": True, "macro_2k": False},
    {"id": "C03", "name": "MA100 Dip (D=$0.35, SL=$12, TP=$30)",  "fast_ma": 100, "d_rev": 0.35, "min_dip": 1.00, "sl": 12.0, "tp": 30.0, "ratchet": True, "macro_2k": False},
    {"id": "C04", "name": "MA100 Dip (D=$0.20, SL=$8,  TP=$24)",  "fast_ma": 100, "d_rev": 0.20, "min_dip": 0.60, "sl": 8.0,  "tp": 24.0, "ratchet": True, "macro_2k": False},
    {"id": "C05", "name": "MA300 Dip (D=$0.20, SL=$10, TP=$22)",  "fast_ma": 300, "d_rev": 0.20, "min_dip": 0.80, "sl": 10.0, "tp": 22.0, "ratchet": True, "macro_2k": False},
    {"id": "C06", "name": "MA300 Dip (D=$0.30, SL=$12, TP=$28)",  "fast_ma": 300, "d_rev": 0.30, "min_dip": 1.20, "sl": 12.0, "tp": 28.0, "ratchet": True, "macro_2k": False},
    {"id": "C07", "name": "MA300 Dip (D=$0.45, SL=$14, TP=$35)",  "fast_ma": 300, "d_rev": 0.45, "min_dip": 1.50, "sl": 14.0, "tp": 35.0, "ratchet": True, "macro_2k": False},
    {"id": "C08", "name": "MA300 Dip (D=$0.25, SL=$9,  TP=$27)",  "fast_ma": 300, "d_rev": 0.25, "min_dip": 1.00, "sl": 9.0,  "tp": 27.0, "ratchet": True, "macro_2k": False},
    {"id": "C09", "name": "MA100 + MA2K (D=$0.20, SL=$10, TP=$25)","fast_ma": 100, "d_rev": 0.20, "min_dip": 0.70, "sl": 10.0, "tp": 25.0, "ratchet": True, "macro_2k": True},
    {"id": "C10", "name": "MA100 + MA2K (D=$0.30, SL=$12, TP=$30)","fast_ma": 100, "d_rev": 0.30, "min_dip": 1.00, "sl": 12.0, "tp": 30.0, "ratchet": True, "macro_2k": True},
    {"id": "C11", "name": "MA300 + MA2K (D=$0.25, SL=$10, TP=$28)","fast_ma": 300, "d_rev": 0.25, "min_dip": 1.00, "sl": 10.0, "tp": 28.0, "ratchet": True, "macro_2k": True},
    {"id": "C12", "name": "MA300 + MA2K (D=$0.35, SL=$12, TP=$32)","fast_ma": 300, "d_rev": 0.35, "min_dip": 1.30, "sl": 12.0, "tp": 32.0, "ratchet": True, "macro_2k": True},
    {"id": "C13", "name": "Wave Ride (MA100, D=$0.25, SL=$12)",   "fast_ma": 100, "d_rev": 0.25, "min_dip": 0.80, "sl": 12.0, "tp": 999.0,"ratchet": True, "macro_2k": False},
    {"id": "C14", "name": "Wave Ride (MA300, D=$0.30, SL=$14)",   "fast_ma": 300, "d_rev": 0.30, "min_dip": 1.20, "sl": 14.0, "tp": 999.0,"ratchet": True, "macro_2k": False},
    {"id": "C15", "name": "Tight Asym (SL=$6.50, TP=$22.0)",      "fast_ma": 100, "d_rev": 0.18, "min_dip": 0.50, "sl": 6.5,  "tp": 22.0, "ratchet": True, "macro_2k": False},
    {"id": "C16", "name": "Macro Asym + Ratch (SL=$9, TP=$28)",   "fast_ma": 300, "d_rev": 0.22, "min_dip": 0.90, "sl": 9.0,  "tp": 28.0, "ratchet": True, "macro_2k": True},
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
                    print(f"  Loaded {m}: {len(ticks):,} from {fp}")
                    return ticks
    return []


def extract_ba(t):
    if isinstance(t, dict):
        return float(t["bid"]), float(t["ask"])
    if hasattr(t, "bid") and hasattr(t, "ask"):
        return float(t.bid), float(t.ask)
    return float(t[1]), float(t[2])


def run_month(ticks, is_oos, trades):
    nc = len(CONFIGS)
    armed_dir = [0] * nc
    arm_tick = [0] * nc
    extreme_val = [0.0] * nc
    in_dip_phase = [False] * nc
    in_pos = [0] * nc
    entry_price = [0.0] * nc
    entry_idx = [0] * nc
    trade_mfe = [0.0] * nc
    trade_mae = [0.0] * nc

    p_buf100 = deque(maxlen=100)
    p_buf300 = deque(maxlen=300)
    p_buf900 = deque(maxlen=900)
    p_buf2000 = deque(maxlen=2000)
    sum100 = sum300 = sum900 = sum2000 = 0.0
    ma300_hist = deque(maxlen=25)
    ma900_hist = deque(maxlen=400)
    grad_buf = deque(maxlen=1000)
    gs_val = 0.0
    ARM_TIMEOUT = 5000

    for i, t in enumerate(ticks):
        bid, ask = extract_ba(t)
        mid = (bid + ask) * 0.5

        if len(p_buf100) == 100:
            sum100 -= p_buf100[0]
        p_buf100.append(mid)
        sum100 += mid
        ma100 = sum100 / len(p_buf100)

        if len(p_buf300) == 300:
            sum300 -= p_buf300[0]
        p_buf300.append(mid)
        sum300 += mid
        ma300 = sum300 / len(p_buf300)
        ma300_hist.append(ma300)

        grad = (ma300 - ma300_hist[-21]) / 20.0 * 10000.0 if len(ma300_hist) >= 21 else 0.0
        if len(grad_buf) == 1000:
            gs_val -= grad_buf[0]
        grad_buf.append(grad)
        gs_val += grad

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

        if len(p_buf900) < 900 or len(ma900_hist) < 320:
            continue

        slope_m900 = (ma900_hist[-1] - ma900_hist[-300]) / 300.0 * 10000.0

        for c_idx, cfg in enumerate(CONFIGS):
            track_ma = ma100 if cfg["fast_ma"] == 100 else ma300
            if in_pos[c_idx] != 0:
                pos = in_pos[c_idx]
                ep = entry_price[c_idx]
                cur_pnl = (bid - ep) if pos == 1 else (ep - ask)
                if cur_pnl > trade_mfe[c_idx]:
                    trade_mfe[c_idx] = cur_pnl
                if cur_pnl < trade_mae[c_idx]:
                    trade_mae[c_idx] = cur_pnl
                hit_sl = cur_pnl <= -cfg["sl"]
                hit_tp = cur_pnl >= cfg["tp"]
                hit_ratchet = cfg["ratchet"] and trade_mfe[c_idx] >= 6.0 and cur_pnl <= trade_mfe[c_idx] * 0.65
                hit_macro = (ma300 < ma900 and slope_m900 < -10.0) if pos == 1 else (ma300 > ma900 and slope_m900 > 10.0)
                if hit_sl or hit_tp or hit_ratchet or hit_macro:
                    trades[c_idx].append({
                        "pnl": cur_pnl, "mfe": trade_mfe[c_idx], "mae": trade_mae[c_idx],
                        "dur": i - entry_idx[c_idx], "is_oos": is_oos,
                    })
                    in_pos[c_idx] = 0
                    armed_dir[c_idx] = 0
            else:
                use_2k = cfg["macro_2k"]
                if gs_val >= 350.0 and slope_m900 > 5.0 and ma300 >= ma900:
                    if not use_2k or mid >= ma2000:
                        armed_dir[c_idx] = 1
                        arm_tick[c_idx] = i
                        extreme_val[c_idx] = track_ma
                        in_dip_phase[c_idx] = False
                elif gs_val <= -350.0 and slope_m900 < -5.0 and ma300 <= ma900:
                    if not use_2k or mid <= ma2000:
                        armed_dir[c_idx] = -1
                        arm_tick[c_idx] = i
                        extreme_val[c_idx] = track_ma
                        in_dip_phase[c_idx] = False

                if armed_dir[c_idx] != 0 and (i - arm_tick[c_idx]) > ARM_TIMEOUT:
                    armed_dir[c_idx] = 0

                if armed_dir[c_idx] == 1:
                    if track_ma < extreme_val[c_idx]:
                        extreme_val[c_idx] = track_ma
                    if (ma900 - extreme_val[c_idx]) >= -cfg["min_dip"] or (track_ma <= ma300):
                        in_dip_phase[c_idx] = True
                    if in_dip_phase[c_idx] and track_ma >= extreme_val[c_idx] + cfg["d_rev"]:
                        in_pos[c_idx] = 1
                        entry_price[c_idx] = ask
                        entry_idx[c_idx] = i
                        trade_mfe[c_idx] = trade_mae[c_idx] = 0.0
                        armed_dir[c_idx] = 0
                elif armed_dir[c_idx] == -1:
                    if track_ma > extreme_val[c_idx]:
                        extreme_val[c_idx] = track_ma
                    if (extreme_val[c_idx] - ma900) >= -cfg["min_dip"] or (track_ma >= ma300):
                        in_dip_phase[c_idx] = True
                    if in_dip_phase[c_idx] and track_ma <= extreme_val[c_idx] - cfg["d_rev"]:
                        in_pos[c_idx] = -1
                        entry_price[c_idx] = bid
                        entry_idx[c_idx] = i
                        trade_mfe[c_idx] = trade_mae[c_idx] = 0.0
                        armed_dir[c_idx] = 0


def print_metrics_table(trades_by_cfg):
    header = (
        f"{'ID':<4} | {'Config':<40} | {'AllN':<5} | {'OOSN':<5} | {'WR %':<6} | {'MFE($)':<7} | "
        f"{'MAE($)':<7} | {'Dur(t)':<8} | {'Net($5/L)':<10} | {'PF($5/L)':<8} | {'Net($0.50)':<11} | {'MaxDD($)':<10}"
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
            print(f"{cfg['id']:<4} | {cfg['name']:<40} | {tot_n:<5} | {0:<5} | {'N/A':<6} | {'N/A':<7} | {'N/A':<7} | {'N/A':<8} | {'$0.00':<10} | {'0.00':<8} | {'$0.00':<11} | {'$0.00':<10}")
            continue
        wr = sum(1 for tr in oos_tr if (tr["pnl"] - 0.05) > 0) / oos_n * 100.0
        avg_mfe = sum(tr["mfe"] for tr in oos_tr) / oos_n
        avg_mae = sum(tr["mae"] for tr in oos_tr) / oos_n
        avg_dur = sum(tr["dur"] for tr in oos_tr) / oos_n
        gross_5l = sum(tr["pnl"] - 0.05 for tr in oos_tr)
        pos_5l = sum(max(0.0, tr["pnl"] - 0.05) for tr in oos_tr)
        neg_5l = sum(abs(min(0.0, tr["pnl"] - 0.05)) for tr in oos_tr)
        pf = (pos_5l / neg_5l) if neg_5l > 1e-6 else 99.9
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
            f"{cfg['id']:<4} | {cfg['name']:<40} | {tot_n:<5} | {oos_n:<5} | {wr:5.1f}% | "
            f"${avg_mfe:5.2f} | ${avg_mae:5.2f} | {avg_dur:7.0f} | "
            f"{'+$' if gross_5l>=0 else '-$'}{abs(gross_5l):7.2f} | {pf:6.2f} | "
            f"{'+$' if gross_05>=0 else '-$'}{abs(gross_05):8.2f} | -${abs(max_dd):7.2f}"
        )
    print(sep)


if __name__ == "__main__":
    t0 = time.time()
    trades = [[] for _ in range(len(CONFIGS))]
    for m, is_oos in [("2026-09", False), ("2026-10", True), ("2026-11", True), ("2026-12", True)]:
        ticks = load_month_ticks(m)
        if not ticks:
            continue
        mt0 = time.time()
        run_month(ticks, is_oos, trades)
        print(f"  Processed {m} in {time.time() - mt0:.1f}s")
        del ticks
    print(f"\nDone in {time.time() - t0:.2f}s\n")
    print_metrics_table(trades)
