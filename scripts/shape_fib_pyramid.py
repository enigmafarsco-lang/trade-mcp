"""Fibonacci & classic-level detectors, pyramiding children, monthly PF stats.

Three user asks on the 10 selective conv motors (fit Sep+Oct, test Nov+Dec):

A. MONTHLY PF STATISTICS: per month mean/min/max/median PF across the
   selective motors, and per motor min/max/mean across the 4 months.

B. OTHER DETECTION METHODS combined into the motors. Implemented charts
   (causal, from the sampled mids at entry):
     * Fibonacci retracement/extension of the trailing swing leg (1h & 3h
       windows): position in leg, retracement depth, distance to nearest
       Fib level (0/.236/.382/.5/.618/.786/1), golden-pocket offset,
       leg size/direction/age.
     * Donchian channel (30min): position/breakout vs the PREVIOUS window.
     * Daily floor pivots (P/R1/R2/S1/S2 from previous day H/L/C):
       ladder position, distance to nearest level, offset from P.
     * Deviation from day-to-date TWAP.
   Used two ways per motor: as a confirmation FILTER on entries and as a
   loss BLOCKER (autopsy rule), chosen on fit PF, validated untouched.
   Named but not yet implemented: Ichimoku cloud/tenkan-kijun structure,
   Gann fan angles, Elliott wave counts, harmonic XABCD patterns,
   SMC/ICT order blocks & fair-value gaps, VWAP bands (needs real volume),
   turtle/Donchian stops, Bollinger %B / ATR channels (partly in z100/z1000).

C. PYRAMIDING ("child trades inside the mother trade", user's own method):
   when a mother motor catches a trend and a confirmation threshold on MAIN
   the medium charts (100-sample slope in the trend direction) is met after
   a profitable excursion from the last entry >= gap, spawn a CHILD trade
   INSIDE the mother lifespan. Spacing (min samples + favourable $ move)
   matters; child lots ESCALATE (1.0/1.5/2.0/2.5/3.0); children close WITH
   the mother at her exit price (no own exit motor); up to 3-5 children.
   Honest caveat measured in-run: current PF-tuned mothers live a median of
   ~2 samples (tight trails), so children mostly spawn in the long-lived
   tail and in the 100t motor — the user's original mothers were long-trend
   motors, which is the natural next build.

Run:
  .venv/bin/python scripts/shape_fib_pyramid.py \\
    --ticks sep=/tmp/sep_ticks.pkl,oct=/tmp/oct_ticks.pkl,nov=/tmp/nov_ticks.pkl,dec=/tmp/dec_ticks.pkl
"""
from __future__ import annotations

import argparse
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
sms = _load("shape_motor_system", ROOT / "scripts" / "shape_motor_system.py")
sla = _load("shape_loss_autopsy", ROOT / "scripts" / "shape_loss_autopsy.py")
slm = _load("shape_loss_models", ROOT / "scripts" / "shape_loss_models.py")

FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")
FIB_LEVELS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0)
LOT_SCHEME = (1.0, 1.5, 2.0, 2.5, 3.0)
NEW2_FEATS = ("fib_pos", "fib_depth", "fib_dist", "fib_gold", "fib_size",
              "fib_dir", "fib_age", "f1_pos", "f1_dist", "f1_depth",
              "don_pos", "don_break", "piv_pos", "piv_dist", "piv_relP",
              "twap_dev")


# ------------------------------------------------------------------- detectors
def fib_leg_features(mid, j, W, prefix):
    """Fibonacci retracement of the trailing swing leg over W samples."""
    j0 = max(0, j - W + 1)
    seg = mid[j0:j + 1]
    hi, lo = max(seg), min(seg)
    if hi <= lo:
        return {f"{prefix}_pos": 0.5, f"{prefix}_dist": 0.5, f"{prefix}_depth": 0.0,
                f"{prefix}_gold": 0.0, f"{prefix}_size": 0.0, f"{prefix}_dir": 0.0,
                f"{prefix}_age": 0.0}
    ih = j0 + seg.index(hi)
    il = j0 + seg.index(lo)
    size = hi - lo
    pos = (mid[j] - lo) / size
    if ih > il:      # low first, then high: up-leg, price retraced from high
        leg_dir, depth, extreme_j = 1.0, (hi - mid[j]) / size, ih
    else:            # high first, then low: down-leg, price bounced from low
        leg_dir, depth, extreme_j = -1.0, (mid[j] - lo) / size, il
    return {f"{prefix}_pos": pos, f"{prefix}_depth": depth,
            f"{prefix}_dist": min(abs(pos - lv) for lv in FIB_LEVELS),
            f"{prefix}_gold": pos - 0.618, f"{prefix}_size": size,
            f"{prefix}_dir": leg_dir, f"{prefix}_age": float(j - extreme_j)}


def donchian_features(mid, j, W=180):
    """Position/breakout vs the PREVIOUS W-sample channel (excludes j)."""
    j0 = max(0, j - W)
    seg = mid[j0:j]
    if not seg:
        return {"don_pos": 0.5, "don_break": 0.0}
    hi, lo = max(seg), min(seg)
    rng = (hi - lo) or 1.0
    px = mid[j]
    brk = (px - hi) / rng if px > hi else ((px - lo) / rng if px < lo else 0.0)
    return {"don_pos": (px - lo) / rng, "don_break": brk}


def pivot_levels(H, L, C):
    P = (H + L + C) / 3.0
    return {"P": P, "R1": 2 * P - L, "S1": 2 * P - H,
            "R2": P + (H - L), "S2": P - (H - L), "H": H, "L": L}


def pivot_features(price, levels):
    if not levels:
        return {"piv_pos": 0.5, "piv_dist": 0.5, "piv_relP": 0.0}
    rng = (levels["H"] - levels["L"]) or 1.0
    dist = min(abs(price - levels[k]) for k in ("P", "R1", "R2", "S1", "S2")) / rng
    return {"piv_pos": (price - levels["S2"]) / (2 * rng),
            "piv_dist": dist,
            "piv_relP": (price - levels["P"]) / rng}


def day_aggregates(mid, day_by_sample):
    """Per (month) day: H/L/C, first sample index. Returns dict day->info."""
    days = {}
    for idx, d in enumerate(day_by_sample[:len(mid)]):
        info = days.get(d)
        if info is None:
            days[d] = {"first": idx, "last": idx, "H": mid[idx], "L": mid[idx],
                       "C": mid[idx]}
        else:
            info["last"] = idx
            if mid[idx] > info["H"]:
                info["H"] = mid[idx]
            if mid[idx] < info["L"]:
                info["L"] = mid[idx]
            info["C"] = mid[idx]
    return days


def prev_day_levels(days):
    """Map each day -> pivot levels computed from the PREVIOUS trading day."""
    out = {}
    prev = None
    for d in sorted(days):
        out[d] = pivot_levels(days[prev]["H"], days[prev]["L"], days[prev]["C"]) if prev is not None else None
        prev = d
    return out


def new2_features(mid, j, day_by_sample, day_levels, day_first, mid_prefix, prev_range):
    feats = {}
    f3 = fib_leg_features(mid, j, 1080, "fib")
    feats.update(f3)
    f1 = fib_leg_features(mid, j, 360, "f1")
    feats.update({"f1_pos": f1["f1_pos"], "f1_dist": f1["f1_dist"],
                  "f1_depth": f1["f1_depth"]})
    feats.update(donchian_features(mid, j, 180))
    px = mid[j]
    d = day_by_sample[j] if j < len(day_by_sample) else -1
    feats.update(pivot_features(px, day_levels.get(d)))
    ds = day_first.get(d, 0)
    span = max(1, j - ds)
    day_mean = (mid_prefix[j + 1] - mid_prefix[ds]) / (span + 1)
    feats["twap_dev"] = (px - day_mean) / (prev_range.get(d) or 1.0)
    return feats


# ------------------------------------------------------------------- pyramiding
def spawn_children(mother, mid, direction, gap_samp, gap_mult, max_children, cost):
    """Children inside the mother's lifespan; close WITH the mother (her exit px)."""
    rng = mother.get("rng") or 0.0
    children = []
    last_j, last_px = mother["entry_j"], mother["entry"]
    j = mother["entry_j"] + 1
    while j < mother["exit_j"] and len(children) < max_children:
        if j - last_j >= gap_samp:
            fav = direction * (mid[j] - last_px)
            j0 = max(0, j - 100)
            slope_ok = direction * (mid[j] - mid[j0]) > 0 if j > j0 else False
            if slope_ok and rng > 0 and fav >= gap_mult * rng:
                lot = LOT_SCHEME[min(len(children), len(LOT_SCHEME) - 1)]
                raw = direction * (mother["exit"] - mid[j]) - cost
                children.append({**mother, "entry_j": j, "entry": mid[j],
                                 "pnl": round(lot * raw, 2), "lot": lot,
                                 "child": len(children) + 1})
                last_j, last_px = j, mid[j]
        j += 1
    return children


def expand_pyramid(trades, mid, direction, params, cost):
    out = []
    n_children = 0
    for t in trades:
        out.append(t)
        if params:
            ch = spawn_children(t, mid, direction, params["gap_samp"],
                                params["gap_mult"], params["max_children"], cost)
            n_children += len(ch)
            out.extend(ch)
    return out, n_children


def tune_pyramid(fit_by_month, mids, direction, base_pf, cost):
    """Grid on fit: (gap_samples, gap_mult x rng, max_children). Adopt by PF."""
    best = None
    for gap_samp in (1, 3, 6, 12):
        for gap_mult in (0.25, 0.5, 1.0):
            for max_ch in (3, 5):
                trs = []
                for lab, trades in fit_by_month.items():
                    exp, _ = expand_pyramid(trades, mids[lab], direction,
                                            {"gap_samp": gap_samp, "gap_mult": gap_mult,
                                             "max_children": max_ch}, cost)
                    trs += exp
                st = smt.stats_of(trs)
                key = (st["pf"], st["net"])
                if best is None or key > best[0]:
                    best = (key, {"gap_samp": gap_samp, "gap_mult": gap_mult,
                                  "max_children": max_ch}, st)
    if best and best[2]["pf"] >= base_pf + 0.10:
        # consistency: expanded PF must not drop in EITHER fit month
        ok = True
        for lab, trades_m in fit_by_month.items():
            base_m = smt.stats_of(trades_m)["pf"]
            exp_m, _ = expand_pyramid(trades_m, mids[lab], direction, best[1], cost)
            if smt.stats_of(exp_m)["pf"] < base_m - 1e-9:
                ok = False
                break
        if ok:
            return best[1], best[2]
    return None, None


# ------------------------------------------------------------------- mining
def mine_filter(fit_trades):
    """Best single NEW2-chart confirmation filter: keep subset maximising fit PF."""
    total = len(fit_trades)
    best = None
    for f in NEW2_FEATS:
        vals = sorted(t["feats"][f] for t in fit_trades if t["feats"].get(f) is not None)
        if len(vals) < 40:
            continue
        for qi in range(1, 10):
            thr = vals[min(len(vals) - 1, int(len(vals) * qi / 10))]
            for d in (">=", "<="):
                blk = {"feature": f, "direction": d, "threshold": thr}
                kept = [t for t in fit_trades if slm._blocked1(t["feats"], blk)]
                if len(kept) < max(30, 0.5 * total):
                    continue
                st = smt.stats_of(kept)
                key = (st["pf"], st["net"])
                if best is None or key > best[0]:
                    best = (key, {"keep_if": blk, "kept": len(kept)}, st)
    return (best[1], best[2]) if best else (None, None)


# ------------------------------------------------------------------- PF stats
def monthly_pf_stats(conv, selective_names):
    rows = {m["name"]: m for m in conv["per_motor"]}
    per_month = {}
    for lab in conv["months"]:
        pfs = [rows[n]["stats"][lab]["pf"] for n in selective_names if n in rows]
        per_month[lab] = {"mean": round(statistics.mean(pfs), 3),
                          "median": round(statistics.median(pfs), 3),
                          "min": round(min(pfs), 3), "max": round(max(pfs), 3)}
    per_motor = {}
    for n in selective_names:
        pfs = [rows[n]["stats"][lab]["pf"] for lab in conv["months"] if n in rows]
        per_motor[n] = {"mean": round(statistics.mean(pfs), 3),
                        "min": round(min(pfs), 3), "max": round(max(pfs), 3),
                        "pf_by_month": {lab: round(rows[n]["stats"][lab]["pf"], 3)
                                        for lab in conv["months"]}}
    return {"per_month": per_month, "per_motor": per_motor}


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

    # ---- day arrays + detector context per month
    month_ctx = {}
    for lab in labels_in:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        day_by_sample = []
        n_ticks = len(ticks)
        for jj in range((n_ticks + 9) // 10):
            day_by_sample.append(int(ticks[min(n_ticks - 1, jj * 10)].ts // 86400))
        del ticks
        mid = mids[lab]
        days = day_aggregates(mid, day_by_sample)
        levels = prev_day_levels(days)
        day_first = {d: info["first"] for d, info in days.items()}
        prev_range = {}
        prev = None
        for d in sorted(days):
            prev_range[d] = (days[prev]["H"] - days[prev]["L"]) if prev is not None else 0.0
            prev = d
        pref = [0.0]
        s = 0.0
        for v in mid:
            s += v
            pref.append(s)
        month_ctx[lab] = {"day": day_by_sample, "levels": levels,
                          "day_first": day_first, "pref": pref, "prev_range": prev_range}
        print(f"[month] {lab}: days={len(days)} levels={sum(1 for v in levels.values() if v)}", flush=True)

    # ---- replay mothers + attach detector features
    trades_by_motor = {}
    pf_stats = monthly_pf_stats(conv, [m["name"] for m in selective])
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
            by_j = {r["j"]: r for r in fired}
            mc = month_ctx[lab]
            for t in trs:
                t["rng"] = by_j[t["entry_j"]]["rng"]
                t["motor"] = name
                t["feats"] = {**t["feats"],
                              **new2_features(mids[lab], t["entry_j"], mc["day"],
                                              mc["levels"], mc["day_first"],
                                              mc["pref"], mc["prev_range"])}
            per_month[lab] = trs
        trades_by_motor[name] = {"rec": rec, "direction": direction, "trades": per_month}
        print(f"[trades] {name}: " + " ".join(f"{l}={len(per_month[l])}" for l in labels_in), flush=True)

    # ---- per motor: detector method on fit, then pyramid on surviving mothers
    per_motor = []
    books_before, books_after = {lab: [] for lab in labels_in}, {lab: [] for lab in labels_in}
    for name, v in trades_by_motor.items():
        direction = v["direction"]
        trades = v["trades"]
        fit_trades = [t for m in FIT_MONTHS for t in trades[m]]
        fit_losers = [t for t in fit_trades if t["pnl"] < 0]
        fit_winners = [t for t in fit_trades if t["pnl"] > 0]
        base_st = smt.stats_of(fit_trades)
        lives = sorted(t["exit_j"] - t["entry_j"] for t in fit_trades)
        life_med = lives[len(lives) // 2] if lives else 0

        def sub(t):
            return {**t, "feats": {f: t["feats"][f] for f in NEW2_FEATS if f in t["feats"]}}

        fib_blk = slm.mine_blocker_vs([sub(t) for t in fit_losers],
                                      [sub(t) for t in fit_winners], min_capture=0.25)
        filt, filt_st = mine_filter(fit_trades)
        cands = {"none": (None, base_st)}
        if filt and filt_st["pf"] >= base_st["pf"] + 0.25:
            cands["fib_filter"] = (filt, filt_st)
        if fib_blk and fib_blk.get("ratio", 999) < 999:
            kept = [t for t in fit_trades if not slm._blocked1(t["feats"], fib_blk)]
            st = smt.stats_of(kept)
            if st["pf"] >= base_st["pf"] + 0.25:
                cands["fib_blocker"] = (fib_blk, st)
        r1 = r1_blockers.get(name)
        if r1 and r1.get("ratio", 999) < 999:
            kept = [t for t in fit_trades if not slm._blocked1(t["feats"], r1)]
            st = smt.stats_of(kept)
            if st["pf"] >= base_st["pf"] + 0.25:
                cands["single_r1"] = (r1, st)
        def _apply_named(cur, mth, rul):
            if mth == "fib_filter":
                return [t for t in cur if slm._blocked1(t["feats"], rul["keep_if"])]
            if mth in ("fib_blocker", "single_r1"):
                return [t for t in cur if not slm._blocked1(t["feats"], rul)]
            return list(cur)

        ranked = sorted((k for k in cands if k != "none"),
                        key=lambda k: (cands[k][1]["pf"], cands[k][1]["net"]), reverse=True)
        chosen, rule = "none", None
        for k in ranked:
            ok = True
            for lab in FIT_MONTHS:
                before_pf = smt.stats_of(trades[lab])["pf"]
                after_pf = smt.stats_of(_apply_named(trades[lab], k, cands[k][0]))["pf"]
                if after_pf < before_pf - 1e-9:
                    ok = False
                    break
            if ok:
                chosen, rule = k, cands[k][0]
                break

        def apply_base(cur):
            if chosen == "fib_filter":
                return [t for t in cur if slm._blocked1(t["feats"], rule["keep_if"])]
            if chosen in ("fib_blocker", "single_r1"):
                return [t for t in cur if not slm._blocked1(t["feats"], rule)]
            return list(cur)

        base_by_month = {lab: apply_base(trades[lab]) for lab in labels_in}
        base_fit = [t for m in FIT_MONTHS for t in base_by_month[m]]
        base_fit_st = smt.stats_of(base_fit)
        pyr_params, pyr_fit_st = tune_pyramid(
            {m: base_by_month[m] for m in FIT_MONTHS}, mids, direction,
            base_fit_st["pf"], args.cost)

        entry = {"name": name, "chosen_method": chosen, "base_rule": rule,
                 "fib_blocker": fib_blk, "fib_filter": filt,
                 "life_median_samples": life_med,
                 "pyramid_params": pyr_params,
                 "pyramid_fit": pyr_fit_st,
                 "fit_scores": {k: v2[1] for k, v2 in cands.items()},
                 "before": {}, "after": {}, "children_spawned": {}}
        for lab in labels_in:
            final, nch = expand_pyramid(base_by_month[lab], mids[lab], direction,
                                        pyr_params, args.cost)
            entry["before"][lab] = smt.stats_of(trades[lab])
            entry["after"][lab] = smt.stats_of(final)
            entry["children_spawned"][lab] = nch
            books_before[lab].extend(trades[lab])
            books_after[lab].extend(final)
        per_motor.append(entry)
        print(f"[motor] {name}: base={chosen} pyramid={pyr_params} "
              f"children_fit={entry['children_spawned']['sep']+entry['children_spawned']['oct']}", flush=True)

    books = {lab: {"before": smt.stats_of(books_before[lab]),
                   "after": smt.stats_of(books_after[lab])} for lab in labels_in}
    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS),
               "test_months": list(TEST_MONTHS), "select_pf": args.select_pf,
               "pf_monthly_stats": pf_stats, "per_motor": per_motor, "books": books}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


METHOD_FA = {"none": "بدون فیلتر جدید", "fib_filter": "فیلتر تأیید فیبوناچی/سطح‌ها",
             "fib_blocker": "مسدودکنندهٔ فیبوناچی/سطح‌ها", "single_r1": "مسدودکنندهٔ دور ۱"}


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# فیبوناچی و سطوح کلاسیک + معاملات فرزند (هرس‌کردن) + آمار PF ماهانه")
    L.append("")
    L.append("سه خواسته روی ۱۰ موتور گزینشی (فیت = سپتامبر+اکتبر، تست = نوامبر+دسامبر): "
             "**۱)** آمار PF هر ماه (میانگین/کمینه/بیشینه)؛ **۲)** ترکیب روش‌های تشخیص دیگر — فیبوناچی اصلاحی لگ سوئینگ، "
             "کانال دونچیان، پیوت روزانه، انحراف از TWAP — با موتورها به‌صورت فیلتر تأیید یا مسدودکننده؛ "
             "**۳)** هرس‌کردن: معاملهٔ فرزند داخل معاملهٔ مادر با تأیید شیب میانگیر متوسط (نمونه‌ای ۱۰۰تایی)، "
             "فاصلهٔ ورود (حداقل نمونه + حرکت مطلوب)، لات پلکانی ۱٫۰/۱٫۵/۲٫۰/۲٫۵/۳٫۰، بستن فرزند همراه مادر (بدون خروج مستقل)، تا ۳–۵ فرزند.")
    L.append("")
    L.append("## آمار PF ماهانه (میانگین / کمینه / بیشینهٔ ۱۰ موتور گزینشی)")
    L.append("")
    L.append("| ماه | نقش | میانگین PF | میانه | کمینه | بیشینه |")
    L.append("|---|---|---|---|---|---|")
    for lab in summary["months"]:
        r = summary["pf_monthly_stats"]["per_month"][lab]
        role = "فیت" if lab in summary["fit_months"] else "تست"
        L.append(f"| {lab} | {role} | {r['mean']:.3f} | {r['median']:.3f} | {r['min']:.3f} | {r['max']:.3f} |")
    L.append("")
    L.append("| موتور | میانگین PF چهار ماه | کمینه | بیشینه |")
    L.append("|---|---|---|---|")
    for n, r in summary["pf_monthly_stats"]["per_motor"].items():
        L.append(f"| {n} | {r['mean']:.3f} | {r['min']:.3f} | {r['max']:.3f} |")
    L.append("")
    L.append("## خانواده‌های تشخیص دیگر — چه داریم؟")
    L.append("")
    L.append("- **پیاده و تست‌شده در این دور:** فیبوناچی اصلاحی/امتداد لگ سوئینگ (۱ و ۳ ساعته، فاصله تا نزدیک‌ترین سطح و جیب طلایی ۰٫۶۱۸)، کانال دونچیان ۳۰ دقیقه‌ای (بریک‌اوت نسبت به پنجرهٔ قبلی)، پیوت‌های روزانهٔ فلور P/R/S، انحراف از TWAP روزانه.")
    L.append("- **نام‌برده برای دورهای بعد:** ساختار ابر ایچیموکو و کراس تنکان/کیجون، فن گن (زاویه‌های شیب)، شمارش امواج الیوت، الگوهای هارمونیک XABCD (نسبت‌های فیبوناچی بین لگ‌ها)، اردر بلاک و FVG در سبک SMC/ICT، باندهای VWAP (نیازمند حجم واقعی)، استاپ لاک‌پشتی دونچیان، بولینگر %B و کانال ATR (بخشی در z100/z1000 فعلی هست).")
    L.append("")
    L.append("## ترکیب فیبوناچی/سطح‌ها با هر موتور + هرس‌کردن (اثر روی تست)")
    L.append("")
    L.append("| موتور | عمر میانه (نمونه) | روش پایه | هرس‌کردن | فرزند فیت/تست | نوامبر قبل→بعد (برد٪/PF) | دسامبر قبل→بعد (برد٪/PF) |")
    L.append("|---|---|---|---|---|---|---|")
    for m in summary["per_motor"]:
        def _bs(lab):
            x, y = m["before"][lab], m["after"][lab]
            return f"{x['win_pct']:.0f}%/{x['pf']:.2f} → {y['win_pct']:.0f}%/{y['pf']:.2f}"
        pp = m.get("pyramid_params")
        ptxt = (f"فاصله {pp['gap_samp']} نمونه، {pp['gap_mult']}×rng، تا {pp['max_children']}" if pp else "—")
        ch = m["children_spawned"]
        L.append(f"| {m['name']} | {m['life_median_samples']} | {METHOD_FA.get(m['chosen_method'], m['chosen_method'])} | "
                 f"{ptxt} | {ch['sep']+ch['oct']}/{ch['nov']+ch['dec']} | {_bs('nov')} | {_bs('dec')} |")
    L.append("")
    L.append("**جمع‌بندی صادقانهٔ تست:** فیلترهای فیبوناچی/سطحیِ معدن‌شده روی فیت در تست تعمیم نیافتند (دفتر نوامبر PF از ۲٫۳۰۴ به ۱٫۸۰۵ رسید) — حتی با قاعدهٔ ثبات دوماهه، چون هر دو ماه فیت نزولی‌اند و رژیم تست عوض می‌شود. هرس‌کردن ضرب‌کنندهٔ کیفیت مادر است نه لبهٔ مستقل: روی M013 در دسامبر خالص را از +۴۹ به +۱۵۱ برد ولی در نوامبر (مادرِ در حال باختن) از ‎−۲۶‎ به ‎−۱۰۶‎ رساند. تنها فیلتر سطحی که هر دو ماه تست را بهتر کرد f1_depth موتور M009 بود (PF ‏۳٫۲۸→۳٫۷۰ و ۲٫۴۵→۳٫۴۹) — نامزد دور بعد روی دادهٔ تازه، نه اثبات‌شده. دو مسدودکنندهٔ دور ۱ (M006/M013) همچنان تنها موارد اثبات‌شده‌اند.")
    L.append("")
    L.append("## دفتر قبل/بعد")
    L.append("")
    L.append("| ماه | نقش | قبل | بعد |")
    L.append("|---|---|---|---|")
    for lab in summary["months"]:
        role = "فیت" if lab in summary["fit_months"] else "تست"
        a, c = summary["books"][lab]["before"], summary["books"][lab]["after"]
        L.append(f"| {lab} | {role} | {a['n']} / {a['win_pct']:.1f}% / {a['pf']:.3f} / {a['net']:+.2f} | "
                 f"{c['n']} / {c['win_pct']:.1f}% / {c['pf']:.3f} / {c['net']:+.2f} |")
    L.append("")
    L.append("## فرض‌ها و مرزها")
    L.append("")
    L.append("- فیبوناچی این دور از لگ سوئینگِ انتهاییِ پنجره (سقف/کف پایانی) محاسبه می‌شود، نه پیوت تأییدشده با تأخیر؛ پیوت روزانه از مید نمونه‌ای است نه OHLC تیک.")
    L.append("- عمر میانهٔ مادرها در این سیستم فقط ~۲ نمونه است (تریلینگ تنگِ بهینهٔ PF)، پس فرزندها بیشتر در دمِ عمرهای طولانی و موتور ۱۰۰تیکی ظاهر می‌شوند؛ موتور مادرِ روندبلند برای هرس‌کردنِ پررنگ، بیلد بعدی است.")
    L.append("- فرزند در قیمت خروجِ مادر (سطح تریل/استاپ) بسته می‌شود؛ هزینه متناسب با لات فرض شده. انتخاب‌ها فقط روی فیت؛ تست دست‌نخورده.")
    L.append("- معدن‌کاوی فیلترها در دور اول روی فیت بیش‌برازش داشت (ده‌ها نامزد، برندهٔ خوش‌شانسِ فیت در تست مُرد)؛ از این دور قاعدهٔ ثبات الزامی شد: روش فقط وقتی انتخاب می‌شود که PF در **هر دو ماه فیت جداگانه** هم کم نشود — همان قاعدهٔ «رابطه باید در هر دو ماه برقرار باشد».")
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
                    help="lab=path pairs, comma separated")
    ap.add_argument("--out-json", default="/tmp/shape_fib_pyramid.json")
    ap.add_argument("--out-md", default="docs/shape-fib-pyramid.md")
    ap.add_argument("--cost", type=float, default=0.30)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
