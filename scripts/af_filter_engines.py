"""Part B -- adaptive filters on market samples -> trend models -> engines.

Filter: a linear (FIR-like) adaptive filter over the last L ticks, L in
{100, 1000, 5000}: 16 taps with quadratically growing width, each tap a
volatility-normalised price change, plus a few shape features.  It is trained
on N in {100, 1000, 5000} samples drawn from the training period, by
minimising the regularised logistic cost with its exact gradient (L-BFGS).
"online" variants keep adapting during the test with an NLMS-style update
applied only once each sample's outcome is already known (causal).

Five trend models, each with its own engine:
  dir      direction: which barrier (+/- 1 sigma*sqrt(L)) is hit first
  cont     after a strong move: will it continue?        -> follow
  rev      after a strong move: will it reverse?         -> fade
  range    will price stay inside the barriers (range)?  -> mean revert at edges
  breakout after a quiet window: which side breaks first? -> follow the break

Protocol per training month: filters and engine settings are fitted on the
first 70% of its days only; reported: fit period (in-sample), the last 30% of
the same month (unseen) and every other month (unseen).

  .venv/bin/python scripts/af_filter_engines.py --out-json docs/results/af_filter_engines.json
  # one saved engine on a new month (after converting it, see af_common.py):
  .venv/bin/python scripts/af_filter_engines.py --apply rev,5000,5000,static,2026-11 --on 2027-01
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
from scipy.optimize import minimize

sys.path.insert(0, str(Path(__file__).resolve().parent))
import af_common as afc  # noqa: E402

MONTHS = ["2026-09", "2026-10", "2026-11", "2026-12"]
TRAIN_MONTHS = ["2026-09", "2026-10", "2026-11"]
LENGTHS = (100, 1000, 5000)
SIZES = (100, 1000, 5000)
MODELS = ("dir", "cont", "rev", "range", "breakout")
K_TAPS = 16
STEP = 10                 # a candidate (and possible signal) every STEP ticks
BARRIER = 1.0             # labels: +/- BARRIER * sigma * sqrt(L) within L ticks
STRONG, QUIET = 1.0, 0.5  # |move over L| / (sigma sqrt L) for cont/rev and breakout
EDGE = 0.7                # range engine only acts near the window edge
FIT_SHARE = 0.7
RIDGE = 0.02
ONLINE_MEMORY = 10        # online adaptation forgets after about this many label horizons

# engine grid, chosen on the fit period only
Q_GRID = (0.95, 0.99)                 # score quantile used as entry threshold
SL_GRID = (1.0, 2.0)                  # x sigma*sqrt(L)
TP_GRID = (1.0, 2.0, None)            # x sigma*sqrt(L)
HOLD_GRID = (1, 3)                    # x L ticks
MIN_TRADES = 20


# ------------------------------------------------------------------ features
def tap_bounds(length: int, k: int = K_TAPS) -> list[int]:
    b = [0]
    for j in range(1, k + 1):
        b.append(max(b[-1] + 1, int(round(length * (j / k) ** 2))))
    b[-1] = max(length, b[-2] + 1)
    return b


class Prep:
    """Causal series of one month shared by all filter lengths."""

    def __init__(self, month: str | afc.Month):
        m = afc.load_month(month) if isinstance(month, str) else month
        self.month = m
        d = np.diff(m.mid, prepend=m.mid[0])
        d[1:][np.diff(m.ts) > afc.GAP_S] = 0.0
        self.mid = m.mid[0] + np.cumsum(d)
        self.adm = np.abs(d)
        self.csum = np.cumsum(self.adm)
        self.sigma = afc.tick_volatility(m)
        idx = np.arange(max(LENGTHS), len(m) - 2, STEP)
        self.idx = idx[m.seg_end[idx] - idx > afc.MIN_LEFT + 1]
        days = np.unique(afc.day_of(m.ts))
        cut = days[int(np.ceil(FIT_SHARE * len(days))) - 1]
        self.fit_stop = int(np.searchsorted(afc.day_of(m.ts), cut, "right"))
        self.cache: dict[int, dict] = {}

    def features(self, length: int) -> dict:
        if length in self.cache:
            return self.cache[length]
        m, mid, i = self.month, self.mid, self.idx
        sig = self.sigma[i]
        b = tap_bounds(length)
        taps = np.stack([(mid[i - b[k]] - mid[i - b[k + 1]]) / (sig * np.sqrt(b[k + 1] - b[k]))
                         for k in range(K_TAPS)], 1)
        hi = maximum_filter1d(mid, length + 1, origin=length // 2)[i]
        lo = minimum_filter1d(mid, length + 1, origin=length // 2)[i]
        csum_mid = np.concatenate(([0.0], np.cumsum(mid)))
        mean = (csum_mid[i + 1] - csum_mid[i - length]) / (length + 1)
        move = mid[i] - mid[i - length]
        scale = sig * np.sqrt(length)
        pos = np.where(hi > lo, 2.0 * (mid[i] - lo) / np.maximum(hi - lo, 1e-9) - 1.0, 0.0)
        odd = np.column_stack([taps, pos, (mid[i] - mean) / scale])
        eff = np.abs(move) / np.maximum(self.csum[i] - self.csum[i - length], 1e-9)
        short = afc.ema(self.adm, max(5, length // 4))[i]
        long_ = afc.ema(self.adm, 4 * length)[i]
        spread = (m.ask - m.bid)[i]
        hour = (m.ts[i] % 86400) / 3600.0
        even = np.column_stack([eff, (hi - lo) / scale, np.log((short + 1e-4) / (long_ + 1e-4)),
                                np.log(spread / scale + 1e-3),
                                np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)])
        f = {"odd": odd, "even": even, "eff": eff, "dir": np.sign(move), "strength": np.abs(move) / scale,
             "pos": pos, "center": (hi + lo) / 2.0, "unit": scale}
        self.cache[length] = f
        return f

    def labels(self, rows: np.ndarray, length: int):
        """First passage of +/- BARRIER*sigma*sqrt(L) within L ticks (same session).

        Returns (+1/-1/0, tick when known, truncated-by-session-end flag).
        """
        mid, m = self.mid, self.month
        unit = BARRIER * self.features(length)["unit"]
        y = np.zeros(len(rows), int)
        known = np.zeros(len(rows), int)
        cut = np.zeros(len(rows), bool)
        for q, r in enumerate(rows.tolist()):
            i = int(self.idx[r])
            end = min(i + length, int(m.seg_end[i]))
            w = mid[i + 1:end + 1] - mid[i]
            up = np.argmax(w >= unit[r]) if np.any(w >= unit[r]) else len(w) + 1
            dn = np.argmax(w <= -unit[r]) if np.any(w <= -unit[r]) else len(w) + 1
            if up < dn:
                y[q], known[q] = 1, i + 1 + up
            elif dn < up:
                y[q], known[q] = -1, i + 1 + dn
            else:
                y[q], known[q], cut[q] = 0, end, end < i + length
        return y, known, cut


# ------------------------------------------------------------------ design matrices
def eligible(f: dict, model: str, rows: np.ndarray) -> np.ndarray:
    if model in ("cont", "rev"):
        return rows[f["strength"][rows] > STRONG]
    if model == "breakout":
        return rows[f["strength"][rows] < QUIET]
    return rows


def design(f: dict, model: str, rows: np.ndarray, sc: dict) -> np.ndarray:
    """Standardised inputs.  dir/breakout: odd only (mirror-symmetric, no bias)."""
    odd = f["odd"][rows] / sc["odd_std"]
    even = (f["even"][rows] - sc["even_mean"]) / sc["even_std"]
    if model in ("dir", "breakout"):
        eff = (f["eff"][rows] - sc["even_mean"][0]) / sc["even_std"][0]
        return np.hstack([odd, odd * eff[:, None]])
    if model in ("cont", "rev"):
        frame = odd * f["dir"][rows][:, None]                  # seen in the trend's direction
        return np.hstack([frame, even, np.ones((len(rows), 1))])
    return np.hstack([np.abs(odd), even, np.ones((len(rows), 1))])


def scaling(f: dict, rows: np.ndarray) -> dict:
    return {"odd_std": f["odd"][rows].std(0) + 1e-9,
            "even_mean": f["even"][rows].mean(0), "even_std": f["even"][rows].std(0) + 1e-9}


def training_set(prep: Prep, model: str, length: int, n: int, rng) -> tuple:
    f = prep.features(length)
    stop = prep.fit_stop
    rows = np.nonzero(prep.idx + length < stop)[0]             # labels must end inside fit
    rows = eligible(f, model, rows)
    if len(rows) > 3 * n:
        rows = np.sort(rng.choice(rows, 3 * n, replace=False))
    y, _known, cut = prep.labels(rows, length)
    keep = ~(cut & (y == 0))
    rows, y = rows[keep], y[keep]
    if model in ("dir", "breakout"):
        keep = y != 0
        rows, y = rows[keep], y[keep]
    if len(rows) > n:
        pick = np.sort(rng.choice(len(rows), n, replace=False))
        rows, y = rows[pick], y[pick]
    sc = scaling(f, np.nonzero(prep.idx < stop)[0])
    x = design(f, model, rows, sc)
    if model in ("dir", "breakout"):
        t = (y > 0).astype(float)
        x, t = np.vstack([x, -x]), np.concatenate([t, 1 - t])   # mirrored market: no drift bias
    elif model == "cont":
        t = (y == f["dir"][rows]).astype(float)
    elif model == "rev":
        t = (y == -f["dir"][rows]).astype(float)
    else:
        t = (y == 0).astype(float)
    return x, t, sc, len(rows)


def fit_logistic(x: np.ndarray, t: np.ndarray, bias: bool) -> np.ndarray:
    pen = np.ones(x.shape[1])
    if bias:
        pen[-1] = 0.0

    def cost(w):
        z = x @ w
        loss = np.mean(np.logaddexp(0.0, z) - t * z) + 0.5 * RIDGE * np.sum(pen * w * w)
        p = 1.0 / (1.0 + np.exp(-z))
        return loss, x.T @ (p - t) / len(t) + RIDGE * pen * w

    res = minimize(cost, np.zeros(x.shape[1]), jac=True, method="L-BFGS-B", options={"maxiter": 500})
    return res.x


# ------------------------------------------------------------------ scoring
def raw_score(model: str, x: np.ndarray, w: np.ndarray) -> np.ndarray:
    p = 1.0 / (1.0 + np.exp(-np.clip(x @ w, -40, 40)))
    return 2.0 * p - 1.0 if model in ("dir", "breakout") else p


def online_mu(length: int) -> float:
    return float(np.clip(STEP / (ONLINE_MEMORY * length), 1e-4, 1e-2))


def online_score(prep: Prep, model: str, length: int, x: np.ndarray, w0: np.ndarray,
                 rows: np.ndarray, mu: float) -> np.ndarray:
    """NLMS-style adaptation during the test, only with already known outcomes."""
    f = prep.features(length)
    y, known, cut = prep.labels(rows, length)
    if model in ("dir", "breakout"):
        t = np.where(y > 0, 1.0, 0.0)
        use = y != 0
    else:
        ref = f["dir"][rows]
        t = (y == ref) if model == "cont" else (y == -ref) if model == "rev" else (y == 0)
        t = t.astype(float)
        use = ~(cut & (y == 0))
    order = np.argsort(known, kind="stable")
    order = order[use[order]]
    w = w0.copy()
    out = np.zeros(len(rows))
    ticks = prep.idx[rows]
    ptr = 0
    norm = 1.0 + np.einsum("ij,ij->i", x, x)
    for q in range(len(rows)):
        while ptr < len(order) and known[order[ptr]] <= ticks[q]:
            k = order[ptr]
            p = 1.0 / (1.0 + np.exp(-max(-40.0, min(40.0, float(x[k] @ w)))))
            w += mu * (t[k] - p) * x[k] / norm[k] * len(w)
            ptr += 1
        out[q] = x[q] @ w
    p = 1.0 / (1.0 + np.exp(-np.clip(out, -40, 40)))
    return 2.0 * p - 1.0 if model in ("dir", "breakout") else p


def entries_from(prep: Prep, model: str, length: int, rows: np.ndarray, score: np.ndarray, thr: float):
    """Signal ticks and sides: the first candidate of every run above threshold."""
    f = prep.features(length)
    if model == "dir":
        side = np.where(score > thr, 1, np.where(score < -thr, -1, 0))
    elif model == "breakout":
        side = np.where(score > thr, 1, np.where(score < -thr, -1, 0)) * (f["strength"][rows] < QUIET)
    elif model in ("cont", "rev"):
        d = f["dir"][rows].astype(int)
        side = np.where((score > thr) & (f["strength"][rows] > STRONG), d if model == "cont" else -d, 0)
    else:
        pos = f["pos"][rows]
        side = np.where((score > thr) & (np.abs(pos) > EDGE), -np.sign(pos), 0).astype(int)
    prev = np.concatenate(([0], side[:-1]))
    new = (side != 0) & (side != prev)
    return prep.idx[rows][new], side[new].astype(int), rows[new]


def engine_exits(prep: Prep, model: str, length: int, sel_rows: np.ndarray, ent: np.ndarray, cfg: dict):
    f = prep.features(length)
    unit = f["unit"][sel_rows]
    sl = cfg["sl"] * unit
    if model == "range":                       # target = back to the window centre
        tp = np.abs(prep.mid[ent] - f["center"][sel_rows])
    else:
        tp = None if cfg["tp"] is None else cfg["tp"] * unit
    return sl, tp, cfg["hold"] * length


def run_engine(prep, model, length, rows, score, cfg, start=0, stop=None):
    ent, side, sel = entries_from(prep, model, length, rows, score, cfg["thr"])
    sl, tp, hold = engine_exits(prep, model, length, sel, ent, cfg)
    return afc.simulate(prep.month, ent, side, sl=sl, tp=tp, max_hold=hold, start=start, stop=stop)


def thresholds_of(prep, model, length, rows, score) -> dict:
    f = prep.features(length)
    s = np.abs(score) if model in ("dir", "breakout") else score
    mask = np.ones(len(rows), bool)
    if model in ("cont", "rev"):
        mask = f["strength"][rows] > STRONG
    elif model == "breakout":
        mask = f["strength"][rows] < QUIET
    elif model == "range":
        mask = np.abs(f["pos"][rows]) > EDGE
    if not mask.any():
        return {q: np.inf for q in Q_GRID}
    return {q: float(np.quantile(s[mask], q)) for q in Q_GRID}


def tune_engine(prep, model, length, rows, score) -> dict:
    """Best grid point by t-statistic on the fit period."""
    thr = thresholds_of(prep, model, length, rows, score)
    tps = (None,) if model == "range" else TP_GRID
    best = None
    for q, sl, tp, hold in itertools.product(Q_GRID, SL_GRID, tps, HOLD_GRID):
        cfg = {"q": q, "thr": thr[q] - 1e-12, "sl": sl, "tp": tp, "hold": hold}
        st = afc.stats(run_engine(prep, model, length, rows, score, cfg, stop=prep.fit_stop))
        if st["n"] >= MIN_TRADES and (best is None or st["t"] > best[0]):
            best = (st["t"], cfg)
    return best[1] if best else {"q": 0.95, "thr": thr[0.95], "sl": 1.0, "tp": None if model == "range" else 2.0, "hold": 1}


def day_table(trades: list[dict]) -> dict:
    out: dict[str, list] = {}
    for t in trades:
        key = afc.day_str(int(t["ts"] // 86400))
        row = out.setdefault(key, [0.0, 0.0, 0, 0])           # gross profit, gross loss, n, wins
        row[0] += max(t["pnl"], 0.0)
        row[1] += max(-t["pnl"], 0.0)
        row[2] += 1
        row[3] += int(t["pnl"] > 0)
    return {k: [round(v[0], 3), round(v[1], 3), v[2], v[3]] for k, v in out.items()}


def summarise(trades: list[dict]) -> dict:
    st = afc.stats(trades)
    st["long_share"] = round(float(np.mean([t["side"] > 0 for t in trades])), 3) if trades else 0.0
    st["days"] = day_table(trades)
    return st


def auc(score: np.ndarray, target: np.ndarray) -> float:
    """Area under the ROC curve (0.5 = no information)."""
    pos = int(target.sum())
    neg = len(target) - pos
    if pos == 0 or neg == 0:
        return 0.5
    order = np.argsort(score, kind="stable")
    rank = np.empty(len(score))
    rank[order] = np.arange(1, len(score) + 1)
    return float((rank[target > 0].sum() - pos * (pos + 1) / 2) / (pos * neg))


def prediction_sample(prep: Prep, model: str, length: int, score: np.ndarray, start: int, stop):
    """(score, truth) on non-overlapping windows of one unseen period."""
    f = prep.features(length)
    stop = len(prep.month) if stop is None else stop
    rows = np.arange(len(prep.idx))[::max(1, length // STEP)]
    rows = rows[(prep.idx[rows] >= start) & (prep.idx[rows] + length < stop)]
    rows = eligible(f, model, rows)
    y, _known, cut = prep.labels(rows, length)
    keep = ~(cut & (y == 0))
    if model in ("dir", "breakout"):
        keep = y != 0
    rows, y = rows[keep], y[keep]
    if model in ("dir", "breakout"):
        truth = y > 0
    elif model == "cont":
        truth = y == f["dir"][rows]
    elif model == "rev":
        truth = y == -f["dir"][rows]
    else:
        truth = y == 0
    return score[rows], truth.astype(float)


def random_control(parts: list, model: str, length: int, cfg: dict, real_pf: float,
                   reps: int = 40, seed: int = 5) -> dict:
    """Same rule, same exits, same number of long/short entries, but random times.

    cont/rev/range keep their trade rule (follow/fade/edge) on the eligible
    rows, so only the filter's choice of moment is replaced by chance.
    parts = [(prep, start, stop, entry_sides)]; results pooled over periods.
    """
    rng = np.random.default_rng(seed)
    pools = []
    for prep, start, stop, sides in parts:
        f = prep.features(length)
        stop = len(prep.month) if stop is None else stop
        rows = np.arange(len(prep.idx))
        rows = rows[(prep.idx[rows] >= start) & (prep.idx[rows] < stop)]
        rows = eligible(f, model, rows)
        if model == "range":
            rows = rows[np.abs(f["pos"][rows]) > EDGE]
        pools.append((prep, start, stop, np.asarray(sides), rows))
    pfs = []
    for _ in range(reps):
        gp = gl = 0.0
        for prep, start, stop, sides, rows in pools:
            if len(sides) == 0 or len(rows) == 0:
                continue
            f = prep.features(length)
            sel = np.sort(rng.choice(rows, size=min(len(sides), len(rows)), replace=False))
            if model in ("dir", "breakout"):
                side = rng.permutation(sides)[: len(sel)]
            elif model in ("cont", "rev"):
                d = f["dir"][sel].astype(int)
                side = d if model == "cont" else -d
            else:
                side = -np.sign(f["pos"][sel]).astype(int)
            ent = prep.idx[sel]
            sl, tp, hold = engine_exits(prep, model, length, sel, ent, cfg)
            for t in afc.simulate(prep.month, ent, side, sl=sl, tp=tp, max_hold=hold, start=start, stop=stop):
                gp += max(t["pnl"], 0.0)
                gl += max(-t["pnl"], 0.0)
        pfs.append(gp / gl if gl > 0 else 0.0)
    pfs = np.array(pfs)
    return {"median_pf": round(float(np.median(pfs)), 3), "p95_pf": round(float(np.percentile(pfs, 95)), 3),
            "p_value": round(float((np.sum(pfs >= real_pf) + 1) / (len(pfs) + 1)), 4)}


def periods_of(preps, train_key):
    """(label, month key, start tick, stop tick)"""
    out = [("fit", train_key, 0, preps[train_key].fit_stop),
           ("same_month_unseen", train_key, preps[train_key].fit_stop, None)]
    out += [(k, k, 0, None) for k in MONTHS if k != train_key]
    return out


def apply_saved(results: str, spec: str, months: list[str]) -> None:
    """Re-create one saved engine (deterministically) and trade it on whole months."""
    model, length, size, variant, train_key = spec.split(",")
    length, size = int(length), int(size)
    saved = json.loads(Path(results).read_text())
    rec = next((r for r in saved["results"] if (r["model"], r["L"], r["N"], r["variant"], r["train"])
                == (model, length, size, variant, train_key)), None)
    if rec is None:
        raise SystemExit(f"no saved engine {spec!r} in {results} (online engines exist only for the largest N)")
    prep = Prep(train_key)
    rng = np.random.default_rng([saved["config"]["seed"], length, size, MODELS.index(model),
                                 MONTHS.index(train_key)])
    x, t, sc, _ = training_set(prep, model, length, size, rng)
    w = fit_logistic(x, t, bias=model not in ("dir", "breakout"))
    for key in months:
        p = prep if key == train_key else Prep(key)
        rows = np.arange(len(p.idx))
        xx = design(p.features(length), model, rows, sc)
        score = raw_score(model, xx, w) if variant == "static" else online_score(
            p, model, length, xx, w, rows, online_mu(length))
        trades = run_engine(p, model, length, rows, score, rec["cfg"])
        print(key, afc.stats(trades), afc.daily(trades))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--models", nargs="*", default=list(MODELS))
    ap.add_argument("--lengths", nargs="*", type=int, default=list(LENGTHS))
    ap.add_argument("--sizes", nargs="*", type=int, default=list(SIZES))
    ap.add_argument("--train-months", nargs="*", default=TRAIN_MONTHS)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--out-json", default="docs/results/af_filter_engines.json")
    ap.add_argument("--apply", metavar="model,L,N,variant,train",
                    help="run one saved engine, e.g. rev,5000,5000,static,2026-11")
    ap.add_argument("--on", nargs="*", default=["2026-12"], help="months for --apply")
    args = ap.parse_args(argv)
    if args.apply:
        apply_saved(args.out_json, args.apply, args.on)
        return 0
    t0 = time.time()
    preps = {k: Prep(k) for k in MONTHS}
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    results = []
    for length in args.lengths:
        for train_key in args.train_months:
            prep = preps[train_key]
            fit_rows = np.arange(len(prep.idx))
            for model in args.models:
                for n in args.sizes:
                    t1 = time.time()
                    rng = np.random.default_rng([args.seed, length, n, MODELS.index(model),
                                                 MONTHS.index(train_key)])
                    x, t, sc, used = training_set(prep, model, length, n, rng)
                    w = fit_logistic(x, t, bias=model not in ("dir", "breakout"))
                    f = prep.features(length)
                    score = raw_score(model, design(f, model, fit_rows, sc), w)
                    cfg = tune_engine(prep, model, length, fit_rows, score)
                    variants = [("static", None)]
                    if n == max(args.sizes):
                        variants.append(("online", online_mu(length)))
                    for variant, mu in variants:
                        res, pooled, parts, pred = {}, [], [], []
                        scores = {}
                        for label, key, start, stop in periods_of(preps, train_key):
                            p = preps[key]
                            rows = np.arange(len(p.idx))
                            if key not in scores:
                                xx = design(p.features(length), model, rows, sc)
                                scores[key] = (raw_score(model, xx, w) if mu is None
                                               else online_score(p, model, length, xx, w, rows, mu))
                            s = scores[key]
                            trades = run_engine(p, model, length, rows, s, cfg, start=start, stop=stop)
                            res[label] = summarise(trades)
                            if label != "fit":
                                pooled += trades
                                parts.append((p, start, stop, [tr["side"] for tr in trades]))
                                pred.append(prediction_sample(p, model, length, s, start, stop))
                        ps = np.concatenate([a for a, _ in pred])
                        pt = np.concatenate([b for _, b in pred])
                        oos = afc.stats(pooled)
                        oos["pf_ci95"] = afc.pf_bootstrap(pooled)
                        oos["auc"] = round(auc(ps, pt), 4)
                        oos["auc_n"] = len(pt)
                        oos["random"] = random_control(parts, model, length, cfg, oos["pf"])
                        rec = {"model": model, "L": length, "N": n, "train": train_key, "variant": variant,
                               "samples_used": used, "base_rate": round(float(t.mean()), 3), "cfg": cfg,
                               "weights": [round(float(v), 4) for v in w], "periods": res, "oos": oos}
                        results.append(rec)
                        print(f"L={length:5d} N={n:5d} {model:8s} {variant:6s} train={train_key} "
                              f"fit: PF={res['fit']['pf']:.2f} n={res['fit']['n']} | " +
                              " ".join(f"{'same' if k == 'same_month_unseen' else k[-2:]}={v['pf']:.2f}({v['n']})"
                                       for k, v in res.items() if k != "fit") +
                              f" | unseen PF={oos['pf']:.2f} rnd={oos['random']['median_pf']:.2f}"
                              f" p={oos['random']['p_value']:.2f} AUC={oos['auc']:.3f} [{time.time() - t1:.0f}s]",
                              flush=True)
            Path(args.out_json).write_text(json.dumps({"results": results}))
    Path(args.out_json).write_text(json.dumps({"config": {
        "lengths": args.lengths, "sizes": args.sizes, "barrier": BARRIER, "strong": STRONG, "quiet": QUIET,
        "edge": EDGE, "fit_share": FIT_SHARE, "ridge": RIDGE, "online_memory": ONLINE_MEMORY, "seed": args.seed},
        "results": results}))
    print(f"[write] {args.out_json} total {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
