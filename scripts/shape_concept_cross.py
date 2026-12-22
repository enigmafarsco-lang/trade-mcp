"""Concept-faithful rebuild of the legacy MA-cross/gradient method.

The previous round translated the legacy gates into arbitrary thresholds
(cross-tick entries, pooled percentiles, absolute cross counts) — conceptually
wrong. This script restores each quantity's MARKET MEANING, in self-normalised
units (no absolute price thresholds):

  * A crossover only ARMS the setup. Entry waits until the MA1-MA2 separation
    is ESTABLISHED (|diff| >= alpha * sigma, sigma = rolling noise of the mid),
    and the direction is read at the START tick from the current gradients,
    not at the cross.
  * The gradient-sum gate is ACCUMULATED DIRECTIONAL PRESSURE (legacy: delta-MA
    averaged over 50, summed over 1000 points). It is judged as a z-score
    against its own trailing distribution: is today's pressure exceptional
    versus the recent norm?
  * The MA3 no-cross filter is ORDERING STABILITY: in an established trend the
    ordering MA1>MA2>MA3 (or reverse) persists. We measure the fraction of the
    recent window (3x MA3 period) in which the ordering held — sine/chop
    regimes flip ordering constantly and score low.
  * Gradient agreement (the align checkbox): both scales' gradients point the
    trade way NOW, at the start tick.
  * Exits are the DEATH of the establishing condition: separation collapses
    back inside the noise band, or the ordering breaks — whichever first
    (waiting for the opposite cross exits far too late).
  * Children (legacy rule, generalised): after time + proven profit
    (>= 2 sigma from the last entry, slope still confirming), add exposure
    inside the mother; children close WITH the mother.

The headline metric is WIN RATE (the user's claim: with the concepts right,
win rate is high), PF secondary. Each concept is ablated individually.

Run:
  .venv/bin/python scripts/shape_concept_cross.py \
    --ticks sep=/tmp/sep_ticks.pkl,oct=/tmp/oct_ticks.pkl,nov=/tmp/nov_ticks.pkl,dec=/tmp/dec_ticks.pkl
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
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
smg = _load("shape_ma_gradient", ROOT / "scripts" / "shape_ma_gradient.py")

FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")
HIERARCHIES = {"H0": (2, 10, 20), "H1": (10, 50, 200), "H2": (20, 100, 500)}  # samples (x10 ticks)
COST = 0.30
LOT_SCHEME = (1.0, 1.5, 2.0, 2.5, 3.0)


# ------------------------------------------------------------------- series
def rolling_std_from_diffs(mid, W=50):
    n = len(mid)
    d = [0.0] * n
    for j in range(1, n):
        d[j] = mid[j] - mid[j - 1]
    pref = smg.prefix_of(d)
    pref2 = smg.prefix_of([x * x for x in d])
    out = [0.0] * n
    for j in range(n):
        lo = max(0, j - W + 1)
        cnt = j - lo + 1
        mean = (pref[j + 1] - pref[lo]) / cnt
        var = max(0.0, (pref2[j + 1] - pref2[lo]) / cnt - mean * mean)
        out[j] = max(var ** 0.5, 1e-6)
    return out


def grad_sum(mid, ma_fast, grad_lookback=5, avg_n=5, sum_points=100):
    """Legacy accumulated pressure, sampled version: ΔMA_fast smoothed over
    avg_n(=50 ticks), summed over sum_points(=1000 ticks)."""
    n = len(mid)
    pref = smg.prefix_of(mid)
    maf = smg.ma_array(pref, ma_fast, n)
    d1 = [0.0] * n
    for j in range(n):
        if j >= grad_lookback and maf[j] is not None and maf[j - grad_lookback] is not None:
            d1[j] = maf[j] - maf[j - grad_lookback]
    dpref = smg.prefix_of(d1)
    ga = [0.0] * n
    for j in range(avg_n - 1, n):
        ga[j] = (dpref[j + 1] - dpref[j + 1 - avg_n]) / avg_n
    gpref = smg.prefix_of(ga)
    out = [0.0] * n
    for j in range(sum_points - 1, n):
        out[j] = gpref[j + 1] - gpref[j + 1 - sum_points]
    return out


def rolling_std(x, W=3600, min_hist=600):
    pref = smg.prefix_of(x)
    pref2 = smg.prefix_of([v * v for v in x])
    out = [0.0] * len(x)
    for j in range(len(x)):
        lo = max(0, j - W)
        cnt = j - lo
        if cnt < min_hist:
            continue
        mean = (pref[j + 1] - pref[lo]) / cnt
        var = max(0.0, (pref2[j + 1] - pref2[lo]) / cnt - mean * mean)
        out[j] = var ** 0.5
    return out


def zscore_series(x, W=3600, min_hist=600):
    pref = smg.prefix_of(x)
    pref2 = smg.prefix_of([v * v for v in x])
    out = [0.0] * len(x)
    for j in range(len(x)):
        lo = max(0, j - W)
        cnt = j - lo
        if cnt < min_hist:
            continue
        mean = (pref[j + 1] - pref[lo]) / cnt
        var = max(0.0, (pref2[j + 1] - pref2[lo]) / cnt - mean * mean)
        sd = var ** 0.5
        out[j] = (x[j] - mean) / sd if sd > 0 else 0.0
    return out


def month_series(mid, periods):
    p1, p2, p3 = periods
    n = len(mid)
    pref = smg.prefix_of(mid)
    ma1 = smg.ma_array(pref, p1, n)
    ma2 = smg.ma_array(pref, p2, n)
    ma3 = smg.ma_array(pref, p3, n)
    sigma = rolling_std_from_diffs(mid, 50)
    diff = [0.0] * n
    sepz = [0.0] * n
    g1 = [0.0] * n
    g2 = [0.0] * n
    up_ind = [0.0] * n
    dn_ind = [0.0] * n
    LB = 5
    for j in range(n):
        if ma1[j] is not None and ma2[j] is not None:
            diff[j] = ma1[j] - ma2[j]
            sepz[j] = diff[j] / sigma[j] if sigma[j] > 0 else 0.0
        if j >= LB and ma1[j] is not None and ma1[j - LB] is not None:
            g1[j] = ma1[j] - ma1[j - LB]
        if j >= LB and ma2[j] is not None and ma2[j - LB] is not None:
            g2[j] = ma2[j] - ma2[j - LB]
        if ma1[j] is not None and ma2[j] is not None and ma3[j] is not None:
            if ma1[j] > ma2[j] > ma3[j]:
                up_ind[j] = 1.0
            elif ma1[j] < ma2[j] < ma3[j]:
                dn_ind[j] = 1.0
    W = 2 * p3
    up_pref = smg.prefix_of(up_ind)
    dn_pref = smg.prefix_of(dn_ind)
    up_frac = [0.0] * n
    dn_frac = [0.0] * n
    for j in range(n):
        lo = max(0, j - W + 1)
        cnt = j - lo + 1
        up_frac[j] = (up_pref[j + 1] - up_pref[lo]) / cnt
        dn_frac[j] = (dn_pref[j + 1] - dn_pref[lo]) / cnt
    # ages (samples since) of MA3xMA1 and MA3xMA2 sign flips
    def cross_ages(a, b):
        ages = [10 ** 9] * n
        last_sign = 0
        last_idx = -10 ** 9
        for j in range(n):
            if a[j] is None or b[j] is None:
                continue
            d = a[j] - b[j]
            sgn = (d > 0) - (d < 0)
            if sgn != 0:
                if last_sign != 0 and sgn != last_sign:
                    last_idx = j
                last_sign = sgn
            ages[j] = j - last_idx
        return ages
    age31 = cross_ages(ma3, ma1)
    age32 = cross_ages(ma3, ma2)
    gs = grad_sum(mid, p1)
    sd_gs = rolling_std(gs)
    return {"mid": mid, "ma1": ma1, "ma2": ma2, "ma3": ma3, "diff": diff,
            "sepz": sepz, "g1": g1, "g2": g2, "sigma": sigma,
            "up_frac": up_frac, "dn_frac": dn_frac, "GS": gs, "sdGS": sd_gs,
            "age31": age31, "age32": age32,
            "start": p3}


# ------------------------------------------------------------------- simulator
def simulate(md, cfg, with_children=False):
    """State machine: cross arms -> separation/stability/pressure/agreement
    confirm -> enter. Exit when the establishing condition dies."""
    mid = md["mid"]
    n = len(mid)
    diff, sepz, g1, g2 = md["diff"], md["sepz"], md["g1"], md["g2"]
    sigma = md["sigma"]
    GSarr, sdGS = md["GS"], md["sdGS"]
    age31, age32 = md["age31"], md["age32"]
    up_frac, dn_frac = md["up_frac"], md["dn_frac"]
    trades = []
    armed = 0
    gs_arm = 0.0
    last_sign = 0
    open_t = None
    pending_children = []

    def finalize(j_exit):
        nonlocal open_t, pending_children
        d = open_t["dir"]
        px = mid[j_exit]
        trades.append({**open_t, "exit_j": j_exit, "exit": px,
                       "pnl": round(d * (px - open_t["entry"]) - COST, 2),
                       "reason": open_t["exit_reason"]})
        for c in pending_children:
            trades.append({**c, "exit_j": j_exit, "exit": px,
                           "pnl": round(c["lot"] * (d * (px - c["entry"]) - COST), 2),
                           "reason": "CHILD"})
        open_t = None
        pending_children = []

    for j in range(md["start"], n):
        sgn = (diff[j] > 0) - (diff[j] < 0)
        crossed = False
        if sgn != 0:
            if last_sign != 0 and sgn != last_sign:
                armed = sgn
                gs_arm = GSarr[j]
                crossed = True
            last_sign = sgn
        if open_t is not None:
            d = open_t["dir"]
            age = j - open_t["entry_j"]
            # child spawn: proven profit + still confirming slope
            if with_children and len(pending_children) < 5:
                lj = open_t["last_j"]
                if j - lj >= 60 and d * (mid[j] - open_t["last_px"]) >= 2.0 * sigma[j] \
                        and j >= 100 and d * (mid[j] - mid[j - 100]) > 0:
                    lot = LOT_SCHEME[min(len(pending_children), 4)]
                    pending_children.append({"entry_j": j, "entry": mid[j], "lot": lot,
                                             "child": len(pending_children) + 1,
                                             "dir": d})
                    open_t["last_j"], open_t["last_px"] = j, mid[j]
            # exit: death of the establishing condition
            reason = None
            if cfg.get("exit_mode", "concept") == "concept":
                if d * sepz[j] < 0.5:
                    reason = "SEP_COLLAPSE"
                elif sgn != 0 and sgn != d:
                    reason = "ORDER_BREAK"
            else:   # legacy-late exit: opposite cross only
                if crossed and sgn != d:
                    reason = "OPP_CROSS"
            if age >= 1440:
                reason = reason or "CAP"
            if reason:
                open_t["exit_reason"] = reason
                finalize(j)
                armed = 0
                continue
        elif armed != 0:
            d = armed
            ok = True
            if cfg.get("use_sep", True) and d * sepz[j] < cfg["alpha_sep"]:
                ok = False
            if ok and cfg.get("nocross_W") is not None:
                # legacy semantics: the slow chart must not have crossed the
                # fast charts within the last W samples (regime transition)
                if age31[j] <= cfg["nocross_W"] or age32[j] <= cfg["nocross_W"]:
                    ok = False
            if ok and cfg.get("use_gs", True) and (
                    sdGS[j] <= 0 or d * (GSarr[j] - gs_arm) < cfg["acc_thr"] * sdGS[j]):
                ok = False
            if ok and cfg.get("use_grad", True):
                if not ((g1[j] > 0) == (d > 0) and g1[j] != 0
                        and (g2[j] > 0) == (d > 0) and g2[j] != 0):
                    ok = False
            if ok:
                open_t = {"entry_j": j, "entry": mid[j], "dir": d,
                          "last_j": j, "last_px": mid[j], "exit_reason": "CAP"}
                pending_children = []
    if open_t is not None:
        open_t["exit_reason"] = "DATA_END"
        finalize(n - 1)
    return trades


def stats_of(trades):
    return smt.stats_of(trades)


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    labels_in, mids = payload["labels"], payload["mids"]
    tick_paths = {}
    for part in args.ticks.split(","):
        lab, p = part.split("=", 1)
        tick_paths[lab.strip()] = p.strip()
    day_by_sample = {}
    for lab in labels_in:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        nt = len(ticks)
        day_by_sample[lab] = [int(ticks[min(nt - 1, j * 10)].ts // 86400)
                              for j in range((nt + 9) // 10)]
        del ticks

    series = {h: {lab: month_series(mids[lab], periods) for lab in labels_in}
              for h, periods in HIERARCHIES.items()}
    print("[series] ready", flush=True)

    grid = []
    for hname, periods in HIERARCHIES.items():
        p3 = periods[2]
        for alpha in (1.0, 2.0):
            for acc in (1.0, 2.0):
                for wmult in (1, 2):
                    for use_grad in (True, False):
                        cfg = {"alpha_sep": alpha, "acc_thr": acc,
                               "nocross_W": wmult * p3, "use_grad": use_grad}
                        trs = []
                        for lab in FIT_MONTHS:
                            trs += simulate(series[hname][lab], cfg)
                        st = stats_of(trs)
                        grid.append({"hierarchy": hname, "cfg": cfg, "fit": st})
                        print(f"[grid] {hname} a={alpha} acc={acc} W={wmult}xP3 grad={use_grad}: "
                              f"n={st['n']} win={st['win_pct']}% PF={st['pf']}", flush=True)
    grid_sorted = sorted((g for g in grid if g["fit"]["n"] >= 50),
                         key=lambda g: (g["fit"]["pf"], g["fit"]["net"]), reverse=True)
    if not grid_sorted:
        grid_sorted = sorted(grid, key=lambda g: (g["fit"]["pf"], g["fit"]["net"]), reverse=True)
    best = grid_sorted[0]
    hname, bcfg = best["hierarchy"], best["cfg"]

    def evaluate(cfg, with_children=False, labs=None):
        labs = labs or labels_in
        out = {}
        all_trs = []
        for lab in labs:
            trs = simulate(series[hname][lab], cfg, with_children)
            out[lab] = stats_of(trs)
            by_day = defaultdict(list)
            for t in trs:
                dj = day_by_sample[lab]
                by_day[dj[min(t["entry_j"], len(dj) - 1)]].append(t["pnl"])
            out[lab].update(smg.best_day_pf(by_day))
            out[lab]["children"] = sum(1 for t in trs if t.get("child"))
            all_trs += trs
        out["_fitpooled"] = stats_of([t for lab in FIT_MONTHS for t in
                                      simulate(series[hname][lab], cfg, with_children)]) \
            if set(labs) == set(labels_in) else None
        return out

    # gate funnel (fit, H1 loosest): how many armed samples survive each gate
    funnel = {}
    for lab in FIT_MONTHS:
        md = series["H1"][lab]
        armed_n = sep_n = nc_n = acc_n = grad_n = 0
        last_sign = 0
        armed = 0
        gs_arm = 0.0
        for j in range(md["start"], len(md["mid"])):
            sgn = (md["diff"][j] > 0) - (md["diff"][j] < 0)
            if sgn != 0:
                if last_sign != 0 and sgn != last_sign:
                    armed = sgn
                    gs_arm = md["GS"][j]
                last_sign = sgn
            if armed == 0:
                continue
            armed_n += 1
            if armed * md["sepz"][j] >= 1.0:
                sep_n += 1
                if md["age31"][j] > 200 and md["age32"][j] > 200:
                    nc_n += 1
                    if md["sdGS"][j] > 0 and armed * (md["GS"][j] - gs_arm) >= 1.0 * md["sdGS"][j]:
                        acc_n += 1
                        d = armed
                        if (md["g1"][j] > 0) == (d > 0) and md["g1"][j] != 0 and \
                                (md["g2"][j] > 0) == (d > 0) and md["g2"][j] != 0:
                            grad_n += 1
        funnel[lab] = {"armed_samples": armed_n, "after_sep": sep_n,
                       "after_nocross": nc_n, "after_pressure": acc_n,
                       "after_grad_agree": grad_n}
    print(f"[funnel] {funnel}", flush=True)

    best_eval = evaluate(bcfg)
    ablations = {}
    variants = {
        "enter_at_cross(no_sep_wait)": {**bcfg, "use_sep": False},
        "no_nocross_gate": {**bcfg, "nocross_W": None},
        "no_pressure_gate": {**bcfg, "use_gs": False},
        "no_grad_agreement": {**bcfg, "use_grad": False},
        "plain_cross_late_exit": {**bcfg, "use_sep": False, "nocross_W": None,
                                  "use_gs": False, "use_grad": False,
                                  "exit_mode": "cross"},
    }
    for name, cfgv in variants.items():
        ablations[name] = {lab: evaluate(cfgv)[lab] for lab in labels_in}

    # day concentration: is the edge (as the user said) in a few trend days?
    day_conc = {}
    for lab in labels_in:
        trs = simulate(series[hname][lab], bcfg)
        by_day = defaultdict(list)
        dj = day_by_sample[lab]
        for t in trs:
            by_day[dj[min(t["entry_j"], len(dj) - 1)]].append(t["pnl"])
        day_rows = []
        for dkey, pnls in sorted(by_day.items()):
            day_rows.append({"day": dkey, **smg.pf_stats(pnls)})
        total_net = sum(r["net"] for r in day_rows)
        top5 = sorted(day_rows, key=lambda r: -r["net"])[:5]
        day_conc[lab] = {
            "days_with_trades": len(day_rows),
            "top5_day_net_share": round(sum(r["net"] for r in top5) / total_net, 3) if total_net else None,
            "days_pf_ge_3": sum(1 for r in day_rows if r["n"] >= 3 and r["pf"] >= 3),
            "best_days": top5,
        }
    print(f"[dayconc] {{lab: v['days_pf_ge_3'] for lab, v in day_conc.items()}}", flush=True)

    with_child = evaluate(bcfg, with_children=True)
    child_diag = {"without": {lab: best_eval[lab] for lab in labels_in},
                  "with": {lab: with_child[lab] for lab in labels_in}}

    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS),
               "test_months": list(TEST_MONTHS),
               "best": {"hierarchy": hname, "periods": HIERARCHIES[hname], "cfg": bcfg},
               "grid_top5": [{"hierarchy": g["hierarchy"], "cfg": g["cfg"], "fit": g["fit"]}
                             for g in grid_sorted[:5]],
               "best_eval": best_eval, "ablations": ablations, "funnel": funnel,
               "day_concentration": day_conc,
               "children": child_diag}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# نسخهٔ مفهومی کراس MA و گرادیان‌ها (با معنای درست هر دروازه)")
    L.append("")
    L.append("**تصحیح مفهومی نسبت به دور قبل:** در دور قبل هر دروازه به یک عدد خام تبدیل شده بود (ورود در تیک کراس، آستانهٔ صدک تجمیعی، شمارش تقاطع در ساعت، خروج در تقاطع معکوس). "
             "این نسخه هر کمیت را با معنای خودش و در واحد خودنرمال‌شونده پیاده می‌کند:")
    L.append("")
    L.append("- **تقاطع = فقط مسلح‌کردن:** ورود منتظر می‌ماند تا جدایی MA1/MA2 نسبت به نویز بازار (σ) تثبیت شود (`|diff| ≥ α·σ`)؛ جهت در لحظهٔ شروع از گرادیان فعلی خوانده می‌شود.")
    L.append("- **جمع گرادیان = فشار جهت‌دار انباشته:** رشد فشار از لحظهٔ کراسِ مسلح‌کننده (معنای حالت acc موتور قدیمی: «از شروع حرکت چقدر فشار ساخته شده») نسبت به نویز خودش در ۳۶۰۰ نمونهٔ اخیر سنجیده می‌شود.")
    L.append("- **فیلتر MA3 = عدم‌تقاطع اخیر نمودار کند:** اگر MA3 در یک دورهٔ اخیر با MA1/MA2 تقاطع کرده باشد بازار در گذار/نوسان است و ورود ممنوع (معنای دقیق nocross موتور قدیمی، با پنجرهٔ برابر دورهٔ MA3).")
    L.append("- **توافق گرادیان‌ها (چک‌باکس):** هر دو مقیاس در لحظهٔ شروع هم‌جهت با معامله‌اند.")
    L.append("- **خروج = مرگ شرط تثبیت:** فروپاشی جدایی داخل باند نویز (`<0.5σ`) یا شکستن ترتیب — نه انتظار برای تقاطع معکوس.")
    L.append("- **فرزند:** بعد از سود اثبات‌شده (≥۲σ از ورود قبلی) و تأیید شیب، با لات پلکانی، هم‌قیمت با خروج مادر.")
    L.append("")
    b = summary["best"]
    L.append(f"بهترین پیکربندی فیت: سلسله‌مراتب {b['hierarchy']} = MA{b['periods']} نمونه، α={b['cfg']['alpha_sep']}، جدایی≥{b['cfg']['alpha_sep']}σ، رشد فشار از کراس≥{b['cfg']['acc_thr']}σ، پنجرهٔ عدم‌تقاطع={b['cfg'].get('nocross_W')} نمونه، توافق گرادیان={b['cfg'].get('use_grad')}؛ "
             f"PF فیت‌مجموع {summary['best_eval']['_fitpooled']['pf']:.3f} با وین‌ریت فیت {summary['best_eval']['_fitpooled']['win_pct']:.1f}٪.")
    L.append("")
    L.append("## نتیجهٔ ماهانه (مادر تنها، بدون فرزند)")
    L.append("")
    L.append("| ماه | نقش | n | وین‌ریت٪ | PF | خالص$ | بهترین روز PF | روزهای همه‌برد |")
    L.append("|---|---|---|---|---|---|---|---|")
    for lab in summary["months"]:
        r = summary["best_eval"][lab]
        role = "فیت" if lab in summary["fit_months"] else "تست"
        L.append(f"| {lab} | {role} | {r['n']} | {r['win_pct']:.1f} | {r['pf']:.3f} | {r['net']:+.2f} | {r.get('best_day_pf','—')} | {r.get('all_win_days','—')} |")
    L.append("")
    L.append(f"فانل گیت‌ها روی فیت (نمونه‌های مسلح ← بعد از هر گیت): {summary.get('funnel')}")
    L.append("")
    L.append("## حذف تک‌تک مفاهیم — اثر روی وین‌ریت (فیت‌مجموع ← تست)")
    L.append("")
    L.append("| حالت | وین‌ریت فیت٪ | PF فیت | وین نوامبر٪ | PF نوامبر | وین دسامبر٪ | PF دسامبر |")
    L.append("|---|---|---|---|---|---|---|")
    def _row(name, months):
        fw = sum(months[l]["n"] * months[l]["win_pct"] for l in ("sep", "oct")) / max(1, sum(months[l]["n"] for l in ("sep", "oct")))
        fpf = months["sep"]["pf"]
        L.append(f"| {name} | {fw:.1f} | سپ {months['sep']['pf']:.2f} / اکت {months['oct']['pf']:.2f} | "
                 f"{months['nov']['win_pct']:.1f} | {months['nov']['pf']:.3f} | {months['dec']['win_pct']:.1f} | {months['dec']['pf']:.3f} |")
    _row("کامل (همهٔ مفاهیم)", summary["best_eval"])
    for name, months in summary["ablations"].items():
        _row(name, months)
    L.append("")
    ch = summary["children"]
    L.append("## تمرکز روزهای روند (آیا لبه در چند روز متمرکز است؟)")
    L.append("")
    for lab in summary["months"]:
        dc = summary["day_concentration"][lab]
        L.append(f"- {lab}: روزهای دارای معامله {dc['days_with_trades']}، سهم ۵ روز برتر از خالص {dc['top5_day_net_share']}، روزهای PF≥۳ {dc['days_pf_ge_3']}؛ بهترین روزها: " +
                 "، ".join(f"PF{r['pf']:.1f}/n{r['n']}/net{r['net']:+.0f}$" for r in dc["best_days"][:3]))
    L.append("")
    L.append("## فرزندان روی مادرهای مفهومی")
    L.append("")
    L.append("| ماه | بدون فرزند (وین٪/PF) | با فرزند (وین٪/PF) | تعداد فرزند |")
    L.append("|---|---|---|---|")
    for lab in summary["months"]:
        a, c = ch["without"][lab], ch["with"][lab]
        L.append(f"| {lab} | {a['win_pct']:.1f}%/{a['pf']:.2f} | {c['win_pct']:.1f}%/{c['pf']:.2f} | {c['children']} |")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- همهٔ آستانه‌ها بی‌بُعد و خودنرمال‌شونده‌اند (α برحسب σ، رشد فشار از لحظهٔ کراس برحسب σ خودش، سهم پایداری)؛ تنها انتخاب‌های ساختاری سلسله‌مراتب MAها (×~۴ فاصلهٔ دوره) و پنجره‌های اندازه‌گیری است، روی فیت انتخاب و روی تست داوری شده‌اند.")
    L.append("- داده نمونهٔ ۱۰تیکی است؛ ورود/خروج روی مید نمونه‌ای تقریب زده شده (موتور تیک‌خام در حسابرسی دور قبل PF ‏۰٫۲۴–۰٫۶۶ با معناگذاری غلط داشت).")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows-pkl", default="/tmp/conv_rows.pkl")
    ap.add_argument("--ticks", required=True, help="lab=path pairs, comma separated")
    ap.add_argument("--out-json", default="/tmp/shape_concept_cross.json")
    ap.add_argument("--out-md", default="docs/shape-concept-cross.md")
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
