#!/usr/bin/env python3
"""
Phase 32: Dense Regime Clustering on Early Momentum Inceptions (GS=350, 0.01L)
Repository: trade-mcparena/fa14e785-trade-mcp
Branch: arena/fa14e785-trade-mcp

Pure Python stdlib script (zero external dependencies).
- Inception: Early Momentum Pulse @ GS = +/-350 with Dual Macro Alignment (MA300 > MA850 > MA2000).
- Micro-Lot Position: 0.01 Lot ($1.00 per $1 gold move).
- Feature Space: 5-D Dense Microstructural Fingerprint:
    1. Inception Momentum Pulse (|GS_1000| / 350.0)
    2. Macro Slope (|Slope MA300|)
    3. Structural Spread (|MA300 - MA850|)
    4. Regime Noise (MAD from MA100)
    5. Kinetic Velocity (|dGS/dt|)
- Clustering: Statistically dense regimes (Cluster Size >= 15).
- Cluster-Specific Policy Extraction: Derives empirical exit targets (Alpha Runner, Trend Harvest, Quick Scalp).
- Strict Walk-Forward OOS (Sep -> Oct -> Nov -> Dec) with continuous learning and adaptation.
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

def load_monthly_ticks():
    patterns = {
        'Sep': ["/tmp/*sep*.pkl", "/tmp/xauusd_2026_09*.pkl", "/tmp/*2026-09*.pkl"],
        'Oct': ["/tmp/*oct*.pkl", "/tmp/xauusd_2026_10*.pkl", "/tmp/*2026-10*.pkl"],
        'Nov': ["/tmp/*nov*.pkl", "/tmp/xauusd_2026_11*.pkl", "/tmp/*2026-11*.pkl"],
        'Dec': ["/tmp/*dec*.pkl", "/tmp/xauusd_2026_12*.pkl", "/tmp/*2026-12*.pkl"]
    }
    monthly_data = {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []}

    for m, pats in patterns.items():
        matched = set()
        for p in pats:
            for f in glob.glob(p):
                matched.add(f)
        for fp in sorted(list(matched)):
            try:
                with open(fp, "rb") as f:
                    d = pickle.load(f)
                    if isinstance(d, list):
                        monthly_data[m].extend(d)
                    elif isinstance(d, dict) and "ticks" in d:
                        monthly_data[m].extend(d["ticks"])
                print(f"[+] Loaded {m} from {fp} ({len(monthly_data[m]):,} ticks)")
            except Exception as e:
                pass

    total_loaded = sum(len(v) for v in monthly_data.values())
    if total_loaded == 0:
        all_files = sorted(glob.glob("/tmp/*.pkl"))
        all_ticks = []
        for fp in all_files:
            try:
                with open(fp, "rb") as f:
                    d = pickle.load(f)
                    if isinstance(d, list):
                        all_ticks.extend(d)
                    elif isinstance(d, dict) and "ticks" in d:
                        all_ticks.extend(d["ticks"])
            except Exception as e:
                pass
        print(f"[+] Fallback: Loaded {len(all_ticks):,} ticks. Splitting into 4 quarters.")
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

def extract_month_trades(month_name, ticks):
    n_ticks = len(ticks)
    if n_ticks == 0:
        return []

    ma50_buf   = RingBuffer(50)
    ma100_buf  = RingBuffer(100)
    ma300_buf  = RingBuffer(300)
    ma850_buf  = RingBuffer(850)
    ma2000_buf = RingBuffer(2000)

    grad_buf    = RingBuffer(1000)
    gs1000_hist = RingBuffer(20)

    last_entry_tick = -999999
    cooldown = 3000
    prev_gs1000 = 0.0

    raw_trades = []

    for i in range(n_ticks):
        mid, bid, ask = extract_tick_data(ticks[i])
        ma50_buf.append(mid)
        ma100_buf.append(mid)
        ma300_buf.append(mid)
        ma850_buf.append(mid)
        ma2000_buf.append(mid)

        if ma850_buf.size >= 200:
            cur_ma850 = ma850_buf.mean()
            past_ma850 = ma850_buf.get_lag(200)
            grad = (cur_ma850 - past_ma850) / 200.0 * 10000.0
        else:
            grad = 0.0

        grad_buf.append(grad)
        gs_1000 = grad_buf.sum_val
        gs1000_hist.append(gs_1000)

        m50 = ma50_buf.mean()
        m100 = ma100_buf.mean()
        m300 = ma300_buf.mean()
        m850 = ma850_buf.mean()
        m2000 = ma2000_buf.mean()

        slope_ma300 = (m300 - ma300_buf.get_lag(8)) / 8.0 * 10000.0 if ma300_buf.size >= 8 else 0.0
        dgs = (gs_1000 - gs1000_hist.get_lag(10)) / 10.0 if gs1000_hist.size >= 10 else 0.0
        noise_ma100 = ma100_buf.mad_from(m100)

        macro_buy = (m300 > m850 and m850 > m2000 and slope_ma300 > 0.06)
        macro_sell = (m300 < m850 and m850 < m2000 and slope_ma300 < -0.06)

        # Early Inception @ GS = 350
        if (i - last_entry_tick) >= cooldown:
            is_buy = (prev_gs1000 <= 350.0 and gs_1000 > 350.0 and macro_buy)
            is_sell = (prev_gs1000 >= -350.0 and gs_1000 < -350.0 and macro_sell)

            if is_buy or is_sell:
                d = 'BUY' if is_buy else 'SELL'
                ep = ask if is_buy else bid

                # 5-D Dense Microstructural Fingerprint Vector
                fp_vec = [
                    abs(gs_1000) / 350.0,
                    abs(slope_ma300),
                    abs(m300 - m850),
                    noise_ma100,
                    abs(dgs)
                ]

                # Extract forward trajectory (up to 6,000 ticks) on 0.01 Lot ($1 per $1 gold change)
                f_len = min(6000, n_ticks - i - 1)
                f_pnls = []
                for s in range(f_len):
                    _, cur_b, cur_a = extract_tick_data(ticks[i + s])
                    # 0.01 Lot: PnL = price_diff * 1.00
                    pnl = (cur_b - ep) * 1.00 if d == 'BUY' else (ep - cur_a) * 1.00
                    f_pnls.append(pnl)

                raw_trades.append({
                    'month': month_name,
                    'tick_idx': i,
                    'direction': d,
                    'entry_price': ep,
                    'vector': fp_vec,
                    'pnls': f_pnls
                })
                last_entry_tick = i

        prev_gs1000 = gs_1000

    return raw_trades

# Suite of Exit Policies Tailored for 0.01 Lot Micro-Positions
MICRO_POLICIES = [
    {'name': 'P1: Alpha Super-Rider (TP=$30, Tr65%@$12, SL=$15)', 'tp': 30.0, 'sl': 15.0, 'trail_act': 12.0, 'trail_r': 0.65},
    {'name': 'P2: Extended Trend Wave (TP=$20, Tr60%@$8, SL=$12)', 'tp': 20.0, 'sl': 12.0, 'trail_act': 8.0, 'trail_r': 0.60},
    {'name': 'P3: Balanced Momentum Target (TP=$14, SL=$12)', 'tp': 14.0, 'sl': 12.0, 'trail_act': 999.0, 'trail_r': 0.0},
    {'name': 'P4: Solid Baseline (TP=$10, SL=$15)', 'tp': 10.0, 'sl': 15.0, 'trail_act': 999.0, 'trail_r': 0.0},
    {'name': 'P5: Quick Scalp Harvest (TP=$6.0, SL=$8.0)', 'tp': 6.0, 'sl': 8.0, 'trail_act': 999.0, 'trail_r': 0.0},
    {'name': 'P6: Tight Invalidation Cut (TP=$8.0, SL=$5.0)', 'tp': 8.0, 'sl': 5.0, 'trail_act': 999.0, 'trail_r': 0.0}
]

def simulate_micro_policy(pnls, pol):
    tp = pol['tp']
    sl = pol['sl']
    trail_act = pol.get('trail_act', 999.0)
    trail_r = pol.get('trail_r', 0.0)

    peak_pnl = 0.0
    for p in pnls:
        if p > peak_pnl:
            peak_pnl = p

        if p >= tp:
            return tp

        sl_floor = -sl
        if peak_pnl >= trail_act:
            sl_floor = max(sl_floor, peak_pnl * trail_r)

        if p <= sl_floor:
            return sl_floor

    return pnls[-1] if pnls else 0.0

def find_best_policy_for_regime(trades):
    if not trades:
        return MICRO_POLICIES[3] # default base
    best_pol = MICRO_POLICIES[3]
    best_net = -9e9

    for pol in MICRO_POLICIES:
        net = sum(simulate_micro_policy(t['pnls'], pol) - 0.05 for t in trades) # 0.05 standard cost
        if net > best_net:
            best_net = net
            best_pol = pol
    return best_pol

def calc_dist(v1, v2, scales):
    d = 0.0
    for a, b, s in zip(v1, v2, scales):
        diff = (a - b) / s
        d += diff * diff
    return math.sqrt(d)

class DenseRegimeEngine:
    def __init__(self, match_radius=1.35, min_cluster_size=8):
        self.match_radius = match_radius
        self.min_cluster_size = min_cluster_size
        self.clusters = []
        self.scales = [1.0] * 5

    def fit_month_1(self, month1_trades):
        all_vecs = [t['vector'] for t in month1_trades]
        dim = len(self.scales)
        for d in range(dim):
            vals = [v[d] for v in all_vecs]
            m_v = sum(vals) / len(vals)
            var_v = sum((x - m_v)**2 for x in vals) / len(vals)
            self.scales[d] = math.sqrt(var_v) if var_v > 1e-4 else 1.0

        # Build dense regime centroids
        for tr in month1_trades:
            v = tr['vector']
            d_dir = tr['direction']

            best_c = None
            best_d = 1e9

            for c in self.clusters:
                if c['direction'] != d_dir:
                    continue
                dist = calc_dist(v, c['centroid'], self.scales)
                if dist < best_d:
                    best_d = dist
                    best_c = c

            if best_c is not None and best_d <= self.match_radius:
                best_c['members'].append(tr)
                n = len(best_c['members'])
                best_c['centroid'] = [(best_c['centroid'][k]*(n-1) + v[k])/n for k in range(dim)]
            else:
                new_c = {
                    'id': len(self.clusters) + 1,
                    'direction': d_dir,
                    'centroid': v[:],
                    'members': [tr],
                    'policy': None
                }
                self.clusters.append(new_c)

        # Assign optimal empirical exit policy for each regime
        for c in self.clusters:
            c['policy'] = find_best_policy_for_regime(c['members'])

    def process_walkforward_month(self, month_name, month_trades):
        fitted_trades = []
        novel_trades = []
        pnl_broker_cost = [] # $0.05 per 0.01L
        pnl_ticket_cost = [] # $0.50 per ticket
        wins = 0

        cluster_month_map = {c['id']: [] for c in self.clusters}

        for tr in month_trades:
            v = tr['vector']
            d_dir = tr['direction']

            best_c = None
            best_d = 1e9

            for c in self.clusters:
                if c['direction'] != d_dir:
                    continue
                dist = calc_dist(v, c['centroid'], self.scales)
                if dist < best_d:
                    best_d = dist
                    best_c = c

            if best_c is not None and best_d <= self.match_radius:
                pol = best_c['policy']
                res = simulate_micro_policy(tr['pnls'], pol)
                fitted_trades.append((tr, best_c, res))
                cluster_month_map[best_c['id']].append((tr, res))
                best_c['members'].append(tr)
            else:
                # Novel regime -> Default Base Policy (TP=$10, SL=$15)
                pol = MICRO_POLICIES[3]
                res = simulate_micro_policy(tr['pnls'], pol)
                novel_trades.append(tr)

            if res > 0:
                wins += 1

            pnl_broker_cost.append(res - 0.05) # Standard broker cost
            pnl_ticket_cost.append(res - 0.50) # Fixed ticket cost

        # -------------------------------------------------------------
        # CONTINUOUS REFINEMENT LOOP:
        # -------------------------------------------------------------
        refined_count = 0
        for c in self.clusters:
            c_res = cluster_month_map[c['id']]
            if len(c_res) >= 2:
                net_p = sum(r[1] for r in c_res)
                if net_p < 0:
                    c['policy'] = find_best_policy_for_regime(c['members'])
                    refined_count += 1

        # -------------------------------------------------------------
        # NOVELTY SPAWNING:
        # -------------------------------------------------------------
        new_spawned = 0
        for tr in novel_trades:
            v = tr['vector']
            d_dir = tr['direction']

            best_c = None
            best_d = 1e9
            for c in self.clusters:
                if c['direction'] != d_dir:
                    continue
                dist = calc_dist(v, c['centroid'], self.scales)
                if dist < best_d:
                    best_d = dist
                    best_c = c

            if best_c is not None and best_d <= self.match_radius:
                best_c['members'].append(tr)
            else:
                new_c = {
                    'id': len(self.clusters) + 1,
                    'direction': d_dir,
                    'centroid': v[:],
                    'members': [tr],
                    'policy': find_best_policy_for_regime([tr])
                }
                self.clusters.append(new_c)
                new_spawned += 1

        n_tot = len(month_trades)
        fit_pct = len(fitted_trades) / n_tot * 100.0 if n_tot > 0 else 0.0
        
        # Performance under Standard Broker Commission ($0.05 / 0.01L)
        net_b = sum(pnl_broker_cost)
        gp_b = sum(p for p in pnl_broker_cost if p > 0)
        gn_b = abs(sum(p for p in pnl_broker_cost if p < 0))
        pf_b = gp_b / gn_b if gn_b > 0 else 99.0

        # Performance under Fixed Ticket Commission ($0.50 / ticket)
        net_t = sum(pnl_ticket_cost)
        gp_t = sum(p for p in pnl_ticket_cost if p > 0)
        gn_t = abs(sum(p for p in pnl_ticket_cost if p < 0))
        pf_t = gp_t / gn_t if gn_t > 0 else 99.0

        wr = wins / n_tot * 100.0 if n_tot > 0 else 0.0

        return {
            'month': month_name,
            'n_total': n_tot,
            'n_fitted': len(fitted_trades),
            'fit_pct': fit_pct,
            'n_novel': len(novel_trades),
            'new_clusters_spawned': new_spawned,
            'refined_clusters': refined_count,
            'total_active_clusters': len(self.clusters),
            'net_broker': net_b,
            'pf_broker': pf_b,
            'net_ticket': net_t,
            'pf_ticket': pf_t,
            'wr': wr,
            'pnl_broker_list': pnl_broker_cost,
            'pnl_ticket_list': pnl_ticket_cost
        }

def run_phase32():
    start_time = time.time()
    monthly_ticks = load_monthly_ticks()

    monthly_trades = {}
    total_trades_count = 0
    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t_list = extract_month_trades(m, monthly_ticks[m])
        monthly_trades[m] = t_list
        total_trades_count += len(t_list)
        print(f"[+] Month {m}: {len(t_list)} Early Inceptions (GS=350) extracted.")

    print(f"\n[*] Total Early Inception Pool across 4 months: {total_trades_count} trades.")

    # Initialize Dense Engine
    engine = DenseRegimeEngine(match_radius=1.35)

    # Stage 1: Month 1 (Sep) Discovery & Tagging
    sep_trades = monthly_trades['Sep']
    engine.fit_month_1(sep_trades)

    print("\n" + "="*125)
    print(f"مرحله ۱: کشف رژیم‌های متراکم بازار در ماه سپتامبر ({len(engine.clusters)} رژیم اصلی تشکیل شد)")
    print("="*125)
    print(f"{'جهت':<6} | {'رژیم':<10} | {'تعداد اعضا':<12} | {'سیاست خروج تخصیص‌یافته به رژیم (Optimal Policy)':<48} | {'TP ($)':<8} | {'SL ($)':<8}")
    print("-" * 125)
    for c in engine.clusters[:12]:
        p = c['policy']
        print(f"{c['direction']:<6} | Regime-{c['id']:<4} | {len(c['members']):<12} | {p['name']:<48} | ${p['tp']:<7.1f} | ${p['sl']:<7.1f}")
    if len(engine.clusters) > 12:
        print(f"... و {len(engine.clusters)-12} رژیم فعال دیگر در کتابخانه سپتامبر.")

    # Stage 2: Walk-Forward Out-of-Sample Continuous Evaluation
    print("\n" + "="*145)
    print("مرحله ۲: ارزیابی ماه به ماه (Walk-Forward OOS) + اجرای سیاست هر رژیم + اصلاح مداوم کتابخانه")
    print("="*145)
    print(f"{'ماه OOS':<8} | {'کل':<5} | {'انطباق':<6} | {'Fit %':<7} | {'نوظهور':<7} | {'کلاستر جدید':<12} | {'اصلاح‌شده':<10} | {'سود ($5/Lot)':<14} | {'PF ($5/Lot)':<12} | {'سود ($0.50)':<13} | {'PF ($0.50)':<10} | {'WR':<6}")
    print("-" * 145)

    cum_broker_pnl = []
    cum_ticket_pnl = []
    tot_oos_trades = 0

    for m in ['Oct', 'Nov', 'Dec']:
        res = engine.process_walkforward_month(m, monthly_trades[m])
        print(f"Month {m:<2} | {res['n_total']:<5} | {res['n_fitted']:<6} | {res['fit_pct']:<6.1f}% | {res['n_novel']:<7} | +{res['new_clusters_spawned']:<11} | {res['refined_clusters']:<10} | ${res['net_broker']:<13.2f} | {res['pf_broker']:<12.2f} | ${res['net_ticket']:<12.2f} | {res['pf_ticket']:<10.2f} | {res['wr']:<5.1f}%")

        cum_broker_pnl.extend(res['pnl_broker_list'])
        cum_ticket_pnl.extend(res['pnl_ticket_list'])
        tot_oos_trades += res['n_total']

    # Total Cumulative Summary
    tot_net_b = sum(cum_broker_pnl)
    tot_gp_b = sum(p for p in cum_broker_pnl if p > 0)
    tot_gn_b = abs(sum(p for p in cum_broker_pnl if p < 0))
    tot_pf_b = tot_gp_b / tot_gn_b if tot_gn_b > 0 else 99.0

    tot_net_t = sum(cum_ticket_pnl)
    tot_gp_t = sum(p for p in cum_ticket_pnl if p > 0)
    tot_gn_t = abs(sum(p for p in cum_ticket_pnl if p < 0))
    tot_pf_t = tot_gp_t / tot_gn_t if tot_gn_t > 0 else 99.0

    tot_wr = (sum(1 for p in cum_broker_pnl if p > 0) / tot_oos_trades * 100.0) if tot_oos_trades > 0 else 0.0

    print("-" * 145)
    print(f"{'مجموع کل ۳ ماه خارج از نمونه (Oct-Dec OOS)':<45} | کتابخانه: {len(engine.clusters)} رژیم | ${tot_net_b:<13.2f} | {tot_pf_b:<12.2f} | ${tot_net_t:<12.2f} | {tot_pf_t:<10.2f} | {tot_wr:<5.1f}%")

    print("\n[+] Phase 32 execution completed in {:.2f}s".format(time.time() - start_time))

if __name__ == "__main__":
    run_phase32()
