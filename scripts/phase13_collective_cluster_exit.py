#!/usr/bin/env python3
"""
Phase 13: Empirical Collective Cluster & Basket Exit Engine (Pure Python stdlib)
================================================================================
Evaluates causal collective basket exit architectures on Amir's Sep-Dec 2026
XAUUSD trades (based on TEST 3: 70% cluster exits, 85.5% cluster WR).

Models tested:
  - Model A: Collective Fixed Net Profit Target ($10, $25, $40, $60, $80, $100)
  - Model B: Time-Decaying Collective Target (Soft Breakeven over 60m..180m)
  - Model C: Collective Profit Activation + High-Watermark Trailing
  - Model D: Golden Entry Filter (GS>=1075 + MA300/lb8, wait=10000) + Basket Target

Strictly causal, real bid/ask fills, DST aligned (Sep/Oct=-3h, Nov/Dec=-2h),
explicit per-ticket commission accounting at both $0.50 and $5.00 per ticket.
"""
from __future__ import annotations

import bisect
import csv
import pickle
from datetime import datetime, timezone
from typing import Dict, List, Tuple

MONTHS: List[Tuple[str, str, float]] = [
    ("2026.09", "/tmp/sep_ticks.pkl", -10800.0),
    ("2026.10", "/tmp/2026-10-ticks.pkl", -10800.0),
    ("2026.11", "/tmp/2026-11-ticks.pkl", -7200.0),
    ("2026.12", "/tmp/2026-12-ticks.pkl", -7200.0),
]

MODEL_A_TARGETS = [10.0, 25.0, 40.0, 60.0, 80.0, 100.0]
MODEL_B_CONFIGS = [
    ("Init=$60_Floor=$5_Decay=60m", 60.0, 5.0, 60.0),
    ("Init=$50_Floor=$5_Decay=90m", 50.0, 5.0, 90.0),
    ("Init=$40_Floor=$5_Decay=120m", 40.0, 5.0, 120.0),
    ("Init=$30_Floor=$2_Decay=180m", 30.0, 2.0, 180.0),
]
MODEL_C_CONFIGS = [
    ("Act=$30_Trail=$10", 30.0, 10.0),
    ("Act=$40_Trail=$15", 40.0, 15.0),
    ("Act=$50_Trail=$15", 50.0, 15.0),
    ("Act=$60_Trail=$20", 60.0, 20.0),
]
MODEL_D_TARGETS = [20.0, 35.0, 50.0, 75.0]


def _make_ma(pref: List[float], n: int, w: int) -> List[float]:
    arr = [0.0] * n
    for i in range(w - 1, n):
        arr[i] = (pref[i + 1] - pref[i + 1 - w]) / w
    return arr


def _make_gs(ma_arr: List[float], n: int, ma_p: int, lb: int, avg_n: int, sum_p: int) -> List[float]:
    d1 = [0.0] * n
    for i in range(ma_p - 1 + lb, n):
        d1[i] = (ma_arr[i] - ma_arr[i - lb]) * 100.0
    dpref = [0.0] * (n + 1)
    for i, v in enumerate(d1):
        dpref[i + 1] = dpref[i] + v
    ok_from = ma_p - 1 + lb + avg_n - 1
    ga = [0.0] * n
    for i in range(ok_from, n):
        ga[i] = (dpref[i + 1] - dpref[i + 1 - avg_n]) / avg_n
    gpref = [0.0] * (n + 1)
    for i, v in enumerate(ga):
        gpref[i + 1] = gpref[i] + v
    gs = [0.0] * n
    for i in range(ok_from + sum_p - 1, n):
        gs[i] = gpref[i + 1] - gpref[i + 1 - sum_p]
    return gs


def _load_amir(csv_path: str) -> List[Dict]:
    out: List[Dict] = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for r in csv.reader(f):
            if len(r) < 13 or r[2].strip().upper() != "XAUUSD":
                continue
            typ = r[3].strip().lower()
            if typ not in ("buy", "sell"):
                continue
            try:
                t0 = datetime.strptime(r[0].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                t1 = datetime.strptime(r[8].strip(), "%Y.%m.%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
                lot = float(r[4].strip().replace(" ", ""))
                open_p = float(r[5].strip().replace(" ", ""))
                profit = float(r[12].strip().replace(" ", ""))
                mkey = r[0].strip()[:7]
            except Exception:
                continue
            out.append({
                "mkey": mkey,
                "t0": t0,
                "t1": t1,
                "dir": 1 if typ == "buy" else -1,
                "lot": lot,
                "open_p": open_p,
                "profit": profit,
            })
    out.sort(key=lambda x: x["t0"])
    return out


def _fmt(v: float) -> str:
    return f"+${v:,.2f}" if v >= 0 else f"-${abs(v):,.2f}"


class _BasketSim:
    __slots__ = ("mode", "target", "init_t", "floor_t", "decay_m", "act", "trail",
                 "cost", "active", "net", "win_sum", "loss_sum", "win_cnt",
                 "baskets", "max_float_loss")

    def __init__(self, mode: str, cost: float, target: float = 0.0,
                 init_t: float = 0.0, floor_t: float = 0.0, decay_m: float = 1.0,
                 act: float = 0.0, trail: float = 0.0):
        self.mode = mode
        self.cost = cost
        self.target = target
        self.init_t = init_t
        self.floor_t = floor_t
        self.decay_m = decay_m
        self.act = act
        self.trail = trail
        self.active: List[Dict] = []
        self.net = 0.0
        self.win_sum = 0.0
        self.loss_sum = 0.0
        self.win_cnt = 0
        self.baskets = 0
        self.max_float_loss = 0.0

    def add_ticket(self, d: int, open_p: float, lot: float, t_now: float) -> None:
        b = None
        for x in self.active:
            if x["dir"] == d:
                b = x
                break
        if b is None:
            b = {"dir": d, "t0": t_now, "max_p": -1e12, "tkts": []}
            self.active.append(b)
        b["tkts"].append((open_p, lot))

    def _close_basket(self, pnl: float) -> None:
        self.net += pnl
        self.baskets += 1
        if pnl > 0:
            self.win_sum += pnl
            self.win_cnt += 1
        else:
            self.loss_sum += -pnl

    def step(self, t_now: float, bid: float, ask: float) -> None:
        if not self.active:
            return
        keep = []
        float_loss = 0.0
        for b in self.active:
            d = b["dir"]
            px = bid if d == 1 else ask
            pnl = 0.0
            for op, lot in b["tkts"]:
                pnl += d * (px - op) * lot * 100.0 - self.cost
            if pnl < 0:
                float_loss += -pnl
            if pnl > b["max_p"]:
                b["max_p"] = pnl
            dur_m = (t_now - b["t0"]) / 60.0
            close_it = False
            if self.mode == "fixed":
                if pnl >= self.target:
                    close_it = True
            elif self.mode == "decay":
                if dur_m <= self.decay_m:
                    tgt = self.init_t - (self.init_t - self.floor_t) * (dur_m / self.decay_m)
                else:
                    tgt = self.floor_t
                if pnl >= tgt:
                    close_it = True
            elif self.mode == "trail":
                if b["max_p"] >= self.act and pnl <= b["max_p"] - self.trail:
                    close_it = True
            if close_it:
                self._close_basket(pnl)
            else:
                keep.append(b)
        if float_loss > self.max_float_loss:
            self.max_float_loss = float_loss
        self.active = keep

    def flush(self, bid: float, ask: float) -> None:
        for b in self.active:
            d = b["dir"]
            px = bid if d == 1 else ask
            pnl = sum(d * (px - op) * lot * 100.0 - self.cost for op, lot in b["tkts"])
            self._close_basket(pnl)
        self.active = []

    def summary(self) -> Tuple[float, float, float, int, float, float]:
        pf = self.win_sum / self.loss_sum if self.loss_sum > 0 else (999.0 if self.win_sum > 0 else 0.0)
        wr = (self.win_cnt / self.baskets * 100.0) if self.baskets > 0 else 0.0
        avg = (self.net / self.baskets) if self.baskets > 0 else 0.0
        return self.net, pf, wr, self.baskets, avg, self.max_float_loss


def main() -> None:
    print("=" * 84)
    print("PHASE 13: EMPIRICAL COLLECTIVE CLUSTER & BASKET EXIT ENGINE (CAUSAL LAB)")
    print("=" * 84)

    amir_all = _load_amir("ReportHistory-amir.csv")
    amir_sep_dec = [t for t in amir_all if t["mkey"] in ("2026.09", "2026.10", "2026.11", "2026.12")]
    print(f"Loaded {len(amir_sep_dec):,} XAUUSD trades (Sep-Dec 2026).")

    base_net = sum(t["profit"] for t in amir_sep_dec)
    bw = sum(t["profit"] for t in amir_sep_dec if t["profit"] > 0)
    bl = -sum(t["profit"] for t in amir_sep_dec if t["profit"] <= 0)
    base_pf = bw / bl if bl > 0 else 999.0
    base_wr = sum(1 for t in amir_sep_dec if t["profit"] > 0) / len(amir_sep_dec) * 100.0
    print(f"BASELINE AMIR REPORTED (N={len(amir_sep_dec)}): Net {_fmt(base_net)} | PF {base_pf:.2f} | WR {base_wr:.1f}%")

    cost_levels = [0.50, 5.00]
    sims: Dict[float, Dict[str, List[Tuple[str, _BasketSim]]]] = {}
    for cost in cost_levels:
        sims[cost] = {
            "A": [(f"Target=${t:.0f}", _BasketSim("fixed", cost, target=t)) for t in MODEL_A_TARGETS],
            "B": [(lbl, _BasketSim("decay", cost, init_t=i, floor_t=fl, decay_m=dm)) for lbl, i, fl, dm in MODEL_B_CONFIGS],
            "C": [(lbl, _BasketSim("trail", cost, act=a, trail=tr)) for lbl, a, tr in MODEL_C_CONFIGS],
            "D": [(f"Target=${t:.0f} (GS+MA300)", _BasketSim("fixed", cost, target=t)) for t in MODEL_D_TARGETS],
        }

    total_raw = 0
    total_confirmed = 0
    last_bid = 0.0
    last_ask = 0.0

    for mkey, pkl_path, offset_sec in MONTHS:
        mtrades = [t for t in amir_sep_dec if t["mkey"] == mkey]
        if not mtrades:
            continue
        with open(pkl_path, "rb") as f:
            raw_ticks = pickle.load(f)
        n = len(raw_ticks)
        ts = [0.0] * n
        bids = [0.0] * n
        asks = [0.0] * n
        pref = [0.0] * (n + 1)
        for i, row in enumerate(raw_ticks):
            t_val = row.ts if hasattr(row, "ts") else row[0]
            b_val = row.bid if hasattr(row, "bid") else row[1]
            a_val = row.ask if hasattr(row, "ask") else row[2]
            if isinstance(t_val, datetime):
                ep = t_val.timestamp()
            else:
                ep = float(t_val)
            ts[i] = ep
            bids[i] = float(b_val)
            asks[i] = float(a_val)
            pref[i + 1] = pref[i] + (bids[i] + asks[i]) * 0.5
        del raw_ticks

        ma850 = _make_ma(pref, n, 850)
        ma300 = _make_ma(pref, n, 300)
        gs = _make_gs(ma850, n, 850, 200, 16, 1000)

        # Build arrival schedules (raw and GS-confirmed)
        raw_arr: List[Tuple[int, int, float, float]] = []
        conf_arr: List[Tuple[int, int, float, float]] = []
        for tr in mtrades:
            t0_u = tr["t0"] + offset_sec
            t1_u = tr["t1"] + offset_sec
            i0 = bisect.bisect_left(ts, t0_u)
            i1 = bisect.bisect_left(ts, t1_u)
            if i0 >= n - 1:
                continue
            d = tr["dir"]
            px_in = asks[i0] if d == 1 else bids[i0]
            raw_arr.append((i0, d, px_in, tr["lot"]))
            end_k = min(i0 + 10000, i1, n - 1)
            for k in range(i0, end_k + 1):
                if k >= 308 and d * gs[k] >= 1075.0:
                    slope = ma300[k] - ma300[k - 8]
                    if (d == 1 and slope > 0.0) or (d == -1 and slope < 0.0):
                        px_c = asks[k] if d == 1 else bids[k]
                        conf_arr.append((k, d, px_c, tr["lot"]))
                        break

        raw_arr.sort(key=lambda x: x[0])
        conf_arr.sort(key=lambda x: x[0])
        total_raw += len(raw_arr)
        total_confirmed += len(conf_arr)

        r_ptr = 0
        c_ptr = 0
        nr = len(raw_arr)
        nc = len(conf_arr)

        # Flatten sims for fast inner loop
        raw_sims: List[_BasketSim] = []
        conf_sims: List[_BasketSim] = []
        for cost in cost_levels:
            for k in ("A", "B", "C"):
                raw_sims.extend(s for _, s in sims[cost][k])
            conf_sims.extend(s for _, s in sims[cost]["D"])

        for i in range(n):
            t_now = ts[i]
            b = bids[i]
            a = asks[i]
            while r_ptr < nr and raw_arr[r_ptr][0] == i:
                _, d, px_in, lot = raw_arr[r_ptr]
                for s in raw_sims:
                    s.add_ticket(d, px_in, lot, t_now)
                r_ptr += 1
            while c_ptr < nc and conf_arr[c_ptr][0] == i:
                _, d, px_c, lot = conf_arr[c_ptr]
                for s in conf_sims:
                    s.add_ticket(d, px_c, lot, t_now)
                c_ptr += 1
            for s in raw_sims:
                s.step(t_now, b, a)
            for s in conf_sims:
                s.step(t_now, b, a)

        last_bid = bids[-1]
        last_ask = asks[-1]
        print(f"  Processed {mkey}: {n:,} ticks | raw={nr} | GS-confirmed={nc}")

    # Flush remaining open baskets at final tick
    for cost in cost_levels:
        for grp in ("A", "B", "C", "D"):
            for _, s in sims[cost][grp]:
                s.flush(last_bid, last_ask)

    print(f"\nTOTAL: raw={total_raw:,} | GS-confirmed={total_confirmed:,}")
    titles = {
        "A": "MODEL A: COLLECTIVE FIXED NET PROFIT TARGET ($)",
        "B": "MODEL B: TIME-DECAYING COLLECTIVE TARGET (SOFT BREAKEVEN)",
        "C": "MODEL C: COLLECTIVE PROFIT ACTIVATION + HIGH-WATERMARK TRAIL",
        "D": "MODEL D: GOLDEN ENTRY FILTER (GS>=1075 + MA300/lb8) + BASKET TARGET",
    }
    for cost in cost_levels:
        print("\n" + "=" * 84)
        print(f"SIMULATION RUN WITH COMMISSION = ${cost:.2f} / TICKET")
        print("=" * 84)
        for grp in ("A", "B", "C", "D"):
            print(f"\n--- {titles[grp]} ---")
            for lbl, s in sims[cost][grp]:
                net, pf, wr, bkts, avg, mdd = s.summary()
                print(
                    f"  {lbl:<28} | Net: {_fmt(net):>12} | PF: {pf:5.2f} | WR: {wr:5.1f}% "
                    f"| Baskets: {bkts:4d} | Avg: {_fmt(avg):>9} | MaxFloatL: -${mdd:,.2f}"
                )


if __name__ == "__main__":
    main()
