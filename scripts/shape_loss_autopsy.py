"""Loss autopsy: mine BLOCKER rules from losing trades (the user's method).

The user's point (implemented literally): when a day has 10 winners and 8
losers, the fix is NOT to chase more profit -- it is to autopsy the losing
trades: which chart, at entry time, would have prevented that losing trade?
A blocker that sacrifices 1 winner to prevent 2 losers RAISES the win rate
and the PF, even though gross profit falls.

Pipeline:
  1. Replay the selective motors (conv system, PF_fit>=2) per month and
     label every trade win/loss at lot 0.01.
  2. For each motor, mine single-feature BLOCKER rules on the FIT months
     (Sep+Oct) only: a threshold that captures losers. Acceptance:
     captures >=25% of losers, sacrifices <=20% of winners, and
     (dollars of losses avoided) >= 2x (dollars of profit sacrificed).
  3. Apply blockers untouched to the TEST months (Nov+Dec) and report
     win%/PF/net before vs after, per motor and for the combined book,
     plus clean-day counts (days whose trades were all winners).

Run (after shape_conv_motors.py --stage features/mining/books):
  .venv/bin/python scripts/shape_loss_autopsy.py \
    --rows-pkl /tmp/conv_rows.pkl --motors-json /tmp/conv_motors.json \
    --conv-json /tmp/shape_conv_motors.json \
    --ticks sep=/tmp/sep_ticks.pkl oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl dec=/tmp/dec_ticks.pkl \
    --out-json /tmp/shape_loss_autopsy.json --out-md docs/shape-loss-autopsy.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
from collections import defaultdict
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
smp = _load("shape_motor_pf", ROOT / "scripts" / "shape_motor_pf.py")
STEP = sa.STEP
FIT_MONTHS = ("sep", "oct")
TEST_MONTHS = ("nov", "dec")


# ------------------------------------------------------------------ fire/trade
def collect_fired_rows(rows: list[dict], motor: dict) -> list[dict]:
    shapes = set(motor["group"].split("+"))
    preds = [(p[0], float(p[1]), p[2]) for p in motor["preds"]]
    out = []
    for r in rows:
        if r["shape"] not in shapes:
            continue
        if all(smt._pred_ok(r["feats"].get(f), t, d, 1.0) for f, t, d in preds):
            out.append(r)
    out.sort(key=lambda x: x["j"])
    return out


def trades_with_feats(fired_rows, mid_s, direction, scale, params, cost=0.30) -> list[dict]:
    fires = [{"j": r["j"], "rng": r["rng"]} for r in fired_rows]
    trs = smp.simulate_pf(fires, mid_s, direction, scale, params["hold_mult"],
                          params["sl_mult"], params["trail_mult"], cost)
    by_j = {r["j"]: r for r in fired_rows}
    out = []
    for t in trs:
        row = by_j.get(t["entry_j"])
        if row is None:
            continue
        out.append({**t, "feats": row["feats"], "shape": row["shape"]})
    return out


# ------------------------------------------------------------------- blocker
def _blocked(feats: dict, blocker: dict) -> bool:
    v = feats.get(blocker["feature"])
    if v is None:
        return False
    return v >= blocker["threshold"] if blocker["direction"] == ">=" else v <= blocker["threshold"]


def mine_blocker(samples: list[dict], min_loser_capture=0.25,
                 max_winner_sacrifice=0.20, min_ratio=2.0) -> dict | None:
    """Best single-feature blocker on labelled trades (fit data only).

    Objective: maximise (loss dollars avoided) / (profit dollars sacrificed)
    subject to capture/sacrifice constraints -- the user's 1-winner-for-2-
    losers trade, in dollars.
    """
    losers = [s for s in samples if s["pnl"] < 0]
    winners = [s for s in samples if s["pnl"] > 0]
    if len(losers) < 8 or len(winners) < 8:
        return None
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
                bl = [s for s in losers if _blocked(s["feats"], blk)]
                bw = [s for s in winners if _blocked(s["feats"], blk)]
                if len(bl) < 5:
                    continue
                capture = len(bl) / len(losers)
                sacrifice = len(bw) / len(winners)
                if capture < min_loser_capture or sacrifice > max_winner_sacrifice:
                    continue
                gain = -sum(s["pnl"] for s in bl)
                lost = sum(s["pnl"] for s in bw)
                ratio = gain / lost if lost > 0 else 999.0
                if ratio < min_ratio:
                    continue
                key = (ratio, gain)
                if best is None or key > best[0]:
                    best = (key, {**blk, "capture": round(capture, 3),
                                  "sacrifice": round(sacrifice, 3),
                                  "gain_dollars": round(gain, 2),
                                  "lost_dollars": round(lost, 2),
                                  "ratio": round(ratio, 2),
                                  "blocked_losers": len(bl), "blocked_winners": len(bw)})
    return best[1] if best else None


def apply_blocker(trades: list[dict], blocker: dict | None) -> list[dict]:
    if not blocker:
        return list(trades)
    return [t for t in trades if not _blocked(t["feats"], blocker)]


# ---------------------------------------------------------------------- day stats
def day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()


def clean_day_counts(trades: list[dict], ts_of_entry) -> dict:
    days = defaultdict(list)
    for t in trades:
        days[day_of(ts_of_entry(t))].append(t["pnl"])
    clean = sum(1 for v in days.values() if all(p > 0 for p in v))
    dirty = sum(1 for v in days.values() if any(p < 0 for p in v))
    return {"days": len(days), "clean_days": clean, "days_with_loss": dirty}


# ---------------------------------------------------------------------------- run
def run(args) -> dict:
    payload = pickle.loads(Path(args.rows_pkl).read_bytes())
    rows_by_scale, labels_in = payload["rows_by_scale"], payload["labels"]
    mids = payload["mids"]
    saved = json.loads(Path(args.motors_json).read_text(encoding="utf-8"))
    conv = json.loads(Path(args.conv_json).read_text(encoding="utf-8"))
    motor_preds = {m["name"]: m for m in saved["motors"]}
    selective = [m for m in conv["per_motor"] if m["fit_pooled"]["pf"] >= args.select_pf]

    # entry timestamps per month: sample j (10-tick grid) -> tick index j*STEP
    ts_months = {}
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        tl = pickle.loads(Path(pth).read_bytes())
        ts_months[lab] = [t.ts for t in tl]
        print(f"[ts] {lab}: {len(tl)} ticks", flush=True)

    per_motor = []
    all_before = {lab: [] for lab in labels_in}
    all_after = {lab: [] for lab in labels_in}
    for rec in selective:
        name = rec["name"]
        motor = motor_preds.get(name)
        if not motor or not motor.get("preds"):
            continue
        direction, scale, params = rec["direction"], int(rec["scale"]), rec["pf_params"]
        trades = {}
        for lab in labels_in:
            fired = collect_fired_rows(
                [r for r in rows_by_scale[scale] if r["month"] == lab], motor)
            trades[lab] = trades_with_feats(fired, mids[lab], direction, scale, params, args.cost)
        fit_samples = [t for m in FIT_MONTHS for t in trades[m]]
        blocker = mine_blocker(fit_samples)
        entry = {"name": name, "blocker": blocker, "before": {}, "after": {}}
        for lab in labels_in:
            after = apply_blocker(trades[lab], blocker)
            entry["before"][lab] = smt.stats_of(trades[lab])
            entry["after"][lab] = smt.stats_of(after)
            all_before[lab].extend(trades[lab])
            all_after[lab].extend(after)
        def _ts(t, lab=lab):
            idx = min(len(ts_months[lab]) - 1, t["entry_j"] * STEP)
            return ts_months[lab][idx]
        entry["days_before"] = {lab: clean_day_counts(trades[lab], _ts) for lab in labels_in}
        entry["days_after"] = {lab: clean_day_counts(apply_blocker(trades[lab], blocker), _ts)
                               for lab in labels_in}
        per_motor.append(entry)
        b = blocker
        print(f"[motor] {name}: blocker={b['feature'] if b else None} "
              f"{b['direction'] if b else ''} {b['threshold'] if b else ''} "
              f"capture={b['capture'] if b else '-'} ratio={b['ratio'] if b else '-'}", flush=True)

    books = {}
    for lab in labels_in:
        books[lab] = {"before": smt.stats_of(all_before[lab]),
                      "after": smt.stats_of(all_after[lab])}

    summary = {"months": labels_in, "fit_months": list(FIT_MONTHS),
               "test_months": list(TEST_MONTHS), "select_pf": args.select_pf,
               "per_motor": per_motor, "books": books}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# کالبدشکافی ضرر: موتورهای مسدودکننده")
    L.append("")
    L.append("روش کاربر: به معاملات و روندهایی که ضرر ساخته‌اند نگاه کن و چارتی اضافه کن که موتور را از همان معاملهٔ ضررده بازدارد — "
             "حتی اگر یک سودده را هم بگیرد، اگر جلوی دو ضرر را بگیرد برد است. اینجا مسدودکننده‌ها روی ماه‌های فیت (سپتامبر+اکتبر) معدن شدند "
             "و بدون دست‌کاری روی ماه‌های تست (نوامبر+دسامبر) سنجیده شدند. معیار پذیرش: حداقل ۲۵٪ ضررها گرفته شود، حداکثر ۲۰٪ سودده‌ها قربانی شوند، "
             "و دلار ضررِ جلوگیری‌شده حداقل دو برابر دلار سودِ ازدست‌رفته باشد.")
    L.append("")
    L.append("## مسدودکنندهٔ هر موتور + اثر روی ماه‌های تست")
    L.append("")
    L.append("| موتور | مسدودکننده (فیچر لحظهٔ ورود) | گرفتن ضرر/قربانی سود (فیت) | نسبت $ | نوامبر: قبل→بعد (برد٪/PF) | دسامبر: قبل→بعد (برد٪/PF) |")
    L.append("|---|---|---|---|---|---|")
    for m in summary["per_motor"]:
        b = m["blocker"]
        if b:
            blk = f"`{b['feature']} {b['direction']} {b['threshold']}`"
            cap = f"{b['capture']:.0%} / {b['sacrifice']:.0%}"
            ratio = f"{b['ratio']:.1f}"
        else:
            blk, cap, ratio = "— (یافت نشد)", "—", "—"
        def _bs(lab):
            x, y = m["before"][lab], m["after"][lab]
            return f"{x['win_pct']:.0f}%/{x['pf']:.2f} → {y['win_pct']:.0f}%/{y['pf']:.2f}"
        L.append(f"| {m['name']} | {blk} | {cap} | {ratio} | {_bs('nov')} | {_bs('dec')} |")
    L.append("")
    L.append("## دفتر گزینشی قبل/بعد مسدودکننده (n / برد٪ / PF / خالص$) — لات ۰٫۰۱")
    L.append("")
    L.append("| ماه | نقش | قبل | بعد |")
    L.append("|---|---|---|---|")
    for lab in summary["months"]:
        role = "فیت" if lab in summary["fit_months"] else "تست"
        a, c = summary["books"][lab]["before"], summary["books"][lab]["after"]
        L.append(f"| {lab} | {role} | {a['n']} / {a['win_pct']:.1f}% / {a['pf']:.3f} / {a['net']:+.2f} | "
                 f"{c['n']} / {c['win_pct']:.1f}% / {c['pf']:.3f} / {c['net']:+.2f} |")
    L.append("")
    L.append("## روزهای پاک (همهٔ معاملات روز سودده)")
    L.append("")
    L.append("| ماه | قبل: پاک/کل | بعد: پاک/کل |")
    L.append("|---|---|---|")
    for lab in summary["months"]:
        cb = sum(m["days_before"][lab]["clean_days"] for m in summary["per_motor"])
        ca = sum(m["days_after"][lab]["clean_days"] for m in summary["per_motor"])
        tot = sum(m["days_before"][lab]["days"] for m in summary["per_motor"])
        L.append(f"| {lab} | {cb}/{tot} | {ca}/{tot} |")
    L.append("")
    L.append("توجه: روزهای پاک به‌ازای هر موتور شمرده شده‌اند (یک روز می‌تواند برای چند موتور پاک باشد).")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rows-pkl", default="/tmp/conv_rows.pkl")
    ap.add_argument("--motors-json", default="/tmp/conv_motors.json")
    ap.add_argument("--conv-json", default="/tmp/shape_conv_motors.json")
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--out-json", default="/tmp/shape_loss_autopsy.json")
    ap.add_argument("--out-md", default="docs/shape-loss-autopsy.md")
    ap.add_argument("--cost", type=float, default=0.30)
    ap.add_argument("--select-pf", type=float, default=2.0)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
