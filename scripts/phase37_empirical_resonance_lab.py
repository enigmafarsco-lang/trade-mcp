#!/usr/bin/env python3
"""
Phase 37: Empirical Multi-Scale Resonance Lab & Parametric Density Explorer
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
    """Load ticks for a single month ('Sep', 'Oct', 'Nov', 'Dec') from /tmp/*.pkl or local tick files."""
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

    # Fallback: auto-discover local XAUUSD_i tick files
    try:
        from trade_mcp.candle_replay import discover_local_tick_files, load_tick_quotes_csv
        extra = [str(Path.home() / "trade-mcp"), "/tmp"]
        files = discover_local_tick_files(extra_dirs=extra, symbol="XAUUSD_i")
        matched = [f for f in files if ym in str(f)]
        if matched:
            ticks = []
            for fp in matched:
                qs = load_tick_quotes_csv(fp, max_ticks=3_000_000)
                ticks.extend(qs)
            print(f"[+] Loaded {m:<3} from {len(matched)} local tick file(s) ({len(ticks):,} ticks)")
            return ticks
    except Exception as e:
        print(f"[-] Auto-discover fallback failed for {m}: {e}")
    return []


def simulate_month(ticks, configs, cooldown=2500, max_ticks=6000):
    """Stream one month of ticks in O(1) memory and evaluate all configs in a single pass."""
    n_ticks = len(ticks)
    if n_ticks == 0:
        return {c['id']: [] for c in configs}

    # Compact float arrays (bid, ask, m50, m300, m850, m2000, slope_m300, gs_200, gs_1000, dgs)
    bids = array('f')
    asks = array('f')

    ma50_buf = RingBuffer(50)
    ma300_buf = RingBuffer(300)
    ma850_buf = RingBuffer(850)
    ma2000_buf = RingBuffer(2000)
    grad_200_buf = RingBuffer(200)
    grad_1000_buf = RingBuffer(1000)
    gs1000_hist = RingBuffer(20)

    # First pass: collect candidate trigger indices for each config while streaming bids/asks
    triggers = {c['id']: [] for c in configs}
    last_entry = {c['id']: -999999 for c in configs}
    prev_gs = 0.0

    for i in range(n_ticks):
        mid, bid, ask = extract_tick_data(ticks[i])
        bids.append(bid)
        asks.append(ask)

        ma50_buf.append(mid)
        ma300_buf.append(mid)
        ma850_buf.append(mid)
        ma2000_buf.append(mid)

        if ma300_buf.size >= 20:
            cur_m300 = ma300_buf.mean()
            past_m300 = ma300_buf.get_lag(20)
            grad = (cur_m300 - past_m300) / 20.0 * 10000.0
        else:
            cur_m300 = ma300_buf.mean()
            grad = 0.0

        grad_200_buf.append(grad)
        grad_1000_buf.append(grad)
        gs_200 = grad_200_buf.sum_val
        gs_1000 = grad_1000_buf.sum_val
        gs1000_hist.append(gs_1000)

        cross_up = (prev_gs <= 350.0 and gs_1000 > 350.0)
        cross_dn = (prev_gs >= -350.0 and gs_1000 < -350.0)

        if cross_up or cross_dn:
            m50 = ma50_buf.mean()
            m300 = cur_m300
            m850 = ma850_buf.mean()
            m2000 = ma2000_buf.mean()
            slope_m300 = (m300 - ma300_buf.get_lag(10)) / 10.0 * 10000.0 if ma300_buf.size >= 10 else 0.0
            dgs = (gs_1000 - gs1000_hist.get_lag(10)) / 10.0 if gs1000_hist.size >= 10 else 0.0

            for cfg in configs:
                cid = cfg['id']
                if i - last_entry[cid] < cooldown:
                    continue
                min_slope = cfg['min_slope']
                min_dgs = cfg['min_dgs']
                req_gs200 = cfg['req_gs200']

                if cross_up:
                    if cfg['macro_type'] == 'DUAL':
                        macro_ok = (m300 > m850 and m850 > m2000 and slope_m300 >= min_slope)
                    else:
                        macro_ok = (m50 > m300 and m300 > m850 and m850 > m2000 and slope_m300 >= min_slope)
                    if macro_ok and dgs >= min_dgs and (not req_gs200 or gs_200 >= 40.0):
                        triggers[cid].append((i, 1, ask))
                        last_entry[cid] = i
                else:
                    if cfg['macro_type'] == 'DUAL':
                        macro_ok = (m300 < m850 and m850 < m2000 and slope_m300 <= -min_slope)
                    else:
                        macro_ok = (m50 < m300 and m300 < m850 and m850 < m2000 and slope_m300 <= -min_slope)
                    if macro_ok and dgs <= -min_dgs and (not req_gs200 or gs_200 <= -40.0):
                        triggers[cid].append((i, -1, bid))
                        last_entry[cid] = i

        prev_gs = gs_1000

    # Second pass: simulate trade paths using compact bid/ask arrays
    results = {}
    for cfg in configs:
        cid = cfg['id']
        tp = cfg['tp']
        sl = cfg['sl']
        trail_act = cfg.get('trail_act', 999.0)
        trail_r = cfg.get('trail_r', 0.0)
        trades = []
        for entry_idx, direction, ep in triggers[cid]:
            end_idx = min(n_ticks, entry_idx + max_ticks)
            peak_pnl = 0.0
            min_pnl = 0.0
            res = None
            reason = 'TIMEOUT'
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


def run_empirical_resonance_lab():
    start_time = time.time()
    print("=" * 145)
    print("Phase 37: Multi-Scale Resonance Discovery Lab — Empirical Exploration Matrix (Low-RAM Streaming)")
    print("=" * 145)

    grid_configs = [
        {'id': 'C01', 'name': 'Baseline Dual Macro', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 15.0, 'sl': 18.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C02', 'name': 'Slope Relaxed (0.02)', 'macro_type': 'DUAL', 'min_slope': 0.02, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 16.0, 'sl': 16.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C03', 'name': 'Slope Strict (0.06)',  'macro_type': 'DUAL', 'min_slope': 0.06, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 16.0, 'sl': 16.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C04', 'name': 'Slope Ultra (0.08)',   'macro_type': 'DUAL', 'min_slope': 0.08, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C05', 'name': 'Velocity Gate (dGS>=0.3)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.3, 'req_gs200': False, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C06', 'name': 'Velocity Gate (dGS>=0.6)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.6, 'req_gs200': False, 'tp': 20.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C07', 'name': 'Fast Coherence (GS200>=40)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.0, 'req_gs200': True, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C08', 'name': 'Coherence + Vel (dGS>=0.4)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.4, 'req_gs200': True, 'tp': 20.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C09', 'name': 'Quad Cascade (Slope 0.03)', 'macro_type': 'QUAD', 'min_slope': 0.03, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C10', 'name': 'Quad Cascade (Slope 0.05)', 'macro_type': 'QUAD', 'min_slope': 0.05, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 22.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C11', 'name': 'Quad + Vel (dGS>=0.3)',     'macro_type': 'QUAD', 'min_slope': 0.04, 'min_dgs': 0.3, 'req_gs200': False, 'tp': 24.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C12', 'name': 'Quad + Fast Coherence',     'macro_type': 'QUAD', 'min_slope': 0.04, 'min_dgs': 0.2, 'req_gs200': True,  'tp': 24.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C13', 'name': 'Asymmetric R:R=2.0 (TP20/SL10)', 'macro_type': 'DUAL', 'min_slope': 0.05, 'min_dgs': 0.3, 'req_gs200': True, 'tp': 20.0, 'sl': 10.0, 'trail_act': 10.0, 'trail_r': 0.50},
        {'id': 'C14', 'name': 'Asymmetric R:R=2.3 (TP28/SL12)', 'macro_type': 'DUAL', 'min_slope': 0.05, 'min_dgs': 0.3, 'req_gs200': True, 'tp': 28.0, 'sl': 12.0, 'trail_act': 12.0, 'trail_r': 0.60},
        {'id': 'C15', 'name': 'Asymmetric R:R=2.7 (TP32/SL12)', 'macro_type': 'DUAL', 'min_slope': 0.06, 'min_dgs': 0.4, 'req_gs200': True, 'tp': 32.0, 'sl': 12.0, 'trail_act': 14.0, 'trail_r': 0.65},
        {'id': 'C16', 'name': 'Quad Asymmetric R:R=2.5 (TP30/SL12)', 'macro_type': 'QUAD', 'min_slope': 0.04, 'min_dgs': 0.3, 'req_gs200': True, 'tp': 30.0, 'sl': 12.0, 'trail_act': 12.0, 'trail_r': 0.60},
    ]

    all_res = {c['id']: {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []} for c in grid_configs}
    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t0 = time.time()
        ticks = load_month_ticks(m)
        m_res = simulate_month(ticks, grid_configs)
        for cid, trades in m_res.items():
            all_res[cid][m] = trades
        print(f"[+] Processed {m:<3} ({len(ticks):,} ticks in {time.time() - t0:.1f}s)")
        del ticks

    print("\n" + "=" * 155)
    print(f"{'شناسه':<4} | {'پیکربندی ساختاری و فیلترها':<34} | {'کل N':<5} | {'OOS N':<5} | {'WR %':<6} | {'MFE ($)':<8} | {'MAE ($)':<8} | {'سود ($5/L)':<12} | {'PF ($5/L)':<10} | {'سود ($0.50)':<12} | {'PF ($0.50)':<10} | {'Max DD ($)':<11}")
    print("-" * 155)

    summary_rows = []
    for cfg in grid_configs:
        m_res = all_res[cfg['id']]
        all_trades = m_res['Sep'] + m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        oos_trades = m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        n_tot = len(all_trades)
        n_oos = len(oos_trades)
        if n_tot == 0 or n_oos == 0:
            print(f"{cfg['id']:<4} | {cfg['name']:<34} | {0:<5} | {0:<5} | {'N/A':<6} | {'N/A':<8} | {'N/A':<8} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<11}")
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

        summary_rows.append({
            'cfg': cfg, 'n_tot': n_tot, 'n_oos': n_oos,
            'wr': wr, 'mfe': avg_mfe, 'mae': avg_mae,
            'net_b': net_b, 'pf_b': pf_b,
            'net_t': net_t, 'pf_t': pf_t, 'max_dd': max_dd
        })
        star = " ★" if pf_b >= 1.50 else ""
        print(f"{cfg['id']:<4} | {cfg['name']:<34} | {n_tot:<5} | {n_oos:<5} | {wr:<5.1f}% | ${avg_mfe:<7.2f} | ${avg_mae:<7.2f} | ${net_b:<11.2f} | {pf_b:<9.2f}{star} | ${net_t:<11.2f} | {pf_t:<9.2f} | -${max_dd:<10.2f}")

    print("=" * 155)
    valid_rows = [r for r in summary_rows if r['n_oos'] >= 30]
    valid_rows.sort(key=lambda x: x['pf_b'], reverse=True)

    print("\n" + "=" * 105)
    print("🏆 برترین پیکربندی‌های مرز پارتو (Pareto Frontier) با بالاترین حاشیه سود و کفایت آماری:")
    print("=" * 105)
    for idx, r in enumerate(valid_rows[:3], 1):
        c = r['cfg']
        print(f"رتبه {idx}: پیکربندی {c['id']} ({c['name']})")
        print(f"   • فاکتور سودآوری OOS (کمیسیون $5/Lot): PF = {r['pf_b']:.2f} (سود خالص: ${r['net_b']:.2f})")
        print(f"   • فاکتور سودآوری OOS (کارمزد $0.50):    PF = {r['pf_t']:.2f} (سود خالص: ${r['net_t']:.2f})")
        print(f"   • تعداد معاملات OOS: {r['n_oos']} معامله | نرخ برد: {r['wr']:.1f}%")
        print(f"   • میانگین MFE: ${r['mfe']:.2f} | میانگین MAE: ${r['mae']:.2f} | حداکثر افت حساب: -${r['max_dd']:.2f}")
        print("-" * 105)

    print(f"\n[+] Empirical Matrix Exploration completed in {time.time() - start_time:.2f}s")


if __name__ == "__main__":
    run_empirical_resonance_lab()
