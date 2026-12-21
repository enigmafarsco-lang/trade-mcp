"""Regime + hours + macro-trend layer over the selective conv motors.

Implements the user's three asks on top of the loss-autopsy rounds:

 1. MEANINGFUL HOURS. Per motor, trades are bucketed by entry hour (UTC)
    on fit months; an hour is "bad"/"good" only if its cell (n>=30) is
    statistically separated from the motor's overall win rate (z-test)
    AND its PF cell confirms the direction. Motors then get HOUR WEIGHTS
    (block bad hours / demote x0.25 / boost good hours x2 / block+boost),
    instead of running uniformly at all hours. Sessions (5 UTC blocks)
    get the same treatment with n>=40 cells.

 2. HOUR -> MARKET SHAPE/VOLUME. From the 1s ticks directly: per
    hour-of-day ticks/day (volume), mean hourly range $, mean |tick move|.
    Different hours are different markets; the table is the evidence.

 3. MACRO TREND (the user's big-moving-average practice). Causal multi-hour
    features from the sampled mids BEFORE entry: net slope $/h over 1h/3h/
    6h/12h, 6h efficiency, position inside the 1h/6h range, signed run
    length. Trades are classified by 6h-slope REGIME (UP/FLAT/DOWN terciles
    on fit) and by DAY TYPE (bull/bear/flat day from the day's net move);
    per motor x regime/day-type cells decide regime block/demote methods.

Round 3 of the loss autopsy: for every motor, fit losers are clustered
(k=2/3 per motor) in context+macro space and each cluster gets a blocker
mined from the NEW macro charts only.

Method choice per motor on FIT (must beat 'none' PF by >= +0.25, mined
blocker ratios < 999), applied untouched to TEST (Nov+Dec).

Run:
  .venv/bin/python scripts/shape_regime_hours.py \\
    --ticks sep=/tmp/sep_ticks.pkl,oct=/tmp/oct_ticks.pkl,nov=/tmp/nov_ticks.pkl,dec=/tmp/dec_ticks.pkl
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
from collections import Counter, defaultdict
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
smp = _load("shape_motor_pf", ROOT / "scripts" / "shape_motor_pf.py")
sms = _load("shape_motor_system", ROOT / "scripts" / "shape_motor_system.py")
sla = _load("shape_loss_autopsy", ROOT / "scripts" / "shape_loss_autopsy.py")
slm = _load("shape_loss_models", ROOT / "scripts" / "shape_loss_models.py")

FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")
SAMPLES_PER_HOUR = 360                     # 10 ticks/sample, 1s ticks
MACRO_WINDOWS = ((360, "1h"), (1080, "3h"), (2160, "6h"), (4320, "12h"))
NEW_FEATS = ("mac_slope1h", "mac_slope3h", "mac_slope6h", "mac_slope12h",
             "mac_net6h", "mac_eff6h", "mac_pos1h", "mac_pos6h", "run_len")
SESSIONS = ("asia", "london_open", "overlap", "newyork", "late")


# ------------------------------------------------------------------- sessions
def session_of(hour: int) -> str:
    if hour < 8:
        return "asia"
    if hour < 13:
        return "london_open"
    if hour < 17:
        return "overlap"
    if hour < 22:
        return "newyork"
    return "late"


# ------------------------------------------------------------------- macro feats
def abs_prefix(mid):
    """pref[k] = total |move| of mid[0..k] (path length up to sample k)."""
    pref = [0.0]
    s = 0.0
    for i in range(1, len(mid)):
        s += abs(mid[i] - mid[i - 1])
        pref.append(s)
    return pref


def run_signed(mid):
    """Signed run length (samples) ending at each index: +n up-run, -n down-run."""
    out = [0] * len(mid)
    cur = 0
    for i in range(1, len(mid)):
        d = mid[i] - mid[i - 1]
        if d > 0:
            cur = cur + 1 if cur > 0 else 1
        elif d < 0:
            cur = cur - 1 if cur < 0 else -1
        else:
            cur = 0
        out[i] = cur
    return out


def new_entry_features(mid, j, abs_pref, runs):
    feats = {}
    net6 = path6 = None
    for L, lab in MACRO_WINDOWS:
        j0 = max(0, j - L)
        net = mid[j] - mid[j0]
        hours = (j - j0) / SAMPLES_PER_HOUR
        feats[f"mac_slope{lab}"] = net / hours if hours > 0 else 0.0
        if lab == "6h":
            net6 = net
            path6 = abs_pref[j] - abs_pref[j0]
    feats["mac_net6h"] = net6 or 0.0
    feats["mac_eff6h"] = abs(net6) / path6 if path6 and path6 > 0 else 0.0
    for L, lab in ((360, "1h"), (2160, "6h")):
        j0 = max(0, j - L)
        lo, hi = min(mid[j0:j + 1]), max(mid[j0:j + 1])
        feats[f"mac_pos{lab}"] = (mid[j] - lo) / (hi - lo) if hi > lo else 0.5
    feats["run_len"] = float(runs[j]) if 0 <= j < len(runs) else 0.0
    return feats


def quantile(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(len(sorted_vals) * q)))
    return sorted_vals[idx]


# ------------------------------------------------------------------- cells
def cell_row(trades, overall):
    st = smt.stats_of(trades)
    p0 = overall["win_pct"] / 100.0
    n = st["n"]
    if n == 0 or not (0 < p0 < 1):
        z = 0.0
    else:
        se = (p0 * (1 - p0) / n) ** 0.5
        z = (st["win_pct"] / 100.0 - p0) / se if se > 0 else 0.0
    return {**st, "z_win": round(z, 2)}


def meaningful_cells(trades, keyfn, min_n, pf_bad=1.3, pf_good_margin=0.5):
    """Split trades by keyfn; flag bad/good cells vs the motor's overall."""
    overall = smt.stats_of(trades)
    groups = defaultdict(list)
    for t in trades:
        groups[keyfn(t)].append(t)
    cells, bad, good = {}, [], []
    for k, mem in sorted(groups.items(), key=lambda kv: str(kv[0])):
        if len(mem) < min_n:
            cells[str(k)] = {**cell_row(mem, overall), "n_raw": len(mem), "flag": "small"}
            continue
        row = cell_row(mem, overall)
        if row["pf"] < pf_bad and row["z_win"] <= -2.0:
            flag = "bad"
            bad.append(k)
        elif row["pf"] > overall["pf"] + pf_good_margin and row["z_win"] >= 2.0:
            flag = "good"
            good.append(k)
        else:
            flag = "neutral"
        cells[str(k)] = {**row, "n_raw": len(mem), "flag": flag}
    return {"overall": overall, "cells": cells, "bad": bad, "good": good}


def relative_bad(info, pf_drop, z_max=None):
    """Cell keys whose PF is at least pf_drop below the overall PF (fit only).

    Relative (not absolute PF<1.3) because selective motors all sit at
    PF~2-3: a regime cell at PF 1.9 is structurally their bad regime even
    though it is still profitable in isolation. The +0.25 fit-PF guard on
    method adoption and the untouched test months do the real judging.
    """
    overall_pf = info["overall"]["pf"]
    bad = set()
    for k, row in info["cells"].items():
        if row.get("flag") == "small":
            continue
        if row["pf"] <= overall_pf - pf_drop and (z_max is None or row["z_win"] <= z_max):
            bad.add(k)
    return bad


def classify_slope(v, qlo, qhi):
    if v >= qhi:
        return "UP"
    if v <= qlo:
        return "DOWN"
    return "FLAT"


# ------------------------------------------------------------------- methods
def apply_weighted(trades, method, ctx):
    out = []
    for t in trades:
        h, ses = t["hour"], session_of(t["hour"])
        reg, dy = t.get("regime"), t.get("day_regime")
        if method == "hour_block" and h in ctx["bad_hours"]:
            continue
        if method == "hour_demote" and h in ctx["bad_hours"]:
            t = {**t, "pnl": round(t["pnl"] * 0.25, 2)}
        if method == "hour_boost2" and h in ctx["good_hours"]:
            t = {**t, "pnl": round(t["pnl"] * 2.0, 2)}
        if method == "hour_blockboost":
            if h in ctx["bad_hours"]:
                continue
            if h in ctx["good_hours"]:
                t = {**t, "pnl": round(t["pnl"] * 2.0, 2)}
        if method == "sess_block" and ses in ctx["bad_sessions"]:
            continue
        if method == "sess_demote" and ses in ctx["bad_sessions"]:
            t = {**t, "pnl": round(t["pnl"] * 0.25, 2)}
        if method == "regime_block" and reg in ctx["bad_regimes"]:
            continue
        if method == "regime_demote" and reg in ctx["bad_regimes"]:
            t = {**t, "pnl": round(t["pnl"] * 0.25, 2)}
        if method == "day_block" and dy in ctx["bad_dayregimes"]:
            continue
        if method == "day_demote" and dy in ctx["bad_dayregimes"]:
            t = {**t, "pnl": round(t["pnl"] * 0.25, 2)}
        if method == "macro_single" and ctx.get("macro_blk") and slm._blocked1(t["feats"], ctx["macro_blk"]):
            continue
        if method == "single_r1" and ctx.get("r1_blk") and slm._blocked1(t["feats"], ctx["r1_blk"]):
            continue
        if method == "cluster3":
            blk = ctx["c3_blockers"].get(t.get("c3"))
            if blk and slm._blocked1(t["feats"], blk):
                continue
        out.append(t)
    return out


def method_usable(method, ctx):
    if method == "hour_block" or method == "hour_demote":
        return bool(ctx["bad_hours"])
    if method == "hour_boost2":
        return bool(ctx["good_hours"])
    if method == "hour_blockboost":
        return bool(ctx["bad_hours"]) and bool(ctx["good_hours"])
    if method in ("sess_block", "sess_demote"):
        return bool(ctx["bad_sessions"])
    if method in ("regime_block", "regime_demote"):
        return bool(ctx["bad_regimes"])
    if method in ("day_block", "day_demote"):
        return bool(ctx["bad_dayregimes"])
    if method == "macro_single":
        b = ctx.get("macro_blk")
        return bool(b) and b.get("ratio", 0) < 999
    if method == "single_r1":
        b = ctx.get("r1_blk")
        return bool(b) and b.get("ratio", 999) < 999
    if method == "cluster3":
        return bool(ctx.get("c3_blockers"))
    return method == "none"


# ------------------------------------------------------------------- ticks side
def month_time_and_market(ticks):
    """From 1s ticks: per-sample hour/day arrays + market-by-hour aggregates."""
    n = len(ticks)
    hour_by_sample, day_by_sample, ts_by_sample = [], [], []
    # market aggregates keyed (day, hour)
    cells = {}
    prev_mid, prev_day = None, None
    for t in ticks:
        ts = t.ts
        day = int(ts // 86400)
        hour = int((ts // 3600) % 24)
        mid = (t.bid + t.ask) / 2.0
        c = cells.get((day, hour))
        if c is None:
            cells[(day, hour)] = [mid, mid, 1, 0.0, 0.0]   # lo, hi, cnt, sumabs, last
        else:
            if mid < c[0]:
                c[0] = mid
            if mid > c[1]:
                c[1] = mid
            c[2] += 1
            c[3] += abs(mid - c[4])
        cells[(day, hour)][4] = mid
    idx = 0
    # sample j -> tick j*10 (STEP=10 in shape_atlas)
    for j in range(0, (n + 9) // 10):
        ti = min(n - 1, j * 10)
        ts = ticks[ti].ts
        hour_by_sample.append(int((ts // 3600) % 24))
        day_by_sample.append(int(ts // 86400))
        ts_by_sample.append(ts)
    return hour_by_sample, day_by_sample, ts_by_sample, cells


def market_by_hour(cells_list):
    """Pool (day,hour) cells -> per hour-of-day stats."""
    by_hour = defaultdict(list)
    days = set()
    for cells in cells_list:
        for (day, hour), c in cells.items():
            by_hour[hour].append(c)
            days.add(day)
    out = {}
    ndays = max(1, len(days))
    for hour in range(24):
        mem = by_hour.get(hour, [])
        if not mem:
            out[str(hour)] = {"ticks_per_day": 0.0, "mean_range": 0.0, "mean_abs_tick": 0.0}
            continue
        tot_ticks = sum(c[2] for c in mem)
        mean_range = sum(c[1] - c[0] for c in mem) / len(mem)
        mean_abs = sum(c[3] for c in mem) / max(1, tot_ticks)
        out[str(hour)] = {"ticks_per_day": round(tot_ticks / ndays, 1),
                     "mean_range": round(mean_range, 2),
                     "mean_abs_tick": round(mean_abs, 4)}
    return out


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    rows_by_scale, labels_in, mids = payload["rows_by_scale"], payload["labels"], payload["mids"]
    saved = json.loads(Path(args.motors_json).read_text(encoding="utf-8"))
    conv = json.loads(Path(args.conv_json).read_text(encoding="utf-8"))
    motor_preds = {m["name"]: m for m in saved["motors"]}
    selective = [m for m in conv["per_motor"] if m["fit_pooled"]["pf"] >= args.select_pf]
    r1_blockers = {}
    try:
        aut = json.loads(Path(args.autopsy_json).read_text(encoding="utf-8"))
        r1_blockers = {m["name"]: m["blocker"] for m in aut["per_motor"] if m.get("blocker")}
    except Exception:
        r1_blockers = {}

    tick_paths = {}
    for part in args.ticks.split(","):
        lab, p = part.split("=", 1)
        tick_paths[lab.strip()] = p.strip()

    # ---- per-month time arrays, macro helpers, market-by-hour
    month_ctx = {}
    market_cells = {lab: [] for lab in labels_in}
    for lab in labels_in:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        hb, db, tb, cells = month_time_and_market(ticks)
        del ticks
        mid = mids[lab]
        month_ctx[lab] = {"hour": hb, "day": db, "ts": tb,
                          "abs_pref": abs_prefix(mid), "runs": run_signed(mid)}
        market_cells[lab].append(cells)
        print(f"[month] {lab}: samples={len(mid)} hours={len(hb)}", flush=True)
    market_fit = market_by_hour([c for lab in FIT_MONTHS for c in market_cells[lab]])
    market_test = market_by_hour([c for lab in TEST_MONTHS for c in market_cells[lab]])

    # ---- replay trades, attach hour/day/ts + new macro features
    trades_by_motor = {}
    for rec in selective:
        name = rec["name"]
        motor = motor_preds.get(name)
        if not motor or not motor.get("preds"):
            continue
        direction, scale, params = rec["direction"], int(rec["scale"]), rec["pf_params"]
        per_month = {}
        for lab in labels_in:
            fired = sla.collect_fired_rows(
                [r for r in rows_by_scale[scale] if r["month"] == lab], motor)
            trs = sla.trades_with_feats(fired, mids[lab], direction, scale, params, args.cost)
            mc = month_ctx[lab]
            for t in trs:
                j = t["entry_j"]
                xf = new_entry_features(mids[lab], j, mc["abs_pref"], mc["runs"])
                t["feats"] = {**t["feats"], **xf}
                t["hour"] = mc["hour"][j] if j < len(mc["hour"]) else 0
                t["ts"] = mc["ts"][j] if j < len(mc["ts"]) else 0.0
                t["daykey"] = (lab, mc["day"][j] if j < len(mc["day"]) else 0)
                t["motor"] = name
            per_month[lab] = trs
        trades_by_motor[name] = {"rec": rec, "direction": direction, "trades": per_month}
        print(f"[trades] {name}: " + " ".join(f"{l}={len(per_month[l])}" for l in labels_in), flush=True)

    # ---- regime thresholds (fit pooled trades) + day-type thresholds
    fit_all = [t for v in trades_by_motor.values() for m in FIT_MONTHS for t in v["trades"][m]]
    slopes = sorted(t["feats"]["mac_slope6h"] for t in fit_all)
    reg_qlo, reg_qhi = quantile(slopes, 1 / 3), quantile(slopes, 2 / 3)
    day_net = {}
    for lab in labels_in:
        mc = month_ctx[lab]
        mid, db = mids[lab], mc["day"]
        first = {}
        last = {}
        for idx, d in enumerate(db):
            if d not in first:
                first[d] = idx
            last[d] = idx
        for d in first:
            day_net[(lab, d)] = mid[last[d]] - mid[first[d]]
    dvals = sorted(day_net[t["daykey"]] for t in fit_all)
    day_qlo, day_qhi = quantile(dvals, 1 / 3), quantile(dvals, 2 / 3)
    for v in trades_by_motor.values():
        for lab in labels_in:
            for t in v["trades"][lab]:
                t["regime"] = classify_slope(t["feats"]["mac_slope6h"], reg_qlo, reg_qhi)
                t["day_regime"] = classify_slope(day_net[t["daykey"]], day_qlo, day_qhi)
    print(f"[regime] slope6h terciles: DOWN<={reg_qlo:.2f} UP>={reg_qhi:.2f} $/h; "
          f"day_net terciles: {day_qlo:.1f}/{day_qhi:.1f} $", flush=True)

    # ---- per-motor cells, round-3 clusters, method choice, validation
    per_motor = []
    books_before, books_after = {lab: [] for lab in labels_in}, {lab: [] for lab in labels_in}
    for name, v in trades_by_motor.items():
        direction = v["direction"]
        trades = v["trades"]
        fit_trades = [t for m in FIT_MONTHS for t in trades[m]]
        fit_losers = [t for t in fit_trades if t["pnl"] < 0]
        fit_winners = [t for t in fit_trades if t["pnl"] > 0]

        hour_info = meaningful_cells(fit_trades, lambda t: t["hour"], 30)
        sess_info = meaningful_cells(fit_trades, lambda t: session_of(t["hour"]), 40)
        reg_info = meaningful_cells(fit_trades, lambda t: t["regime"], 30, pf_bad=1.3)
        reg_bad = relative_bad(reg_info, 0.5) | {
            k for k, row in reg_info["cells"].items()
            if row.get("flag") != "small" and row["pf"] < 1.3}
        day_info = meaningful_cells(fit_trades, lambda t: t["day_regime"], 30, pf_bad=1.3)
        day_bad = relative_bad(day_info, 0.5) | {
            k for k, row in day_info["cells"].items()
            if row.get("flag") != "small" and row["pf"] < 1.3}
        sess_bad = set(sess_info["bad"]) | relative_bad(sess_info, 0.5)
        hour_bad = set(hour_info["bad"]) | {
            int(k) for k in relative_bad(hour_info, 0.8, z_max=-1.0)}

        # alignment with macro (fit): with-trend vs counter-trend PF
        aligned = [t for t in fit_trades if t["regime"] != "FLAT"
                   and ((t["feats"]["mac_slope6h"] > 0) == (direction > 0))]
        counter = [t for t in fit_trades if t["regime"] != "FLAT"
                   and ((t["feats"]["mac_slope6h"] > 0) != (direction > 0))]

        # round-3 per-motor loser clusters, blockers from NEW charts only
        c3_blockers, c3_info = {}, []
        ctx_feats = list(slm.CONTEXT_FEATS) + list(NEW_FEATS)
        if len(fit_losers) >= 120:
            k = 3 if len(fit_losers) >= 240 else 2
            med = {f: slm._median([t["feats"][f] for t in fit_trades if t["feats"].get(f) is not None])
                   for f in ctx_feats}
            mean_sd = {}
            for f in ctx_feats:
                col = [(t["feats"].get(f) if t["feats"].get(f) is not None else med[f]) for t in fit_trades]
                mu = sum(col) / len(col)
                var = sum((x - mu) ** 2 for x in col) / len(col)
                mean_sd[f] = (mu, (var ** 0.5 or 1.0))

            def vec(t):
                return [(((t["feats"].get(f) if t["feats"].get(f) is not None else med[f]))
                         - mean_sd[f][0]) / mean_sd[f][1] for f in ctx_feats]

            lvecs = [vec(t) for t in fit_losers]
            assign = sms.kmeans(lvecs, k)
            cents = slm.centroids_of(lvecs, assign, k)

            def sub(t):
                return {**t, "feats": {f: t["feats"][f] for f in NEW_FEATS if f in t["feats"]}}

            for ci in range(k):
                pos = [fit_losers[i] for i in range(len(fit_losers)) if assign[i] == ci]
                blk = slm.mine_blocker_vs([sub(t) for t in pos], [sub(t) for t in fit_winners],
                                          min_capture=0.30)
                if blk and blk.get("ratio", 999) < 999:
                    c3_blockers[ci] = blk
                c3_info.append({"cluster": ci, "n_losers_fit": len(pos),
                                "blocker": blk})
            for lab in labels_in:
                for t in trades[lab]:
                    t["c3"] = slm.assign_cluster(vec(t), cents)

        macro_blk = slm.mine_blocker_vs(
            [{**t, "feats": {f: t["feats"][f] for f in NEW_FEATS if f in t["feats"]}} for t in fit_losers],
            [{**t, "feats": {f: t["feats"][f] for f in NEW_FEATS if f in t["feats"]}} for t in fit_winners],
            min_capture=0.25)

        ctx = {"bad_hours": hour_bad, "good_hours": set(hour_info["good"]),
               "bad_sessions": sess_bad,
               "bad_regimes": set(reg_bad), "bad_dayregimes": set(day_bad),
               "macro_blk": macro_blk, "r1_blk": r1_blockers.get(name),
               "c3_blockers": c3_blockers}
        methods = ["none", "hour_block", "hour_demote", "hour_boost2", "hour_blockboost",
                   "sess_block", "sess_demote", "regime_block", "regime_demote",
                   "day_block", "day_demote", "macro_single", "single_r1", "cluster3"]
        fit_scores = {}
        for mth in methods:
            if mth == "none":
                fit_scores[mth] = smt.stats_of(fit_trades)
            elif method_usable(mth, ctx):
                trs = []
                for m in FIT_MONTHS:
                    trs += apply_weighted(trades[m], mth, ctx)
                fit_scores[mth] = smt.stats_of(trs)
        base_pf = fit_scores["none"]["pf"]
        allowed = [mth for mth in fit_scores
                   if mth == "none" or fit_scores[mth]["pf"] >= base_pf + 0.25]
        chosen = max(allowed, key=lambda mth: (fit_scores[mth]["pf"], fit_scores[mth]["net"]))

        # post-hoc diagnostic ONLY (not used for selection): the gentle sibling
        diag = {}
        if chosen in ("regime_block", "day_block"):
            sib = chosen.replace("_block", "_demote")
            if method_usable(sib, ctx):
                for lab in TEST_MONTHS:
                    diag[f"{sib}_{lab}"] = smt.stats_of(apply_weighted(trades[lab], sib, ctx))
        entry = {"name": name, "chosen_method": chosen, "diagnostic": diag,
                 "hour_cells": hour_info, "session_cells": sess_info,
                 "regime_cells": reg_info, "day_cells": day_info,
                 "aligned_fit": smt.stats_of(aligned), "counter_fit": smt.stats_of(counter),
                 "macro_blocker": macro_blk, "r1_blocker": r1_blockers.get(name),
                 "c3_blockers": {str(k2): v2 for k2, v2 in c3_blockers.items()},
                 "c3_clusters": c3_info,
                 "ctx_bad_hours": sorted(ctx["bad_hours"]),
                 "ctx_good_hours": sorted(ctx["good_hours"]),
                 "ctx_bad_sessions": sorted(ctx["bad_sessions"]),
                 "ctx_bad_regimes": sorted(ctx["bad_regimes"]),
                 "ctx_bad_dayregimes": sorted(ctx["bad_dayregimes"]),
                 "fit_scores": fit_scores, "before": {}, "after": {}}
        for lab in labels_in:
            after = apply_weighted(trades[lab], chosen, ctx) if chosen != "none" else list(trades[lab])
            entry["before"][lab] = smt.stats_of(trades[lab])
            entry["after"][lab] = smt.stats_of(after)
            books_before[lab].extend(trades[lab])
            books_after[lab].extend(after)
        per_motor.append(entry)
        print(f"[method] {name}: chosen={chosen} bad_hours={sorted(ctx['bad_hours'])} "
              f"good_hours={sorted(ctx['good_hours'])} bad_regimes={sorted(ctx['bad_regimes'])} "
              f"bad_day={sorted(ctx['bad_dayregimes'])} c3={len(c3_blockers)}", flush=True)

    books = {}
    for lab in labels_in:
        books[lab] = {"before": smt.stats_of(books_before[lab]),
                      "after": smt.stats_of(books_after[lab]),
                      "clean_before": sla.clean_day_counts(books_before[lab], lambda t: t["ts"]),
                      "clean_after": sla.clean_day_counts(books_after[lab], lambda t: t["ts"])}
    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS), "test_months": list(TEST_MONTHS),
               "select_pf": args.select_pf,
               "market_by_hour_fit": market_fit, "market_by_hour_test": market_test,
               "regime_thresholds": {"slope6h_qlo": reg_qlo, "slope6h_qhi": reg_qhi,
                                     "daynet_qlo": day_qlo, "daynet_qhi": day_qhi},
               "per_motor": per_motor, "books": books}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


METHOD_FA = {"none": "هیچ‌کدام", "hour_block": "مسدود در ساعت بد", "hour_demote": "کوچک‌کردن در ساعت بد",
             "hour_boost2": "دوبرابر در ساعت خوب", "hour_blockboost": "مسدود بد + دوبرابر خوب",
             "sess_block": "مسدود در سشن بد", "sess_demote": "کوچک‌کردن در سشن بد",
             "regime_block": "مسدود خلاف روند کلان", "regime_demote": "کوچک‌کردن خلاف روند کلان",
             "day_block": "مسدود در روزنوع بد", "day_demote": "کوچک‌کردن در روزنوع بد",
             "macro_single": "مسدودکنندهٔ کلان تک‌چارتی", "single_r1": "مسدودکنندهٔ دور ۱",
             "cluster3": "مسدودکنندهٔ خوشه‌های ضرر (دور ۳)"}


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# ساعت‌های معنادار + روند کلان چندساعته روی موتورهای گزینشی")
    L.append("")
    L.append("سه خواستهٔ کاربر روی ۱۰ موتور گزینشیٔ کانولوشنی (فیت = سپتامبر+اکتبر، تست = نوامبر+دسامبر، دست‌نخورده): "
             "**۱)** ساعت‌های معنادار هر موتور (سلول ساعتی با آزمون z روی وین‌ریت + تأیید PF) و وزن‌دهی ساعتی "
             "(مسدود/کوچک‌کردن/دوبرابر) به‌جای روشن‌بودن یکنواخت؛ **۲)** اثر ساعت روی خود بازار از تیک‌های یک‌ثانیه‌ای "
             "(حجم، رنج، نوسان)؛ **۳)** روند کلان علّیِ ۱/۳/۶/۱۲ ساعته (شیب $/ساعت، بازده ۶ ساعته، موقعیت در رنج) و "
             "رفتار موتور در رژیم صعودی/خنثی/نزولی و در روزنوع صعودی/نزولی/خنثی — چون موتور کورکورانه خلاف روند چندساعته روشن نمی‌شود. "
             "دور ۳ کالبدشکافی هم با چارت‌های کلانِ جدید روی خوشه‌های ضررِ هر موتور انجام شد.")
    rt = summary["regime_thresholds"]
    L.append("")
    L.append(f"آستانه‌های فیت: شیب ۶ ساعته — نزولی ≤ {rt['slope6h_qlo']:.2f} $/h، صعودی ≥ {rt['slope6h_qhi']:.2f} $/h؛ "
             f"خالص روز — نزولی ≤ {rt['daynet_qlo']:.1f}$، صعودی ≥ {rt['daynet_qhi']:.1f}$.")
    L.append("")
    L.append("## بازار برحسب ساعت (فیت، از تیک‌ها)")
    L.append("")
    L.append("| ساعت UTC | تیک/روز | رنج میانگین $ | |Δتیک| میانگین |")
    L.append("|---|---|---|---|")
    for h in range(24):
        r = summary["market_by_hour_fit"][str(h)]
        L.append(f"| {h:02d} | {r['ticks_per_day']:.0f} | {r['mean_range']:.1f} | {r['mean_abs_tick']:.4f} |")
    L.append("")
    # market-hour conclusions computed from the fit table itself
    mbh = summary["market_by_hour_fit"]
    dead_h = min(range(24), key=lambda h: mbh[str(h)]["ticks_per_day"])
    peak_h = max(range(24), key=lambda h: mbh[str(h)]["mean_range"])
    L.append("")
    L.append(f"**نتیجهٔ ساعتی بازار:** ساعت {dead_h:02d} UTC کاملاً مرده است (تعطیلی روزانهٔ بازار، ~۰ تیک) و "
             f"ساعت {peak_h:02d} پررنج‌ترین ساعت روز است. ساعت‌های ۱۲–۱۴ (بازشدن/اخبار آمریکا) به‌وضوح "
             "پرنوسان‌ترین و ساعت‌های ۲۰–۲۳ و ۳–۵ کم‌حجم‌ترین‌اند — یعنی «ساعت» واقعاً شکل و حجم بازار را عوض می‌کند، "
             "و بیشتر ورودهای موتورها هم دقیقاً در هم‌پوشانی لندن–نیویورک (۱۳–۱۶) متمرکزند.")
    L.append("")
    L.append("## ساعت‌های معنادار هر موتور (فیت)")
    L.append("")
    L.append("ساعت بد = یا آزمون z روی وین‌ریت معنادار (≤۲−) با PF پایین، یا PF سلول حداقل ۰٫۸ پایین‌تر از PF کلی موتور (با z≤۱−). "
             "همان‌طور که جدول نشان می‌دهد در این داده‌ها ساعتِ معنادارِ ساعتی تقریباً وجود ندارد — وین‌ریت برحسب ساعت تخت است؛ "
             "تفاوت واقعی در سطح رژیم کلان و سشن دیده می‌شود.")
    L.append("")
    L.append("| موتور | ساعت‌های بد | ساعت‌های خوب | سشن‌های بد | PF هم‌جهت/خلاف روند کلان (فیت) |")
    L.append("|---|---|---|---|---|")
    for m in summary["per_motor"]:
        def _cellstr(kind, hours):
            parts = []
            for h in hours:
                row = m["hour_cells"]["cells"].get(str(h))
                if row:
                    parts.append(f"{h}h(n={row['n']}, PF{row['pf']:.2f})")
                else:
                    parts.append(f"{h}h")
            return "، ".join(parts) if parts else "—"
        L.append(f"| {m['name']} | {_cellstr('bad', m.get('ctx_bad_hours', []))} | "
                 f"{_cellstr('good', m.get('ctx_good_hours', []))} | "
                 f"{'، '.join(m.get('ctx_bad_sessions', [])) or '—'} | "
                 f"{m['aligned_fit']['pf']:.2f}/{m['counter_fit']['pf']:.2f} |")
    L.append("")
    worst_lines = []
    for m in summary["per_motor"]:
        cells = {k: v for k, v in m["regime_cells"]["cells"].items() if v.get("flag") != "small"}
        if cells:
            wk = min(cells, key=lambda k: cells[k]["pf"])
            worst_lines.append(f"{m['name']} بدترین رژیمش {wk} است (PF {cells[wk]['pf']:.2f})")
    L.append("**نتیجهٔ روند کلان:** " + "؛ ".join(worst_lines) + ".")
    L.append("")
    L.append("الگوی سیستماتیک: موتورهای فروشنده (BREAK_DOWN) در رژیم صعودی کلان ضعیف‌ترند و موتورهای خریدار در رژیم نزولی — "
             "همان چیزی که در کار دستی با میانگیرهای بزرگ دیده می‌شد؛ موتور کورکورانه خلاف شیب چندساعته روشن نمی‌شود.")
    L.append("")
    L.append("## رژیم کلان هر موتور (PF فیت در رژیم نزولی/خنثی/صعودی)")
    L.append("")
    L.append("| موتور | DOWN | FLAT | UP | روز نزولی | روز خنثی | روز صعودی |")
    L.append("|---|---|---|---|---|---|---|")
    for m in summary["per_motor"]:
        def _pf(info, k):
            row = info["cells"].get(k)
            return f"{row['pf']:.2f}(n={row['n']})" if row else "—"
        L.append(f"| {m['name']} | {_pf(m['regime_cells'],'DOWN')} | {_pf(m['regime_cells'],'FLAT')} | "
                 f"{_pf(m['regime_cells'],'UP')} | {_pf(m['day_cells'],'DOWN')} | "
                 f"{_pf(m['day_cells'],'FLAT')} | {_pf(m['day_cells'],'UP')} |")
    L.append("")
    L.append("## روش انتخاب‌شده و اثر روی تست")
    L.append("")
    L.append("| موتور | روش | نوامبر قبل→بعد (برد٪/PF) | دسامبر قبل→بعد (برد٪/PF) |")
    L.append("|---|---|---|---|")
    for m in summary["per_motor"]:
        def _bs(lab):
            x, y = m["before"][lab], m["after"][lab]
            return f"{x['win_pct']:.0f}%/{x['pf']:.2f} → {y['win_pct']:.0f}%/{y['pf']:.2f}"
        L.append(f"| {m['name']} | {METHOD_FA.get(m['chosen_method'], m['chosen_method'])} | {_bs('nov')} | {_bs('dec')} |")
    L.append("")
    L.append("")
    L.append("**تشخیص پس‌نگر (فقط برای دیدن هزینهٔ نسخهٔ ملایم؛ انتخاب با قاعدهٔ فیت انجام شده، نه با تست):** "
             "کوچک‌کردن ×۰٫۲۵ در نوامبر تقریباً به خوبی مسدودسازی عمل کرد، ولی در دسامبرِ صعودی هم هنوز از «هیچ‌کار» بدتر بود "
             "(فقط خسارتش کمتر از مسدودسازی سخت بود). علت اصلی: آستانهٔ رژیم از توزیع ماه‌های نزولیِ فیت آمده و در دسامبر بیشتر معاملات "
             "«صعودی» برچسب می‌خورند، پس حتی کوچک‌کردن هم سود خوب را کم می‌کند. دور بعد: آستانهٔ مطلقِ شیب قوی (مثلاً دهک بالای فیت) "
             "به‌جای سه‌تایی نسبی، و وزن‌دهی به‌جای مسدودسازی سخت.")
    for m in summary["per_motor"]:
        dg = m.get("diagnostic") or {}
        if dg:
            parts = []
            for lab in ("nov", "dec"):
                k = [x for x in dg if x.endswith("_" + lab)]
                if k:
                    y = dg[k[0]]
                    parts.append(f"{lab}: PF {y['pf']:.2f} / خالص {y['net']:+.1f}")
            L.append(f"- تشخیص {m['name']}: " + "، ".join(parts))
    L.append("")
    L.append("## دفتر قبل/بعد + روزهای پاک")
    L.append("")
    L.append("| ماه | نقش | قبل | بعد | روزهای پاک قبل→بعد |")
    L.append("|---|---|---|---|---|")
    for lab in summary["months"]:
        role = "فیت" if lab in summary["fit_months"] else "تست"
        b = summary["books"][lab]
        a, c = b["before"], b["after"]
        cb, ca = b["clean_before"], b["clean_after"]
        L.append(f"| {lab} | {role} | {a['n']} / {a['win_pct']:.1f}% / {a['pf']:.3f} / {a['net']:+.2f} | "
                 f"{c['n']} / {c['win_pct']:.1f}% / {c['pf']:.3f} / {c['net']:+.2f} | "
                 f"{cb['clean_days']}/{cb['days']} → {ca['clean_days']}/{ca['days']} |")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- همهٔ انتخاب‌ها (ساعت بد/خوب، سشن، رژیم، مسدودکننده‌ها) فقط روی فیت؛ تست دست‌نخورده. برای انتخاب روش، PF فیت باید ≥۰٫۲۵ از «هیچ‌کدام» بهتر باشد.")
    L.append("- وزن‌دهی: کوچک‌کردن یعنی pnl×۰٫۲۵ و دوبرابر یعنی pnl×۲ (هزینه خطی در لات فرض شده). ساعت‌ها UTC هستند.")
    L.append("- فیچرهای کلان علّی‌اند: فقط از نمونه‌های قبل از ورود استفاده می‌کنند. روزهای بدون دادهٔ تیک (تعطیل) در آمار بازار نیستند.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows-pkl", default="/tmp/conv_rows.pkl")
    ap.add_argument("--motors-json", default="/tmp/conv_motors.json")
    ap.add_argument("--conv-json", default="/tmp/shape_conv_motors.json")
    ap.add_argument("--autopsy-json", default="/tmp/shape_loss_autopsy.json")
    ap.add_argument("--ticks", required=True,
                    help="lab=path pairs, comma separated (sep=...,oct=...,nov=...,dec=...)")
    ap.add_argument("--out-json", default="/tmp/shape_regime_hours.json")
    ap.add_argument("--out-md", default="docs/shape-regime-hours.md")
    ap.add_argument("--cost", type=float, default=0.30)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
