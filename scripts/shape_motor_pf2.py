"""PF system v3 charts: wider chart horizon, more motors, selective high-PF book.

New chart families added to shape_atlas.month_features (the user's
asymmetric-CFAR idea, broadened -- not copied):
  * cf3_edge_up100/dn100, cf3_edge_up1000/dn1000 -- CFAR-style edge detectors:
    deviation from the training mean in units of LOCAL noise (mean absolute
    deviation), computed SEPARATELY for up-edges and down-edges, so mining
    can pick different levels for rises and falls.
  * cf3_cusum1000 -- CUSUM change statistic (cumulative deviation from the
    1000-tick mean, noise-normalised).
  * cf3_med_dev -- robust deviation from a rolling median (outlier-proof).
  * cf3_kf_vel_f/s, cf3_kf_resid_z -- alpha-beta (steady-state Kalman)
    trend velocity, fast/slow, and standardised innovation.
  * cf3_noise_ratio -- short/long local noise (compression <-> expansion).
  * cf3_snr100 -- slope per unit local noise.
  * cf3_edge_age_up/dn -- samples since the last strong asymmetric edge.
  * cf3_streak -- signed run length of the 100-tick slope.

Pipeline: concept (chart families) -> clusters -> mine lab relations over the
EXPANDED feature set -> motors -> PF tuning (grid incl. Chandelier trail) ->
selective book (only motors with fit-month PF >= --select-pf) with
direction-aware priority arbitration and PF-tier lots. Judged by PF.

Run:
  .venv/bin/python scripts/shape_motor_pf2.py \
    --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
    --weekly-dirs /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly \
    --out-json /tmp/shape_motor_pf2.json --out-md docs/shape-motor-pf2.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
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
V3_PREFIX = "cf3_"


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
    print(f"[concat] bounds={bounds} sizes={ {k: len(v['mid_s']) for k, v in months.items()} }", flush=True)

    rows_by_scale, _, _ = sa.build_lab_rows(months)
    print("[labs] rows built; mining relations on expanded features...", flush=True)
    relations = sa.mine_lab_relations(rows_by_scale, labels_in)
    print(f"[labs] relations={len(relations)}", flush=True)
    motors, tier = sa.build_motors(relations, rows_by_scale, labels_in)
    print(f"[labs] motors={len(motors)} tier={tier}", flush=True)
    rel_map = {(r["scale"], r["group"], r["outcome"], r["rule"]): r["preds"] for r in relations}

    labels_by_month, day_info = {}, {}
    for lab, M in months.items():
        labels_by_month[lab], day_info[lab] = sms.day_labels(M)
    n_days = {lab: len(day_info[lab]) for lab in months}

    per_motor = []
    trades_by_month_motor = {lab: {} for lab in months}
    stop_dist = {}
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
               "uses_v3": any(p[0].startswith(V3_PREFIX) for p in mm["preds"]),
               "stats": {}, "fires": {}}
        slim = params["sl_mult"] or params["trail_mult"] or 1.0
        stop_dist[name] = sum(f["rng"] for f in fires[fit]) / len(fires[fit]) * slim
        for lab in months:
            trs = smp.simulate_pf(fires[lab], months[lab]["mid_s"], direction, scale,
                                  params["hold_mult"], params["sl_mult"],
                                  params["trail_mult"], args.cost)
            rec["stats"][lab] = smt.stats_of(trs)
            rec["fires"][lab] = len(fires[lab])
            trades_by_month_motor[lab][name] = trs
        rec["trades_per_day_val"] = round(rec["stats"][val]["n"] / max(1, n_days[val]), 2)
        rec["lot_mult"] = smp.lot_mult_pf(rec["stats"][fit]["pf"])
        per_motor.append(rec)
        print(f"[motor] {name}: PF {rec['stats'][fit]['pf']:.2f}->{rec['stats'][val]['pf']:.2f} "
              f"v3={rec['uses_v3']} {params}", flush=True)

    tiers_sorted = sorted({m["lot_mult"] for m in per_motor}, reverse=True) or [1.0]
    rank_all = {m["name"]: tiers_sorted.index(m["lot_mult"]) for m in per_motor}
    pf_mult = {m["name"]: m["lot_mult"] for m in per_motor}
    dir_of = {m["name"]: m["direction"] for m in per_motor}
    risk_m = smp.risk_mults(stop_dist)
    sel_names = {m["name"] for m in per_motor if m["stats"][fit]["pf"] >= args.select_pf}

    def book(lab, names, arbitrate_dir=True):
        by = {n: trades_by_month_motor[lab][n] for n in names if n in trades_by_month_motor[lab]}
        tagged = [{**t, "motor": nm} for nm, trs in by.items() for t in trs]
        if arbitrate_dir:
            kept = smp.arbitrate(by, rank_all, dir_of=dir_of, opposite_only=True)
            return smp.scaled_stats(kept, lambda t: pf_mult.get(t["motor"], 1.0)), len(kept)
        return smp.scaled_stats(tagged, lambda t: pf_mult.get(t["motor"], 1.0)), len(tagged)

    books = {}
    for lab in months:
        a_all, na_all = book(lab, [m["name"] for m in per_motor], True)
        a_sel, na_sel = book(lab, sorted(sel_names), True)
        i_sel, ni_sel = book(lab, sorted(sel_names), False)
        books[lab] = {"ALL_ARB_DIR": a_all, "SEL_ARB_DIR": a_sel, "SEL_IND_PF": i_sel,
                      "n_all": na_all, "n_sel": na_sel}

    exit_reasons = Counter()
    for lab in months:
        for trs in trades_by_month_motor[lab].values():
            exit_reasons.update(t["reason"] for t in trs)
    clusters = sms.cluster_windows(rows_by_scale.get(1000, []), k=12)

    summary = {"months": labels_in, "cost_per_trade": args.cost,
               "select_pf": args.select_pf, "motor_tier": tier,
               "n_motors": len(per_motor), "n_selective": len(sel_names),
               "per_motor": per_motor, "books": books,
               "exit_reasons": dict(exit_reasons), "clusters_1000t": clusters,
               "day_type_counts": {lab: dict(Counter(v["label"] for v in day_info[lab].values()))
                                   for lab in months}}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    fit, val = summary["months"][0], summary["months"][-1]
    L = []
    L.append("# سیستم PF نسخه ۳: چارت‌های لبهٔ نامتقارن CFAR و موتورهای بیشتر")
    L.append("")
    L.append("## ایده (افق وسیع‌تر، از CFAR نامتقارن کاربر شروع شده ولی کپی نیست)")
    L.append("")
    L.append("چارت‌های جدید (همه علّی روی سری نمونه‌برداری‌شده):")
    L.append("- **لبهٔ بالا/پایین CFARstyle جدا:** انحراف از میانگین ۱۰۰/۱۰۰۰ تیک برحسب نویز محلی (میانگین قدرمطلق انحراف) — "
             "`cf3_edge_up100/dn100/up1000/dn1000`؛ معدن‌کاوی برای بالا و پایین آستانه‌های جدا پیدا می‌کند، مثل سری‌های جدا در CFAR اصلاح‌شدهٔ کاربر.")
    L.append("- **CUSUM** (`cf3_cusum1000`): تجمع انحراف‌ها نسبت به میانگین ۱۰۰۰ تیک، نرمال‌شده با نویز — آشکارساز کلاسیک تغییر رژیم.")
    L.append("- **انحراف میانه‌ای مقاوم** (`cf3_med_dev`) و **سرعت کالمن آلفا-بتا** سریع/کند + نوآوری استانداردشده (`cf3_kf_*`).")
    L.append("- **نسبت نویز کوتاه/بلند** (`cf3_noise_ratio`)، **شیب بر نویز** (`cf3_snr100`)، **سنّ لبه** (`cf3_edge_age_*`)، **طول رگهٔ شیب** (`cf3_streak`).")
    L.append("")
    L.append(f"موتورها: {summary['n_motors']} (قبلاً ۲۶)؛ گزینش PF≥{summary['select_pf']:g} در فیت: {summary['n_selective']} موتور. "
             f"لایهٔ پذیرش اطلس: `{summary['motor_tier']}`.")
    L.append("")
    L.append("## موتورها بر اساس PF اعتبارسنجی (نوامبر)")
    L.append("")
    L.append("| موتور | v3؟ | PF فیت | PF اعتبارسنجی | معامله/روز | خالص اعتبارسنجی$ | لات× |")
    L.append("|---|---|---|---|---|---|---|")
    for m in sorted(summary["per_motor"], key=lambda x: -x["stats"][val]["pf"]):
        a, b = m["stats"][fit], m["stats"][val]
        L.append(f"| {m['name']} | {'✓' if m['uses_v3'] else '—'} | {a['pf']:.2f} | {b['pf']:.2f} | "
                 f"{m['trades_per_day_val']} | {b['net']:+.2f} | x{m['lot_mult']:g} |")
    L.append("")
    L.append("## دفترها (n / PF / خالص$؛ آربیتراژ جهت‌محور + لات پلکانی)")
    L.append("")
    L.append("| دفتر | اکتبر | نوامبر |")
    L.append("|---|---|---|")
    for b, lab in (("ALL_ARB_DIR", "همهٔ موتورها"), ("SEL_ARB_DIR", "گزینشی PF بالا"), ("SEL_IND_PF", "گزینشی مستقل (بدون آربیتراژ)")):
        a, c = summary["books"][fit][b], summary["books"][val][b]
        L.append(f"| {lab} | {a['n']} / {a['pf']:.3f} / {a['net']:+.2f} | {c['n']} / {c['pf']:.3f} / {c['net']:+.2f} |")
    L.append("")
    L.append(f"دلیل خروج‌ها: `{summary['exit_reasons']}`")
    L.append("")
    L.append("## نوع روزها")
    L.append("")
    for lab in (fit, val):
        L.append(f"- {lab}: `{summary['day_type_counts'][lab]}`")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- تیون روی اکتبر با هدف PF؛ گزینش کتاب هم فقط با PF اکتبر (لایو‌پسند). اعتبارسنجی نوامبر دست‌نخورده.")
    L.append("- پرشدن خروج تریلینگ روی نمونهٔ ۱۰ تیک دقیقاً روی سطح تریل فرض شده (خوش‌بینانه؛ تأیید تیک‌به‌تیک لازم است).")
    L.append(f"- هزینه `{summary['cost_per_trade']:.2f}$` در لات پایه، خطی در لات×.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--weekly-dirs", nargs="*", default=[])
    ap.add_argument("--out-json", default="/tmp/shape_motor_pf2.json")
    ap.add_argument("--out-md", default="docs/shape-motor-pf2.md")
    ap.add_argument("--cost", type=float, default=COST)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
