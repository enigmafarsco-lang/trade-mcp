"""Shared layer of the adaptive-filter research (scripts/af_*.py).

Data:   monthly tick pickles (build_tick_pickles.py --per-second) -> npz arrays.
Fills:  signal computed on tick i is executed on tick i+1 (buy at ask, sell at
        bid). Stops / trailing stops trigger on the executable side of every
        tick and fill at that tick's price (gaps included); take-profit is a
        limit (fills at the level). Positions are flattened before any data gap
        longer than 30 minutes (daily break, weekends). One position at a time.
Units:  PnL in USD per 1 oz (= 0.01 lot), spread included, commission extra.

  .venv/bin/python scripts/af_common.py --convert      # pickles -> /tmp/npz
  .venv/bin/python scripts/af_common.py --convert 2027-01=/tmp/2027-01-ticks.pkl
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import pickle
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

ROOT = Path(__file__).resolve().parents[1]
NPZ_DIR = Path(os.environ.get("AF_NPZ_DIR", "/tmp/npz"))
PICKLES = {
    **{f"2026-{m:02d}": f"/tmp/2026-{m:02d}-ticks.pkl" for m in range(1, 9)},
    "2026-09": "/tmp/sep_ticks.pkl",
    "2026-10": "/tmp/2026-10-ticks.pkl",
    "2026-11": "/tmp/2026-11-ticks.pkl",
    "2026-12": "/tmp/2026-12-ticks.pkl",
}
GAP_S = 1800.0          # a longer hole between ticks ends the session
MIN_LEFT = 60           # no new entry with fewer ticks left in the session


def convert(pickles: dict[str, str] = PICKLES, out_dir: Path = NPZ_DIR) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    out_dir.mkdir(parents=True, exist_ok=True)
    for key, path in pickles.items():
        if not Path(path).exists():
            print(f"[convert] skip {key}: {path} missing")
            continue
        ticks = pickle.loads(Path(path).read_bytes())
        n = len(ticks)
        np.savez(out_dir / f"{key}.npz",
                 ts=np.fromiter((t.ts for t in ticks), np.float64, n),
                 bid=np.fromiter((t.bid for t in ticks), np.float64, n),
                 ask=np.fromiter((t.ask for t in ticks), np.float64, n))
        print(f"[convert] {key}: {n} ticks")


@dataclass
class Month:
    key: str
    ts: np.ndarray
    bid: np.ndarray
    ask: np.ndarray
    mid: np.ndarray
    seg_end: np.ndarray      # index of the last tick of the session containing i

    def __len__(self) -> int:
        return len(self.ts)


def make_month(key: str, ts, bid, ask) -> Month:
    ts = np.asarray(ts, float)
    bid = np.asarray(bid, float)
    ask = np.asarray(ask, float)
    ends = np.append(np.where(np.diff(ts) > GAP_S)[0], len(ts) - 1)
    seg_end = ends[np.searchsorted(ends, np.arange(len(ts)))]
    return Month(key, ts, bid, ask, (bid + ask) / 2.0, seg_end)


def load_month(key: str) -> Month:
    path = NPZ_DIR / f"{key}.npz"
    if not path.exists():
        convert({key: PICKLES[key]})
    d = np.load(path)
    return make_month(key, d["ts"], d["bid"], d["ask"])


def concat_months(months: list[Month]) -> Month:
    m = make_month("+".join(x.key for x in months),
                   np.concatenate([x.ts for x in months]),
                   np.concatenate([x.bid for x in months]),
                   np.concatenate([x.ask for x in months]))
    return m


def fit_split(month: Month, share: float = 0.7) -> int:
    """First tick after the first `share` of the month's trading days."""
    day = day_of(month.ts)
    days = np.unique(day)
    cut = days[int(np.ceil(share * len(days))) - 1]
    return int(np.searchsorted(day, cut, "right"))


def cost_split(month: Month, trades: list[dict]) -> dict:
    """Mean PnL per trade before the spread, and the mean spread cost paid."""
    if not trades:
        return {"gross_avg": 0.0, "cost_avg": 0.0}
    spread = month.ask - month.bid
    cost = np.array([0.5 * (spread[t["entry_i"]] + spread[t["exit_i"]]) for t in trades])
    pnl = np.array([t["pnl"] for t in trades])
    return {"gross_avg": round(float(np.mean(pnl + cost)), 4), "cost_avg": round(float(np.mean(cost)), 4)}


def day_of(ts: np.ndarray) -> np.ndarray:
    return (np.asarray(ts) // 86400).astype(np.int64)


def day_str(day: int) -> str:
    return dt.datetime.fromtimestamp(day * 86400, dt.timezone.utc).strftime("%Y-%m-%d")


# ------------------------------------------------------------------ filters
def ema(x: np.ndarray, tau: float) -> np.ndarray:
    """Causal EMA with time constant tau (ticks); y[0] = x[0]."""
    a = 1.0 / max(1.0, float(tau))
    y, _ = lfilter([a], [1.0, a - 1.0], x, zi=[(1.0 - a) * x[0]])
    return y


def tick_volatility(month: Month, tau: float = 2000.0, floor: float = 0.02) -> np.ndarray:
    """Causal per-tick volatility: sqrt(EMA(dmid^2)), jumps across gaps removed."""
    d = np.diff(month.mid, prepend=month.mid[0])
    d[1:][np.diff(month.ts) > GAP_S] = 0.0
    return np.sqrt(ema(d * d, tau)) + floor


# ------------------------------------------------------------------ execution
def _first_true(cond_fn, lo: int, hi: int) -> int:
    """First k in [lo, hi] where cond_fn(lo_k, hi_k) is True, searched in growing blocks."""
    size = 256
    start = lo
    while start <= hi:
        stop = min(hi, start + size - 1)
        cond = cond_fn(start, stop)
        hit = np.argmax(cond)
        if cond[hit]:
            return start + int(hit)
        start = stop + 1
        size *= 4
    return -1


def exit_index(month: Month, e: int, side: int, sl: float | None, tp: float | None,
               trail: float | None, max_hold: int, exit_sig: np.ndarray | None = None):
    """Position entered on tick e. Returns (exit tick, exit price, reason)."""
    px = month.bid if side > 0 else month.ask        # price at which we can close
    entry = month.ask[e] if side > 0 else month.bid[e]
    end = min(len(month) - 1, e + max_hold, int(month.seg_end[e]))
    if end <= e:
        return e, float(px[e]), "GAP"
    reason_end = "TIME" if end == e + max_hold else "GAP"
    hits: list[tuple[int, str]] = []
    s = float(side)
    if sl is not None:
        k = _first_true(lambda a, b: s * (px[a:b + 1] - entry) <= -sl, e + 1, end)
        if k >= 0:
            hits.append((k, "SL"))
    limit = hits[0][0] if hits else end
    if tp is not None:
        k = _first_true(lambda a, b: s * (px[a:b + 1] - entry) >= tp, e + 1, limit)
        if k >= 0:
            hits.append((k, "TP"))
            limit = min(limit, k)
    if trail is not None:
        seg = s * px[e:limit + 1]
        peak = np.maximum.accumulate(seg)
        cond = seg[1:] <= peak[1:] - trail
        if cond.any():
            k = e + 1 + int(np.argmax(cond))
            hits.append((k, "TRAIL"))
            limit = min(limit, k)
    if exit_sig is not None and limit > e + 1:
        # signal seen on tick k-1 is executed on tick k
        k = _first_true(lambda a, b: exit_sig[a - 1:b], e + 2, limit)
        if k >= 0:
            hits.append((k, "SIGNAL"))
    if not hits:
        return end, float(px[end]), reason_end
    k, reason = min(hits, key=lambda h: h[0])
    price = entry + s * tp if reason == "TP" else float(px[k])
    return k, float(price), reason


def simulate(month: Month, entries: np.ndarray, sides: np.ndarray, *, sl=None, tp=None, trail=None,
             max_hold: int = 10_000, exit_long: np.ndarray | None = None,
             exit_short: np.ndarray | None = None, commission: float = 0.0,
             start: int = 0, stop: int | None = None) -> list[dict]:
    """Executable simulation. entries = signal ticks (sorted), sides = +1/-1.

    sl/tp/trail: price distances, scalar or one value per entry (None = off).
    A signal that arrives while a position is open is ignored.
    """
    n = len(month)
    stop = n if stop is None else stop
    trades: list[dict] = []
    free_from = start
    per = lambda v, q: None if v is None else float(v[q] if np.ndim(v) else v)  # noqa: E731
    entries = np.asarray(entries)
    q = -1
    while q + 1 < len(entries):
        # jump straight to the first signal at or after the last exit
        q = max(q + 1, int(np.searchsorted(entries, free_from)))
        if q >= len(entries) or entries[q] >= stop:
            break
        i, side = int(entries[q]), int(sides[q])
        if i < free_from or side == 0:
            continue
        e = i + 1
        if e >= n or month.seg_end[i] == i or month.seg_end[e] - e < MIN_LEFT:
            continue
        k, price, reason = exit_index(month, e, side, per(sl, q), per(tp, q), per(trail, q), max_hold,
                                      exit_long if side > 0 else exit_short)
        entry = month.ask[e] if side > 0 else month.bid[e]
        trades.append({"signal_i": i, "entry_i": e, "exit_i": k, "side": int(side), "entry": float(entry),
                       "exit": price, "pnl": float(side * (price - entry) - commission), "reason": reason,
                       "ts": float(month.ts[e])})
        free_from = k + 1
    return trades


def outcomes(month: Month, idx: np.ndarray, sl: np.ndarray, tp: np.ndarray, max_hold: int,
             commission: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """PnL of a long and of a short entered after each signal tick (independent trades).

    NaN where no entry is possible. Used only as training targets (hindsight).
    """
    g_long = np.full(len(idx), np.nan)
    g_short = np.full(len(idx), np.nan)
    n = len(month)
    for q, i in enumerate(idx.tolist()):
        e = i + 1
        if e >= n or month.seg_end[i] == i or month.seg_end[e] - e < MIN_LEFT:
            continue
        for side, out in ((1, g_long), (-1, g_short)):
            _k, price, _r = exit_index(month, e, side, None if sl is None else float(sl[q]),
                                       None if tp is None else float(tp[q]), None, max_hold)
            entry = month.ask[e] if side > 0 else month.bid[e]
            out[q] = side * (price - entry) - commission
    return g_long, g_short


def crossings(score: np.ndarray, threshold: float, idx: np.ndarray | None = None):
    """Entry ticks where |score| newly exceeds threshold; side = sign(score)."""
    state = np.where(score > threshold, 1, np.where(score < -threshold, -1, 0))
    new = (state != 0) & (state != np.concatenate(([0], state[:-1])))
    pos = np.nonzero(new)[0]
    entries = pos if idx is None else idx[pos]
    return entries, state[pos]


# ------------------------------------------------------------------ statistics
def quick_stats(pnl: np.ndarray) -> dict:
    pnl = np.asarray(pnl, float)
    n = len(pnl)
    if n == 0:
        return {"n": 0, "win_pct": 0.0, "pf": 0.0, "net": 0.0, "avg": 0.0, "max_dd": 0.0,
                "gross_profit": 0.0, "gross_loss": 0.0, "t": 0.0}
    gp = float(pnl[pnl > 0].sum())
    gl = float(-pnl[pnl < 0].sum())
    eq = np.cumsum(pnl)
    dd = float(np.max(np.maximum.accumulate(np.maximum(eq, 0.0)) - eq))
    sd = float(pnl.std(ddof=1)) if n > 1 else 0.0
    return {"n": n, "win_pct": round(100.0 * float((pnl > 0).mean()), 2),
            "pf": round(gp / gl, 3) if gl > 0 else (999.0 if gp > 0 else 0.0),
            "net": round(float(pnl.sum()), 2), "avg": round(float(pnl.mean()), 4),
            "max_dd": round(dd, 2), "gross_profit": round(gp, 2), "gross_loss": round(gl, 2),
            "t": round(float(pnl.mean() / sd * np.sqrt(n)), 2) if sd > 0 else 0.0}


def stats(trades: list[dict]) -> dict:
    return quick_stats(np.array([t["pnl"] for t in trades], float))


def daily(trades: list[dict]) -> dict:
    by: dict[int, float] = {}
    for t in trades:
        d = int(t["ts"] // 86400)
        by[d] = by.get(d, 0.0) + t["pnl"]
    vals = np.array(list(by.values()), float)
    return {"days": len(vals), "green_days": int((vals > 0).sum()),
            "worst_day": round(float(vals.min()), 2) if len(vals) else 0.0,
            "best_day": round(float(vals.max()), 2) if len(vals) else 0.0}


def pf_bootstrap(trades: list[dict], reps: int = 2000, seed: int = 1) -> tuple[float, float]:
    """95% confidence interval of PF, resampling whole days (trades in a day are dependent)."""
    if len(trades) < 2:
        return (0.0, 0.0)
    days: dict[int, list[float]] = {}
    for t in trades:
        days.setdefault(int(t["ts"] // 86400), []).append(t["pnl"])
    gp = np.array([sum(p for p in v if p > 0) for v in days.values()])
    gl = np.array([-sum(p for p in v if p < 0) for v in days.values()])
    rng = np.random.default_rng(seed)
    pick = rng.integers(0, len(gp), size=(reps, len(gp)))
    pfs = gp[pick].sum(1) / np.maximum(gl[pick].sum(1), 1e-9)
    lo, hi = np.percentile(pfs, [2.5, 97.5])
    return (round(float(lo), 3), round(float(hi), 3))


def random_baseline(month: Month, trades: list[dict], *, sl, tp, trail, max_hold: int,
                    commission: float = 0.0, reps: int = 200, seed: int = 3,
                    start: int = 0, stop: int | None = None) -> dict:
    """Same number of long/short entries at random times, identical exit distances.

    sl/tp/trail are callables(signal_ticks) -> arrays (or None), so the random
    entries get exits sized by the same causal volatility rule.
    Returns the PF distribution and p = share of random books with PF >= real PF.
    """
    stop = len(month) if stop is None else stop
    if not trades:
        return {"p_value": 1.0, "median_pf": 0.0, "p95_pf": 0.0}
    rng = np.random.default_rng(seed)
    sides = np.array([t["side"] for t in trades])
    real = stats(trades)["pf"]
    ok = np.arange(start, stop)
    ok = ok[month.seg_end[ok] - ok > MIN_LEFT + 1]
    pfs = []
    for _ in range(reps):
        pick = np.sort(rng.choice(ok, size=min(len(trades), len(ok)), replace=False))
        s = rng.permutation(sides)[: len(pick)]
        got = simulate(month, pick, s, sl=None if sl is None else sl(pick),
                       tp=None if tp is None else tp(pick), trail=None if trail is None else trail(pick),
                       max_hold=max_hold, commission=commission, start=start, stop=stop)
        pfs.append(stats(got)["pf"])
    pfs = np.array(pfs)
    return {"p_value": round(float((np.sum(pfs >= real) + 1) / (len(pfs) + 1)), 4),
            "median_pf": round(float(np.median(pfs)), 3), "p95_pf": round(float(np.percentile(pfs, 95)), 3)}


# ------------------------------------------------------------------ trends
def zigzag_segments(month: Month, theta: float) -> list[dict]:
    """Hindsight trend segments: price moves of at least theta between turning points.

    Sessions are segmented independently. Used ONLY to choose training windows.
    """
    mid = month.mid
    out: list[dict] = []
    s = 0
    n = len(mid)
    while s < n:
        e = int(month.seg_end[s])
        seg = mid[s:e + 1].tolist()
        direction, lo_i, hi_i, anchor = 0, 0, 0, 0
        for i, v in enumerate(seg):
            if v > seg[hi_i]:
                hi_i = i
            if v < seg[lo_i]:
                lo_i = i
            if direction == 0:
                if v - seg[lo_i] >= theta:
                    direction, anchor, hi_i = 1, lo_i, i
                elif seg[hi_i] - v >= theta:
                    direction, anchor, lo_i = -1, hi_i, i
            elif direction == 1 and seg[hi_i] - v >= theta:
                out.append({"start": s + anchor, "end": s + hi_i, "dir": 1})
                direction, anchor, lo_i = -1, hi_i, i
            elif direction == -1 and v - seg[lo_i] >= theta:
                out.append({"start": s + anchor, "end": s + lo_i, "dir": -1})
                direction, anchor, hi_i = 1, lo_i, i
        if direction != 0:
            last = hi_i if direction == 1 else lo_i
            if abs(seg[last] - seg[anchor]) >= theta:
                out.append({"start": s + anchor, "end": s + last, "dir": direction})
        s = e + 1
    for sg in out:
        sg["move"] = float(mid[sg["end"]] - mid[sg["start"]])
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--convert", nargs="*", metavar="KEY=PATH",
                    help="pickles to convert (default: the four months)")
    args = ap.parse_args(argv)
    if args.convert is not None:
        convert(dict(item.split("=", 1) for item in args.convert) or PICKLES)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
