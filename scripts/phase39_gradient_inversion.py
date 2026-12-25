#!/usr/bin/env python3
"""
Phase 39: Momentum Trap Fade & Gradient-Inversion Master Lab (Low-RAM Streaming)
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


def simulate_month(ticks, experiments, cooldown=2500, max_wait_ticks=300, max_ticks=6000):
    n = len(ticks)
    if n == 0:
        return {e['id']: [] for e in experiments}

    bids = array('f')
    asks = array('f')
    g_arr = {k: array('f') for k in ('g_m50', 'g_m100', 'g_m300', 'g_m500', 'g_m900')}
    pulses = []  # (i, pulse_dir: +1 buy / -1 sell)

    ma50_buf = RingBuffer(50)
    ma100_buf = RingBuffer(100)
    ma300_buf = RingBuffer(300)
    ma500_buf = RingBuffer(500)
    ma850_buf = RingBuffer(850)
    ma900_buf = RingBuffer(900)
    ma2000_buf = RingBuffer(2000)
    grad_1000_buf = RingBuffer(1000)
    prev_gs = 0.0

    for i in range(n):
        mid, bid, ask = extract_tick_data(ticks[i])
        bids.append(bid)
        asks.append(ask)

        ma50_buf.append(mid)
        ma100_buf.append(mid)
        ma300_buf.append(mid)
        ma500_buf.append(mid)
        ma850_buf.append(mid)
        ma900_buf.append(mid)
        ma2000_buf.append(mid)

        m50 = ma50_buf.mean()
        m100 = ma100_buf.mean()
        m300 = ma300_buf.mean()
        m500 = ma500_buf.mean()
        m850 = ma850_buf.mean()
        m900 = ma900_buf.mean()
        m2000 = ma2000_buf.mean()

        g_m50 = (m50 - ma50_buf.get_lag(10)) / 10.0 * 10000.0 if ma50_buf.size >= 10 else 0.0
        g_m100 = (m100 - ma100_buf.get_lag(15)) / 15.0 * 10000.0 if ma100_buf.size >= 15 else 0.0
        g_m300 = (m300 - ma300_buf.get_lag(20)) / 20.0 * 10000.0 if ma300_buf.size >= 20 else 0.0
        g_m500 = (m500 - ma500_buf.get_lag(30)) / 30.0 * 10000.0 if ma500_buf.size >= 30 else 0.0
        g_m900 = (m900 - ma900_buf.get_lag(40)) / 40.0 * 10000.0 if ma900_buf.size >= 40 else 0.0

        g_arr['g_m50'].append(g_m50)
        g_arr['g_m100'].append(g_m100)
        g_arr['g_m300'].append(g_m300)
        g_arr['g_m500'].append(g_m500)
        g_arr['g_m900'].append(g_m900)

        grad_1000_buf.append(g_m300)
        gs_1000 = grad_1000_buf.sum_val

        if prev_gs <= 350.0 and gs_1000 > 350.0 and m300 > m850 and m850 > m2000 and g_m300 > 0.02:
            pulses.append((i, 1))
        elif prev_gs >= -350.0 and gs_1000 < -350.0 and m300 < m850 and m850 < m2000 and g_m300 < -0.02:
            pulses.append((i, -1))
        prev_gs = gs_1000

    def sim_trade(entry_idx, direction, ep, ga, hard_sl):
        end_idx = min(n, entry_idx + max_ticks)
        peak_pnl = 0.0
        min_pnl = 0.0
        for s in range(entry_idx + 1, end_idx):
            pnl = (bids[s] - ep) if direction == 1 else (ep - asks[s])
            if pnl > peak_pnl:
                peak_pnl = pnl
            if pnl < min_pnl:
                min_pnl = pnl
            if pnl <= -hard_sl:
                return -hard_sl, peak_pnl, min_pnl, 'HARD_SL'
            cg = ga[s]
            if (direction == 1 and cg < -0.01) or (direction == -1 and cg > 0.01):
                return pnl, peak_pnl, min_pnl, 'GRAD_FLIP'
        fp = (bids[end_idx - 1] - ep) if direction == 1 else (ep - asks[end_idx - 1])
        return fp, peak_pnl, min_pnl, 'TIMEOUT'

    results = {}
    for exp in experiments:
        eid = exp['id']
        ga = g_arr[exp['ma']]
        mode = exp['mode']
        hard_sl = exp['sl']
        trades = []
        last_entry = -999999
        for pi, pdir in pulses:
            if pi - last_entry < cooldown:
                continue
            if mode == 'DIRECT_TREND':
                tdir = pdir
                ep = asks[pi] if tdir == 1 else bids[pi]
                res, mfe, mae, reason = sim_trade(pi, tdir, ep, ga, hard_sl)
                trades.append({'pnl': res, 'mfe': mfe, 'mae': mae, 'reason': reason})
                last_entry = pi
            elif mode == 'DIRECT_INVERTED_IMMEDIATE':
                tdir = -pdir
                ep = asks[pi] if tdir == 1 else bids[pi]
                res, mfe, mae, reason = sim_trade(pi, tdir, ep, ga, hard_sl)
                trades.append({'pnl': res, 'mfe': mfe, 'mae': mae, 'reason': reason})
                last_entry = pi
            elif mode == 'INVERTED_ON_GRADIENT_TURN':
                lim = min(n, pi + max_wait_ticks)
                for w in range(pi, lim):
                    wg = ga[w]
                    if pdir == 1 and wg < -0.02:
                        res, mfe, mae, reason = sim_trade(w, -1, bids[w], ga, hard_sl)
                        trades.append({'pnl': res, 'mfe': mfe, 'mae': mae, 'reason': reason})
                        last_entry = w
                        break
                    elif pdir == -1 and wg > 0.02:
                        res, mfe, mae, reason = sim_trade(w, 1, asks[w], ga, hard_sl)
                        trades.append({'pnl': res, 'mfe': mfe, 'mae': mae, 'reason': reason})
                        last_entry = w
                        break
        results[eid] = trades
    return results


def run_phase39_master():
    start_time = time.time()
    print("=" * 155)
    print("Phase 39: Momentum Trap Fade & Gradient-Inversion Exhaustion Matrix (Low-RAM Streaming)")
    print("=" * 155)

    experiments = [
        {'id': 'T01', 'name': 'Direct Trend Follow (Exit on MA50 Flip)',   'ma': 'g_m50',  'mode': 'DIRECT_TREND', 'sl': 999.0},
        {'id': 'T02', 'name': 'Direct Trend Follow (Exit on MA300 Flip)',  'ma': 'g_m300', 'mode': 'DIRECT_TREND', 'sl': 999.0},
        {'id': 'I01', 'name': 'Immediate Fade (Exit on MA50 Flip)',       'ma': 'g_m50',  'mode': 'DIRECT_INVERTED_IMMEDIATE', 'sl': 999.0},
        {'id': 'I02', 'name': 'Immediate Fade (Exit on MA100 Flip)',      'ma': 'g_m100', 'mode': 'DIRECT_INVERTED_IMMEDIATE', 'sl': 999.0},
        {'id': 'I03', 'name': 'Immediate Fade (Exit on MA300 Flip)',      'ma': 'g_m300', 'mode': 'DIRECT_INVERTED_IMMEDIATE', 'sl': 999.0},
        {'id': 'E01', 'name': 'Fade on MA50 Gradient Inversion',          'ma': 'g_m50',  'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 999.0},
        {'id': 'E02', 'name': 'Fade on MA100 Gradient Inversion',         'ma': 'g_m100', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 999.0},
        {'id': 'E03', 'name': 'Fade on MA300 Gradient Inversion',         'ma': 'g_m300', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 999.0},
        {'id': 'E04', 'name': 'Fade on MA500 Gradient Inversion',         'ma': 'g_m500', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 999.0},
        {'id': 'E05', 'name': 'Fade on MA900 Gradient Inversion',         'ma': 'g_m900', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 999.0},
        {'id': 'E06', 'name': 'Fade MA50 Inversion + SL $12.0',           'ma': 'g_m50',  'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 12.0},
        {'id': 'E07', 'name': 'Fade MA100 Inversion + SL $12.0',          'ma': 'g_m100', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 12.0},
        {'id': 'E08', 'name': 'Fade MA300 Inversion + SL $12.0',          'ma': 'g_m300', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 12.0},
        {'id': 'E09', 'name': 'Fade MA500 Inversion + SL $12.0',          'ma': 'g_m500', 'mode': 'INVERTED_ON_GRADIENT_TURN', 'sl': 12.0},
    ]

    all_res = {e['id']: {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []} for e in experiments}
    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t0 = time.time()
        ticks = load_month_ticks(m)
        m_res = simulate_month(ticks, experiments)
        for eid, trades in m_res.items():
            all_res[eid][m] = trades
        print(f"[+] Processed {m:<3} ({len(ticks):,} ticks in {time.time() - t0:.1f}s)")
        del ticks

    print("\n" + "=" * 160)
    print(f"{'شناسه':<4} | {'پیکربندی مدل وارونگی و خروج گرادیانی':<42} | {'کل N':<5} | {'OOS N':<5} | {'WR %':<6} | {'MFE ($)':<8} | {'MAE ($)':<8} | {'سود ($5/L)':<12} | {'PF ($5/L)':<10} | {'سود ($0.50)':<12} | {'PF ($0.50)':<10} | {'Max DD ($)':<11}")
    print("-" * 160)

    summary = []
    for exp in experiments:
        m_res = all_res[exp['id']]
        all_trades = m_res['Sep'] + m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        oos_trades = m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        n_tot = len(all_trades)
        n_oos = len(oos_trades)
        if n_tot == 0 or n_oos == 0:
            print(f"{exp['id']:<4} | {exp['name']:<42} | {0:<5} | {0:<5} | {'N/A':<6} | {'N/A':<8} | {'N/A':<8} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<11}")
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
            'exp': exp, 'n_tot': n_tot, 'n_oos': n_oos,
            'wr': wr, 'mfe': avg_mfe, 'mae': avg_mae,
            'net_b': net_b, 'pf_b': pf_b,
            'net_t': net_t, 'pf_t': pf_t, 'max_dd': max_dd
        })
        star = " ★" if pf_b >= 1.50 else ""
        print(f"{exp['id']:<4} | {exp['name']:<42} | {n_tot:<5} | {n_oos:<5} | {wr:<5.1f}% | ${avg_mfe:<7.2f} | ${avg_mae:<7.2f} | ${net_b:<11.2f} | {pf_b:<9.2f}{star} | ${net_t:<11.2f} | {pf_t:<9.2f} | -${max_dd:<10.2f}")

    print("=" * 160)
    valid_exps = [r for r in summary if r['n_oos'] >= 30]
    valid_exps.sort(key=lambda x: x['pf_b'], reverse=True)

    if valid_exps:
        print("\n" + "=" * 115)
        print("🏆 رتبه‌بندی برترین مدل‌های وارونگی تلهٔ نقدینگی بر اساس دیتای واقعی بازار طلا:")
        print("=" * 115)
        for idx, r in enumerate(valid_exps[:3], 1):
            c = r['exp']
            print(f"رتبه {idx}: مدل {c['id']} — {c['name']}")
            print(f"   • فاکتور سودآوری OOS ($5/Lot):   PF = {r['pf_b']:.2f} (سود خالص: ${r['net_b']:.2f})")
            print(f"   • فاکتور سودآوری OOS ($0.50):    PF = {r['pf_t']:.2f} (سود خالص: ${r['net_t']:.2f})")
            print(f"   • تعداد معاملات OOS: {r['n_oos']} معامله | نرخ برد: {r['wr']:.1f}%")
            print(f"   • میانگین MFE: ${r['mfe']:.2f} | میانگین MAE: ${r['mae']:.2f} | حداکثر دراوداون: -${r['max_dd']:.2f}")
            print("-" * 115)

    print(f"\n[+] Phase 39 completed in {time.time() - start_time:.2f}s")


if __name__ == "__main__":
    run_phase39_master()
