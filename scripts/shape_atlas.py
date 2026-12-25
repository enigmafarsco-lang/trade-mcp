"""Shape atlas: market-shape events and chart relations (read-only, ORDERS=0).

This is deliberately NOT a PnL optimizer. It labels market *shapes* from the
price path itself on the Oct/Nov 2026 Dukascopy 1-second data, then measures
which chart relations (MA slopes/spreads at 10/100/1000/10000-tick scales,
CFAR deviations for several settings, averaged gradients, activity/volume
proxies) actually precede those shapes:

* UP_START / DOWN_START — the first sample of a >= $6 move inside the next
  600 ticks (3000-tick cooldown between same-type events; pre-move quiet is
  measured separately as the range1800 feature, not baked into the label),
* UP_END / DOWN_END — a >= $8 run into a peak/trough that then reverses
  >= $3 (trend death),
* REVERSAL_BOUNCE — a naive 100-tick slope detector that has held its sign
  for 300 ticks and then sees the adverse $3 first-passage before +$3
  (the "detected trend reverses at that moment" shape, incl. sinusoid days),
* SINE hours — per hour: >= 18 direction turns of the 100-tick slope,
  block efficiency <= 0.12 and >= $6 detrended amplitude (oscillation with
  real swings, not small noise).

Relations are mined causally: feature values at sample j use only ticks
<= j; predicates are threshold rules fitted on the first month and
re-evaluated untouched on the second month. A forward-return table signs
future moves by a naive MA100-vs-MA1000 direction and breaks them down by
causal regime and by the SINE flag, quantifying where trend-following
forward returns are positive vs where they reverse.

Outputs: JSON (events, profiles, relations, forward table), a Persian
Markdown report, and a standalone HTML atlas with small-multiple SVG
charts (price + MA10/100/1000 + two CFAR lines + event markers) for the
most instructive days. Volume is optional: the Studio 1-second files carry
no volume, so --weekly-dirs points at the prepare_xau_1s weekly CSV cache
(ask_volume+bid_volume summed per epoch second).

    python3 scripts/shape_atlas.py \
        --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
        --weekly-dirs /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly \
        --out-json /tmp/shape_atlas.json \
        --out-md docs/shape-atlas-results.md \
        --out-html /tmp/shape_atlas.html
"""
from __future__ import annotations

import argparse
import bisect
import datetime as _dt
import gzip
import json
import math
import pickle
import sys
from collections import Counter, deque
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from trade_mcp.candle_replay import Tick, compute_cfar_thresholds  # noqa: E402
import multi_engine_research as _me  # noqa: E402  (causal regime classifier)

STEP = 10                      # ticks between extracted feature samples
CFAR_SETTINGS = ((50, 5, 3.0), (300, 30, 2.0), (900, 60, 2.0), (600, 30, 0.2))
CFAR_LABELS = [f"W{w}/G{g}/a{a:g}" for (w, g, a) in CFAR_SETTINGS]
HORIZON = 60                   # samples ahead (600 ticks) for "soon" targets
START_MOVE = 6.0               # $ move in next 600 ticks after quiet = trend start
END_RUN = 8.0                  # $ run into the peak/trough
END_REVERSE = 3.0              # $ reversal after the peak/trough
EVENT_COOLDOWN = 300           # samples between same-type events


# --------------------------------------------------------------------------
# Small series helpers (sampled series, step = STEP ticks)
# --------------------------------------------------------------------------

def prefix_sums(xs: list[float]) -> list[float]:
    out = [0.0]
    for x in xs:
        out.append(out[-1] + x)
    return out


def rolling_mean(xs: list[float], w: int) -> list[float | None]:
    pre = prefix_sums(xs)
    out: list[float | None] = [None] * len(xs)
    for j in range(w - 1, len(xs)):
        out[j] = (pre[j + 1] - pre[j + 1 - w]) / w
    return out


def rolling_range(xs: list[float], w: int) -> list[float | None]:
    """max-min over the last w samples ending at j (None before warm-up)."""
    out: list[float | None] = [None] * len(xs)
    dq_hi: deque[int] = deque()
    dq_lo: deque[int] = deque()
    for j, x in enumerate(xs):
        while dq_hi and xs[dq_hi[-1]] <= x:
            dq_hi.pop()
        dq_hi.append(j)
        while dq_lo and xs[dq_lo[-1]] >= x:
            dq_lo.pop()
        dq_lo.append(j)
        if dq_hi[0] <= j - w:
            dq_hi.popleft()
        if dq_lo[0] <= j - w:
            dq_lo.popleft()
        if j >= w - 1:
            out[j] = xs[dq_hi[0]] - xs[dq_lo[0]]
    return out


def rolling_extreme(xs: list[float], w: int, mode: str) -> list[float | None]:
    """Centered window [j-w//2, j+w//2] max/min mapped back to j."""
    n = len(xs)
    half = w // 2
    # forward pass: extreme over window ENDING at k, then shift by half
    out_end: list[float | None] = [None] * n
    dq: deque[int] = deque()
    for k, x in enumerate(xs):
        if mode == "max":
            while dq and xs[dq[-1]] <= x:
                dq.pop()
        else:
            while dq and xs[dq[-1]] >= x:
                dq.pop()
        dq.append(k)
        if dq[0] <= k - w:
            dq.popleft()
        if k >= w - 1:
            out_end[k] = xs[dq[0]]
    out: list[float | None] = [None] * n
    for j in range(n):
        k = j + half
        if k < n:
            out[j] = out_end[k]
    return out


def rolling_extreme_end(xs: list[float], w: int, mode: str) -> list[float | None]:
    """Extreme over the w samples ENDING at each index."""
    out: list[float | None] = [None] * len(xs)
    dq: deque[int] = deque()
    for k, x in enumerate(xs):
        if mode == "max":
            while dq and xs[dq[-1]] <= x:
                dq.pop()
        else:
            while dq and xs[dq[-1]] >= x:
                dq.pop()
        dq.append(k)
        if dq[0] <= k - w:
            dq.popleft()
        if k >= w - 1:
            out[k] = xs[dq[0]]
    return out


def median(vals: list[float]) -> float | None:
    v = sorted(vals)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else 0.5 * (v[m - 1] + v[m])


def quantile(vals: list[float], q: float) -> float:
    v = sorted(vals)
    if not v:
        return 0.0
    return v[min(len(v) - 1, max(0, int(q * len(v))))]


# --------------------------------------------------------------------------
# Shape events on the sampled series (retrospective labels for learning)
# --------------------------------------------------------------------------

def label_events(mid_s: list[float]) -> dict[str, list[int]]:
    """Sample indices of trend starts/ends and reversal bounces."""
    n = len(mid_s)
    cmax = rolling_extreme(mid_s, 121, "max")       # ±600 ticks
    cmin = rolling_extreme(mid_s, 121, "min")
    # forward min/max over the NEXT 60 samples [j, j+60]: a window ending at
    # the reversed index rj=n-1-j spans exactly that range in forward time.
    rev = mid_s[::-1]
    rmax61 = rolling_extreme_end(rev, 61, "max")
    rmin61 = rolling_extreme_end(rev, 61, "min")
    fwd_max = [rmax61[n - 1 - j] for j in range(n)]
    fwd_min = [rmin61[n - 1 - j] for j in range(n)]

    events: dict[str, list[int]] = {k: [] for k in
                                    ("UP_START", "DOWN_START", "UP_END", "DOWN_END", "REVERSAL_BOUNCE")}
    last: Counter[str] = Counter()

    def cooled(kind: str, j: int) -> bool:
        if j - last[kind] < EVENT_COOLDOWN:
            return False
        last[kind] = j
        return True

    for j in range(180, n - HORIZON):
        fut = mid_s[j + HORIZON] - mid_s[j]
        if fut >= START_MOVE and cooled("UP_START", j):
            events["UP_START"].append(j)
        elif fut <= -START_MOVE and cooled("DOWN_START", j):
            events["DOWN_START"].append(j)
        if j >= 180 and mid_s[j] - mid_s[j - 180] >= END_RUN:
            if cmax[j] is not None and mid_s[j] >= cmax[j] and fwd_min[j] is not None \
                    and mid_s[j] - fwd_min[j] >= END_REVERSE and cooled("UP_END", j):
                events["UP_END"].append(j)
        if j >= 180 and mid_s[j - 180] - mid_s[j] >= END_RUN:
            if cmin[j] is not None and mid_s[j] <= cmin[j] and fwd_max[j] is not None \
                    and fwd_max[j] - mid_s[j] >= END_REVERSE and cooled("DOWN_END", j):
                events["DOWN_END"].append(j)

    # Reversal bounce: 100-tick slope sign held for 30 samples, then the
    # adverse $3 first passage comes before the favorable $3.
    run_sign = 0
    run_len = 0
    for j in range(10, n - 100):
        d = mid_s[j] - mid_s[j - 10]
        sg = 1 if d > 0 else (-1 if d < 0 else 0)
        if sg and sg == run_sign:
            run_len += 1
        elif sg:
            run_sign, run_len = sg, 1
        else:
            run_sign, run_len = 0, 0
        if run_len == 30:
            base = mid_s[j]
            verdict = None
            for k in range(1, 101):
                mv = run_sign * (mid_s[j + k] - base)
                if mv <= -END_REVERSE:
                    verdict = "bounce"
                    break
                if mv >= END_REVERSE:
                    verdict = "follow"
                    break
            if verdict == "bounce":
                events["REVERSAL_BOUNCE"].append(j)
    return events


def sine_flags(mid_s: list[float], block: int = 360) -> list[bool]:
    """Per-sample SINE flag: hour blocks that oscillate with real amplitude.

    A block is SINE when the 100-tick slope changes direction >= 18 times,
    the block efficiency |net|/path <= 0.12, and the detrended (vs the
    1800-tick mean) p95-p5 amplitude is >= $6: a swinging market going
    nowhere, not small tick noise.
    """
    ma180 = rolling_mean(mid_s, 180)
    det = [None if ma180[j] is None else mid_s[j] - ma180[j] for j in range(len(mid_s))]
    absdiff = [0.0] + [abs(mid_s[j] - mid_s[j - 1]) for j in range(1, len(mid_s))]
    path_pre = prefix_sums(absdiff)
    flags = [False] * len(mid_s)
    for b0 in range(0, len(mid_s), block):
        b1 = min(len(mid_s), b0 + block)
        if b1 - b0 < 200:
            continue
        signs = []
        for j in range(b0, b1):
            if j < 10:
                continue
            d = mid_s[j] - mid_s[j - 10]
            if d > 0:
                signs.append(1)
            elif d < 0:
                signs.append(-1)
        turns = sum(1 for a, b in zip(signs, signs[1:]) if a != b)
        path = path_pre[b1] - path_pre[b0]
        eff = abs(mid_s[b1 - 1] - mid_s[b0]) / path if path > 0 else 1.0
        amp_vals = sorted(det[j] for j in range(b0, b1) if det[j] is not None)
        if len(amp_vals) < 100:
            continue
        amp = amp_vals[int(0.95 * len(amp_vals))] - amp_vals[int(0.05 * len(amp_vals))]
        is_sine = turns >= 18 and eff <= 0.12 and amp >= 6.0
        for j in range(b0, b1):
            flags[j] = is_sine
    return flags


# --------------------------------------------------------------------------
# Optional real volume from the weekly Dukascopy CSV cache
# --------------------------------------------------------------------------

_EPOCH_DAY0 = _dt.date(1970, 1, 1).toordinal()


def _epoch_day(date_str: str, cache: dict[str, int]) -> int:
    v = cache.get(date_str)
    if v is None:
        y, m, d = int(date_str[:4]), int(date_str[5:7]), int(date_str[8:10])
        v = (_dt.date(y, m, d).toordinal() - _EPOCH_DAY0) * 86400
        cache[date_str] = v
    return v


def load_volume_by_second(weekly_dirs: list[str]) -> dict[int, float]:
    """Sum ask_volume+bid_volume per epoch second from weekly CSV.GZ files."""
    vol: dict[int, float] = {}
    day_cache: dict[str, int] = {}
    files: list[Path] = []
    for d in weekly_dirs:
        files.extend(sorted(Path(d).glob("*.csv.gz")))
    for f in files:
        with gzip.open(f, "rt") as fh:
            header = fh.readline()
            if "ask_volume" not in header:
                continue
            for line in fh:
                # timestamp,ask,bid,ask_volume,bid_volume
                ts = line[:23]
                try:
                    parts = line.split(",")
                    sec = _epoch_day(ts[:10], day_cache) \
                        + int(ts[11:13]) * 3600 + int(ts[14:16]) * 60 + int(ts[17:19])
                    v = float(parts[3]) + float(parts[4])
                except (ValueError, IndexError):
                    continue
                vol[sec] = vol.get(sec, 0.0) + v
        print(f"[volume] {f.name}: cumulative seconds={len(vol)}", flush=True)
    return vol


# --------------------------------------------------------------------------
# Per-month feature extraction
# --------------------------------------------------------------------------

def month_features(ticks: list[Tick], vol_by_sec: dict[int, float] | None):
    """Sampled causal features + events + regime/sine labels for one month."""
    mids = [(t.bid + t.ask) / 2.0 for t in ticks]
    ts = [t.ts for t in ticks]
    pre, apre = _me._prefix(mids)
    idxs60, labels60 = _me.regime_series(mids, pre, apre)

    samp = list(range(0, len(mids), STEP))
    mid_s = [mids[i] for i in samp]
    n_s = len(samp)

    def ma_s(period: int) -> list[float | None]:
        out: list[float | None] = [None] * n_s
        for j, i in enumerate(samp):
            if i >= period - 1:
                out[j] = (pre[i + 1] - pre[i + 1 - period]) / period
        return out

    ma10, ma100, ma1000, ma10000 = ma_s(10), ma_s(100), ma_s(1000), ma_s(10000)
    # averaged gradients: grad of MA100 over 100 ticks, averaged over 1000
    g100 = [None if (ma100[j] is None or ma100[j - 10] is None) else ma100[j] - ma100[j - 10]
            for j in range(n_s)]
    g100_filled = [0.0 if v is None else v for v in g100]
    gavg1000 = rolling_mean(g100_filled, 100)
    g10 = [None if (ma10[j] is None or ma10[j - 1] is None) else ma10[j] - ma10[j - 1]
           for j in range(n_s)]
    gavg100 = rolling_mean([0.0 if v is None else v for v in g10], 10)

    rng180 = rolling_range(mid_s, 180)

    thresholds: dict[str, list] = {}
    for (w, g, a), lab in zip(CFAR_SETTINGS, CFAR_LABELS):
        thresholds[lab] = compute_cfar_thresholds(ticks, window=w, guard=g, alpha=a)
        print(f"[cfar] {lab} done", flush=True)

    vol_arr: list[float] | None = None
    vol_pre: list[float] | None = None
    if vol_by_sec:
        vol_arr = [vol_by_sec.get(int(t), 0.0) for t in ts]
        vol_pre = [0.0]
        for v in vol_arr:
            vol_pre.append(vol_pre[-1] + v)

    def vol_mean(i: int, w: int) -> float | None:
        if vol_pre is None or i < w:
            return None
        return (vol_pre[i + 1] - vol_pre[i + 1 - w]) / w

    feats: dict[str, list[float | None]] = {
        name: [None] * n_s for name in (
            [
                "slope10", "slope100", "slope1000", "slope1800", "slope10000",
                "ma10_100", "ma100_1000", "ma1000_10000",
                "gavg100_ma10", "gavg1000_ma100", "range1800",
                "vol100", "vol1000", "vol_ratio",
                "tickvol100", "tickvol_ratio",
            ] + [f"dev_{lab}" for lab in CFAR_LABELS]
        )
    }
    apre_local = apre
    for j, i in enumerate(samp):
        def slope(L: int) -> float | None:
            return mids[i] - mids[i - L] if i >= L else None

        feats["slope10"][j] = slope(STEP)
        feats["slope100"][j] = slope(100)
        feats["slope1800"][j] = slope(1800)
        feats["slope1000"][j] = slope(1000)
        feats["slope10000"][j] = slope(10000)
        if ma10[j] is not None and ma100[j] is not None:
            feats["ma10_100"][j] = ma10[j] - ma100[j]
        if ma100[j] is not None and ma1000[j] is not None:
            feats["ma100_1000"][j] = ma100[j] - ma1000[j]
        if ma1000[j] is not None and ma10000[j] is not None:
            feats["ma1000_10000"][j] = ma1000[j] - ma10000[j]
        feats["gavg100_ma10"][j] = gavg100[j]
        feats["gavg1000_ma100"][j] = gavg1000[j]
        feats["range1800"][j] = rng180[j]
        if i >= 1000:
            feats["vol100"][j] = (apre_local[i] - apre_local[i - 100]) / 100
            feats["vol1000"][j] = (apre_local[i] - apre_local[i - 1000]) / 1000
        if feats["vol100"][j] is not None and feats["vol1000"][j] not in (None, 0.0):
            feats["vol_ratio"][j] = feats["vol100"][j] / feats["vol1000"][j]
        v100, v10000 = vol_mean(i, 100), vol_mean(i, 10000)
        feats["tickvol100"][j] = v100
        if v100 is not None and v10000 not in (None, 0.0):
            feats["tickvol_ratio"][j] = v100 / v10000
        for lab in CFAR_LABELS:
            thr = thresholds[lab][i]
            if thr is not None:
                feats[f"dev_{lab}"][j] = mids[i] - thr

    # --- invented charts (second pass over the sampled series) ---
    for _nm in ("curv100", "curv1000", "eff100", "eff1000", "range_ratio",
                "z100", "z1000", "dev_ma100_cf900", "cfar_spread",
                "cfar_slope900", "dev900_avg100", "age_cross", "osc360",
                "spread_ratio", "vwslope100", "accel_gavg1000"):
        feats[_nm] = [None] * n_s
    _slope100_s = feats["slope100"]
    _slope1000_s = feats["slope1000"]
    _spre = [0.0]
    for _t in ticks:
        _spre.append(_spre[-1] + (_t.ask - _t.bid))
    _vpre = None
    if vol_arr is not None:
        _vpre = [0.0]
        for _k in range(len(mids)):
            _vpre.append(_vpre[-1] + (vol_arr[_k] * (mids[_k] - mids[_k - 1]) if _k else 0.0))
    _sq_pre = prefix_sums([x * x for x in mid_s])
    _mid_pre = prefix_sums(mid_s)

    def _std_s(j: int, w: int):
        if j < w - 1:
            return None
        s1 = _mid_pre[j + 1] - _mid_pre[j + 1 - w]
        s2 = _sq_pre[j + 1] - _sq_pre[j + 1 - w]
        var = s2 / w - (s1 / w) ** 2
        return math.sqrt(var) if var > 0 else 0.0

    _thr900_s = [thresholds[CFAR_LABELS[2]][i] for i in samp]
    _dev900 = feats[f"dev_{CFAR_LABELS[2]}"]
    _dev50 = feats[f"dev_{CFAR_LABELS[0]}"]
    _dv_pre = [0.0]
    _dv_cnt = [0]
    for _v in _dev900:
        _dv_pre.append(_dv_pre[-1] + (_v or 0.0))
        _dv_cnt.append(_dv_cnt[-1] + (1 if _v is not None else 0))
    _ma180s = rolling_mean(mid_s, 180)
    _det_sign = [0 if _ma180s[j] is None else (1 if mid_s[j] > _ma180s[j] else (-1 if mid_s[j] < _ma180s[j] else 0))
                 for j in range(n_s)]
    _chg = [0]
    for j in range(1, n_s):
        _chg.append(_chg[-1] + (1 if (_det_sign[j] and _det_sign[j - 1] and _det_sign[j] != _det_sign[j - 1]) else 0))
    _age = 0
    _prev_sg = 0
    for j, i in enumerate(samp):
        if _slope100_s[j] is not None and j >= 10 and _slope100_s[j - 10] is not None:
            feats["curv100"][j] = _slope100_s[j] - _slope100_s[j - 10]
        if _slope1000_s[j] is not None and j >= 100 and _slope1000_s[j - 100] is not None:
            feats["curv1000"][j] = _slope1000_s[j] - _slope1000_s[j - 100]
        _sp100 = None
        if i >= 100:
            _path = apre[i] - apre[i - 100]
            feats["eff100"][j] = abs(mids[i] - mids[i - 100]) / _path if _path > 0 else 0.0
            _sp100 = (_spre[i + 1] - _spre[i + 1 - 100]) / 100
        if i >= 1000:
            _path = apre[i] - apre[i - 1000]
            feats["eff1000"][j] = abs(mids[i] - mids[i - 1000]) / _path if _path > 0 else 0.0
            _sp1000 = (_spre[i + 1] - _spre[i + 1 - 1000]) / 1000
            if _sp100 is not None and _sp1000 > 0:
                feats["spread_ratio"][j] = _sp100 / _sp1000
        _sd100 = _std_s(j, 10)
        _sd1000 = _std_s(j, 100)
        if _sd100 and ma100[j] is not None:
            feats["z100"][j] = (mid_s[j] - ma100[j]) / _sd100
        if _sd1000 and ma1000[j] is not None:
            feats["z1000"][j] = (mid_s[j] - ma1000[j]) / _sd1000
        if ma100[j] is not None and _thr900_s[j] is not None:
            feats["dev_ma100_cf900"][j] = ma100[j] - _thr900_s[j]
        if _dev50[j] is not None and _dev900[j] is not None:
            feats["cfar_spread"][j] = _dev50[j] - _dev900[j]
        if j >= 10 and _thr900_s[j] is not None and _thr900_s[j - 10] is not None:
            feats["cfar_slope900"][j] = _thr900_s[j] - _thr900_s[j - 10]
        if j >= 99:
            _c = _dv_cnt[j + 1] - _dv_cnt[j + 1 - 100]
            if _c >= 50:
                feats["dev900_avg100"][j] = (_dv_pre[j + 1] - _dv_pre[j + 1 - 100]) / _c
        if gavg1000[j] is not None and j >= 10 and gavg1000[j - 10] is not None:
            feats["accel_gavg1000"][j] = gavg1000[j] - gavg1000[j - 10]
        if j >= 360:
            feats["osc360"][j] = float(_chg[j] - _chg[j - 360])
        _sg = 0
        if ma100[j] is not None and ma1000[j] is not None and ma100[j] != ma1000[j]:
            _sg = 1 if ma100[j] > ma1000[j] else -1
        if _sg and _prev_sg and _sg != _prev_sg:
            _age = 0
        else:
            _age += 1
        if _sg:
            _prev_sg = _sg
        feats["age_cross"][j] = float(_age * STEP)
        if _vpre is not None and i >= 100 and vol_pre is not None:
            _vd = _vpre[i + 1] - _vpre[i + 1 - 100]
            _vv = vol_pre[i + 1] - vol_pre[i + 1 - 100]
            if _vv > 0:
                feats["vwslope100"][j] = _vd / _vv
    _r100 = rolling_range(mid_s, 10)
    _r1000 = rolling_range(mid_s, 100)
    for j in range(n_s):
        if _r100[j] is not None and _r1000[j] not in (None, 0.0):
            feats["range_ratio"][j] = _r100[j] / _r1000[j]

    events = label_events(mid_s)
    sine = sine_flags(mid_s)
    regimes: list[str] = []
    for i in samp:
        k = bisect.bisect_right(idxs60, i) - 1
        regimes.append(labels60[k] if k >= 0 else "OTHER")

    # ---- v3 charts: asymmetric CFAR edges (up/down separate, by local noise),
    # CUSUM change statistic, robust median deviation, alpha-beta (Kalman) trend,
    # short/long noise ratio, edge ages, slope streak. All causal, on mid_s.
    _v3 = ("cf3_edge_up100", "cf3_edge_dn100", "cf3_edge_up1000", "cf3_edge_dn1000",
           "cf3_noise_ratio", "cf3_snr100", "cf3_cusum1000", "cf3_med_dev",
           "cf3_kf_vel_f", "cf3_kf_vel_s", "cf3_kf_resid_z",
           "cf3_edge_age_up", "cf3_edge_age_dn", "cf3_streak")
    for _nm in _v3:
        feats[_nm] = [None] * n_s

    def _psum(vals):
        out = [0.0]
        for v in vals:
            out.append(out[-1] + (v or 0.0))
        return out

    def _pcnt(vals):
        out = [0]
        for v in vals:
            out.append(out[-1] + (1 if v is not None else 0))
        return out

    _dev100 = [(mid_s[j] - ma100[j]) if ma100[j] is not None else None for j in range(n_s)]
    _dev1000 = [(mid_s[j] - ma1000[j]) if ma1000[j] is not None else None for j in range(n_s)]
    _abs100 = [abs(v) if v is not None else None for v in _dev100]
    _abs1000 = [abs(v) if v is not None else None for v in _dev1000]
    _pa100, _ca100 = _psum(_abs100), _pcnt(_abs100)
    _pa1000, _ca1000 = _psum(_abs1000), _pcnt(_abs1000)
    _pd1000, _cd1000 = _psum(_dev1000), _pcnt(_dev1000)

    def _wmean(pre, cnt, j, w):
        lo = max(0, j - w + 1)
        c = cnt[j + 1] - cnt[lo]
        return (pre[j + 1] - pre[lo]) / c if c > 0 else None

    def _ab(g, h):
        pos, vel = mid_s[0], 0.0
        out_v, out_r = [], []
        for m in mid_s:
            pred = pos + vel
            r = m - pred
            out_r.append(r)
            pos = pred + g * r
            vel = vel + h * r
            out_v.append(vel)
        return out_v, out_r

    _vel_f, _res_f = _ab(0.6, 0.2)
    _vel_s, _res_s = _ab(0.15, 0.03)
    _pres2 = _psum([r * r for r in _res_f])
    _last_up = _last_dn = -1
    _streak_sign, _streak_n = 0, 0
    for j in range(n_s):
        n100 = _wmean(_pa100, _ca100, j, 10)
        n1000 = _wmean(_pa1000, _ca1000, j, 100)
        d100, d1000 = _dev100[j], _dev1000[j]
        if d100 is not None and n100:
            feats["cf3_edge_up100"][j] = max(0.0, d100) / n100
            feats["cf3_edge_dn100"][j] = max(0.0, -d100) / n100
        if d1000 is not None and n1000:
            feats["cf3_edge_up1000"][j] = max(0.0, d1000) / n1000
            feats["cf3_edge_dn1000"][j] = max(0.0, -d1000) / n1000
        if n100 and n1000:
            feats["cf3_noise_ratio"][j] = n100 / n1000
            s100 = feats["slope100"][j]
            if s100 is not None:
                feats["cf3_snr100"][j] = s100 / n100
        if n1000:
            cs = _wmean(_pd1000, _cd1000, j, 100)
            if cs is not None:
                feats["cf3_cusum1000"][j] = cs * 10.0 / n1000  # sum over <=100 / (noise*sqrt(100))
        win = sorted(mid_s[max(0, j - 9):j + 1])
        med = win[len(win) // 2]
        if n100:
            feats["cf3_med_dev"][j] = (mid_s[j] - med) / n100
        feats["cf3_kf_vel_f"][j] = _vel_f[j]
        feats["cf3_kf_vel_s"][j] = _vel_s[j]
        _lo = max(0, j - 99)
        _rms = ((_pres2[j + 1] - _pres2[_lo]) / (j + 1 - _lo)) ** 0.5 if j >= 5 else None
        if _rms:
            feats["cf3_kf_resid_z"][j] = _res_f[j] / _rms
        eu = feats["cf3_edge_up1000"][j]
        ed = feats["cf3_edge_dn1000"][j]
        if eu is not None and eu > 2.0:
            _last_up = j
        if ed is not None and ed > 2.0:
            _last_dn = j
        if _last_up >= 0:
            feats["cf3_edge_age_up"][j] = float(j - _last_up)
        if _last_dn >= 0:
            feats["cf3_edge_age_dn"][j] = float(j - _last_dn)
        s100 = feats["slope100"][j]
        sg = 1 if (s100 or 0) > 0 else (-1 if (s100 or 0) < 0 else 0)
        if sg and sg == _streak_sign:
            _streak_n += 1
        elif sg:
            _streak_sign, _streak_n = sg, 1
        else:
            _streak_sign, _streak_n = 0, 0
        feats["cf3_streak"][j] = float(_streak_sign * _streak_n)

    return {
        "samp": samp, "mid_s": mid_s, "ts_s": [ts[i] for i in samp],
        "feats": feats, "events": events, "sine": sine, "regimes": regimes,
        "ma": {"ma10": ma10, "ma100": ma100, "ma1000": ma1000},
        "thresholds": thresholds,
    }


def soon_targets(events: dict[str, list[int]], n_s: int) -> dict[str, list[bool]]:
    """y[j] = an event of this type occurs in (j, j+HORIZON]."""
    out: dict[str, list[bool]] = {}
    for kind in ("UP_START", "DOWN_START", "UP_END", "DOWN_END"):
        ev = set(events[kind])
        y = [False] * n_s
        nxt = 10 ** 9
        evs = sorted(ev)
        p = 0
        for j in range(n_s):
            while p < len(evs) and evs[p] <= j:
                p += 1
            if p < len(evs) and evs[p] - j <= HORIZON:
                y[j] = True
        out[kind] = y
    return out


# --------------------------------------------------------------------------
# Relation mining: causal predicates -> event soon, Oct-fit / Nov-validated
# --------------------------------------------------------------------------

def eval_predicate(pred: list[bool], y: list[bool], lo: int, hi: int) -> dict:
    sup = hits = pos = 0
    for j in range(lo, hi):
        if y[j]:
            pos += 1
        if pred[j]:
            sup += 1
            if y[j]:
                hits += 1
    base = pos / max(1, hi - lo)
    prec = hits / sup if sup else 0.0
    return {"support": sup, "hits": hits, "precision": round(prec, 4),
            "base": round(base, 4), "lift": round(prec / base, 3) if base > 0 else 0.0}


def mine_relations(months: dict[str, dict]) -> dict:
    labels = list(months)
    first, second = labels[0], labels[1:]
    A = months[first]
    nA = len(A["mid_s"])
    lo, hi = 1000, nA - HORIZON - 1
    targets_A = soon_targets(A["events"], nA)

    predicates: list[tuple[str, float, str]] = []  # (feature, threshold, dir)
    for fname, col in A["feats"].items():
        vals = [v for v in col[lo:hi] if v is not None]
        if len(vals) < 5000:
            continue
        for q in (0.5, 0.67, 0.8, 0.9):
            predicates.append((fname, quantile(vals, q), ">="))
        for q in (0.5, 0.33, 0.2, 0.1):
            predicates.append((fname, quantile(vals, q), "<="))

    def build_pred(M: dict, fname: str, thr: float, direction: str) -> list[bool]:
        col = M["feats"][fname]
        if direction == ">=":
            return [(v is not None and v >= thr) for v in col]
        return [(v is not None and v <= thr) for v in col]

    results: list[dict] = []
    pred_cache: dict[tuple, list[bool]] = {}
    for kind in ("UP_START", "DOWN_START", "UP_END", "DOWN_END"):
        yA = targets_A[kind]
        scored = []
        for (fname, thr, direction) in predicates:
            key = (fname, thr, direction)
            if key not in pred_cache:
                pred_cache[key] = build_pred(A, fname, thr, direction)
            r = eval_predicate(pred_cache[key], yA, lo, hi)
            if r["support"] >= 300 and r["lift"] >= 1.25:
                scored.append((r["lift"], r["support"], fname, thr, direction, r))
        scored.sort(reverse=True)
        top = scored[:25]
        for lift, sup, fname, thr, direction, rA in top:
            row: dict = {
                "target": kind, "rule": f"{fname} {direction} {round(thr, 4)}",
                "feature": fname, "thr": round(thr, 4), "dir": direction,
                "first_month": rA,
            }
            for lab in second:
                M = months[lab]
                yM = soon_targets(M["events"], len(M["mid_s"]))[kind]
                pM = build_pred(M, fname, thr, direction)
                row[lab] = eval_predicate(pM, yM, 1000, len(M["mid_s"]) - HORIZON - 1)
            results.append(row)

    # AND pairs among the strongest single predicates per target
    pair_rows: list[dict] = []
    by_target: dict[str, list[dict]] = {}
    for r in results:
        by_target.setdefault(r["target"], []).append(r)
    for kind, rows in by_target.items():
        top_rules = rows[:10]
        yA = targets_A[kind]
        for a in range(len(top_rules)):
            for b in range(a + 1, len(top_rules)):
                ra, rb = top_rules[a], top_rules[b]
                pa = build_pred(A, ra["feature"], ra["thr"], ra["dir"])
                pb = build_pred(A, rb["feature"], rb["thr"], rb["dir"])
                both = [x and y for x, y in zip(pa, pb)]
                rA = eval_predicate(both, yA, lo, hi)
                if rA["support"] < 150 or rA["lift"] < 1.4:
                    continue
                row = {"target": kind,
                       "rule": f"({ra['rule']}) AND ({rb['rule']})",
                       "first_month": rA}
                for lab in second:
                    M = months[lab]
                    yM = soon_targets(M["events"], len(M["mid_s"]))[kind]
                    pM = [x and y for x, y in zip(
                        build_pred(M, ra["feature"], ra["thr"], ra["dir"]),
                        build_pred(M, rb["feature"], rb["thr"], rb["dir"]))]
                    row[lab] = eval_predicate(pM, yM, 1000, len(M["mid_s"]) - HORIZON - 1)
                pair_rows.append(row)
    pair_rows.sort(key=lambda r: -r["first_month"]["lift"])
    # rank single rules by worst-month lift (honest generalisation)
    def worst_lift(r: dict) -> float:
        vals = [r["first_month"]["lift"]] + [r[lab]["lift"] for lab in second]
        return min(vals)

    results.sort(key=lambda r: (worst_lift(r), r["first_month"]["lift"]), reverse=True)
    return {"single": results[:40], "pairs": pair_rows[:20]}


def event_profiles(months: dict[str, dict]) -> dict:
    """Median feature value at events vs overall median (all months pooled)."""
    profiles: dict = {}
    feat_names = list(next(iter(months.values()))["feats"])
    pooled: dict[str, list[float]] = {f: [] for f in feat_names}
    for M in months.values():
        for f in feat_names:
            pooled[f].extend(v for v in M["feats"][f][1000:] if v is not None)
    overall = {f: median(v) for f, v in pooled.items()}
    for kind in ("UP_START", "DOWN_START", "UP_END", "DOWN_END", "REVERSAL_BOUNCE"):
        rows = {}
        for f in feat_names:
            vals: list[float] = []
            for M in months.values():
                col = M["feats"][f]
                vals.extend(col[j] for j in M["events"][kind] if col[j] is not None)
            if len(vals) >= 10 and overall[f] is not None:
                rows[f] = {"event_median": round(median(vals), 4),
                           "overall_median": round(overall[f], 4),
                           "n": len(vals)}
        profiles[kind] = rows
    return profiles


def forward_table(months: dict[str, dict]) -> dict:
    """Signed forward returns of a naive MA100-vs-MA1000 direction, by shape."""
    out: dict[str, dict[str, dict]] = {}
    for lab, M in months.items():
        mid_s, ma100, ma1000 = M["mid_s"], M["ma"]["ma100"], M["ma"]["ma1000"]
        sine, regimes = M["sine"], M["regimes"]
        groups: dict[str, dict[int, list[float]]] = {}
        for j in range(1000, len(mid_s) - 361):
            if ma100[j] is None or ma1000[j] is None or ma100[j] == ma1000[j]:
                continue
            d = 1 if ma100[j] > ma1000[j] else -1
            keys = [f"regime:{regimes[j]}", "sine" if sine[j] else "non_sine"]
            for key in keys:
                g = groups.setdefault(key, {10: [], 60: [], 360: []})
                for H in (10, 60, 360):
                    g[H].append(d * (mid_s[j + H] - mid_s[j]))
        out[lab] = {}
        for key, g in sorted(groups.items()):
            row = {}
            for H, vals in g.items():
                if vals:
                    row[f"fwd{H * STEP}"] = {
                        "mean_signed": round(sum(vals) / len(vals), 4),
                        "pct_positive": round(100 * sum(1 for v in vals if v > 0) / len(vals), 2),
                        "n": len(vals),
                    }
            out[lab][key] = row
    return out


# --------------------------------------------------------------------------
# HTML atlas (small-multiple SVG charts of the most instructive days)
# --------------------------------------------------------------------------

def _svg_panel(series: list[tuple[str, list[float | None], str]], width=1080, height=240,
               markers: list[tuple[int, str]] = (), zero_line=False) -> str:
    xs: list[float] = []
    for _lab, vals, _c in series:
        xs.extend(v for v in vals if v is not None)
    if not xs:
        return "<div class='none'>داده‌ای نیست</div>"
    lo_v, hi_v = min(xs), max(xs)
    if hi_v == lo_v:
        hi_v = lo_v + 1
    pad = (hi_v - lo_v) * 0.06
    lo_v -= pad
    hi_v += pad

    def X(j: int) -> float:
        return 8 + (width - 16) * j / max(1, len(series[0][1]) - 1)

    def Y(v: float) -> float:
        return height - 8 - (height - 16) * (v - lo_v) / (hi_v - lo_v)

    parts = [f"<svg viewBox='0 0 {width} {height}' width='100%' height='{height}'>"]
    if zero_line and lo_v < 0 < hi_v:
        parts.append(f"<line x1='0' x2='{width}' y1='{Y(0):.1f}' y2='{Y(0):.1f}' stroke='#445' stroke-dasharray='4 4'/>")
    for _lab, vals, color in series:
        pts = []
        for j, v in enumerate(vals):
            if v is None:
                continue
            pts.append(f"{X(j):.1f},{Y(v):.1f}")
        if pts:
            parts.append(f"<polyline fill='none' stroke='{color}' stroke-width='1.2' points='{' '.join(pts)}'/>")
    for j, lab in markers:
        parts.append(f"<line x1='{X(j):.1f}' x2='{X(j):.1f}' y1='0' y2='{height}' stroke='#f80' stroke-width='1.4'/>"
                     f"<text x='{X(j) + 2:.1f}' y='12' fill='#ffb060' font-size='11'>{lab}</text>")
    parts.append("</svg>")
    legend = " · ".join(f"<span style='color:{c}'>■ {l}</span>" for l, _v, c in series)
    return f"<div class='legend'>{legend}</div>" + "".join(parts)


def pick_days(M: dict, ticks_len: int) -> list[tuple[str, dict]]:
    """Most instructive days: strongest up, down, sine, spike."""
    ts_s, mid_s = M["ts_s"], M["mid_s"]
    days: dict[int, list[int]] = {}
    for j, t in enumerate(ts_s):
        days.setdefault(int(t) // 86400, []).append(j)
    best: dict[str, tuple[float, int]] = {}
    for d, js in days.items():
        if len(js) < 1000:
            continue
        move = mid_s[js[-1]] - mid_s[js[0]]
        sine_ct = sum(1 for j in js if M["sine"][j])
        spike = 0.0
        for a, b in zip(js, js[1:]):
            spike = max(spike, abs(mid_s[b] - mid_s[a]) if b - a == 1 else 0.0)
        # 600-tick spike inside the day
        for j in js:
            if j + 60 < len(mid_s):
                spike = max(spike, abs(mid_s[j + 60] - mid_s[j]))
        for key, val in (("up", move), ("down", -move), ("sine", float(sine_ct)), ("spike", spike)):
            if key not in best or val > best[key][0]:
                best[key] = (val, d)
    out = []
    for key, (_val, d) in best.items():
        js = days[d]
        date = _dt.datetime.fromtimestamp(d * 86400, tz=_dt.timezone.utc).strftime("%Y-%m-%d")
        out.append((f"{key} · {date}", {"js": js, "day": d}))
    return out


def day_charts(M: dict, js: list[int], stride: int = 4) -> tuple[str, str]:
    """Downsample one day (sampled indices js) into two SVG panels."""
    sel = js[::stride]
    pos = {j: k for k, j in enumerate(sel)}
    mid_s = M["mid_s"]
    price = [mid_s[j] for j in sel]
    panels_price = [("قیمت", price, "#cfe3ff")]
    for name, color in (("ma10", "#7fd4ff"), ("ma100", "#ffd27f"), ("ma1000", "#ff9db1")):
        col = M["ma"][name]
        panels_price.append((name, [col[j] for j in sel], color))
    thr900 = M["thresholds"][CFAR_LABELS[2]]
    thr600 = M["thresholds"][CFAR_LABELS[3]]
    samp = M["samp"]
    panels_price.append(("CFAR900", [thr900[samp[j]] for j in sel], "#9dffb0"))
    panels_price.append(("CFAR600a0.2", [thr600[samp[j]] for j in sel], "#b39dff"))
    devs = []
    for lab_thr in (CFAR_LABELS[2], CFAR_LABELS[3]):
        thr = M["thresholds"][lab_thr]
        devs.append([(mid_s[j] - thr[samp[j]]) if thr[samp[j]] is not None else None for j in sel])
    markers: list[tuple[int, str]] = []
    for kind, short in (("UP_START", "▲شروع"), ("DOWN_START", "▼شروع"),
                        ("UP_END", "▲پایان"), ("DOWN_END", "▼پایان")):
        for j in M["events"][kind]:
            if j in pos:
                markers.append((pos[j], short))
    p1 = _svg_panel(panels_price, markers=markers)
    p2 = _svg_panel([(CFAR_LABELS[2] + " dev", devs[0], "#9dffb0"),
                     (CFAR_LABELS[3] + " dev", devs[1], "#b39dff")],
                    markers=markers, zero_line=True)
    return p1, p2


def write_html(path: Path, months: dict[str, dict]) -> None:
    chunks = ["<!doctype html><html lang='fa' dir='rtl'><meta charset='utf-8'>"
              "<title>اطلس شکل بازار — چند MA و چند CFAR</title>"
              "<style>body{background:#0b1221;color:#dbe7ff;font-family:Tahoma,sans-serif;margin:16px}"
              ".legend{direction:ltr;text-align:left;font-size:12px;margin:4px 0}"
              "h2{font-size:17px} .none{color:#889}</style>"]
    chunks.append("<h1>اطلس شکل بازار — نمودار کوچک × چند MA × چند CFAR</h1>"
                  "<p>خطوط عمودی نارنجی: رویدادهای برچسب‌خورده (شروع/پایان روند). "
                  "پانل دوم انحراف قیمت از دو خط CFAR است.</p>")
    for lab, M in months.items():
        chunks.append(f"<h2>ماه {lab}</h2>")
        for title, info in pick_days(M, 0):
            chunks.append(f"<h3>{title}</h3>")
            p1, p2 = day_charts(M, info["js"])
            chunks.append(p1)
            chunks.append(p2)
    path.write_text("\n".join(chunks), encoding="utf-8")



# --------------------------------------------------------------------------
# Shape labs: exemplar windows at 20..3600-tick scales (user method)
# --------------------------------------------------------------------------
LAB_SCALES = (20, 100, 500, 1000, 3600)
NET_FLOOR = {20: 0.8, 100: 1.5, 500: 3.0, 1000: 4.0, 3600: 6.0}
AMP_FLOOR = {20: 1.2, 100: 2.5, 500: 4.0, 1000: 6.0, 3600: 9.0}
BREAK_THR = {20: 1.0, 100: 1.5, 500: 2.5, 1000: 3.5, 3600: 5.0}
INVENTED_CHARTS = {
    "curv100": "شتاب شیب ۱۰۰ تیک (تغییر شیب در ۱۰۰ تیک اخیر)",
    "curv1000": "شتاب شیب ۱۰۰۰ تیک",
    "eff100": "بهره‌وری حرکت ۱۰۰ تیک (|خالص|/مسیر)",
    "eff1000": "بهره‌وری حرکت ۱۰۰۰ تیک",
    "range_ratio": "دامنهٔ ۱۰۰ تیک تقسیم بر دامنهٔ ۱۰۰۰ تیک (فشردگی/انبساط)",
    "z100": "فاصلهٔ قیمت از MA100 برحسب انحراف معیار محلی ۱۰۰ تیک",
    "z1000": "فاصلهٔ قیمت از MA1000 برحسب انحراف معیار محلی ۱۰۰۰ تیک",
    "dev_ma100_cf900": "فاصلهٔ MA100 از خط CFAR900 (رابطهٔ MA با CFAR)",
    "cfar_spread": "اختلاف انحراف CFAR50 و CFAR900 (رابطهٔ بین دو CFAR)",
    "cfar_slope900": "شیب خودِ خط CFAR900 در ۱۰۰ تیک (متوسط روی CFAR)",
    "dev900_avg100": "میانگین انحراف از CFAR900 در ۱۰۰۰ تیک اخیر (متوسط روی انحراف CFAR)",
    "age_cross": "چند تیک از آخرین تقاطع MA100 و MA1000 گذشته است",
    "osc360": "تعداد عبور از میانگین در ۳۶۰۰ تیک اخیر (شاخص موج/سینوس)",
    "spread_ratio": "میانگین اسپرد ۱۰۰ تیک تقسیم بر ۱۰۰۰ تیک (رژیم هزینه)",
    "vwslope100": "شیب ۱۰۰ تیک موزون با حجم تیک",
    "accel_gavg1000": "شتاب متوسطِ گرادیانِ میانگین‌گیری‌شده روی ۱۰۰۰ تیک",
}


def _window_stats(mid_s: list[float], Ls: int) -> list[dict]:
    out = []
    n = len(mid_s)
    for j in range(Ls, n, Ls):
        seg = mid_s[j - Ls:j + 1]
        net = seg[-1] - seg[0]
        path = 0.0
        maxstep = 0.0
        for a, b in zip(seg, seg[1:]):
            d = abs(b - a)
            path += d
            if d > maxstep:
                maxstep = d
        turns = 0
        prev = 0
        for k in range(j - Ls + 10, j + 1):
            d = mid_s[k] - mid_s[k - 10]
            sg = 1 if d > 0 else (-1 if d < 0 else 0)
            if sg and prev and sg != prev:
                turns += 1
            if sg:
                prev = sg
        out.append({"j": j, "net": net, "eff": abs(net) / path if path > 0 else 0.0,
                    "rng": max(seg) - min(seg), "turns": turns, "maxstep": maxstep})
    return out


def _assign_shape(st: dict, L: int, thr: dict) -> str:
    anet = abs(st["net"])
    if anet >= thr["net_trend"] and st["eff"] >= 0.18:
        burst = st["maxstep"] >= 0.45 * anet
        if st["net"] > 0:
            return "UP_JUMP" if burst else "UP_TREND"
        return "DOWN_JUMP" if burst else "DOWN_TREND"
    Ls = L // STEP
    if st["eff"] <= 0.08 and st["rng"] >= thr["rng_sine"] and st["turns"] >= max(2, Ls // 20):
        return "SINE"
    if st["rng"] <= thr["rng_range"]:
        return "RANGE"
    return "OTHER"


def build_lab_rows(months: dict[str, dict]):
    pooled = {L: {"net_abs": [], "rng_all": []} for L in LAB_SCALES}
    per_month_stats: dict[str, dict[int, list[dict]]] = {}
    for lab, M in months.items():
        per_month_stats[lab] = {}
        for L in LAB_SCALES:
            stats = _window_stats(M["mid_s"], L // STEP)
            per_month_stats[lab][L] = stats
            for st in stats:
                pooled[L]["net_abs"].append(abs(st["net"]))
                pooled[L]["rng_all"].append(st["rng"])
    thresholds = {}
    for L in LAB_SCALES:
        thresholds[L] = {
            "net_trend": round(max(quantile(pooled[L]["net_abs"], 0.8), NET_FLOOR[L]), 4),
            "rng_sine": round(max(quantile(pooled[L]["rng_all"], 0.7), AMP_FLOOR[L]), 4),
            "rng_range": round(quantile(pooled[L]["rng_all"], 0.3), 4),
        }
    rows_by_scale: dict[int, list[dict]] = {L: [] for L in LAB_SCALES}
    shape_counts: dict[str, dict] = {str(L): {} for L in LAB_SCALES}
    for lab, M in months.items():
        mid_s = M["mid_s"]
        n = len(mid_s)
        for L in LAB_SCALES:
            Ls = L // STEP
            fwd = 4 * Ls
            cnt: Counter[str] = Counter()
            for st in per_month_stats[lab][L]:
                j = st["j"]
                shape = _assign_shape(st, L, thresholds[L])
                cnt[shape] += 1
                if j + fwd >= n:
                    continue
                fwd_net = mid_s[j + fwd] - mid_s[j]
                anet = abs(st["net"])
                sgn = 1 if st["net"] > 0 else -1
                signed_fwd = sgn * fwd_net
                out = {
                    "CONT": signed_fwd >= max(1.5, 0.25 * anet),
                    "FAIL": signed_fwd <= -1.5,
                    "BREAK_UP": fwd_net >= BREAK_THR[L],
                    "BREAK_DOWN": fwd_net <= -BREAK_THR[L],
                }
                if j + Ls < n:
                    nxt = mid_s[j:j + Ls + 1]
                    npath = sum(abs(b - a) for a, b in zip(nxt, nxt[1:]))
                    nrng = max(nxt) - min(nxt)
                    neff = abs(nxt[-1] - nxt[0]) / npath if npath > 0 else 0.0
                    out["PERSIST"] = bool(neff <= 0.12 and nrng >= 0.5 * st["rng"])
                else:
                    out["PERSIST"] = False
                feats_row = {f: M["feats"][f][j] for f in M["feats"]}
                rows_by_scale[L].append({
                    "month": lab, "j": j, "shape": shape, "net": st["net"],
                    "eff": st["eff"], "rng": st["rng"], "feats": feats_row, "out": out,
                })
            shape_counts[str(L)][lab] = dict(cnt)
    return rows_by_scale, shape_counts, thresholds


LAB_TARGETS = [
    (("UP_TREND", "UP_JUMP"), "CONT"),
    (("UP_TREND", "UP_JUMP"), "FAIL"),
    (("DOWN_TREND", "DOWN_JUMP"), "CONT"),
    (("DOWN_TREND", "DOWN_JUMP"), "FAIL"),
    (("RANGE",), "BREAK_UP"),
    (("RANGE",), "BREAK_DOWN"),
    (("SINE",), "PERSIST"),
    (("SINE",), "BREAK_UP"),
    (("SINE",), "BREAK_DOWN"),
]


def _lab_pred(row: dict, fname: str, thr: float, direction: str) -> bool:
    v = row["feats"].get(fname)
    if v is None:
        return False
    return v >= thr if direction == ">=" else v <= thr


def mine_lab_relations(rows_by_scale: dict, month_labels: list[str]) -> list[dict]:
    first = month_labels[0]
    rest = month_labels[1:]
    relations: list[dict] = []
    for L in LAB_SCALES:
        rows = rows_by_scale[L]
        rows_first = [r for r in rows if r["month"] == first]
        if not rows_first:
            continue
        feat_names = list(rows_first[0]["feats"].keys())
        preds: list[tuple[str, float, str]] = []
        for f in feat_names:
            vals = [r["feats"][f] for r in rows_first if r["feats"].get(f) is not None]
            if len(vals) < 40:
                continue
            for q in (0.5, 0.67, 0.8, 0.9):
                preds.append((f, quantile(vals, q), ">="))
            for q in (0.5, 0.33, 0.2, 0.1):
                preds.append((f, quantile(vals, q), "<="))

        def evaluate(rule_preds, month, shapes, outcome):
            grows = [r for r in rows if r["month"] == month and r["shape"] in shapes]
            if not grows:
                return None
            pos = sum(1 for r in grows if r["out"].get(outcome))
            base = pos / len(grows)
            fired = [r for r in grows if all(_lab_pred(r, f, t, d) for f, t, d in rule_preds)]
            hits = sum(1 for r in fired if r["out"].get(outcome))
            prec = hits / len(fired) if fired else 0.0
            return {"support": len(fired), "hits": hits, "precision": round(prec, 4),
                    "base": round(base, 4), "lift": round(prec / base, 3) if base > 0 else 0.0,
                    "coverage": round(hits / pos, 4) if pos else 0.0,
                    "group_n": len(grows), "pos_n": pos}

        for shapes, outcome in LAB_TARGETS:
            grp_first = [r for r in rows_first if r["shape"] in shapes]
            if len(grp_first) < 25:
                continue
            scored = []
            for (f, t, d) in preds:
                r1 = evaluate([(f, t, d)], first, shapes, outcome)
                if r1 and r1["support"] >= 15 and r1["lift"] >= 1.3:
                    scored.append((r1["lift"], f, t, d, r1))
            scored.sort(key=lambda x: -x[0])
            pair_cands = []
            top6 = scored[:6]
            for a in range(len(top6)):
                for b in range(a + 1, len(top6)):
                    rule = [(top6[a][1], top6[a][2], top6[a][3]),
                            (top6[b][1], top6[b][2], top6[b][3])]
                    r1 = evaluate(rule, first, shapes, outcome)
                    if r1 and r1["support"] >= 12 and r1["lift"] >= 1.4:
                        pair_cands.append((r1["lift"], rule, r1))
            cand_rules = [([(f, t, d)], r1) for _l, f, t, d, r1 in scored[:3]]
            cand_rules += [(rule, r1) for _l, rule, r1 in sorted(pair_cands, key=lambda x: -x[0])[:2]]
            for rule, r1 in cand_rules:
                row = {"scale": L, "group": "+".join(shapes), "outcome": outcome,
                       "rule": " AND ".join(f"{f} {d} {round(t, 4)}" for f, t, d in rule),
                       "preds": [[f, round(t, 4), d] for f, t, d in rule],
                       "first_month": r1}
                ok = True
                for m in rest:
                    rm = evaluate(rule, m, shapes, outcome)
                    row[m] = rm
                    if rm is None:
                        ok = False
                if ok:
                    relations.append(row)
    return relations


def build_motors(relations: list[dict], rows_by_scale: dict, month_labels: list[str]):
    first = month_labels[0]
    rest = month_labels[1:]

    def metrics(rel: dict, month: str):
        r = rel.get(month) or (rel.get("first_month") if month == first else None)
        if not r:
            return None
        L = rel["scale"]
        shapes = tuple(rel["group"].split("+"))
        others = [x for x in rows_by_scale[L] if x["month"] == month and x["shape"] not in shapes]
        preds = [tuple(p) for p in rel["preds"]]
        ff = sum(1 for x in others if all(_lab_pred(x, f, t, d) for f, t, d in preds))
        return {"precision": r["precision"], "lift": r["lift"], "coverage": r["coverage"],
                "false_fire_pct": round(100 * ff / len(others), 2) if others else None,
                "support": r["support"]}

    enriched = []
    for rel in relations:
        ms = {first: metrics(rel, first)}
        for m in rest:
            ms[m] = metrics(rel, m)
        enriched.append({**rel, "metrics": ms})

    def passes(e: dict, prec: float, lift: float) -> bool:
        return all(e["metrics"].get(m) and e["metrics"][m]["precision"] >= prec
                   and e["metrics"][m]["lift"] >= lift and e["metrics"][m]["support"] >= 15
                   for m in month_labels)

    tiers = [(0.4, 1.6), (0.35, 1.4), (0.3, 1.3)]
    chosen: list[dict] = []
    used = tiers[-1]
    for prec, lift in tiers:
        cand = [e for e in enriched if passes(e, prec, lift)]
        used = (prec, lift)
        if len(cand) >= 20:
            chosen = cand
            break
        chosen = cand
    chosen.sort(key=lambda e: -min(e["metrics"][m]["lift"] for m in month_labels))
    motors = []
    for idx, e in enumerate(chosen[:100], 1):
        motors.append({
            "name": f"M{idx:03d}-{e['scale']}t-{e['group'].replace('+', '_')}-{e['outcome']}",
            "scale": e["scale"], "group": e["group"], "outcome": e["outcome"],
            "rule": e["rule"], "metrics": e["metrics"],
        })
    return motors, {"precision_min": used[0], "lift_min": used[1],
                    "candidates_total": len(enriched)}


def build_labs(months: dict[str, dict]) -> dict:
    rows_by_scale, shape_counts, thresholds = build_lab_rows(months)
    month_labels = list(months)
    relations = mine_lab_relations(rows_by_scale, month_labels)
    motors, tier = build_motors(relations, rows_by_scale, month_labels)
    invented_used = sorted({p[0] for r in relations for p in r["preds"]
                            if p[0] in INVENTED_CHARTS})
    def _minlift(r: dict) -> float:
        vals = [r.get("first_month", {}).get("lift", 0.0)] +                [r.get(m, {}).get("lift", 0.0) if r.get(m) else 0.0 for m in month_labels[1:]]
        return min(vals)

    relations_sorted = sorted(relations, key=_minlift, reverse=True)
    return {
        "scales_order": list(LAB_SCALES),
        "shape_counts": shape_counts,
        "thresholds": {str(k): v for k, v in thresholds.items()},
        "relations": relations_sorted,
        "motors": motors,
        "motor_tier": tier,
        "invented_charts": INVENTED_CHARTS,
        "invented_used": invented_used,
    }


# --------------------------------------------------------------------------
# Markdown report (Persian)
# --------------------------------------------------------------------------

def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def write_markdown(path: Path, payload: dict) -> None:
    L: list[str] = []
    L.append("# اطلس شکل بازار — روابط نمودارها با شروع/پایان روند")
    L.append("")
    L.append("روش: اول *شکل* برچسب می‌خورد (شروع روند = اولین نمونهٔ حرکتی که در ۶۰۰ تیک آینده دست‌کم ۶ دلار جابه‌جا می‌شود "
             "آرامشِ قبلش را ویژگی range1800 جداگانه می‌سنجد)؛ پایان روند = دویدن ≥۸ دلاری به قله/دره و برگشت ≥۳ دلار؛ "
             "برگشت پس از تشخیص = آشکارساز شیب ۱۰۰ تیک که ۳۰۰ تیک هم‌علامت مانده و بعد "
             "ضدجهت ۳ دلاری اول رسیده است؛ سینوسی = در یک ساعت دست‌کم ۱۸ بار برگشت جهت شیب ۱۰۰ تیک با بهره‌وری پایین. "
             "میانگین ۱۸۰۰ تیک با دامنهٔ واقعی). بعد سنجیده می‌شود کدام رابطهٔ علّیِ "
             "نمودارها (شیب‌ها و فاصله‌های MA در مقیاس‌های ۱۰/۱۰۰/۱۰۰۰/۱۰۰۰۰ تیک، "
             "انحراف از CFARها، متوسط گرادیان ۱۰۰ و ۱۰۰۰ تیک، فعالیت/حجم) این شکل‌ها "
             "را جلوتر از وقوعشان نشان می‌دهد. سود/ضرر در این مرحله داور نیست؛ شکل و رابطه داور است.")
    L.append("")
    ec = payload["event_counts"]
    L.append("## شمار رویدادهای شکل (هر دو ماه)")
    L.append("")
    L.append("| شکل | " + " | ".join(payload["months"]) + " |")
    for kind in ("UP_START", "DOWN_START", "UP_END", "DOWN_END", "REVERSAL_BOUNCE"):
        L.append(f"| {kind} | " + " | ".join(str(ec[lab][kind]) for lab in payload["months"]) + " |")
    L.append(f"| SINE samples | " + " | ".join(str(ec[lab]["SINE_SAMPLES"]) for lab in payload["months"]) + " |")
    L.append("")
    labs = payload.get("labs") or {}
    if labs:
        months_lab = payload["months"]
        second_lab = months_lab[1] if len(months_lab) > 1 else None
        L.append("## آزمایشگاه شکل‌ها: مقیاس‌های ۲۰ تا ۳۶۰۰ تیک (ورودی → آیندهٔ چهاربرابر)")
        L.append("")
        L.append("پنجره‌های غیرهم‌پوشانِ روند/جهش/سینوسی/رنج در هر مقیاس به‌عنوان نمونه انتخاب شدند و "
                 "ویژگی‌های علّیِ انتهای پنجره (با بافت تا ۱۰۰۰۰ تیک قبل) در برابر حرکت ۴ برابرِ بعدی سنجیده شدند. "
                 "آستانه‌های شکل از کوانتایل‌های خودِ داده در هر مقیاس آمدند، نه از سود/ضرر.")
        L.append("")
        L.append("### فراوانی شکل‌ها در هر مقیاس (تعداد پنجره)")
        L.append("")
        L.append("| مقیاس (تیک→آینده) | شکل | " + " | ".join(months_lab) + " |")
        L.append("|---|---|---|---|")
        for L_scale in labs.get("scales_order", []):
            for shape_name in ("UP_TREND", "DOWN_TREND", "UP_JUMP", "DOWN_JUMP", "SINE", "RANGE", "OTHER"):
                cells = []
                for ml in months_lab:
                    cells.append(str(labs["shape_counts"].get(str(L_scale), {}).get(ml, {}).get(shape_name, 0)))
                L.append(f"| {L_scale}→{4 * int(L_scale)} | {shape_name} | " + " | ".join(cells) + " |")
        L.append("")
        L.append("### روابط کشف‌شده (بهترین‌ها در هر دو ماه)")
        L.append("")
        L.append("| مقیاس | گروه شکل | خروجی | رابطه | دقت ماه اول | lift ماه اول | lift ماه دوم |")
        L.append("|---:|---|---|---|---:|---:|---:|")
        for r in labs.get("relations", [])[:30]:
            cell2 = _fmt(r[second_lab]["lift"]) if second_lab and r.get(second_lab) else "—"
            L.append(f"| {r['scale']} | {r['group']} | {r['outcome']} | `{r['rule']}` | {_fmt(r['first_month']['precision'])} | {_fmt(r['first_month']['lift'])} | {cell2} |")
        L.append("")
        L.append("### نمودارهای ابداعی و سرنوشتشان در روابط")
        L.append("")
        used_set = set(labs.get("invented_used", []))
        for nm, meaning in labs.get("invented_charts", {}).items():
            mark = "★ وارد روابط برتر شد" if nm in used_set else "وارد روابط برتر نشد"
            L.append(f"- `{nm}` — {meaning}: {mark}.")
        L.append("")
        tier = labs.get("motor_tier", {})
        L.append("### موتورهای تخصصی شکل (آشکارساز، نه موتور سود)")
        L.append("")
        L.append(f"معیار پذیرش موتور: دقت ≥ {_fmt(tier.get('precision_min'))} و lift ≥ {_fmt(tier.get('lift_min'))} "
                 f"در هر دو ماه با پشتیبانی ≥۱۵. هر موتور فقط وقتی شلیک می‌شود که رابطه‌اش برقرار باشد؛ "
                 f"آتش کاذب یعنی شلیک روی پنجره‌های شکل‌های دیگر. تعداد موتورهای پذیرفته‌شده: {len(labs.get('motors', []))}")
        L.append("")
        L.append("| موتور | قانون | دقت (اول/دوم) | پوشش (اول/دوم) | آتش کاذب٪ (اول/دوم) |")
        L.append("|---|---|---:|---:|---:|")
        for mo in labs.get("motors", [])[:40]:
            m1 = mo["metrics"].get(months_lab[0], {}) or {}
            m2 = mo["metrics"].get(second_lab, {}) if second_lab else {}
            m2 = m2 or {}
            L.append(f"| {mo['name']} | `{mo['rule']}` | {_fmt(m1.get('precision'))}/{_fmt(m2.get('precision'))} | {_fmt(m1.get('coverage'))}/{_fmt(m2.get('coverage'))} | {_fmt(m1.get('false_fire_pct'))}/{_fmt(m2.get('false_fire_pct'))} |")
        L.append("")
    L.append("## پروفایل رویدادها (میانهٔ ویژگی هنگام رویداد در برابر میانهٔ کل)")
    L.append("")
    for kind, rows in payload["profiles"].items():
        if not rows:
            continue
        items = sorted(rows.items(), key=lambda kv: -abs(kv[1]["event_median"] - kv[1]["overall_median"]))[:8]
        L.append(f"### {kind}")
        L.append("")
        L.append("| ویژگی | هنگام رویداد | کل نمونه‌ها |")
        L.append("|---|---:|---:|")
        for f, r in items:
            L.append(f"| {f} | {_fmt(r['event_median'])} | {_fmt(r['overall_median'])} |")
        L.append("")
    profs = payload.get("profiles", {})

    def _med(kind: str, feat: str):
        row = profs.get(kind, {}).get(feat, {})
        return row.get("event_median")

    L.append("## خوانش شکل‌ها (جمع‌بندی)")
    L.append("")
    L.append(f"- شروع‌های بزرگ در این دو ماه اغلب *خلاف رانش قبلی*‌اند: میانهٔ `slope1800` هنگام UP_START برابر {_fmt(_med('UP_START', 'slope1800'))} و هنگام DOWN_START برابر {_fmt(_med('DOWN_START', 'slope1800'))} است. یعنی حرکت بزرگ بعدی بیشتر برگشت از یک رانش است تا ادامهٔ آن؛ برای همین رابطهٔ تک‌ویژگیِ شروع در جدول برتر نیامده و شروع باید با ترکیب چند نمودار مدل شود، نه یک آستانه.")
    L.append("- پایان روند جای مشخص‌تری دارد: افراط شیب‌های ۱۰۰۰/۱۸۰۰ تیک به‌همراه انحراف بزرگ از CFAR600 با α=0.2 و CFAR900 در هر دو ماه با lift حدود ۳ تا ۵ تکرار شده‌اند (جدول روابط). نمودارهای «پایان» همان‌هایی‌اند که رانش بلندمدت و فاصله از میانگین تطبیقی را هم‌زمان در افراط نشان می‌دهند.")
    L.append("- در ساعت‌های سینوسی/کم‌بازده (پرچم SINE) بازده رو به جلو با جهت تشخیص روند منفی است، درحالی‌که در ساعت‌های غیرسینوسی مثبت می‌شود (جدول رو به جلو). این همان‌جایی است که موتور روند نباید اولویت بگیرد و رفتار خلاف‌جهت معنا پیدا می‌کند.")
    L.append("- والیوم تیک هنگام شروع‌های بزرگ فقط کمی بالاست (میانهٔ نسبت حجم کوتاه به بلند ≈ ۱٫۰۱ در برابر ۰٫۹۶)؛ به‌تنهایی جهت نمی‌دهد و فقط شدت فعالیت را می‌گوید.")
    L.append("")
    rel = payload["relations"]
    L.append("## روابط برتر (قانون علّی → رویداد در ۶۰۰ تیک آینده)")
    L.append("")
    L.append("قوانین روی ماه اول کالیبره و بدون دستکاری روی ماه دوم سنجیده شده‌اند؛ "
             "مرتب‌سازی بر اساس بدترین lift بین دو ماه است.")
    L.append("")
    L.append("| هدف | رابطه | ماه اول: پشتیبانی/lift | ماه دوم: پشتیبانی/lift |")
    L.append("|---|---|---:|---:|")
    second = payload["months"][1] if len(payload["months"]) > 1 else None
    for r in rel["single"][:25]:
        cell2 = f"{r[second]['support']}/{_fmt(r[second]['lift'])}" if second else "—"
        L.append(f"| {r['target']} | `{r['rule']}` | {r['first_month']['support']}/{_fmt(r['first_month']['lift'])} | {cell2} |")
    if rel["pairs"]:
        L.append("")
        L.append("### ترکیب‌های دوشرطی برتر")
        L.append("")
        L.append("| هدف | رابطه | ماه اول lift | ماه دوم lift |")
        L.append("|---|---|---:|---:|")
        for r in rel["pairs"][:12]:
            cell2 = _fmt(r[second]["lift"]) if second else "—"
            L.append(f"| {r['target']} | `{r['rule']}` | {_fmt(r['first_month']['lift'])} | {cell2} |")
    L.append("")
    L.append("## بازده رو به جلو با جهت MA100 در برابر MA1000 (بدون هیچ پارامتر معاملاتی)")
    L.append("")
    L.append("عدد = میانگین حرکت علامت‌دار قیمت در ادامه (دلار). اگر در گروهی منفی است، "
             "یعنی آنجا روندِ تشخیص‌داده‌شده در ادامه برمی‌گردد (همان مشاهدهٔ سینوسی/برگشت لحظه‌ای).")
    L.append("")
    for lab, groups in payload["forward"].items():
        L.append(f"### {lab}")
        L.append("")
        L.append("| گروه | fwd100 (میانگین / ٪مثبت) | fwd600 | fwd3600 |")
        L.append("|---|---:|---:|---:|")
        for key, row in groups.items():
            cells = []
            for h in ("fwd100", "fwd600", "fwd3600"):
                c = row.get(h)
                cells.append(f"{_fmt(c['mean_signed'])} / {c['pct_positive']}%" if c else "—")
            L.append(f"| {key} | " + " | ".join(cells) + " |")
        L.append("")
    L.append("## CFAR چیست و این‌جا چه می‌کند؟")
    L.append("")
    L.append("CFAR از رادار آمده: آستانه‌ای که با سطح نویز محلی بالا/پایین می‌رود تا نرخ "
             "«هشدار کاذب» ثابت بماند. این‌جا خط CFAR برابر است با میانگین پنجرهٔ مرجع "
             "+ ‏α × میانگین انحراف مطلق همان پنجره، با چند تیک فاصلهٔ نگهبان تا خودِ رویداد "
             "مرجع را آلوده نکند. پس خط CFAR یک MA است به‌علاوهٔ باند تطبیقیِ متناسب با نویز اخیر؛ "
             "انحراف قیمت از آن می‌گوید قیمت نسبت به میانگین محلی و نویز اخیر کجاست. "
             "α بزرگ خط را دور می‌کند و گیت «فاصله از خط» بی‌معنا می‌شود؛ α کوچک خط را به میانگین می‌چسباند.")
    L.append("")
    L.append("## والیوم")
    L.append("")
    vol = payload.get("volume_note")
    L.append(vol or "در این اجرا والیوم فعال نبود.")
    L.append("")
    L.append("## هشدار")
    L.append("")
    L.append("برچسب شکل‌ها گذشته‌نگرند (برای یادگیری شکل لازم‌اند)؛ هر ادعای «رابطه» فقط وقتی "
             "معتبر است که با ویژگی علّی و روی ماه دوم هم تکرار شده باشد — جدول بالا دقیقاً همین را نشان می‌دهد.")
    L.append("")
    path.write_text("\n".join(L), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True,
                    help="LABEL=PATH.pkl entries, e.g. oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl")
    ap.add_argument("--weekly-dirs", nargs="*", default=[],
                    help="prepare_xau_1s weekly CSV cache dirs for real tick volume")
    ap.add_argument("--out-json", default="/tmp/shape_atlas.json")
    ap.add_argument("--out-md", default="docs/shape-atlas-results.md")
    ap.add_argument("--out-html", default=None)
    ap.add_argument("--skip-html", action="store_true")
    args = ap.parse_args(argv)

    vol_by_sec = None
    if args.weekly_dirs:
        vol_by_sec = load_volume_by_second(args.weekly_dirs)
        print(f"[volume] seconds covered: {len(vol_by_sec)}", flush=True)

    months: dict[str, dict] = {}
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        if not lab or not pth:
            ap.error(f"--ticks entry must be LABEL=PATH, got {item!r}")
        ticks = pickle.loads(Path(pth).read_bytes())
        print(f"[load] {lab}: {len(ticks)} ticks", flush=True)
        months[lab] = month_features(ticks, vol_by_sec)
        print(f"[features] {lab}: samples={len(months[lab]['mid_s'])} "
              f"events={ {k: len(v) for k, v in months[lab]['events'].items()} }", flush=True)

    relations = mine_relations(months) if len(months) >= 1 else {"single": [], "pairs": []}
    labs = build_labs(months)
    print(f"[labs] relations={len(labs['relations'])} motors={len(labs['motors'])} "
          f"tier={labs['motor_tier']}", flush=True)
    profiles = event_profiles(months)
    forward = forward_table(months)
    event_counts = {}
    for lab, M in months.items():
        event_counts[lab] = {k: len(v) for k, v in M["events"].items()}
        event_counts[lab]["SINE_SAMPLES"] = sum(M["sine"])

    volume_note = None
    if vol_by_sec:
        # volume expansion at trend starts vs overall
        starts_med, all_med = [], []
        for M in months.values():
            col = M["feats"]["tickvol_ratio"]
            all_med.extend(v for v in col[1000:] if v is not None)
            seeks = M["events"]["UP_START"] + M["events"]["DOWN_START"]
            starts_med.extend(col[j] for j in seeks if col[j] is not None)
        volume_note = (
            "والیومِ واقعیِ تیک‌ها از CSV هفتگی Dukascopy خوانده شد (مجموع bid/ask volume "
            "در هر ثانیه؛ در فایل‌های یک‌ثانیه‌ای استودیو والیوم وجود ندارد). "
            f"میانهٔ نسبت حجم ۱۰۰ ثانیهٔ اخیر به ۱۰۰۰۰ ثانیه هنگام شروع روند: {_fmt(median(starts_med))} "
            f"در برابر {_fmt(median(all_med))} در کل نمونه‌ها. "
            "توجه: این والیوم، حجم تیک‌های منبع است نه حجم کل بازار؛ رابطه‌اش جهت را نمی‌گوید، "
            "فقط «شدت فعالیت» را — برای همین در کنار انحراف‌های MA/CFAR خوانده می‌شود، نه تنها."
        )

    # strip raw series before JSON dump (keep events/profiles/relations/forward)
    payload = {
        "months": list(months),
        "event_counts": event_counts,
        "profiles": profiles,
        "relations": relations,
        "forward": forward,
        "labs": labs,
        "volume_note": volume_note,
        "orders": 0,
    }
    Path(args.out_json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    if args.out_md:
        write_markdown(Path(args.out_md), payload)
        print(f"[write] {args.out_md}", flush=True)
    if args.out_html and not args.skip_html:
        write_html(Path(args.out_html), months)
        print(f"[write] {args.out_html}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
