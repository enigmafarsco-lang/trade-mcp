#!/usr/bin/env python3
"""accel_lot_lab.py — empirical acceleration <-> lot sizing study on recorded ticks.

Owner-specified definitions (2026-12-02):
    price      = (bid + ask) / 2
    velocity   v[i] = (price[i] - price[i-1]) / (t[i] - t[i-1])      # price per second
    accel      a[i] = (v[i]  - v[i-1])        / (t[i] - t[i-1])      # price per second^2

Per symbol it prints:
    A) |a| distribution (q50/q75/q90/q95) + forward 10/30/60 s signed return
       after high-|a| ticks (continuation vs fade), split by halves (crude train/test).
    B) His fade rule on M1 candles: two consecutive same-sign M1 candles whose mean
       |a| >= q75  ->  counter entry (SELL after 2 up / BUY after 2 down).
       Exit: M1 OLS(20) slope flips against the position, else 300 s time-stop.
       The SAME entries are re-priced under three lot mappings:
         flat : 1 unit always
         lin  : 1 + min(2.0, |a_entry| / q75)          (max 3x)
         tier : 1x if |a_entry| < q90 else 2x
    C) Pyramiding on the same fade entries: from +5 s after entry, every 5 s or 10 s
       (grid) up to +30 s, add 1 unit while position is in profit AND |a| >= q75 AND
       velocity sign still favorable (max 3 adds).

HONESTY: same-sample exploration, NOT an OOS gate and NOT deployment evidence.
No result here authorises any change to the live engine — that needs a-priori
frozen gate + «بله». Exploratory only.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path

HORIZONS_S = (10, 30, 60)
FADE_TIME_STOP_S = 300
PYR_GRID_S = (5, 10)
PYR_MAX_S = 30
PYR_MAX_ADDS = 3


def load_symbol_ticks(logs_dir: Path, sym: str) -> list[tuple[int, float]]:
    rows: list[tuple[int, float]] = []
    for p in sorted(logs_dir.glob(f"s1_ticks_{sym}_*.jsonl")):
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                        bid = float(r.get("bid") or 0.0)
                        ask = float(r.get("ask") or 0.0)
                        ts = float(r.get("ts") or 0.0)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        continue
                    if ts <= 0.0 or bid <= 0.0 or ask <= 0.0:
                        continue
                    rows.append((int(ts), (bid + ask) / 2.0))
        except OSError:
            continue
    rows.sort(key=lambda x: x[0])
    out: list[tuple[int, float]] = []
    for ts, px in rows:
        if out and out[-1][0] == ts:
            out[-1] = (ts, px)
        else:
            out.append((ts, px))
    return out


def velocity_accel(ts: list[int], px: list[float]) -> tuple[list[float | None], list[float | None]]:
    n = len(px)
    v: list[float | None] = [None] * n
    a: list[float | None] = [None] * n
    for i in range(1, n):
        dt = ts[i] - ts[i - 1]
        if dt <= 0:
            continue
        v[i] = (px[i] - px[i - 1]) / dt
    for i in range(2, n):
        if v[i] is None or v[i - 1] is None:
            continue
        dt = ts[i] - ts[i - 1]
        if dt <= 0:
            continue
        a[i] = (v[i] - v[i - 1]) / dt
    return v, a


def percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * q
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def fwd_return(ts: list[int], px: list[float], i: int, horizon_s: int) -> float | None:
    target = ts[i] + horizon_s
    lo, hi = i + 1, len(ts) - 1
    if hi <= lo:
        return None
    while lo < hi:
        mid = (lo + hi) // 2
        if ts[mid] < target:
            lo = mid + 1
        else:
            hi = mid
    if ts[lo] - target > horizon_s // 2 + 2:
        return None
    return px[lo] - px[i]


def ols_slope(closes: list[float]) -> float:
    n = len(closes)
    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(closes) / n
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, closes))
    den = sum((x - mean_x) ** 2 for x in xs)
    return (num / den) if den else 0.0


def build_m1_candles(ts: list[int], px: list[float], a: list[float | None]) -> list[dict]:
    buckets: dict[int, dict] = {}
    for i, (t, p) in enumerate(zip(ts, px)):
        b = t // 60 * 60
        c = buckets.get(b)
        ai = abs(a[i]) if a[i] is not None else None
        if c is None:
            buckets[b] = {"t": b, "o": p, "h": p, "l": p, "c": p,
                          "a_sum": (ai or 0.0), "a_n": 1 if ai is not None else 0,
                          "start_i": i, "end_i": i}
        else:
            c["h"] = max(c["h"], p)
            c["l"] = min(c["l"], p)
            c["c"] = p
            c["end_i"] = i
            if ai is not None:
                c["a_sum"] += ai
                c["a_n"] += 1
    for c in buckets.values():
        c["mean_abs_a"] = c["a_sum"] / c["a_n"] if c["a_n"] else 0.0
    return [buckets[k] for k in sorted(buckets)]


def simulate_fade(ts: list[int], px: list[float], a: list[float | None],
                  q75: float, q90: float, pyramid_step_s: int | None) -> dict:
    candles = build_m1_candles(ts, px, a)
    res = {"entries": 0, "trades": 0, "wins": 0,
           "net_flat": 0.0, "net_lin": 0.0, "net_tier": 0.0, "net_pyr": 0.0,
           "win_rate": 0.0}
    if len(candles) < 25:
        return res
    # slope of the closes INCLUDING candle k (computed only after candle k closes)
    closes: list[float] = []
    slope_at: list[float | None] = []
    for c in candles:
        closes.append(c["c"])
        slope_at.append(ols_slope(closes[-20:]) if len(closes) >= 20 else None)

    pos = None
    for ci, c in enumerate(candles):
        # ---------- entry at candle close ci (uses candles ci-1, ci already closed) ----------
        if pos is None:
            if ci >= 2:
                c1, c2 = candles[ci - 1], candles[ci]
                dir1 = 1 if c1["c"] > c1["o"] else (-1 if c1["c"] < c1["o"] else 0)
                dir2 = 1 if c2["c"] > c2["o"] else (-1 if c2["c"] < c2["o"] else 0)
                if dir1 == dir2 != 0:
                    ma = (c1["mean_abs_a"] + c2["mean_abs_a"]) / 2.0
                    if ma >= q75 and q75 > 0.0:
                        side = -dir2
                        ei = c["end_i"]
                        lin_mult = 1.0 + min(2.0, ma / q75)
                        tier_mult = 1.0 if ma < q90 else 2.0
                        pos = {"side": side, "entry_px": px[ei], "entry_i": ei,
                               "entry_a": ma, "entry_t": ts[ei],
                               "lin_mult": lin_mult, "tier_mult": tier_mult,
                               "units": [[1.0, px[ei]]], "adds": 0,
                               "next_add_t": ts[ei] + (pyramid_step_s or 0)}
                        res["entries"] += 1
            continue

        # ---------- manage open position insideTHIS candle only (no intra-candle lookahead) ----------
        slope_prev = slope_at[ci - 1] if ci >= 1 else None
        for i in range(c["start_i"], c["end_i"] + 1):
            t = ts[i]
            if i <= pos["entry_i"]:
                continue
            # exit: M1 slope flip against position (slope through PREVIOUS candles only)
            if slope_prev is not None:
                if (pos["side"] == 1 and slope_prev < 0.0) or (pos["side"] == -1 and slope_prev > 0.0):
                    _close(pos, px[i], res)
                    pos = None
                    break
            # time stop
            if t - pos["entry_t"] >= FADE_TIME_STOP_S:
                _close(pos, px[i], res)
                pos = None
                break
            # pyramid adds (grid)
            if pyramid_step_s and pos["adds"] < PYR_MAX_ADDS and t >= pos["next_add_t"]:
                cur_pnl = pos["side"] * (px[i] - pos["entry_px"])
                avi = abs(a[i]) if a[i] is not None else 0.0
                vel = px[i] - px[i - 1] if i > 0 else 0.0
                favorable = (pos["side"] == 1 and vel >= 0.0) or (pos["side"] == -1 and vel <= 0.0)
                if t - pos["entry_t"] <= PYR_MAX_S and cur_pnl > 0.0 and avi >= q75 and favorable:
                    pos["units"].append([1.0, px[i]])
                    pos["adds"] += 1
                pos["next_add_t"] = t + pyramid_step_s
    if pos is not None:
        _close(pos, px[-1], res)
    if res["trades"]:
        res["win_rate"] = 100.0 * res["wins"] / res["trades"]
    return res


def _close(pos: dict, exit_px: float, res: dict) -> None:
    side = pos["side"]
    base = side * (exit_px - pos["entry_px"])
    res["trades"] += 1
    if base > 0:
        res["wins"] += 1
    res["net_flat"] += base
    res["net_lin"] += base * pos["lin_mult"]
    res["net_tier"] += base * pos["tier_mult"]
    res["net_pyr"] += sum(side * (exit_px - e) * lot for lot, e in pos["units"])


def analyze_symbol(logs_dir: Path, sym: str) -> dict | None:
    rows = load_symbol_ticks(logs_dir, sym)
    if len(rows) < 300:
        return None
    ts = [r[0] for r in rows]
    px = [r[1] for r in rows]
    v, a = velocity_accel(ts, px)
    abs_a = sorted(abs(x) for x in a if x is not None)
    if len(abs_a) < 100:
        return None
    q50, q75, q90, q95 = (percentile(abs_a, q) for q in (0.5, 0.75, 0.9, 0.95))
    cont: dict[int, list[float]] = {h: [] for h in HORIZONS_S}
    cont_h2: dict[int, list[float]] = {h: [] for h in HORIZONS_S}
    half = len(ts) // 2
    for i in range(2, len(ts)):
        ai = a[i]
        if ai is None or abs(ai) < q75:
            continue
        for h in HORIZONS_S:
            r = fwd_return(ts, px, i, h)
            if r is None:
                continue
            signed = math.copysign(r, ai)
            cont[h].append(signed)
            if i >= half:
                cont_h2[h].append(signed)
    sims = {}
    for step in (None,) + PYR_GRID_S:
        sims[f"pyr{step}s" if step else "base"] = simulate_fade(ts, px, a, q75, q90, step)
    return {
        "symbol": sym,
        "ticks": len(rows),
        "span_h": round((ts[-1] - ts[0]) / 3600.0, 2),
        "abs_a_percentiles": {"q50": q50, "q75": q75, "q90": q90, "q95": q95},
        "continuation_after_q75": {str(h): {"n": len(cont[h]),
                                            "mean_pts": (statistics.fmean(cont[h]) if cont[h] else 0.0),
                                            "hit_pct": (100.0 * sum(1 for x in cont[h] if x > 0) / len(cont[h]) if cont[h] else 0.0),
                                            "h2_mean_pts": (statistics.fmean(cont_h2[h]) if cont_h2[h] else 0.0)}
                                    for h in HORIZONS_S},
        "fade_sim": sims,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs-dir", default="logs", help="directory with s1_ticks_<SYM>_*.jsonl")
    ap.add_argument("--symbols", default="ALL", help="comma-separated symbols or ALL (discover from files)")
    ap.add_argument("--out", default="", help="optional JSON output path")
    args = ap.parse_args()
    logs_dir = Path(args.logs_dir).expanduser()
    if not logs_dir.is_dir():
        raise SystemExit(f"logs dir not found: {logs_dir}")
    if args.symbols.upper() == "ALL":
        symbols = sorted({p.name[len("s1_ticks_"):].rsplit("_", 1)[0] for p in logs_dir.glob("s1_ticks_*_*.jsonl")})
    else:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
    results = []
    for sym in symbols:
        r = analyze_symbol(logs_dir, sym)
        if r is None:
            print(f"[skip] {sym}: not enough ticks")
            continue
        results.append(r)
        pa = r["abs_a_percentiles"]
        print(f"\n=== {sym}  | ticks={r['ticks']}  span={r['span_h']}h ===")
        print(f"  |a| percentiles: q50={pa['q50']:.6g}  q75={pa['q75']:.6g}  q90={pa['q90']:.6g}  q95={pa['q95']:.6g}")
        for h in HORIZONS_S:
            c = r["continuation_after_q75"][str(h)]
            print(f"  |a|>=q75 -> {h:>2}s continuation: n={c['n']}  mean={c['mean_pts']:+.4g}pt  hit={c['hit_pct']:.0f}%  (2nd-half mean {c['h2_mean_pts']:+.4g}pt)")
        for key, s in r["fade_sim"].items():
            print(f"  fade[{key}]: entries={s['entries']} closed={s['trades']} win={s['win_rate']:.0f}%  net flat={s['net_flat']:+.4g}  lin={s['net_lin']:+.4g}  tier={s['net_tier']:+.4g}  pyr={s['net_pyr']:+.4g}")
    if args.out:
        Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON written: {args.out}")
    print("\n[exploratory — same-sample, not an OOS gate; nothing here authorises live changes]")


if __name__ == "__main__":
    main()
