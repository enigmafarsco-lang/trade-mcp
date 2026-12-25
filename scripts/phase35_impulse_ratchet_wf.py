#!/usr/bin/env python3
"""
Phase 35: Impulse-Ratchet Kinetic Engine with 6-D Robust Regime Clustering (GS=350, 0.01L)
Repository: trade-mcparena/fa14e785-trade-mcp
Branch: arena/fa14e785-trade-mcp
Pure Python stdlib script (zero external dependencies).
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
        'Sep': ["sep_ticks", "2026-09", "2026_09", "sep"],
        'Oct': ["oct_ticks", "2026-10", "2026_10", "oct"],
        'Nov': ["nov_ticks", "2026-11", "2026_11", "nov"],
        'Dec': ["dec_ticks", "2026-12", "2026_12", "dec"]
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


def extract_robust_inceptions(month_name, ticks):
    n_ticks = len(ticks)
    if n_ticks == 0:
        return []

    ma50_buf   = RingBuffer(50)
    ma100_buf  = RingBuffer(100)
    ma300_buf  = RingBuffer(300)
    ma850_buf  = RingBuffer(850)
    ma2000_buf = RingBuffer(2000)
    grad_buf   = RingBuffer(1000)
    gs_hist    = RingBuffer(20)

    last_entry_tick = -999999
    cooldown = 2500
    prev_gs = 0.0
    raw_trades = []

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

        grad_buf.append(grad)
        gs_1000 = grad_buf.sum_val
        gs_hist.append(gs_1000)

        m50 = ma50_buf.mean()
        m100 = ma100_buf.mean()
        m300 = ma300_buf.mean()
        m850 = ma850_buf.mean()
        m2000 = ma2000_buf.mean()

        slope_m300 = (m300 - ma300_buf.get_lag(10)) / 10.0 * 10000.0 if ma300_buf.size >= 10 else 0.0
        dgs = (gs_1000 - gs_hist.get_lag(10)) / 10.0 if gs_hist.size >= 10 else 0.0
        noise_m100 = ma100_buf.mad_from(m100)

        macro_buy = (m300 > m850 and m850 > m2000 and slope_m300 > 0.04)
        macro_sell = (m300 < m850 and m850 < m2000 and slope_m300 < -0.04)

        if (i - last_entry_tick) >= cooldown:
            is_buy = (prev_gs <= 350.0 and gs_1000 > 350.0 and macro_buy)
            is_sell = (prev_gs >= -350.0 and gs_1000 < -350.0 and macro_sell)

            if is_buy or is_sell:
                d = 'BUY' if is_buy else 'SELL'
                ep = ask if is_buy else bid

                fp_vec = [
                    abs(gs_1000) / 350.0,
                    abs(slope_m300),
                    abs(m300 - m850),
                    abs(m850 - m2000),
                    (noise_m100 / mid) * 10000.0,
                    abs(dgs)
                ]

                f_len = min(6000, n_ticks - i - 1)
                f_pnls = []
                for s in range(f_len):
                    _, cur_b, cur_a = extract_tick_data(ticks[i + s])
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

        prev_gs = gs_1000

    return raw_trades


RATCHET_POLICIES = [
    {
        'name': 'Pol-1: Alpha Momentum Rider (TP=$34, R1@$6.5->$4, R2@$10.5->+$1.5, Tr65%@$16, SL=$22)',
        'tp': 34.0, 'sl': 22.0,
        'r1_trig': 6.5,  'r1_floor': -4.0,
        'r2_trig': 10.5, 'r2_floor': 1.5,
        'trail_trig': 16.0, 'trail_r': 0.65
    },
    {
        'name': 'Pol-2: Wave Expansion Lock (TP=$24, R1@$5.5->$4, R2@$9.0->+$1.0, Tr55%@$12, SL=$18)',
        'tp': 24.0, 'sl': 18.0,
        'r1_trig': 5.5,  'r1_floor': -4.0,
        'r2_trig': 9.0,  'r2_floor': 1.0,
        'trail_trig': 12.0, 'trail_r': 0.55
    },
    {
        'name': 'Pol-3: Balanced Trend Harvest (TP=$16, R1@$5.0->$3.5, R2@$8.0->+$1.0, SL=$16)',
        'tp': 16.0, 'sl': 16.0,
        'r1_trig': 5.0,  'r1_floor': -3.5,
        'r2_trig': 8.0,  'r2_floor': 1.0,
        'trail_trig': 999.0, 'trail_r': 0.0
    },
    {
        'name': 'Pol-4: Steady Target Shield (TP=$12, R1@$4.5->$3.0, R2@$7.0->+$1.0, SL=$15)',
        'tp': 12.0, 'sl': 15.0,
        'r1_trig': 4.5,  'r1_floor': -3.0,
        'r2_trig': 7.0,  'r2_floor': 1.0,
        'trail_trig': 999.0, 'trail_r': 0.0
    },
    {
        'name': 'Pol-5: Noise Protected Scalp (TP=$8.5, R1@$4.0->$2.5, SL=$14)',
        'tp': 8.5,  'sl': 14.0,
        'r1_trig': 4.0,  'r1_floor': -2.5,
        'r2_trig': 999.0,'r2_floor': 0.0,
        'trail_trig': 999.0, 'trail_r': 0.0
    }
]


def simulate_ratchet_execution(pnls, pol):
    tp = pol['tp']
    base_sl = pol['sl']
    r1_trig = pol.get('r1_trig', 999.0)
    r1_floor = pol.get('r1_floor', -base_sl)
    r2_trig = pol.get('r2_trig', 999.0)
    r2_floor = pol.get('r2_floor', -base_sl)
    trail_trig = pol.get('trail_trig', 999.0)
    trail_r = pol.get('trail_r', 0.0)

    peak_pnl = 0.0
    min_pnl = 0.0

    for p in pnls:
        if p > peak_pnl:
            peak_pnl = p
        if p < min_pnl:
            min_pnl = p

        if p >= tp:
            return tp, min_pnl, 'TP'

        current_sl_floor = -base_sl

        if peak_pnl >= r1_trig:
            current_sl_floor = max(current_sl_floor, r1_floor)

        if peak_pnl >= r2_trig:
            current_sl_floor = max(current_sl_floor, r2_floor)

        if peak_pnl >= trail_trig:
            current_sl_floor = max(current_sl_floor, peak_pnl * trail_r)

        if p <= current_sl_floor:
            reason = 'SL_FULL' if current_sl_floor == -base_sl else ('RATCHET_BE' if current_sl_floor >= 0 else 'RATCHET_CUT')
            return current_sl_floor, min_pnl, reason

    final_p = pnls[-1] if pnls else 0.0
    return final_p, min_pnl, 'TIMEOUT'


def evaluate_cluster_best_ratchet(trades):
    if not trades:
        return RATCHET_POLICIES[2]
    best_p = RATCHET_POLICIES[2]
    best_pnl = -1e9
    for pol in RATCHET_POLICIES:
        net = sum(simulate_ratchet_execution(t['pnls'], pol)[0] - 0.05 for t in trades)
        if net > best_pnl:
            best_pnl = net
            best_p = pol
    return best_p


def calc_norm_dist(v1, v2, scales):
    d = 0.0
    for a, b, s in zip(v1, v2, scales):
        diff = (a - b) / s
        d += diff * diff
    return math.sqrt(d)


class RobustRatchetRegimeEngine:
    def __init__(self):
        self.clusters = []
        self.scales = [1.0] * 6

    def fit_month_1(self, month1_trades):
        all_vecs = [t['vector'] for t in month1_trades]
        dim = len(self.scales)
        for d in range(dim):
            vals = [v[d] for v in all_vecs]
            m_v = sum(vals) / len(vals)
            var_v = sum((x - m_v)**2 for x in vals) / len(vals)
            self.scales[d] = math.sqrt(var_v) if var_v > 1e-4 else 1.0

        for tr in month1_trades:
            v = tr['vector']
            d_dir = tr['direction']
            best_c = None
            best_d = 1e9

            for c in self.clusters:
                if c['direction'] != d_dir:
                    continue
                dist = calc_norm_dist(v, c['centroid'], self.scales)
                if dist < best_d:
                    best_d = dist
                    best_c = c

            if best_c is not None and best_d <= 1.40:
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

        for c in self.clusters:
            c['policy'] = evaluate_cluster_best_ratchet(c['members'])

    def assign_policy(self, trade):
        v = trade['vector']
        d_dir = trade['direction']
        matching = [c for c in self.clusters if c['direction'] == d_dir]
        if not matching:
            return RATCHET_POLICIES[2], None

        best_c = None
        best_d = 1e9
        for c in matching:
            dist = calc_norm_dist(v, c['centroid'], self.scales)
            if dist < best_d:
                best_d = dist
                best_c = c

        return best_c['policy'], best_c

    def process_walkforward_month(self, month_name, month_trades):
        trade_results = []
        cluster_pnl_map = {c['id']: [] for c in self.clusters}
        exit_counts = {'TP': 0, 'RATCHET_BE': 0, 'RATCHET_CUT': 0, 'SL_FULL': 0, 'TIMEOUT': 0}

        for tr in month_trades:
            pol, assigned_c = self.assign_policy(tr)
            res, mae, reason = simulate_ratchet_execution(tr['pnls'], pol)
            exit_counts[reason] = exit_counts.get(reason, 0) + 1

            if assigned_c is not None:
                assigned_c['members'].append(tr)
                cluster_pnl_map[assigned_c['id']].append(res)
                cid = assigned_c['id']
            else:
                cid = 0

            trade_results.append({
                'trade': tr,
                'pnl': res,
                'mae': mae,
                'cluster_id': cid,
                'policy': pol['name'],
                'exit_reason': reason
            })

        refined_count = 0
        for c in self.clusters:
            pnl_list = cluster_pnl_map.get(c['id'], [])
            if len(pnl_list) >= 3 and sum(pnl_list) < 0:
                c['policy'] = evaluate_cluster_best_ratchet(c['members'])
                refined_count += 1

        return {
            'month': month_name,
            'n_total': len(month_trades),
            'refined_clusters': refined_count,
            'exit_counts': exit_counts,
            'results': trade_results
        }


def run_phase35_benchmark():
    start_time = time.time()
    print("=" * 145)
    print("Phase 35 Master Engine: 6-D Robust Regimes & Impulse-Ratchet Kinetic Exits (GS=350, 0.01L)")
    print("=" * 145)

    monthly_ticks = load_clean_monthly_ticks()
    monthly_trades = {}
    total_trades = 0

    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t_list = extract_robust_inceptions(m, monthly_ticks[m])
        monthly_trades[m] = t_list
        total_trades += len(t_list)
        print(f"[+] Month {m}: {len(t_list):<4} Inception Trades extracted.")

    print(f"\n[*] Total Clean Sample Pool across 4 months: {total_trades} trades.")

    engine = RobustRatchetRegimeEngine()

    sep_trades = monthly_trades['Sep']
    engine.fit_month_1(sep_trades)

    print("\n" + "=" * 145)
    print(f"مرحله ۱: کشف رژیم‌های متراکم ۶ بعدی در ماه سپتامبر ({len(engine.clusters)} رژیم اصلی و پایدار)")
    print("=" * 145)
    print(f"{'جهت':<6} | {'شناسه رژیم':<12} | {'تعداد اعضا':<12} | {'سیاست چرخ‌دنده‌ای تخصیص‌یافته (Impulse-Ratchet Policy)':<62} | {'TP ($)':<8} | {'SL ($)':<8}")
    print("-" * 145)
    for c in engine.clusters[:12]:
        p = c['policy']
        print(f"{c['direction']:<6} | Regime-{c['id']:<6} | {len(c['members']):<12} | {p['name']:<62} | ${p['tp']:<7.1f} | ${p['sl']:<7.1f}")
    if len(engine.clusters) > 12:
        print(f"... و {len(engine.clusters)-12} رژیم فعال دیگر در کتابخانه سپتامبر.")

    print("\n" + "=" * 145)
    print("مرحله ۲: ارزیابی ماه به ماه خارج از نمونه (Walk-Forward OOS) با انطباق Soft-KNN و قفل پلکانی ریسک")
    print("=" * 145)
    print(f"{'ماه OOS':<8} | {'تعداد':<6} | {'اصلاح‌شده':<10} | {'سود ($5/Lot)':<14} | {'PF ($5/Lot)':<12} | {'سود ($0.50)':<13} | {'PF ($0.50)':<10} | {'WR':<7} | {'تفکیک خروج (TP / BE / Cut / SL)':<32}")
    print("-" * 145)

    all_oos_months = []
    for m in ['Oct', 'Nov', 'Dec']:
        wf_res = engine.process_walkforward_month(m, monthly_trades[m])
        all_oos_months.append(wf_res)

        pnl_b = [r['pnl'] - 0.05 for r in wf_res['results']]
        pnl_t = [r['pnl'] - 0.50 for r in wf_res['results']]

        net_b = sum(pnl_b)
        gp_b = sum(p for p in pnl_b if p > 0)
        gn_b = abs(sum(p for p in pnl_b if p < 0))
        pf_b = gp_b / gn_b if gn_b > 0 else 99.0

        net_t = sum(pnl_t)
        gp_t = sum(p for p in pnl_t if p > 0)
        gn_t = abs(sum(p for p in pnl_t if p < 0))
        pf_t = gp_t / gn_t if gn_t > 0 else 99.0

        wins = sum(1 for r in wf_res['results'] if r['pnl'] > 0)
        wr = (wins / wf_res['n_total'] * 100.0) if wf_res['n_total'] > 0 else 0.0

        ec = wf_res['exit_counts']
        ec_str = f"TP:{ec.get('TP',0)} | BE:{ec.get('RATCHET_BE',0)} | Cut:{ec.get('RATCHET_CUT',0)} | SL:{ec.get('SL_FULL',0)}"

        print(f"Month {m:<2} | {wf_res['n_total']:<6} | {wf_res['refined_clusters']:<10} | ${net_b:<13.2f} | {pf_b:<12.2f} | ${net_t:<12.2f} | {pf_t:<10.2f} | {wr:<6.1f}% | {ec_str:<32}")

    print("\n" + "=" * 145)
    print("مرحله ۳: شبیه‌سازی حساب ۲,۰۰۰ دلاری، بالانس نهایی و کنترل افت شناور (Max Floating DD) در ۳ مدل کارمزد")
    print("=" * 145)
    print(f"{'مدل کارمزد و کمیسیون':<42} | {'سرمایه اولیه':<14} | {'سود خالص OOS':<16} | {'بالانس نهایی':<14} | {'Max Float DD ($)':<18} | {'PF OOS':<8}")
    print("-" * 145)

    comm_models = [
        ('1. Standard Broker ($0.05/0.01L = $5/Lot)', 0.05),
        ('2. Fixed Low Ticket ($0.50 / Position)',   0.50),
        ('3. Fixed Heavy Ticket ($5.00 / Position)',  5.00)
    ]

    for model_name, comm in comm_models:
        balance = 2000.0
        peak_equity = 2000.0
        max_dd = 0.0
        all_net_pnls = []

        for wf_res in all_oos_months:
            for r in wf_res['results']:
                net_p = r['pnl'] - comm
                all_net_pnls.append(net_p)

                floating_low = balance + r['mae'] - comm
                dd = peak_equity - floating_low
                if dd > max_dd:
                    max_dd = dd

                balance += net_p
                if balance > peak_equity:
                    peak_equity = balance

        net_profit = balance - 2000.0
        gp = sum(p for p in all_net_pnls if p > 0)
        gn = abs(sum(p for p in all_net_pnls if p < 0))
        pf = gp / gn if gn > 0 else 99.0

        print(f"{model_name:<42} | ${2000.0:<13.2f} | ${net_profit:<15.2f} | ${balance:<13.2f} | -${max_dd:<16.2f} | {pf:<8.2f}")

    print("=" * 145)
    print(f"[+] Phase 35 Master Benchmark completed in {time.time() - start_time:.2f}s")


if __name__ == "__main__":
    run_phase35_benchmark()
