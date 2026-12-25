#!/usr/bin/env python3
"""
Phase 38: Macro-Compression & Kinetic Horizon Engine (Low-RAM Streaming)
Repository: enigmafarsco-lang/trade-mcp
Branch: arena/fa14e785-trade-mcp
Pure Python stdlib script (auto-discovers local XAUUSD_i tick files if /tmp/*.pkl is absent).
"""

import os
import sys
import glob
import pickle
import time
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))


class RingBuffer:
    __slots__ = ('data', 'capacity', 'size', 'head', 'sum_val')

    def __init__(self, capacity: int):
        self.capacity = capacity
        self.data = [0.0] * capacity
        self.size = 0
        self.head = 0
        self.sum_val = 0.0

    def append(self, val: float):
        if self.size < self.capacity:
            self.data[self.head] = val
            self.sum_val += val
            self.size += 1
            self.head = (self.head + 1) % self.capacity
        else:
            self.sum_val += val - self.data[self.head]
            self.data[self.head] = val
            self.head = (self.head + 1) % self.capacity

    def mean(self) -> float:
        return self.sum_val / self.size if self.size > 0 else 0.0

    def get_lag(self, lag: int) -> float:
        if lag >= self.size:
            return self.data[0]
        idx = (self.head - 1 - lag) % self.capacity
        return self.data[idx]


def extract_tick_data(t):
    if isinstance(t, dict):
        bid = float(t.get('bid', t.get('Bid', t.get('price', 0.0))))
        ask = float(t.get('ask', t.get('Ask', t.get('price', 0.0))))
        if ask == 0.0 or ask < bid:
            ask = bid + 0.15
        return (bid + ask) / 2.0, bid, ask
    elif isinstance(t, (list, tuple)):
        if len(t) >= 3:
            bid = float(t[1])
            ask = float(t[2])
            return (bid + ask) / 2.0, bid, ask
        elif len(t) >= 2:
            p = float(t[1])
            return p, p - 0.075, p + 0.075
        p = float(t[0])
        return p, p - 0.075, p + 0.075
    elif hasattr(t, 'bid') and hasattr(t, 'ask'):
        return (t.bid + t.ask) / 2.0, t.bid, t.ask
    elif hasattr(t, 'price'):
        p = float(t.price)
        return p, p - 0.075, p + 0.075
    p = float(t)
    return p, p - 0.075, p + 0.075


def load_month_ticks(m: str):
    all_pkls = sorted(glob.glob("/tmp/*.pkl"))
    month_configs = {
        'Sep': (["sep_ticks", "2026_09", "2026-09", "sep"], "2026-09"),
        'Oct': (["oct_ticks", "2026_10", "2026-10", "oct"], "2026-10"),
        'Nov': (["nov_ticks", "2026_11", "2026-11", "nov"], "2026-11"),
        'Dec': (["dec_ticks", "2026_12", "2026-12", "dec"], "2026-12"),
    }
    pats, ym = month_configs[m]
    for pat in pats:
        for fp in all_pkls:
            fn = os.path.basename(fp).lower()
            if "raw" in fn:
                continue
            if pat in fn:
                try:
                    with open(fp, "rb") as f:
                        d = pickle.load(f)
                    ticks = d if isinstance(d, list) else d.get("ticks", [])
                    if ticks:
                        print(f"[+] Loaded clean {m:<3} from {fp} ({len(ticks):,} ticks)")
                        return ticks
                except Exception as e:
                    print(f"[-] Error loading {fp}: {e}")

    try:
        from trade_mcp.candle_replay import discover_local_tick_files, load_local_tick_files
        extra = [str(Path.home() / "trade-mcp"), "/tmp"]
        files = discover_local_tick_files(extra_dirs=extra, symbol="XAUUSD_i")
        matched = [f for f in files if ym in str(f)]
        if matched:
            ticks = load_local_tick_files(matched, max_ticks=3_000_000)
            print(f"[+] Loaded {m:<3} from {len(matched)} local tick file(s) ({len(ticks):,} ticks)")
            return ticks
    except Exception as e:
        print(f"[-] Auto-discover fallback failed for {m}: {e}")
    return []


def simulate_month(ticks, configs, cooldown=2500):
    n_ticks = len(ticks)
    if n_ticks == 0:
        return {c['id']: [] for c in configs}

    bids = array('f')
    asks = array('f')
    ma300_buf = RingBuffer(300)
    ma850_buf = RingBuffer(850)
    ma2000_buf = RingBuffer(2000)
    grad_1000_buf = RingBuffer(1000)

    triggers = {c['id']: [] for c in configs}
    last_entry = {c['id']: -999999 for c in configs}
    prev_gs = 0.0

    for i in range(n_ticks):
        mid, bid, ask = extract_tick_data(ticks[i])
        bids.append(bid)
        asks.append(ask)

        ma300_buf.append(mid)
        ma850_buf.append(mid)
        ma2000_buf.append(mid)

        cur_m300 = ma300_buf.mean()
        if ma300_buf.size >= 20:
            grad = (cur_m300 - ma300_buf.get_lag(20)) / 20.0 * 10000.0
        else:
            grad = 0.0

        grad_1000_buf.append(grad)
        gs_1000 = grad_1000_buf.sum_val

        cross_up = (prev_gs <= 350.0 and gs_1000 > 350.0)
        cross_dn = (prev_gs >= -350.0 and gs_1000 < -350.0)

        if cross_up or cross_dn:
            m300 = cur_m300
            m850 = ma850_buf.mean()
            m2000 = ma2000_buf.mean()
            slope_m300 = (m300 - ma300_buf.get_lag(10)) / 10.0 * 10000.0 if ma300_buf.size >= 10 else 0.0
            ext_2000 = abs(m300 - m2000)

            for cfg in configs:
                cid = cfg['id']
                if i - last_entry[cid] < cooldown:
                    continue
                if ext_2000 > cfg['ext']:
                    continue
                ms = cfg['slope']
                if cross_up and m300 > m850 and m850 > m2000 and slope_m300 >= ms:
                    triggers[cid].append((i, 1, ask))
                    last_entry[cid] = i
                elif cross_dn and m300 < m850 and m850 < m2000 and slope_m300 <= -ms:
                    triggers[cid].append((i, -1, bid))
                    last_entry[cid] = i

        prev_gs = gs_1000

    results = {}
    for cfg in configs:
        cid = cfg['id']
        tp = cfg['tp']
        sl = cfg['sl']
        max_ticks = cfg['ticks']
        trail_act = cfg['tr_a']
        trail_r = cfg['tr_r']
        trades = []
        for entry_idx, direction, ep in triggers[cid]:
            end_idx = min(n_ticks, entry_idx + max_ticks)
            peak_pnl = 0.0
            min_pnl = 0.0
            res = None
            reason = 'TIME_HORIZON'
            for s in range(entry_idx + 1, end_idx):
                pnl = (bids[s] - ep) if direction == 1 else (ep - asks[s])
                if pnl > peak_pnl:
                    peak_pnl = pnl
                if pnl < min_pnl:
                    min_pnl = pnl
                if pnl >= tp:
                    res = tp
                    reason = 'TP'
                    break
                sl_floor = -sl
                if peak_pnl >= trail_act:
                    tf = peak_pnl * trail_r
                    if tf > sl_floor:
                        sl_floor = tf
                if pnl <= sl_floor:
                    res = sl_floor
                    reason = 'SL'
                    break
            if res is None:
                res = (bids[end_idx - 1] - ep) if direction == 1 else (ep - asks[end_idx - 1])
            trades.append({'pnl': res, 'mfe': peak_pnl, 'mae': min_pnl, 'reason': reason})
        results[cid] = trades
    return results


def run_phase38_master():
    start_time = time.time()
    print("=" * 150)
    print("Phase 38: Macro-Compression & Kinetic Horizon Optimization Matrix (Low-RAM Streaming)")
    print("=" * 150)

    test_matrix = [
        {'id': 'M01', 'name': 'Baseline (No Extension Limit)', 'ext': 999.0, 'slope': 0.04, 'tp': 15.0, 'sl': 18.0, 'ticks': 6000, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M02', 'name': 'Kinetic Horizon (1500 Ticks)', 'ext': 999.0, 'slope': 0.04, 'tp': 12.0, 'sl': 12.0, 'ticks': 1500, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M03', 'name': 'Kinetic Horizon (1000 Ticks)', 'ext': 999.0, 'slope': 0.04, 'tp': 10.0, 'sl': 10.0, 'ticks': 1000, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M04', 'name': 'Base Inception (Ext<=15.0)',   'ext': 15.0,  'slope': 0.04, 'tp': 12.0, 'sl': 8.0,  'ticks': 1500, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M05', 'name': 'Base Inception (Ext<=10.0)',   'ext': 10.0,  'slope': 0.04, 'tp': 12.0, 'sl': 7.0,  'ticks': 1500, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M06', 'name': 'Base Inception (Ext<=7.5)',    'ext': 7.5,   'slope': 0.04, 'tp': 11.0, 'sl': 6.0,  'ticks': 1200, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M07', 'name': 'Ultra-Base Squeeze (Ext<=5.0)','ext': 5.0,   'slope': 0.04, 'tp': 10.0, 'sl': 5.0,  'ticks': 1200, 'tr_a': 999.0, 'tr_r': 0.0},
        {'id': 'M08', 'name': 'Asymmetric Base (TP11/SL6)',   'ext': 8.5,   'slope': 0.05, 'tp': 11.0, 'sl': 6.0,  'ticks': 1500, 'tr_a': 7.0,   'tr_r': 0.50},
        {'id': 'M09', 'name': 'Asymmetric Base (TP12/SL5.5)', 'ext': 8.0,   'slope': 0.05, 'tp': 12.0, 'sl': 5.5,  'ticks': 1500, 'tr_a': 7.5,   'tr_r': 0.55},
        {'id': 'M10', 'name': 'Asymmetric Base (TP14/SL6)',   'ext': 8.0,   'slope': 0.05, 'tp': 14.0, 'sl': 6.0,  'ticks': 1500, 'tr_a': 8.0,   'tr_r': 0.60},
        {'id': 'M11', 'name': 'High-Resonance Squeeze (TP13/SL5.5)', 'ext': 6.5, 'slope': 0.06, 'tp': 13.0, 'sl': 5.5, 'ticks': 1200, 'tr_a': 8.0, 'tr_r': 0.60},
    ]

    all_res = {c['id']: {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []} for c in test_matrix}
    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t0 = time.time()
        ticks = load_month_ticks(m)
        m_res = simulate_month(ticks, test_matrix)
        for cid, trades in m_res.items():
            all_res[cid][m] = trades
        print(f"[+] Processed {m:<3} ({len(ticks):,} ticks in {time.time() - t0:.1f}s)")
        del ticks

    print("\n" + "=" * 155)
    print(f"{'شناسه':<4} | {'پیکربندی مدل علمی':<36} | {'کل N':<5} | {'OOS N':<5} | {'WR %':<6} | {'MFE ($)':<8} | {'MAE ($)':<8} | {'سود ($5/L)':<12} | {'PF ($5/L)':<10} | {'سود ($0.50)':<12} | {'PF ($0.50)':<10} | {'Max DD ($)':<11}")
    print("-" * 155)

    summary = []
    for cfg in test_matrix:
        m_res = all_res[cfg['id']]
        all_trades = m_res['Sep'] + m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        oos_trades = m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        n_tot = len(all_trades)
        n_oos = len(oos_trades)
        if n_tot == 0 or n_oos == 0:
            print(f"{cfg['id']:<4} | {cfg['name']:<36} | {0:<5} | {0:<5} | {'N/A':<6} | {'N/A':<8} | {'N/A':<8} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<11}")
            continue

        wins = sum(1 for t in oos_trades if t['pnl'] > 0)
        wr = wins / n_oos * 100.0
        avg_mfe = sum(t['mfe'] for t in oos_trades) / n_oos
        avg_mae = sum(t['mae'] for t in oos_trades) / n_oos

        pnl_b = [t['pnl'] - 0.05 for t in oos_trades]
        pnl_t = [t['pnl'] - 0.50 for t in oos_trades]
        net_b = sum(pnl_b)
        gp_b = sum(p for p in pnl_b if p > 0)
        gn_b = abs(sum(p for p in pnl_b if p < 0))
        pf_b = gp_b / gn_b if gn_b > 0 else 99.0

        net_t = sum(pnl_t)
        gp_t = sum(p for p in pnl_t if p > 0)
        gn_t = abs(sum(p for p in pnl_t if p < 0))
        pf_t = gp_t / gn_t if gn_t > 0 else 99.0

        bal = 2000.0
        peak = 2000.0
        max_dd = 0.0
        for t in oos_trades:
            f_low = bal + t['mae'] - 0.05
            dd = peak - f_low
            if dd > max_dd:
                max_dd = dd
            bal += t['pnl'] - 0.05
            if bal > peak:
                peak = bal

        summary.append({
            'cfg': cfg, 'n_tot': n_tot, 'n_oos': n_oos,
            'wr': wr, 'mfe': avg_mfe, 'mae': avg_mae,
            'net_b': net_b, 'pf_b': pf_b,
            'net_t': net_t, 'pf_t': pf_t, 'max_dd': max_dd
        })
        star = " ★" if pf_b >= 1.50 else ""
        print(f"{cfg['id']:<4} | {cfg['name']:<36} | {n_tot:<5} | {n_oos:<5} | {wr:<5.1f}% | ${avg_mfe:<7.2f} | ${avg_mae:<7.2f} | ${net_b:<11.2f} | {pf_b:<9.2f}{star} | ${net_t:<11.2f} | {pf_t:<9.2f} | -${max_dd:<10.2f}")

    print("=" * 155)
    valid_models = [r for r in summary if r['n_oos'] >= 25]
    valid_models.sort(key=lambda x: x['pf_b'], reverse=True)

    print("\n" + "=" * 110)
    print("🏆 برترین ساختارهای کشف‌شده بر اساس همبستگی با فیزیک واقعی امواج طلا:")
    print("=" * 110)
    for idx, r in enumerate(valid_models[:3], 1):
        c = r['cfg']
        print(f"رتبه {idx}: مدل {c['id']} — {c['name']}")
        print(f"   • فاکتور سودآوری OOS ($5/Lot):   PF = {r['pf_b']:.2f} (سود خالص: ${r['net_b']:.2f})")
        print(f"   • فاکتور سودآوری OOS ($0.50):    PF = {r['pf_t']:.2f} (سود خالص: ${r['net_t']:.2f})")
        print(f"   • تعداد معاملات OOS: {r['n_oos']} معامله | نرخ برد: {r['wr']:.1f}%")
        print(f"   • میانگین MFE: ${r['mfe']:.2f} | میانگین MAE: ${r['mae']:.2f} | حداکثر دراوداون: -${r['max_dd']:.2f}")
        print("-" * 110)

    print(f"\n[+] Phase 38 completed in {time.time() - start_time:.2f}s")


if __name__ == "__main__":
    run_phase38_master()
