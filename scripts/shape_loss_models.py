"""Loss models v2: cluster the losers, give each loss-model its own chart/method.

Round 1 (shape_loss_autopsy.py) mined ONE single-chart entry blocker per
motor. The user's next point: losing trades, like trends, come in several
MODELS -- different methods and charts are needed per loss model. So:

  1. POOL the fit-month (Sep+Oct) losing trades of the selective motors and
     CLUSTER them (k-means, k=4) in entry-context space -> loss models.
  2. Per (motor x loss-model), mine a dedicated single-chart blocker with
     the round-1 acceptance rule (capture>=30% of that cluster's losers,
     sacrifice<=20% of the motor's winners, $ ratio>=2).
  3. Rival methods compete per motor, chosen on FIT by PF:
       none / block (cluster blockers) / demote (lot x0.25 on matched
       trades) / early-exit (in-trade adverse-excursion monitor) /
       pair-blocker (two-chart AND rule, for motors with no other blocker).
  4. The chosen method is applied untouched to TEST months (Nov+Dec).

Run (after shape_conv_motors.py stages + shape_loss_autopsy.py data):
  .venv/bin/python scripts/shape_loss_models.py \
    --rows-pkl /tmp/conv_rows.pkl --motors-json /tmp/conv_motors.json \
    --conv-json /tmp/shape_conv_motors.json \
    --out-json /tmp/shape_loss_models.json --out-md docs/shape-loss-models.md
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

FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")
CONTEXT_FEATS = ("slope100", "slope1000", "ma100_1000", "curv100", "curv1000",
                 "z100", "z1000", "dev900_avg100", "tickvol_ratio", "range_ratio",
                 "eff100", "eff1000", "cf3_edge_up1000", "cf3_edge_dn1000",
                 "cf3_noise_ratio", "cv_mf_up1000", "cv_mf_dn1000",
                 "cv_mf_sine1000_abs", "sp_conc", "sp_ac100")


# ------------------------------------------------------------------- utilities
def _median(vals):
    s = sorted(vals)
    return s[len(s) // 2] if s else 0.0


def context_vector(feats: dict, medians: dict, means: dict, sds: dict):
    vec = []
    for f in CONTEXT_FEATS:
        v = feats.get(f)
        if v is None:
            v = medians.get(f, 0.0)
        vec.append((v - means[f]) / sds[f])
    return vec


def assign_cluster(vec, centroids):
    best, bd = 0, None
    for i, c in enumerate(centroids):
        d = sum((a - b) ** 2 for a, b in zip(vec, c))
        if bd is None or d < bd:
            best, bd = i, d
    return best


def centroids_of(vecs, assign, k):
    dims = len(vecs[0]) if vecs else 0
    cents = []
    for ci in range(k):
        mem = [vecs[i] for i in range(len(vecs)) if assign[i] == ci]
        if not mem:
            cents.append([0.0] * dims)
        else:
            cents.append([sum(v[d] for v in mem) / len(mem) for d in range(dims)])
    return cents


# ------------------------------------------------------------------- blockers
def _blocked1(feats, blk):
    v = feats.get(blk["feature"])
    if v is None:
        return False
    return v >= blk["threshold"] if blk["direction"] == ">=" else v <= blk["threshold"]


def mine_blocker_vs(pos_samples, neg_samples, min_capture=0.30,
                    max_sacrifice=0.20, min_ratio=2.0):
    """Single-chart rule capturing `pos` (losers) while sparing `neg` (winners)."""
    if len(pos_samples) < 5 or len(neg_samples) < 8:
        return None
    samples = pos_samples + neg_samples
    feat_names = [f for f in samples[0]["feats"]
                  if sum(1 for s in samples if s["feats"].get(f) is not None) >= 0.8 * len(samples)]
    best = None
    for f in feat_names:
        vals = sorted(s["feats"][f] for s in samples if s["feats"].get(f) is not None)
        if len(vals) < 40:
            continue
        for qi in range(1, 10):
            thr = vals[min(len(vals) - 1, int(len(vals) * qi / 10))]
            for d in (">=", "<="):
                blk = {"feature": f, "direction": d, "threshold": thr}
                bp = [s for s in pos_samples if _blocked1(s["feats"], blk)]
                bn = [s for s in neg_samples if _blocked1(s["feats"], blk)]
                capture = len(bp) / len(pos_samples)
                sacrifice = len(bn) / len(neg_samples)
                if capture < min_capture or sacrifice > max_sacrifice:
                    continue
                gain = -sum(s["pnl"] for s in bp)
                lost = sum(s["pnl"] for s in bn)
                ratio = gain / lost if lost > 0 else 999.0
                if ratio < min_ratio:
                    continue
                key = (ratio, gain)
                if best is None or key > best[0]:
                    best = (key, {**blk, "capture": round(capture, 3),
                                  "sacrifice": round(sacrifice, 3),
                                  "gain_dollars": round(gain, 2),
                                  "lost_dollars": round(lost, 2),
                                  "ratio": round(ratio, 2)})
    return best[1] if best else None


def mine_pair_blocker(losers, winners):
    """Greedy two-chart AND blocker with relaxed singles, strict pair."""
    samples = losers + winners
    feat_names = [f for f in samples[0]["feats"]
                  if sum(1 for s in samples if s["feats"].get(f) is not None) >= 0.8 * len(samples)]
    cands = []
    for f in feat_names:
        vals = sorted(s["feats"][f] for s in samples if s["feats"].get(f) is not None)
        if len(vals) < 40:
            continue
        for qi in range(2, 9):
            thr = vals[min(len(vals) - 1, int(len(vals) * qi / 10))]
            for d in (">=", "<="):
                blk = {"feature": f, "direction": d, "threshold": thr}
                cap = sum(1 for s in losers if _blocked1(s["feats"], blk)) / max(1, len(losers))
                sac = sum(1 for s in winners if _blocked1(s["feats"], blk)) / max(1, len(winners))
                if cap >= 0.15 and sac <= 0.35:
                    cands.append((cap - sac, blk))
    cands.sort(key=lambda x: -x[0])
    top = [b for _, b in cands[:8]]
    best = None
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            pair = [top[i], top[j]]
            bl = [s for s in losers if all(_blocked1(s["feats"], b) for b in pair)]
            bw = [s for s in winners if all(_blocked1(s["feats"], b) for b in pair)]
            if len(bl) < 5:
                continue
            capture = len(bl) / len(losers)
            sacrifice = len(bw) / len(winners)
            if capture < 0.25 or sacrifice > 0.20:
                continue
            gain = -sum(s["pnl"] for s in bl)
            lost = sum(s["pnl"] for s in bw)
            ratio = gain / lost if lost > 0 else 999.0
            if ratio < 2.0:
                continue
            key = (ratio, gain)
            if best is None or key > best[0]:
                best = (key, {"pair": pair, "capture": round(capture, 3),
                              "sacrifice": round(sacrifice, 3), "ratio": round(ratio, 2),
                              "gain_dollars": round(gain, 2), "lost_dollars": round(lost, 2)})
    return best[1] if best else None


def pair_blocked(feats, pair_blk) -> bool:
    return all(_blocked1(feats, b) for b in pair_blk["pair"])


# ------------------------------------------------------------------- methods
def apply_cluster_method(trades, method, blockers_by_cluster):
    """method: 'block' removes matched trades; 'demote' scales pnl x0.25."""
    out = []
    for t in trades:
        blk = blockers_by_cluster.get(t.get("loss_cluster"))
        hit = blk is not None and _blocked1(t["feats"], blk)
        if hit and method == "block":
            continue
        if hit and method == "demote":
            t = {**t, "pnl": round(t["pnl"] * 0.25, 2)}
        out.append(t)
    return out


def apply_early_exit(trades, mid_s, direction, delta_samp, thr_mult):
    """Post-hoc causal early exit: if the trade is deep adverse at entry+delta,
    exit there instead of the planned exit (only if still open)."""
    out = []
    for t in trades:
        k = t["entry_j"] + delta_samp
        if k < t["exit_j"] and k < len(mid_s):
            rng = t.get("rng") or 0.0
            if rng > 0 and direction * (mid_s[k] - t["entry"]) < -thr_mult * rng:
                out.append({**t, "exit_j": k, "exit": mid_s[k],
                            "pnl": round(direction * (mid_s[k] - t["entry"]) - 0.30, 2),
                            "reason": "EARLY"})
                continue
        out.append(t)
    return out


def tune_early_exit(trades_fit_by_month, mids, direction):
    best = None
    for delta in (5, 10, 20):
        for thr in (0.3, 0.5, 0.8, 1.2):
            trs = []
            for lab, trades in trades_fit_by_month.items():
                trs += apply_early_exit(trades, mids[lab], direction, delta, thr)
            st = smt.stats_of(trs)
            key = (st["pf"], st["net"])
            if best is None or key > best[0]:
                best = (key, (delta, thr), st)
    return best[1], best[2]


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    rows_by_scale, labels_in = payload["rows_by_scale"], payload["labels"]
    mids = payload["mids"]
    saved = json.loads(Path(args.motors_json).read_text(encoding="utf-8"))
    conv = json.loads(Path(args.conv_json).read_text(encoding="utf-8"))
    motor_preds = {m["name"]: m for m in saved["motors"]}
    selective = [m for m in conv["per_motor"] if m["fit_pooled"]["pf"] >= args.select_pf]

    # ---- replay trades per motor/month, attach rng + entry feats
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
            by_j = {r["j"]: r for r in fired}
            for t in trs:
                t["rng"] = by_j[t["entry_j"]]["rng"]
                t["motor"] = name
            per_month[lab] = trs
        trades_by_motor[name] = {"rec": rec, "direction": direction, "trades": per_month}
        print(f"[trades] {name}: " + " ".join(f"{l}={len(per_month[l])}" for l in labels_in), flush=True)

    # ---- global loss-model clustering on fit losers
    fit_trades = [t for v in trades_by_motor.values() for m in FIT_MONTHS for t in v["trades"][m]]
    losers = [t for t in fit_trades if t["pnl"] < 0]
    medians = {f: _median([t["feats"][f] for t in fit_trades if t["feats"].get(f) is not None])
               for f in CONTEXT_FEATS}
    means, sds = {}, {}
    for f in CONTEXT_FEATS:
        col = [(t["feats"].get(f) if t["feats"].get(f) is not None else medians[f]) for t in fit_trades]
        mu = sum(col) / len(col)
        var = sum((x - mu) ** 2 for x in col) / len(col)
        means[f], sds[f] = mu, (var ** 0.5 or 1.0)
    K = 4 if len(losers) >= 200 else 3
    lvecs = [context_vector(t["feats"], medians, means, sds) for t in losers]
    assign = sms.kmeans(lvecs, K)
    centroids = centroids_of(lvecs, assign, K)
    for t, ci in zip(losers, assign):
        t["loss_cluster"] = ci
    cluster_info = []
    for ci in range(K):
        mem = [losers[i] for i in range(len(losers)) if assign[i] == ci]
        if not mem:
            cluster_info.append({"cluster": ci, "n_losers_fit": 0})
            continue
        top_feats = []
        for f in CONTEXT_FEATS:
            mv = sum((t["feats"].get(f) if t["feats"].get(f) is not None else medians[f])
                     for t in mem) / len(mem)
            top_feats.append((abs((mv - means[f]) / sds[f]), f))
        top_feats.sort(reverse=True)
        cluster_info.append({
            "cluster": ci, "n_losers_fit": len(mem),
            "top_motors": [n for n, _ in Counter(t["motor"] for t in mem).most_common(2)],
            "mean_pnl": round(sum(t["pnl"] for t in mem) / len(mem), 2),
            "distinctive_feats": [f for _, f in top_feats[:3]],
        })
    print(f"[clusters] {cluster_info}", flush=True)

    # ---- attach cluster ids to ALL trades (fit+test) by nearest centroid
    for v in trades_by_motor.values():
        for lab in labels_in:
            for t in v["trades"][lab]:
                if "loss_cluster" not in t:
                    t["loss_cluster"] = assign_cluster(
                        context_vector(t["feats"], medians, means, sds), centroids)

    # ---- per-motor method mining + selection on fit, applied to test
    per_motor = []
    books_before = {lab: [] for lab in labels_in}
    books_after = {lab: [] for lab in labels_in}
    for name, v in trades_by_motor.items():
        direction = v["direction"]
        trades = v["trades"]
        fit_losers = [t for m in FIT_MONTHS for t in trades[m] if t["pnl"] < 0]
        fit_winners = [t for m in FIT_MONTHS for t in trades[m] if t["pnl"] > 0]
        # cluster blockers
        blockers = {}
        for ci in range(K):
            pos = [t for t in fit_losers if t.get("loss_cluster") == ci]
            blk = mine_blocker_vs(pos, fit_winners)
            if blk:
                blockers[ci] = blk
        # pair blocker (fallback richness) + round-1 single blocker as rival
        pair_blk = mine_pair_blocker(fit_losers, fit_winners) if fit_losers and fit_winners else None
        single_blk = mine_blocker_vs(fit_losers, fit_winners, min_capture=0.25)
        # early exit tuning
        (delta, thr), _ = tune_early_exit(
            {m: trades[m] for m in FIT_MONTHS}, mids, direction)

        def fit_stats(method):
            trs = []
            for m in FIT_MONTHS:
                cur = trades[m]
                if method == "block":
                    cur = apply_cluster_method(cur, "block", blockers)
                elif method == "demote":
                    cur = apply_cluster_method(cur, "demote", blockers)
                elif method == "early":
                    cur = apply_early_exit(cur, mids[m], direction, delta, thr)
                elif method == "pair" and pair_blk:
                    cur = [t for t in cur if not pair_blocked(t["feats"], pair_blk)]
                elif method == "single" and single_blk:
                    cur = [t for t in cur if not _blocked1(t["feats"], single_blk)]
                trs += cur
            return smt.stats_of(trs)

        methods = ["none", "block", "demote", "early", "pair", "single"]
        fit_scores = {mth: fit_stats(mth) for mth in methods}
        # anti-overfit guards: degenerate ratio>=999 rules are rejected, and a
        # method must beat "none" on fit PF by a margin to be adopted.
        def _usable(mth):
            if mth in ("block", "demote") and not blockers:
                return False
            if mth == "pair" and (not pair_blk or pair_blk.get("ratio", 0) >= 999):
                return False
            if mth == "single" and (not single_blk or single_blk.get("ratio", 0) >= 999):
                return False
            return True
        base_pf = fit_scores["none"]["pf"]
        allowed = [mth for mth in methods if _usable(mth)
                   and (mth == "none" or fit_scores[mth]["pf"] >= base_pf + 0.25)]
        chosen = max(allowed, key=lambda mth: (fit_scores[mth]["pf"], fit_scores[mth]["net"]))

        def apply_method(cur, lab):
            if chosen == "block":
                return apply_cluster_method(cur, "block", blockers)
            if chosen == "demote":
                return apply_cluster_method(cur, "demote", blockers)
            if chosen == "early":
                return apply_early_exit(cur, mids[lab], direction, delta, thr)
            if chosen == "pair" and pair_blk:
                return [t for t in cur if not pair_blocked(t["feats"], pair_blk)]
            if chosen == "single" and single_blk:
                return [t for t in cur if not _blocked1(t["feats"], single_blk)]
            return list(cur)

        entry = {"name": name, "chosen_method": chosen,
                 "cluster_blockers": {str(k): v2 for k, v2 in blockers.items()},
                 "pair_blocker": pair_blk, "single_blocker": single_blk,
                 "early_params": {"delta_samp": delta, "thr_mult": thr},
                 "fit_scores": fit_scores, "before": {}, "after": {}}
        for lab in labels_in:
            after = apply_method(trades[lab], lab)
            entry["before"][lab] = smt.stats_of(trades[lab])
            entry["after"][lab] = smt.stats_of(after)
            books_before[lab].extend(trades[lab])
            books_after[lab].extend(after)
        per_motor.append(entry)
        print(f"[method] {name}: chosen={chosen} blockers={len(blockers)} "
              f"pair={'y' if pair_blk else 'n'}", flush=True)

    books = {lab: {"before": smt.stats_of(books_before[lab]),
                   "after": smt.stats_of(books_after[lab])} for lab in labels_in}
    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS),
               "test_months": list(TEST_MONTHS), "select_pf": args.select_pf,
               "loss_clusters": cluster_info, "per_motor": per_motor, "books": books}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# مدل‌های ضرر نسخه ۲: خوشه‌بندی ضررها + روش مخصوص هر مدل")
    L.append("")
    L.append("دور دوم کالبدشکافی طبق نکتهٔ کاربر: **مدل‌های ضرر هم چند مدل‌اند**، پس ضررهای فیت (سپتامبر+اکتبر) خوشه‌بندی شدند "
             "(۴ مدل) و برای هر (موتور × مدل ضرر) چارت مسدودکنندهٔ خودش معدن شد. هر موتور بین روش‌های رقیب — "
             "مسدودسازی، کوچک‌کردن سایز (×۰٫۲۵)، خروج زودهنگام با مانیتور داخل معامله، مسدودکنندهٔ دو-چارتی — روی فیت انتخاب شد و روی تست (نوامبر+دسامبر) داوری شد.")
    L.append("")
    L.append("## مدل‌های ضرر (خوشه‌های معاملات بازندهٔ فیت)")
    L.append("")
    L.append("| مدل ضرر | n بازنده فیت | میانگین ضرر$ | موتورهای غالب | فیچرهای متمایز |")
    L.append("|---|---|---|---|---|")
    for c in summary["loss_clusters"]:
        L.append(f"| {c['cluster']+1} | {c.get('n_losers_fit',0)} | {c.get('mean_pnl','—')} | "
                 f"{c.get('top_motors','—')} | {c.get('distinctive_feats','—')} |")
    L.append("")
    L.append("## روش انتخاب‌شدهٔ هر موتور و اثر روی تست")
    L.append("")
    L.append("| موتور | روش | نوامبر قبل→بعد (برد٪/PF) | دسامبر قبل→بعد (برد٪/PF) |")
    L.append("|---|---|---|---|")
    method_fa = {"none": "هیچ‌کدام", "block": "مسدودسازی", "demote": "کوچک‌کردن سایز",
                 "early": "خروج زودهنگام", "pair": "مسدودکنندهٔ دو-چارتی",
                 "single": "مسدودکنندهٔ تک‌چارتی (دور ۱)"}
    for m in summary["per_motor"]:
        def _bs(lab):
            x, y = m["before"][lab], m["after"][lab]
            return f"{x['win_pct']:.0f}%/{x['pf']:.2f} → {y['win_pct']:.0f}%/{y['pf']:.2f}"
        nb = len(m.get("cluster_blockers", {}))
        extra = f" ({nb} مدل ضرر)" if nb else ""
        L.append(f"| {m['name']} | {method_fa.get(m['chosen_method'], m['chosen_method'])}{extra} | {_bs('nov')} | {_bs('dec')} |")
    L.append("")
    L.append("## دفتر قبل/بعد (n / برد٪ / PF / خالص$) — لات ۰٫۰۱، مجموع مستقل")
    L.append("")
    L.append("| ماه | نقش | قبل | بعد |")
    L.append("|---|---|---|---|")
    for lab in summary["months"]:
        role = "فیت" if lab in summary["fit_months"] else "تست"
        a, c = summary["books"][lab]["before"], summary["books"][lab]["after"]
        L.append(f"| {lab} | {role} | {a['n']} / {a['win_pct']:.1f}% / {a['pf']:.3f} / {a['net']:+.2f} | "
                 f"{c['n']} / {c['win_pct']:.1f}% / {c['pf']:.3f} / {c['net']:+.2f} |")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- انتخاب روش و معدن مسدودکننده‌ها فقط روی فیت؛ تست دست‌نخورده. خروج زودهنگام روی نمونهٔ ۱۰ تیک تقریبی است.")
    L.append("- کوچک‌کردن سایز یعنی pnl×۰٫۲۵ برای معاملات منطبق با مدل ضرر (هزینه هم خطی فرض شده).")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows-pkl", default="/tmp/conv_rows.pkl")
    ap.add_argument("--motors-json", default="/tmp/conv_motors.json")
    ap.add_argument("--conv-json", default="/tmp/shape_conv_motors.json")
    ap.add_argument("--out-json", default="/tmp/shape_loss_models.json")
    ap.add_argument("--out-md", default="docs/shape-loss-models.md")
    ap.add_argument("--cost", type=float, default=0.30)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
