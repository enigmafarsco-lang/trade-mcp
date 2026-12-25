"""User CFAR presets (vc-jooon4 / vc-jooon35) on OUR Dukascopy 1s data, Sep-Dec.

The user corrected: these settings are not for two specific days — every
month has trend days. Run them on our own data.

Two semantics are run side by side, because they differ:

A) LITERAL (repo engine): replay_tick_stream cross_mode exactly as the
   studio snapshot in this repo feeds it (see shape_user_cfar.py).
   Both grad-sum gates use direction_lookback_ticks (=4).

B) PER-CHART LOOKBACK (user's local studio version, from his saved JSONs):
   the grad-sum on MA4 uses its own saved lookback (grad4_lookback: 20 in
   vc-jooon4, 100 in vc-jooon35) instead of 4. Everything else is identical
   cross mechanics: entry at MA1/MA2 cross tick with direction = sign of
   MA1 gradient (lookback 4), exit at opposite cross, align checkbox on
   MA gradients ( MA1 lb4 vs MA2 lb ma_exit_grad_lookback=200).

A-scale finding (Sep, measured): on Dukascopy ticks the MA850 grad-sum
(lookback 4) never exceeds ~294 in absolute value and its acc-move never
reaches the literal 1300 threshold, and the MA20 grad-sum (lookback 4)
never reaches 250/1500 except ~0.06% of samples for 250. With the saved
per-chart lookbacks the same series reach 1809 (MA20 lb20) / 8328 (MA20
lb100), which is the scale the thresholds were calibrated on (Alpari
ticks in the user's studio, whose GS chart axis reaches ±684).

Run:
  .venv/bin/python scripts/shape_user_cfar_months.py \
    --ticks sep=/tmp/sep_ticks.pkl,oct=/tmp/2026-10-ticks.pkl,nov=/tmp/2026-11-ticks.pkl,dec=/tmp/2026-12-ticks.pkl
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import pickle
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


suc = _load("shape_user_cfar_m", ROOT / "scripts" / "shape_user_cfar.py")
smg = _load("shape_ma_gradient_m", ROOT / "scripts" / "shape_ma_gradient.py")

PRESETS = {
    "vc4": "presets/cfar-user/vc-jooon4-userday-sep18_nov06.json",
    "vc35": "presets/cfar-user/vc-jooon35.json",
}


def load_month_ticks(path: str):
    rows = pickle.loads(Path(path).read_bytes())
    if rows and hasattr(rows[0], "bid"):
        return [(float(t.ts), float(t.bid), float(t.ask)) for t in rows]
    return [(float(r[0]), float(r[1]), float(r[2])) for r in rows]


def pf_stats(pnls):
    pnls = [float(p) for p in pnls]
    gp = sum(p for p in pnls if p > 0)
    gl = -sum(p for p in pnls if p < 0)
    return {
        "n": len(pnls),
        "win_pct": round(100.0 * sum(1 for p in pnls if p > 0) / len(pnls), 1) if pnls else 0.0,
        "pf": round(gp / gl, 3) if gl > 0 else ("infinite" if gp > 0 else 0.0),
        "net": round(sum(pnls), 2),
    }


def day_rows(trades):
    by = defaultdict(list)
    for t in trades:
        by[int(float(t["entry_ts"]) // 86400)].append(t)
    rows = []
    for dkey, mem in sorted(by.items()):
        pnls = [float(t["net_usd"]) for t in mem]
        s = pf_stats(pnls)
        rows.append({
            "day": datetime.fromtimestamp(dkey * 86400, tz=timezone.utc).strftime("%Y-%m-%d"),
            **s,
        })
    return rows


def acc_move_series(gs):
    """Engine acc semantics: |GS - GS at last turning point|."""
    out = [None] * len(gs)
    ref = None
    refd = 0
    prev = None
    for i, v in enumerate(gs):
        if v is None:
            continue
        if prev is not None and v != prev:
            d = 1 if v > prev else -1
            if refd != 0 and d != refd:
                ref = prev
            refd = d
        if ref is None:
            ref = v
        out[i] = abs(v - ref)
        prev = v
    return out


def simulate_perchart(ticks, cfar: dict, gs4_lb_override=None, exit_on_xflip=False, entry_by_cross=False):
    """Cross mechanics of the CFAR tab with per-chart GS lookbacks.

    Entry: MA1/MA2 cross tick; direction = sign of MA1 gradient
    (direction_lookback_ticks). Gates at the cross tick: align/oppose
    (MA2 gradient over ma_exit_grad_lookback), GS1 acc-move (lookback =
    direction_lookback_ticks), GS4 absolute (lookback = grad4_lookback,
    the saved per-chart value the repo engine ignores).
    Exit: opposite cross (or data end).
    """
    mids = [(b + a) / 2.0 for _ts, b, a in ticks]
    n = len(mids)
    ma_fast_p = int(cfar.get("ma_period") or 20)
    ma_slow_p = int(cfar.get("ma_exit_period") or ma_fast_p)
    dir_lb = int(cfar.get("direction_lookback_ticks") or 4)
    x_lb = int(cfar.get("ma_exit_grad_lookback") or dir_lb)
    lot = float(cfar.get("lot", 0.01))
    usd = float(cfar.get("usd_per_price_unit_per_lot", 100.0))
    comm = float(cfar.get("commission_round_turn_per_lot", 0.0)) * lot

    pref = smg.prefix_of(mids)
    ma_fast = smg.ma_array(pref, ma_fast_p, n)
    ma_slow = smg.ma_array(pref, ma_slow_p, n)

    gs1_move = None
    if cfar.get("grad_sum_threshold") is not None:
        gs1 = smg.grad_sum_series(mids, ma_period=ma_fast_p, lookback=dir_lb,
                                  avg_n=int(cfar.get("grad_avg_n") or 4),
                                  sum_points=int(cfar.get("grad_sum_points") or 1000))
        gs1_move = acc_move_series(gs1) if cfar.get("grad_sum_acc_on") else [
            (abs(v) if v is not None else None) for v in gs1]
        del gs1
    gs4 = None
    if cfar.get("grad4_threshold") is not None:
        g4_lb = int(gs4_lb_override or cfar.get("grad4_lookback") or dir_lb)
        gs4 = smg.grad_sum_series(mids, ma_period=int(cfar.get("ma4_period") or 20),
                                  lookback=g4_lb,
                                  avg_n=int(cfar.get("grad4_avg_n") or 4),
                                  sum_points=int(cfar.get("grad4_sum_points") or 1000))

    funnel = {"crosses": 0, "blocked_align": 0, "blocked_gs1": 0, "blocked_gs4": 0, "entered": 0}
    trades = []
    open_pos = None
    side = None
    entry_price = 0.0
    last_sign = 0

    def close(i, reason):
        nonlocal open_pos, side
        ts, b, a = ticks[i]
        xp = b if side == "buy" else a
        move = (xp - entry_price) * (1 if side == "buy" else -1)
        ets, eb, ea = ticks[open_pos]
        trades.append({
            "entry_ts": ets, "exit_ts": ts, "side": side,
            "entry": entry_price, "exit": xp, "reason": reason,
            "net_usd": round(move * usd * lot - comm, 4),
            "entry_pos": open_pos,
        })
        open_pos = None
        side = None

    for i in range(n):
        mf, ms = ma_fast[i], ma_slow[i]
        if exit_on_xflip and open_pos is not None and ms is not None and i >= x_lb and ma_slow[i - x_lb] is not None:
            gx_now = ms - ma_slow[i - x_lb]
            if gx_now != 0 and ((side == "buy" and gx_now < 0) or (side == "sell" and gx_now > 0)):
                close(i, "ma2_grad_flip")
        if mf is None or ms is None:
            continue
        d = mf - ms
        if d == 0:
            continue
        s = 1 if d > 0 else -1
        if last_sign == 0:
            last_sign = s
            continue
        if s == last_sign:
            continue
        # cross tick
        funnel["crosses"] += 1
        if open_pos is not None:
            close(i, "ma_cross")
        last_sign = s
        if i < dir_lb or ma_fast[i - dir_lb] is None:
            continue
        g1 = mf - ma_fast[i - dir_lb]
        if g1 == 0:
            continue
        gx = None
        if i >= x_lb and ma_slow[i - x_lb] is not None:
            gx = ms - ma_slow[i - x_lb]
        if cfar.get("ma_dir_align_entry") and (gx is None or gx == 0 or (g1 > 0) != (gx > 0)):
            funnel["blocked_align"] += 1
            continue
        if cfar.get("ma_dir_oppose_entry") and (gx is None or gx == 0 or (g1 > 0) == (gx > 0)):
            funnel["blocked_align"] += 1
            continue
        if gs1_move is not None:
            mv = gs1_move[i]
            if mv is None or mv < float(cfar["grad_sum_threshold"]):
                funnel["blocked_gs1"] += 1
                continue
        if gs4 is not None:
            v4 = gs4[i]
            if v4 is None or abs(v4) < float(cfar["grad4_threshold"]):
                funnel["blocked_gs4"] += 1
                continue
        side = ("buy" if s > 0 else "sell") if entry_by_cross else ("buy" if g1 > 0 else "sell")
        ts, b, a = ticks[i]
        entry_price = a if side == "buy" else b
        open_pos = i
        funnel["entered"] += 1
    if open_pos is not None:
        close(n - 1, "data_end")
    return trades, funnel


def literal_run(ticks_as_tickobjs, cfar):
    from trade_mcp.candle_replay import Tick, replay_tick_stream

    tobjs = [Tick(ts, b, a) for ts, b, a in ticks_as_tickobjs]
    r = replay_tick_stream(tobjs, **suc.engine_kwargs(cfar))
    return r.get("trades") or []


def summarize_month(trades):
    pnls = [float(t["net_usd"]) for t in trades]
    drows = day_rows(trades)
    finite = [r for r in drows if r["n"] >= 2]
    best = max(finite, key=lambda r: (r["pf"] == "infinite", r["pf"] if r["pf"] != "infinite" else 1e9), default=None)
    # best finite-PF day with n>=3 for honesty alongside all-win days
    cand = [r for r in drows if r["n"] >= 3 and r["pf"] != "infinite"]
    best_finite = max(cand, key=lambda r: r["pf"]) if cand else None
    allwin = [r for r in drows if r["pf"] == "infinite"]
    return {
        **pf_stats(pnls),
        "days_with_trades": len(drows),
        "days_pf3": sum(1 for r in drows if r["pf"] == "infinite" or (isinstance(r["pf"], (int, float)) and r["pf"] >= 3)),
        "all_win_days": allwin,
        "best_day_n2plus": best,
        "best_finite_day_n3plus": best_finite,
        "day_rows": drows,
    }


def run(args) -> dict:
    month_paths = {}
    for part in args.ticks.split(","):
        lab, p = part.split("=", 1)
        month_paths[lab.strip()] = p.strip()
    results = {}
    for pname, ppath in PRESETS.items():
        cfar = suc.load_cfar_settings(ROOT / ppath)
        results[pname] = {"settings": ppath, "months": {}}
        for lab, tpath in month_paths.items():
            ticks = load_month_ticks(tpath)
            lit = literal_run(ticks, cfar)
            per, funnel = simulate_perchart(ticks, cfar)
            results[pname]["months"][lab] = {
                "literal_engine": summarize_month(lit),
                "perchart_lookback": summarize_month(per),
                "funnel_perchart": funnel,
                "n_ticks": len(ticks),
            }
            print(f"[{pname}][{lab}] literal n={len(lit)} PF={results[pname]['months'][lab]['literal_engine']['pf']} | "
                  f"perchart n={len(per)} PF={results[pname]['months'][lab]['perchart_lookback']['pf']} "
                  f"win={results[pname]['months'][lab]['perchart_lookback']['win_pct']}% "
                  f"net={results[pname]['months'][lab]['perchart_lookback']['net']:+.2f} funnel={funnel}", flush=True)
            del ticks, lit, per
    out = {"months": list(month_paths), "results": results}
    Path(args.out_json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return out


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# اجرای ستینگ‌های CFAR کاربر روی دادهٔ خودمان (سپتامبر تا دسامبر، تیک یک‌ثانیه‌ای Dukascopy)")
    L.append("")
    L.append("دو تفسیر کنار هم: **لفظی** = موتور ریپو (`replay_tick_stream` کراس + گیت‌ها با نگاه‌بک ۴ برای هر دو جمع گرادیان)؛ "
             "**نگاه‌بک جدا** = نسخهٔ محلی کاربر که نگاه‌بک گرادیان MA4 از خود ستینگ خوانده می‌شود (vc4: ‏۲۰، vc35: ‏۱۰۰) و بقیه مکانیک کراس یکی است. "
             "ستینگ‌ها مخصوص دو روز نیستند؛ همهٔ ماه روی روزهای روندی اجرا شدند.")
    L.append("")
    L.append("| ستینگ | ماه | تفسیر | n | وین٪ | PF | خالص$ | روزهای PF≥۳ | روزهای همه‌برد | بهترین روز محدود (n≥۳) |")
    L.append("|---|---|---|---|---|---|---|---|---|---|")
    for pname, pres in summary["results"].items():
        for lab, mr in pres["months"].items():
            for mode in ("literal_engine", "perchart_lookback"):
                r = mr[mode]
                aw = ",".join(f"{d['day']}(n{d['n']})" for d in r["all_win_days"]) or "—"
                bf = r["best_finite_day_n3plus"]
                bft = f"{bf['day']} PF{bf['pf']} n{bf['n']}" if bf else "—"
                L.append(f"| {pname} | {lab} | {mode} | {r['n']} | {r['win_pct']} | {r['pf']} | {r['net']:+.0f} | {r['days_pf3']} | {aw} | {bft} |")
    L.append("")
    L.append("## فانل گیت‌ها (نسخهٔ نگاه‌بک جدا)")
    L.append("")
    for pname, pres in summary["results"].items():
        for lab, mr in pres["months"].items():
            L.append(f"- {pname}/{lab}: {mr['funnel_perchart']}")
    L.append("")
    L.append("## نکتهٔ مقیاس")
    L.append("")
    L.append("روی دادهٔ Dukascopy (هر دو مقیاس خام و یک‌ثانیه‌ایِ سپتامبر اندازه‌گیری شد) سقف |جمع گرادیان MA850 با نگاه‌بک ۴| ‏~۲۹۴ و حرکت acc آن هیچ‌وقت به آستانهٔ لفظی ۱۳۰۰ نمی‌رسد؛ "
             "جمع گرادیان MA20 با نگاه‌بک ۴ هم از ۲۵۰ فقط در ~۰٫۰۶٪ نمونه‌ها می‌گذرد. با نگاه‌بک‌های ذخیره‌شدهٔ خود ستینگ (MA20 با نگاه‌بک ۲۰/۱۰۰) همین سری‌ها به ۱۸۰۹/۸۳۲۸ می‌رسند — یعنی آستانه‌ها روی مقیاس تیک‌های Alpariِ استودیوی کاربر تنظیم شده‌اند (محور نمودار GS4 در عکس‌ها ±۶۸۴ است). تفاوت تفسیرها را باید در همین مقیاس دید، نه به‌عنوان «ستینگ بد است».")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", required=True, help="lab=path pairs")
    ap.add_argument("--out-json", default="/tmp/shape_user_cfar_months.json")
    ap.add_argument("--out-md", default="docs/shape-user-cfar-months.md")
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
