"""Convolution motors: matched filters learned from detected trends, 2-fit/2-test.

Design (the user's): four months -- two for FIT (Sep+Oct 2026), two for TEST
(Nov+Dec 2026, Dec partial to the 20th and the first up-month we have).
Relations must hold in BOTH test months. No single idea is used alone:
frequency/time features from the previous steps remain in the feature set;
convolution adds a different physical layer:

  * GAUSSIAN (convolution) trend filters: trailing Gaussian kernels built as
    three repeated boxcars (prefix-sum O(n)), at 100/500/1000/3600 ticks --
    smoother than boxcar MAs, causal. Features: Gaussian slopes, Gaussian
    spreads, bandpass components (fast Gaussian minus slow Gaussian,
    noise-normalised) -- a filter-bank view of trend vs cycle.
  * MATCHED FILTERS (convolution with learned templates): detected trend
    exemplars (atlas UP_START/DOWN_START events, sine segments) are
    extracted at lengths 1000 and 3600 ticks, normalised and averaged
    into templates (sine template = first principal component of sine
    windows, power iteration). The causal correlation response of each
    template is a feature: it fires when a NEW window matches a KNOWN
    trend shape -- optimal detection theory for a known shape in noise.
    Longer templates (3600) generalise better to unseen trends.

Pipeline: concept -> templates from detected trends -> attach convolution
features -> mine relations (fit = Sep+Oct pooled quantiles, must validate
in Nov AND Dec) -> PF tuning pooled on the fit months -> arbitrated books
reported per month, test months judged separately.

Run (3 stages, checkpointed -- the 4-month feature pass alone is heavy):
  .venv/bin/python scripts/shape_conv_motors.py --stage features \
  .venv/bin/python scripts/shape_conv_motors.py --stage mining \
  .venv/bin/python scripts/shape_conv_motors.py --stage books \
  (single invocation form:)
  .venv/bin/python scripts/shape_conv_motors.py \
    --ticks sep=/tmp/sep_ticks.pkl oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl dec=/tmp/dec_ticks.pkl \
    --weekly-dirs /tmp/cfar_cache_sep/weekly /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly /tmp/cfar_cache_dec/weekly \
    --out-json /tmp/shape_conv_motors.json --out-md docs/shape-conv-motors.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import pickle
from collections import Counter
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
sms = _load("shape_motor_system", ROOT / "scripts" / "shape_motor_system.py")
smp = _load("shape_motor_pf", ROOT / "scripts" / "shape_motor_pf.py")
STEP = sa.STEP
COST = 0.30
DEC = 5                      # matched filters run at 50-tick resolution
FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")


# ------------------------------------------------------------------ filters
def trailing_boxcar(x: list[float], w: int) -> list[float]:
    n = len(x)
    pre = [0.0]
    for v in x:
        pre.append(pre[-1] + v)
    out = [0.0] * n
    for j in range(n):
        lo = max(0, j - w + 1)
        out[j] = (pre[j + 1] - pre[lo]) / (j + 1 - lo)
    return out


def gaussian_ma(x: list[float], w_samp: int, passes: int = 3) -> list[float]:
    y = x
    for _ in range(passes):
        y = trailing_boxcar(y, w_samp)
    return y


def _norm_window(win: list[float]):
    mu = sum(win) / len(win)
    dev = [v - mu for v in win]
    nor = math.sqrt(sum(d * d for d in dev))
    if nor <= 0:
        return None
    return [d / nor for d in dev]


def build_templates(dec: list[float], centers: list[int], L: int, max_ex: int = 250):
    """Mean normalised template from exemplar windows centred at centers."""
    wins = []
    step = max(1, len(centers) // max_ex)
    for c in centers[::step][:max_ex]:
        lo = c - L // 2
        if lo < 0 or lo + L > len(dec):
            continue
        w = _norm_window(dec[lo:lo + L])
        if w:
            wins.append(w)
    if not wins:
        return None
    tpl = [sum(w[i] for w in wins) / len(wins) for i in range(L)]
    nor = math.sqrt(sum(t * t for t in tpl))
    if nor <= 0:
        return None
    return [t / nor for t in tpl], len(wins)


def sine_template(dec: list[float], centers: list[int], L: int, max_ex: int = 250):
    """First principal component of sine windows (power iteration)."""
    wins = []
    step = max(1, len(centers) // max_ex)
    for c in centers[::step][:max_ex]:
        lo = c - L // 2
        if lo < 0 or lo + L > len(dec):
            continue
        w = _norm_window(dec[lo:lo + L])
        if w:
            wins.append(w)
    if len(wins) < 5:
        return None
    v = wins[0][:]
    for _ in range(25):
        acc = [0.0] * L
        for w in wins:
            d = sum(a * b for a, b in zip(w, v))
            for i in range(L):
                acc[i] += d * w[i]
        nor = math.sqrt(sum(a * a for a in acc))
        if nor <= 0:
            return None
        v = [a / nor for a in acc]
    return v, len(wins)


def matched_response(dec: list[float], tpl: list[float]) -> list[float]:
    """Causal cosine correlation of template with every window ending at i."""
    L = len(tpl)
    n = len(dec)
    out = [0.0] * n
    for i in range(L - 1, n):
        mu = 0.0
        base = i - L + 1
        for k in range(base, i + 1):
            mu += dec[k]
        mu /= L
        dot = 0.0
        nor = 0.0
        for k in range(L):
            d = dec[base + k] - mu
            dot += d * tpl[k]
            nor += d * d
        out[i] = dot / math.sqrt(nor) if nor > 0 else 0.0
    return out


def conv_features(combined: list[float], sine_flags: list[bool], events: dict, fit_end: int | None = None):
    """Gaussian filter-bank + matched-filter features on the combined series."""
    n = len(combined)
    feats: dict[str, list] = {}

    def _blank(name):
        feats[name] = [None] * n

    for nm in ("cv_gslope100", "cv_gslope1000", "cv_gspread100_1000",
               "cv_gspread500_3600", "cv_bp200", "cv_bp3600"):
        _blank(nm)
    g = {}
    for ticks_w, key in ((100, "g100"), (500, "g500"), (1000, "g1000"), (3600, "g3600")):
        w = max(1, ticks_w // STEP)
        g[key] = gaussian_ma(combined, w)
    # local noise level: mean |dev from trailing 1000-tick MA| over last 100 samples
    ma1000 = trailing_boxcar(combined, 100)
    dev_abs = [abs(a - b) for a, b in zip(combined, ma1000)]
    noise = trailing_boxcar(dev_abs, 100)
    for j in range(n):
        if j >= 10:
            feats["cv_gslope100"][j] = g["g100"][j] - g["g100"][j - 10]
        if j >= 100:
            feats["cv_gslope1000"][j] = g["g1000"][j] - g["g1000"][j - 100]
        feats["cv_gspread100_1000"][j] = g["g100"][j] - g["g1000"][j]
        feats["cv_gspread500_3600"][j] = g["g500"][j] - g["g3600"][j]
        nz = noise[j]
        if nz > 0:
            feats["cv_bp200"][j] = (g["g100"][j] - g["g1000"][j]) / nz
            feats["cv_bp3600"][j] = (g["g500"][j] - g["g3600"][j]) / nz

    # matched filters on the 50-tick decimated series
    dec = combined[::DEC]
    template_info = {}
    responses = {}
    for lticks, L in ((1000, 20), (3600, 72)):
        for kind, ev_key in (("up", "UP_START"), ("dn", "DOWN_START")):
            centers = [j // DEC for j in events.get(ev_key, [])]
            built = build_templates(dec, centers, L)
            if not built:
                continue
            tpl, nex = built
            template_info[f"{kind}{lticks}"] = nex
            responses[f"cv_mf_{kind}{lticks}"] = matched_response(dec, tpl)
        lim = fit_end if fit_end is not None else n
        sine_centers = [j // DEC for j in range(0, lim, 250) if sine_flags[j]]
        built = sine_template(dec, sine_centers, L)
        if built:
            tpl, nex = built
            template_info[f"sine{lticks}"] = nex
            r = matched_response(dec, tpl)
            responses[f"cv_mf_sine{lticks}"] = r
            responses[f"cv_mf_sine{lticks}_abs"] = [abs(v) for v in r]
    for nm, r_dec in responses.items():
        full = [None] * n
        for i, v in enumerate(r_dec):
            base = i * DEC
            for k in range(DEC):
                if base + k < n:
                    full[base + k] = v
        feats[nm] = full
    return feats, template_info


def warmup_months(ticks_lists, labels, weekly_dirs, warm_ticks=300_000):
    """Per-month feature extraction with previous-month warm-up tail.

    Memory-safe version of concatenation: each month is processed with the
    tail of the previous month prepended (enough to warm MA10000/CFAR/lab
    windows), then the warm-up samples are sliced off.
    """
    import gc
    months, bounds = {}, [0]
    prev_tail: list = []
    for idx, (lab, tl) in enumerate(zip(labels, ticks_lists)):
        vol = sa.load_volume_by_second([weekly_dirs[idx]]) if weekly_dirs and weekly_dirs[idx] else None
        stream = prev_tail + tl
        M = sa.month_features(stream, vol)
        del vol
        drop = (len(prev_tail) - 1) // STEP + 1 if prev_tail else 0
        sl = sms.slice_month(M, drop, len(M["mid_s"]))
        months[lab] = sl
        bounds.append(bounds[-1] + len(sl["mid_s"]))
        prev_tail = tl[-warm_ticks:]
        ticks_lists[idx] = []
        del M, stream
        gc.collect()
        print(f"[warmup] {lab}: samples={len(sl['mid_s'])} drop={drop}", flush=True)
    return months, bounds


# ------------------------------------------------------------------- PF tuning
def pf_tune_pooled(fires_by_month, mid_by_month, direction, scale, fit_months, cost=COST):
    best = None
    for min_n in (15, 8, 5, 1):
        for h in smp.HOLD_GRID:
            for sl in smp.SL_GRID:
                for tr in smp.TRAIL_GRID:
                    trs = []
                    for lab in fit_months:
                        trs += smp.simulate_pf(fires_by_month[lab], mid_by_month[lab],
                                               direction, scale, h, sl, tr, cost)
                    st = smt.stats_of(trs)
                    if st["n"] < min_n:
                        continue
                    key = (st["pf"], st["net"])
                    if best is None or key > best[0]:
                        best = (key, {"hold_mult": h, "sl_mult": sl, "trail_mult": tr}, st)
        if best is not None:
            break
    if best is None:
        p = {"hold_mult": 4.0, "sl_mult": None, "trail_mult": None}
        return p, None
    return best[1], best[2]


# ---------------------------------------------------------------------------- run
def _merged_rows(rows_by_scale):
    merged_scale = {}
    for L, rows in rows_by_scale.items():
        merged_scale[L] = [{**r, "month": "fit"} if r["month"] in FIT_MONTHS else r for r in rows]
    return merged_scale


def _checkpoint_months(months, labels_in, bounds, template_info, args):
    """Persist per-month mid/feats to disk; frees the big in-memory dicts."""
    import gc as _gc
    meta = {"labels": labels_in, "bounds": bounds, "template_info": template_info}
    for lab in labels_in:
        payload = {"mid_s": months[lab]["mid_s"], "feats": months[lab]["feats"]}
        Path(args.month_pkl_tpl.format(lab=lab)).write_bytes(pickle.dumps(payload, protocol=4))
        months[lab] = {"mid_s": payload["mid_s"]}
        print(f"[ckpt] {lab} saved", flush=True)
    _gc.collect()
    return meta


def _lab_stats_and_thresholds(args, labels_in):
    """Pass 1: window stats per month (mid only), pooled-quantile thresholds."""
    import gc as _gc
    from collections import Counter as _Counter
    pooled = {L: {"net_abs": [], "rng_all": []} for L in sa.LAB_SCALES}
    stats_by_month = {}
    for lab in labels_in:
        payload = pickle.loads(Path(args.month_pkl_tpl.format(lab=lab)).read_bytes())
        mid_s = payload["mid_s"]
        del payload
        stats_by_month[lab] = {}
        for L in sa.LAB_SCALES:
            stats = sa._window_stats(mid_s, L // STEP)
            stats_by_month[lab][L] = stats
            for st in stats:
                pooled[L]["net_abs"].append(abs(st["net"]))
                pooled[L]["rng_all"].append(st["rng"])
        print(f"[stats] {lab} done", flush=True)
    thresholds = {}
    for L in sa.LAB_SCALES:
        thresholds[L] = {
            "net_trend": round(max(sa.quantile(pooled[L]["net_abs"], 0.8), sa.NET_FLOOR[L]), 4),
            "rng_sine": round(max(sa.quantile(pooled[L]["rng_all"], 0.7), sa.AMP_FLOOR[L]), 4),
            "rng_range": round(sa.quantile(pooled[L]["rng_all"], 0.3), 4),
        }
    del pooled
    _gc.collect()
    return stats_by_month, thresholds


def _lab_rows_for_month(mid_s, feats, lab, stats_by_L, thresholds):
    rows_by_L = {L: [] for L in sa.LAB_SCALES}
    n = len(mid_s)
    for L in sa.LAB_SCALES:
        Ls = L // STEP
        fwd = 4 * Ls
        for st in stats_by_L[L]:
            j = st["j"]
            shape = sa._assign_shape(st, L, thresholds[L])
            if j + fwd >= n:
                continue
            fwd_net = mid_s[j + fwd] - mid_s[j]
            anet = abs(st["net"])
            sgn = 1 if st["net"] > 0 else -1
            signed_fwd = sgn * fwd_net
            out = {
                "CONT": signed_fwd >= max(1.5, 0.25 * anet),
                "FAIL": signed_fwd <= -1.5,
                "BREAK_UP": fwd_net >= sa.BREAK_THR[L],
                "BREAK_DOWN": fwd_net <= -sa.BREAK_THR[L],
            }
            if j + Ls < n:
                nxt = mid_s[j:j + Ls + 1]
                npath = sum(abs(b - a) for a, b in zip(nxt, nxt[1:]))
                nrng = max(nxt) - min(nxt)
                neff = abs(nxt[-1] - nxt[0]) / npath if npath > 0 else 0.0
                out["PERSIST"] = bool(neff <= 0.12 and nrng >= 0.5 * st["rng"])
            else:
                out["PERSIST"] = False
            feats_row = {f: feats[f][j] for f in feats}
            rows_by_L[L].append({
                "month": lab, "j": j, "shape": shape, "net": st["net"],
                "eff": st["eff"], "rng": st["rng"], "feats": feats_row, "out": out,
            })
    return rows_by_L


def stage_features(args) -> dict:
    import gc as _gc
    if not args.ticks:
        raise SystemExit("--ticks is required for --stage features")
    ticks_lists, labels_in = [], []
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        tl = pickle.loads(Path(pth).read_bytes())
        ticks_lists.append(tl)
        labels_in.append(lab)
        print(f"[load] {lab}: {len(tl)} ticks", flush=True)
    if args.weekly_dirs and len(args.weekly_dirs) != len(labels_in):
        raise SystemExit("--weekly-dirs must align 1:1 with --ticks order (one dir per month)")
    months, bounds = warmup_months(ticks_lists, labels_in, args.weekly_dirs or [None] * len(labels_in))
    print(f"[concat] bounds={bounds} sizes={ {k: len(v['mid_s']) for k, v in months.items()} }", flush=True)

    combined = []
    combined_sine = []
    for lab in labels_in:
        combined.extend(months[lab]["mid_s"])
        combined_sine.extend(months[lab]["sine"])
    events_all = sa.label_events(combined)
    fit_end = bounds[len(FIT_MONTHS)]  # samples of the fit months in the combined series
    events = {k: [j for j in v if j < fit_end] for k, v in events_all.items()}
    print(f"[events] fit-only exemplars={ {k: len(v) for k, v in events.items()} } "
          f"(all-period totals={ {k: len(v) for k, v in events_all.items()} })", flush=True)
    cfeats, template_info = conv_features(combined, combined_sine, events, fit_end=fit_end)
    print(f"[conv] templates={template_info} feats={sorted(cfeats)}", flush=True)
    del combined, combined_sine, events_all, events
    _gc.collect()
    for lab in labels_in:
        lo, hi = bounds[labels_in.index(lab)], bounds[labels_in.index(lab) + 1]
        for nm, col in cfeats.items():
            months[lab]["feats"][nm] = col[lo:hi]
    del cfeats
    _gc.collect()

    meta = _checkpoint_months(months, labels_in, bounds, template_info, args)
    mids = {lab: months[lab]["mid_s"] for lab in labels_in}
    del months
    _gc.collect()

    stats_by_month, thresholds = _lab_stats_and_thresholds(args, labels_in)
    rows_by_scale = {L: [] for L in sa.LAB_SCALES}
    for lab in labels_in:
        payload = pickle.loads(Path(args.month_pkl_tpl.format(lab=lab)).read_bytes())
        part = _lab_rows_for_month(payload["mid_s"], payload["feats"], lab,
                                   stats_by_month[lab], thresholds)
        for L in sa.LAB_SCALES:
            rows_by_scale[L].extend(part[L])
        del payload, part
        _gc.collect()
        print(f"[rows] {lab} done", flush=True)

    payload = {"rows_by_scale": rows_by_scale, "mids": mids,
               "labels": labels_in, "bounds": bounds,
               "template_info": template_info}
    Path(args.rows_pkl).write_bytes(pickle.dumps(payload, protocol=4))
    print(f"[write] {args.rows_pkl}", flush=True)
    return payload



def stage_mining(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    rows_by_scale, labels_in = payload["rows_by_scale"], payload["labels"]
    merged_scale = _merged_rows(rows_by_scale)
    mine_labels = ["fit"] + [m for m in TEST_MONTHS if m in labels_in]
    relations = sa.mine_lab_relations(merged_scale, mine_labels)
    print(f"[labs] relations={len(relations)}", flush=True)
    motors, tier = sa.build_motors(relations, merged_scale, mine_labels)
    print(f"[labs] motors={len(motors)} tier={tier}", flush=True)
    rel_map = {(r["scale"], r["group"], r["outcome"], r["rule"]): r["preds"] for r in relations}
    out_motors = []
    for motor in motors:
        preds = rel_map.get((motor["scale"], motor["group"], motor["outcome"], motor["rule"]), [])
        out_motors.append({**motor, "preds": preds})
    result = {"motors": out_motors, "tier": tier, "n_relations": len(relations)}
    Path(args.motors_json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.motors_json}", flush=True)
    return result


def stage_books(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    rows_by_scale, labels_in = payload["rows_by_scale"], payload["labels"]
    mids, template_info = payload["mids"], payload["template_info"]
    saved = json.loads(Path(args.motors_json).read_text(encoding="utf-8"))
    motors, tier = saved["motors"], saved["tier"]

    per_motor = []
    trades_by_month_motor = {lab: {} for lab in labels_in}
    for motor in motors:
        name = motor["name"]
        direction = smt.motor_direction(motor["group"], motor["outcome"])
        if direction is None or not motor.get("preds"):
            continue
        scale = int(motor["scale"])
        fires = {lab: smt.collect_fires([r for r in rows_by_scale[scale] if r["month"] == lab], motor)
                 for lab in labels_in}
        if sum(len(fires[m]) for m in FIT_MONTHS) == 0:
            continue
        params, _ = pf_tune_pooled(fires, mids, direction, scale, FIT_MONTHS, args.cost)
        rec = {"name": name, "scale": scale, "group": motor["group"], "outcome": motor["outcome"],
               "rule": motor["rule"], "direction": direction, "pf_params": params,
               "uses_conv": any(p[0].startswith("cv_") for p in motor["preds"]), "stats": {}}
        for lab in labels_in:
            trs = smp.simulate_pf(fires[lab], mids[lab], direction, scale,
                                  params["hold_mult"], params["sl_mult"],
                                  params["trail_mult"], args.cost)
            rec["stats"][lab] = smt.stats_of(trs)
            trades_by_month_motor[lab][name] = trs
        fit_trs = [t for m in FIT_MONTHS for t in trades_by_month_motor[m][name]]
        rec["fit_pooled"] = smt.stats_of(fit_trs)
        rec["lot_mult"] = smp.lot_mult_pf(rec["fit_pooled"]["pf"])
        per_motor.append(rec)
        print(f"[motor] {name}: fitPF={rec['fit_pooled']['pf']:.2f} "
              + " ".join(f"{m}={rec['stats'][m]['pf']:.2f}" for m in TEST_MONTHS if m in rec["stats"])
              + f" conv={rec['uses_conv']}", flush=True)

    tiers_sorted = sorted({m["lot_mult"] for m in per_motor}, reverse=True) or [1.0]
    rank_all = {m["name"]: tiers_sorted.index(m["lot_mult"]) for m in per_motor}
    pf_mult = {m["name"]: m["lot_mult"] for m in per_motor}
    dir_of = {m["name"]: m["direction"] for m in per_motor}
    sel_names = {m["name"] for m in per_motor if m["fit_pooled"]["pf"] >= args.select_pf}

    books = {}
    for lab in labels_in:
        out = {}
        for tag, names in (("ALL", [m["name"] for m in per_motor]), ("SEL", sorted(sel_names))):
            by = {n: trades_by_month_motor[lab][n] for n in names if n in trades_by_month_motor[lab]}
            kept = smp.arbitrate(by, rank_all, dir_of=dir_of, opposite_only=True)
            out[tag] = smp.scaled_stats(kept, lambda t: pf_mult.get(t["motor"], 1.0))
            out[tag + "_n"] = len(kept)
        books[lab] = out

    exit_reasons = Counter()
    for lab in labels_in:
        for trs in trades_by_month_motor[lab].values():
            exit_reasons.update(t["reason"] for t in trs)

    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS), "test_months": list(TEST_MONTHS),
               "cost_per_trade": args.cost, "select_pf": args.select_pf,
               "template_exemplars": template_info, "motor_tier": tier,
               "n_motors": len(per_motor), "n_selective": len(sel_names),
               "per_motor": per_motor, "books": books, "exit_reasons": dict(exit_reasons)}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def run(args) -> dict:
    if args.stage == "features":
        return stage_features(args)
    if args.stage == "mining":
        return stage_mining(args)
    return stage_books(args)



def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# موتورهای کانولوشن: قالب‌های روند + فیت دو ماهه / تست دو ماهه")
    L.append("")
    L.append("## طراحی")
    L.append("")
    L.append("- **فیت:** سپتامبر+اکتبر ۲۰۲۶ (آستانهٔ رابطه‌ها از تجمع هر دو ماه؛ تیون PF تجمیعی روی هر دو).")
    L.append("- **تست:** نوامبر+دسامبر ۲۰۲۶ (دسامبر تا ۲۰م، ماه ناقص و اولین ماه صعودی داده‌ها). رابطه باید در هر دو ماه تست lift داشته باشد.")
    L.append("- **فیلتر گاوسی کانولوشنی:** میانگین‌های گاوسی علّی در ۱۰۰/۵۰۰/۱۰۰۰/۳۶۰۰ تیک (سه عبور باکس‌کار) + شیب‌ها و مؤلفه‌های باندگذر نرمال‌شده با نویز.")
    L.append("- **فیلتر تطبیقی (matched filter):** قالب روند فقط از رویدادهای تشخیص‌داده‌شدهٔ UP_START/DOWN_START و بخش‌های سینوسیِ ماه‌های فیت ساخته شد "
             "(طول‌های ۱۰۰۰ و ۳۶۰۰ تیک؛ برای سینوس مؤلفهٔ اصلی اول پنجره‌ها). پاسخ کانولوشن علّی با شباهت کسینوسی بین پنجرهٔ جاری و قالب سنجیده می‌شود — آشکارساز بهینهٔ شکل شناخته‌شده در نویز گاوسی.")
    L.append(f"- قالب‌ها از چند نمونهٔ واقعی ساخته شدند: `{summary['template_exemplars']}`")
    L.append("")
    L.append("## دفترها به تفکیک ماه (n / PF / خالص$) — آربیتراژ جهت‌محور + لات پلکانی PF")
    L.append("")
    L.append("| ماه | نقش | همهٔ موتورها | گزینشی PF≥" + f"{summary['select_pf']:g}" + " |")
    L.append("|---|---|---|---|")
    for lab in summary["months"]:
        role = "فیت" if lab in summary["fit_months"] else "تست"
        a, s = summary["books"][lab]["ALL"], summary["books"][lab]["SEL"]
        L.append(f"| {lab} | {role} | {a['n']} / {a['pf']:.3f} / {a['net']:+.2f} | {s['n']} / {s['pf']:.3f} / {s['net']:+.2f} |")
    L.append("")
    L.append(f"موتورها: {summary['n_motors']} (گزینشی: {summary['n_selective']})؛ استفاده‌کننده از فیچر کانولوشن: "
             f"{sum(1 for m in summary['per_motor'] if m['uses_conv'])}. دلیل خروج: `{summary['exit_reasons']}`")
    L.append("")
    L.append("## موتورها (PF فیت تجمیعی و PF هر ماه)")
    L.append("")
    head = "| موتور | کانو؟ | PF فیت | " + " | ".join(summary["test_months"]) + " | قانون |"
    L.append(head)
    L.append("|" + "---|" * (3 + len(summary["test_months"]) + 1))
    for m in sorted(summary["per_motor"], key=lambda x: -x["fit_pooled"]["pf"]):
        cells = " | ".join(f"{m['stats'][t]['pf']:.2f}" for t in summary["test_months"] if t in m["stats"])
        L.append(f"| {m['name']} | {'✓' if m['uses_conv'] else '—'} | {m['fit_pooled']['pf']:.2f} | {cells} | {m['rule']} |")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- تیون و گزینش فقط از ماه‌های فیت؛ ماه‌های تست در هیچ انتخابی دخیل نبوده‌اند.")
    L.append("- پرشدن خروج روی نمونهٔ ۱۰ تیک (خوش‌بینانه برای تریلینگ)؛ تأیید تیک‌به‌تیک گام بعدی.")
    L.append("- دسامبر ناقص است (۱ تا ۲۰ دسامبر). قالب‌های کانولوشن فقط از رویدادهای ماه‌های فیت (سپتامبر+اکتبر) ساخته شده‌اند و پاسخ در هر لحظه علّی است (فقط گذشته) — تست کاملاً ناشناخته است.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="*", default=[])  # required only for --stage features
    ap.add_argument("--weekly-dirs", nargs="*", default=[])
    ap.add_argument("--out-json", default="/tmp/shape_conv_motors.json")
    ap.add_argument("--out-md", default="docs/shape-conv-motors.md")
    ap.add_argument("--cost", type=float, default=COST)
    ap.add_argument("--select-pf", type=float, default=2.0)
    ap.add_argument("--stage", choices=("features", "mining", "books"), default="features")
    ap.add_argument("--rows-pkl", default="/tmp/conv_rows.pkl")
    ap.add_argument("--motors-json", default="/tmp/conv_motors.json")
    ap.add_argument("--month-pkl-tpl", default="/tmp/conv_month_{lab}.pkl")
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md and args.stage == "books":
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
