#!/usr/bin/env python3
"""
Phase 11 Track 2b — Autonomous Inception + GS Confirm + ATR-Scaled Invalidation
- Frozen entry ATR (atr_entry)
- Partial de-layering: extras only, at own +0.6 * atr_entry
- Persistent GS invalidation: adverse >= 3.0 * atr_entry AND persist >= 300 ticks
- Collective TP: price-scaled max(2.5, 1.0 * atr_entry)
- 1h scratch if profit_now >= 5.0
- 4h last-resort clock (TIME4H)
- Explicit cost accounting at BOTH $0.50 and $5.00 per 0.10-lot ticket

Pure Python stdlib (no numpy/pandas required).
"""
from __future__ import annotations

import argparse
import os
import pickle
from typing import Dict, List, Optional, Tuple

DEFAULT_PKLS: List[Tuple[str, str]] = [
    ("2026.07", "/tmp/2026-07-ticks.pkl"),
    ("2026.08", "/tmp/2026-08-ticks.pkl"),
    ("2026.09", "/tmp/sep_ticks.pkl"),
    ("2026.10", "/tmp/2026-10-ticks.pkl"),
    ("2026.11", "/tmp/2026-11-ticks.pkl"),
    ("2026.12", "/tmp/2026-12-ticks.pkl"),
]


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
        d1[i] = (ma_arr[i] - ma_arr[i - lb]) * 100.0  # gold points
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


def _build_m5_bars(rows: List[Tuple[float, float, float]]) -> Tuple[List[float], List[float], List[float]]:
    bar_times: List[float] = []
    closes: List[float] = []
    highs: List[float] = []
    lows: List[float] = []
    cur_bucket = -1
    h = l = c = 0.0
    for ts, b, a in rows:
        m = 0.5 * (b + a)
        bk = int(ts // 300)
        if bk != cur_bucket:
            if cur_bucket >= 0:
                bar_times.append(cur_bucket * 300.0)
                highs.append(h)
                lows.append(l)
                closes.append(c)
            cur_bucket = bk
            h = l = c = m
        else:
            if m > h:
                h = m
            if m < l:
                l = m
            c = m
    if cur_bucket >= 0:
        bar_times.append(cur_bucket * 300.0)
        highs.append(h)
        lows.append(l)
        closes.append(c)

    nb = len(closes)
    ema20 = [0.0] * nb
    atr = [2.5] * nb
    if nb == 0:
        return bar_times, ema20, atr
    k20 = 2.0 / 21.0
    ema20[0] = closes[0]
    atr[0] = max(highs[0] - lows[0], 0.5)
    for i in range(1, nb):
        ema20[i] = closes[i] * k20 + ema20[i - 1] * (1.0 - k20)
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        atr[i] = (atr[i - 1] * 13.0 + tr) / 14.0
    return bar_times, ema20, atr


def _wavg(layers: List[Tuple[float, float]]) -> float:
    tot_lot = sum(l[1] for l in layers)
    return sum(l[0] * l[1] for l in layers) / tot_lot


def run_month(
    rows: List[Tuple[float, float, float]],
    base_lot: float = 0.10,
    ma1_win: int = 850,
    lb1: int = 200,
    avg_n: int = 16,
    sum_len: int = 1000,
    arm_thr: float = 800.0,
    trig_thr: float = 1075.0,
    ma2_win: int = 300,
    lb2: int = 8,
    max_wait: int = 10000,
) -> Tuple[List[Dict[str, float]], List[Dict[str, float]]]:
    n = len(rows)
    bar_times, bar_ema, bar_atr = _build_m5_bars(rows)
    nb = len(bar_times)

    ts = [r[0] for r in rows]
    bid = [r[1] for r in rows]
    ask = [r[2] for r in rows]
    pref = [0.0] * (n + 1)
    for i, r in enumerate(rows):
        pref[i + 1] = pref[i] + 0.5 * (r[1] + r[2])

    ma1 = _make_ma(pref, n, ma1_win)
    gs = _make_gs(ma1, n, ma1_win, lb1, avg_n, sum_len)
    ma2 = _make_ma(pref, n, ma2_win)

    mults = (1.0, 1.0, 1.4)
    tickets: List[Dict[str, float]] = []
    baskets: List[Dict[str, float]] = []

    active = None
    pending_dir = 0
    pending_tick = -1
    b_idx = 0
    persist = 0

    def close_layer(px_e: float, lot_e: float, px_out: float, d: int, exit_type: str) -> float:
        g = d * (px_out - px_e) * (lot_e / 0.10) * 10.0
        tickets.append({"gross": g, "lot": lot_e, "exit_type": exit_type})
        return g

    start = max(ma1_win + lb1 + avg_n + sum_len, ma2_win + lb2)
    for i in range(start, n):
        t_now = ts[i]
        while b_idx + 1 < nb and bar_times[b_idx + 1] <= t_now:
            b_idx += 1
        cur_atr = bar_atr[b_idx] if b_idx > 14 else 2.5
        cur_ema = bar_ema[b_idx]
        mid = 0.5 * (bid[i] + ask[i])
        gv = gs[i]
        if gv is None:
            continue
        ma2_slope = ma2[i] - ma2[i - lb2]

        if active is not None:
            d = active["dir"]
            px_out = bid[i] if d == 1 else ask[i]
            px_in = ask[i] if d == 1 else bid[i]
            persist = persist + 1 if ((gv <= -arm_thr) if d == 1 else (gv >= arm_thr)) else 0
            elapsed = t_now - active["t0"]
            layers = active["layers"]
            wa = _wavg(layers)
            adverse = (wa - px_out) if d == 1 else (px_out - wa)
            if adverse > active["mae"]:
                active["mae"] = adverse
            atr_e = active["atr_entry"]

            def close_all(exit_type: str) -> None:
                for px_e, lot_e in layers:
                    close_layer(px_e, lot_e, px_out, d, exit_type)
                mae_dol = active["mae"] * sum(l[1] for l in layers) * 100.0
                baskets.append({"exit_type": exit_type, "layers": len(layers), "mae_dollars": mae_dol})

            # 1) ATR-scaled persistent invalidation
            if adverse >= 3.0 * atr_e and persist >= 300:
                close_all("INV_PERSIST")
                active = None
                persist = 0
                continue

            # 2) Partial de-layering: extras only at +0.6 * atr_entry
            if len(layers) > 1:
                keep = [layers[0]]
                for px_e, lot_e in layers[1:]:
                    if d * (px_out - px_e) >= 0.6 * atr_e:
                        close_layer(px_e, lot_e, px_out, d, "PARTIAL_TP")
                    else:
                        keep.append((px_e, lot_e))
                active["layers"] = keep
                layers = keep

            wa = _wavg(layers)
            fav_w = d * (px_out - wa)

            # 3) Collective TP (price-scaled)
            if fav_w >= max(2.5, 1.0 * atr_e):
                close_all("BASKET_TP")
                active = None
                persist = 0
                continue

            # 4) 1h scratch only if in profit >= $5
            profit_now = sum(d * (px_out - l[0]) * (l[1] / 0.10) * 10.0 for l in layers)
            if elapsed > 3600 and profit_now >= 5.0:
                close_all("SCRATCH")
                active = None
                persist = 0
                continue

            # 5) 4h last-resort clock
            if elapsed > 4 * 3600:
                close_all("TIME4H")
                active = None
                persist = 0
                continue

            # Add layer only if not deeply adverse
            if len(layers) < 3 and adverse <= 2.0 * atr_e:
                last_px = layers[-1][0]
                adv_step = (last_px - px_in) if d == 1 else (px_in - last_px)
                gs_turn = (gv >= arm_thr) if d == 1 else (gv <= -arm_thr)
                ma2_ok = (ma2_slope > 0) if d == 1 else (ma2_slope < 0)
                if adv_step >= 1.5 * atr_e and gs_turn and ma2_ok:
                    layers.append((px_in, round(base_lot * mults[len(layers)], 2)))
        else:
            diff = mid - cur_ema
            if pending_dir == 0:
                if diff <= -1.0 * cur_atr and gv <= -arm_thr:
                    pending_dir = 1
                    pending_tick = i
                elif diff >= 1.0 * cur_atr and gv >= arm_thr:
                    pending_dir = -1
                    pending_tick = i
            if pending_dir != 0:
                if i - pending_tick > max_wait:
                    pending_dir = 0
                elif (pending_dir == 1 and gv >= trig_thr and ma2_slope > 0) or (
                    pending_dir == -1 and gv <= -trig_thr and ma2_slope < 0
                ):
                    px_e = ask[i] if pending_dir == 1 else bid[i]
                    active = {
                        "dir": pending_dir,
                        "t0": t_now,
                        "atr_entry": cur_atr,
                        "mae": 0.0,
                        "layers": [(px_e, base_lot)],
                    }
                    pending_dir = 0
                    persist = 0

    if active is not None:
        d = active["dir"]
        px_out = bid[-1] if d == 1 else ask[-1]
        for px_e, lot_e in active["layers"]:
            close_layer(px_e, lot_e, px_out, d, "END")
        baskets.append({"exit_type": "END", "layers": len(active["layers"]), "mae_dollars": 0.0})

    return tickets, baskets


def summarize(tickets: List[Dict[str, float]], cost_per_ticket: float) -> Dict[str, float]:
    w = l = net = 0.0
    n_win = 0
    for t in tickets:
        c = cost_per_ticket * (t["lot"] / 0.10)
        n = t["gross"] - c
        net += n
        if n > 0:
            w += n
            n_win += 1
        elif n < 0:
            l += -n
    pf = w / l if l > 0 else 99.0
    wr = n_win * 100.0 / len(tickets) if tickets else 0.0
    return {"trades": len(tickets), "net": net, "pf": pf, "wr": wr}


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 11 Track 2b Runner (pure stdlib)")
    parser.add_argument("--lot", type=float, default=0.10)
    args = parser.parse_args()

    print("Phase 11 Track 2b (Frozen ATR + Partial De-layer + Persistent GS INV + 4h Clock)")
    print(f"Base lot={args.lot} | Explicit cost per 0.10-lot ticket: $0.50 and $5.00\n")

    all_tk: List[Dict[str, float]] = []
    all_bk: List[Dict[str, float]] = []
    for label, path in DEFAULT_PKLS:
        if not os.path.exists(path):
            continue
        with open(path, "rb") as f:
            part = pickle.load(f)
        rows = sorted(((float(r.ts), float(r.bid), float(r.ask)) for r in part), key=lambda r: r[0])
        del part
        tk, bk = run_month(rows, base_lot=args.lot)
        all_tk.extend(tk)
        all_bk.extend(bk)
        s05 = summarize(tk, 0.50)
        s50 = summarize(tk, 5.00)
        n_inv = sum(1 for b in bk if b["exit_type"] == "INV_PERSIST")
        n_tp = sum(1 for b in bk if b["exit_type"] == "BASKET_TP")
        n_t4 = sum(1 for b in bk if b["exit_type"] == "TIME4H")
        print(
            f"  {label} | B={len(bk):>3} (TP={n_tp:>3}, INV={n_inv:>2}, 4h={n_t4:>2}) | "
            f"Net@$0.50=${s05['net']:>9,.2f} (PF {s05['pf']:.2f}) | "
            f"Net@$5.00=${s50['net']:>9,.2f} (PF {s50['pf']:.2f})"
        )

    s05 = summarize(all_tk, 0.50)
    s50 = summarize(all_tk, 5.00)
    print("-" * 102)
    print(
        f"  TOTAL   | B={len(all_bk):>3}, T={len(all_tk):>4} | "
        f"Net@$0.50=${s05['net']:>9,.2f} (PF {s05['pf']:.2f}, WR {s05['wr']:.1f}%) | "
        f"Net@$5.00=${s50['net']:>9,.2f} (PF {s50['pf']:.2f}, WR {s50['wr']:.1f}%)"
    )
    print("\nExit breakdown (baskets):")
    for et in sorted({b["exit_type"] for b in all_bk}):
        sub = [b for b in all_bk if b["exit_type"] == et]
        worst_mae = max((b["mae_dollars"] for b in sub), default=0.0)
        print(f"  {et:12s}: {len(sub):>4} baskets ({len(sub)/len(all_bk)*100:4.1f}%) | worst MAE=${worst_mae:,.2f}")


if __name__ == "__main__":
    main()
