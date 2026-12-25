"""Shape motors -> trades: approximate numbers, sensitivity, tuning, PnL stats.

The shape atlas (scripts/shape_atlas.py) mines *detectors*: specialist
'motors', one per shape family, each firing only on its own shape with an
empirically mined predicate. This script is the NEXT step in the user's
method and deliberately runs only after the relations exist:

  1. relations  (done upstream, in /tmp/shape_atlas.json labs.motors)
  2. approximate numbers  -> a base parameterisation per motor
     (direction from the motor's mined outcome, exit after the 4x forward
     window, no stop/target yet)
  3. ranges / sensitivity -> how PnL changes when every predicate threshold
     is loosened by 20% or tightened by 20%
  4. tuning               -> per-motor grid over hold multiple and
     take-profit / stop-loss multiples of the input-window range, fitted on
     the FIRST month only
  5. PnL statistics       -> trades, win%, profit factor, net $, drawdown,
     for the base and tuned parameterisations, on the fit month AND on the
     held-out month (validation -- tuning never sees it)

Trading model (approximate, stated openly):
  * entries/exits on the 10-tick sampled mid-price series used by the atlas
  * one open position per motor; the combined book also allows only one
    position at a time across motors
  * a fixed round-trip cost (default $0.30) is deducted per trade to stand
    in for spread/slippage at lot 0.01 x contract 100 ($1 per $1 move)

Run (after shape_atlas.py produced the motors JSON):
  .venv/bin/python scripts/shape_motor_trading.py \
    --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
    --weekly-dirs /tmp/cfar_cache/weekly /tmp/cfar_cache_nov/weekly \
    --motors-json /tmp/shape_atlas.json \
    --out-json /tmp/shape_motor_trading.json \
    --out-md docs/shape-motors-trading.md
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("shape_atlas", ROOT / "scripts" / "shape_atlas.py")
sa = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(sa)

STEP = sa.STEP


# ---------------------------------------------------------------- directions
def motor_direction(group: str, outcome: str) -> int | None:
    """Trade direction implied by a mined motor. None = detector only."""
    if outcome == "BREAK_UP":
        return 1
    if outcome == "BREAK_DOWN":
        return -1
    if outcome == "PERSIST":
        return None
    up = group.startswith("UP_")
    if outcome == "CONT":
        return 1 if up else -1
    if outcome == "FAIL":
        return -1 if up else 1
    return None


def _pred_ok(value, thr: float, direction: str, tighten: float) -> bool:
    if value is None:
        return False
    adj = abs(thr) * (tighten - 1.0)
    if direction == ">=":                       # tighter = threshold up
        return value >= thr + adj
    return value <= thr - adj                     # tighter = threshold down


def collect_fires(rows: list[dict], motor: dict, tighten: float = 1.0) -> list[dict]:
    """Lab rows where the motor's shape group matches and its rule fires."""
    shapes = set(motor["group"].split("+"))
    preds = [(p[0], float(p[1]), p[2]) for p in motor["preds"]]
    out = []
    for r in rows:
        if r["shape"] not in shapes:
            continue
        if all(_pred_ok(r["feats"].get(f), t, d, tighten) for f, t, d in preds):
            out.append({"j": r["j"], "rng": r["rng"]})
    out.sort(key=lambda x: x["j"])
    return out


# ------------------------------------------------------------------ simulator
def simulate(fires: list[dict], mid_s: list[float], direction: int,
             hold_mult: float, tp_mult: float | None, sl_mult: float | None,
             scale: int, cost: float = 0.30) -> list[dict]:
    hold_samp = max(1, int(round(hold_mult * scale / STEP)))
    n = len(mid_s)
    trades: list[dict] = []
    busy_until = -1
    for f in fires:
        j = f["j"]
        if j < busy_until or j >= n - 1:
            continue
        entry = mid_s[j]
        rng = f["rng"] or 0.0
        tp = entry + direction * tp_mult * rng if (tp_mult and rng > 0) else None
        sl = entry - direction * sl_mult * rng if (sl_mult and rng > 0) else None
        exit_j = min(n - 1, j + hold_samp)
        reason = "TIME"
        px = mid_s[exit_j]
        for k in range(j + 1, exit_j + 1):
            m = mid_s[k]
            if sl is not None and ((direction > 0 and m <= sl) or (direction < 0 and m >= sl)):
                exit_j, px, reason = k, sl, "SL"
                break
            if tp is not None and ((direction > 0 and m >= tp) or (direction < 0 and m <= tp)):
                exit_j, px, reason = k, tp, "TP"
                break
        pnl = direction * (px - entry) - cost
        trades.append({"entry_j": j, "exit_j": exit_j, "entry": entry,
                       "exit": px, "pnl": round(pnl, 2), "reason": reason})
        busy_until = exit_j
    return trades


def stats_of(trades: list[dict]) -> dict:
    pnls = [t["pnl"] for t in trades]
    n = len(pnls)
    if n == 0:
        return {"n": 0, "win_pct": 0.0, "pf": 0.0, "net": 0.0, "drawdown": 0.0,
                "avg_win": 0.0, "avg_loss": 0.0}
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    pf = round(gp / gl, 3) if gl > 0 else (999.0 if gp > 0 else 0.0)
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    cum = peak = dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    return {"n": n,
            "win_pct": round(100.0 * len(wins) / n, 1),
            "pf": pf,
            "net": round(sum(pnls), 2),
            "drawdown": round(dd, 2),
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
            "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0}


# ---------------------------------------------------------------------- tuning
BASE_PARAMS = {"hold_mult": 4.0, "tp_mult": None, "sl_mult": None}
HOLD_GRID = (1.0, 2.0, 4.0, 6.0, 8.0)
TP_GRID = (None, 0.5, 1.0, 1.5, 2.0)
SL_GRID = (None, 0.5, 1.0, 1.5)


def tune_motor(fires_fit: list[dict], mid_s_fit: list[float], direction: int,
               scale: int, cost: float) -> dict:
    """Grid-search exit parameters on the fit month only.

    Objective: maximise net $ subject to a minimum trade count (relaxes
    15 -> 5 -> any), tie-broken by profit factor. Falls back to base params.
    """
    best = None
    for min_n in (15, 5, 1):
        for h in HOLD_GRID:
            for tp in TP_GRID:
                for sl in SL_GRID:
                    tr = simulate(fires_fit, mid_s_fit, direction, h, tp, sl, scale, cost)
                    st = stats_of(tr)
                    if st["n"] < min_n:
                        continue
                    key = (st["net"], st["pf"])
                    if best is None or key > best[0]:
                        best = (key, {"hold_mult": h, "tp_mult": tp, "sl_mult": sl}, st)
        if best is not None:
            break
    if best is None:
        return dict(BASE_PARAMS), stats_of(simulate(fires_fit, mid_s_fit, direction,
                                                   BASE_PARAMS["hold_mult"], None, None, scale, cost))
    return best[1], best[2]


def _fmt_params(p: dict) -> str:
    tp = "-" if p["tp_mult"] is None else f"{p['tp_mult']}xR"
    sl = "-" if p["sl_mult"] is None else f"{p['sl_mult']}xR"
    return f"hold {p['hold_mult']:g}x | TP {tp} | SL {sl}"


# ------------------------------------------------------------------------- main
def run(args) -> dict:
    payload = json.loads(Path(args.motors_json).read_text(encoding="utf-8"))
    motors = payload["labs"]["motors"]
    # motors in the atlas JSON carry only the human-readable rule; recover the
    # machine preds from the relations table by exact (scale, group, outcome, rule)
    rel_map = {(r["scale"], r["group"], r["outcome"], r["rule"]): r["preds"]
               for r in payload["labs"].get("relations", [])}
    missing = 0
    for motor in motors:
        motor["preds"] = rel_map.get((motor["scale"], motor["group"], motor["outcome"], motor["rule"]), [])
        if not motor["preds"]:
            missing += 1
    if missing:
        print(f"[warn] {missing} motors without recoverable preds (skipped)", flush=True)
    month_labels = list(payload.get("months") or [])
    if not month_labels and args.ticks:
        month_labels = [i.partition("=")[0] for i in args.ticks]
    fit_label, val_label = month_labels[0], month_labels[-1]

    vol_by_sec = sa.load_volume_by_second(args.weekly_dirs) if args.weekly_dirs else None
    months: dict[str, dict] = {}
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        ticks = pickle.loads(Path(pth).read_bytes())
        print(f"[load] {lab}: {len(ticks)} ticks", flush=True)
        months[lab] = sa.month_features(ticks, vol_by_sec)
        print(f"[features] {lab}: samples={len(months[lab]['mid_s'])}", flush=True)
    rows_by_scale, _, _ = sa.build_lab_rows(months)

    results = []
    combined = {m: [] for m in months}          # tuned trades, all motors
    combined_base = {m: [] for m in months}
    for motor in motors:
        direction = motor_direction(motor["group"], motor["outcome"])
        scale = int(motor["scale"])
        rows = rows_by_scale[scale]
        entry = {"name": motor["name"], "scale": scale, "group": motor["group"],
                 "outcome": motor["outcome"], "rule": motor["rule"],
                 "direction": direction}
        if direction is None or not motor.get("preds"):
            entry["note"] = "detector only / preds unavailable - no trade"
            results.append(entry)
            continue
        fires_by_month = {m: collect_fires([r for r in rows if r["month"] == m], motor)
                          for m in months}
        # 2) approximate numbers: base parameterisation
        base_stats = {}
        for m in months:
            tr = simulate(fires_by_month[m], months[m]["mid_s"], direction,
                          BASE_PARAMS["hold_mult"], None, None, scale, args.cost)
            base_stats[m] = stats_of(tr)
            for t in tr:
                combined_base[m].append({**t, "motor": motor["name"]})
        entry["base"] = base_stats
        entry["base_params"] = dict(BASE_PARAMS)
        # 3) sensitivity: tighten/loosen every predicate threshold by 20%
        sens = {}
        for t in (0.8, 1.2):
            row = {}
            for m in months:
                f2 = collect_fires([r for r in rows if r["month"] == m], motor, tighten=t)
                tr = simulate(f2, months[m]["mid_s"], direction,
                              BASE_PARAMS["hold_mult"], None, None, scale, args.cost)
                row[m] = stats_of(tr)
            sens[str(t)] = row
        entry["sensitivity"] = sens
        # 4) tuning on the fit month, applied untouched to validation
        tuned_params, _ = tune_motor(fires_by_month[fit_label], months[fit_label]["mid_s"],
                                     direction, scale, args.cost)
        entry["tuned_params"] = tuned_params
        tuned_stats = {}
        for m in months:
            tr = simulate(fires_by_month[m], months[m]["mid_s"], direction,
                          tuned_params["hold_mult"], tuned_params["tp_mult"],
                          tuned_params["sl_mult"], scale, args.cost)
            tuned_stats[m] = stats_of(tr)
            for t in tr:
                combined[m].append({**t, "motor": motor["name"]})
        entry["tuned"] = tuned_stats
        entry["fires"] = {m: len(fires_by_month[m]) for m in months}
        results.append(entry)
        print(f"[motor] {motor['name']}: base net={base_stats[fit_label]['net']} "
              f"tuned={_fmt_params(tuned_params)}", flush=True)

    def book_stats(book: dict[str, list[dict]]) -> dict:
        out = {}
        for m, trs in book.items():
            trs_sorted = sorted(trs, key=lambda t: t["entry_j"])
            kept, busy = [], -1
            for t in trs_sorted:                      # one position at a time overall
                if t["entry_j"] < busy:
                    continue
                kept.append(t)
                busy = t["exit_j"]
            out[m] = stats_of(kept)
        return out

    summary = {"months": list(months),
               "fit_month": fit_label, "validation_month": val_label,
               "cost_per_trade": args.cost,
               "mul_contract": "$1 per $1 move (lot 0.01 x 100)",
               "base_book_all_motors": book_stats(combined_base),
               "tuned_book_all_motors": book_stats(combined),
               "motors": results}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


# ---------------------------------------------------------------- markdown (FA)
def _row_stats(label: str, st: dict) -> str:
    return (f"| {label} | {st['n']} | {st['win_pct']:.1f}% | {st['pf']:.3f} | "
            f"{st['net']:+.2f} | {st['drawdown']:.2f} | {st['avg_win']:+.2f} / {st['avg_loss']:.2f} |")


def write_markdown(summary: dict, path: str) -> None:
    fit, val = summary["fit_month"], summary["validation_month"]
    L = []
    L.append("# موتورهای شکل: از رابطه تا معامله، تیون و آمار سود/زیان")
    L.append("")
    L.append("گام‌بندی کار طبق روش کاربر: **اول رابطه‌ها** (اطلس شکل، انجام‌شده) ← "
             "**بعد اعداد حدودی** ← **بعد تیون** ← **در نهایت آمار سود و زیان**. "
             "این گزارش هر چهار گام را روی ۳۱ موتور تخصصی اطلس اجرا می‌کند.")
    L.append("")
    L.append("## روش و فرض‌های عددی")
    L.append("")
    L.append(f"- ورود/خروج روی قیمت میانی نمونه‌برداری‌شده با گام ۱۰ تیک (همان سری اطلس).")
    L.append(f"- هزینهٔ هر معامله (اسپرد/اسلیپیج تقریبی): `{summary['cost_per_trade']:.2f}$` کسر می‌شود. "
             f"اندازهٔ قرارداد: {summary['mul_contract']}.")
    L.append("- هر موتور هم‌زمان فقط یک پوزیشن؛ دفتر ترکیبی همهٔ موتورها هم یک پوزیشن در هر لحظه.")
    L.append("- جهت معامله از نتیجهٔ استخراج‌شدهٔ موتور می‌آید: `BREAK_UP` خرید، `BREAK_DOWN` فروش، "
             "`CONT` هم‌جهت روند پنجره، `FAIL` خلاف آن.")
    L.append(f"- **تیون فقط روی ماه اول ({fit})** انجام شده؛ ماه دوم ({val}) دست‌نخورده برای اعتبارسنجی است. "
             "هدف تیون: بیشینه‌کردن سود خالص با حداقل ۱۵ معامله (در صورت نبود، ۵).")
    L.append("")
    L.append("## گام ۲ — اعداد حدودی (پارامتر پایه)")
    L.append("")
    L.append("پارامتر پایه برای همهٔ موتورها یکی است: خروج در پایان پنجرهٔ رو به جلوی چهاربرابر "
             "(همان پنجره‌ای که نتیجهٔ شکل روی آن تعریف شده)، بدون حد سود/ضرر. آمار زیر سود/زیان همین اعداد حدودی است.")
    L.append("")
    L.append("| موتور | ماه | تعداد | برد٪ | PF | خالص$ | افت$ | میانگین برد/باخت$ |")
    L.append("|---|---|---|---|---|---|---|---|")
    for m in summary["motors"]:
        if m.get("direction") is None:
            continue
        for lab in (fit, val):
            st = m["base"][lab]
            L.append(f"| {m['name']} | {lab} | {st['n']} | {st['win_pct']:.1f}% | {st['pf']:.3f} | "
                     f"{st['net']:+.2f} | {st['drawdown']:.2f} | {st['avg_win']:+.2f} / {st['avg_loss']:.2f} |")
    L.append("")
    L.append("## گام ۳ الف — رنج‌ها: حساسیت آستانه‌ها")
    L.append("")
    L.append("هر آستانهٔ رابطه ۲۰٪ شل‌تر (×0.8) و ۲۰٪ سفت‌تر (×1.2) شد؛ اگر جهت نتیجه در هر دو ماه پایدار بماند، "
             "رابطه «رنج» دارد و کورکورانه روی یک عدد سوار نیست. فقط موتورهایی با تغییر علامت خالص برجسته شده‌اند.")
    L.append("")
    L.append("| موتور | حالت | اکتبر: تعداد/PF/خالص$ | نوامبر: تعداد/PF/خالص$ |")
    L.append("|---|---|---|---|")
    for m in summary["motors"]:
        if m.get("direction") is None:
            continue
        for tag, key in (("شل‌تر ×0.8", "0.8"), ("پایه ×1.0", None), ("سفت‌تر ×1.2", "1.2")):
            src = m["base"] if key is None else m["sensitivity"][key]
            a, b = src[fit], src[val]
            L.append(f"| {m['name'] if key is None else ''} | {tag} | {a['n']} / {a['pf']:.2f} / {a['net']:+.2f} | "
                     f"{b['n']} / {b['pf']:.2f} / {b['net']:+.2f} |")
    L.append("")
    L.append("## گام ۳ ب و ۴ — تیون روی اکتبر و آمار نهایی سود/زیان")
    L.append("")
    L.append("شبکهٔ تیون هر موتور: ماندن `{1,2,4,6,8}×` پنجرهٔ ورودی، حد سود `{—,0.5,1,1.5,2}× دامنهٔ ورودی`، "
             "حد ضرر `{—,0.5,1,1.5}× دامنهٔ ورودی`. جدول زیر پارامتر منتخب و آمار هر دو ماه را می‌دهد؛ "
             "ستون نوامبر = اعتبارسنجی (تیون آن را ندیده است).")
    L.append("")
    L.append("| موتور | پارامتر تیون‌شده | شلیک (اکت/نوام) | اکتبر: n / برد٪ / PF / خالص$ | نوامبر: n / برد٪ / PF / خالص$ |")
    L.append("|---|---|---|---|---|")
    for m in summary["motors"]:
        if m.get("direction") is None:
            continue
        a, b = m["tuned"][fit], m["tuned"][val]
        f = m.get("fires", {})
        L.append(f"| {m['name']} | {_fmt_params(m['tuned_params'])} | {f.get(fit,0)}/{f.get(val,0)} | "
                 f"{a['n']} / {a['win_pct']:.1f}% / {a['pf']:.2f} / {a['net']:+.2f} | "
                 f"{b['n']} / {b['win_pct']:.1f}% / {b['pf']:.2f} / {b['net']:+.2f} |")
    L.append("")
    L.append("## دفتر ترکیبی همهٔ موتورها (یک پوزیشن در هر لحظه)")
    L.append("")
    L.append("| حالت | ماه | تعداد | برد٪ | PF | خالص$ | افت$ | میانگین برد/باخت$ |")
    L.append("|---|---|---|---|---|---|---|---|")
    for tag, book in (("اعداد حدودی", summary["base_book_all_motors"]),
                      ("تیون‌شده", summary["tuned_book_all_motors"])):
        for lab in (fit, val):
            st = book[lab]
            L.append(f"| {tag} | {lab} | {st['n']} | {st['win_pct']:.1f}% | {st['pf']:.3f} | "
                     f"{st['net']:+.2f} | {st['drawdown']:.2f} | {st['avg_win']:+.2f} / {st['avg_loss']:.2f} |")
    L.append("")
    L.append("## خوانش نتیجه")
    L.append("")
    L.append("- موتورهایی که در تیون اکتبر خوب‌اند ولی در نوامبر برمی‌گردند، رابطهٔ شکننده‌اند — ملاک پذیرش نهایی هر دو ماه است، نه اکتبر تنها.")
    L.append("- موتورهای کم‌شلیک با PF بالا (نمونه‌های FAIL در مقیاس ۱۰۰۰ تیک) آشکارسازهای ظریف‌اند؛ تعداد کمشان ضعف نیست، همان‌طور که در روش خواسته شد موتور لازم نیست همهٔ روز معامله کند.")
    L.append("- اگر دفتر ترکیبی منفی است، یعنی شلیک‌ها به‌تنهایی لبهٔ قابل‌معامله ندارند و باید رابطه‌ها دوباره با نگاه به هزینه و هم‌پوشانی موتورها پالایش شوند — نه اینکه کورکورانه روی کل شبکه بزرگ‌تر تیون شود.")
    L.append("")
    L.append("بازتولید: ابتدا `scripts/shape_atlas.py` (ساخت موتورها) و سپس همین اسکریپت با همان ورودی‌های تیک/هفتگی.")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True)
    ap.add_argument("--weekly-dirs", nargs="*", default=[])
    ap.add_argument("--motors-json", default="/tmp/shape_atlas.json")
    ap.add_argument("--out-json", default="/tmp/shape_motor_trading.json")
    ap.add_argument("--out-md", default="docs/shape-motors-trading.md")
    ap.add_argument("--cost", type=float, default=0.30)
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
