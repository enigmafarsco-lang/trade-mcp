#!/usr/bin/env python3
"""«مقدار بهینه» برای هر شرط خروج: شبکهٔ کامل هر خانواده + انتخاب IS/OOS (بدون نگاه به آینده).

قاعدهٔ انتخاب (همان چیزی که در دورهای قبل هم رعایت شد):
  * انتخاب روی **IS = ماه ۰۶–۰۹** انجام می‌شود (بیشترین خالص دلاری).
  * سپس همان مقدار یک‌بار روی **OOS = ماه ۱۰–۱۲** گزارش می‌شود.
  * ستون «۷ ماه» فقط توصیفی است؛ انتخاب بر اساس آن انجام نمی‌شود (overfit).
مبنا در هر خانواده = همان مقدار «خاموش/پیش‌فرض» است، پس مقایسه همیشه با اجرای set1.json است.

خانوادهٔ `combo` همسایگی سه پارامتر پایدار را می‌سنجد (`tp_usd` × `fri_flat_hour` × `sl_atr`)
تا معلوم شود نتیجه یک «سلول شانسی» نیست یا کل سطح بهتر شده است.

اجرا:
  python3 scripts/scalp_exit_optimize.py --out /tmp/exit_opt.json
  python3 scripts/scalp_exit_optimize.py --family combo --out /tmp/exit_opt_combo.json
  python3 scripts/scalp_exit_optimize.py --family tp_usd ladder --tick --out /tmp/exit_opt_tick.json
  python3 scripts/scalp_exit_optimize.py --months 2026-06 2026-07 --family tp_usd
"""
from __future__ import annotations

import argparse
import json
import pickle
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp import scalp_motor as sm  # noqa: E402

MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]
IS_MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09"]
OOS_MONTHS = ["2026-10", "2026-11", "2026-12"]
SETTINGS = ROOT.parent / "trade-mcp" / "set1.json"


def settings() -> dict:
    for cand in (Path("/tmp/arena-coding-uploads/set1.json"), SETTINGS):
        if cand.exists():
            return json.loads(cand.read_text())["scalp"]
    raise SystemExit("set1.json not found")


def load_ticks(month: str):
    cache = Path(f"/tmp/ticks_{month}.pkl")
    if not cache.exists():
        raise SystemExit(f"missing tick cache {cache} (run scripts/scalp_exit_sweep.py once)")
    return pickle.loads(cache.read_bytes())


# ---------------------------------------------------------------- grid
def family_grid(family: str) -> list[tuple[str, dict]]:
    """(برچسب، patch) برای هر مقدار خانواده."""
    g: list[tuple[str, dict]] = []
    if family == "tp_usd":
        for v in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 30):
            g.append((f"tp={v}$" if v else "خاموش", {"tp_usd": float(v)}))
    elif family == "ladder":
        g.append(("خاموش", {"tp_ladder_step": 0.0}))
        for step in (1, 2, 3, 4, 5, 6, 8, 10):
            for avg in (1, 3, 5):
                g.append((f"گام {step}$ / میانگین {avg}", {"tp_ladder_step": float(step), "tp_ladder_avg_bars": avg}))
    elif family == "brake":
        g.append(("خاموش", {"exit_modes": ["colour", "stop"], "brake_sec": 0}))
        for sec in (30, 60, 120, 300, 600, 900, 1800):
            for mb in (1, 5, 10, 20):
                g.append((f"{sec}s از کندل {mb}",
                          {"exit_modes": ["colour", "stop", "brake"], "brake_sec": sec, "brake_min_bars": mb}))
    elif family == "fstop":
        g.append(("خاموش", {"fstop_r": 0.0, "fstop_usd": 0.0}))
        for r in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0):
            g.append((f"{r}R", {"fstop_r": r}))
        for usd in (1.0, 2.0, 3.0, 5.0, 8.0, 12.0, 20.0, 100.0):
            g.append((f"{int(usd)}$", {"fstop_usd": usd, "usd_per_price_unit": 1.0}))
    elif family == "timecap":
        for m in (0, 8, 15, 30, 45, 60, 90, 120, 180, 240, 480):
            g.append((f"{m} دقیقه" if m else "خاموش", {"max_hold_min": float(m)}))
    elif family == "fri":
        for h in (-1, 10, 12, 14, 16, 18, 20, 22):
            g.append((f"{h}:00 UTC" if h >= 0 else "خاموش", {"fri_flat_hour": h}))
    elif family == "rr":
        for v in (0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0):
            g.append((f"rr={v}", {"rr": v}))
    elif family == "stop":
        for v in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 6.0, 8.0, 10.0):
            g.append((f"sl={v}×ATR" if v != 6.0 else "sl=6×ATR (پیش‌فرض)", {"sl_atr": v}))
    elif family in ("tp_net", "tp_move"):
        # هدف هزینه‌محور: خالص (پس از اسپرد+کمیسیون) و حرکت خام (اسپرد از آن کم می‌شود)
        key = "tp_net_usd" if family == "tp_net" else "tp_move_usd"
        g.append(("خاموش", {key: 0.0}))
        for v in (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 15.0, 20.0):
            g.append((f"{v}$", {key: float(v)}))
    elif family == "combo":
        g.append(("مبنا", {}))
        for tp in (15.0, 20.0, 30.0):
            for fri in (10, 14, 18):
                for sl in (3.0, 3.5, 4.0):
                    g.append((f"tp={tp:.0f}$/fri={fri}/sl={sl}",
                              {"tp_usd": tp, "fri_flat_hour": fri, "sl_atr": sl}))
        g.append(("tp=20$+fri=10 (بدون حد ضرر)", {"tp_usd": 20.0, "fri_flat_hour": 10}))
        g.append(("tp=20$+fri=10+sl=3.5+نردبان 10$/5",
                  {"tp_usd": 20.0, "fri_flat_hour": 10, "sl_atr": 3.5,
                   "tp_ladder_step": 10.0, "tp_ladder_avg_bars": 5}))
        g.append(("نردبان 10$/3+fri=10+sl=3.5",
                  {"tp_ladder_step": 10.0, "tp_ladder_avg_bars": 3,
                   "fri_flat_hour": 10, "sl_atr": 3.5}))
    else:
        raise SystemExit(f"unknown family {family}")
    return g


FAMILIES = ["tp_usd", "ladder", "brake", "fstop", "timecap", "fri", "rr", "stop"]
# «combo» عمداً در FAMILIES نیست: ۳۴ اجرای اضافی است و با --family combo جداگانه اجرا می‌شود.


# ---------------------------------------------------------------- run
def run_config(month: str, base: dict, patch: dict, ticks, bars, tick_exits: bool = False) -> dict:
    opts = sm.parse_opts({**base, **patch, "tick_exits": tick_exits})
    brk = sm.tick_reversal(ticks, bars, opts.seconds, opts.brake_sec) if opts.brake_sec > 0 else None
    res = sm.run_scalp(bars, opts, None, None, brk, ticks if tick_exits else None)
    tr = res["trades"]
    pts = [t["points"] for t in tr]
    wins = [p for p in pts if p > 0]
    losses = [-p for p in pts if p <= 0]
    return {"net": round(sum(pts), 2), "gp": round(sum(wins), 2), "gl": round(sum(losses), 2),
            "trades": len(tr), "win": round(100 * len(wins) / len(tr), 1) if tr else 0.0,
            "avg_bars": round(statistics.mean([t["bars"] for t in tr]), 1) if tr else 0.0,
            "reasons": dict(Counter(t["reason"] for t in tr).most_common(3))}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", nargs="*", default=None)
    ap.add_argument("--family", nargs="*", default=None)
    ap.add_argument("--out", default="/tmp/exit_opt.json")
    ap.add_argument("--tick", action="store_true",
                    help="خروج روی تیک ثانیه (مسیر واقعی قیمت داخل کندل) به‌جای سقف/کف و بستهٔ کندل")
    args = ap.parse_args()
    months = args.months or MONTHS
    fams = args.family or FAMILIES
    base = settings()

    data = {}
    for m in months:
        t = load_ticks(m)
        data[m] = (t, sm.build_bars(t, int(base.get("seconds", 120))))
        print(f"[data] {m}: {len(t):,} ticks · {len(data[m][1]):,} bars", flush=True)

    tick = bool(args.tick)
    base_row = {}
    for m in months:
        t, b = data[m]
        base_row[m] = run_config(m, base, {}, t, b, tick)
    rows: list[dict] = []
    for fam in fams:
        for label, patch in family_grid(fam):
            per = {}
            for m in months:
                t, b = data[m]
                per[m] = run_config(m, base, patch, t, b, tick)
            is_net = sum(per[m]["net"] for m in months if m in IS_MONTHS)
            oos_net = sum(per[m]["net"] for m in months if m in OOS_MONTHS)
            row = {
                "family": fam, "label": label, "patch": patch,
                "is": round(is_net, 2), "oos": round(oos_net, 2),
                "total": round(sum(per[m]["net"] for m in months), 2),
                "trades": sum(per[m]["trades"] for m in months),
                "win": round(statistics.mean([per[m]["win"] for m in months]), 1),
                "per_month": {m: per[m]["net"] for m in months},
                "reasons": per[months[-1]]["reasons"],
            }
            gp = sum(per[m]["gp"] for m in months)
            gl = sum(per[m]["gl"] for m in months)
            row["pf"] = round(gp / gl, 3) if gl > 0 else None
            rows.append(row)
            print(json.dumps({k: row[k] for k in ("family", "label", "is", "oos", "total", "trades", "pf")},
                             ensure_ascii=False), flush=True)

    base_agg = {
        "is": round(sum(base_row[m]["net"] for m in months if m in IS_MONTHS), 2),
        "oos": round(sum(base_row[m]["net"] for m in months if m in OOS_MONTHS), 2),
        "total": round(sum(base_row[m]["net"] for m in months), 2),
        "trades": sum(base_row[m]["trades"] for m in months),
        "per_month": {m: base_row[m]["net"] for m in months},
    }
    out = {"months": months, "is": IS_MONTHS, "oos": OOS_MONTHS, "base": base_agg,
           "tick_exits": tick, "rows": rows}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))

    print("\n=== مبنا ===")
    print(json.dumps(base_agg, ensure_ascii=False))
    for fam in fams:
        fam_rows = [r for r in rows if r["family"] == fam]
        best_is = max(fam_rows, key=lambda r: r["is"])
        best_oos = max(fam_rows, key=lambda r: r["oos"])
        best_all = max(fam_rows, key=lambda r: r["total"])
        print(f"\n--- {fam} ---")
        print(f"  بهترین IS:   {best_is['label']:22s} IS={best_is['is']:+9.2f}  OOS={best_is['oos']:+9.2f}  کل={best_is['total']:+9.2f}")
        print(f"  بهترین OOS:  {best_oos['label']:22s} IS={best_oos['is']:+9.2f}  OOS={best_oos['oos']:+9.2f}  کل={best_oos['total']:+9.2f}")
        print(f"  بهترین ۷ماه: {best_all['label']:22s} IS={best_all['is']:+9.2f}  OOS={best_all['oos']:+9.2f}  کل={best_all['total']:+9.2f}")
    print("\n=== مقدار پایدار (بهتر از مبنا در IS و OOS هر دو) ===")
    for fam in fams:
        fam_rows = [r for r in rows if r["family"] == fam]
        gains = [(r, r["is"] - base_agg["is"], r["oos"] - base_agg["oos"]) for r in fam_rows]
        ok = [t for t in gains if t[1] > 0 and t[2] > 0]
        if not ok:
            print(f"  {fam:8s} هیچ مقداری در هر دو نیمه بهتر نیست ⇒ بهینه = خاموش")
            continue
        r, di, do = max(ok, key=lambda t: min(t[1], t[2]))
        print(f"  {fam:8s} {r['label']:16s} IS={r['is']:+8.2f} (Δ{di:+.0f})  "
              f"OOS={r['oos']:+8.2f} (Δ{do:+.0f})  کل={r['total']:+8.2f}  "
              f"[{len(ok)}/{len(fam_rows)} مقدار پایدار]")
    print(f"\nwrote {args.out} ({len(rows)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
