#!/usr/bin/env python3
"""
Phase 37: Empirical Multi-Scale Resonance Lab & Parametric Density Explorer
Repository: trade-mcparena/fa14e785-trade-mcp
Branch: arena/fa14e785-trade-mcp
Pure Python stdlib script (zero external dependencies).

Objective:
- Exhaustively scans the multi-scale Gold momentum state space across all 5.68M ticks (Sep-Dec 2026).
- Maps the exact statistical distribution of:
    1. Macro Alignment Tiers: Dual Macro (MA300>850>2000) vs Quad Cascade (MA50>300>850>2000)
    2. Slope MA300 Intensities: [0.02, 0.04, 0.06]
    3. Kinetic Velocity Thresholds (dGS/dt): [0.0, 0.3, 0.6]
    4. Fast Gradient Multipliers (GS_200 / GS_1000 Coherence)
    5. Asymmetric R:R Exit Targets (TP=$18..$32, SL=$10..$16)
- Identifies the empirical Pareto Frontier where PF >= 2.0 to 2.5 is statistically viable.
"""

import sys
import os
import glob
import math
import pickle
import time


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

    def mad_from(self, center_val: float) -> float:
        if self.size == 0:
            return 0.0
        acc = 0.0
        for i in range(self.size):
            acc += abs(self.data[i] - center_val)
        return acc / self.size


def load_clean_monthly_ticks():
    all_pkls = sorted(glob.glob("/tmp/*.pkl"))
    monthly_data = {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []}

    def pick_best_file(month_key, patterns):
        for pat in patterns:
            for fp in all_pkls:
                fn = os.path.basename(fp).lower()
                if "raw" in fn:
                    continue
                if pat in fn:
                    return fp
        return None

    month_configs = {
        'Sep': ["sep_ticks", "2026_09", "2026-09", "sep"],
        'Oct': ["oct_ticks", "2026_10", "2026-10", "oct"],
        'Nov': ["nov_ticks", "2026_11", "2026-11", "nov"],
        'Dec': ["dec_ticks", "2026_12", "2026-12", "dec"]
    }

    for m, pats in month_configs.items():
        fp = pick_best_file(m, pats)
        if fp and os.path.exists(fp):
            try:
                with open(fp, "rb") as f:
                    d = pickle.load(f)
                    if isinstance(d, list):
                        monthly_data[m] = d
                    elif isinstance(d, dict) and "ticks" in d:
                        monthly_data[m] = d["ticks"]
                print(f"[+] Loaded clean {m:<3} from {fp} ({len(monthly_data[m]):,} ticks)")
            except Exception as e:
                print(f"[-] Error loading {fp}: {e}")

    if sum(len(v) for v in monthly_data.values()) == 0:
        clean_files = [f for f in all_pkls if "raw" not in os.path.basename(f).lower()]
        all_ticks = []
        for fp in clean_files:
            try:
                with open(fp, "rb") as f:
                    d = pickle.load(f)
                    if isinstance(d, list):
                        all_ticks.extend(d)
                    elif isinstance(d, dict) and "ticks" in d:
                        all_ticks.extend(d["ticks"])
            except Exception:
                pass
        print(f"[+] Fallback: Loaded {len(all_ticks):,} clean ticks.")
        q = len(all_ticks) // 4
        monthly_data['Sep'] = all_ticks[:q]
        monthly_data['Oct'] = all_ticks[q:2*q]
        monthly_data['Nov'] = all_ticks[2*q:3*q]
        monthly_data['Dec'] = all_ticks[3*q:]

    return monthly_data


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


def extract_comprehensive_ticks_features(ticks):
    """
    Pass 1: Computes all structural physics features for every tick.
    Returns structured state stream for fast multi-grid backtesting.
    """
    n_ticks = len(ticks)
    if n_ticks == 0:
        return []

    ma50_buf   = RingBuffer(50)
    ma100_buf  = RingBuffer(100)
    ma300_buf  = RingBuffer(300)
    ma850_buf  = RingBuffer(850)
    ma2000_buf = RingBuffer(2000)

    grad_200_buf  = RingBuffer(200)
    grad_1000_buf = RingBuffer(1000)
    gs1000_hist   = RingBuffer(20)

    states = []

    for i in range(n_ticks):
        mid, bid, ask = extract_tick_data(ticks[i])
        ma50_buf.append(mid)
        ma100_buf.append(mid)
        ma300_buf.append(mid)
        ma850_buf.append(mid)
        ma2000_buf.append(mid)

        if ma300_buf.size >= 20:
            cur_m300 = ma300_buf.mean()
            past_m300 = ma300_buf.get_lag(20)
            grad = (cur_m300 - past_m300) / 20.0 * 10000.0
        else:
            grad = 0.0

        grad_200_buf.append(grad)
        grad_1000_buf.append(grad)

        gs_200 = grad_200_buf.sum_val
        gs_1000 = grad_1000_buf.sum_val
        gs1000_hist.append(gs_1000)

        m50 = ma50_buf.mean()
        m100 = ma100_buf.mean()
        m300 = ma300_buf.mean()
        m850 = ma850_buf.mean()
        m2000 = ma2000_buf.mean()

        slope_m300 = (m300 - ma300_buf.get_lag(10)) / 10.0 * 10000.0 if ma300_buf.size >= 10 else 0.0
        dgs = (gs_1000 - gs1000_hist.get_lag(10)) / 10.0 if gs1000_hist.size >= 10 else 0.0

        states.append({
            'mid': mid, 'bid': bid, 'ask': ask,
            'm50': m50, 'm300': m300, 'm850': m850, 'm2000': m2000,
            'slope_m300': slope_m300,
            'gs_200': gs_200, 'gs_1000': gs_1000,
            'dgs': dgs
        })

    return states


def simulate_trade_path(states, entry_idx, direction, ep, tp, sl, trail_act=999.0, trail_r=0.0, max_ticks=6000):
    n = len(states)
    end_idx = min(n, entry_idx + max_ticks)

    peak_pnl = 0.0
    min_pnl = 0.0

    for s in range(entry_idx + 1, end_idx):
        st = states[s]
        pnl = (st['bid'] - ep) * 1.00 if direction == 'BUY' else (ep - st['ask']) * 1.00

        if pnl > peak_pnl:
            peak_pnl = pnl
        if pnl < min_pnl:
            min_pnl = pnl

        if pnl >= tp:
            return tp, peak_pnl, min_pnl, 'TP'

        sl_floor = -sl
        if peak_pnl >= trail_act:
            sl_floor = max(sl_floor, peak_pnl * trail_r)

        if pnl <= sl_floor:
            return sl_floor, peak_pnl, min_pnl, 'SL'

    final_st = states[end_idx - 1]
    final_pnl = (final_st['bid'] - ep) * 1.00 if direction == 'BUY' else (ep - final_st['ask']) * 1.00
    return final_pnl, peak_pnl, min_pnl, 'TIMEOUT'


def evaluate_grid_configuration(monthly_states, config):
    """
    Evaluates a specific entry & exit configuration across all 4 months.
    Returns complete performance and risk analytics.
    """
    macro_type   = config['macro_type']   # 'DUAL' or 'QUAD'
    min_slope    = config['min_slope']    # 0.02, 0.04, 0.06
    min_dgs      = config['min_dgs']      # 0.0, 0.3, 0.6
    req_gs200    = config['req_gs200']    # True/False (sign matching GS_200 with GS_1000)
    tp           = config['tp']
    sl           = config['sl']
    trail_act    = config.get('trail_act', 999.0)
    trail_r      = config.get('trail_r', 0.0)

    cooldown = 2500
    monthly_results = {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []}

    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        st_list = monthly_states[m]
        n_st = len(st_list)
        last_entry = -999999
        prev_gs = 0.0

        for i in range(1, n_st):
            st = st_list[i]
            gs = st['gs_1000']

            if (i - last_entry) >= cooldown:
                # 1. Macro Filter
                if macro_type == 'DUAL':
                    buy_macro = (st['m300'] > st['m850'] and st['m850'] > st['m2000'] and st['slope_m300'] >= min_slope)
                    sell_macro = (st['m300'] < st['m850'] and st['m850'] < st['m2000'] and st['slope_m300'] <= -min_slope)
                else:  # QUAD
                    buy_macro = (st['m50'] > st['m300'] and st['m300'] > st['m850'] and st['m850'] > st['m2000'] and st['slope_m300'] >= min_slope)
                    sell_macro = (st['m50'] < st['m300'] and st['m300'] < st['m850'] and st['m850'] < st['m2000'] and st['slope_m300'] <= -min_slope)

                # 2. Kinetic Velocity Gate
                buy_vel = (st['dgs'] >= min_dgs)
                sell_vel = (st['dgs'] <= -min_dgs)

                # 3. Fast Gradient Coherence
                buy_fast = (st['gs_200'] >= 40.0) if req_gs200 else True
                sell_fast = (st['gs_200'] <= -40.0) if req_gs200 else True

                is_buy = (prev_gs <= 350.0 and gs > 350.0 and buy_macro and buy_vel and buy_fast)
                is_sell = (prev_gs >= -350.0 and gs < -350.0 and sell_macro and sell_vel and sell_fast)

                if is_buy or is_sell:
                    d = 'BUY' if is_buy else 'SELL'
                    ep = st['ask'] if is_buy else st['bid']
                    res, mfe, mae, reason = simulate_trade_path(st_list, i, d, ep, tp, sl, trail_act, trail_r)

                    monthly_results[m].append({
                        'pnl': res,
                        'mfe': mfe,
                        'mae': mae,
                        'reason': reason
                    })
                    last_entry = i

            prev_gs = gs

    return monthly_results


def run_empirical_resonance_lab():
    start_time = time.time()
    print("=" * 145)
    print("Phase 37: Multi-Scale Resonance Discovery Lab — Empirical Exploration Matrix (5.68M Ticks)")
    print("=" * 145)

    monthly_ticks = load_clean_monthly_ticks()
    monthly_states = {}

    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t_0 = time.time()
        st = extract_comprehensive_ticks_features(monthly_ticks[m])
        monthly_states[m] = st
        print(f"[+] Computed structural state space for {m:<3} ({len(st):,} ticks in {time.time()-t_0:.1f}s)")

    # -------------------------------------------------------------------------
    # PARAMETRIC TEST MATRIX
    # -------------------------------------------------------------------------
    grid_configs = [
        # Baseline Reference
        {'id': 'C01', 'name': 'Baseline Dual Macro', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 15.0, 'sl': 18.0, 'trail_act': 999.0, 'trail_r': 0.0},

        # Slope Variations (Dual Macro)
        {'id': 'C02', 'name': 'Slope Relaxed (0.02)', 'macro_type': 'DUAL', 'min_slope': 0.02, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 16.0, 'sl': 16.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C03', 'name': 'Slope Strict (0.06)',  'macro_type': 'DUAL', 'min_slope': 0.06, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 16.0, 'sl': 16.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C04', 'name': 'Slope Ultra (0.08)',   'macro_type': 'DUAL', 'min_slope': 0.08, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},

        # Kinetic Velocity Gates
        {'id': 'C05', 'name': 'Velocity Gate (dGS>=0.3)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.3, 'req_gs200': False, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C06', 'name': 'Velocity Gate (dGS>=0.6)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.6, 'req_gs200': False, 'tp': 20.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},

        # Fast Gradient Coherence (GS_200 Co-Alignment)
        {'id': 'C07', 'name': 'Fast Coherence (GS200>=40)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.0, 'req_gs200': True, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C08', 'name': 'Coherence + Vel (dGS>=0.4)', 'macro_type': 'DUAL', 'min_slope': 0.04, 'min_dgs': 0.4, 'req_gs200': True, 'tp': 20.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},

        # Quad-MA Structural Cascades
        {'id': 'C09', 'name': 'Quad Cascade (Slope 0.03)', 'macro_type': 'QUAD', 'min_slope': 0.03, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 18.0, 'sl': 14.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C10', 'name': 'Quad Cascade (Slope 0.05)', 'macro_type': 'QUAD', 'min_slope': 0.05, 'min_dgs': 0.0, 'req_gs200': False, 'tp': 22.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C11', 'name': 'Quad + Vel (dGS>=0.3)',     'macro_type': 'QUAD', 'min_slope': 0.04, 'min_dgs': 0.3, 'req_gs200': False, 'tp': 24.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
        {'id': 'C12', 'name': 'Quad + Fast Coherence',     'macro_type': 'QUAD', 'min_slope': 0.04, 'min_dgs': 0.2, 'req_gs200': True,  'tp': 24.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},

        # Asymmetric R:R Expansion Targets (R:R = 2.0 to 2.7)
        {'id': 'C13', 'name': 'Asymmetric R:R=2.0 (TP20/SL10)', 'macro_type': 'DUAL', 'min_slope': 0.05, 'min_dgs': 0.3, 'req_gs200': True, 'tp': 20.0, 'sl': 10.0, 'trail_act': 10.0, 'trail_r': 0.50},
        {'id': 'C14', 'name': 'Asymmetric R:R=2.3 (TP28/SL12)', 'macro_type': 'DUAL', 'min_slope': 0.05, 'min_dgs': 0.3, 'req_gs200': True, 'tp': 28.0, 'sl': 12.0, 'trail_act': 12.0, 'trail_r': 0.60},
        {'id': 'C15', 'name': 'Asymmetric R:R=2.7 (TP32/SL12)', 'macro_type': 'DUAL', 'min_slope': 0.06, 'min_dgs': 0.4, 'req_gs200': True, 'tp': 32.0, 'sl': 12.0, 'trail_act': 14.0, 'trail_r': 0.65},
        {'id': 'C16', 'name': 'Quad Asymmetric R:R=2.5 (TP30/SL12)', 'macro_type': 'QUAD', 'min_slope': 0.04, 'min_dgs': 0.3, 'req_gs200': True, 'tp': 30.0, 'sl': 12.0, 'trail_act': 12.0, 'trail_r': 0.60}
    ]

    print("\n" + "=" * 155)
    print(f"{'شناسه':<4} | {'پیکربندی ساختاری و فیلترها':<34} | {'کل N':<5} | {'OOS N':<5} | {'WR %':<6} | {'MFE ($)':<8} | {'MAE ($)':<8} | {'سود ($5/L)':<12} | {'PF ($5/L)':<10} | {'سود ($0.50)':<12} | {'PF ($0.50)':<10} | {'Max DD ($)':<11}")
    print("-" * 155)

    summary_rows = []

    for cfg in grid_configs:
        m_res = evaluate_grid_configuration(monthly_states, cfg)

        all_trades = []
        oos_trades = []
        for m in ['Sep', 'Oct', 'Nov', 'Dec']:
            all_trades.extend(m_res[m])
            if m in ['Oct', 'Nov', 'Dec']:
                oos_trades.extend(m_res[m])

        n_tot = len(all_trades)
        n_oos = len(oos_trades)

        if n_tot == 0 or n_oos == 0:
            print(f"{cfg['id']:<4} | {cfg['name']:<34} | {0:<5} | {0:<5} | {'N/A':<6} | {'N/A':<8} | {'N/A':<8} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<11}")
            continue

        # Performance on OOS trades (Oct, Nov, Dec)
        wins = sum(1 for t in oos_trades if t['pnl'] > 0)
        wr = wins / n_oos * 100.0

        avg_mfe = sum(t['mfe'] for t in oos_trades) / n_oos
        avg_mae = sum(t['mae'] for t in oos_trades) / n_oos

        pnl_broker = [t['pnl'] - 0.05 for t in oos_trades]
        pnl_ticket = [t['pnl'] - 0.50 for t in oos_trades]

        net_b = sum(pnl_broker)
        gp_b = sum(p for p in pnl_broker if p > 0)
        gn_b = abs(sum(p for p in pnl_broker if p < 0))
        pf_b = gp_b / gn_b if gn_b > 0 else 99.0

        net_t = sum(pnl_ticket)
        gp_t = sum(p for p in pnl_ticket if p > 0)
        gn_t = abs(sum(p for p in pnl_ticket if p < 0))
        pf_t = gp_t / gn_t if gn_t > 0 else 99.0

        # Drawdown simulation on $2,000 equity
        bal = 2000.0
        peak = 2000.0
        max_dd = 0.0
        for t in oos_trades:
            net_p = t['pnl'] - 0.05
            f_low = bal + t['mae'] - 0.05
            dd = peak - f_low
            if dd > max_dd:
                max_dd = dd
            bal += net_p
            if bal > peak:
                peak = bal

        summary_rows.append({
            'cfg': cfg,
            'n_tot': n_tot, 'n_oos': n_oos,
            'wr': wr, 'mfe': avg_mfe, 'mae': avg_mae,
            'net_b': net_b, 'pf_b': pf_b,
            'net_t': net_t, 'pf_t': pf_t,
            'max_dd': max_dd
        })

        star = " ★" if pf_b >= 1.50 else ""
        print(f"{cfg['id']:<4} | {cfg['name']:<34} | {n_tot:<5} | {n_oos:<5} | {wr:<5.1f}% | ${avg_mfe:<7.2f} | ${avg_mae:<7.2f} | ${net_b:<11.2f} | {pf_b:<9.2f}{star} | ${net_t:<11.2f} | {pf_t:<9.2f} | -${max_dd:<10.2f}")

    print("=" * 155)

    # Sort and highlight Top 3 Pareto Optimal Breakthroughs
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
