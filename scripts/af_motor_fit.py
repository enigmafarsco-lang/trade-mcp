"""Part A -- gradient-trained motors on trend windows.

Motor families: the user's MA cross and speed motors, and the two good motor
types of the previous work (volatility breakout: M001-M014, and snap-back after
a fast move: M004/M006).

 1. run the ORIGINAL hard rule on the training month (where does it fire?);
 2. find the hindsight trends (zigzag moves >= THETA USD) on which the motor
    was activated -- it fired in the trend's direction between PRE/2 before the
    start and the middle of the trend -- and cut windows from PRE seconds before
    the trend starts until POST seconds after it ends (ablation: whole month);
 3. a differentiable version of the motor scores every 10th tick inside the
    windows; its EMA time constants, weights and gate thresholds are trained
    by Adam on
        cost = -log(soft profit factor) + trade-rate floor + L2 to start
    where each candidate's win/loss is the EXECUTABLE (bid/ask) result of the
    trade entered there with volatility-scaled stop / target / time limit;
 4. the trained score becomes a hard rule again (enter whenever flat and
    |score| is above the threshold); threshold and exits are tuned on the
    training data only.

Data use: windows, training and tuning use the first 70% of the training
month's days only.  Reported: fit (in-sample), the last 30% of the same month
(unseen) and every other month (unseen), plus the pooled unseen result against
random entries with identical exits.

  .venv/bin/python scripts/af_motor_fit.py --out-json docs/results/af_motor_fit.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import sys
import time
from pathlib import Path

import numpy as np
from scipy.ndimage import maximum_filter1d, minimum_filter1d
from scipy.signal import lfilter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import af_common as afc  # noqa: E402

MONTHS = ["2026-09", "2026-10", "2026-11", "2026-12"]
TRAIN_MONTHS = ["2026-09", "2026-10", "2026-11"]
THETA = 25.0                 # a "trend" = zigzag move of at least this many USD
PRE_S, POST_S = 1800, 600    # window: 30 min before the trend, 10 min after it ends
STEP = 10                    # candidate entry every STEP ticks inside windows
FIT_SHARE = 0.7
# training outcome per family: (ticks, stop, target) with stop/target x sigma*sqrt(ticks)
LABEL = {"cross": (3000, 1.0, 2.5), "breakout": (3000, 1.0, 2.5),
         "speed": (1000, 1.0, 2.0), "snapback": (300, 1.0, 2.0)}
SOFT_H, SOFT_T = 0.5, 0.1    # soft entry threshold and temperature

# threshold / exit grid used to turn a score back into a hard motor (fit part only)
THRESHOLDS = (0.5, 0.65, 0.8)                            # on |score|, plus its fit-part quantiles
QUANTILES = (0.97, 0.99)
GRID = list(itertools.product((200, 1500, 4000),         # max hold (ticks) = sigma horizon
                              (0.75, 1.5),               # stop, x sigma*sqrt(H)
                              (1.5, 3.0, None),          # target
                              (None, 1.5)))              # trailing
MIN_TRADES = 40


# ------------------------------------------------------------------ prepared data
class Data:
    """Month + causal series used by the features."""

    def __init__(self, key: str):
        self.month = afc.load_month(key)
        m = self.month
        d = np.diff(m.mid, prepend=m.mid[0])
        d[1:][np.diff(m.ts) > afc.GAP_S] = 0.0          # features ignore gap jumps
        self.mid = m.mid[0] + np.cumsum(d)
        self.adm = np.abs(d)
        self.sigma = afc.tick_volatility(m)
        self.fit_stop = afc.fit_split(m, FIT_SHARE)


# ------------------------------------------------------------------ forward-mode signals
def const(x):
    return (x, {})


def ema_d(sig, name: str, u: float):
    """EMA with tau = exp(u) and its derivative (w.r.t. u and every upstream u)."""
    x, gx = sig
    a = 1.0 / np.exp(u)
    y, _ = lfilter([a], [1.0, a - 1.0], x, zi=[(1.0 - a) * x[0]])
    prev = np.concatenate(([x[0]], y[:-1]))
    dy_da = lfilter([1.0], [1.0, a - 1.0], x - prev)
    grads = {k: lfilter([a], [1.0, a - 1.0], v, zi=[(1.0 - a) * v[0]])[0] for k, v in gx.items()}
    grads[name] = grads.get(name, 0.0) + dy_da * (-a)
    return (y, grads)


def sub(a, b):
    keys = set(a[1]) | set(b[1])
    return (a[0] - b[0], {k: a[1].get(k, 0.0) - b[1].get(k, 0.0) for k in keys})


def norm_tau(sig, sigma, name: str, u: float):
    """sig / (sigma * sqrt(tau))  -- z-score like, scale free."""
    k = 1.0 / (sigma * np.exp(0.5 * u))
    val = sig[0] * k
    grads = {n: g * k for n, g in sig[1].items()}
    grads[name] = grads.get(name, 0.0) - 0.5 * val
    return (val, grads)


def take(sig, idx):
    return (sig[0][idx], {k: v[idx] for k, v in sig[1].items()})


def absolute(sig):
    s = np.sign(sig[0])
    return (np.abs(sig[0]), {k: s * v for k, v in sig[1].items()})


# ------------------------------------------------------------------ motor families
def feats_cross(data: Data, p: dict, idx):
    m = const(data.mid)
    fast = ema_d(m, "uf", p["uf"])
    slow = ema_d(m, "us", p["us"])
    z = norm_tau(sub(fast, slow), data.sigma, "uf", p["uf"])             # MA1-MA2 spread
    g = norm_tau(sub(fast, ema_d(fast, "ug", p["ug"])), data.sigma, "ug", p["ug"])   # MA1 gradient
    acc = ema_d(g, "ua", p["ua"])                                       # accumulated gradient
    z, g, acc = take(z, idx), take(g, idx), take(acc, idx)
    return [z, g, acc], [absolute(acc), absolute(z)]


def feats_breakout(data: Data, p: dict, idx):
    dm = const(data.adm)
    v1 = ema_d(dm, "u1", p["u1"])                                      # short volatility (vol100)
    v2 = afc.ema(data.adm, 2000.0) + 1e-6
    vr = (np.log((v1[0] + 1e-6) / v2), {k: g / (v1[0] + 1e-6) for k, g in v1[1].items()})
    m = const(data.mid)
    center = ema_d(m, "ur", p["ur"])
    dev = data.mid - center[0]
    var = ema_d((dev * dev, {k: -2.0 * dev * g for k, g in center[1].items()}), "ur", p["ur"])
    root = np.sqrt(var[0] + 1e-6)
    width = norm_tau((root, {k: g / (2.0 * root) for k, g in var[1].items()}),
                     data.sigma, "ur", p["ur"])                         # range (range1800)
    d = norm_tau(sub(m, ema_d(m, "ud", p["ud"])), data.sigma, "ud", p["ud"])          # break direction
    d, vr, width = take(d, idx), take(vr, idx), take(width, idx)
    return [d], [vr, width]


def feats_snapback(data: Data, p: dict, idx):
    m = const(data.mid)
    jump = norm_tau(sub(m, ema_d(m, "uj", p["uj"])), data.sigma, "uj", p["uj"])      # fast move
    ctx = norm_tau(sub(m, ema_d(m, "um", p["um"])), data.sigma, "um", p["um"])       # move it snaps back from
    jump, ctx = take(jump, idx), take(ctx, idx)
    t = np.tanh(2.0 * jump[0])
    keys = set(jump[1]) | set(ctx[1])
    against = (-t * ctx[0], {k: -(2.0 * (1.0 - t * t) * jump[1].get(k, 0.0) * ctx[0] + t * ctx[1].get(k, 0.0))
                             for k in keys})                                        # >0: ctx opposes jump
    return [jump], [absolute(jump), against]


def feats_speed(data: Data, p: dict, idx):
    m = const(data.mid)
    v = norm_tau(sub(m, ema_d(m, "uv", p["uv"])), data.sigma, "uv", p["uv"])
    v = take(v, idx)
    return [v], [absolute(v)]


FAMILIES = {
    "cross": {"feats": feats_cross,
              "init": {"uf": np.log(425), "us": np.log(2500), "ug": np.log(100), "ua": np.log(500),
                       "w0": 1.0, "w1": 1.0, "w2": 1.0, "b0": -1.0, "b1": 1.0, "b2": 0.5},
              "taus": ["uf", "us", "ug", "ua"], "n_odd": 3},
    "breakout": {"feats": feats_breakout,
                 "init": {"u1": np.log(50), "ur": np.log(900), "ud": np.log(100),
                          "w0": 1.0, "b0": -1.0, "b1": 2.0, "b2": 1.0},
                 "taus": ["u1", "ur", "ud"], "n_odd": 1},
    "snapback": {"feats": feats_snapback,
                 "init": {"uj": np.log(10), "um": np.log(100),
                          "w0": 1.0, "b0": -2.0, "b1": 1.0, "b2": 1.0},
                 "taus": ["uj", "um"], "n_odd": 1},
    "speed": {"feats": feats_speed,
              "init": {"uv": np.log(50), "w0": 1.0, "b0": -2.0, "b1": 1.0},
              "taus": ["uv"], "n_odd": 1},
}


def score_and_grad(family: str, data: Data, p: dict, idx, want_grad=True):
    """score = tanh(w . odd) * sigmoid(b0 + b . even), odd features flip sign with the market."""
    spec = FAMILIES[family]
    odd, even = spec["feats"](data, p, idx)
    a = sum(p[f"w{i}"] * f[0] for i, f in enumerate(odd))
    b = p["b0"] + sum(p[f"b{i + 1}"] * f[0] for i, f in enumerate(even))
    t = np.tanh(a)
    gate = 1.0 / (1.0 + np.exp(-np.clip(b, -40, 40)))
    score = t * gate
    if not want_grad:
        return score, None
    d_da = (1.0 - t * t) * gate
    d_db = t * gate * (1.0 - gate)
    grads = {f"w{i}": d_da * f[0] for i, f in enumerate(odd)}
    grads["b0"] = d_db
    grads.update({f"b{i + 1}": d_db * f[0] for i, f in enumerate(even)})
    for u in spec["taus"]:
        g = 0.0
        for i, f in enumerate(odd):
            g = g + d_da * p[f"w{i}"] * f[1].get(u, 0.0)
        for i, f in enumerate(even):
            g = g + d_db * p[f"b{i + 1}"] * f[1].get(u, 0.0)
        grads[u] = g * np.ones_like(score)
    return score, grads


# ------------------------------------------------------------------ cost function
def cost_and_grad(score, grads, g_long, g_short, rate_floor: float, theta, theta0,
                  lam_rate=1.0, lam_reg=0.002):
    """-log(soft PF) + trade-rate floor + L2 distance from the starting motor."""
    q_l = 1.0 / (1.0 + np.exp(-np.clip((score - SOFT_H) / SOFT_T, -40, 40)))
    q_s = 1.0 / (1.0 + np.exp(-np.clip((-score - SOFT_H) / SOFT_T, -40, 40)))
    lp, ln = np.maximum(g_long, 0), np.maximum(-g_long, 0)
    sp, sn = np.maximum(g_short, 0), np.maximum(-g_short, 0)
    pos = q_l @ lp + q_s @ sp + 1.0
    neg = q_l @ ln + q_s @ sn + 1.0
    n = len(score)
    rate = (q_l.sum() + q_s.sum()) / n
    short = max(0.0, rate_floor - rate) / rate_floor
    reg = sum((theta[k] - theta0[k]) ** 2 for k in theta)
    cost = -np.log(pos / neg) + lam_rate * short ** 2 + lam_reg * reg
    dq_l = q_l * (1 - q_l) / SOFT_T
    dq_s = -q_s * (1 - q_s) / SOFT_T
    dscore = -(lp * dq_l + sp * dq_s) / pos + (ln * dq_l + sn * dq_s) / neg
    if short > 0:
        dscore += -2.0 * lam_rate * short / rate_floor * (dq_l + dq_s) / n
    grad = {k: float(dscore @ g) + 2 * lam_reg * (theta[k] - theta0[k]) for k, g in grads.items()}
    info = {"pf_soft": float(pos / neg), "rate": float(rate)}
    return float(cost), grad, info


def train(family: str, data: Data, idx, g_long, g_short, iters=150, lr=0.05, rate_floor=0.03,
          verbose=False):
    theta0 = dict(FAMILIES[family]["init"])
    theta = dict(theta0)
    mom = {k: 0.0 for k in theta}
    var = {k: 0.0 for k in theta}
    history = []
    for it in range(1, iters + 1):
        score, grads = score_and_grad(family, data, theta, idx)
        cost, grad, info = cost_and_grad(score, grads, g_long, g_short, rate_floor, theta, theta0)
        history.append({"it": it, "cost": round(cost, 4), "pf_soft": round(info["pf_soft"], 3),
                        "rate": round(info["rate"], 4)})
        if verbose and (it == 1 or it % 25 == 0):
            print(f"    it {it:3d} cost={cost:.4f} softPF={info['pf_soft']:.3f} rate={info['rate']:.3f}")
        for k in theta:                                    # Adam
            mom[k] = 0.9 * mom[k] + 0.1 * grad[k]
            var[k] = 0.999 * var[k] + 0.001 * grad[k] ** 2
            step = lr * (mom[k] / (1 - 0.9 ** it)) / (np.sqrt(var[k] / (1 - 0.999 ** it)) + 1e-8)
            theta[k] -= step
            if k.startswith("u"):
                theta[k] = float(np.clip(theta[k], np.log(5), np.log(20000)))
    return theta, history


# ------------------------------------------------------------------ original hard motors
def sma(x, n):
    c = np.concatenate(([0.0], np.cumsum(x)))
    out = np.full(len(x), np.nan)
    out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def base_fires(family: str, data: Data):
    """(entry signal ticks, sides, native exit kwargs) of the original rule."""
    mid = data.mid
    n = len(mid)
    if family == "cross":                       # studio cross motor MA850/5000, direction = MA1 gradient
        fast, slow = sma(mid, 850), sma(mid, 5000)
        sign = np.nan_to_num(np.sign(fast - slow))
        cross = np.nonzero((sign[1:] * sign[:-1]) < 0)[0] + 1
        side = np.sign(fast[cross] - fast[cross - 4]).astype(int)
        ex_long = np.zeros(n, bool)
        ex_short = np.zeros(n, bool)
        ex_long[cross[sign[cross] < 0]] = True
        ex_short[cross[sign[cross] > 0]] = True
        return cross, side, {"exit_long": ex_long, "exit_short": ex_short, "max_hold": 10 ** 7}
    if family == "breakout":                    # previous work: vol100 >= .1999 and range1800 >= 19.175
        vol100 = np.nan_to_num(sma(data.adm, 100))
        rng = maximum_filter1d(mid, 1800, origin=899) - minimum_filter1d(mid, 1800, origin=899)
        move = np.concatenate((np.zeros(100), mid[100:] - mid[:-100]))
        score = np.where((vol100 >= 0.1999) & (rng >= 19.175), np.sign(move), 0.0)
        ent, side = afc.crossings(score, 0.5)
        return ent, side.astype(int), {"max_hold": 1600}
    if family == "snapback":                    # previous work: M004 (long) + M006 (short)
        samp = np.arange(0, n, STEP)
        ms = mid[samp]
        ma10, ma100 = np.nan_to_num(sma(mid, 10))[samp], np.nan_to_num(sma(mid, 100))[samp]
        vel = np.zeros(len(ms))                                          # alpha-beta velocity
        pos, v = ms[0], 0.0
        for k, x in enumerate(ms.tolist()):
            r = x - (pos + v)
            pos, v = pos + v + 0.6 * r, v + 0.2 * r
            vel[k] = v
        n100 = np.nan_to_num(sma(np.abs(ms - ma100), 10))
        slope = np.concatenate((np.zeros(10), ms[10:] - ms[:-10]))       # 100 ticks
        net = np.concatenate((np.zeros(2), ms[2:] - ms[:-2]))            # 20-tick window
        jump = 1.0                                          # ~80th percentile of |20-tick move|
        long_ = (net >= jump) & (ma10 - ma100 <= -1.1807) & (vel <= -0.3038)
        short = (net <= -jump) & (slope >= 2.5934 * np.maximum(n100, 1e-9))
        state = np.where(long_, 1.0, np.where(short, -1.0, 0.0))
        state[:1000] = 0.0
        ent, side = afc.crossings(state, 0.5)
        return samp[ent], side.astype(int), {"max_hold": 120}
    move = np.concatenate((np.zeros(100), mid[100:] - mid[:-100]))        # speed motor n=100 thr=$2
    ent, side = afc.crossings(np.where(np.abs(move) >= 2.0, np.sign(move), 0.0), 0.5)
    return ent, side.astype(int), {"exit_long": move < 0, "exit_short": move > 0, "max_hold": 10 ** 7}


# ------------------------------------------------------------------ training windows
def trend_windows(data: Data, fires, sides, mode: str, horizon: int):
    """Candidate ticks for training, inside the fit part only.  mode: trend | month."""
    month, stop = data.month, data.fit_stop
    part = afc.make_month(month.key, month.ts[:stop], month.bid[:stop], month.ask[:stop])
    mask = np.zeros(stop, bool)
    info = {"mode": mode}
    if mode == "month":
        mask[:] = True
    else:
        segs = afc.zigzag_segments(part, THETA)
        fires, sides = np.asarray(fires), np.asarray(sides)
        caught = []
        for sg in segs:
            first = int(np.searchsorted(part.ts, part.ts[sg["start"]] - PRE_S / 2))
            half = sg["start"] + (sg["end"] - sg["start"]) // 2
            lo, hi = np.searchsorted(fires, first), np.searchsorted(fires, half, "right")
            if np.any(sides[lo:hi] == sg["dir"]):
                caught.append(sg)
        for sg in caught:
            a = np.searchsorted(part.ts, part.ts[sg["start"]] - PRE_S)
            b = np.searchsorted(part.ts, part.ts[sg["end"]] + POST_S, "right")
            mask[a:b] = True
        dur = [(part.ts[s["end"]] - part.ts[s["start"]]) / 60 for s in segs]
        info.update(trends=len(segs), trends_caught=len(caught), median_trend_min=round(float(np.median(dur))),
                    median_trend_usd=round(float(np.median([abs(s["move"]) for s in segs])), 1),
                    fires=int(np.sum(fires < stop)))
    idx = np.arange(5000, stop - horizon - 2, STEP)          # outcome ends inside the fit part
    idx = idx[mask[idx] & (month.seg_end[idx] - idx > afc.MIN_LEFT + 1)]
    info.update(candidates=len(idx), share_of_fit=round(float(mask.mean()), 3))
    return idx, info


def label_outcomes(data: Data, idx, family: str):
    horizon, sl, tp = LABEL[family]
    unit = data.sigma[idx] * np.sqrt(horizon)
    return afc.outcomes(data.month, idx, sl * unit, tp * unit, horizon)


# ------------------------------------------------------------------ hard rule + exits
def exits_for(data: Data, hold, sl, tp, trail):
    unit = data.sigma * np.sqrt(hold)
    return {"sl": (lambda i: sl * unit[i]),
            "tp": None if tp is None else (lambda i: tp * unit[i]),
            "trail": None if trail is None else (lambda i: trail * unit[i]),
            "max_hold": hold}


def run_entries(data: Data, ent, side, ex, start=0, stop=None) -> list[dict]:
    return afc.simulate(data.month, ent, side, sl=ex["sl"](ent),
                        tp=None if ex["tp"] is None else ex["tp"](ent),
                        trail=None if ex["trail"] is None else ex["trail"](ent),
                        max_hold=ex["max_hold"], start=start, stop=stop)


def tune_on(data: Data, make_entries, thresholds) -> dict:
    """Pick (threshold, hold, sl, tp, trail) by t-statistic on the fit part of the month."""
    best = None
    for h in thresholds:
        ent, side = make_entries(h)
        if len(ent) == 0:
            continue
        for hold, sl, tp, trail in GRID:
            st = afc.stats(run_entries(data, ent, side, exits_for(data, hold, sl, tp, trail), stop=data.fit_stop))
            if st["n"] < MIN_TRADES:
                continue
            if best is None or st["t"] > best["t"]:
                best = {"thr": h, "hold": hold, "sl": sl, "tp": tp, "trail": trail, "t": st["t"], "pf": st["pf"]}
    return best or {"thr": thresholds[0], "hold": 4000, "sl": 1.5, "tp": 3.0, "trail": None, "t": 0, "pf": 0,
                    "fallback": True}


def level_entries(score, threshold: float):
    """Trained motor: every STEP-th tick where |score| is above threshold (used when flat).

    This matches the training objective, which scores each candidate tick on its own.
    """
    idx = np.arange(5000, len(score), STEP)
    idx = idx[np.abs(score[idx]) > threshold]
    return idx, np.sign(score[idx]).astype(int)


def thresholds_for(data: Data, score) -> list[float]:
    part = np.abs(score[5000:data.fit_stop:STEP])
    qs = [float(np.quantile(part, q)) - 1e-12 for q in QUANTILES]
    return list(THRESHOLDS) + [round(q, 6) for q in qs if q > 0.01]


def periods_of(data: dict, tm: str):
    """(label, month key, start tick, stop tick)"""
    out = [("fit", tm, 0, data[tm].fit_stop), ("same_month_unseen", tm, data[tm].fit_stop, None)]
    out += [(k, k, 0, None) for k in MONTHS if k != tm]
    return out


def pooled_random(parts: list, real_pf: float, reps: int, seed: int = 5) -> dict:
    """Random entry times, same number of long/short entries and same exit rule per period.

    parts = [(data, start, stop, trade_sides, exits)]
    """
    rng = np.random.default_rng(seed)
    pools = []
    for data, start, stop, sides, ex in parts:
        m = data.month
        ok = np.arange(max(start, 5000), len(m) if stop is None else stop)
        pools.append((data, start, stop, np.asarray(sides), ex, ok[m.seg_end[ok] - ok > afc.MIN_LEFT + 1]))
    pfs = []
    for _ in range(reps):
        gp = gl = 0.0
        for data, start, stop, sides, ex, ok in pools:
            if len(sides) == 0:
                continue
            pick = np.sort(rng.choice(ok, size=min(len(sides), len(ok)), replace=False))
            for t in run_entries(data, pick, rng.permutation(sides)[: len(pick)], ex, start=start, stop=stop):
                gp += max(t["pnl"], 0.0)
                gl += max(-t["pnl"], 0.0)
        pfs.append(gp / gl if gl > 0 else 0.0)
    pfs = np.array(pfs)
    return {"median_pf": round(float(np.median(pfs)), 3), "p95_pf": round(float(np.percentile(pfs, 95)), 3),
            "p_value": round(float((np.sum(pfs >= real_pf) + 1) / (len(pfs) + 1)), 4)}


def evaluate_book(data: dict, tm: str, entries: dict, exits: dict, reps: int = 0) -> tuple[dict, dict]:
    """entries[month] = (ticks, sides); exits[month] = exit rule.  Returns (periods, pooled unseen)."""
    res, pooled, parts, gross, cost = {}, [], [], 0.0, 0.0
    for label, key, start, stop in periods_of(data, tm):
        ent, side = entries[key]
        d = data[key]
        trades = run_entries(d, ent, side, exits[key], start=start, stop=stop)
        row = afc.stats(trades)
        row.update(afc.daily(trades))
        row.update(afc.cost_split(d.month, trades))
        row["long_share"] = round(float(np.mean([t["side"] > 0 for t in trades])), 3) if trades else 0.0
        res[label] = row
        if label != "fit":
            pooled += trades
            parts.append((d, start, stop, [t["side"] for t in trades], exits[key]))
            gross += row["gross_avg"] * row["n"]
            cost += row["cost_avg"] * row["n"]
    oos = afc.stats(pooled)
    oos["pf_ci95"] = afc.pf_bootstrap(pooled)
    oos["gross_avg"] = round(gross / max(1, len(pooled)), 4)
    oos["cost_avg"] = round(cost / max(1, len(pooled)), 4)
    if reps and pooled:
        oos["random"] = pooled_random(parts, oos["pf"], reps)
    return res, oos


def line(res: dict, oos: dict) -> str:
    txt = " ".join(f"{ {'fit': 'fit', 'same_month_unseen': 'same'}.get(k, k[-2:])}={v['pf']:.2f}({v['n']})"
                   for k, v in res.items())
    rnd = oos.get("random")
    return txt + f" | unseen PF={oos['pf']:.2f}" + (f" rnd={rnd['median_pf']:.2f} p={rnd['p_value']:.2f}" if rnd else "")


def full_score(family, data, theta):
    s, _ = score_and_grad(family, data, theta, np.arange(len(data.mid)), want_grad=False)
    s = s.copy()
    s[:5000] = 0.0                                              # warm-up
    return s


def fmt_tau(theta):
    return {k: (int(round(float(np.exp(v)))) if k.startswith("u") else round(float(v), 3))
            for k, v in theta.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--families", nargs="*", default=["cross", "breakout", "snapback", "speed"])
    ap.add_argument("--iters", type=int, default=150)
    ap.add_argument("--random-reps", type=int, default=50)
    ap.add_argument("--ablation-month", default="2026-09")
    ap.add_argument("--out-json", default="docs/results/af_motor_fit.json")
    args = ap.parse_args(argv)
    t0 = time.time()
    data = {k: Data(k) for k in MONTHS}
    out = {"config": {"theta_usd": THETA, "pre_s": PRE_S, "post_s": POST_S, "fit_share": FIT_SHARE,
                      "label": LABEL, "iters": args.iters}, "runs": [], "base": []}
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)

    for fam in args.families:
        base = {k: base_fires(fam, data[k]) for k in MONTHS}
        # the original rule with its native exits
        native = {}
        for k in MONTHS:
            ent, side, kw = base[k]
            tr = afc.simulate(data[k].month, ent, side, **kw)
            native[k] = {**afc.stats(tr), **afc.daily(tr), **afc.cost_split(data[k].month, tr)}
        out["base"].append({"family": fam, "exits": "native", "test": native})
        print(f"[{fam}] original rule, native exits: " +
              " ".join(f"{k[-2:]}: n={v['n']} PF={v['pf']}" for k, v in native.items()), flush=True)
        # the original rule, only its exits tuned on the fit part of each training month
        for tm in TRAIN_MONTHS:
            ent, side, _ = base[tm]
            params = tune_on(data[tm], lambda h, e=ent, s=side: (e, s), [0.5])
            exits = {k: exits_for(data[k], params["hold"], params["sl"], params["tp"], params["trail"])
                     for k in MONTHS}
            res, oos = evaluate_book(data, tm, {k: base[k][:2] for k in MONTHS}, exits, args.random_reps)
            out["base"].append({"family": fam, "exits": "tuned", "train": tm, "params": params,
                                "periods": res, "oos": oos})
            print(f"[{fam}] original rule, exits tuned on {tm}: " + line(res, oos), flush=True)

        modes = {tm: ["trend"] for tm in TRAIN_MONTHS}
        modes[args.ablation_month] = ["trend", "month"]
        for tm, mode_list in modes.items():
            for mode in mode_list:
                t1 = time.time()
                idx, winfo = trend_windows(data[tm], base[tm][0], base[tm][1], mode, LABEL[fam][0])
                g_long, g_short = label_outcomes(data[tm], idx, fam)
                ok = ~(np.isnan(g_long) | np.isnan(g_short))
                idx, g_long, g_short = idx[ok], g_long[ok], g_short[ok]
                theta, hist = train(fam, data[tm], idx, g_long, g_short, iters=args.iters)
                scores = {k: full_score(fam, data[k], theta) for k in MONTHS}
                params = tune_on(data[tm], lambda h, s=scores[tm]: level_entries(s, h),
                                 thresholds_for(data[tm], scores[tm]))
                entries = {k: level_entries(scores[k], params["thr"]) for k in MONTHS}
                exits = {k: exits_for(data[k], params["hold"], params["sl"], params["tp"], params["trail"])
                         for k in MONTHS}
                res, oos = evaluate_book(data, tm, entries, exits, args.random_reps)
                run = {"family": fam, "train": tm, "mode": mode, "windows": winfo,
                       "theta": fmt_tau(theta), "raw_theta": {k: float(v) for k, v in theta.items()},
                       "history": hist[::10] + [hist[-1]], "soft_pf_first": hist[0]["pf_soft"],
                       "soft_pf_last": hist[-1]["pf_soft"], "exit_params": params,
                       "periods": res, "oos": oos}
                out["runs"].append(run)
                Path(args.out_json).write_text(json.dumps(out, indent=1))
                print(f"[{fam}] train={tm} mode={mode:5s} cand={winfo['candidates']:6d} "
                      f"softPF {hist[0]['pf_soft']:.2f}->{hist[-1]['pf_soft']:.2f} | " + line(res, oos) +
                      f" | {time.time() - t1:.0f}s", flush=True)
    Path(args.out_json).write_text(json.dumps(out, indent=1))
    print(f"[write] {args.out_json} total {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
