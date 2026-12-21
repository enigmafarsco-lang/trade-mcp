"""PF-first motor system: concept -> clusters -> ranges -> PF tuning -> stats.

What changed vs the previous steps (the user's corrections, applied):

1. MOTORS ARE JUDGED BY PROFIT FACTOR, not by net $. A motor that trades
   3x/day, makes at most $10 at lot 0.01 and never loses is a GOOD motor.
   Market profit is a by-product; PF is the quality measure.
2. MOTORS TRADE SIMULTANEOUSLY. Summing them into a single-position book
   was wrong. Each motor keeps its own book; they are combined with a
   PRIORITY ARBITER: motors are ranked by PF, and a lower-PF motor may not
   open a trade that overlaps an active higher-PF motor's trade (a trend
   motor inside its trend blocks the sine motor -- exactly the user's rule).
3. LOT SIZE FOLLOWS PF. High-PF motors get larger lots (tiers), because
   their edge per trade is proven. A rival equal-risk sizing (size inversely
   proportional to stop distance, fixed-fractional style) is computed too.
4. TUNING OBJECTIVE = PF (on the fit month), not net $.
5. An extra exit family from the literature is TESTED, not assumed:
   a Chandelier-style trailing exit (ratchet-locked extreme minus
   k x window-range, our ATR proxy) competes inside the tuning grid
   against fixed stop/time exits.

Pipeline (concept -> clusters -> ranges -> tuning -> stats):
  * clusters of 1000-tick exemplar windows (k-means, profiled) -- concept
  * predicate ranges/sensitivity are in docs/shape-motors-trading.md
  * PF tuning on the fit month, validation month untouched by tuning
  * per-motor independent stats (no summing), then arbitrated portfolio

Run:
  .venv/bin/python scripts/shape_motor_pf.py \
    --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
    --weekly-dirs /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly \
    --atlas-json /tmp/shape_atlas.json \
    --trading-json /tmp/shape_motor_trading.json \
    --out-json /tmp/shape_motor_pf.json \
    --out-md docs/shape-motor-pf.md
"""
from __future__ import annotations

import argparse
import json
import pickle
from collections import Counter, defaultdict
from pathlib import Path

# reuse the sibling modules (they self-load shape_atlas on import)
import importlib.util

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
STEP = sa.STEP
COST = 0.30

HOLD_GRID = (1.0, 2.0, 4.0, 6.0, 8.0)
SL_GRID = (None, 0.5, 1.0, 1.5)
TRAIL_GRID = (None, 1.0, 1.5, 2.0, 3.0)   # Chandelier-style, k x input-window range


# ------------------------------------------------------------------- simulator
def simulate_pf(fires, mid_s, direction, scale, hold_mult, sl_mult, trail_mult,
                cost=COST):
    """Per-motor simulation: time cap + optional fixed SL + optional ratchet trail."""
    hold_samp = max(1, int(round(hold_mult * scale / STEP)))
    n = len(mid_s)
    trades, busy_until = [], -1
    for f in fires:
        j = f["j"]
        if j < busy_until or j >= n - 1:
            continue
        entry = mid_s[j]
        rng = f["rng"] or 0.0
        sl = entry - direction * sl_mult * rng if (sl_mult and rng > 0) else None
        exit_j = min(n - 1, j + hold_samp)
        px, reason = mid_s[exit_j], "TIME"
        extreme = entry
        trail_level = None
        for k in range(j + 1, exit_j + 1):
            m = mid_s[k]
            if direction > 0:
                extreme = max(extreme, m)
            else:
                extreme = min(extreme, m)
            if trail_mult and rng > 0:
                cand = extreme - direction * trail_mult * rng
                if trail_level is None:
                    trail_level = cand
                elif direction > 0:
                    trail_level = max(trail_level, cand)   # ratchet: only tightens
                else:
                    trail_level = min(trail_level, cand)
            if sl is not None and ((direction > 0 and m <= sl) or (direction < 0 and m >= sl)):
                exit_j, px, reason = k, sl, "SL"
                break
            if trail_level is not None and ((direction > 0 and m <= trail_level)
                                            or (direction < 0 and m >= trail_level)):
                exit_j, px, reason = k, trail_level, "TRAIL"
                break
        trades.append({"entry_j": j, "exit_j": exit_j, "entry": entry, "exit": px,
                       "pnl": round(direction * (px - entry) - cost, 2), "reason": reason})
        busy_until = exit_j
    return trades


def pf_tune(fires_fit, mid_s, direction, scale, cost=COST):
    """Maximise PF on the fit month (min trades 15 -> 8 -> 5 -> 1), tie-break net."""
    best = None
    for min_n in (15, 8, 5, 1):
        for h in HOLD_GRID:
            for sl in SL_GRID:
                for tr in TRAIL_GRID:
                    trs = simulate_pf(fires_fit, mid_s, direction, scale, h, sl, tr, cost)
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
        return p, smt.stats_of(simulate_pf(fires_fit, mid_s, direction, scale,
                                           p["hold_mult"], None, None, cost))
    return best[1], best[2]


# ------------------------------------------------------------------ lot sizing
def lot_mult_pf(pf_fit: float) -> float:
    """PF tiers (fit month only -- what live trading would know)."""
    if pf_fit >= 4.0:
        return 4.0
    if pf_fit >= 2.5:
        return 3.0
    if pf_fit >= 1.8:
        return 2.0
    if pf_fit >= 1.3:
        return 1.0
    return 0.5


def risk_mults(stop_dist: dict[str, float]) -> dict[str, float]:
    """Equal-risk sizing: inversely proportional to mean stop distance,
    normalised to median 1, clipped to [0.5, 3]."""
    vals = sorted(v for v in stop_dist.values() if v and v > 0)
    if not vals:
        return {k: 1.0 for k in stop_dist}
    med = vals[len(vals) // 2]
    return {k: (round(min(3.0, max(0.5, med / v)), 3) if v and v > 0 else 1.0)
            for k, v in stop_dist.items()}


# ------------------------------------------------------------------- arbitration
def arbitrate(trades_by_motor: dict[str, list[dict]], rank: dict[str, int],
              dir_of: dict[str, int] | None = None, opposite_only: bool = False) -> list[dict]:
    """Priority passes: high-PF motors first. A trade is blocked only if it
    overlaps an already-accepted trade of a STRICTLY higher-priority motor.
    Same-tier motors may overlap freely (simultaneous trading allowed).
    With opposite_only, blocking applies only against higher-priority trades
    in the OPPOSITE direction (the trend-motor vs sine-motor case)."""
    accepted: list[dict] = []
    levels = sorted(set(rank.values()))            # rank 0 = highest priority
    for lvl in levels:
        cands = []
        for name, trs in trades_by_motor.items():
            if rank[name] == lvl:
                cands.extend({**t, "motor": name} for t in trs)
        cands.sort(key=lambda t: t["entry_j"])
        higher = list(accepted)   # only STRICTLY higher levels block; same tier never does
        for t in cands:
            def _blocks(a):
                if not (t["entry_j"] < a["exit_j"] and t["exit_j"] > a["entry_j"]):
                    return False
                if opposite_only and dir_of is not None:
                    return dir_of.get(t["motor"], 0) != dir_of.get(a["motor"], 0)
                return True
            if not any(_blocks(a) for a in higher):
                accepted.append(t)
    return accepted


def scaled_stats(trades: list[dict], mult_of) -> dict:
    return smt.stats_of([{**t, "pnl": round(t["pnl"] * mult_of(t), 2)} for t in trades])


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    atlas = json.loads(Path(args.atlas_json).read_text(encoding="utf-8"))
    trading = json.loads(Path(args.trading_json).read_text(encoding="utf-8"))
    acc_names, rejected = sms.accepted_motors(trading)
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
    months_raw, bounds = sms.concat_months(ticks_lists, vol)
    months = {labels_in[i]: months_raw[f"m{i}"] for i in range(len(labels_in))}
    fit, val = labels_in[0], labels_in[-1]
    rows_by_scale, _, _ = sa.build_lab_rows(months)
    print("[labs] rows built on concatenated (warmed) months", flush=True)

    labels_by_month, day_info = {}, {}
    for lab, M in months.items():
        labels_by_month[lab], day_info[lab] = sms.day_labels(M)
    n_days = {lab: len(day_info[lab]) for lab in months}

    per_motor = []
    trades_by_month_motor: dict[str, dict[str, list[dict]]] = {lab: {} for lab in months}
    stop_dist: dict[str, float] = {}
    for name in sorted(acc_names):
        tm = tuned_by_name[name]
        direction = tm["direction"]
        scale = int(tm["scale"])
        motor = {"group": tm["group"], "preds": rel_map.get(
            (tm["scale"], tm["group"], tm["outcome"], tm["rule"]), [])}
        if not motor["preds"]:
            rejected.append((name, "preds not recoverable"))
            continue
        fires = {lab: smt.collect_fires([r for r in rows_by_scale[scale] if r["month"] == lab], motor)
                 for lab in months}
        params, _ = pf_tune(fires[fit], months[fit]["mid_s"], direction, scale, args.cost)
        rec = {"name": name, "scale": scale, "group": tm["group"], "outcome": tm["outcome"],
               "direction": direction, "pf_params": params, "stats": {}, "fires": {}}
        slim = params["sl_mult"] or 1.0
        stop_dist[name] = (sum(f["rng"] for f in fires[fit]) / len(fires[fit]) * slim) if fires[fit] else 0.0
        for lab in months:
            trs = simulate_pf(fires[lab], months[lab]["mid_s"], direction, scale,
                              params["hold_mult"], params["sl_mult"], params["trail_mult"], args.cost)
            rec["stats"][lab] = smt.stats_of(trs)
            rec["fires"][lab] = len(fires[lab])
            trades_by_month_motor[lab][name] = trs
        rec["trades_per_day_val"] = round(rec["stats"][val]["n"] / max(1, n_days[val]), 2)
        rec["lot_mult"] = lot_mult_pf(rec["stats"][fit]["pf"])
        per_motor.append(rec)
        print(f"[motor] {name}: PF fit={rec['stats'][fit]['pf']:.2f} val={rec['stats'][val]['pf']:.2f} "
              f"params={params} lotx={rec['lot_mult']}", flush=True)

    # priority ranks from fit-month PF (descending); tier groups for arbitration
    ranked = sorted(per_motor, key=lambda m: -m["stats"][fit]["pf"])
    rank = {}
    for i, m in enumerate(ranked):
        rank[m["name"]] = int(m["lot_mult"] * -10)  # group by lot tier (same tier = same level)
    # normalise ranks to 0,1,2.. by tier value
    tiers_sorted = sorted({m["lot_mult"] for m in per_motor}, reverse=True)
    rank = {m["name"]: tiers_sorted.index(m["lot_mult"]) for m in per_motor}
    pf_mult = {m["name"]: m["lot_mult"] for m in per_motor}
    risk_m = risk_mults(stop_dist)
    for m in per_motor:
        m["risk_mult"] = risk_m[m["name"]]

    dir_of = {m["name"]: m["direction"] for m in per_motor}
    books = {}
    for lab in months:
        by_motor = trades_by_month_motor[lab]
        arb = arbitrate(by_motor, rank)
        arb_dir = arbitrate(by_motor, rank, dir_of=dir_of, opposite_only=True)
        all_ind = [t for trs in by_motor.values() for t in trs]
        tagged_ind = [{**t, "motor": nm} for nm, trs in by_motor.items() for t in trs]
        books[lab] = {
            "IND_RAW": smt.stats_of(tagged_ind),
            "IND_PF": scaled_stats(tagged_ind, lambda t: pf_mult.get(t["motor"], 1.0)),
            "IND_RISK": scaled_stats(tagged_ind, lambda t: risk_m.get(t["motor"], 1.0)),
            "ARB_PF": scaled_stats(arb, lambda t: pf_mult.get(t["motor"], 1.0)),
            "ARB_DIR": scaled_stats(arb_dir, lambda t: pf_mult.get(t["motor"], 1.0)),
            "arb_trades": len(arb), "arb_dir_trades": len(arb_dir), "ind_trades": len(tagged_ind),
            "ARB_PF_by_daytype": sms.book_by_daytype(arb, labels_by_month[lab]),
        }

    clusters = sms.cluster_windows(rows_by_scale.get(1000, []), k=12)
    exit_reasons = Counter()
    for lab in months:
        for trs in trades_by_month_motor[lab].values():
            exit_reasons.update(t["reason"] for t in trs)

    summary = {"months": labels_in, "cost_per_trade": args.cost,
               "accepted_motors": sorted(acc_names),
               "rejected_motors": [{"name": n, "reason": r} for n, r in rejected],
               "per_motor": per_motor, "books": books,
               "exit_reasons": dict(exit_reasons),
               "clusters_1000t": clusters,
               "day_type_counts": {lab: dict(Counter(v["label"] for v in day_info[lab].values()))
                                   for lab in months},
               "priority_ranking": [m["name"] for m in ranked]}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


# ------------------------------------------------------------------ markdown (FA)
def write_markdown(summary: dict, path: str) -> None:
    fit, val = summary["months"][0], summary["months"][-1]
    L = []
    L.append("# سیستم موتورها نسخه PF: اولویت، لات پلکانی، خروج شاندلر")
    L.append("")
    L.append("## مفهوم (ترکیب ایدهٔ کاربر + ایدهٔ من + ایدهٔ دیگران)")
    L.append("")
    L.append("- **از کاربر:** اول رابطه/شکل، بعد رنج، بعد تیون؛ ملاک کیفیت موتور **PF** است نه سود؛ "
             "موتور کم‌معاملهٔ پر-PF خوب است؛ موتورها هم‌زمان معامله می‌کنند و جمعشان در یک پوزیشن اشتباه است؛ "
             "موتور پر-PF اولویت دارد و موتور کم-PF داخل معاملهٔ او اجازهٔ ورود ندارد؛ لات با PF بزرگ می‌شود.")
    L.append("- **از من:** خروج حد ضرر تنگِ تیون‌شده (در گام قبل جواب داد)، گرم‌کردن با اتصال دو ماه، تفکیک نوع روز، "
             "تأیید/پایان به‌صورت رأی چند چارت.")
    L.append("- **از دیگران (تست شد، نه کپی):** خروج تریلینگ شاندلر — قفل‌کردن سقف سود منهای k×ATR — "
             "که در ادبیات نسبت به حد ضرر ثابت برتری دارد ولی نه همیشه [1](https://volatilitybox.com/research/volatility-adjusted-stop-losses/) "
             "و [2](https://stratowl.com/learning-center/indicators/atr-trailing-stop)؛ "
             "سایزینگ ریسک ثابت (حجم ∝ عکس فاصلهٔ حد ضرر) و تخصیص سرمایه بین سیستم‌ها و سقف هم‌زمانی "
             "[3](https://arrowalgo.com/position-sizing-in-algorithmic-trading/) و "
             "[4](https://enlightenedstocktrading.com/portfolio-of-trading-systems/). "
             "هر دو در شبکهٔ تیون/دفترها به‌عنوان رقیب آمدند و اعتبارسنجی تصمیم گرفت.")
    L.append("")
    L.append("## موتورها بر اساس PF (فیت = اکتبر، اعتبارسنجی = نوامبر)")
    L.append("")
    L.append("| موتور | PF فیت | PF اعتبارسنجی | معامله (فیت/اعتبارسنجی) | معامله/روز | خالص اعتبارسنجی$ (لات ۰٫۰۱) | لات× | پارامتر PF |")
    L.append("|---|---|---|---|---|---|---|---|")
    for m in sorted(summary["per_motor"], key=lambda x: -x["stats"][fit]["pf"]):
        a, b = m["stats"][fit], m["stats"][val]
        p = m["pf_params"]
        ps = f"hold {p['hold_mult']:g}x SL {p['sl_mult'] if p['sl_mult'] else '-'} TRAIL {p['trail_mult'] if p['trail_mult'] else '-'}"
        L.append(f"| {m['name']} | {a['pf']:.2f} | {b['pf']:.2f} | {a['n']}/{b['n']} | {m['trades_per_day_val']} | "
                 f"{b['net']:+.2f} | x{m['lot_mult']:g} | {ps} |")
    L.append("")
    L.append("موتور مردود (PF≤۱ در یکی از دو ماه در تیون قبلی): " +
             ", ".join(r["name"] for r in summary["rejected_motors"]))
    L.append("")
    L.append("## دفترها (هر موتور کتاب خودش را دارد؛ جمع = حاصل‌ضرب سود در لات×)")
    L.append("")
    L.append("| دفتر | اکتبر: n / PF / خالص$ | نوامبر: n / PF / خالص$ |")
    L.append("|---|---|---|")
    labels = {"IND_RAW": "مستقل، لات ۰٫۰۱ یکسان", "IND_PF": "مستقل، لات پلکانی بر اساس PF",
              "IND_RISK": "مستقل، سایز ریسک ثابت", "ARB_PF": "اولویت‌بندی PF + لات پلکانی",
              "ARB_DIR": "اولویت‌بندی جهت‌محور (فقط خلاف‌جهت مسدود)"}
    for b in ("IND_RAW", "IND_PF", "IND_RISK", "ARB_PF", "ARB_DIR"):
        a, c = summary["books"][fit][b], summary["books"][val][b]
        L.append(f"| {labels[b]} | {a['n']} / {a['pf']:.3f} / {a['net']:+.2f} | {c['n']} / {c['pf']:.3f} / {c['net']:+.2f} |")
    L.append("")
    L.append(f"آربیتراژ اولویت: در اکتبر {summary['books'][fit]['ind_trades']} شلیک مستقل → {summary['books'][fit]['arb_trades']} پذیرفته‌شده؛ "
             f"نوامبر {summary['books'][val]['ind_trades']} → {summary['books'][val]['arb_trades']}. "
             "مسدودشده‌ها دقیقاً همان ورودهای موتور کم‌اولویت داخل عمر معاملهٔ موتور پر‌اولویت‌اند.")
    L.append("")
    L.append(f"دلیل خروج همهٔ موتورها: `{summary['exit_reasons']}` — `TRAIL` یعنی خروج شاندلری برندهٔ شبکهٔ PF شد یا نشد را همین شمارش نشان می‌دهد.")
    L.append("")
    L.append("## نوع روزها")
    L.append("")
    for lab in (fit, val):
        L.append(f"- {lab}: `{summary['day_type_counts'][lab]}`")
    L.append("")
    L.append("## خوشه‌های پنجرهٔ ۱۰۰۰ تیک (مفهوم → کلاستر)")
    L.append("")
    L.append("| خوشه | n | شکل غالب | خالص میانگین پنجره$ | CONT٪ | FAIL٪ |")
    L.append("|---|---|---|---|---|---|")
    for c in summary["clusters_1000t"][:8]:
        L.append(f"| {c['cluster']} | {c['n']} | {c['dominant_shape']} | {c['mean_net']:+.2f} | {100*c['cont_rate']:.0f}% | {100*c['fail_rate']:.0f}% |")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append(f"- هزینهٔ هر معامله `{summary['cost_per_trade']:.2f}$` در لات پایه؛ در لات× بزرگ‌تر هزینه هم خطی فرض شده (واقعاً کمتر از خطی است).")
    L.append("- لات پلکانی فقط از PF ماه فیت می‌آید (آنچه در لایو معلوم است)؛ در ماه اعتبارسنجی دست نخورده می‌ماند.")
    L.append("- خروج‌ها روی نمونه‌های ۱۰ تیک تقریبی‌اند؛ تأیید تیک‌به‌تیک گام بعدی است.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--weekly-dirs", nargs="*", default=[])
    ap.add_argument("--atlas-json", default="/tmp/shape_atlas.json")
    ap.add_argument("--trading-json", default="/tmp/shape_motor_trading.json")
    ap.add_argument("--out-json", default="/tmp/shape_motor_pf.json")
    ap.add_argument("--out-md", default="docs/shape-motor-pf.md")
    ap.add_argument("--cost", type=float, default=COST)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
