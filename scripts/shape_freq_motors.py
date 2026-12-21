"""Time-frequency motors: spectral cycle features, step experiment, mining.

Signal-processing idea (the user's): take the market into the frequency /
time-frequency domain, filter there, and cluster market regimes in THAT
space -- a sine market has a concentrated spectrum with a dominant period;
a trend is low-frequency energy; noise is flat. Motors built on spectral
coordinates may need far fewer confirmations, because the regime is in the
features themselves.

Implementation (causal, pure Python):
  * Resonator bank = exponentially-windowed STFT: for bins k=1..16,
    z_k <- lambda * exp(-2pi i k/W) * z_k + r_j on the detrended residual
    r = mid - trailing_mean(W). Powers give, per sample: dominant period,
    spectral concentration (max/total), spectral entropy, low/high band
    shares, centroid. Concentration is a CONTINUOUS sine-ness measure,
    replacing the binary sine flag.
  * Autocorrelations of the residual at 100/500-tick lags.
  * Haar wavelet details at 200/1000/3600 ticks, volatility-normalised.

Step experiment (the user: "not necessarily 10 ticks"): the spectral
features are built at sampling steps of 5, 10 and 20 ticks. Each is scored
by how well 1000-tick exemplar windows CLUSTER in spectral space vs the
time-domain baseline (shape purity + FAIL-rate spread across clusters).
The winning step's features are then mapped onto lab rows by tick index
and mined exactly like before; PF tuning and the direction-aware
arbitrated book follow the previous pipeline. Concept first, tuning last.

Run:
  .venv/bin/python scripts/shape_freq_motors.py \
    --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
    --weekly-dirs /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly \
    --out-json /tmp/shape_freq_motors.json --out-md docs/shape-freq-motors.md
"""
from __future__ import annotations

import argparse
import cmath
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
COST = 0.30
SP_NAMES = ("sp_dom_period", "sp_conc", "sp_entropy", "sp_low", "sp_high",
            "sp_centroid", "sp_ac100", "sp_ac500",
            "sp_haar200", "sp_haar1000", "sp_haar3600")


# ------------------------------------------------------------ spectral features
def spectral_series(series: list[float], step_ticks: int, win_ticks: int = 1800,
                    K: int = 16):
    """Resonator-bank spectrum of the detrended residual. Returns (feats, resid)."""
    n = len(series)
    W = max(16, int(round(win_ticks / step_ticks)))
    lam = 1.0 - 1.0 / W
    pre = [0.0]
    for v in series:
        pre.append(pre[-1] + v)
    resid = [0.0] * n
    for j in range(n):
        lo = max(0, j - W + 1)
        resid[j] = series[j] - (pre[j + 1] - pre[lo]) / (j + 1 - lo)
    rot = [0j] + [lam * cmath.exp(-2j * math.pi * k / W) for k in range(1, K + 1)]
    z = [0j] * (K + 1)
    out = {nm: [None] * n for nm in SP_NAMES[:6]}
    logK = math.log(K)
    for j in range(n):
        rj = resid[j]
        powers = []
        for k in range(1, K + 1):
            z[k] = rot[k] * z[k] + rj
            powers.append(z[k].real * z[k].real + z[k].imag * z[k].imag)
        if j < W // 2:
            continue
        tot = sum(powers)
        if tot <= 0:
            continue
        kmax = 1 + max(range(K), key=lambda i: powers[i])
        ent = 0.0
        for p in powers:
            if p > 0:
                q = p / tot
                ent -= q * math.log(q)
        out["sp_dom_period"][j] = (W / kmax) * step_ticks
        out["sp_conc"][j] = powers[kmax - 1] / tot
        out["sp_entropy"][j] = ent / logK
        out["sp_low"][j] = sum(powers[:3]) / tot
        out["sp_high"][j] = sum(powers[8:]) / tot
        out["sp_centroid"][j] = sum((i + 1) * p for i, p in enumerate(powers)) / tot
    return out, resid


def autocorr_haar(series: list[float], resid: list[float], step_ticks: int):
    """Lag autocorrelations of the residual + Haar details, prefix-sum based."""
    n = len(series)
    out = {nm: [None] * n for nm in SP_NAMES[6:]}
    win = max(16, int(round(3600 / step_ticks)))
    pre_r2 = [0.0]
    for v in resid:
        pre_r2.append(pre_r2[-1] + v * v)
    for lag_ticks, nm in ((100, "sp_ac100"), (500, "sp_ac500")):
        lag = max(1, int(round(lag_ticks / step_ticks)))
        prod = [0.0] * n
        for i in range(lag, n):
            prod[i] = resid[i] * resid[i - lag]
        pre_p = [0.0]
        for v in prod:
            pre_p.append(pre_p[-1] + v)
        for j in range(n):
            if j < win // 2:
                continue
            lo = max(0, j - win + 1)
            den = pre_r2[j + 1] - pre_r2[lo]
            if den > 0:
                out[nm][j] = (pre_p[j + 1] - pre_p[lo]) / den
    pre_x = [0.0]
    for v in series:
        pre_x.append(pre_x[-1] + v)
    pre_ad = [0.0]
    for i in range(n):
        pre_ad.append(pre_ad[-1] + (abs(series[i] - series[i - 1]) if i else 0.0))
    vol_w = max(8, int(round(1000 / step_ticks)))
    for h_ticks, nm in ((200, "sp_haar200"), (1000, "sp_haar1000"), (3600, "sp_haar3600")):
        h = max(4, int(round(h_ticks / step_ticks)))
        half = h // 2
        for j in range(n):
            if j < h:
                continue
            hi = (pre_x[j + 1] - pre_x[j + 1 - half]) / half
            lo_m = (pre_x[j + 1 - half] - pre_x[j + 1 - h]) / (h - half)
            vlo = max(0, j - vol_w + 1)
            vol = (pre_ad[j + 1] - pre_ad[vlo]) / (j + 1 - vlo)
            if vol > 0:
                out[nm][j] = (hi - lo_m) / (vol * math.sqrt(h))
    return out


def all_spectral(series: list[float], step_ticks: int):
    feats, resid = spectral_series(series, step_ticks)
    feats.update(autocorr_haar(series, resid, step_ticks))
    return feats


# ------------------------------------------------------------------- clustering
def cluster_scores(rows: list[dict], vecs: list[list[float] | None], k: int = 12):
    usable = [(r, v) for r, v in zip(rows, vecs) if v is not None and all(x is not None for x in v)]
    if len(usable) < 2 * k:
        return None
    dims = len(usable[0][1])
    means, sds = [], []
    for d in range(dims):
        col = [v[d] for _, v in usable]
        mu = sum(col) / len(col)
        var = sum((x - mu) ** 2 for x in col) / len(col)
        means.append(mu)
        sds.append(var ** 0.5 or 1.0)
    std = [[(v[d] - means[d]) / sds[d] for d in range(dims)] for _, v in usable]
    assign = sms.kmeans(std, k)
    purity_num = 0
    fail_rates = []
    for ci in range(k):
        mem = [usable[i][0] for i in range(len(usable)) if assign[i] == ci]
        if not mem:
            continue
        purity_num += Counter(r["shape"] for r in mem).most_common(1)[0][1]
        if len(mem) >= 20:
            fail_rates.append(sum(1 for r in mem if r["out"]["FAIL"]) / len(mem))
    return {"n": len(usable),
            "purity": round(purity_num / len(usable), 4),
            "fail_spread": round(max(fail_rates) - min(fail_rates), 4) if len(fail_rates) >= 2 else 0.0}


def spec_vector(feats: dict, idx: int):
    vals = []
    for nm in SP_NAMES:
        v = feats[nm][idx] if idx < len(feats[nm]) else None
        if nm == "sp_dom_period":
            v = math.log(v) if v else None
        vals.append(v)
    return vals if all(v is not None for v in vals) else None


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    ticks_lists, labels_in = [], []
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        tl = pickle.loads(Path(pth).read_bytes())
        ticks_lists.append(tl)
        labels_in.append(lab)
        print(f"[load] {lab}: {len(tl)} ticks", flush=True)
    vol = sa.load_volume_by_second(args.weekly_dirs) if args.weekly_dirs else None
    months_raw, bounds = sms.concat_months(ticks_lists, vol)
    months = {labels_in[i]: months_raw[f"m{i}"] for i in range(len(labels_in))}
    fit, val = labels_in[0], labels_in[-1]
    rows_by_scale, _, _ = sa.build_lab_rows(months)
    print("[labs] baseline rows built", flush=True)

    combined_mids = []
    for tl in ticks_lists:
        combined_mids.extend((t.bid + t.ask) / 2.0 for t in tl)

    rows1000 = rows_by_scale.get(1000, [])
    base_vecs = []
    for r in rows1000:
        f = r["feats"]
        base_vecs.append([r["net"], r["eff"], r["rng"], f.get("slope1000"),
                          f.get("curv1000"), f.get("z1000")])
    scores = {"baseline_time": cluster_scores(rows1000, base_vecs)}
    print(f"[cluster] baseline: {scores['baseline_time']}", flush=True)

    spec_by_step = {}
    for step in (5, 10, 20):
        series = combined_mids[::step]
        feats = all_spectral(series, step)
        spec_by_step[step] = feats
        vecs = []
        for r in rows1000:
            g = months[r["month"]]["samp"][r["j"]]
            vecs.append(spec_vector(feats, g // step))
        scores[f"spec_{step}t"] = cluster_scores(rows1000, vecs)
        print(f"[cluster] step {step}t: {scores[f'spec_{step}t']}", flush=True)

    def _score_key(name):
        s = scores.get(name)
        return (s["purity"] + s["fail_spread"]) if s else -1.0

    best_step = max((5, 10, 20), key=lambda st: _score_key(f"spec_{st}t"))
    print(f"[cluster] winning step: {best_step}t", flush=True)
    best_feats = spec_by_step[best_step]
    # attach spectral features onto every lab row by global tick index
    for L, rows in rows_by_scale.items():
        for r in rows:
            g = months[r["month"]]["samp"][r["j"]]
            idx = g // best_step
            for nm in SP_NAMES:
                r["feats"][nm] = best_feats[nm][idx] if idx < len(best_feats[nm]) else None

    relations = sa.mine_lab_relations(rows_by_scale, labels_in)
    print(f"[labs] relations={len(relations)}", flush=True)
    motors, tier = sa.build_motors(relations, rows_by_scale, labels_in)
    print(f"[labs] motors={len(motors)} tier={tier}", flush=True)
    rel_map = {(r["scale"], r["group"], r["outcome"], r["rule"]): r["preds"] for r in relations}

    per_motor = []
    trades_by_month_motor = {lab: {} for lab in months}
    for motor in motors:
        name = motor["name"]
        direction = smt.motor_direction(motor["group"], motor["outcome"])
        if direction is None:
            continue
        mm = {**motor, "preds": rel_map.get((motor["scale"], motor["group"],
                                             motor["outcome"], motor["rule"]), [])}
        if not mm["preds"]:
            continue
        scale = int(motor["scale"])
        fires = {lab: smt.collect_fires([r for r in rows_by_scale[scale] if r["month"] == lab], mm)
                 for lab in months}
        if not fires[fit]:
            continue
        params, _ = smp.pf_tune(fires[fit], months[fit]["mid_s"], direction, scale, args.cost)
        rec = {"name": name, "scale": scale, "group": motor["group"], "outcome": motor["outcome"],
               "rule": motor["rule"], "direction": direction, "pf_params": params,
               "uses_spec": any(p[0].startswith("sp_") for p in mm["preds"]),
               "stats": {}, "fires": {}}
        for lab in months:
            trs = smp.simulate_pf(fires[lab], months[lab]["mid_s"], direction, scale,
                                  params["hold_mult"], params["sl_mult"],
                                  params["trail_mult"], args.cost)
            rec["stats"][lab] = smt.stats_of(trs)
            rec["fires"][lab] = len(fires[lab])
            trades_by_month_motor[lab][name] = trs
        rec["lot_mult"] = smp.lot_mult_pf(rec["stats"][fit]["pf"])
        per_motor.append(rec)
        print(f"[motor] {name}: PF {rec['stats'][fit]['pf']:.2f}->{rec['stats'][val]['pf']:.2f} "
              f"spec={rec['uses_spec']}", flush=True)

    tiers_sorted = sorted({m["lot_mult"] for m in per_motor}, reverse=True) or [1.0]
    rank_all = {m["name"]: tiers_sorted.index(m["lot_mult"]) for m in per_motor}
    pf_mult = {m["name"]: m["lot_mult"] for m in per_motor}
    dir_of = {m["name"]: m["direction"] for m in per_motor}
    sel_names = {m["name"] for m in per_motor if m["stats"][fit]["pf"] >= args.select_pf}

    def book(lab, names):
        by = {n: trades_by_month_motor[lab][n] for n in names if n in trades_by_month_motor[lab]}
        kept = smp.arbitrate(by, rank_all, dir_of=dir_of, opposite_only=True)
        return smp.scaled_stats(kept, lambda t: pf_mult.get(t["motor"], 1.0)), len(kept)

    books = {}
    for lab in months:
        a_all, na = book(lab, [m["name"] for m in per_motor])
        a_sel, ns = book(lab, sorted(sel_names))
        books[lab] = {"ALL_ARB_DIR": a_all, "SEL_ARB_DIR": a_sel, "n_all": na, "n_sel": ns}

    exit_reasons = Counter()
    for lab in months:
        for trs in trades_by_month_motor[lab].values():
            exit_reasons.update(t["reason"] for t in trs)
    clusters = sms.cluster_windows(rows_by_scale.get(1000, []), k=12)

    summary = {"months": labels_in, "cost_per_trade": args.cost, "select_pf": args.select_pf,
               "step_scores": scores, "winning_step": best_step,
               "n_motors": len(per_motor), "n_selective": len(sel_names),
               "per_motor": per_motor, "books": books,
               "exit_reasons": dict(exit_reasons), "clusters_1000t": clusters}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    fit, val = summary["months"][0], summary["months"][-1]
    L = []
    L.append("# موتورهای زمان-فرکانس: طیف، چرخه و گام نمونه‌برداری")
    L.append("")
    L.append("## مفهوم")
    L.append("")
    L.append("بانک رزوناتور با میرایی (معادل STFT با پنجرهٔ نمایی و کاملاً علّی) روی باقی‌ماندهٔ روندزدایی‌شده اجرا شد: "
             "`sp_dom_period` دورهٔ غالب، `sp_conc` تمرکز طیفی (سینوس‌بودن پیوسته به‌جای پرچم باینری)، آنتروپی، سهم باندها، "
             "خودهمبستگی ۱۰۰/۵۰۰ تیک و جزئیات Haar در سه مقیاس. روند یعنی انرژی بسامد پایین متمرکز؛ سینوس یعنی قلهٔ باریک؛ "
             "نویز یعنی طیف پهن. موتورها روی همین مختصات معدن شدند.")
    L.append("")
    L.append("## آزمایش گام نمونه‌برداری (کلاسترینگ پنجره‌های ۱۰۰۰ تیک، k=12)")
    L.append("")
    L.append("| نمایش | n | خلوص شکل | گسترهٔ FAIL |")
    L.append("|---|---|---|---|")
    for nm, title in (("baseline_time", "حوزهٔ زمان (پایه)"), ("spec_5t", "طیفی ۵ تیک"),
                      ("spec_10t", "طیفی ۱۰ تیک"), ("spec_20t", "طیفی ۲۰ تیک")):
        s = summary["step_scores"].get(nm)
        if s:
            L.append(f"| {title} | {s['n']} | {s['purity']:.3f} | {s['fail_spread']:.3f} |")
    L.append("")
    L.append(f"گام برنده برای معدن‌کاوی: **{summary['winning_step']} تیک** (جمع خلوص+گستره). مفهوم مهم است نه تیکِ جادویی: "
             "در ۵ تیک نویز نمونه‌برداری بیشتر و در ۲۰ تیک جزئیات چرخه‌های کوتاه گم می‌شود.")
    L.append("")
    L.append(f"## موتورها: {summary['n_motors']} (گزینشی PF≥{summary['select_pf']:g}: {summary['n_selective']})؛ "
             f"استفاده‌کننده از فیچر طیفی: {sum(1 for m in summary['per_motor'] if m['uses_spec'])}")
    L.append("")
    L.append("| موتور | طیفی؟ | PF فیت | PF اعتبارسنجی | خالص اعتبارسنجی$ | لات× |")
    L.append("|---|---|---|---|---|---|")
    for m in sorted(summary["per_motor"], key=lambda x: -x["stats"][val]["pf"]):
        a, b = m["stats"][fit], m["stats"][val]
        L.append(f"| {m['name']} | {'✓' if m['uses_spec'] else '—'} | {a['pf']:.2f} | {b['pf']:.2f} | {b['net']:+.2f} | x{m['lot_mult']:g} |")
    L.append("")
    L.append("## دفترها (n / PF / خالص$، آربیتراژ جهت‌محور + لات پلکانی)")
    L.append("")
    L.append("| دفتر | اکتبر | نوامبر |")
    L.append("|---|---|---|")
    for b, lab in (("ALL_ARB_DIR", "همهٔ موتورها"), ("SEL_ARB_DIR", "گزینشی PF بالا")):
        a, c = summary["books"][fit][b], summary["books"][val][b]
        L.append(f"| {lab} | {a['n']} / {a['pf']:.3f} / {a['net']:+.2f} | {c['n']} / {c['pf']:.3f} / {c['net']:+.2f} |")
    L.append("")
    L.append(f"دلیل خروج‌ها: `{summary['exit_reasons']}`")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- تیون PF و گزینش فقط با اکتبر؛ نوامبر اعتبارسنجی. خروج تریلینگ روی نمونهٔ ۱۰ تیک (پرشدن خوش‌بینانه؛ تأیید تیک‌به‌تیک لازم است).")
    L.append(f"- هزینه `{summary['cost_per_trade']:.2f}$` در لات پایه.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--weekly-dirs", nargs="*", default=[])
    ap.add_argument("--out-json", default="/tmp/shape_freq_motors.json")
    ap.add_argument("--out-md", default="docs/shape-freq-motors.md")
    ap.add_argument("--cost", type=float, default=COST)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
