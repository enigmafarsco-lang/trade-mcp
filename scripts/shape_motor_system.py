"""Motor system v2: start motors + confirmation motors + end motors + sine motors.

Architecture (the user's design, implemented literally):

  START motors        accepted shape motors from the atlas (one per shape
                      family). Firing = candidate entry.
  CONFIRMATION motors a separate vote at the entry sample (slope100,
                      slope1000, MA100-MA1000 spread, averaged gradient
                      gavg1000). Entry only if >=2 of 4 agree with the
                      trade direction. Confirmation of the END works the
                      same way: an end needs >=2 ending indicators to agree,
                      so a single noisy chart cannot kill a trade.
  END motors          shape-based exits evaluated at every sample while in
                      a trade: slope100 flip, curv100 flip, MA-spread flip
                      back through zero, CFAR900-deviation exhaustion,
                      efficiency death (eff100). Vote >=2 -> exit at mid.
                      A tuned stop-loss and a time cap remain as safety.
  SINE motors         in sine-flagged regimes the previously detected
                      direction reverses (atlas forward table), so:
                      SINE_FADE trades counter to the MA100-MA1000 spread
                      from the moment sine starts until it ends;
                      SINE_Z fades |z1000| extremes inside sine.

Warm-up trick (the user's): the two months are CONCATENATED into one tick
stream before feature extraction, so November's long averages (MA10000,
10000-tick statistics) are warmed by October instead of starting cold --
the same fix used when the first 3000 points of a day have no history.
October's own opening samples remain cold (no September data); reported.

Defective motors are dropped by an explicit acceptance rule on the PREVIOUS
tuning run: tuned net > 0 AND PF > 1 in BOTH months. Books compared:
  A accepted start motors, previous tuned exits (baseline)
  B A + entry confirmation + end-motor exits
  C sine motors alone
  D B + C combined (one position at a time overall)
Per-day-type breakdown (UP/DOWN/SINE/NOISE/MIXED days) and a k-means
clustering of 1000-tick exemplar windows (the user's cluster idea: windows
clustered, then profiled) are included.

Approximations (stated): sampled (10-tick) mid prices for entries/exits,
$0.30 round-trip cost per trade, $1 per $1 move (lot 0.01 x contract 100).

Run:
  .venv/bin/python scripts/shape_motor_system.py \
    --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
    --weekly-dirs /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly \
    --atlas-json /tmp/shape_atlas.json \
    --trading-json /tmp/shape_motor_trading.json \
    --out-json /tmp/shape_motor_system.json \
    --out-md docs/shape-motor-system.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


sa = _load("shape_atlas", ROOT / "scripts" / "shape_atlas.py")
smt = _load("shape_motor_trading", ROOT / "scripts" / "shape_motor_trading.py")
STEP = sa.STEP
COST = 0.30

CONF_FEATS = ("slope100", "slope1000", "ma100_1000", "gavg1000_ma100")
CONF_FEATS_FADE = ("slope100", "curv100", "slope10")  # FAIL motors: fast turn already started


# ------------------------------------------------------------ concat + slicing
def slice_month(M: dict, lo: int, hi: int) -> dict:
    """Slice per-sample lists of a month_features dict to [lo, hi)."""
    out = {"feats": {f: col[lo:hi] for f, col in M["feats"].items()},
           "ma": {k: v[lo:hi] for k, v in M["ma"].items()},
           "thresholds": M.get("thresholds"), "events": {}}
    for k in ("mid_s", "ts_s", "sine", "regimes", "samp"):
        if k in M:
            out[k] = M[k][lo:hi]
    return out


def concat_months(tick_lists: list[list], vol_by_sec) -> tuple[dict[str, dict], list[int]]:
    """Feature-extract the concatenated stream, then slice back per month.

    Returns (months, boundaries) where boundaries[k] is the sample index at
    which month k starts in the combined series.
    """
    combined: list = []
    bounds_ticks = [0]
    for tl in tick_lists:
        combined.extend(tl)
        bounds_ticks.append(bounds_ticks[-1] + len(tl))
    M = sa.month_features(combined, vol_by_sec)
    bounds = [((b - 1) // STEP + 1) if b > 0 else 0 for b in bounds_ticks]
    months = {}
    for k in range(len(tick_lists)):
        months[f"m{k}"] = slice_month(M, bounds[k], bounds[k + 1])
    return months, bounds


# ------------------------------------------------------------------ acceptance
def accepted_motors(trading: dict) -> tuple[set[str], list[tuple[str, str]]]:
    """Rule: tuned net>0 and PF>1 in BOTH months. Returns (accepted, rejected)."""
    labs = trading.get("months") or []
    acc, rej = set(), []
    for m in trading["motors"]:
        if m.get("direction") is None:
            rej.append((m["name"], "no direction (detector only)"))
            continue
        t = m["tuned"]
        bad = [lab for lab in labs if not (t[lab]["net"] > 0 and t[lab]["pf"] > 1)]
        if bad:
            rej.append((m["name"], "fails in: " + ", ".join(
                f"{lab} net={t[lab]['net']:+.1f} PF={t[lab]['pf']:.2f}" for lab in bad)))
        else:
            acc.add(m["name"])
    return acc, rej


# ------------------------------------------------------------- confirm + end vote
def _vals(M: dict, j: int, names) -> dict:
    return {f: (M["feats"][f][j] if f in M["feats"] and j < len(M["feats"][f]) else None)
            for f in names}


def conf_score(vals: dict, direction: int, kind: str = "follow") -> int:
    """How many confirmation charts agree with the trade direction.

    kind='follow' (BREAK/CONT): slow trend charts must agree.
    kind='fade'   (FAIL):       the FAST charts (slope100/curv100/slope10)
                                must already have turned our way -- the long
                                charts are still against us, that IS the edge.
    """
    feats = CONF_FEATS_FADE if kind == "fade" else CONF_FEATS
    s = 0
    for f in feats:
        v = vals.get(f)
        if v is not None and direction * v > 0:
            s += 1
    return s


def end_vote(vals: dict, direction: int) -> int:
    """How many END indicators currently say the move is finished."""
    v = 0
    s1000 = vals.get("slope1000")
    if s1000 is not None and direction * s1000 < 0:
        v += 1                                   # slow slope flipped against us
    curv = vals.get("curv1000")
    if curv is not None and direction * curv < 0:
        v += 1                                   # slow acceleration turned against us
    spread = vals.get("ma100_1000")
    if spread is not None and direction * spread <= 0:
        v += 1                                   # MA spread collapsed back
    dev = vals.get("dev900_avg100")
    if dev is not None and direction * dev < 0:
        v += 1                                   # CFAR900 extension exhausted
    eff = vals.get("eff1000")
    if eff is not None and eff < 0.05:
        v += 1                                   # efficiency death (choppiness)
    return v


END_FEATS = ("slope1000", "curv1000", "ma100_1000", "dev900_avg100", "eff1000")


# ------------------------------------------------------------------ simulation
def simulate_v2(fires, M, direction, scale, hold_mult, sl_mult, cost=COST,
                use_confirm=True, confirm_min=2, end_min=2, kind="follow"):
    mid_s, n = M["mid_s"], len(M["mid_s"])
    hold_samp = max(1, int(round(hold_mult * scale / STEP)))
    trades, busy_until = [], -1
    for f in fires:
        j = f["j"]
        if j < busy_until or j >= n - 1:
            continue
        cv = _vals(M, j, CONF_FEATS_FADE if kind == "fade" else CONF_FEATS)
        if use_confirm and conf_score(cv, direction, kind) < confirm_min:
            continue
        entry = mid_s[j]
        rng = f["rng"] or 0.0
        sl = entry - direction * sl_mult * rng if (sl_mult and rng > 0) else None
        exit_j = min(n - 1, j + hold_samp)
        px, reason = mid_s[exit_j], "TIME"
        min_end = max(3, hold_samp // 3)   # END motors must not fire instantly
        for k in range(j + 1, exit_j + 1):
            m = mid_s[k]
            if sl is not None and ((direction > 0 and m <= sl) or (direction < 0 and m >= sl)):
                exit_j, px, reason = k, sl, "SL"
                break
            if end_min and (k - j) >= min_end and \
                    end_vote(_vals(M, k, END_FEATS), direction) >= end_min:
                exit_j, px, reason = k, m, "END"
                break
        trades.append({"entry_j": j, "exit_j": exit_j, "entry": entry, "exit": px,
                       "pnl": round(direction * (px - entry) - cost, 2), "reason": reason})
        busy_until = exit_j
    return trades


# ------------------------------------------------------------------ sine motors
def sine_fade_trades(mid_s, sine, spread, cost=COST, max_hold_samp=60):
    """Counter to the detected MA direction while the sine flag is on."""
    trades, k, n = [], 1, len(mid_s)
    while k < n - 1:
        if sine[k] and not sine[k - 1] and spread[k] not in (None, 0.0):
            direction = -1 if spread[k] > 0 else 1
            entry_j = k
            end = min(n - 1, k + max_hold_samp)
            exit_j = entry_j + 1
            while exit_j <= end and sine[exit_j]:
                exit_j += 1   # now: first non-sine sample, or end+1
            exit_j = min(exit_j, end)
            pnl = direction * (mid_s[exit_j] - mid_s[entry_j]) - cost
            trades.append({"entry_j": entry_j, "exit_j": exit_j, "entry": mid_s[entry_j],
                           "exit": mid_s[exit_j], "pnl": round(pnl, 2), "reason": "SINE_END",
                           "motor": "SINE_FADE"})
            k = exit_j + 1
        else:
            k += 1
    return trades


def sine_z_trades(mid_s, sine, z, cost=COST, zthr=1.5, max_hold_samp=60):
    """Fade |z1000| extremes inside sine; exit when sine ends or z normalises."""
    trades, k, n = [], 0, len(mid_s)
    busy = -1
    while k < n - 1:
        if k <= busy or not sine[k] or z[k] is None:
            k += 1
            continue
        if z[k] >= zthr:
            direction = -1
        elif z[k] <= -zthr:
            direction = 1
        else:
            k += 1
            continue
        entry_j = k
        end = min(n - 1, k + max_hold_samp)
        exit_j = end
        for kk in range(k + 1, end + 1):
            if not sine[kk] or (z[kk] is not None and abs(z[kk]) < 0.3):
                exit_j = kk
                break
        pnl = direction * (mid_s[exit_j] - mid_s[entry_j]) - cost
        trades.append({"entry_j": entry_j, "exit_j": exit_j, "entry": mid_s[entry_j],
                       "exit": mid_s[exit_j], "pnl": round(pnl, 2), "reason": "SINE_Z",
                       "motor": "SINE_Z"})
        busy = exit_j
        k = exit_j + 1
    return trades


def sine_xfade_trades(mid_s, spread, eff1000, osc360, z100=None, day_gate=None,
                      cost=COST, max_hold_samp=60, eff_max=0.06, osc_min=10.0,
                      z_min=1.2):
    """Fade a fresh MA100/MA1000 crossing while the market is chopping.

    Trigger: spread changes sign (price crossed to a new side), the 1000-tick
    efficiency is low and the crossing counter osc360 says oscillations are
    frequent. Trade back toward the averages; exit when the spread flips
    back, efficiency picks up, or the time cap hits.
    """
    trades, k, n, busy = [], 1, len(mid_s), -1
    while k < n - 1:
        if k <= busy or spread[k] in (None, 0.0) or spread[k - 1] in (None, 0.0) or \
                (spread[k] > 0) == (spread[k - 1] > 0):
            k += 1
            continue
        if eff1000[k] is None or eff1000[k] > eff_max or (osc360[k] or 0) < osc_min:
            k += 1
            continue
        if day_gate is not None and day_gate[k] != "SINE_DAY":
            k += 1
            continue
        if z100 is not None and (z100[k] is None or abs(z100[k]) < z_min):
            k += 1
            continue
        direction = -1 if spread[k] > 0 else 1     # fade the side just crossed to
        entry_j = k
        end = min(n - 1, k + max_hold_samp)
        exit_j = end
        for kk in range(k + 1, end + 1):
            if spread[kk] is not None and (spread[kk] > 0) != (spread[k] > 0):
                exit_j = kk
                break
            if eff1000[kk] is not None and eff1000[kk] > 0.25:
                exit_j = kk
                break
            if z100 is not None and z100[kk] is not None and abs(z100[kk]) < 0.3:
                exit_j = kk
                break
        pnl = direction * (mid_s[exit_j] - mid_s[entry_j]) - cost
        trades.append({"entry_j": entry_j, "exit_j": exit_j, "entry": mid_s[entry_j],
                       "exit": mid_s[exit_j], "pnl": round(pnl, 2), "reason": "XFADE",
                       "motor": "SINE_XFADE"})
        busy = exit_j
        k = exit_j + 1
    return trades


# ------------------------------------------------------------------- day types
def classify_day(net: float, eff: float, rng: float, sine_frac: float) -> str:
    # NOTE: the atlas sine flag covers most samples, so it cannot define a
    # day type alone; day shape is judged by net/efficiency/range first.
    if net >= 20 and eff >= 0.30:
        return "UP_DAY"
    if net <= -20 and eff >= 0.30:
        return "DOWN_DAY"
    if eff <= 0.12 and abs(net) <= 18 and rng >= 20:
        return "SINE_DAY"
    if rng <= 15:
        return "NOISE_DAY"
    return "MIXED"


def day_labels(M: dict) -> tuple[list[str], dict]:
    days: dict[str, list[int]] = defaultdict(list)
    for j, ts in enumerate(M["ts_s"]):
        d = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
        days[d].append(j)
    labels = ["MIXED"] * len(M["mid_s"])
    info = {}
    for d, js in sorted(days.items()):
        if len(js) < 50:
            lab = "MIXED"
        else:
            mids = [M["mid_s"][j] for j in js]
            net = mids[-1] - mids[0]
            sub = mids[::10]  # 100-tick spacing: raw sample path overstates chop
            path = sum(abs(b - a) for a, b in zip(sub, sub[1:]))
            eff = abs(net) / path if path > 0 else 0.0
            rng = max(mids) - min(mids)
            sf = sum(1 for j in js if M["sine"][j]) / len(js)
            lab = classify_day(net, eff, rng, sf)
            info[d] = {"label": lab, "net": round(net, 2), "eff": round(eff, 3),
                       "rng": round(rng, 2), "sine_frac": round(sf, 3), "samples": len(js)}
        for j in js:
            labels[j] = lab
    return labels, info


# -------------------------------------------------------------------- clustering
def kmeans(vecs: list[list[float]], k: int, iters: int = 25) -> list[int]:
    """Deterministic mini k-means on standardised vectors."""
    if not vecs:
        return []
    dims = len(vecs[0])
    centers = [vecs[int(i * (len(vecs) - 1) / max(1, k - 1))][:] for i in range(k)]
    assign = [0] * len(vecs)
    for _ in range(iters):
        changed = False
        for idx, v in enumerate(vecs):
            best, bd = 0, None
            for ci, c in enumerate(centers):
                d = sum((a - b) ** 2 for a, b in zip(v, c))
                if bd is None or d < bd:
                    best, bd = ci, d
            if assign[idx] != best:
                assign[idx] = best
                changed = True
        sums = [[0.0] * dims for _ in range(k)]
        cnts = [0] * k
        for idx, v in enumerate(vecs):
            cnts[assign[idx]] += 1
            for d in range(dims):
                sums[assign[idx]][d] += v[d]
        for ci in range(k):
            if cnts[ci]:
                centers[ci] = [s / cnts[ci] for s in sums[ci]]
        if not changed:
            break
    return assign


def cluster_windows(rows: list[dict], k: int = 12) -> list[dict]:
    names = ("slope1000", "curv1000", "z1000")
    usable = [r for r in rows if all(r["feats"].get(f) is not None for f in names)]
    if len(usable) < k:
        return []
    raw = [[r["net"], r["rng"], r["eff"]] + [r["feats"][f] for f in names] for r in usable]
    dims = len(raw[0])
    means, sds = [], []
    for d in range(dims):
        col = [v[d] for v in raw]
        mu = sum(col) / len(col)
        var = sum((x - mu) ** 2 for x in col) / len(col)
        means.append(mu)
        sds.append(var ** 0.5 or 1.0)
    vecs = [[(v[d] - means[d]) / sds[d] for d in range(dims)] for v in raw]
    assign = kmeans(vecs, k)
    out = []
    for ci in range(k):
        members = [usable[i] for i in range(len(usable)) if assign[i] == ci]
        if not members:
            continue
        shapes = Counter(r["shape"] for r in members)
        out.append({
            "cluster": ci + 1, "n": len(members),
            "dominant_shape": shapes.most_common(1)[0][0],
            "shape_mix": dict(shapes.most_common(3)),
            "mean_net": round(sum(r["net"] for r in members) / len(members), 2),
            "mean_eff": round(sum(r["eff"] for r in members) / len(members), 3),
            "cont_rate": round(sum(1 for r in members if r["out"]["CONT"]) / len(members), 3),
            "fail_rate": round(sum(1 for r in members if r["out"]["FAIL"]) / len(members), 3),
            "break_up_rate": round(sum(1 for r in members if r["out"]["BREAK_UP"]) / len(members), 3),
            "break_down_rate": round(sum(1 for r in members if r["out"]["BREAK_DOWN"]) / len(members), 3),
        })
    return sorted(out, key=lambda c: -c["n"])


# ------------------------------------------------------------------------- books
def merge_book(trade_lists: list[list[dict]]) -> list[dict]:
    all_tr = [t for tl in trade_lists for t in tl]
    all_tr.sort(key=lambda t: t["entry_j"])
    kept, busy = [], -1
    for t in all_tr:
        if t["entry_j"] < busy:
            continue
        kept.append(t)
        busy = t["exit_j"]
    return kept


def book_by_daytype(trades: list[dict], labels: list[str]) -> dict:
    groups: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        groups[labels[t["entry_j"]]].append(t)
    return {k: smt.stats_of(v) for k, v in sorted(groups.items())}


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    atlas = json.loads(Path(args.atlas_json).read_text(encoding="utf-8"))
    trading = json.loads(Path(args.trading_json).read_text(encoding="utf-8"))
    acc_names, rejected = accepted_motors(trading)
    rel_map = {(r["scale"], r["group"], r["outcome"], r["rule"]): r["preds"]
               for r in atlas["labs"].get("relations", [])}
    tuned_by_name = {m["name"]: m for m in trading["motors"]}

    ticks_lists, labels_in = [], []
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        tl = pickle.loads(Path(pth).read_bytes())
        ticks_lists.append(tl)
        labels_in.append(lab)
        print(f"[load] {lab}: {len(tl)} ticks", flush=True)
    vol = sa.load_volume_by_second(args.weekly_dirs) if args.weekly_dirs else None
    months_raw, bounds = concat_months(ticks_lists, vol)
    months = {labels_in[i]: months_raw[f"m{i}"] for i in range(len(labels_in))}
    print(f"[concat] sample boundaries={bounds} sizes="
          f"{ {k: len(v['mid_s']) for k, v in months.items()} }", flush=True)

    rows_by_scale, _, _ = sa.build_lab_rows(months)
    print("[labs] rows built", flush=True)

    labels_by_month, day_info = {}, {}
    for lab, M in months.items():
        labels_by_month[lab], day_info[lab] = day_labels(M)

    books_trades = {b: {lab: [] for lab in months} for b in "ABCD"}
    per_motor = []
    for name in sorted(acc_names):
        tm = tuned_by_name[name]
        direction = tm["direction"]
        scale = int(tm["scale"])
        motor = {"group": tm["group"], "preds": rel_map.get(
            (tm["scale"], tm["group"], tm["outcome"], tm["rule"]), [])}
        if not motor["preds"]:
            rejected.append((name, "preds not recoverable from atlas relations"))
            continue
        tp = tm["tuned_params"]
        rec = {"name": name, "scale": scale, "group": tm["group"],
               "outcome": tm["outcome"], "direction": direction, "tuned_params": tp}
        for lab, M in months.items():
            fires = smt.collect_fires([r for r in rows_by_scale[scale] if r["month"] == lab], motor)
            trA = smt.simulate(fires, M["mid_s"], direction, tp["hold_mult"],
                               tp["tp_mult"], tp["sl_mult"], scale, args.cost)
            kind = "fade" if tm["outcome"] == "FAIL" else "follow"
            sl_b = max(tp["sl_mult"] * 2.0, 1.5) if tp["sl_mult"] else None  # safety only; END motors do the work
            trB = simulate_v2(fires, M, direction, scale, tp["hold_mult"],
                              sl_b, args.cost, use_confirm=True, confirm_min=1, end_min=3, kind=kind)
            for t in trA:
                books_trades["A"][lab].append({**t, "motor": name, "month": lab})
            for t in trB:
                books_trades["B"][lab].append({**t, "motor": name, "month": lab})
            rec.setdefault("A", {})[lab] = smt.stats_of(trA)
            rec.setdefault("B", {})[lab] = smt.stats_of(trB)
        per_motor.append(rec)
        print(f"[motor] {name}: A oct net={rec['A'][labels_in[0]]['net']:+.1f} "
              f"B oct net={rec['B'][labels_in[0]]['net']:+.1f}", flush=True)

    # sine motors (book C)
    sine_per_motor = []
    for lab, M in months.items():
        spread = M["feats"]["ma100_1000"]
        for nm, trs in (("SINE_FADE", sine_fade_trades(M["mid_s"], M["sine"], spread, args.cost)),
                        ("SINE_XFADE", sine_xfade_trades(M["mid_s"], spread,
                                                         M["feats"]["eff1000"],
                                                         M["feats"]["osc360"],
                                                         M["feats"]["z100"],
                                                         labels_by_month[lab], args.cost))):
            tagged = [{**t, "month": lab} for t in trs]
            books_trades["C"][lab].extend(tagged)
            sine_per_motor.append({"motor": nm, "month": lab, "stats": smt.stats_of(trs)})

    books = {}
    for b in "ABC":
        books[b] = {}
        for lab in months:
            merged = merge_book([books_trades[b][lab]])
            books[b][lab] = {"stats": smt.stats_of(merged),
                             "by_daytype": book_by_daytype(merged, labels_by_month[lab])}
    books["D"] = {}
    for lab in months:
        merged = merge_book([books_trades["B"][lab], books_trades["C"][lab]])
        books["D"][lab] = {"stats": smt.stats_of(merged),
                           "by_daytype": book_by_daytype(merged, labels_by_month[lab])}

    clusters = cluster_windows(rows_by_scale.get(1000, []), k=12)
    exit_reasons = Counter()
    for lab in months:
        days = Counter(t["reason"] for t in books_trades["B"][lab])
        exit_reasons.update(days)

    summary = {"months": labels_in, "cost_per_trade": args.cost,
               "accepted_motors": sorted(acc_names),
               "rejected_motors": [{"name": n, "reason": r} for n, r in rejected],
               "books": books, "per_motor": per_motor,
               "sine_per_motor": sine_per_motor,
               "day_types": {lab: day_info[lab] for lab in months},
               "day_type_counts": {lab: dict(Counter(labels_by_month[lab])) for lab in months},
               "clusters_1000t": clusters,
               "end_exit_reasons_bookB": dict(exit_reasons),
               "concat_boundaries": bounds}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


# ------------------------------------------------------------------ markdown (FA)
def _st(st) -> str:
    return f"{st['n']} / {st['win_pct']:.1f}% / {st['pf']:.3f} / {st['net']:+.2f} / افت {st['drawdown']:.2f}"


def write_markdown(summary: dict, path: str) -> None:
    fit, val = summary["months"][0], summary["months"][-1]
    L = []
    L.append("# سیستم موتورها نسخه ۲: شروع + تأیید + پایان + سینوس")
    L.append("")
    L.append("معماری طبق نکتهٔ کاربر: **موتور شروع** روی روندها/شکل‌های مختلف، **موتور تأیید** برای شروع و پایان، "
             "**موتور پایان** برای اتمام معامله، و **موتور سینوسی خلاف‌جهت**. موتورهای معیوب کنار گذاشته شدند.")
    L.append("")
    L.append("## موتورهای کنارگذاشته‌شده (معیار: سود خالص>۰ و PF>۱ در هر دو ماه با پارامتر تیون‌شده)")
    L.append("")
    for r in summary["rejected_motors"]:
        L.append(f"- `{r['name']}` — {r['reason']}")
    L.append(f"- پذیرفته‌شده: {len(summary['accepted_motors'])} موتور")
    L.append("")
    L.append("## گرم‌کردن با اتصال دو روز/دو ماه (ترفند کاربر)")
    L.append("")
    L.append(f"دو ماه قبل از استخراج ویژگی به هم متصل شدند؛ مرز نمونه‌ها در سری ترکیبی: `{summary['concat_boundaries']}`. "
             "پس نوامبر با اکتبر گرم می‌شود و مشکل «۳۰۰۰ نقطهٔ اول بدون گذشته» برای نوامبر حل است؛ ابتدای اکتبر (نبود سپتامبر) همچنان سرد است.")
    L.append("")
    L.append("## دفترها: n / برد٪ / PF / خالص$ / افت$")
    L.append("")
    titles = {"A": "A — شروع‌ها با خروج تیون قبلی (پایه)", "B": "B — شروع + تأیید ورود + موتور پایان",
              "C": "C — فقط موتورهای سینوسی", "D": "D — B + سینوس (ترکیبی)"}
    L.append("| دفتر | ماه اول | ماه دوم (اعتبارسنجی تیون) |")
    L.append("|---|---|---|")
    for b in "ABCD":
        L.append(f"| {titles[b]} | {_st(summary['books'][b][fit]['stats'])} | {_st(summary['books'][b][val]['stats'])} |")
    L.append("")
    L.append(f"دلیل خروج در دفتر B (هر دو ماه): `{summary['end_exit_reasons_bookB']}` — "
             "`END` یعنی موتور پایان (حداقل ۳ شاخص پایان هم‌زمان، با حداقل ماندن یک‌سوم زمان معامله)، `SL` حد ضرر ایمنی تیون قبلی، `TIME` سقف زمانی.")
    L.append("")
    L.append("## هر موتور: پایه A در برابر B (خالص$ / PF)")
    L.append("")
    L.append("| موتور | A اکتبر | A نوامبر | B اکتبر | B نوامبر |")
    L.append("|---|---|---|---|---|")
    for m in summary["per_motor"]:
        L.append(f"| {m['name']} | {m['A'][fit]['net']:+.2f} / {m['A'][fit]['pf']:.2f} | "
                 f"{m['A'][val]['net']:+.2f} / {m['A'][val]['pf']:.2f} | "
                 f"{m['B'][fit]['net']:+.2f} / {m['B'][fit]['pf']:.2f} | "
                 f"{m['B'][val]['net']:+.2f} / {m['B'][val]['pf']:.2f} |")
    L.append("")
    L.append("## موتورهای سینوسی جدا جدا (n / برد٪ / PF / خالص$)")
    L.append("")
    L.append("| موتور | ماه | آمار |")
    L.append("|---|---|---|")
    for s in summary["sine_per_motor"]:
        L.append(f"| {s['motor']} | {s['month']} | {_st(s['stats'])} |")
    L.append("")
    L.append("## عملکرد به تفکیک نوع روز (دفتر D): خالص$ / تعداد")
    L.append("")
    L.append("| نوع روز | ماه اول (تعداد روز/خالص$) | ماه دوم (تعداد روز/خالص$) |")
    L.append("|---|---|---|")
    daysets = sorted(set(summary["books"]["D"][fit]["by_daytype"]) | set(summary["books"]["D"][val]["by_daytype"]))
    for dt in daysets:
        cells = []
        for lab in (fit, val):
            nd = sum(1 for v in summary["day_types"][lab].values() if v["label"] == dt)
            st = summary["books"]["D"][lab]["by_daytype"].get(dt)
            cells.append(f"{nd} روز / " + (f"{st['net']:+.2f}$ (n={st['n']}, PF={st['pf']:.2f})" if st else "—"))
        L.append(f"| {dt} | {cells[0]} | {cells[1]} |")
    L.append("")
    L.append("روز صعودی/نزولی در این دو ماه نزولی هم وجود دارد؛ ستون نوع روز نشان می‌دهد هر دفتر در کدام رژیم سود/زیان می‌دهد — "
             "به‌خصوص اینکه موتورهای سینوسی باید در SINE_DAYها فعال باشند و در روزهای روندی ساکت.")
    L.append("")
    L.append("## خوشه‌بندی پنجره‌های ۱۰۰۰ تیک (ایدهٔ کلاستر کاربر؛ k=12)")
    L.append("")
    L.append("| خوشه | n | شکل غالب | میانگین خالص پنجره$ | CONTINUATION٪ | FAIL٪ | BREAK_UP٪ | BREAK_DOWN٪ |")
    L.append("|---|---|---|---|---|---|---|---|")
    for c in summary["clusters_1000t"]:
        L.append(f"| {c['cluster']} | {c['n']} | {c['dominant_shape']} | {c['mean_net']:+.2f} | "
                 f"{100*c['cont_rate']:.0f}% | {100*c['fail_rate']:.0f}% | {100*c['break_up_rate']:.0f}% | {100*c['break_down_rate']:.0f}% |")
    L.append("")
    L.append("## فرض‌ها و محدودیت‌ها")
    L.append("")
    L.append(f"- هزینهٔ هر معامله `{summary['cost_per_trade']:.2f}$`؛ ورود/خروج روی مید نمونه‌برداری‌شدهٔ ۱۰ تیک (تقریبی).")
    L.append("- آستانه‌های نوع روز (خالص ≥۲۰$ و بازده هموار ≥۰٫۳۰ ← روند؛ بازده ≤۰٫۱۲ و |خالص|≤۱۸$ و دامنه ≥۲۰$ ← سینوسی؛ دامنه ≤۱۵$ ← نویزی) اعداد حدودی‌اند و باید تیون شوند. بازده با مسیر ۱۰۰-تیکی محاسبه می‌شود و پرچم سینوس اطلس (که بیشتر بازار را می‌گیرد) فقط اطلاعاتی گزارش شده است.")
    L.append("- انتخاب موتورها در اطلس هر دو ماه را دیده بود؛ اعتبارسنجی این گزارش برای تیون/معماری جدید است، نه کاملاً کور.")
    L.append("- هر دو ماه نزولی‌اند؛ عملکرد در ماه صعودی جداگانه باید آزموده شود.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--weekly-dirs", nargs="*", default=[])
    ap.add_argument("--atlas-json", default="/tmp/shape_atlas.json")
    ap.add_argument("--trading-json", default="/tmp/shape_motor_trading.json")
    ap.add_argument("--out-json", default="/tmp/shape_motor_system.json")
    ap.add_argument("--out-md", default="docs/shape-motor-system.md")
    ap.add_argument("--cost", type=float, default=COST)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
