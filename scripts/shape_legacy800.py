"""User's exact simple toolset on raw ticks: MA(800) x MA(2000) cross,
100-tick point gradient, grad-sum over 1000 points averaged over 4.

The user challenged: with these simple tools, PF > 20 in a single day must be
reachable. This script runs the REAL legacy engine (replay_tick_stream,
cross_mode) with exactly those periods and reports per-day PF distributions
(not just monthly means), plus monthly stats.

The grad-sum threshold is the only unwritten number; it is taken from the
fit distribution of |grad-sum| (percentiles), which is data-derived, and
several percentiles are tried. All other settings are the user's stated ones:
ma_period=800, ma_exit_period=2000, direction_lookback_ticks=100,
grad_avg_n=4, grad_sum_points=1000.

Run:
  .venv/bin/python scripts/shape_legacy800.py \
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


smg = _load("shape_ma_gradient", ROOT / "scripts" / "shape_ma_gradient.py")
smt = _load("shape_motor_trading", ROOT / "scripts" / "shape_motor_trading.py")

FIT_MONTHS = ("sep", "oct")


def day_rows(trades):
    """Per-day PF rows from legacy-engine trades (entry_ts, net_usd)."""
    by_day = defaultdict(list)
    for t in trades:
        by_day[int(t["entry_ts"] // 86400)].append(t)
    rows = []
    import datetime

    def net_of(t):
        return t.get("net_usd") if t.get("net_usd") is not None else \
            t.get("gross_usd", 0.0) - t.get("commission_usd", 0.0)

    for dkey, mem in sorted(by_day.items()):
        pnls = [net_of(t) for t in mem]
        gp = sum(p for p in pnls if p > 0)
        gl = -sum(p for p in pnls if p < 0)
        rows.append({
            "day": datetime.datetime.utcfromtimestamp(dkey * 86400).strftime("%Y-%m-%d"),
            "n": len(pnls),
            "win_pct": round(100.0 * sum(1 for p in pnls if p > 0) / len(pnls), 1) if pnls else 0.0,
            "pf": round(gp / gl, 3) if gl > 0 else (999.0 if gp > 0 else 0.0),
            "net": round(sum(pnls), 2),
            "med_hold_sec": int(statistics.median(
                [t["exit_ts"] - t["entry_ts"] for t in mem])) if mem else 0,
        })
    return rows


def month_stats(pnls):
    return smg.pf_stats(pnls)


def run(args) -> dict:
    from trade_mcp.candle_replay import replay_tick_stream

    tick_paths = {}
    for part in args.ticks.split(","):
        lab, p = part.split("=", 1)
        tick_paths[lab.strip()] = p.strip()
    labels_in = [lab for lab, _ in (part.split("=", 1) for part in args.ticks.split(","))]

    # fit percentiles of |grad-sum| with the user's exact parameters
    gs_vals = []
    for lab in FIT_MONTHS:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        gs = smg.grad_sum_series(smg.tick_mids(ticks), ma_period=800, lookback=100,
                                 avg_n=4, sum_points=1000)
        gs_vals += [abs(v) for i, v in enumerate(gs) if v is not None and i % 11 == 0]
        del ticks
    gs_vals.sort()

    def pct(q):
        return gs_vals[min(len(gs_vals) - 1, int(len(gs_vals) * q))]

    thr = {50: pct(0.50), 70: pct(0.70), 85: pct(0.85), 95: pct(0.95)}
    print(f"[thr] |GS| fit percentiles: {thr}", flush=True)

    # fast timescale interpretation: 800 raw MT5 ticks ~ 80 of our 1s ticks
    gsF_vals = []
    for lab in FIT_MONTHS:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        gs = smg.grad_sum_series(smg.tick_mids(ticks), ma_period=80, lookback=10,
                                 avg_n=4, sum_points=100)
        gsF_vals += [abs(v) for i, v in enumerate(gs) if v is not None and i % 11 == 0]
        del ticks
    gsF_vals.sort()
    thrF85 = gsF_vals[int(len(gsF_vals) * 0.85)]
    print(f"[thrF] fast |GS| fit p85 = {thrF85:.4f}", flush=True)

    def cfg(**kw):
        d = dict(cross_mode=True, ma_period=800, ma_exit_period=2000,
                 direction_lookback_ticks=100, cfar_diff_threshold=0.0,
                 commission_round_turn_per_lot=30.0, lot=0.01,
                 usd_per_price_unit_per_lot=100.0)
        d.update(kw)
        return d

    gs_kw = {"grad_avg_n": 4, "grad_sum_points": 1000}
    configs = {
        "plain": cfg(),
        "align": cfg(ma_dir_align_entry=True),
        "gradsum_p85": cfg(**gs_kw, grad_sum_threshold=thr[85]),
        "align+gradsum_p85": cfg(ma_dir_align_entry=True, **gs_kw, grad_sum_threshold=thr[85]),
        "gradsum_p95": cfg(**gs_kw, grad_sum_threshold=thr[95]),
        "plain_800_3000": cfg(ma_exit_period=3000),
        "fast_plain(80/200)": cfg(ma_period=80, ma_exit_period=200, direction_lookback_ticks=10),
        "fast_align": cfg(ma_period=80, ma_exit_period=200, direction_lookback_ticks=10,
                          ma_dir_align_entry=True),
        "fast_align+gradsum": cfg(ma_period=80, ma_exit_period=200, direction_lookback_ticks=10,
                                  ma_dir_align_entry=True, grad_avg_n=4, grad_sum_points=100,
                                  grad_sum_threshold=thrF85),
        "align+gradsum+child": cfg(ma_dir_align_entry=True, **gs_kw, grad_sum_threshold=thr[85],
                                   child_trade_on=True, child_profit_ticks=1800,
                                   child_profit_usd=3.0),
        "align+gradsum+diff+child": cfg(ma_dir_align_entry=True, **gs_kw, grad_sum_threshold=thr[85],
                                        ma_diff_min=3.0, child_trade_on=True,
                                        child_profit_ticks=1800, child_profit_usd=3.0),
    }
    results = {}
    for lab in labels_in:
        ticks = pickle.loads(Path(tick_paths[lab]).read_bytes())
        results[lab] = {}
        for cname, extra in configs.items():
            r = replay_tick_stream(ticks, **extra)
            trades = r.get("trades") or []
            def _net(t):
                return (t.get("net_usd") if t.get("net_usd") is not None
                        else t.get("gross_usd", 0.0) - t.get("commission_usd", 0.0))
            pnls = [_net(t) for t in trades]
            # children counted in the day/month PF (user's PF included them)
            child_trades = r.get("child_trades") or []
            pnls += [_net(t) for t in child_trades]
            trades = trades + child_trades
            drows = day_rows(trades)
            finite = [r2 for r2 in drows if r2["n"] >= 3]
            best = max(finite, key=lambda r2: r2["pf"]) if finite else None
            results[lab][cname] = {
                **month_stats(pnls),
                "best_day": best,
                "days_pf20": sum(1 for r2 in finite if r2["pf"] > 20),
                "days_pf3": sum(1 for r2 in finite if r2["pf"] >= 3),
                "all_win_days": sum(1 for r2 in finite if r2["pf"] >= 999.0),
                "all_win_days_n2": sum(1 for r2 in drows if r2["n"] >= 2 and r2["pf"] >= 999.0),
                "n_days": len(finite),
            }
            print(f"[{lab}] {cname}: PF={results[lab][cname]['pf']} n={len(pnls)} "
                  f"best_day={best}", flush=True)
        del ticks

    summary = {"months": labels_in, "thresholds": {str(k): v for k, v in thr.items()},
               "threshold_fast_p85": thrF85,
               "results": results}
    Path(args.out_json).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    return summary


def write_markdown(summary: dict, path: str) -> None:
    L = []
    L.append("# ابزار سادهٔ کاربر روی تیک خام: MA(800)×MA(2000)، گرادیان ۱۰۰تیکی، جمع گرادیان ۱۰۰۰/۴")
    L.append("")
    L.append("تنظیمات دقیق کاربر با موتور واقعی (`replay_tick_stream`, cross_mode) روی تیک‌های یک‌ثانیه‌ای اجرا شد: "
             "MA سریع ۸۰۰ تیک، MA کند ۲۰۰۰ تیک، گرادیان نقطه‌ای ۱۰۰ تیک، جمع متوسط گرادیان روی ۱۰۰۰ نقطه با میانگیری ۴. "
             "تنها عددِ نوشته‌نشده آستانهٔ دروازهٔ گرادیان است که از توزیع فیت (سپتامبر+اکتبر) گرفته شده. معیار اصلی، PF روزانه است (ادعای کاربر: PF بالای ۲۰ در یک روز).")
    L.append("")
    L.append(f"آستانه‌های فیت |جمع گرادیان|: صدک ۵۰ = {summary['thresholds']['50']:.4f}، ۷۰ = {summary['thresholds']['70']:.4f}، "
             f"۸۵ = {summary['thresholds']['85']:.4f}، ۹۵ = {summary['thresholds']['95']:.4f}.")
    L.append("")
    L.append("## نتیجهٔ ماهانه و بهترین روز هر پیکربندی")
    L.append("")
    L.append("| ماه | پیکربندی | n | وین٪ | PF ماه | خالص$ | بهترین روز (تاریخ، n، وین٪، PF، خالص$) | روزهای PF>۲۰ |")
    L.append("|---|---|---|---|---|---|---|---|")
    for lab in summary["months"]:
        for cname, r in summary["results"][lab].items():
            b = r.get("best_day")
            btxt = f"{b['day']} n{b['n']} {b['win_pct']:.0f}% PF{b['pf']:.1f} ${b['net']:+.0f}" if b else "—"
            L.append(f"| {lab} | {cname} | {r['n']} | {r['win_pct']:.1f} | {r['pf']:.3f} | {r['net']:+.0f} | {btxt} | {r['days_pf20']} |")
    L.append("")
    L.append("## فرض‌ها")
    L.append("")
    L.append("- تیک‌ها یک‌ثانیه‌ای‌اند (MA800 یعنی ۸۰۰ ثانیه)؛ اگر جریان اصلی کاربر تیک‌های خامِ چندتایی در ثانیه بوده، دوره‌ها از نظر زمانی کوتاه‌تر می‌شوند — همان تنظیمات عیناً روی نمونهٔ ۱۰تیکی هم قابل اجراست.")
    L.append("- هزینهٔ هر معامله ۰٫۳۰ دلار به‌ازای لات ۰٫۰۱ (کمیسیون موتور ۳۰ به‌ازای هر لات واحد).")
    L.append("")
    Path(path).write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[write] {path}", flush=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", required=True, help="lab=path pairs")
    ap.add_argument("--out-json", default="/tmp/shape_legacy800.json")
    ap.add_argument("--out-md", default="docs/shape-legacy800.md")
    args = ap.parse_args(argv)
    summary = run(args)
    if args.out_md:
        write_markdown(summary, args.out_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
