#!/usr/bin/env python3
"""Episode replay on gold ticks: trend (MA-gradient) -> pullback -> BOS.

Exact user model, point-based (ticks = 1s points):
  gradient(t) = MA_N(t) - MA_N(t-G);  trend = sign(mean of gradient over Ga points)
  with N in {2500, 5000} and Ga in {1000, 3000} by default.
Structure (swings/pullback/BOS) is read on 1-minute bars built from the same
ticks, swings confirmed with a 2-bar delay (known only at center+2):
  pullback  = retrace >=38% of the impulse leg (last swing low -> swing high)
              while the trend sign is intact and the last higher low holds;
  internal BOS = minute close above the last minor swing high inside the pullback;
  external BOS = minute close above the pre-pullback swing high.
Entries are evaluated executable: long buys at ask / sells at bid (short
mirrored), exits at +1200s and +3600s. A no-BOS control outcome is recorded
at pullback start. Episodes are sequential (non-overlapping after an entry).

Examples:
  python3 scripts/trend_pullback_bos_replay.py --from 2026-09-01 --to 2026-09-30
  python3 scripts/trend_pullback_bos_replay.py --from 2026-09-01 --to 2026-11-30 --json out.json
"""
from __future__ import annotations

import argparse
import calendar
import csv
import gzip
import json
import math
from pathlib import Path

import numpy as np


def load_points(gold_dir: Path, date_from: str, date_to: str):
    ts_l, bid_l, ask_l = [], [], []
    for path in sorted(gold_dir.glob("XAUUSD_duka_*.jsonl.gz")):
        day = path.stem.split("_")[-1].replace(".jsonl", "")
        if not (date_from <= day <= date_to):
            continue
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    bid, ask, t = float(row["bid"]), float(row["ask"]), int(row["ts"])
                except (ValueError, KeyError, TypeError):
                    continue
                if bid > 0 and ask > 0:
                    ts_l.append(t)
                    bid_l.append(bid)
                    ask_l.append(ask)
    ts = np.asarray(ts_l, dtype=np.int64)
    bid = np.asarray(bid_l, dtype=np.float64)
    ask = np.asarray(ask_l, dtype=np.float64)
    order = np.argsort(ts, kind="stable")
    return ts[order], bid[order], ask[order]



def _parse_epoch(text):
    """Fast epoch parse for 'YYYY-MM-DD HH:MM:SS.fff' / 'YYYYMMDD HH:MM:SS.fff' / dotted variants."""
    text = text.strip().replace("T", " ")
    date_part, _, time_part = text.partition(" ")
    if "-" in date_part:
        parts = date_part.split("-")
        y, mo, d = int(parts[0]), int(parts[1]), int(parts[2])
    elif "." in date_part:
        parts = date_part.split(".")
        y, mo, d = int(parts[0]), int(parts[1]), int(parts[2])
    else:
        y, mo, d = int(date_part[:4]), int(date_part[4:6]), int(date_part[6:8])
    hh, mm, ss = time_part.split(":")
    sec = float(ss)
    base = calendar.timegm((y, mo, d, int(hh), int(mm), int(sec), 0, 0, 0))
    return base + (sec - int(sec))


def load_points_csv(path, date_from, date_to, clock_offset_seconds=0):
    """Dukascopy-style tick CSV -> 1s points (last tick per second, like the gold cache).

    Corrected timestamp = raw - clock_offset_seconds (same convention as
    cross_symbol_tick_candidates_check.py: a UTC+2 file needs +7200).
    """
    from datetime import datetime, timezone
    t0 = int(datetime.fromisoformat(date_from).replace(tzinfo=timezone.utc).timestamp())
    t1 = int(datetime.fromisoformat(date_to).replace(tzinfo=timezone.utc).timestamp()) + 86400
    last = {}
    with open(path, newline="", encoding="utf-8", errors="replace") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if header is None:
            return (np.empty(0, dtype=np.int64), np.empty(0), np.empty(0))
        hmap = {h.strip().lower(): i for i, h in enumerate(header)}
        tcol = next((i for h, i in hmap.items() if "time" in h), 0)
        bcol = hmap.get("bid", 1)
        acol = hmap.get("ask", 2)
        need = max(tcol, bcol, acol)
        for row in reader:
            if len(row) <= need:
                continue
            try:
                ts = int(_parse_epoch(row[tcol])) - int(clock_offset_seconds)
                if ts < t0 or ts >= t1:
                    continue
                bid = float(row[bcol])
                ask = float(row[acol])
            except (ValueError, IndexError, OverflowError):
                continue
            if bid > 0 and ask > 0:
                last[ts] = (bid, ask)
    keys = sorted(last)
    ts = np.asarray(keys, dtype=np.int64)
    bid = np.asarray([last[k][0] for k in keys], dtype=np.float64)
    ask = np.asarray([last[k][1] for k in keys], dtype=np.float64)
    return ts, bid, ask


def minute_bars(ts, mid):
    """Epoch-minute OHLC from points. Returns (m0, O,H,L,C) with NaN gaps."""
    m0 = int(ts[0] // 60)
    n = int(ts[-1] // 60) - m0 + 1
    op = np.full(n, np.nan)
    C = np.full(n, np.nan)
    H = np.full(n, -np.inf)
    L = np.full(n, np.inf)
    idx = (ts // 60 - m0).astype(np.int64)
    # first / last occurrence per minute via boundaries
    starts = np.flatnonzero(np.r_[True, idx[1:] != idx[:-1]])
    ends = np.r_[starts[1:], len(idx)]
    op[idx[starts]] = mid[starts]
    C[idx[ends - 1]] = mid[ends - 1]
    np.maximum.at(H, idx, mid)
    np.minimum.at(L, idx, mid)
    empty = np.bincount(idx, minlength=n) == 0
    H[empty] = np.nan
    L[empty] = np.nan
    return m0, op, H, L, C


def swing_availability(H, L, look=2):
    """availH[i] = swing-high value confirmed (known) at bar i (center i-look)."""
    n = len(H)
    availH = np.full(n, np.nan)
    availL = np.full(n, np.nan)
    for j in range(look, n - look):
        winH = H[j - look:j + look + 1]
        winL = L[j - look:j + look + 1]
        if np.isnan(winH).any() or np.isnan(winL).any():
            continue
        if H[j] >= winH.max() and H[j] > H[j - 1] and H[j] > H[j + 1]:
            availH[j + look] = H[j]
        if L[j] <= winL.min() and L[j] < L[j + 1] and L[j] < L[j - 1]:
            availL[j + look] = L[j]
    return availH, availL


def compute_ga(mid, n_ma, g_lag, ga_win):
    """Gradient-average series on points (NaN until enough history)."""
    n = len(mid)
    cs = np.concatenate([[0.0], np.cumsum(mid)])
    ma = np.full(n, np.nan)
    if n >= n_ma:
        ma[n_ma - 1:] = (cs[n_ma:] - cs[:-n_ma]) / n_ma
    grad = np.full(n, np.nan)
    if n > n_ma - 1 + g_lag:
        grad[n_ma - 1 + g_lag:] = ma[n_ma - 1 + g_lag:] - ma[n_ma - 1:-g_lag] if g_lag else 0.0
    ga = np.full(n, np.nan)
    need = n_ma - 1 + g_lag + ga_win - 1
    if n > need:
        gfill = np.where(np.isnan(grad), 0.0, grad)
        csg = np.concatenate([[0.0], np.cumsum(gfill)])
        ga[need:] = (csg[need + 1:] - csg[need + 1 - ga_win]) / ga_win
    return ga



def wilder_adx(H, L, C, period=14):
    """Wilder ADX on minute bars; NaN-gap minutes filled flat at previous close."""
    n = len(C)
    adx = np.full(n, np.nan)
    Hf, Lf, Cf = H.copy(), L.copy(), C.copy()
    last = np.nan
    for i in range(n):
        if np.isfinite(Cf[i]):
            last = Cf[i]
        elif np.isfinite(last):
            Cf[i] = last
            Hf[i] = last
            Lf[i] = last
    if not np.isfinite(Cf).any():
        return adx
    up = Hf[1:] - Hf[:-1]
    dn = Lf[:-1] - Lf[1:]
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = np.maximum(Hf[1:] - Lf[1:],
                    np.maximum(np.abs(Hf[1:] - Cf[:-1]), np.abs(Lf[1:] - Cf[:-1])))

    def wilder(x):
        out = np.full(len(x), np.nan)
        if len(x) >= period:
            out[period - 1] = np.nanmean(x[:period])
            for i in range(period, len(x)):
                out[i] = (out[i - 1] * (period - 1) + x[i]) / period
        return out

    str_ = wilder(tr)
    sp = wilder(plus_dm)
    sm = wilder(minus_dm)
    with np.errstate(invalid="ignore", divide="ignore"):
        pdi = 100.0 * sp / str_
        mdi = 100.0 * sm / str_
        dx = 100.0 * np.abs(pdi - mdi) / (pdi + mdi)
    dx = np.where(np.isfinite(dx), dx, 0.0)
    adx_w = wilder(dx)  # index k corresponds to bar k+1
    adx[1:] = adx_w
    return adx


def run_combo(ts, bid, ask, mid, bars, ga_pt, sign, min_leg_bp=10.0, timeout_min=180,
              swing_look=2, adx_arr=None, adx_min=0.0, disp3_min_bp=0.0):
    """One oriented run (sign=+1 long logic on oriented prices)."""
    m0, O0, H0, L0, C0 = bars
    if sign > 0:
        _op, H, L, C = O0, H0, L0, C0
        ga = ga_pt
    else:
        # oriented bars: a short on price becomes a long on -price
        _op, H, L, C = -O0, -L0, -H0, -C0
        ga = -ga_pt
    n = len(C)
    availH, availL = swing_availability(H, L, look=swing_look)
    minute_end = (m0 + np.arange(n) + 1) * 60

    def outcome(i, horizon):
        """Executable net & mid log-return (bp) for oriented long entry at minute i close."""
        t_entry = int(minute_end[i])
        ei = int(np.searchsorted(ts, t_entry))
        xi = int(np.searchsorted(ts, t_entry + horizon))
        if ei >= len(ts) or xi >= len(ts):
            return None
        if sign > 0:
            pnl = math.log(bid[xi] / ask[ei]) * 1e4
        else:
            pnl = math.log(bid[ei] / ask[xi]) * 1e4
        pnl_mid = sign * math.log(mid[xi] / mid[ei]) * 1e4
        return (pnl, pnl_mid)


    def passes(i, use_disp):
        if adx_arr is not None and adx_min > 0:
            a = adx_arr[i]
            if not np.isfinite(a) or a < adx_min:
                return False
        if use_disp and disp3_min_bp > 0:
            if i < 3 or not np.isfinite(C[i - 3]) or C[i - 3] == 0:
                return False
            if (C[i] - C[i - 3]) / abs(C[i - 3]) * 1e4 < disp3_min_bp:
                return False
        return True

    episodes = []
    last_sh = (np.nan, -1)  # value, center index
    last_sl = (np.nan, -1)
    state = "wait"
    TH = TL = pb_start = pb_low = minor_high = np.nan
    ga_at_pb = 0.0
    rec = None

    def start_episode(i):
        nonlocal state, TH, TL, pb_start, pb_low, minor_high, ga_at_pb, rec
        TH, TL = last_sh[0], last_sl[0]
        pb_start = i
        pb_low = L[i]
        minor_high = np.nan
        ga_at_pb = float(ga[i]) if np.isfinite(ga[i]) else 0.0
        rec = {"sign": sign, "pb_start_min": int(m0 + i),
               "outcomes": {}}
        if passes(i, use_disp=False):
            oc = outcome(i, 1200), outcome(i, 3600)
            if oc[0] and oc[1]:
                rec["outcomes"]["pullback_start"] = {"1200": oc[0], "3600": oc[1]}
        state = "pullback"

    i = 0
    while i < n:
        if not np.isnan(availH[i]):
            last_sh = (float(availH[i]), i - swing_look)
        if not np.isnan(availL[i]):
            last_sl = (float(availL[i]), i - swing_look)
        if np.isnan(C[i]) or np.isnan(ga[i]):
            i += 1
            continue
        if state == "wait":
            if ga[i] > 0 and np.isfinite(last_sh[0]) and np.isfinite(last_sl[0]) \
                    and last_sh[1] > last_sl[1] and last_sh[0] > last_sl[0]:
                leg = last_sh[0] - last_sl[0]
                if leg > 0 and (leg / abs(last_sl[0])) * 1e4 >= min_leg_bp \
                        and L[i] <= last_sh[0] - 0.382 * leg and C[i] > last_sl[0]:
                    start_episode(i)
            i += 1
            continue
        # pullback state
        leg = TH - TL
        pb_low = min(pb_low, L[i]) if np.isfinite(L[i]) else pb_low
        if np.isfinite(availH[i]) and availH[i] < TH and (i - swing_look) > pb_start:
            minor_high = float(availH[i])
        invalid = (C[i] < TL) or (ga[i] <= 0)
        timeout = (i - pb_start) > timeout_min
        if not invalid and not timeout:
            if np.isfinite(minor_high) and C[i] > minor_high and "internal" not in rec["outcomes"] \
                    and passes(i, use_disp=True):
                oc = outcome(i, 1200), outcome(i, 3600)
                if oc[0] and oc[1]:
                    rec["outcomes"]["internal"] = {"1200": oc[0], "3600": oc[1]}
            if C[i] > TH and passes(i, use_disp=True):
                oc = outcome(i, 1200), outcome(i, 3600)
                if oc[0] and oc[1]:
                    rec["outcomes"]["external"] = {"1200": oc[0], "3600": oc[1]}
                rec["end"] = "external"
                episodes.append(rec)
                state = "wait"
                i += 1
                continue
        else:
            rec["end"] = "invalid" if invalid else "timeout"
            episodes.append(rec)
            state = "wait"
            i += 1
            continue
        i += 1
    return episodes


def summarise(episodes):
    out = {}
    for kind in ("pullback_start", "internal", "external"):
        out[kind] = {}
        for h in ("1200", "3600"):
            rows = [e["outcomes"][kind][h] for e in episodes if kind in e["outcomes"]]
            if not rows:
                out[kind][h] = {"n": 0}
                continue
            net = np.array([r[0] for r in rows])
            md = np.array([r[1] for r in rows])
            out[kind][h] = {"n": int(len(rows)),
                            "win_net": float((net > 0).mean()),
                            "mean_net_bp": float(net.mean()),
                            "mean_mid_bp": float(md.mean())}
    out["episodes"] = len(episodes)
    out["ended_external"] = sum(1 for e in episodes if e.get("end") == "external")
    out["ended_invalid"] = sum(1 for e in episodes if e.get("end") == "invalid")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gold-dir", default="data/xau_1s_2026-06_12/XAUUSD_duka")
    ap.add_argument("--candidate-csv", default="")
    ap.add_argument("--clock-offset-seconds", type=int, default=0)
    ap.add_argument("--from", dest="date_from", default="2026-09-01")
    ap.add_argument("--to", dest="date_to", default="2026-11-30")
    ap.add_argument("--n-list", default="2500,5000")
    ap.add_argument("--ga-list", default="1000,3000")
    ap.add_argument("--g-lag", type=int, default=4)
    ap.add_argument("--min-leg-bp", type=float, default=10.0)
    ap.add_argument("--swing-look", type=int, default=2)
    ap.add_argument("--adx-min", type=float, default=0.0)
    ap.add_argument("--disp3-min-bp", type=float, default=0.0)
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    if args.candidate_csv:
        ts, bid, ask = load_points_csv(Path(args.candidate_csv), args.date_from,
                                       args.date_to, args.clock_offset_seconds)
    else:
        ts, bid, ask = load_points(Path(args.gold_dir), args.date_from, args.date_to)
    mid = (bid + ask) / 2.0
    bars = minute_bars(ts, mid)
    m0, _op0, _H0, _L0, _C0 = bars
    adx_arr = wilder_adx(_H0, _L0, _C0, period=14) if args.adx_min > 0 else None
    minute_end = (m0 + np.arange(len(bars[1])) + 1) * 60
    print(f"points={len(ts):,} minutes={len(bars[1]):,} {args.date_from}..{args.date_to}")

    report = {}
    for n_ma in [int(x) for x in args.n_list.split(",") if x]:
        ma_cs = np.concatenate([[0.0], np.cumsum(mid)])
        ma = np.full(len(mid), np.nan)
        ma[n_ma - 1:] = (ma_cs[n_ma:] - ma_cs[:-n_ma]) / n_ma
        grad = np.full(len(mid), np.nan)
        gl = args.g_lag
        if gl > 0:
            grad[n_ma - 1 + gl:] = ma[n_ma - 1 + gl:] - ma[n_ma - 1:-gl]
        for ga_win in [int(x) for x in args.ga_list.split(",") if x]:
            need = n_ma - 1 + gl + ga_win - 1
            ga_pt = np.full(len(mid), np.nan)
            gfill = np.where(np.isnan(grad), 0.0, grad)
            csg = np.concatenate([[0.0], np.cumsum(gfill)])
            ga_pt[need:] = (csg[need + 1:] - csg[need + 1 - ga_win]) / ga_win
            idx = np.searchsorted(ts, minute_end) - 1
            ga_min = np.where(idx >= 0, ga_pt[np.clip(idx, 0, len(mid) - 1)], np.nan)
            eps = []
            for sign in (+1, -1):
                eps += run_combo(ts, bid, ask, mid, bars, ga_min, sign, args.min_leg_bp,
                           swing_look=args.swing_look, adx_arr=adx_arr,
                           adx_min=args.adx_min, disp3_min_bp=args.disp3_min_bp)
            key = f"N{n_ma}_Ga{ga_win}"
            report[key] = summarise(eps)
            print(f"\n{key} G={gl}: episodes={report[key]['episodes']} "
                  f"external={report[key]['ended_external']} invalid={report[key]['ended_invalid']}")
            for kind in ("pullback_start", "internal", "external"):
                for h in ("1200", "3600"):
                    v = report[key][kind][h]
                    if v["n"]:
                        print(f"  {kind:<15} +{int(h)//60}m n={v['n']:>4} winNet={v['win_net']:.1%} "
                              f"meanNet={v['mean_net_bp']:+.2f}bp meanMid={v['mean_mid_bp']:+.2f}bp")
                    else:
                        print(f"  {kind:<15} +{int(h)//60}m n=0")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
