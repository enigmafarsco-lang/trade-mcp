#!/usr/bin/env python3
"""
Phase 41: MA900 Macro Crest-to-Trough Inversion Engine (Low-RAM Streaming)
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


def simulate_month(ticks, configs, slope_lag=60, cooldown=3000, max_wait=800, max_ticks=8000):
    n = len(ticks)
    if n == 0:
        return {c['id']: [] for c in configs}

    bids = array('f')
    asks = array('f')
    slp900 = array('f')
    slp2000 = array('f')
    pulses = []  # (i, +1 buy / -1 sell)

    ma300_buf = RingBuffer(300)
    ma900_buf = RingBuffer(900)
    ma2000_buf = RingBuffer(2000)
    grad_buf = RingBuffer(1000)
    prev_gs = 0.0

    for i in range(n):
        mid, bid, ask = extract_tick_data(ticks[i])
        bids.append(bid)
        asks.append(ask)

        ma300_buf.append(mid)
        ma900_buf.append(mid)
        ma2000_buf.append(mid)

        if ma300_buf.size >= 20:
            grad = (ma300_buf.mean() - ma300_buf.get_lag(20)) / 20.0 * 10000.0
        else:
            grad = 0.0
        grad_buf.append(grad)
        gs_1000 = grad_buf.sum_val

        m900 = ma900_buf.mean()
        s900 = (m900 - ma900_buf.get_lag(slope_lag)) / float(slope_lag) * 10000.0 if ma900_buf.size >= slope_lag else 0.0
        m2000 = ma2000_buf.mean()
        s2000 = (m2000 - ma2000_buf.get_lag(100)) / 100.0 * 10000.0 if ma2000_buf.size >= 100 else 0.0

        slp900.append(s900)
        slp2000.append(s2000)

        if prev_gs <= 350.0 and gs_1000 > 350.0:
            pulses.append((i, 1))
        elif prev_gs >= -350.0 and gs_1000 < -350.0:
            pulses.append((i, -1))
        prev_gs = gs_1000

    results = {}
    for cfg in configs:
        cid = cfg['id']
        db = cfg['slope_deadband']
        mf = cfg['macro_filter']
        hard_sl = cfg['hard_sl']
        trades = []
        last_entry = -999999

        for pi, pdir in pulses:
            if pi - last_entry < cooldown:
                continue
            limit = min(n, pi + max_wait)
            for w in range(pi, limit):
                slp = slp900[w]
                if pdir == 1 and slp < -db:
                    if mf == 'MA2000_ALIGN' and slp2000[w] > 0:
                        break
                    ep = bids[w]
                    end_idx = min(n, w + max_ticks)
                    peak_pnl = 0.0
                    min_pnl = 0.0
                    dur = 0
                    res = None
                    reason = 'TIMEOUT'
                    for s in range(w + 1, end_idx):
                        dur += 1
                        pnl = ep - asks[s]
                        if pnl > peak_pnl:
                            peak_pnl = pnl
                        if pnl < min_pnl:
                            min_pnl = pnl
                        if pnl <= -hard_sl:
                            res = -hard_sl
                            reason = 'DISASTER_SL'
                            break
                        if slp900[s] > db:
                            res = pnl
                            reason = 'MA900_TROUGH_EXIT'
                            break
                    if res is None:
                        res = ep - asks[end_idx - 1]
                    trades.append({'pnl': res, 'mfe': peak_pnl, 'mae': min_pnl, 'dur': dur, 'reason': reason})
                    last_entry = w + dur
                    break
                elif pdir == -1 and slp > db:
                    if mf == 'MA2000_ALIGN' and slp2000[w] < 0:
                        break
                    ep = asks[w]
                    end_idx = min(n, w + max_ticks)
                    peak_pnl = 0.0
                    min_pnl = 0.0
                    dur = 0
                    res = None
                    reason = 'TIMEOUT'
                    for s in range(w + 1, end_idx):
                        dur += 1
                        pnl = bids[s] - ep
                        if pnl > peak_pnl:
                            peak_pnl = pnl
                        if pnl < min_pnl:
                            min_pnl = pnl
                        if pnl <= -hard_sl:
                            res = -hard_sl
                            reason = 'DISASTER_SL'
                            break
                        if slp900[s] < -db:
                            res = pnl
                            reason = 'MA900_PEAK_EXIT'
                            break
                    if res is None:
                        res = bids[end_idx - 1] - ep
                    trades.append({'pnl': res, 'mfe': peak_pnl, 'mae': min_pnl, 'dur': dur, 'reason': reason})
                    last_entry = w + dur
                    break
        results[cid] = trades
    return results


def run_phase41_master():
    start_time = time.time()
    print("=" * 155)
    print("Phase 41 Master Engine: MA900 Macro Crest-to-Trough Inversion (Low-RAM Streaming)")
    print("=" * 155)

    configs = [
        {'id': 'C01', 'name': 'MA900 Crest (Deadband 0.02, Unconstrained)', 'slope_deadband': 0.02, 'macro_filter': 'NONE', 'hard_sl': 999.0},
        {'id': 'C02', 'name': 'MA900 Crest (Deadband 0.04, Unconstrained)', 'slope_deadband': 0.04, 'macro_filter': 'NONE', 'hard_sl': 999.0},
        {'id': 'C03', 'name': 'MA900 Crest (Deadband 0.06, Unconstrained)', 'slope_deadband': 0.06, 'macro_filter': 'NONE', 'hard_sl': 999.0},
        {'id': 'C04', 'name': 'MA900 Crest (Deadband 0.08, Unconstrained)', 'slope_deadband': 0.08, 'macro_filter': 'NONE', 'hard_sl': 999.0},
        {'id': 'C05', 'name': 'MA900 Crest + MA2000 Macro (Deadband 0.03)', 'slope_deadband': 0.03, 'macro_filter': 'MA2000_ALIGN', 'hard_sl': 999.0},
        {'id': 'C06', 'name': 'MA900 Crest + MA2000 Macro (Deadband 0.05)', 'slope_deadband': 0.05, 'macro_filter': 'MA2000_ALIGN', 'hard_sl': 999.0},
        {'id': 'C07', 'name': 'MA900 Crest (Deadband 0.04) + SL $15.0',     'slope_deadband': 0.04, 'macro_filter': 'NONE', 'hard_sl': 15.0},
        {'id': 'C08', 'name': 'MA900 Crest (Deadband 0.06) + SL $15.0',     'slope_deadband': 0.06, 'macro_filter': 'NONE', 'hard_sl': 15.0},
        {'id': 'C09', 'name': 'MA900 Crest + MA2000 + SL $15.0',            'slope_deadband': 0.04, 'macro_filter': 'MA2000_ALIGN', 'hard_sl': 15.0},
    ]

    all_res = {c['id']: {'Sep': [], 'Oct': [], 'Nov': [], 'Dec': []} for c in configs}
    for m in ['Sep', 'Oct', 'Nov', 'Dec']:
        t0 = time.time()
        ticks = load_month_ticks(m)
        m_res = simulate_month(ticks, configs)
        for cid, trades in m_res.items():
            all_res[cid][m] = trades
        print(f"[+] Processed {m:<3} ({len(ticks):,} ticks in {time.time() - t0:.1f}s)")
        del ticks

    print("\n" + "=" * 160)
    print(f"{'شناسه':<4} | {'پیکربندی استراتژی MA900':<44} | {'کل N':<5} | {'OOS N':<5} | {'WR %':<6} | {'MFE ($)':<8} | {'MAE ($)':<8} | {'مدت (تیک)':<10} | {'سود ($5/L)':<12} | {'PF ($5/L)':<10} | {'سود ($0.50)':<12} | {'Max DD ($)':<11}")
    print("-" * 160)

    summary = []
    for cfg in configs:
        m_res = all_res[cfg['id']]
        all_trades = m_res['Sep'] + m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        oos_trades = m_res['Oct'] + m_res['Nov'] + m_res['Dec']
        n_tot = len(all_trades)
        n_oos = len(oos_trades)
        if n_tot == 0 or n_oos == 0:
            print(f"{cfg['id']:<4} | {cfg['name']:<44} | {0:<5} | {0:<5} | {'N/A':<6} | {'N/A':<8} | {'N/A':<8} | {'N/A':<10} | {'$0.00':<12} | {'N/A':<10} | {'$0.00':<12} | {'$0.00':<11}")
            continue

        wins = sum(1 for t in oos_trades if t['pnl'] > 0)
        wr = wins / n_oos * 100.0
        avg_mfe = sum(t['mfe'] for t in oos_trades) / n_oos
        avg_mae = sum(t['mae'] for t in oos_trades) / n_oos
        avg_dur = sum(t['dur'] for t in oos_trades) / n_oos

        pnl_b = [t['pnl'] - 0.05 for t in oos_trades]
        pnl_t = [t['pnl'] - 0.50 for t in oos_trades]
        net_b = sum(pnl_b)
        gp_b = sum(p for p in pnl_b if p > 0)
        gn_b = abs(sum(p for p in pnl_b if p < 0))
        pf_b = gp_b / gn_b if gn_b > 0 else 99.0

        net_t = sum(pnl_t)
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
            'wr': wr, 'mfe': avg_mfe, 'mae': avg_mae, 'dur': avg_dur,
            'net_b': net_b, 'pf_b': pf_b, 'net_t': net_t, 'max_dd': max_dd
        })
        star = " ★" if pf_b >= 1.50 else ""
        print(f"{cfg['id']:<4} | {cfg['name']:<44} | {n_tot:<5} | {n_oos:<5} | {wr:<5.1f}% | ${avg_mfe:<7.2f} | ${avg_mae:<7.2f} | {avg_dur:<10.0f} | ${net_b:<11.2f} | {pf_b:<9.2f}{star} | ${net_t:<11.2f} | -${max_dd:<10.2f}")

    print("=" * 160)
    valid_rows = [r for r in summary if r['n_oos'] >= 20]
    valid_rows.sort(key=lambda x: x['pf_b'], reverse=True)

    if valid_rows:
        print("\n" + "=" * 115)
        print("🏆 برترین پیکربندی‌های استراتژی چرخش قله/قعر MA900:")
        print("=" * 115)
        for idx, r in enumerate(valid_rows[:3], 1):
            c = r['cfg']
            print(f"رتبه {idx}: پیکربندی {c['id']} — {c['name']}")
            print(f"   • فاکتور سودآوری OOS ($5/Lot):   PF = {r['pf_b']:.2f} (سود خالص: ${r['net_b']:.2f})")
            print(f"   • فاکتور سودآوری OOS ($0.50):    PF = {r['net_t']:.2f}")
            print(f"   • تعداد معاملات OOS: {r['n_oos']} معامله | نرخ برد: {r['wr']:.1f}%")
            print(f"   • میانگین MFE: ${r['mfe']:.2f} | میانگین MAE: ${r['mae']:.2f} | میانگین طول معامله: {r['dur']:.0f} تیک")
            print(f"   • حداکثر دراوداون شناور: -${r['max_dd']:.2f}")
            print("-" * 115)

    print(f"\n[+] Phase 41 completed in {time.time() - start_time:.2f}s")


if __name__ == "__main__":
    run_phase41_master()
