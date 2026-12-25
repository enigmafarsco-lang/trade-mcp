#!/usr/bin/env python3
"""
Phase 43 (Method 1): True Crest Zero-Cross Inversion Lab
========================================================
Low-RAM monthly streaming version supporting both dict and Tick objects.
"""
import os
import sys
import glob
import math
import pickle
import time
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

CONFIGS = [
    {"id":"C01","name":"Lag300 E2.0 X1.0 P20 H200","lag":300,"ent":2.0,"ext":1.0,"persist":20,"min_hold":200,"exit_p":15,"timeout":8000,"price":False,"macro":False,"sl":0.0},
    {"id":"C02","name":"Lag300 E3.0 X1.5 P30 H300","lag":300,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":8000,"price":False,"macro":False,"sl":0.0},
    {"id":"C03","name":"Lag300 E5.0 X2.0 P30 H300","lag":300,"ent":5.0,"ext":2.0,"persist":30,"min_hold":300,"exit_p":20,"timeout":8000,"price":False,"macro":False,"sl":0.0},
    {"id":"C04","name":"Lag300 E1.0 X0.5 P50 H500","lag":300,"ent":1.0,"ext":0.5,"persist":50,"min_hold":500,"exit_p":20,"timeout":10000,"price":False,"macro":False,"sl":0.0},
    {"id":"C05","name":"Lag400 E2.0 X1.0 P30 H300","lag":400,"ent":2.0,"ext":1.0,"persist":30,"min_hold":300,"exit_p":15,"timeout":10000,"price":False,"macro":False,"sl":0.0},
    {"id":"C06","name":"Lag400 E3.0 X1.5 P30 H300","lag":400,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":10000,"price":False,"macro":False,"sl":0.0},
    {"id":"C07","name":"Lag400 E5.0 X2.0 P30 H500","lag":400,"ent":5.0,"ext":2.0,"persist":30,"min_hold":500,"exit_p":20,"timeout":10000,"price":False,"macro":False,"sl":0.0},
    {"id":"C08","name":"Lag600 E2.0 X1.0 P30 H500","lag":600,"ent":2.0,"ext":1.0,"persist":30,"min_hold":500,"exit_p":20,"timeout":12000,"price":False,"macro":False,"sl":0.0},
    {"id":"C09","name":"Lag600 E3.0 X1.5 P50 H500","lag":600,"ent":3.0,"ext":1.5,"persist":50,"min_hold":500,"exit_p":20,"timeout":12000,"price":False,"macro":False,"sl":0.0},
    {"id":"C10","name":"Lag600 E5.0 X2.0 P50 H500","lag":600,"ent":5.0,"ext":2.0,"persist":50,"min_hold":500,"exit_p":20,"timeout":12000,"price":False,"macro":False,"sl":0.0},
    {"id":"C11","name":"C02 + Price<MA900 confirm","lag":300,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":8000,"price":True,"macro":False,"sl":0.0},
    {"id":"C12","name":"C06 + Price<MA900 confirm","lag":400,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":10000,"price":True,"macro":False,"sl":0.0},
    {"id":"C13","name":"C02 + MA2000 filter","lag":300,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":8000,"price":False,"macro":True,"sl":0.0},
    {"id":"C14","name":"C06 + MA2000 filter","lag":400,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":10000,"price":False,"macro":True,"sl":0.0},
    {"id":"C15","name":"C02 + SL $15 disaster","lag":300,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":8000,"price":False,"macro":False,"sl":15.0},
    {"id":"C16","name":"C06 + SL $20 disaster","lag":400,"ent":3.0,"ext":1.5,"persist":30,"min_hold":300,"exit_p":15,"timeout":10000,"price":False,"macro":False,"sl":20.0},
]

MAX_HOLD = 30000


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


def percentile(sorted_list, p):
    if not sorted_list:
        return 0.0
    k = (len(sorted_list) - 1) * (p / 100.0)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return sorted_list[int(k)]
    return sorted_list[f] * (c - k) + sorted_list[c] * (k - f)


def run_month(ticks, is_oos, trades, samples, pulse_counts):
    nc = len(CONFIGS)
    lags = [c["lag"] for c in CONFIGS]
    ents = [c["ent"] for c in CONFIGS]
    exts = [c["ext"] for c in CONFIGS]
    persists = [c["persist"] for c in CONFIGS]
    min_holds = [c["min_hold"] for c in CONFIGS]
    exit_ps = [c["exit_p"] for c in CONFIGS]
    timeouts = [c["timeout"] for c in CONFIGS]
    price_fs = [c["price"] for c in CONFIGS]
    macro_fs = [c["macro"] for c in CONFIGS]
    sls = [c["sl"] for c in CONFIGS]

    armed = [0] * nc
    arm_tick = [0] * nc
    in_pos = [0] * nc
    entry_price = [0.0] * nc
    entry_idx = [0] * nc
    trade_mfe = [0.0] * nc
    trade_mae = [0.0] * nc

    p_buf300 = deque(maxlen=300)
    p_buf900 = deque(maxlen=900)
    p_buf2000 = deque(maxlen=2000)
    sum300 = sum900 = sum2000 = 0.0
    ma300_hist = deque(maxlen=25)
    ma900_list = []
    grad_buf = deque(maxlen=1000)
    gs_val = 0.0

    s300_hist, s400_hist, s600_hist = [], [], []
    samp300, samp400, samp600 = samples

    for i, t in enumerate(ticks):
        bid, ask = extract_ba(t)
        mid = (bid + ask) * 0.5

        if len(p_buf300) == 300:
            sum300 -= p_buf300[0]
        p_buf300.append(mid)
        sum300 += mid
        ma300 = sum300 / len(p_buf300)
        ma300_hist.append(ma300)

        if len(ma300_hist) >= 21:
            grad = (ma300 - ma300_hist[-21]) / 20.0 * 10000.0
        else:
            grad = 0.0
        if len(grad_buf) == 1000:
            gs_val -= grad_buf[0]
        grad_buf.append(grad)
        gs_val += grad

        if len(p_buf900) == 900:
            sum900 -= p_buf900[0]
        p_buf900.append(mid)
        sum900 += mid
        ma900 = sum900 / len(p_buf900)
        ma900_list.append(ma900)

        if len(p_buf2000) == 2000:
            sum2000 -= p_buf2000[0]
        p_buf2000.append(mid)
        sum2000 += mid
        ma2000 = sum2000 / len(p_buf2000)

        if len(p_buf900) < 900 or len(ma900_list) < 650:
            continue

        s300 = (ma900_list[-1] - ma900_list[-300]) / 300.0 * 10000.0
        s400 = (ma900_list[-1] - ma900_list[-400]) / 400.0 * 10000.0
        s600 = (ma900_list[-1] - ma900_list[-600]) / 600.0 * 10000.0
        s300_hist.append(s300)
        s400_hist.append(s400)
        s600_hist.append(s600)

        if (i % 100) == 0:
            samp300.append(s300)
            samp400.append(s400)
            samp600.append(s600)

        if len(s300_hist) > 3000:
            del s300_hist[:2000]
            del s400_hist[:2000]
            del s600_hist[:2000]
        if len(ma900_list) > 5000:
            del ma900_list[:4000]

        if len(s300_hist) < 120 or len(grad_buf) < 1000:
            continue

        for c_idx in range(nc):
            lag = lags[c_idx]
            if lag == 300:
                cur_s, hist = s300, s300_hist
            elif lag == 400:
                cur_s, hist = s400, s400_hist
            else:
                cur_s, hist = s600, s600_hist

            pos = in_pos[c_idx]
            if pos != 0:
                ep = entry_price[c_idx]
                cur_pnl = (bid - ep) if pos == 1 else (ep - ask)
                if cur_pnl > trade_mfe[c_idx]:
                    trade_mfe[c_idx] = cur_pnl
                if cur_pnl < trade_mae[c_idx]:
                    trade_mae[c_idx] = cur_pnl
                dur = i - entry_idx[c_idx]
                sl = sls[c_idx]
                exit_p = exit_ps[c_idx]
                do_exit = False
                reason = ""
                if sl > 0.0 and cur_pnl <= -sl:
                    do_exit, reason = True, "SL"
                elif dur >= MAX_HOLD:
                    do_exit, reason = True, "MAX"
                elif dur >= min_holds[c_idx]:
                    ext = exts[c_idx]
                    if pos == 1 and cur_s <= -ext and hist[-exit_p - 5] > 0.0:
                        base = len(hist) - exit_p
                        if all(hist[base + k] < 0.0 for k in range(exit_p)):
                            do_exit, reason = True, "CREST"
                    elif pos == -1 and cur_s >= ext and hist[-exit_p - 5] < 0.0:
                        base = len(hist) - exit_p
                        if all(hist[base + k] > 0.0 for k in range(exit_p)):
                            do_exit, reason = True, "TROUGH"
                if do_exit:
                    trades[c_idx].append({
                        "pnl": cur_pnl, "mfe": trade_mfe[c_idx], "mae": trade_mae[c_idx],
                        "dur": dur, "is_oos": is_oos, "reason": reason,
                        "arm_delay": entry_idx[c_idx] - arm_tick[c_idx],
                    })
                    in_pos[c_idx] = 0
                    armed[c_idx] = 0
            else:
                if gs_val >= 350.0:
                    if armed[c_idx] != 1 and c_idx == 0:
                        pulse_counts[0] += 1
                    armed[c_idx] = 1
                    arm_tick[c_idx] = i
                elif gs_val <= -350.0:
                    if armed[c_idx] != -1 and c_idx == 0:
                        pulse_counts[1] += 1
                    armed[c_idx] = -1
                    arm_tick[c_idx] = i

                if armed[c_idx] != 0 and (i - arm_tick[c_idx]) > timeouts[c_idx]:
                    armed[c_idx] = 0

                ad = armed[c_idx]
                ent = ents[c_idx]
                persist = persists[c_idx]
                if ad == 1 and cur_s <= -ent and hist[-persist - 10] > 0.3:
                    base = len(hist) - persist
                    if all(hist[base + k] < -0.3 for k in range(persist)):
                        if (not price_fs[c_idx] or mid < ma900) and (not macro_fs[c_idx] or mid <= ma2000):
                            in_pos[c_idx] = -1
                            entry_price[c_idx] = bid
                            entry_idx[c_idx] = i
                            trade_mfe[c_idx] = trade_mae[c_idx] = 0.0
                            armed[c_idx] = 0
                elif ad == -1 and cur_s >= ent and hist[-persist - 10] < -0.3:
                    base = len(hist) - persist
                    if all(hist[base + k] > 0.3 for k in range(persist)):
                        if (not price_fs[c_idx] or mid > ma900) and (not macro_fs[c_idx] or mid >= ma2000):
                            in_pos[c_idx] = 1
                            entry_price[c_idx] = ask
                            entry_idx[c_idx] = i
                            trade_mfe[c_idx] = trade_mae[c_idx] = 0.0
                            armed[c_idx] = 0


def print_slope_diagnostics(samples):
    s300, s400, s600 = samples
    print("=" * 95)
    print("Slope Diagnostics (sampled every 100 ticks)")
    print("=" * 95)
    hdr = f"{'Lag':<8} | {'Count':<8} | {'Mean':<8} | {'P5':<8} | {'P25':<8} | {'P50':<8} | {'P75':<8} | {'P95':<8} | {'|S|>5 %':<8}"
    print(hdr)
    print("-" * len(hdr))
    for name, arr in [("Lag300", s300), ("Lag400", s400), ("Lag600", s600)]:
        arrs = sorted(arr)
        mean = sum(arr) / len(arr) if arr else 0.0
        big = sum(1 for x in arr if abs(x) > 5.0) / len(arr) * 100.0 if arr else 0.0
        print(f"{name:<8} | {len(arr):<8} | {mean:+7.2f} | {percentile(arrs, 5):+7.2f} | {percentile(arrs, 25):+7.2f} | {percentile(arrs, 50):+7.2f} | {percentile(arrs, 75):+7.2f} | {percentile(arrs, 95):+7.2f} | {big:6.1f}%")
    print("=" * 95 + "\n")


def print_metrics_table(trades_by_cfg):
    header = (
        f"{'ID':<4} | {'Config':<30} | {'AllN':<5} | {'OOSN':<5} | {'WR %':<6} | {'MFE($)':<7} | "
        f"{'MAE($)':<7} | {'Dur(t)':<9} | {'Net($5/L)':<10} | {'PF($5/L)':<9} | {'Net($0.50)':<11} | {'MaxDD($)':<10}"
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
            print(f"{cfg['id']:<4} | {cfg['name']:<30} | {tot_n:<5} | {0:<5} | {'N/A':<6} | {'N/A':<7} | {'N/A':<7} | {'N/A':<9} | {'$0.00':<10} | {'0.00':<9} | {'$0.00':<11} | {'$0.00':<10}")
            continue
        wr = sum(1 for tr in oos_tr if (tr["pnl"] - 0.05) > 0) / oos_n * 100.0
        avg_mfe = sum(tr["mfe"] for tr in oos_tr) / oos_n
        avg_mae = sum(tr["mae"] for tr in oos_tr) / oos_n
        avg_dur = sum(tr["dur"] for tr in oos_tr) / oos_n
        gross_5l = sum(tr["pnl"] - 0.05 for tr in oos_tr)
        pos_5l = sum(max(0.0, tr["pnl"] - 0.05) for tr in oos_tr)
        neg_5l = sum(abs(min(0.0, tr["pnl"] - 0.05)) for tr in oos_tr)
        pf = (pos_5l / neg_5l) if neg_5l > 1e-9 else 99.9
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
            f"{cfg['id']:<4} | {cfg['name']:<30} | {tot_n:<5} | {oos_n:<5} | {wr:5.1f}% | "
            f"${avg_mfe:5.2f} | ${avg_mae:5.2f} | {avg_dur:8.0f} | "
            f"{'+$' if gross_5l>=0 else '-$'}{abs(gross_5l):7.2f} | {pf:7.2f} | "
            f"{'+$' if gross_05>=0 else '-$'}{abs(gross_05):8.2f} | -${abs(max_dd):7.2f}"
        )
    print(sep + "\n")


def print_diag_table(trades_by_cfg):
    print("=" * 105)
    print("Structural Diagnostics: Arm-to-Entry Delay + Exit Reason (OOS)")
    print("=" * 105)
    hdr = f"{'ID':<4} | {'AvgDelay':<10} | {'MedDelay':<10} | {'%Struct':<8} | {'%SL':<6} | {'%MAX':<6} | {'AvgWinDur':<10} | {'AvgLossDur':<10}"
    print(hdr)
    print("-" * len(hdr))
    for c_idx, cfg in enumerate(CONFIGS):
        oos_tr = [tr for tr in trades_by_cfg[c_idx] if tr["is_oos"]]
        if not oos_tr:
            print(f"{cfg['id']:<4} | {'N/A':<10} | {'N/A':<10} | {'N/A':<8} | {'N/A':<6} | {'N/A':<6} | {'N/A':<10} | {'N/A':<10}")
            continue
        delays = sorted([tr["arm_delay"] for tr in oos_tr])
        n = len(oos_tr)
        n_struct = sum(1 for tr in oos_tr if tr["reason"] in ("TROUGH", "CREST"))
        n_sl = sum(1 for tr in oos_tr if tr["reason"] == "SL")
        n_max = sum(1 for tr in oos_tr if tr["reason"] == "MAX")
        w = [tr["dur"] for tr in oos_tr if (tr["pnl"] - 0.05) > 0]
        l = [tr["dur"] for tr in oos_tr if (tr["pnl"] - 0.05) <= 0]
        print(f"{cfg['id']:<4} | {sum(delays)/n:10.0f} | {delays[n//2]:10d} | {n_struct/n*100:7.1f}% | {n_sl/n*100:5.1f}% | {n_max/n*100:5.1f}% | {sum(w)/len(w) if w else 0:10.0f} | {sum(l)/len(l) if l else 0:10.0f}")
    print("=" * 105)


if __name__ == "__main__":
    t0 = time.time()
    trades = [[] for _ in range(len(CONFIGS))]
    samples = ([], [], [])
    pulse_counts = [0, 0]
    for m, is_oos in [("2026-09", False), ("2026-10", True), ("2026-11", True), ("2026-12", True)]:
        ticks = load_month_ticks(m)
        if not ticks:
            continue
        mt0 = time.time()
        run_month(ticks, is_oos, trades, samples, pulse_counts)
        print(f"  Processed {m} in {time.time() - mt0:.1f}s")
        del ticks
    print(f"\nDone in {time.time() - t0:.2f}s | Arm BUY pulses={pulse_counts[0]} SELL pulses={pulse_counts[1]}\n")
    print_slope_diagnostics(samples)
    print_metrics_table(trades)
    print_diag_table(trades)
