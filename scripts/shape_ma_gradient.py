"""Review of the legacy MA-cross/gradient system + direction confirmation.

The user's original engine (src/trade_mcp/candle_replay.py, cross_mode) is
audited and rebuilt:

PART A — legacy audit on RAW 1s ticks with the real replay_tick_stream:
  plain MA1/MA2 cross (20/100 ticks) vs each gate switched on alone
  (ma_dir_align_entry, ma_dir_oppose_entry, grad_sum gate with a fit-percentile
  threshold, MA3 no-cross oscillation blocker) and combined, +child trade,
  +invert_direction. Best-day PF is reported (the user's "PF 30 / infinite
  days" observation).

PART B — faithful sampled-mid (10-tick) translation of the same logic with
  grid mining on fit (Sep+Oct): MA pairs x grad-sum thresholds x
  align/oppose/any checkbox x cross-count oscillation limit; exit at the
  opposite cross (long holds, up to a 720-sample cap). Gate effects are also
  averaged over the whole grid (robust ablation, not just the winner).

PART C — direction confirmation on the selective conv motors: gradient
  alignment (MA10/MA50 slopes at entry) variants skip/flip misaligned, and
  full inversion (a systematically losing detector traded backwards).

PART D — pyramiding children on the long-lived MA mothers (legacy child rule
  extended to several children with spacing), fit-tuned, test-validated.

Run:
  .venv/bin/python scripts/shape_ma_gradient.py \
    --ticks sep=/tmp/sep_ticks.pkl,oct=/tmp/oct_ticks.pkl,nov=/tmp/nov_ticks.pkl,dec=/tmp/dec_ticks.pkl
"""
from __future__ import annotations

import argparse
import bisect
import importlib.util
import json
import pickle
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


smt = _load("shape_motor_trading", ROOT / "scripts" / "shape_motor_trading.py")
sla = _load("shape_loss_autopsy", ROOT / "scripts" / "shape_loss_autopsy.py")

FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")
PAIRS = ((2, 10), (5, 20), (10, 50), (20, 100), (50, 200), (100, 400))  # samples
COST = 0.30


# ------------------------------------------------------------------- helpers
def pf_stats(pnls):
    n = len(pnls)
    if n == 0:
        return {"n": 0, "win_pct": 0.0, "pf": 0.0, "net": 0.0}
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    return {"n": n, "win_pct": round(100.0 * sum(1 for p in pnls if p > 0) / n, 1),
            "pf": round(gp / gl, 3) if gl > 0 else 999.0,
            "net": round(sum(pnls), 2)}


def best_day_pf(day_pnls):
    best, inf_days = 0.0, 0
    for pnls in day_pnls.values():
        if len(pnls) < 5:
            continue
        gp = sum(p for p in pnls if p > 0)
        gl = -sum(p for p in pnls if p < 0)
        if gl == 0 and gp > 0:
            inf_days += 1
        elif gl > 0:
            best = max(best, gp / gl)
    return {"best_day_pf": round(best, 2), "all_win_days": inf_days}


def prefix_of(arr):
    pref = [0.0]
    s = 0.0
    for v in arr:
        s += v
        pref.append(s)
    return pref


def ma_array(pref, period, n):
    out = [None] * n
    for j in range(period - 1, n):
        out[j] = (pref[j + 1] - pref[j + 1 - period]) / period
    return out


# ------------------------------------------------------------------- PART A
def tick_mids(ticks):
    return [(t.bid + t.ask) / 2.0 for t in ticks]


def grad_sum_series(mid, ma_period=20, lookback=4, avg_n=50, sum_points=1000):
    """Legacy |جمع متوسط گرادیان|: ΔMA(lookback) averaged over avg_n, summed
    over sum_points. Returns list aligned to samples (None early)."""
    n = len(mid)
    pref = prefix_of(mid)
    ma = ma_array(pref, ma_period, n)
    d1 = [0.0] * n
    for j in range(n):
        if j >= lookback and ma[j] is not None and ma[j - lookback] is not None:
            d1[j] = ma[j] - ma[j - lookback]
    dpref = prefix_of(d1)
    ga = [0.0] * n
    ok_from = ma_period - 1 + lookback + avg_n - 1
    for j in range(ok_from, n):
        ga[j] = (dpref[j + 1] - dpref[j + 1 - avg_n]) / avg_n
    gpref = prefix_of(ga)
    out = [None] * n
    for j in range(ok_from + sum_points - 1, n):
        out[j] = gpref[j + 1] - gpref[j + 1 - sum_points]
    return out


def legacy_audit(tick_paths, labels_in):
    from trade_mcp.candle_replay import replay_tick_stream

    # fit-percentile threshold for |grad sum| (pooled Sep+Oct, stride-sampled)
    gs_vals = []
    for lab in FIT_MONTHS:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        gs = grad_sum_series(tick_mids(ticks))
        gs_vals += [abs(v) for i, v in enumerate(gs) if v is not None and i % 7 == 0]
        del ticks
    gs_vals.sort()
    thr70 = gs_vals[int(len(gs_vals) * 0.70)]
    print(f"[legacy] grad_sum |GS| fit p70 = {thr70:.6f}", flush=True)

    gs100_vals = []
    for lab in FIT_MONTHS:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        gs = grad_sum_series(tick_mids(ticks), ma_period=100)
        gs100_vals += [abs(v) for i, v in enumerate(gs) if v is not None and i % 7 == 0]
        del ticks
    gs100_vals.sort()
    thr70_100 = gs100_vals[int(len(gs100_vals) * 0.70)]
    print(f"[legacy] grad_sum100 |GS| fit p70 = {thr70_100:.6f}", flush=True)

    def cfg(fast, slow, **kw):
        d = dict(cross_mode=True, ma_period=fast, ma_exit_period=slow,
                 direction_lookback_ticks=4, cfar_diff_threshold=0.0,
                 commission_round_turn_per_lot=30.0, lot=0.01,
                 usd_per_price_unit_per_lot=100.0)
        d.update(kw)
        return d
    # MA3 is the SLOW reference chart: it must cross MA2/MA1 rarely (trend
    # turns), otherwise the no-cross window always blocks every entry.
    nocross = dict(nocross_entry_on=True, nocross_entry_ma3_ma2_ticks=3600,
                   nocross_entry_ma3_ma1_ticks=3600, ma3_period=1000)
    gs20 = {"grad_avg_n": 50, "grad_sum_points": 1000, "grad_sum_threshold": thr70}
    gs100 = {"grad_avg_n": 50, "grad_sum_points": 1000, "grad_sum_threshold": thr70_100}
    configs = {
        "plain": cfg(20, 100),
        "align": cfg(20, 100, ma_dir_align_entry=True),
        "gradsum": cfg(20, 100, **gs20),
        "fast_all": cfg(20, 100, ma_dir_align_entry=True, **gs20, **nocross),
        "slow_plain": cfg(100, 500),
        "slow_align": cfg(100, 500, ma_dir_align_entry=True),
        "slow_all": cfg(100, 500, ma_dir_align_entry=True, **gs100, **nocross),
        "slow_all_child": cfg(100, 500, ma_dir_align_entry=True, **gs100, **nocross,
                              child_trade_on=True, child_profit_ticks=3600,
                              child_profit_usd=3.0),
        "slow_all_inverted": cfg(100, 500, ma_dir_align_entry=True, **gs100, **nocross,
                                 invert_direction=True),
    }
    results = {cname: {} for cname in configs}
    day_by_sample = {}
    for lab in labels_in:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        nt = len(ticks)
        day_by_sample[lab] = [int(ticks[min(nt - 1, j * 10)].ts // 86400)
                              for j in range((nt + 9) // 10)]
        for cname, extra in configs.items():
            r = replay_tick_stream(ticks, **extra)
            trades = r.get("trades") or []
            pnls = [(t.get("net_usd") if t.get("net_usd") is not None
                     else t.get("gross_usd", 0.0) - t.get("commission_usd", 0.0))
                    for t in trades]
            holds = sorted((t["exit_ts"] - t["entry_ts"]) for t in trades) if trades else [0]
            by_day = defaultdict(list)
            for t, p in zip(trades, pnls):
                by_day[int(t["entry_ts"] // 86400)].append(p)
            child_pnls = [(t.get("net_usd") if t.get("net_usd") is not None
                           else t.get("gross_usd", 0.0) - t.get("commission_usd", 0.0))
                          for t in (r.get("child_trades") or [])]
            results[cname][lab] = {**pf_stats(pnls),
                                   "med_hold_sec": int(holds[len(holds) // 2]),
                                   **best_day_pf(by_day),
                                   "child_n": len(child_pnls),
                                   "child_net": round(sum(child_pnls), 2)}
        del ticks
        print(f"[legacy] {lab} done", flush=True)
    return {"grad_sum_thr70": thr70, "grad_sum_thr70_slow": thr70_100,
            "configs": results}, day_by_sample


# ------------------------------------------------------------------- PART B
def pair_series(mid, fast, slow):
    """diff, grad_fast, grad_slow, grad-sum(GS), crosses for one MA pair."""
    n = len(mid)
    pref = prefix_of(mid)
    maf = ma_array(pref, fast, n)
    mas = ma_array(pref, slow, n)
    diff = [0.0] * n
    gf = [0.0] * n
    gs_ = [0.0] * n
    for j in range(n):
        if maf[j] is not None and mas[j] is not None:
            diff[j] = maf[j] - mas[j]
        if j >= 1 and maf[j] is not None and maf[j - 1] is not None:
            gf[j] = maf[j] - maf[j - 1]
        if j >= 1 and mas[j] is not None and mas[j - 1] is not None:
            gs_[j] = mas[j] - mas[j - 1]
    dpref = prefix_of(gf)
    ga = [0.0] * n
    for j in range(5, n):
        ga[j] = (dpref[j + 1] - dpref[j + 1 - 5]) / 5.0
    gpref = prefix_of(ga)
    GS = [0.0] * n
    for j in range(104, n):
        GS[j] = gpref[j + 1] - gpref[j + 1 - 100]
    crosses = []
    last_sign = 0
    for j in range(max(1, slow), n):
        sgn = (diff[j] > 0) - (diff[j] < 0)
        if sgn != 0:
            if last_sign != 0 and sgn != last_sign:
                crosses.append(j)
            last_sign = sgn
    return {"diff": diff, "gf": gf, "gs": gs_, "GS": GS, "crosses": crosses}


def simulate_ma_entries(entries, mid, cap=720):
    """entries: (j, direction). Exit at next opposite cross is precomputed in
    entry tuple as (j, dir, exit_j). Busy-until like the legacy one-position rule."""
    trades = []
    busy = -1
    for j, d, exit_j in entries:
        if j < busy or j >= len(mid) - 1:
            continue
        exit_j = min(len(mid) - 1, exit_j, j + cap)
        trades.append({"entry_j": j, "exit_j": exit_j, "entry": mid[j],
                       "exit": mid[exit_j],
                       "pnl": round(d * (mid[exit_j] - mid[j]) - COST, 2),
                       "reason": "XEXIT" if exit_j < j + cap else "CAP"})
        busy = exit_j
    return trades


def build_ma_entries(month_data, pair_idx, thr, mode, osc_limit):
    """Filtered entry tuples (j, dir, exit_j) for one pair across fit months."""
    fast, slow = PAIRS[pair_idx]
    out = {}
    for lab, md in month_data.items():
        ps = md["pairs"][pair_idx]
        entries = []
        crosses = ps["crosses"]
        for ci, j in enumerate(crosses):
            gf, gsl = ps["gf"][j], ps["gs"][j]
            if gf == 0:
                continue
            d = 1 if gf > 0 else -1
            if mode == "align" and not (gsl != 0 and (gf > 0) == (gsl > 0)):
                continue
            if mode == "oppose" and not (gsl != 0 and (gf > 0) != (gsl > 0)):
                continue
            if thr is not None and abs(ps["GS"][j]) < thr:
                continue
            if osc_limit is not None and md["osc"][j] > osc_limit:
                continue
            exit_j = crosses[ci + 1] if ci + 1 < len(crosses) else len(md["mid"]) - 1
            entries.append((j, d, exit_j))
        out[lab] = entries
    return out


def run_ma_mining(mids, labels_in, day_by_sample):
    month_data = {}
    for lab in labels_in:
        mid = mids[lab]
        pairs = [pair_series(mid, f, s) for f, s in PAIRS]
        osc_indicator = [0] * len(mid)
        for ps in pairs:
            for cj in ps["crosses"]:
                osc_indicator[cj] += 1
        opref = prefix_of(osc_indicator)
        osc = [0] * len(mid)
        for j in range(len(mid)):
            lo = max(0, j - 360)
            osc[j] = int(opref[j + 1] - opref[lo])
        month_data[lab] = {"mid": mid, "pairs": pairs, "osc": osc}
        print(f"[ma] {lab} series ready", flush=True)

    # grad-sum thresholds per pair from fit crosses
    thresholds = {}
    for pi in range(len(PAIRS)):
        vals = []
        for lab in FIT_MONTHS:
            ps = month_data[lab]["pairs"][pi]
            vals += [abs(ps["GS"][j]) for j in ps["crosses"]]
        vals.sort()
        thresholds[pi] = {pct: (vals[int(len(vals) * pct / 100)] if vals else 0.0)
                          for pct in (50, 70, 85)}

    grid = []
    for pi in range(len(PAIRS)):
        for thr_pct in (50, 70, 85):
            thr = thresholds[pi][thr_pct]
            for mode in ("any", "align", "oppose"):
                for osc_lim in (10, 20, None):
                    entries = build_ma_entries(
                        {lab: month_data[lab] for lab in FIT_MONTHS}, pi, thr, mode, osc_lim)
                    trs = []
                    for lab in FIT_MONTHS:
                        trs += simulate_ma_entries(entries[lab], mids[lab])
                    st = pf_stats([t["pnl"] for t in trs])
                    grid.append({"pair": PAIRS[pi], "pair_idx": pi, "thr_pct": thr_pct,
                                 "thr": thr, "mode": mode, "osc_limit": osc_lim,
                                 "fit": st})
    grid_sorted = sorted((g for g in grid if g["fit"]["n"] >= 80),
                         key=lambda g: (g["fit"]["pf"], g["fit"]["net"]), reverse=True)
    best = grid_sorted[0]

    def eval_cfg(cfg, labs):
        entries = build_ma_entries({lab: month_data[lab] for lab in labs},
                                   cfg["pair_idx"], cfg["thr"], cfg["mode"], cfg["osc_limit"])
        out, all_trs = {}, []
        out["_bylab"] = {}
        for lab in labs:
            trs = simulate_ma_entries(entries[lab], mids[lab])
            out["_bylab"][lab] = trs
            out[lab] = pf_stats([t["pnl"] for t in trs])
            all_trs += trs
            if lab in day_by_sample:
                by_day = defaultdict(list)
                for t in trs:
                    dj = day_by_sample[lab]
                    by_day[dj[min(t["entry_j"], len(dj) - 1)]].append(t["pnl"])
                out[lab].update(best_day_pf(by_day))
        out["_pooled"] = pf_stats([t["pnl"] for t in all_trs])
        fit_trs = [t for lab in FIT_MONTHS if lab in labs for t in out.get("_bylab", {}).get(lab, [])]
        out["_fitpooled"] = pf_stats([t["pnl"] for t in fit_trs]) if fit_trs else out["_pooled"]
        out["_trades"] = all_trs
        return out, entries

    best_all, _ = eval_cfg(best, labels_in)
    # ablations of the best config (each gate toggled off / inverted)
    ablations = {}
    for name, over in (("no_gradsum_gate", {"thr": None}),
                       ("no_align_oppose", {"mode": "any"}),
                       ("no_osc_filter", {"osc_limit": None})):
        cfg = {**best, **over}
        res, _ = eval_cfg(cfg, labels_in)
        ablations[name] = {lab: res[lab] for lab in labels_in}
    ablations["inverted"] = {}
    for lab in labels_in:
        entries = build_ma_entries({lab: month_data[lab]}, best["pair_idx"],
                                   best["thr"], best["mode"], best["osc_limit"])[lab]
        trs = simulate_ma_entries([(j, -d, e) for j, d, e in entries], mids[lab])
        ablations["inverted"][lab] = pf_stats([t["pnl"] for t in trs])

    # gate effects averaged over the whole grid (robust ablation)
    def avg_pf(pred):
        vals = [g["fit"]["pf"] for g in grid if g["fit"]["n"] >= 80 and pred(g)]
        return round(statistics.mean(vals), 3) if vals else None
    gate_effects = {
        "align_vs_any": {"align": avg_pf(lambda g: g["mode"] == "align"),
                         "oppose": avg_pf(lambda g: g["mode"] == "oppose"),
                         "any": avg_pf(lambda g: g["mode"] == "any")},
        "osc_limit_vs_none": {"osc10": avg_pf(lambda g: g["osc_limit"] == 10),
                              "osc20": avg_pf(lambda g: g["osc_limit"] == 20),
                              "none": avg_pf(lambda g: g["osc_limit"] is None)},
        "thr_pct": {str(p): avg_pf(lambda g, p=p: g["thr_pct"] == p) for p in (50, 70, 85)},
    }
    print(f"[ma] best pair={best['pair']} thr_pct={best['thr_pct']} mode={best['mode']} "
          f"osc={best['osc_limit']} fitPF={best['fit']['pf']}", flush=True)
    return {"best": {k: best[k] for k in ("pair", "pair_idx", "thr_pct", "thr", "mode", "osc_limit")},
            "best_eval": {**{lab: best_all[lab] for lab in labels_in},
                          "_fitpooled": best_all.get("_fitpooled", {})},
            "top5": [{k: g[k] for k in ("pair", "thr_pct", "mode", "osc_limit", "fit")}
                     for g in grid_sorted[:5]],
            "ablations": ablations, "gate_effects": gate_effects,
            "month_data": month_data, "best_entries_trades": best_all["_trades"]}


# ------------------------------------------------------------------- PART C
def conv_direction_variants(args, selective, motor_preds, rows_by_scale, mids, month_data):
    """Gradient-alignment skip/flip and full inversion for the conv motors."""
    def grad_signs(mid, j, pref10, pref50):
        def sg(pref, p):
            if j < p + 9:
                return 0
            a = (pref[j + 1] - pref[j + 1 - p]) / p
            b = (pref[j - 10 + 1] - pref[j - 10 + 1 - p]) / p
            return (a > b) - (a < b)
        return sg(pref10, 10), sg(pref50, 50)

    results = {}
    fits = {lab: mids[lab] for lab in FIT_MONTHS}
    prefs = {lab: (prefix_of(mids[lab]), prefix_of(mids[lab])) for lab in mids}
    for rec in selective:
        name = rec["name"]
        motor = motor_preds.get(name)
        if not motor or not motor.get("preds"):
            continue
        direction, scale, params = rec["direction"], int(rec["scale"]), rec["pf_params"]
        variant_pnls = {v: defaultdict(list) for v in ("none", "skip_mis", "flip_mis", "flip_all")}
        for lab in list(mids.keys()):
            fired = sla.collect_fired_rows(
                [r for r in rows_by_scale[scale] if r["month"] == lab], motor)
            trs = sla.trades_with_feats(fired, mids[lab], direction, scale, params, args.cost)
            p10, p50 = prefs[lab]
            for t in trs:
                gf, gsl = grad_signs(mids[lab], t["entry_j"], p10, p50)
                aligned = (gf == direction and gsl == direction)
                variant_pnls["none"][lab].append(t["pnl"])
                variant_pnls["flip_all"][lab].append(round(-t["pnl"] - 2 * COST, 2))
                if aligned:
                    variant_pnls["skip_mis"][lab].append(t["pnl"])
                    variant_pnls["flip_mis"][lab].append(t["pnl"])
                else:
                    variant_pnls["flip_mis"][lab].append(round(-t["pnl"] - 2 * COST, 2))
        entry = {}
        for v, by_lab in variant_pnls.items():
            fit_pnls = [p for lab in FIT_MONTHS for p in by_lab[lab]]
            entry[v] = {"fit": pf_stats(fit_pnls),
                        **{lab: pf_stats(by_lab[lab]) for lab in by_lab}}
        # adoption rule (fit only)
        base_pf = entry["none"]["fit"]["pf"]
        aligned_n = entry["skip_mis"]["fit"]["n"]
        total_fit_n = entry["none"]["fit"]["n"]
        entry["aligned_fit_n"] = aligned_n
        chosen = "none"
        sizable = aligned_n >= 30 and total_fit_n > 0 and aligned_n >= 0.4 * total_fit_n
        for v in ("skip_mis", "flip_mis"):
            if sizable and entry[v]["fit"]["pf"] >= base_pf + 0.25:
                chosen = v
                break
        if entry["flip_all"]["fit"]["pf"] >= 1.5 and entry["flip_all"]["fit"]["pf"] >= base_pf + 0.5:
            chosen = "flip_all"
        entry["chosen"] = chosen
        results[name] = entry
        print(f"[dir] {name}: chosen={chosen} basePF={base_pf} "
              f"skip={entry['skip_mis']['fit']['pf']} flipmis={entry['flip_mis']['fit']['pf']} "
              f"flipall={entry['flip_all']['fit']['pf']}", flush=True)
    return results


# ------------------------------------------------------------------- PART D
LOT_SCHEME = (1.0, 1.5, 2.0, 2.5, 3.0)


def spawn_children_ma(mother, mid, direction, gap_samp, gap_usd, max_children):
    children = []
    last_j, last_px = mother["entry_j"], mother["entry"]
    j = mother["entry_j"] + 1
    n = len(mid)
    while j < mother["exit_j"] and len(children) < max_children:
        if j - last_j >= gap_samp:
            fav = direction * (mid[j] - last_px)
            j0 = max(0, j - 100)
            slope_ok = direction * (mid[j] - mid[j0]) > 0 if j > j0 else False
            if slope_ok and fav >= gap_usd:
                lot = LOT_SCHEME[min(len(children), len(LOT_SCHEME) - 1)]
                raw = direction * (mother["exit"] - mid[j]) - COST
                children.append({**mother, "entry_j": j, "entry": mid[j],
                                 "pnl": round(lot * raw, 2), "lot": lot,
                                 "child": len(children) + 1})
                last_j, last_px = j, mid[j]
        j += 1
    return children


def pyramid_on_ma(ma_trades_by_month, mids, direction):
    fit_by_month = {lab: ma_trades_by_month[lab] for lab in FIT_MONTHS}
    base_fit = pf_stats([t["pnl"] for lab in FIT_MONTHS for t in fit_by_month[lab]])
    best = None
    for gap_samp in (60, 180):
        for gap_usd in (1.0, 3.0):
            for max_ch in (3, 5):
                trs = []
                nch = 0
                for lab, trades_m in fit_by_month.items():
                    for t in trades_m:
                        trs.append(t)
                        ch = spawn_children_ma(t, mids[lab], direction, gap_samp, gap_usd, max_ch)
                        nch += len(ch)
                        trs += ch
                st = pf_stats([t["pnl"] for t in trs])
                key = (st["pf"], st["net"])
                if best is None or key > best[0]:
                    best = (key, {"gap_samp": gap_samp, "gap_usd": gap_usd,
                                  "max_children": max_ch}, st, nch)
    adopted = None
    diag = {"base_fit": base_fit, "best_fit": best[2], "best_params": best[1],
            "children_fit": best[3]}
    if best[2]["pf"] >= base_fit["pf"] + 0.10:
        adopted = best[1]
        # per-month consistency on fit
        for lab in FIT_MONTHS:
            base_m = pf_stats([t["pnl"] for t in fit_by_month[lab]])["pf"]
            trs = []
            for t in fit_by_month[lab]:
                trs.append(t)
                trs += spawn_children_ma(t, mids[lab], direction, adopted["gap_samp"],
                                         adopted["gap_usd"], adopted["max_children"])
            if pf_stats([t["pnl"] for t in trs])["pf"] < base_m - 1e-9:
                adopted = None
                break
    diag["adopted"] = adopted
    # test stats with adopted (or best, as diagnostic)
    params = adopted or best[1]
    for lab in TEST_MONTHS:
        trs = []
        nch = 0
        for t in ma_trades_by_month.get(lab, []):
            trs.append(t)
            ch = spawn_children_ma(t, mids[lab], direction, params["gap_samp"],
                                   params["gap_usd"], params["max_children"])
            nch += len(ch)
            trs += ch
        diag[f"test_{lab}"] = pf_stats([t["pnl"] for t in trs])
        diag[f"test_{lab}_children"] = nch
        diag[f"base_test_{lab}"] = pf_stats([t["pnl"] for t in ma_trades_by_month.get(lab, [])])
    return diag


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    rows_by_scale, labels_in, mids = payload["rows_by_scale"], payload["labels"], payload["mids"]
    saved = json.loads(Path(args.motors_json).read_text(encoding="utf-8"))
    conv = json.loads(Path(args.conv_json).read_text(encoding="utf-8"))
    motor_preds = {m["name"]: m for m in saved["motors"]}
    selective = [m for m in conv["per_motor"] if m["fit_pooled"]["pf"] >= args.select_pf]
    tick_paths = {}
    for part in args.ticks.split(","):
        lab, p = part.split("=", 1)
        tick_paths[lab.strip()] = p.strip()

    legacy, day_by_sample = legacy_audit(tick_paths, labels_in)
    ma = run_ma_mining(mids, labels_in, day_by_sample)
    month_data = ma.pop("month_data")
    ma_trades = ma.pop("best_entries_trades")
    # direction for pyramid slope: MA entries carry mixed dirs per trade; use per-trade dir via entry sign stored? trades lack dir; recompute from pnl sign basis: store dir in simulate? quick: direction per trade from (exit-entry) is not dir. Use entry tuple rebuild:
    # (simulate_ma_entries knows d; embed by re-deriving: dir = 1 if trade came from up-cross... simpler: rebuild trades with dir)
    # NOTE: ma_trades entries lose dir; pyramid needs per-trade direction -> patch simulate output above lacks dir, so rebuild:
    ma_trades_by_month = {}
    # rebuild with direction attached using best entries
    best_cfg = ma["best"]
    entries_all = build_ma_entries(month_data, best_cfg["pair_idx"], best_cfg["thr"],
                                   best_cfg["mode"], best_cfg["osc_limit"])
    for lab in labels_in:
        trs = simulate_ma_entries(entries_all[lab], mids[lab])
        # attach dir from entries order alignment (simulate keeps order, may skip busy) -> recompute dir by matching entry_j
        dmap = {j: d for j, d, e in entries_all[lab]}
        for t in trs:
            t["dir"] = dmap.get(t["entry_j"], 1)
        ma_trades_by_month[lab] = trs
    # pyramid with per-trade direction
    def pyr_with_dir(trades_m, mid, params):
        out, nch = [], 0
        for t in trades_m:
            out.append(t)
            ch = spawn_children_ma(t, mid, t.get("dir", 1), params["gap_samp"],
                                   params["gap_usd"], params["max_children"])
            nch += len(ch)
            out += ch
        return out, nch

    pyr_diag = {"base_fit": pf_stats([t["pnl"] for lab in FIT_MONTHS for t in ma_trades_by_month[lab]])}
    best_pyr = None
    for gap_samp in (60, 180):
        for gap_usd in (1.0, 3.0):
            for max_ch in (3, 5):
                trs, nch = [], 0
                for lab in FIT_MONTHS:
                    e, c = pyr_with_dir(ma_trades_by_month[lab], mids[lab],
                                        {"gap_samp": gap_samp, "gap_usd": gap_usd,
                                         "max_children": max_ch})
                    trs += e
                    nch += c
                st = pf_stats([t["pnl"] for t in trs])
                key = (st["pf"], st["net"])
                if best_pyr is None or key > best_pyr[0]:
                    best_pyr = (key, {"gap_samp": gap_samp, "gap_usd": gap_usd,
                                      "max_children": max_ch}, st, nch)
    adopted = best_pyr[1] if best_pyr[2]["pf"] >= pyr_diag["base_fit"]["pf"] + 0.10 else None
    if adopted:
        for lab in FIT_MONTHS:
            base_m = pf_stats([t["pnl"] for t in ma_trades_by_month[lab]])["pf"]
            e, _ = pyr_with_dir(ma_trades_by_month[lab], mids[lab], adopted)
            if pf_stats([t["pnl"] for t in e])["pf"] < base_m - 1e-9:
                adopted = None
                break
    pyr_diag.update({"best_params": best_pyr[1], "best_fit": best_pyr[2],
                     "children_fit": best_pyr[3], "adopted": adopted})
    for lab in TEST_MONTHS:
        pyr_diag[f"base_test_{lab}"] = pf_stats([t["pnl"] for t in ma_trades_by_month[lab]])
        e, nch = pyr_with_dir(ma_trades_by_month[lab], mids[lab], best_pyr[1])
        pyr_diag[f"test_{lab}"] = pf_stats([t["pnl"] for t in e])
        pyr_diag[f"test_{lab}_children"] = nch

    conv_dirs = conv_direction_variants(args, selective, motor_preds, rows_by_scale, mids, month_data)

    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS), "test_months": list(TEST_MONTHS),
               "legacy_audit": legacy, "ma_mining": ma, "ma_pyramid": pyr_diag,
               "conv_direction_variants": conv_dirs,
               "ma_best_trades_n": {lab: len(ma_trades_by_month[lab]) for lab in labels_in}}
    # strip non-serialisable leftovers just in case
    summary.pop("ma_best_trades_n", None)
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# بازبینی روش قدیمی کراس MA و گرادیان‌ها + جهت و معکوس‌سازی موتورها")
    L.append("")
    L.append("**۱) روش قدیمی شما (از کد `candle_replay.py`، cross_mode):** ورود/خروج روی تقاطع MA1/MA2؛ جهت معامله از گرادیان MA1 در لحظهٔ شروع؛ "
             "دروازهٔ «جمع متوسط گرادیان» (میانگین گرادیان روی ۵۰ نقطه × مجموع روی ۱۰۰۰ نقطه)؛ چک‌باکس‌های هم‌جهت/خلاف‌جهت گرادیان MA1 و MA2 در لحظهٔ ورود؛ "
             "فیلتر عدم‌تقاطع MA3 (اگر نمودارها زیاد تقاطع کنند بازار نوسانی/سینوسی است و معامله شروع نمی‌شود)؛ معاملهٔ فرزند داخل مادر بعد از سود و زمان مشخص؛ و پارامتر `invert_direction`.")
    L.append("")
    L.append("**۲) چرا سقف PF ما ۲٫۹ بود:** خروج‌های ما تریل تنگ‌اند (عمر میانهٔ ۲ نمونه، میانگین برد ~۱٫۵ در برابر ضرر ~۰٫۵) پس نسبت پرداخت سقف دارد؛ "
             "روش کراس عمر ساعتی دارد و نامتقارنی روند را می‌گیرد. در این دور هر سه سرمایهٔ روش قدیمی برگردانده شد: عمر بلند، دروازهٔ گرادیان، چک‌باکس جهت‌ها و فیلتر نوسانی.")
    L.append("")
    L.append("## الف) حسابرسی موتور قدیمی روی تیک خام (ماهانه: PF / خالص$ / n)")
    L.append("")
    L.append("| پیکربندی | سپتامبر | اکتبر | نوامبر | دسامبر | عمر میانه (ثانیه، فیت) |")
    L.append("|---|---|---|---|---|---|")
    names_fa = {"plain": "کراس خام ۲۰/۱۰۰ (تیک)", "align": "۲۰/۱۰۰ + هم‌جهت",
                "gradsum": "۲۰/۱۰۰ + دروازهٔ گرادیان", "fast_all": "۲۰/۱۰۰ همهٔ گیت‌ها",
                "slow_plain": "کراس خام ۱۰۰/۵۰۰ (تیک)", "slow_align": "۱۰۰/۵۰۰ + هم‌جهت",
                "slow_all": "۱۰۰/۵۰۰ همهٔ گیت‌ها", "slow_all_child": "۱۰۰/۵۰۰ همه + فرزند",
                "slow_all_inverted": "۱۰۰/۵۰۰ همه، معکوس"}
    for cname, months in summary["legacy_audit"]["configs"].items():
        cells = []
        for lab in summary["months"]:
            r = months[lab]
            cells.append(f"{r['pf']:.2f} / {r['net']:+.0f} / {r['n']}")
        med = months["sep"]["med_hold_sec"]
        L.append(f"| {names_fa.get(cname, cname)} | " + " | ".join(cells) + f" | {med} |")
    best_cfg = max(summary["legacy_audit"]["configs"].items(),
                   key=lambda kv: kv[1]["sep"]["pf"] + kv[1]["oct"]["pf"])
    L.append("")
    L.append(f"آستانهٔ فیت دروازهٔ گرادیان (صدک ۷۰ توزیع فیت): `{summary['legacy_audit']['grad_sum_thr70']:.6f}`. "
             f"بهترین روز PF در پیکربندی‌های بالا بررسی شد (ستون all_win_days در JSON) — روزهای «همه‌برد» همان پدیدهٔ PF بی‌نهایت شماست که در روزِ روندِ تمیز رخ می‌دهد، نه میانگین ماه.")
    L.append("")
    b = summary["ma_mining"]["best"]
    L.append("## ب) موتور کراس-گرادیان نمونه‌ای (ترجمهٔ وفادار روی نمونه‌های ۱۰تیکی)")
    L.append("")
    L.append(f"بهترین پیکربندی فیت: جفت MA {b['pair']} نمونه، آستانهٔ گرادیان صدک {b['thr_pct']}، حالت جهت `{b['mode']}`، سقف تقاطع یک‌ساعته `{b['osc_limit']}`.")
    L.append("")
    L.append("| ماه | PF | خالص$ | n | بهترین روز PF | روزهای همه‌برد |")
    L.append("|---|---|---|---|---|---|")
    for lab in summary["months"]:
        r = summary["ma_mining"]["best_eval"][lab]
        L.append(f"| {lab} | {r['pf']:.3f} | {r['net']:+.2f} | {r['n']} | {r.get('best_day_pf', '—')} | {r.get('all_win_days', '—')} |")
    L.append("")
    L.append("### حذف تک‌تک گیت‌ها از بهترین پیکربندی (اثر هر گیت)")
    L.append("")
    L.append("| حالت | PF فیت‌مجموع | PF تست نوامبر | PF تست دسامبر |")
    L.append("|---|---|---|---|")
    be = summary["ma_mining"]["best_eval"]
    L.append(f"| کامل (همهٔ گیت‌ها) | {be['_fitpooled']['pf']:.3f} | {be['nov']['pf']:.3f} | {be['dec']['pf']:.3f} |")
    for name, months in summary["ma_mining"]["ablations"].items():
        fit_pf = months["sep"]["pf"]
        L.append(f"| {name} | سپ:{months['sep']['pf']:.2f}/اکت:{months['oct']['pf']:.2f} | {months['nov']['pf']:.3f} | {months['dec']['pf']:.3f} |")
    ge = summary["ma_mining"]["gate_effects"]
    L.append("")
    L.append(f"**اثر متوسط روی کل گرید (نه فقط برنده):** هم‌جهت {ge['align_vs_any']['align']} در برابر خلاف‌جهت {ge['align_vs_any']['oppose']} در برابر بدون‌فیلتر {ge['align_vs_any']['any']} (میانگین PF فیت)؛ "
             f"سقف تقاطع ۱۰تایی {ge['osc_limit_vs_none']['osc10']}، ۲۰تایی {ge['osc_limit_vs_none']['osc20']}، بدون سقف {ge['osc_limit_vs_none']['none']}؛ "
             f"آستانهٔ گرادیان صدک ۵۰/۷۰/۸۵: {ge['thr_pct'].get('50')} / {ge['thr_pct'].get('70')} / {ge['thr_pct'].get('85')}.")
    L.append("")
    L.append("## ج) جهت گرادیان و معکوس‌سازی روی موتورهای کانولوشنی (PF فیت → تست)")
    L.append("")
    L.append("| موتور | پایه (فیت) | حذف ناهم‌جهت | معکوسِ ناهم‌جهت | معکوس کامل | انتخاب | تست انتخاب‌شده نوم/دسامبر |")
    L.append("|---|---|---|---|---|---|---|")
    for name, e in summary["conv_direction_variants"].items():
        ch = e.get("chosen", "none")
        sel = e[ch]
        tn = sel.get("nov", {}).get("pf", 0)
        td = sel.get("dec", {}).get("pf", 0)
        L.append(f"| {name} | {e['none']['fit']['pf']:.2f} | {e['skip_mis']['fit']['pf']:.2f} | "
                 f"{e['flip_mis']['fit']['pf']:.2f} | {e['flip_all']['fit']['pf']:.2f} | {ch} | {tn:.2f}/{td:.2f} |")
    L.append("")
    p = summary["ma_pyramid"]
    L.append("## د) فرزند روی مادرهای بلندِ کراس")
    L.append("")
    L.append(f"پایه (مادر تنها) PF فیت {p['base_fit']['pf']:.3f}؛ بهترین هرس فیت PF {p['best_fit']['pf']:.3f} با پارامتر {p['best_params']} و {p['children_fit']} فرزند در فیت؛ "
             f"پذیرفته‌شده: {p['adopted']}. تست: نوامبر پایه {p['base_test_nov']['pf']:.2f} → با فرزند {p['test_nov']['pf']:.2f} ({p['test_nov_children']} فرزند)؛ "
             f"دسامبر پایه {p['base_test_dec']['pf']:.2f} → {p['test_dec']['pf']:.2f} ({p['test_dec_children']} فرزند). "
             "فرزندها با فاصلهٔ نمونه‌ای و سودِ طی‌شده از ورود قبلی + تأیید شیب ۱۰۰نمونه‌ای ساخته و هم‌قیمت با خروج مادر بسته می‌شوند.")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- در بخش الف آستانهٔ گرادیان از صدک فیت گرفته شد (مقدار ذخیره‌شدهٔ شما در پروفایل در ریپو نیست)؛ جفت MA ‏۲۰/۱۰۰ پیش‌فرض استودیو است.")
    L.append("- در بخش ب ورود در نمونهٔ تقاطع با همان مید نمونه‌ای تقریب زده شده؛ عمر معامله تا تقاطع معکوس یا سقف ۷۲۰ نمونه (۲ ساعت).")
    L.append("- معکوس‌سازی در بخش ج با همان نقطهٔ خروج تقریب زده شده (pnl‎'‎ = ‎−pnl − 2×cost‎)؛ در عمل خروجِ معکوس مسیر خودش را دارد.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows-pkl", default="/tmp/conv_rows.pkl")
    ap.add_argument("--motors-json", default="/tmp/conv_motors.json")
    ap.add_argument("--conv-json", default="/tmp/shape_conv_motors.json")
    ap.add_argument("--ticks", required=True, help="lab=path pairs, comma separated")
    ap.add_argument("--out-json", default="/tmp/shape_ma_gradient.json")
    ap.add_argument("--out-md", default="docs/shape-ma-gradient.md")
    ap.add_argument("--cost", type=float, default=0.30)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
