#!/usr/bin/env python3
"""
Phase 15: Basket VWAP (Volume-Weighted Average Price) Exit Engine
==================================================================
Reconstructs and simulates MT5-standard VWAP-relative take-profit and stop-loss
mechanisms across Amir's confirmed trades (Sep-Dec 2026).

Key Mechanisms Evaluated:
  - Model A: Fixed VWAP Take-Profit Delta (Delta_P = +$0.80, +$1.20, +$1.80, +$2.50, +$3.50)
  - Model B: VWAP TP Delta (+$1.50) + VWAP Distance SL (-$4.00, -$6.00, -$8.00, -$12.00, -$16.00)
  - Model C: Time-Decaying VWAP Delta (Soft Breakeven: decays over time)
  - Model D: Golden Entry Filter (GS >= 1075 + MA300 slope) + VWAP Dynamic Exit

Strictly causal, pure stdlib, real bid/ask fills, DST aligned (Sep/Oct=-3h, Nov/Dec=-2h).
"""

import collections
import csv
import os
import pickle
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_PATH = os.path.join(ROOT, "ReportHistory-amir.csv")

MONTH_FILES = [
    ("2026.09", "/tmp/sep_ticks.pkl", -3 * 3600),
    ("2026.10", "/tmp/2026-10-ticks.pkl", -3 * 3600),
    ("2026.11", "/tmp/2026-11-ticks.pkl", -2 * 3600),
    ("2026.12", "/tmp/2026-12-ticks.pkl", -2 * 3600),
]

MULT = 100.0  # XAUUSD: 1.00 lot * $1.00 move = $100.00


def parse_mt5_float(s):
    if not s:
        return 0.0
    return float(s.replace(" ", "").replace("\xa0", "").strip())


def parse_mt5_ts(s):
    s = s.strip()
    dt = datetime.strptime(s, "%Y.%m.%d %H:%M:%S")
    return dt.replace(tzinfo=timezone.utc).timestamp()


def load_amir_trades_by_month(csv_path):
    by_month = collections.defaultdict(list)
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f)
        for row in reader:
            if len(row) < 13:
                continue
            sym = row[2].strip().upper()
            if "XAU" not in sym and "GOLD" not in sym:
                continue
            side_s = row[3].strip().lower()
            if side_s not in ("buy", "sell"):
                continue
            try:
                t_open_raw = parse_mt5_ts(row[0])
                t_close_raw = parse_mt5_ts(row[8])
                vol = parse_mt5_float(row[4])
                px_open = parse_mt5_float(row[5])
                px_close = parse_mt5_float(row[9])
                profit = parse_mt5_float(row[12])
            except Exception:
                continue
            dt_open = datetime.fromtimestamp(t_open_raw, tz=timezone.utc)
            if dt_open.year != 2026 or dt_open.month not in (9, 10, 11, 12):
                continue
            mkey = f"{dt_open.year}.{dt_open.month:02d}"
            shift = -3 * 3600 if dt_open.month in (9, 10) else -2 * 3600
            by_month[mkey].append({
                "open_ts": t_open_raw + shift,
                "close_ts": t_close_raw + shift,
                "side": 1 if side_s == "buy" else -1,
                "vol": vol,
                "open_px": px_open,
                "close_px": px_close,
                "actual_profit": profit,
                "month": mkey,
            })
    for mkey in by_month:
        by_month[mkey].sort(key=lambda x: x["open_ts"])
    return by_month


class FastRunningMA:
    __slots__ = ("w", "s", "dq")

    def __init__(self, w):
        self.w = w
        self.s = 0.0
        self.dq = collections.deque(maxlen=w)

    def push(self, x):
        if len(self.dq) == self.w:
            self.s -= self.dq[0]
        self.dq.append(x)
        self.s += x
        return self.s / len(self.dq)


class GSStateTracker:
    def __init__(self, ma1_win=850, lb1=200, avg_n=16, sum_len=1000, ma2_win=300, lb2=8):
        self.ma1 = FastRunningMA(ma1_win)
        self.ma2 = FastRunningMA(ma2_win)
        self.lb1 = lb1
        self.lb2 = lb2
        self.hist_ma1 = collections.deque(maxlen=lb1 + 1)
        self.hist_ma2 = collections.deque(maxlen=lb2 + 1)
        self.grad_ring = collections.deque(maxlen=avg_n)
        self.gs_sum_ring = collections.deque(maxlen=sum_len)
        self.sum_len = sum_len
        self.avg_n = avg_n
        self.gs_sum = 0.0

    def push(self, px):
        m1 = self.ma1.push(px)
        m2 = self.ma2.push(px)
        self.hist_ma1.append(m1)
        self.hist_ma2.append(m2)
        g_raw = (m1 - self.hist_ma1[0]) * 100.0 if len(self.hist_ma1) > self.lb1 else 0.0
        self.grad_ring.append(g_raw)
        g_avg = sum(self.grad_ring) / len(self.grad_ring)
        if len(self.gs_sum_ring) == self.sum_len:
            self.gs_sum -= self.gs_sum_ring[0]
        self.gs_sum_ring.append(g_avg)
        self.gs_sum += g_avg
        ma2_slope = (m2 - self.hist_ma2[0]) * 100.0 if len(self.hist_ma2) > self.lb2 else 0.0
        return self.gs_sum, ma2_slope


class BasketSim:
    __slots__ = (
        "label", "mode", "tp_delta", "sl_delta", "decay_cfg", "cost",
        "filter_entry", "active", "closed_pnls", "closed_tickets",
        "max_float_loss", "wins", "losses", "gross_win", "gross_loss"
    )

    def __init__(self, label, mode, tp_delta=1.50, sl_delta=-8.00, decay_cfg=None,
                 cost=0.50, filter_entry=False):
        self.label = label
        self.mode = mode
        self.tp_delta = tp_delta
        self.sl_delta = sl_delta
        self.decay_cfg = decay_cfg
        self.cost = cost
        self.filter_entry = filter_entry
        self.active = {}  # side -> dict(side, tickets, start_ts)
        self.closed_pnls = []
        self.closed_tickets = 0
        self.max_float_loss = 0.0
        self.wins = 0
        self.losses = 0
        self.gross_win = 0.0
        self.gross_loss = 0.0

    def on_trade(self, tr, t_ts, gs_ok_buy, gs_ok_sell):
        side = tr["side"]
        if side in self.active:
            self.active[side]["tickets"].append(tr)
            return
        if self.filter_entry:
            passed = gs_ok_buy if side == 1 else gs_ok_sell
            if not passed:
                return
        self.active[side] = {
            "side": side,
            "tickets": [tr],
            "start_ts": t_ts,
        }

    def on_tick(self, t_ts, bid, ask):
        if not self.active:
            return
        cur_float_loss = 0.0
        to_close = []
        for side, b in self.active.items():
            tickets = b["tickets"]
            sum_vol = 0.0
            sum_prod = 0.0
            total_net = 0.0
            if side == 1:
                for t in tickets:
                    v = t["vol"]
                    op = t["open_px"]
                    sum_vol += v
                    sum_prod += op * v
                    total_net += (bid - op) * (v * MULT) - self.cost
                vwap = sum_prod / sum_vol if sum_vol > 0 else bid
                dist = bid - vwap
            else:
                for t in tickets:
                    v = t["vol"]
                    op = t["open_px"]
                    sum_vol += v
                    sum_prod += op * v
                    total_net += (op - ask) * (v * MULT) - self.cost
                vwap = sum_prod / sum_vol if sum_vol > 0 else ask
                dist = vwap - ask

            if total_net < 0:
                cur_float_loss += -total_net

            close_it = False
            mode = self.mode
            if mode == "FIXED_TP":
                if dist >= self.tp_delta:
                    close_it = True
            elif mode == "TP_AND_SL":
                if dist >= self.tp_delta or dist <= self.sl_delta:
                    close_it = True
            elif mode == "AGING_TP":
                dur_min = (t_ts - b["start_ts"]) / 60.0
                init_tp, floor_tp, decay_m = self.decay_cfg
                if dur_min <= decay_m:
                    curr_tp = init_tp - ((init_tp - floor_tp) * (dur_min / decay_m))
                else:
                    curr_tp = floor_tp
                if dist >= curr_tp:
                    close_it = True

            if close_it:
                to_close.append((side, total_net, len(tickets)))

        if cur_float_loss > self.max_float_loss:
            self.max_float_loss = cur_float_loss

        for side, net, cnt in to_close:
            del self.active[side]
            self._record(net, cnt)

    def force_close_all(self, bid, ask):
        for side, b in list(self.active.items()):
            tickets = b["tickets"]
            total_net = 0.0
            for t in tickets:
                if side == 1:
                    total_net += (bid - t["open_px"]) * (t["vol"] * MULT) - self.cost
                else:
                    total_net += (t["open_px"] - ask) * (t["vol"] * MULT) - self.cost
            self._record(total_net, len(tickets))
        self.active.clear()

    def _record(self, net, cnt):
        self.closed_pnls.append(net)
        self.closed_tickets += cnt
        if net > 0:
            self.wins += 1
            self.gross_win += net
        else:
            self.losses += 1
            self.gross_loss += -net

    def summary(self):
        n = len(self.closed_pnls)
        net = self.gross_win - self.gross_loss
        pf = (self.gross_win / self.gross_loss) if self.gross_loss > 0 else (999.0 if self.gross_win > 0 else 0.0)
        wr = (self.wins / n * 100.0) if n > 0 else 0.0
        avg_b = (net / n) if n > 0 else 0.0
        return {
            "label": self.label,
            "net": net,
            "pf": pf,
            "wr": wr,
            "baskets": n,
            "wins": self.wins,
            "losses": self.losses,
            "avg_b": avg_b,
            "max_dd": self.max_float_loss,
        }


def build_sims():
    sims_by_cost = {}
    for cost in (0.50, 5.00):
        lst = []
        # Model A: Fixed VWAP TP Delta
        for tp_d in (0.80, 1.20, 1.80, 2.50, 3.50):
            lst.append(("A", BasketSim(
                f"TP_Delta=+${tp_d:.2f}", "FIXED_TP", tp_delta=tp_d, cost=cost
            )))
        # Model B: VWAP TP (+$1.50) + VWAP Distance SL
        for sl_d in (-4.00, -6.00, -8.00, -12.00, -16.00):
            lst.append(("B", BasketSim(
                f"TP=+$1.50_SL=-${abs(sl_d):.2f}", "TP_AND_SL",
                tp_delta=1.50, sl_delta=sl_d, cost=cost
            )))
        # Model C: Time-Decaying VWAP Target (Aging Soft Breakeven)
        for init_tp, floor_tp, dm in (
            (2.50, 0.30, 60),
            (2.00, 0.30, 90),
            (1.80, 0.20, 120),
            (1.50, 0.20, 180),
        ):
            lst.append(("C", BasketSim(
                f"Init=+${init_tp:.2f}_Floor=+${floor_tp:.2f}_T={dm}m",
                "AGING_TP", decay_cfg=(init_tp, floor_tp, dm), cost=cost
            )))
        # Model D: GS-Confirmed Inception + VWAP TP/SL
        for tp_d in (1.20, 1.80, 2.50):
            for sl_d in (-6.00, -10.00, -15.00):
                lst.append(("D", BasketSim(
                    f"TP=+${tp_d:.2f}_SL=-${abs(sl_d):.2f}", "TP_AND_SL",
                    tp_delta=tp_d, sl_delta=sl_d, cost=cost, filter_entry=True
                )))
        sims_by_cost[cost] = lst
    return sims_by_cost


def fmt_c(val):
    return f"+${val:,.2f}" if val >= 0 else f"-${abs(val):,.2f}"


def main():
    t0 = time.time()
    print("=" * 88)
    print("PHASE 15: BASKET VWAP (VOLUME-WEIGHTED AVERAGE PRICE) EXIT LAB")
    print("=" * 88)

    if not os.path.exists(CSV_PATH):
        print(f"Error: {CSV_PATH} not found.")
        sys.exit(1)

    by_month = load_amir_trades_by_month(CSV_PATH)
    all_trades = [tr for m in sorted(by_month) for tr in by_month[m]]
    base_profit = sum(t["actual_profit"] for t in all_trades)
    base_wins = sum(t["actual_profit"] for t in all_trades if t["actual_profit"] > 0)
    base_losses = -sum(t["actual_profit"] for t in all_trades if t["actual_profit"] <= 0)
    base_pf = base_wins / base_losses if base_losses > 0 else 999.0
    base_wr = sum(1 for t in all_trades if t["actual_profit"] > 0) / len(all_trades) * 100.0
    print(f"BASELINE AMIR REPORTED (N={len(all_trades)}): Net +${base_profit:,.2f} | PF {base_pf:.2f} | WR {base_wr:.1f}% | MaxFloatL ~-$5,032")

    sims_by_cost = build_sims()
    all_sims = [s for lst in sims_by_cost.values() for _, s in lst]
    gs_tracker = GSStateTracker()

    last_bid = 0.0
    last_ask = 0.0
    total_ticks = 0

    for mkey, pkl_path, _ in MONTH_FILES:
        if not os.path.exists(pkl_path):
            print(f"  Missing {pkl_path}, skipping.")
            continue
        with open(pkl_path, "rb") as f:
            raw_ticks = pickle.load(f)
        m_trades = by_month.get(mkey, [])
        t_idx = 0
        n_tr = len(m_trades)
        n_tk = len(raw_ticks)
        total_ticks += n_tk
        gs_confirmed = 0

        for row in raw_ticks:
            ts = row.ts
            if isinstance(ts, datetime):
                ts = ts.timestamp()
            elif hasattr(ts, "timestamp"):
                ts = ts.timestamp()
            bid = float(row.bid)
            ask = float(row.ask)
            mid = (bid + ask) * 0.5
            last_bid = bid
            last_ask = ask

            gs_val, slope_val = gs_tracker.push(mid)
            gs_ok_buy = (gs_val >= 1075.0) and (slope_val > 0.0)
            gs_ok_sell = (gs_val <= -1075.0) and (slope_val < 0.0)

            while t_idx < n_tr and m_trades[t_idx]["open_ts"] <= ts:
                tr = m_trades[t_idx]
                t_idx += 1
                if (tr["side"] == 1 and gs_ok_buy) or (tr["side"] == -1 and gs_ok_sell):
                    gs_confirmed += 1
                for s in all_sims:
                    s.on_trade(tr, ts, gs_ok_buy, gs_ok_sell)

            for s in all_sims:
                s.on_tick(ts, bid, ask)

        # Handle any trailing trades after last tick of month
        while t_idx < n_tr:
            tr = m_trades[t_idx]
            t_idx += 1
            for s in all_sims:
                s.on_trade(tr, tr["open_ts"], False, False)

        print(f"  Processed {mkey}: {n_tk:,} ticks | raw={n_tr} | GS-confirmed-at-open={gs_confirmed}")

    for s in all_sims:
        s.force_close_all(last_bid, last_ask)

    titles = {
        "A": "MODEL A: FIXED VWAP TAKE-PROFIT DELTA (NO HARD STOP)",
        "B": "MODEL B: VWAP TP (+$1.50) + VWAP DISTANCE SL",
        "C": "MODEL C: AGING TIME-DECAYING VWAP TARGET (SOFT BREAKEVEN)",
        "D": "MODEL D: GS-CONFIRMED INCEPTION + VWAP TP/SL ENGINE",
    }

    for cost in (0.50, 5.00):
        print("\n" + "=" * 88)
        print(f"COMMISSION LEVEL: ${cost:.2f} / TICKET  (Total ticks: {total_ticks:,})")
        print("=" * 88)
        grouped = collections.defaultdict(list)
        for m, s in sims_by_cost[cost]:
            grouped[m].append(s)
        for m in ("A", "B", "C", "D"):
            print(f"\n--- {titles[m]} ---")
            for s in grouped[m]:
                r = s.summary()
                print(
                    f"  {r['label']:<30} | Net: {fmt_c(r['net']):>11} | PF: {r['pf']:>6.2f} | "
                    f"WR: {r['wr']:>5.1f}% | B: {r['baskets']:>4} | W/L: {r['wins']:>4}/{r['losses']:<4} | "
                    f"Avg: {fmt_c(r['avg_b']):>8} | MaxFloatL: -${r['max_dd']:,.2f}"
                )

    print(f"\nCompleted in {time.time() - t0:.1f}s.")


if __name__ == "__main__":
    main()
