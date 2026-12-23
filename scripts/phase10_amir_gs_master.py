#!/usr/bin/env python3
"""
Phase 10 — Amir + Gradient-Sum Confirmation (GS State-Machine)

Optimal converged defaults (Coordinate Descent on Nov 2026, verified OOS Sep–Dec 2026):
  - ma1_win  = 850
  - lb1      = 200
  - avg_n    = 16
  - sum_len  = 1000
  - thr      = 1075.0  (in raw GS sum units matching Replay Studio / jooon.json)
  - ma2_win  = 300     (alt: 150)
  - lb2      = 8       (alt: 2)
  - max_wait = 10000 ticks

Uses pure Python stdlib so it runs with or without numpy/pandas.
"""
from __future__ import annotations

import argparse
import bisect
import collections
import csv
import datetime
import json
import os
import pickle
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

DEFAULT_MONTHS: List[Tuple[str, str, float]] = [
    ("2026.09.", "/tmp/sep_ticks.pkl", -10800.0),
    ("2026.10.", "/tmp/2026-10-ticks.pkl", -10800.0),
    ("2026.11.", "/tmp/2026-11-ticks.pkl", -7200.0),
    ("2026.12.", "/tmp/2026-12-ticks.pkl", -7200.0),
]


class RunningSumMA:
    __slots__ = ("w", "s", "dq")

    def __init__(self, w: int) -> None:
        self.w = w
        self.s = 0.0
        self.dq: collections.deque[float] = collections.deque(maxlen=w)

    def push(self, x: float) -> float:
        if len(self.dq) == self.w:
            self.s -= self.dq[0]
        self.dq.append(x)
        self.s += x
        return self.s / len(self.dq)

    @property
    def ready(self) -> bool:
        return len(self.dq) == self.w


class AmirGSConfirmationEngine:
    """Causal 4-stage pending-confirmation engine (GS + MA2 slope + max_wait)."""

    def __init__(
        self,
        ma1_win: int = 850,
        lb1: int = 200,
        avg_n: int = 16,
        sum_len: int = 1000,
        thr: float = 1075.0,
        ma2_win: int = 300,
        lb2: int = 8,
        max_wait: int = 10000,
    ) -> None:
        self.ma1_win = ma1_win
        self.lb1 = lb1
        self.avg_n = avg_n
        self.sum_len = sum_len
        self.thr = thr
        self.ma2_win = ma2_win
        self.lb2 = lb2
        self.max_wait = max_wait

        self.ma1 = RunningSumMA(ma1_win)
        self.ma2 = RunningSumMA(ma2_win)
        self.hist_ma1: collections.deque[float] = collections.deque(maxlen=lb1 + 1)
        self.hist_ma2: collections.deque[float] = collections.deque(maxlen=lb2 + 1)
        self.grad_ring: collections.deque[float] = collections.deque(maxlen=avg_n)
        self.gs_sum_ring: collections.deque[float] = collections.deque(maxlen=sum_len)
        self.gs_running_sum = 0.0
        self.tick_counter = 0

    def step(self, px_mid: float) -> Tuple[Optional[float], Optional[float]]:
        self.tick_counter += 1
        m1 = self.ma1.push(px_mid)
        m2 = self.ma2.push(px_mid)
        self.hist_ma1.append(m1)
        self.hist_ma2.append(m2)

        g_raw = 0.0
        if self.ma1.ready and len(self.hist_ma1) > self.lb1:
            g_raw = m1 - self.hist_ma1[0]

        self.grad_ring.append(g_raw)
        g_avg = sum(self.grad_ring) / len(self.grad_ring)

        if len(self.gs_sum_ring) == self.sum_len:
            self.gs_running_sum -= self.gs_sum_ring[0]
        self.gs_sum_ring.append(g_avg)
        self.gs_running_sum += g_avg

        ok_from = self.ma1_win - 1 + self.lb1 + self.avg_n - 1 + self.sum_len - 1
        gs_out = self.gs_running_sum if (self.tick_counter - 1) >= ok_from else None

        ma2_slope = None
        if self.ma2.ready and len(self.hist_ma2) > self.lb2:
            ma2_slope = m2 - self.hist_ma2[0]

        return gs_out, ma2_slope


def _parse_ts(s: str, offset_sec: float) -> float:
    dt = datetime.datetime.strptime(s.strip(), "%Y.%m.%d %H:%M:%S").replace(
        tzinfo=datetime.timezone.utc
    )
    return dt.timestamp() + offset_sec


def _load_amir_trades(
    csv_path: str, prefix: str, offset_sec: float
) -> List[Tuple[float, float, int, float, float]]:
    out: List[Tuple[float, float, int, float, float]] = []
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        reader = csv.reader(f, delimiter=",")
        for r in reader:
            if len(r) < 13 or not r[0].startswith(prefix):
                continue
            side = r[3].strip().lower()
            if side not in ("buy", "sell"):
                continue
            try:
                t_in = _parse_ts(r[0], offset_sec)
                t_out = _parse_ts(r[8], offset_sec)
                lot = float(r[4].replace(" ", ""))
                csv_pnl = float(r[12].replace(" ", ""))
            except Exception:
                continue
            out.append((t_in, t_out, 1 if side == "buy" else -1, lot, csv_pnl))
    return out


def _make_ma(pref: List[float], n: int, w: int) -> List[float]:
    arr = [0.0] * n
    for i in range(w - 1, n):
        arr[i] = (pref[i + 1] - pref[i + 1 - w]) / w
    return arr


def _make_gs(
    ma_arr: List[float], n: int, ma_p: int, lb: int, avg_n: int, sum_p: int
) -> List[Optional[float]]:
    d1 = [0.0] * n
    for i in range(ma_p - 1 + lb, n):
        d1[i] = ma_arr[i] - ma_arr[i - lb]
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
    gs: List[Optional[float]] = [None] * n
    for i in range(ok_from + sum_p - 1, n):
        gs[i] = gpref[i + 1] - gpref[i + 1 - sum_p]
    return gs


def evaluate_month(
    trades: List[Tuple[int, int, int, float, float]],
    bid: List[float],
    ask: List[float],
    gs: Optional[List[Optional[float]]] = None,
    thr: float = 1075.0,
    ma2: Optional[List[float]] = None,
    w2: int = 300,
    lb2: int = 8,
    max_wait: int = 10000,
    cost_per_lot_rt: float = 0.0,
) -> Dict[str, float]:
    wins = losses = net_tot = 0.0
    max_float_loss = 0.0
    max_closed_loss = 0.0
    filled = n_win = 0
    for i_in, i_out, d, lot, _ in trades:
        units = lot / 0.01
        if gs is None:
            ei = i_in
        else:
            if gs[i_in] is None:
                continue
            limit = min(i_out, i_in + max_wait)
            ei = -1
            for i in range(i_in, limit):
                gv = gs[i]
                if gv is None or d * gv < thr:
                    continue
                if ma2 is not None and (i < w2 + lb2 or d * (ma2[i] - ma2[i - lb2]) <= 0):
                    continue
                ei = i
                break
            if ei < 0:
                continue
        filled += 1
        if d == 1:
            pin = ask[ei]
            pout = bid[i_out]
            fl = (min(bid[ei : i_out + 1]) - pin) * units
        else:
            pin = bid[ei]
            pout = ask[i_out]
            fl = (pin - max(ask[ei : i_out + 1])) * units
        if fl < max_float_loss:
            max_float_loss = fl
        net = d * (pout - pin) * units - (cost_per_lot_rt * lot)
        if net < max_closed_loss:
            max_closed_loss = net
        net_tot += net
        if net > 0:
            wins += net
            n_win += 1
        elif net < 0:
            losses += -net
    pf = wins / losses if losses > 0 else 99.0
    wr = n_win * 100.0 / filled if filled else 0.0
    avg = net_tot / filled if filled else 0.0
    return {
        "n": filled,
        "n_win": n_win,
        "gross_win": wins,
        "gross_loss": losses,
        "net": net_tot,
        "pf": pf,
        "wr": wr,
        "avg": avg,
        "max_float_loss": max_float_loss,
        "max_closed_loss": max_closed_loss,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 10 Amir + GS Confirmation Benchmark")
    parser.add_argument("--amir-csv", default="ReportHistory-amir.csv")
    parser.add_argument("--ma1-win", type=int, default=850)
    parser.add_argument("--lb1", type=int, default=200)
    parser.add_argument("--avg-n", type=int, default=16)
    parser.add_argument("--sum-len", type=int, default=1000)
    parser.add_argument("--thr", type=float, default=1075.0)
    parser.add_argument("--ma2-win", type=int, default=300)
    parser.add_argument("--lb2", type=int, default=8)
    parser.add_argument("--max-wait", type=int, default=10000)
    parser.add_argument("--cost-per-lot", type=float, default=0.0)
    parser.add_argument("--symbol", default="XAUUSD_i")
    parser.add_argument("--ticks-dir", action="append", default=[])
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    print(
        f"Phase 10 Optimal Config: ma1={args.ma1_win} lb1={args.lb1} avg_n={args.avg_n} "
        f"sum={args.sum_len} thr={args.thr} | MA{args.ma2_win}/lb{args.lb2} | "
        f"max_wait={args.max_wait} | cost/lot=${args.cost_per_lot:.2f}\n"
    )

    report = {}
    tot = {
        k: {"n": 0, "n_win": 0, "gross_win": 0.0, "gross_loss": 0.0, "net": 0.0, "max_float_loss": 0.0, "max_closed_loss": 0.0}
        for k in ("BASE", "CONFIRM")
    }

    has_pkl = any(os.path.exists(p) for _, p, _ in DEFAULT_MONTHS)
    month_sources: List[Tuple[str, List[Tuple[float, float, float]], float]] = []

    if has_pkl:
        for prefix, path, off in DEFAULT_MONTHS:
            if not os.path.exists(path):
                continue
            with open(path, "rb") as f:
                part = pickle.load(f)
            rows = sorted(((float(r.ts), float(r.bid), float(r.ask)) for r in part), key=lambda r: r[0])
            del part
            month_sources.append((prefix, rows, off))
    else:
        from pathlib import Path
        from trade_mcp.candle_replay import discover_local_tick_files, discovery_search_paths, load_local_tick_files
        dirs = [Path(d).expanduser() for d in args.ticks_dir] if args.ticks_dir else list(discovery_search_paths())
        sym = None if args.symbol.lower() == "all" else args.symbol
        files = discover_local_tick_files(home=None, extra_dirs=dirs if args.ticks_dir else None, symbol=sym)
        if not files:
            print(f"No local tick files discovered in: {', '.join(str(d) for d in dirs)}")
            sys.exit(1)
        print(f"Discovered {len(files)} local tick file(s). Loading...")
        all_ticks, _ = load_local_tick_files(files, symbol=sym, max_ticks=10_000_000)
        by_m: Dict[str, List[Tuple[float, float, float]]] = {}
        for t in all_ticks:
            dt = datetime.datetime.fromtimestamp(float(t.ts), tz=datetime.timezone.utc)
            pfx = f"{dt.year:04d}.{dt.month:02d}."
            by_m.setdefault(pfx, []).append((float(t.ts), float(t.bid), float(t.ask)))
        off_lookup = {m: o for m, _, o in DEFAULT_MONTHS}
        for pfx in sorted(by_m):
            rows = sorted(by_m[pfx], key=lambda r: r[0])
            off = off_lookup.get(pfx, -7200.0 if int(pfx[5:7]) in (11, 12, 1, 2) else -10800.0)
            month_sources.append((pfx, rows, off))

    for prefix, rows, off in month_sources:
        raw = _load_amir_trades(args.amir_csv, prefix, off)
        if not raw:
            print(f"SKIP {prefix}: no trades in {args.amir_csv}")
            continue
        ts = [r[0] for r in rows]
        bid = [r[1] for r in rows]
        ask = [r[2] for r in rows]
        n = len(rows)
        pref = [0.0] * (n + 1)
        for i, r in enumerate(rows):
            pref[i + 1] = pref[i] + 0.5 * (r[1] + r[2])
        del rows

        trades = []
        for t_in, t_out, d, lot, csv_pnl in raw:
            i_in = bisect.bisect_left(ts, t_in)
            i_out = min(bisect.bisect_left(ts, t_out), n - 1)
            if 0 <= i_in < i_out < n:
                trades.append((i_in, i_out, d, lot, csv_pnl))

        ma1 = _make_ma(pref, n, args.ma1_win)
        gs = _make_gs(ma1, n, args.ma1_win, args.lb1, args.avg_n, args.sum_len)
        ma2 = _make_ma(pref, n, args.ma2_win)

        b = evaluate_month(trades, bid, ask, cost_per_lot_rt=args.cost_per_lot)
        c = evaluate_month(
            trades, bid, ask, gs=gs, thr=args.thr, ma2=ma2,
            w2=args.ma2_win, lb2=args.lb2, max_wait=args.max_wait,
            cost_per_lot_rt=args.cost_per_lot,
        )
        report[prefix] = {"BASE": b, "CONFIRM": c}

        print(f"=== {prefix} (offset {int(off / 3600):+d}h | {n:,} ticks) ===")
        for label, v in (("BASE", b), ("CONFIRM", c)):
            print(
                f"  {label:<8} | N={int(v['n']):>4} | Gross+=${v['gross_win']:>10,.2f} | "
                f"Gross-=-${v['gross_loss']:>9,.2f} | Net=${v['net']:>10,.2f} | "
                f"PF={v['pf']:>5.2f} | WR={v['wr']:>5.1f}% | Avg=${v['avg']:>6.2f} | "
                f"MaxFloatL=-${-v['max_float_loss']:>8,.2f} | MaxClosedL=-${-v['max_closed_loss']:>7,.2f}"
            )
            t = tot[label]
            for k in ("n", "n_win", "gross_win", "gross_loss", "net"):
                t[k] += v[k]
            t["max_float_loss"] = min(t["max_float_loss"], v["max_float_loss"])
            t["max_closed_loss"] = min(t["max_closed_loss"], v["max_closed_loss"])
        print()

    print("=== TOTAL (Sep–Dec 2026) ===")
    for label in ("BASE", "CONFIRM"):
        t = tot[label]
        pf = t["gross_win"] / t["gross_loss"] if t["gross_loss"] > 0 else 99.0
        wr = t["n_win"] * 100.0 / t["n"] if t["n"] else 0.0
        avg = t["net"] / t["n"] if t["n"] else 0.0
        print(
            f"  {label:<8} | N={int(t['n']):>4} | Gross+=${t['gross_win']:>10,.2f} | "
            f"Gross-=-${t['gross_loss']:>9,.2f} | Net=${t['net']:>10,.2f} | "
            f"PF={pf:>5.2f} | WR={wr:>5.1f}% | Avg=${avg:>6.2f} | "
            f"MaxFloatL=-${-t['max_float_loss']:>8,.2f} | MaxClosedL=-${-t['max_closed_loss']:>7,.2f}"
        )

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"config": vars(args), "months": report, "total": tot}, f, indent=2)


if __name__ == "__main__":
    main()
