#!/usr/bin/env python3
"""
Phase 14: Empirical Cluster Invalidation & Drawdown Containment Lab
====================================================================
Pure Python stdlib, strictly causal, real bid/ask fills, DST aligned
(Sep/Oct=-3h, Nov/Dec=-2h), explicit per-ticket costs at $0.50 and $5.00.

Tests 5 basket loss-cutting / invalidation mechanisms on Amir's Sep-Dec 2026
XAUUSD trades to compress MaxFloatL from -$44k down toward Amir's < -$5k regime:
  - Model 1: Adverse GS Momentum Shock Invalidation (-1200, -1600, -2000, -2500)
  - Model 2: Volume-Weighted Risk Budget (-$200, -$300, -$450, -$600 per 0.10 lot)
  - Model 3: Aging Soft-Stop Curve (time-decaying loss tolerance across 60m..600m)
  - Model 4: Structural MA300 Slope Reversal + MA850 Break Invalidation
  - Model 5: GS-Confirmed Entry (GS>=1075 + MA300/lb8) + Volume Budget + Basket TP
"""
from __future__ import annotations

import bisect
import csv
import itertools
import pickle
from datetime import datetime, timezone
from typing import Dict, List, Tuple

MONTHS: List[Tuple[str, str, float]] = [
    ("2026.09", "/tmp/sep_ticks.pkl", -10800.0),
    ("2026.10", "/tmp/2026-10-ticks.pkl", -10800.0),
    ("2026.11", "/tmp/2026-11-ticks.pkl", -7200.0),
    ("2026.12", "/tmp/2026-12-ticks.pkl", -7200.0),
]

BASE_TARGET = 45.0
MODEL1_GS = [-1200.0, -1600.0, -2000.0, -2500.0]
MODEL2_BUDGETS = [-200.0, -300.0, -450.0, -600.0]
MODEL3_AGING = [
    ("T1=60m(-$300)_T2=180m(-$150)", 60.0, -300.0, 180.0, -150.0, 360.0, -50.0),
    ("T1=90m(-$450)_T2=240m(-$200)", 90.0, -450.0, 240.0, -200.0, 480.0, -50.0),
    ("T1=120m(-$600)_T2=300m(-$250)", 120.0, -600.0, 300.0, -250.0, 600.0, -100.0),
]
MODEL4_SLOPES = [0.0, -0.20, -0.40]
MODEL5_COMBOS = list(itertools.product([-300.0, -450.0, -600.0], [35.0, 50.0, 70.0]))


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


class _InvSim:
    __slots__ = ("mode", "cost", "target", "adv_gs", "budget", "t1", "l1", "t2", "l2",
                 "t3", "l3", "slope_thr", "active", "net", "win_sum", "loss_sum",
                 "win_cnt", "loss_cnt", "baskets", "max_float_loss")

    def __init__(self, mode: str, cost: float, target: float = BASE_TARGET,
                 adv_gs: float = -1600.0, budget: float = -300.0,
                 t1: float = 60.0, l1: float = -300.0,
                 t2: float = 180.0, l2: float = -150.0,
                 t3: float = 360.0, l3: float = -50.0,
                 slope_thr: float = 0.0):
        self.mode = mode
        self.cost = cost
        self.target = target
        self.adv_gs = adv_gs
        self.budget = budget
        self.t1, self.l1 = t1, l1
        self.t2, self.l2 = t2, l2
        self.t3, self.l3 = t3, l3
        self.slope_thr = slope_thr
        self.active: List[Dict] = []
        self.net = 0.0
        self.win_sum = 0.0
        self.loss_sum = 0.0
        self.win_cnt = 0
        self.loss_cnt = 0
        self.baskets = 0
        self.max_float_loss = 0.0

    def add_ticket(self, d: int, open_p: float, lot: float, t_now: float) -> None:
        b = None
        for x in self.active:
            if x["dir"] == d:
                b = x
                break
        if b is None:
            b = {"dir": d, "t0": t_now, "tkts": []}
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
            self.loss_cnt += 1

    def step(self, t_now: float, bid: float, ask: float, mid: float,
             gs_now: float, slope_now: float, ma850_now: float) -> None:
        if not self.active:
            return
        keep = []
        float_loss = 0.0
        for b in self.active:
            d = b["dir"]
            px = bid if d == 1 else ask
            pnl = 0.0
            tot_vol = 0.0
            for op, lot in b["tkts"]:
                tot_vol += lot
                pnl += d * (px - op) * lot * 100.0 - self.cost
            if pnl < 0:
                float_loss += -pnl
            dur_m = (t_now - b["t0"]) / 60.0
            close_it = False
            if pnl >= self.target:
                close_it = True
            elif self.mode == "GS_SHOCK":
                if (d == 1 and gs_now <= self.adv_gs) or (d == -1 and gs_now >= -self.adv_gs):
                    close_it = True
            elif self.mode == "VOL_BUDGET":
                if pnl <= (tot_vol / 0.10) * self.budget:
                    close_it = True
            elif self.mode == "AGING":
                if dur_m >= self.t3 and pnl <= self.l3:
                    close_it = True
                elif dur_m >= self.t2 and pnl <= self.l2:
                    close_it = True
                elif dur_m >= self.t1 and pnl <= self.l1:
                    close_it = True
            elif self.mode == "STRUCTURAL":
                if pnl < -50.0:
                    if d == 1 and slope_now <= self.slope_thr and mid < ma850_now:
                        close_it = True
                    elif d == -1 and slope_now >= -self.slope_thr and mid > ma850_now:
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

    def summary(self) -> Tuple[float, float, float, int, int, int, float]:
        pf = self.win_sum / self.loss_sum if self.loss_sum > 0 else (999.0 if self.win_sum > 0 else 0.0)
        wr = (self.win_cnt / self.baskets * 100.0) if self.baskets > 0 else 0.0
        return self.net, pf, wr, self.baskets, self.win_cnt, self.loss_cnt, self.max_float_loss


def main() -> None:
    print("=" * 88)
    print("PHASE 14: EMPIRICAL CLUSTER INVALIDATION & DRAWDOWN CONTAINMENT LAB")
    print("=" * 88)

    amir_all = _load_amir("ReportHistory-amir.csv")
    amir_sep_dec = [t for t in amir_all if t["mkey"] in ("2026.09", "2026.10", "2026.11", "2026.12")]
    base_net = sum(t["profit"] for t in amir_sep_dec)
    bw = sum(t["profit"] for t in amir_sep_dec if t["profit"] > 0)
    bl = -sum(t["profit"] for t in amir_sep_dec if t["profit"] <= 0)
    print(f"BASELINE AMIR REPORTED (N={len(amir_sep_dec)}): Net {_fmt(base_net)} | PF {bw/bl:.2f} | WR 69.6% | MaxFloatL ~-$5,032")

    cost_levels = [0.50, 5.00]
    sims: Dict[float, Dict[str, List[Tuple[str, _InvSim]]]] = {}
    for cost in cost_levels:
        sims[cost] = {
            "M1": [(f"Adv_GS={g:.0f}", _InvSim("GS_SHOCK", cost, adv_gs=g)) for g in MODEL1_GS],
            "M2": [(f"Budget/0.1L=-${abs(b):.0f}", _InvSim("VOL_BUDGET", cost, budget=b)) for b in MODEL2_BUDGETS],
            "M3": [(lbl, _InvSim("AGING", cost, t1=t1, l1=l1, t2=t2, l2=l2, t3=t3, l3=l3))
                   for lbl, t1, l1, t2, l2, t3, l3 in MODEL3_AGING],
            "M4": [(f"Slope_Rev_Thr={s:.2f}", _InvSim("STRUCTURAL", cost, slope_thr=s)) for s in MODEL4_SLOPES],
            "M5": [(f"TP=${tp:.0f}_Budget=-${abs(b):.0f}", _InvSim("VOL_BUDGET", cost, target=tp, budget=b))
                   for b, tp in MODEL5_COMBOS],
        }

    last_bid = 0.0
    last_ask = 0.0

    for mkey, pkl_path, offset_sec in MONTHS:
        mtrades = [t for t in amir_sep_dec if t["mkey"] == mkey]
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
            ts[i] = t_val.timestamp() if isinstance(t_val, datetime) else float(t_val)
            bids[i] = float(b_val)
            asks[i] = float(a_val)
            pref[i + 1] = pref[i] + (bids[i] + asks[i]) * 0.5
        del raw_ticks

        ma850 = _make_ma(pref, n, 850)
        ma300 = _make_ma(pref, n, 300)
        gs = _make_gs(ma850, n, 850, 200, 16, 1000)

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
                        conf_arr.append((k, d, asks[k] if d == 1 else bids[k], tr["lot"]))
                        break

        raw_arr.sort(key=lambda x: x[0])
        conf_arr.sort(key=lambda x: x[0])
        nr, nc = len(raw_arr), len(conf_arr)
        r_ptr = c_ptr = 0

        raw_sims: List[_InvSim] = []
        conf_sims: List[_InvSim] = []
        for cost in cost_levels:
            for k in ("M1", "M2", "M3", "M4"):
                raw_sims.extend(s for _, s in sims[cost][k])
            conf_sims.extend(s for _, s in sims[cost]["M5"])

        for i in range(n):
            t_now = ts[i]
            b = bids[i]
            a = asks[i]
            mid = (b + a) * 0.5
            gs_i = gs[i]
            sl_i = (ma300[i] - ma300[i - 8]) * 100.0 if i >= 308 else 0.0
            m850_i = ma850[i]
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
                s.step(t_now, b, a, mid, gs_i, sl_i, m850_i)
            for s in conf_sims:
                s.step(t_now, b, a, mid, gs_i, sl_i, m850_i)

        last_bid, last_ask = bids[-1], asks[-1]
        print(f"  Processed {mkey}: {n:,} ticks | raw={nr} | GS-confirmed={nc}")

    for cost in cost_levels:
        for grp in ("M1", "M2", "M3", "M4", "M5"):
            for _, s in sims[cost][grp]:
                s.flush(last_bid, last_ask)

    titles = {
        "M1": "MODEL 1: ADVERSE GS MOMENTUM SHOCK INVALIDATION (TP=$45)",
        "M2": "MODEL 2: VOLUME-WEIGHTED RISK BUDGET PER 0.10 LOT (TP=$45)",
        "M3": "MODEL 3: AGING SOFT-STOP CURVE (TP=$45)",
        "M4": "MODEL 4: STRUCTURAL MA300 SLOPE + MA850 BREAK (TP=$45)",
        "M5": "MODEL 5: GS-CONFIRMED ENTRY + VOLUME BUDGET + BASKET TP",
    }
    for cost in cost_levels:
        print("\n" + "=" * 88)
        print(f"COMMISSION LEVEL: ${cost:.2f} / TICKET")
        print("=" * 88)
        for grp in ("M1", "M2", "M3", "M4", "M5"):
            print(f"\n--- {titles[grp]} ---")
            for lbl, s in sims[cost][grp]:
                net, pf, wr, bkts, wc, lc, mdd = s.summary()
                print(
                    f"  {lbl:<30} | Net: {_fmt(net):>12} | PF: {pf:5.2f} | WR: {wr:5.1f}% "
                    f"| W/L: {wc:4d}/{lc:<4d} | MaxFloatL: -${mdd:,.2f}"
                )


if __name__ == "__main__":
    main()
