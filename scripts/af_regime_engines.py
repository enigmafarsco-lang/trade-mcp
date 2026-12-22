"""Regime engines: one optimised engine family per market-behaviour shape.

User proposal (2026-12-22): months are only the aggregate of days; the
behaviour differs by day / trend shape, not by month.  So build several
engines per behaviour shape -- bullish trend, bearish trend, sine-like
oscillation, noise/chop -- each modelled on a trailing window of ticks
(100..10000; W=1000 and W=10000 used here), each with its own PF cost on the samples of
its own shape, coefficients optimised per shape.  At runtime the router
reads the current shape from the last W ticks and only that shape's engines
may trade; if several engines fire at once, the highest-PF (train) engine
wins the position.

Design (staying inside the user's CFAR framework):
  * Causal multi-scale regime at tick t: 10000-tick efficiency ratio
    ER10=|net|/path decides the trend classes (ER10>=q75 -> BULL/BEAR by
    net10 sign); otherwise the 1000-tick shape decides (trend only if it
    agrees with the 10000-tick direction, else crossings>=q66 and
    amp>=median -> SINE, else NOISE).  ER/crossings/amp are the trailing-
    window features; quantile thresholds pooled over 2026.
  * Day shape (full day, for reporting/stratification only): same features
    over the whole day; ER>=q80 -> trend day, else sine/noise split.
  * Train/test split = alternate days within each day-shape class
    (chronological), so both halves cover the whole year and every shape.
  * Engine family = user's: MA1/MA2 cross, MA1-grad(4) direction, MA2-grad
    align/oppose gate, GS1/GS3/GS4 averaged-gradient-sum gates (sum over
    1000), exit at opposite cross; plus a `fade` option (trade against the
    cross gradient) for the sine/noise libraries.
  * Per regime: 20000 random candidates + mutants of the top 20, cost
    -log((GP+150)/(GL+150)) on train days with entries only in that regime;
    library = top 20 per regime (<=80 engines; --lib-per-regime): 10
    trend-following + 10 fade sub-family picks (filled across families if
    one is short), each ranked by worst chronological-quarter consistency
    over train days (score = worse quarter's smoothed PF; a quarter with
    <5 trades scores 0.5) with parameter diversity.  Router priority PF =
    that same worst-quarter PF.  The test evaluation also
    reports the router for the top K=1/4/10/20 engines per regime
    (descriptive scaling curve, not used for selection) and for family
    masks: the headline router trades only fade (counter-trend) engines
    in BEAR/SINE/NOISE and only trend engines in BULL -- trend family is
    kept solely where continuation is the point (BULL: the user's method
    wins in up-months and its worst-quarter consistency is the strongest
    cell), while fades are kept where mean reversion is the point (BEAR:
    the user's trend method structurally fails in down/chop months, cf.
    the bad-months audit; SINE/NOISE: fade cells have the best train
    worst-quarter consistency).  A pure-train mask and a fade-everywhere
    mask are reported alongside for comparison.
  * Router on test days: every library engine generates trades (entries
    only in its own regime); merging is chronological with one position;
    a conflicting later entry replaces the open one only if its train PF
    is higher (priority = winning PF, as requested).
  * Baseline on the same test days: the user's saved vc35 verbatim.

  .venv/bin/python scripts/af_regime_engines.py --out-json docs/results/af_regime_engines.json
"""
from __future__ import annotations

import argparse
import copy
import json
import pickle
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

MONTHS = [f"2026-{m:02d}" for m in range(1, 13)]
PICKLES = {m: f"/tmp/2026-{m[-2:]}-ticks.pkl" for m in MONTHS}
PICKLES["2026-09"] = "/tmp/sep_ticks.pkl"
PAIRS = [(700, 5000), (850, 5000), (850, 3500)]
GS1_LBS = (4, 20, 100, 200, 300)
GS1_ACC_LBS = (4, 200)
GS4_LBS = (20, 100, 300)
GS3_LBS = (100, 200, 300)
EXIT_LBS = (100, 200, 300)
W = 1000
REGIME_NAMES = {0: "BULL", 1: "BEAR", 2: "SINE", 3: "NOISE"}
MIN_TRAIN_TRADES = 60
VC35_SAVED = {"pair": [700, 5000], "align": True, "oppose": False, "fade": False,
              "exit_lb": 200,
              "gates": [{"chart": "GS4", "feat": "gs4_abs_100", "thr": 1500.0}]}


# ------------------------------------------------------------------ helpers
def load_month(path: str):
    rows = pickle.loads(Path(path).read_bytes())
    ts = np.array([float(t.ts) for t in rows])
    bid = np.array([float(t.bid) for t in rows])
    ask = np.array([float(t.ask) for t in rows])
    return ts, bid, ask


def ma(x: np.ndarray, p: int) -> np.ndarray:
    c = np.concatenate(([0.0], np.cumsum(x)))
    out = np.full(len(x), np.nan)
    out[p - 1:] = (c[p:] - c[:-p]) / p
    return out


def grad_sum_from_ma(m: np.ndarray, ma_p: int, lookback: int, avg_n: int = 4,
                     sum_p: int = 1000) -> np.ndarray:
    d = np.zeros(len(m))
    d[lookback:] = m[lookback:] - m[:-lookback]
    d = np.nan_to_num(d)
    c = np.concatenate(([0.0], np.cumsum(d)))
    ga = np.zeros(len(m))
    ga[avg_n - 1:] = (c[avg_n:] - c[:-avg_n]) / avg_n
    c2 = np.concatenate(([0.0], np.cumsum(ga)))
    gs = np.full(len(m), np.nan)
    gs[sum_p - 1:] = c2[sum_p:] - c2[:-sum_p]
    gs[:ma_p - 1 + lookback + avg_n - 1 + sum_p] = np.nan
    return gs


def acc_move(gs: np.ndarray) -> np.ndarray:
    out = np.full(len(gs), np.nan)
    ref: float | None = None
    refd = 0
    prev: float | None = None
    for i, v in enumerate(gs.tolist()):
        if np.isnan(v):
            continue
        if prev is not None and v != prev:
            d = 1 if v > prev else -1
            if refd != 0 and d != refd:
                ref = prev
            refd = d
        if ref is None:
            ref = v
        out[i] = abs(v - ref)
        prev = v
    return out


def pf_net(pnls) -> dict:
    p = np.array([float(x) for x in pnls], float)
    gp = float(p[p > 0].sum()) if len(p) else 0.0
    gl = float(-p[p < 0].sum()) if len(p) else 0.0
    return {"n": int(len(p)), "pf": round(gp / gl, 3) if gl > 0
            else ("infinite" if gp > 0 else 0.0),
            "net": round(float(p.sum()), 2) if len(p) else 0.0,
            "gp": round(gp, 2), "gl": round(gl, 2)}


# ------------------------------------------------------------------ regimes
def regime_features(p: np.ndarray, w: int = 1000) -> dict:
    """Trailing-w features per tick (valid from index w-1)."""
    n = len(p)
    cs = np.concatenate(([0.0], np.cumsum(p)))
    m_w = np.full(n, np.nan)
    if n >= w:
        m_w[w - 1:] = (cs[w:] - cs[:-w]) / w
    ad = np.concatenate(([0.0], np.abs(np.diff(p))))
    cad = np.concatenate(([0.0], np.cumsum(ad)))
    path = np.zeros(n)
    if n >= w:
        path[w - 1:] = cad[w:] - cad[:-w]
    net = np.zeros(n)
    if n > w:
        net[w:] = p[w:] - p[:-w]
    sq = np.concatenate(([0.0], np.cumsum(p * p)))
    mean = np.zeros(n)
    var = np.zeros(n)
    if n >= w:
        mean[w - 1:] = (cs[w:] - cs[:-w]) / w
        ex2 = (sq[w:] - sq[:-w]) / w
        var[w - 1:] = np.maximum(ex2 - mean[w - 1:] ** 2, 0.0)
    d = p - m_w
    s = np.sign(d)
    s[s == 0] = 1.0
    s[:w - 1] = 0.0
    ch = np.zeros(n)
    ch[1:] = (s[1:] != s[:-1]) & (s[:-1] != 0)
    cch = np.concatenate(([0.0], np.cumsum(ch)))
    cross = np.zeros(n)
    if n >= w:
        cross[w - 1:] = cch[w:] - cch[:-w]
    step = path / w
    std = np.sqrt(var)
    er = np.abs(net) / (path + 1e-12)
    amp = std / (step * np.sqrt(w) + 1e-12)
    valid = np.zeros(n, bool)
    valid[w:] = True
    return {"er": er, "net": net, "cross": cross, "amp": amp, "valid": valid}


def regime_codes(f1: dict, f10: dict, thr: dict) -> np.ndarray:
    """Multi-scale causal regime: 10000-tick trend first, else 1000-tick shape."""
    code = np.full(len(f1["er"]), -1, np.int8)
    v1, v10 = f1["valid"], f10["valid"]
    trend10 = v10 & (f10["er"] >= thr["er10_trend"])
    code[trend10 & (f10["net"] > 0)] = 0
    code[trend10 & (f10["net"] <= 0)] = 1
    rest = v1 & (code < 0)
    agree10 = v10 & (np.sign(f1["net"]) == np.sign(f10["net"]))
    trend1 = rest & (f1["er"] >= thr["er_trend"]) & (agree10 | ~v10)
    code[trend1 & (f1["net"] > 0)] = 0
    code[trend1 & (f1["net"] <= 0)] = 1
    rest = v1 & (code < 0)
    sine = rest & (f1["cross"] >= thr["cross_sine"]) & (f1["amp"] >= thr["amp_sine"])
    code[sine] = 2
    code[rest & ~sine] = 3
    return code


def day_shapes(ts: np.ndarray, mid: np.ndarray) -> list[dict]:
    day = (ts // 86400).astype(int)
    out = []
    for d in np.unique(day):
        ix = np.nonzero(day == d)[0]
        if len(ix) < 5000:
            continue
        p = mid[ix]
        n = len(p)
        net = float(p[-1] - p[0])
        path = float(np.abs(np.diff(p)).sum())
        er = abs(net) / path if path > 0 else 0.0
        s = np.sign(p - p.mean())
        nz = s[s != 0]
        crossings = int(np.count_nonzero(np.diff(nz) != 0)) if len(nz) > 2 else 0
        step = float(np.abs(np.diff(p)).mean())
        amp = float(p.std() / (step * np.sqrt(n))) if step > 0 else 0.0
        out.append({"day": int(d), "month": str(
            np.datetime64(int(d) * 86400, "s"))[:7], "n": int(n), "net": net,
            "er": er, "cross1k": crossings * 1000.0 / n, "amp": amp})
    return out


def classify_day(row: dict, thr: dict) -> str:
    if row["er"] >= thr["day_er"]:
        return "BULL" if row["net"] > 0 else "BEAR"
    if row["cross1k"] >= thr["day_cross"] and row["amp"] >= thr["day_amp"]:
        return "SINE"
    return "NOISE"


# ------------------------------------------------------------------ features
def month_features2(ts, bid, ask, ma1_p: int, ma2_p: int, codes: np.ndarray) -> dict:
    mid = (bid + ask) / 2.0
    n = len(mid)
    m1, m2 = ma(mid, ma1_p), ma(mid, ma2_p)
    s = np.nan_to_num(np.sign(m1 - m2))
    nz = np.nonzero(s != 0)[0]
    cross = (nz[np.nonzero(np.diff(s[nz]) != 0)[0] + 1]
             if len(nz) > 1 else np.array([], int))
    if len(cross) == 0:
        return {"cross": cross}
    day = (ts // 86400).astype(int)
    day_last = {}
    bounds = np.nonzero(np.diff(day) != 0)[0]
    starts = np.concatenate(([0], bounds + 1))
    ends = np.concatenate((bounds, [n - 1]))
    for st, en in zip(starts, ends, strict=False):
        day_last[int(day[st])] = int(en)
    nxt = np.concatenate((cross[1:], [n - 1]))
    same_day = day[nxt] == day[cross]
    exit_tick = np.where(same_day, nxt,
                         np.array([day_last[int(day[c])] for c in cross]))
    seg_long = (bid[exit_tick] - ask[cross]) * 10.0
    seg_short = (bid[cross] - ask[exit_tick]) * 10.0
    g1 = np.zeros(len(cross))
    ok = cross >= 4
    g1[ok] = np.sign(m1[cross[ok]] - m1[cross[ok] - 4])
    feats: dict[str, np.ndarray] = {}
    for lb in GS1_LBS:
        feats[f"gs1_abs_{lb}"] = np.abs(grad_sum_from_ma(m1, ma1_p, lb))[cross]
    for lb in GS1_ACC_LBS:
        feats[f"gs1_acc_{lb}"] = acc_move(grad_sum_from_ma(m1, ma1_p, lb))[cross]
    m20 = ma(mid, 20)
    for lb in GS4_LBS:
        feats[f"gs4_abs_{lb}"] = np.abs(grad_sum_from_ma(m20, 20, lb))[cross]
    m500 = ma(mid, 500)
    for lb in GS3_LBS:
        feats[f"gs3_abs_{lb}"] = np.abs(grad_sum_from_ma(m500, 500, lb))[cross]
    gx = {}
    for lb in EXIT_LBS:
        v = np.zeros(len(cross))
        okx = cross >= lb
        v[okx] = np.sign(m2[cross[okx]] - m2[cross[okx] - lb])
        gx[lb] = v
    return {"cross": cross, "seg_long": seg_long, "seg_short": seg_short, "g1": g1,
            "gx": gx, "feats": feats, "ts_cross": ts[cross],
            "exit_ts": ts[exit_tick], "day": day[cross],
            "regime": codes[cross].astype(int)}


def select_days(data: dict, day_set: set) -> dict:
    keep = np.array([d in day_set for d in data["day"]])
    out = {"seg_long": data["seg_long"][keep], "seg_short": data["seg_short"][keep],
           "g1": data["g1"][keep], "ts_cross": data["ts_cross"][keep],
           "exit_ts": data["exit_ts"][keep], "day": data["day"][keep],
           "regime": data["regime"][keep],
           "gx": {lb: v[keep] for lb, v in data["gx"].items()},
           "feats": {k: v[keep] for k, v in data["feats"].items()}}
    return out


def concat_parts(parts: list[dict]) -> dict:
    if not parts:
        return None
    out = {"seg_long": np.concatenate([p["seg_long"] for p in parts]),
           "seg_short": np.concatenate([p["seg_short"] for p in parts]),
           "g1": np.concatenate([p["g1"] for p in parts]),
           "ts_cross": np.concatenate([p["ts_cross"] for p in parts]),
           "exit_ts": np.concatenate([p["exit_ts"] for p in parts]),
           "day": np.concatenate([p["day"] for p in parts]),
           "regime": np.concatenate([p["regime"] for p in parts]),
           "gx": {lb: np.concatenate([p["gx"][lb] for p in parts]) for lb in EXIT_LBS},
           "feats": {k: np.concatenate([p["feats"][k] for p in parts])
                     for k in parts[0]["feats"]}}
    return out


# ------------------------------------------------------------------ walk
def walk_trades(data: dict, cand: dict, regime_only: int | None = None):
    """Trades as (entry_ts, exit_ts, pnl, entry_regime) on a prepared slice."""
    segL, segS, g1 = data["seg_long"], data["seg_short"], data["g1"]
    gx = data["gx"][cand["exit_lb"]]
    gates = [(data["feats"][g["feat"]], g["thr"]) for g in cand["gates"]]
    fade = cand.get("fade", False)
    regime = data["regime"]
    trades = []
    open_side = 0
    open_k = -1
    for k in range(len(g1)):
        if open_side == 1:
            trades.append((float(data["ts_cross"][open_k]),
                           float(data["exit_ts"][open_k]),
                           float(segL[open_k]), int(regime[open_k])))
            open_side = 0
        elif open_side == -1:
            trades.append((float(data["ts_cross"][open_k]),
                           float(data["exit_ts"][open_k]),
                           float(segS[open_k]), int(regime[open_k])))
            open_side = 0
        if g1[k] == 0:
            continue
        side = -int(g1[k]) if fade else int(g1[k])
        if regime_only is not None and int(regime[k]) != regime_only:
            continue
        if cand["align"] and gx[k] != side:
            continue
        if cand["oppose"] and (gx[k] == 0 or gx[k] == -side):
            continue
        blocked = False
        for arr, thr in gates:
            v = arr[k]
            if np.isnan(v) or v < thr:
                blocked = True
                break
        if blocked:
            continue
        open_side = side
        open_k = k
    if open_side == 1:
        trades.append((float(data["ts_cross"][open_k]),
                       float(data["exit_ts"][open_k]),
                       float(segL[open_k]), int(regime[open_k])))
    elif open_side == -1:
        trades.append((float(data["ts_cross"][open_k]),
                       float(data["exit_ts"][open_k]),
                       float(segS[open_k]), int(regime[open_k])))
    return trades


def regime_score(pnls: list[float]) -> float:
    st = pf_net(pnls)
    if st["n"] == 0:
        return -1e9
    pf_s = (st["gp"] + 150.0) / (st["gl"] + 150.0)
    penalty = 0.5 * max(0.0, (MIN_TRAIN_TRADES - st["n"]) / MIN_TRAIN_TRADES)
    return float(np.log(pf_s) - penalty)


# ------------------------------------------------------------------ search
def quantile_tables(data_by_pair: dict, regime: int) -> dict:
    tables = {}
    for pair, data in data_by_pair.items():
        mask = data["regime"] == regime
        tables[pair] = {}
        for feat, arr in data["feats"].items():
            v = arr[mask & np.isfinite(arr)]
            tables[pair][feat] = {q: float(np.quantile(v, q)) for q in
                                  (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.98, 0.99)} \
                if len(v) else {}
    return tables


def sample_candidate(rng, pair, tables, regime_name: str) -> dict:
    def thr_for(feat: str) -> float:
        qtab = tables[pair][feat]
        q = 0.5 + 0.49 * float(rng.random()) ** 0.7
        qs = sorted(qtab)
        for a, b in zip(qs[:-1], qs[1:], strict=False):
            if a <= q <= b:
                f = (q - a) / max(b - a, 1e-12)
                return qtab[a] * (1 - f) + qtab[b] * f
        return qtab[qs[-1]]

    gates = []
    if rng.random() < 0.75:
        lb = int(rng.choice(GS1_LBS))
        acc = bool(rng.random() < 0.4) and lb in GS1_ACC_LBS
        feat = f"gs1_acc_{lb}" if acc else f"gs1_abs_{lb}"
        gates.append({"chart": "GS1", "feat": feat, "thr": round(thr_for(feat), 3)})
    if rng.random() < 0.9:
        lb = int(rng.choice(GS4_LBS))
        feat = f"gs4_abs_{lb}"
        gates.append({"chart": "GS4", "feat": feat, "thr": round(thr_for(feat), 3)})
    if rng.random() < 0.5:
        lb = int(rng.choice(GS3_LBS))
        feat = f"gs3_abs_{lb}"
        gates.append({"chart": "GS3", "feat": feat, "thr": round(thr_for(feat), 3)})
    align = bool(rng.random() < 0.5)
    oppose = bool(rng.random() < 0.2) and not align
    fade_p = 0.5 if regime_name in ("SINE", "NOISE") else 0.12
    fade = bool(rng.random() < fade_p)
    return {"pair": list(pair), "align": align, "oppose": oppose, "fade": fade,
            "exit_lb": int(rng.choice(EXIT_LBS)), "gates": gates}


def mutate(rng, cand: dict) -> dict:
    c = copy.deepcopy(cand)
    for g in c["gates"]:
        r = rng.random()
        if r < 0.12:
            g["thr"] = float("inf")
        elif r < 0.45:
            g["thr"] = round(g["thr"] * float(np.exp(rng.normal(0, 0.3))), 3)
    c["gates"] = [g for g in c["gates"] if np.isfinite(g["thr"])]
    if rng.random() < 0.2:
        c["align"] = not c["align"]
        if c["align"]:
            c["oppose"] = False
    if rng.random() < 0.12:
        c["fade"] = not c.get("fade", False)
    if rng.random() < 0.15:
        c["exit_lb"] = int(rng.choice(EXIT_LBS))
    return c


def param_close(a: dict, b: dict) -> bool:
    if list(a["pair"]) != list(b["pair"]) or a.get("fade", False) != b.get("fade", False):
        return False
    if a["align"] != b["align"] or a["oppose"] != b["oppose"]:
        return False
    if (a["align"] or a["oppose"]) and a["exit_lb"] != b["exit_lb"]:
        return False
    ga = {g["chart"]: (g["feat"], g["thr"]) for g in a["gates"]}
    gb = {g["chart"]: (g["feat"], g["thr"]) for g in b["gates"]}
    if set(ga) != set(gb):
        return False
    for chart in ga:
        if ga[chart][0] != gb[chart][0]:
            return False
        ratio = max(ga[chart][1], 1e-9) / max(gb[chart][1], 1e-9)
        if not (0.75 <= ratio <= 1.34):
            return False
    return True


def merge_router(events: list[dict]) -> list[dict]:
    """One position; conflict resolved in favour of the higher train PF."""
    ev = sorted(events, key=lambda e: (e["entry_ts"], -e["train_pf"]))
    accepted: list[dict] = []
    open_ev: dict | None = None
    for e in ev:
        if open_ev is None or e["entry_ts"] >= open_ev["exit_ts"]:
            if open_ev is not None:
                accepted.append(open_ev)
            open_ev = e
        elif e["train_pf"] > open_ev["train_pf"]:
            open_ev = e
    if open_ev is not None:
        accepted.append(open_ev)
    return accepted


def month_of(ts: float) -> str:
    return str(np.datetime64(int(ts), "s"))[:7]


def stats_of(trades: list[dict]) -> dict:
    return pf_net([t["pnl"] for t in trades])


# ------------------------------------------------------------------ main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--candidates-per-regime", type=int, default=20000)
    ap.add_argument("--mutants-per-top", type=int, default=300)
    ap.add_argument("--lib-per-regime", type=int, default=20)
    ap.add_argument("--pool-per-regime", type=int, default=800)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--out-json", default="docs/results/af_regime_engines.json")
    args = ap.parse_args(argv)
    t0 = time.time()
    rng = np.random.default_rng(args.seed)

    # pass 1: causal-regime feature quantiles + day shapes
    print("[pass1] regime quantiles + day shapes ...", flush=True)
    samp = {"er": [], "cross": [], "amp": [], "er10": []}
    days: list[dict] = []
    for m in MONTHS:
        ts, bid, ask = load_month(PICKLES[m])
        mid = (bid + ask) / 2.0
        rf = regime_features(mid)
        v = rf["valid"]
        idx = np.nonzero(v)[0][::997]
        for k in ("er", "cross", "amp"):
            samp[k].append(rf[k][idx])
        rf10 = regime_features(mid, 10000)
        idx10 = np.nonzero(rf10["valid"])[0][::4999]
        samp["er10"].append(rf10["er"][idx10])
        days.extend(day_shapes(ts, mid))
        del ts, bid, ask, mid, rf, rf10
        print(f"  {m} [{time.time() - t0:.0f}s]", flush=True)
    thr = {"er10_trend": float(np.quantile(np.concatenate(samp["er10"]), 0.75)),
           "er_trend": float(np.quantile(np.concatenate(samp["er"]), 0.75)),
           "cross_sine": float(np.quantile(np.concatenate(samp["cross"]), 0.66)),
           "amp_sine": float(np.quantile(np.concatenate(samp["amp"]), 0.50)),
           "day_er": float(np.quantile([d["er"] for d in days], 0.80)),
           "day_cross": float(np.quantile([d["cross1k"] for d in days], 0.75)),
           "day_amp": float(np.quantile([d["amp"] for d in days], 0.50))}
    for d in days:
        d["shape"] = classify_day(d, thr)
    from collections import Counter
    day_counts = Counter(d["shape"] for d in days)
    print(f"[thresholds] {thr} day_counts={dict(day_counts)}", flush=True)

    # stratified day split: alternate chronologically within each day shape
    train_days: set[int] = set()
    test_days: set[int] = set()
    by_shape: dict[str, list[int]] = {}
    for d in days:
        by_shape.setdefault(d["shape"], []).append(d["day"])
    for _shape, dlist in by_shape.items():
        for i, dnum in enumerate(sorted(dlist)):
            (train_days if i % 2 == 0 else test_days).add(dnum)
    print(f"[split] train_days={len(train_days)} test_days={len(test_days)}", flush=True)

    # pass 2: cross features per pair (with regime codes)
    print("[pass2] pair features ...", flush=True)
    per_pair_train: dict = {}
    per_pair_test: dict = {}
    pair_choices = PAIRS
    pair_w = [0.4, 0.4, 0.2]
    for pair in PAIRS:
        train_parts, test_parts = [], []
        for m in MONTHS:
            ts, bid, ask = load_month(PICKLES[m])
            mid = (bid + ask) / 2.0
            codes = regime_codes(regime_features(mid),
                                 regime_features(mid, 10000), thr)
            mf = month_features2(ts, bid, ask, pair[0], pair[1], codes)
            if len(mf.get("cross", [])):
                train_parts.append(select_days(mf, train_days))
                test_parts.append(select_days(mf, test_days))
            del ts, bid, ask, mid, codes, mf
        per_pair_train[pair] = concat_parts(train_parts)
        per_pair_test[pair] = concat_parts(test_parts)
        print(f"  pair {pair}: train crosses={len(per_pair_train[pair]['g1'])} "
              f"test crosses={len(per_pair_test[pair]['g1'])} [{time.time() - t0:.0f}s]",
              flush=True)
        if pair == PAIRS[0]:
            from collections import Counter as _Counter
            print(f"  regime codes at train crosses: "
                  f"{dict(_Counter(per_pair_train[pair]['regime'].tolist()))}", flush=True)

    def trades_on(data_by_pair, cand, regime_only):
        data = data_by_pair[tuple(cand["pair"])]
        return walk_trades(data, cand, regime_only=regime_only)

    def pf_on(data_by_pair, cand, regime_only):
        return pf_net([t[2] for t in trades_on(data_by_pair, cand, regime_only)])

    # per-regime search
    library: list[dict] = []
    for regime_code, regime_name in REGIME_NAMES.items():
        tables = quantile_tables(per_pair_train, regime_code)
        print(f"[search {regime_name}] ...", flush=True)
        scored: list[tuple[float, dict]] = [(regime_score(
            [t[2] for t in trades_on(per_pair_train, VC35_SAVED, regime_code)]),
            copy.deepcopy(VC35_SAVED))]
        for _it in range(args.candidates_per_regime):
            pair = pair_choices[int(rng.choice(len(pair_choices), p=pair_w))]
            if not tables[pair]["gs4_abs_100"]:
                continue
            cand = sample_candidate(rng, pair, tables, regime_name)
            tr = trades_on(per_pair_train, cand, regime_code)
            scored.append((regime_score([t[2] for t in tr]), cand))
            if (_it + 1) % 5000 == 0:
                print(f"  {regime_name} stage1 {_it + 1} [{time.time() - t0:.0f}s]",
                      flush=True)
        scored.sort(key=lambda x: -x[0])
        for _s, cand in scored[:20]:
            for _ in range(args.mutants_per_top):
                mc = mutate(rng, cand)
                tr = trades_on(per_pair_train, mc, regime_code)
                scored.append((regime_score([t[2] for t in tr]), mc))
        scored.sort(key=lambda x: -x[0])
        # library selection: worst chronological-quarter consistency over
        # train days, separately for trend-following and fade sub-families
        train_day_list = sorted(train_days)
        quarter_of = {dnum: min(3, i * 4 // len(train_day_list))
                      for i, dnum in enumerate(train_day_list)}

        def _smoothed(st):
            return (st["gp"] + 150.0) / (st["gl"] + 150.0)

        def consistency(tr_trades, quarter_of=quarter_of):
            quarters = []
            for q in range(4):
                sub = [t[2] for t in tr_trades
                       if quarter_of.get(int(t[0] // 86400), 0) == q]
                quarters.append(pf_net(sub))
            cons = min(_smoothed(st) if st["n"] >= 5 else 0.5 for st in quarters)
            return cons, quarters

        pools: dict[bool, list] = {False: [], True: []}
        seen = set()
        for score, cand in scored:
            key = json.dumps(cand, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            fade = bool(cand.get("fade", False))
            if len(pools[fade]) >= 400:
                continue
            tr_trades = trades_on(per_pair_train, cand, regime_code)
            tr_stats = pf_net([t[2] for t in tr_trades])
            if tr_stats["n"] < 40:
                continue
            cons, quarters = consistency(tr_trades)
            pools[fade].append({"cand": cand, "score": float(score),
                                "train": tr_stats, "quarters": quarters,
                                "cons_pf": round(float(cons), 4)})
            if len(pools[False]) >= 400 and len(pools[True]) >= 400:
                break
        for fade in pools:
            pools[fade].sort(key=lambda e: (-e["cons_pf"], -e["score"]))
        print(f"  {regime_name} pools: trend={len(pools[False])} "
              f"fade={len(pools[True])} best-cons trend="
              f"{pools[False][0]['cons_pf'] if pools[False] else None} fade="
              f"{pools[True][0]['cons_pf'] if pools[True] else None}", flush=True)
        picked: list[dict] = []
        picked_cands: list[dict] = []

        def _take(entries, quota, picked=picked, picked_cands=picked_cands):
            got = 0
            for entry in entries:
                if got >= quota:
                    break
                if any(param_close(entry["cand"], pc) for pc in picked_cands):
                    continue
                picked.append(entry)
                picked_cands.append(entry["cand"])
                got += 1

        half_lib = args.lib_per_regime // 2
        _take(pools[False], half_lib)
        _take(pools[True], args.lib_per_regime - half_lib)
        if len(picked) < args.lib_per_regime:
            rest = sorted(pools[False] + pools[True],
                          key=lambda e: (-e["cons_pf"], -e["score"]))
            _take(rest, args.lib_per_regime - len(picked))
        picked.sort(key=lambda e: (-e["cons_pf"], -e["score"]))
        for entry in picked:
            cand = entry["cand"]
            te_stats = pf_on(per_pair_test, cand, regime_code)
            library.append({"regime": regime_name, "regime_code": regime_code,
                            "family": "fade" if cand.get("fade") else "trend",
                            "cand": cand, "train": entry["train"],
                            "train_quarters": entry["quarters"],
                            "priority_pf": entry["cons_pf"],
                            "test_standalone": te_stats,
                            "train_score": round(entry["score"], 4)})
        for eng in library:
            if eng["regime"] == regime_name:
                print(f"  {regime_name} engine: train={eng['train']} "
                      f"test={eng['test_standalone']} cand={json.dumps(eng['cand'])}",
                      flush=True)
        print(f"  [{regime_name} done {time.time() - t0:.0f}s]", flush=True)

    # router on test days (+ train days for context)
    def run_router(data_by_pair, engines):
        events = []
        for eng in engines:
            train_pf_v = float(eng.get("priority_pf") or
                               (eng["train"]["gp"] + 150.0) / (eng["train"]["gl"] + 150.0))
            for entry_ts, exit_ts, pnl, _reg in trades_on(
                    data_by_pair, eng["cand"], eng["regime_code"]):
                events.append({"entry_ts": entry_ts, "exit_ts": exit_ts, "pnl": pnl,
                               "regime": eng["regime"], "train_pf": train_pf_v,
                               "engine_pair": eng["cand"]["pair"]})
        accepted = merge_router(events)
        return events, accepted

    def engines_top_k(k: int):
        out = []
        for name in REGIME_NAMES.values():
            out.extend([e for e in library if e["regime"] == name][:k])
        return out

    router_by_k = {}
    for k in (1, 4, 10, 20):
        if k > args.lib_per_regime:
            continue
        ev_k, acc_k = run_router(per_pair_test, engines_top_k(k))
        router_by_k[str(k)] = {
            "accepted": stats_of(acc_k), "raw_events": len(ev_k),
            "per_regime": {name: stats_of([t for t in acc_k if t["regime"] == name])
                           for name in REGIME_NAMES.values()}}
        print(f"[router K={k}/regime] {router_by_k[str(k)]['accepted']}", flush=True)
    def mask_lib(mask: dict):
        return [e for e in library
                if e["family"] in mask.get(e["regime"], {"trend", "fade"})]

    MASKS = {
        "headline BULL:t BEAR:f SINE:f NOISE:f":
            {"BULL": {"trend"}, "BEAR": {"fade"}, "SINE": {"fade"},
             "NOISE": {"fade"}},
        "train_best BULL:t BEAR:t SINE:f NOISE:f":
            {"BULL": {"trend"}, "BEAR": {"trend"}, "SINE": {"fade"},
             "NOISE": {"fade"}},
        "fade_everywhere": {n: {"fade"} for n in REGIME_NAMES.values()},
    }
    router_masks = {}
    for label, mask in MASKS.items():
        mlib = mask_lib(mask)
        ev_m, acc_m = run_router(per_pair_test, mlib)
        _, acc_m_train = run_router(per_pair_train, mlib)
        m_reg = {name: stats_of([t for t in acc_m if t["regime"] == name])
                 for name in REGIME_NAMES.values()}
        m_month = {}
        for m in MONTHS:
            sub = [t for t in acc_m if month_of(t["entry_ts"]) == m]
            if sub:
                m_month[m] = stats_of(sub)
        m_sd = [t for t in acc_m if month_of(t["entry_ts"]) >= "2026-09"]
        router_masks[label] = {
            "engines": len(mlib), "raw_events": len(ev_m),
            "accepted": stats_of(acc_m), "per_regime": m_reg,
            "per_month": m_month, "sep_dec_subset": stats_of(m_sd),
            "train_insample": stats_of(acc_m_train)}
        print(f"[mask {label}] engines={len(mlib)} "
              f"acc={router_masks[label]['accepted']} "
              f"per_regime={m_reg}", flush=True)

    raw_events, accepted = run_router(per_pair_test, library)
    _, accepted_train = run_router(per_pair_train, library)
    sep_dec = [t for t in accepted if month_of(t["entry_ts"]) >= "2026-09"]
    per_regime = {}
    for name in REGIME_NAMES.values():
        sub = [t for t in accepted if t["regime"] == name]
        per_regime[name] = stats_of(sub)
    per_month = {}
    for m in MONTHS:
        sub = [t for t in accepted if month_of(t["entry_ts"]) == m]
        if sub:
            per_month[m] = stats_of(sub)

    # baseline: saved vc35, no regime restriction, same test days
    base_trades = trades_on(per_pair_test, VC35_SAVED, None)
    base_stats = pf_net([t[2] for t in base_trades])
    base_sep_dec = pf_net([t[2] for t in base_trades
                            if month_of(t[0]) >= "2026-09"])
    base_train = pf_on(per_pair_train, VC35_SAVED, None)
    print(f"[router test] raw_events={len(raw_events)} accepted={stats_of(accepted)}",
          flush=True)
    print(f"[router per-regime] {per_regime}", flush=True)
    print(f"[baseline vc35 test-days] {base_stats} | Sep-Dec {base_sep_dec}", flush=True)

    out = {"config": {"window_ticks": W, "thresholds": thr,
                      "day_shape_counts": dict(day_counts),
                      "train_days": len(train_days), "test_days": len(test_days),
                      "split": "alternate days within each day-shape class",
                      "cost": "per-regime -log((GP+150)/(GL+150)) - 0.5*max(0,(60-n)/60) "
                              "on train-day entries in that causal regime",
                      "router": "entries only in engine's regime; one position; "
                                "conflicts won by higher priority PF (worse-half "
                                "smoothed PF on train-day halves)",
                      "candidates_per_regime": args.candidates_per_regime,
                      "lib_per_regime": args.lib_per_regime,
                      "pool_per_regime": args.pool_per_regime,
                      "seed": args.seed},
           "library": library,
           "router_test": {"raw_events": len(raw_events), "accepted": stats_of(accepted),
                           "per_regime": per_regime, "per_month": per_month,
                           "sep_dec_subset": stats_of(sep_dec)},
           "router_by_k": router_by_k,
           "router_masks": router_masks,
           "router_train_insample": stats_of(accepted_train),
           "baseline_vc35_saved": {"test_days": base_stats, "sep_dec": base_sep_dec,
                                   "train_days": base_train},
           "day_shapes": days}
    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(f"[write] {args.out_json} total {time.time() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

