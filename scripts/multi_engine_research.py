"""Multi-engine (multi-MA / multi-CFAR) research harness — read-only, ORDERS=0.

Why this exists
---------------
One MA pair and one CFAR cannot cover every market shape. This script builds
several *engines* on top of the existing tick-stream mechanics (no engine
code is changed):

* several MA charts at once (20/60/120/180/300/600/900/1200/1800 ticks),
* several CFAR settings at once (window/guard/alpha), with pairwise
  relations (correlation of ``mid - CFAR`` deviations, sign agreement),
* a causal regime classifier sampled every 60 ticks from trailing features
  only (multi-horizon returns, MA-stack spread/alignment, efficiency):
  UP_SLOW / UP_FAST / UP_JUMP, DOWN_SLOW / DOWN_FAST / DOWN_JUMP, RANGE,
  OTHER. RANGE is the no-trade zone,
* starter engines per regime family (cross engines with different MA pairs,
  gradient gates and «جمع متوسط گرادیان» gates — including the
  average-gradient-over-1000-ticks gate — plus CFAR-band engines) and
  finisher variants (opposite cross, |MA2-MA1| shrink exit, gradient-flip
  exit after N ticks with re-entry, MA3×MA1 cross exit, fixed USD stop).

Every engine is reported unfiltered and *routed* (only trades whose entry
regime is in the engine's allowed set), per month, with trades / win% /
PF / gross profit (سود کلی) / gross loss (ضرر) / net (سود خالص), hold time,
exit reasons and best-PF days. The routed union is the research portfolio;
note engines may overlap in time, so the union is indicative, not a
capital allocation.

Usage (tick pickles are lists of trade_mcp.candle_replay.Tick):

    python3 scripts/multi_engine_research.py \
        --ticks oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl \
        --out-json /tmp/multi_engine.json --out-md docs/multi-engine-results.md

No MT5, no orders, no writes outside the requested output files.
"""
from __future__ import annotations

import argparse
import bisect
import concurrent.futures as cf
import datetime as _dt
import gc
import json
import math
import multiprocessing as mp
import pickle
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.candle_replay import (  # noqa: E402
    Tick,
    _summary,
    _tick_stream_kwargs,
    compute_cfar_thresholds,
    replay_tick_stream,
)

LOT = 0.01
CONTRACT = 100.0
MA_PERIODS = (20, 60, 120, 180, 300, 600, 900, 1200, 1800)
CFAR_RELATION_SETTINGS = ((50, 5, 3.0), (300, 30, 2.0), (900, 60, 2.0), (1800, 120, 2.5))
SAMPLE_STEP = 60

# --------------------------------------------------------------------------
# Regime classification (causal: features at tick i use only ticks <= i)
# --------------------------------------------------------------------------

def classify(f: dict) -> str:
    """Map trailing features (in $) to a regime label.

    Thresholds were calibrated on the Oct/Nov 2026 Dukascopy distributions:
    |r900| p25/p50/p75 ≈ 1.5/3.2/6, |r3600| p25 ≈ 3, stack(20-1800) p75 ≈ 2.4,
    eff900 p50/p90 ≈ 0.033/0.081 (1-second gold is very path-noisy).
    """
    r60, r300, r900, r1800, r3600 = f["r60"], f["r300"], f["r900"], f["r1800"], f["r3600"]
    stack, eff = f["stack"], f["eff900"]
    if abs(r900) < 1.2 and abs(r3600) < 2.5 and abs(stack) < 1.2:
        return "RANGE"
    if r60 >= 1.5 and r300 >= 2.0:
        return "UP_JUMP"
    if r60 <= -1.5 and r300 <= -2.0:
        return "DOWN_JUMP"
    if r900 >= 3.5 and stack >= 1.0 and r300 > 0:
        return "UP_FAST"
    if r900 <= -3.5 and stack <= -1.0 and r300 < 0:
        return "DOWN_FAST"
    if r3600 >= 4.0 and r1800 >= 1.5 and eff >= 0.025:
        return "UP_SLOW"
    if r3600 <= -4.0 and r1800 <= -1.5 and eff >= 0.025:
        return "DOWN_SLOW"
    return "OTHER"


def _prefix(mids: list[float]) -> tuple[list[float], list[float]]:
    pre = [0.0]
    for m in mids:
        pre.append(pre[-1] + m)
    apre = [0.0]
    for i in range(1, len(mids)):
        apre.append(apre[-1] + abs(mids[i] - mids[i - 1]))
    apre.append(apre[-1])
    return pre, apre


def regime_series(mids: list[float], pre: list[float], apre: list[float],
                  step: int = SAMPLE_STEP) -> tuple[list[int], list[str]]:
    """Sampled (index, label) pairs; the label at sample i is causal."""
    def ma(i: int, p: int) -> float:
        return (pre[i + 1] - pre[i + 1 - p]) / p

    idxs: list[int] = []
    labels: list[str] = []
    for i in range(3600, len(mids), step):
        path900 = apre[i] - apre[i - 900]
        f = {
            "r60": mids[i] - mids[i - 60],
            "r300": mids[i] - mids[i - 300],
            "r900": mids[i] - mids[i - 900],
            "r1800": mids[i] - mids[i - 1800],
            "r3600": mids[i] - mids[i - 3600],
            "stack": ma(i, 20) - ma(i, 1800),
            "eff900": abs(mids[i] - mids[i - 900]) / path900 if path900 > 0 else 0.0,
        }
        idxs.append(i)
        labels.append(classify(f))
    return idxs, labels


def label_at(idxs: list[int], labels: list[str], pos: int) -> str:
    j = bisect.bisect_right(idxs, pos) - 1
    return labels[j] if j >= 0 else "OTHER"


# --------------------------------------------------------------------------
# Engines: settings-shaped dicts (same schema the UI presets use)
# --------------------------------------------------------------------------

def _base(**over) -> dict:
    s: dict = {
        "lot": LOT,
        "usd_per_price_unit_per_lot": CONTRACT,
        "commission_round_turn_per_lot": 0.0,
        "cfar_window": 50,
        "cfar_guard": 5,
        "cfar_alpha": 3.0,
        "stop_loss_usd": None,
    }
    s.update(over)
    return s


def cross_engine(name: str, allowed: list[str], starter: str, finisher: str, **kw) -> dict:
    kw.setdefault("cfar_diff_threshold", 0)
    kw.setdefault("cross_mode", True)
    return {"name": name, "kind": "cross", "allowed": allowed,
            "starter": starter, "finisher": finisher, "settings": _base(**kw)}


def band_engine(name: str, allowed: list[str], starter: str, finisher: str, **kw) -> dict:
    kw.setdefault("cross_mode", False)
    return {"name": name, "kind": "cfar_band", "allowed": allowed,
            "starter": starter, "finisher": finisher, "settings": _base(**kw)}


ENGINES: list[dict] = [
    cross_engine(
        "slow_balanced", ["UP_SLOW", "DOWN_SLOW", "UP_FAST", "DOWN_FAST"],
        "MA180×MA1200 cross, |MA1 grad|∈(1.5,5) over 180, |MA2-MA1|>1.5, MA2-grad align (900)",
        "opposite cross + $15 stop",
        ma_period=180, ma_exit_period=1200, direction_lookback_ticks=180,
        ma_exit_grad_lookback=900, ma_grad_min=1.5, ma_grad_max=5.0,
        ma_diff_min=1.5, ma_dir_align_entry=True, stop_loss_usd=15,
    ),
    cross_engine(
        "grad1000_slow", ["UP_SLOW", "DOWN_SLOW"],
        "MA120×MA1800 cross, «جمع متوسط گرادیان» avg=1000 sum=300 thr=450 (≈p90), |MA2-MA1|>1.5, align",
        "opposite cross + $12 stop",
        ma_period=120, ma_exit_period=1800, direction_lookback_ticks=180,
        ma_exit_grad_lookback=900, grad_avg_n=1000, grad_sum_points=300,
        grad_sum_threshold=450, ma_diff_min=1.5, ma_dir_align_entry=True,
        stop_loss_usd=12,
    ),
    cross_engine(
        "grad1000_burst60", ["UP_SLOW", "DOWN_SLOW", "UP_FAST", "DOWN_FAST"],
        "MA120×MA1800 cross, «جمع متوسط گرادیان» avg=1000 sum=60 thr=115 (≈p95), |MA2-MA1|>1.5, align",
        "opposite cross + $12 stop",
        ma_period=120, ma_exit_period=1800, direction_lookback_ticks=180,
        ma_exit_grad_lookback=900, grad_avg_n=1000, grad_sum_points=60,
        grad_sum_threshold=115, ma_diff_min=1.5, ma_dir_align_entry=True,
        stop_loss_usd=12,
    ),
    cross_engine(
        "gradsum260", ["UP_SLOW", "DOWN_SLOW", "UP_FAST", "DOWN_FAST", "UP_JUMP", "DOWN_JUMP"],
        "MA120×MA1800 cross, «جمع متوسط گرادیان» avg=60 sum=60 thr=260, align",
        "opposite cross + $8 stop",
        ma_period=120, ma_exit_period=1800, direction_lookback_ticks=180,
        ma_exit_grad_lookback=900, grad_avg_n=60, grad_sum_points=60,
        grad_sum_threshold=260, ma_dir_align_entry=True, stop_loss_usd=8,
    ),
    cross_engine(
        "fast_trend", ["UP_FAST", "DOWN_FAST"],
        "MA60×MA600 cross, grad(120) min 1.0, |MA2-MA1|>1.0 گرادیان MA2 (600) هم‌جهت",
        "diff-exit |MA2-MA1|<0.8 + $12 stop",
        ma_period=60, ma_exit_period=600, direction_lookback_ticks=120,
        ma_exit_grad_lookback=600, ma_grad_min=1.0, ma_diff_min=1.0,
        ma_diff_exit_min=0.8, ma_dir_align_entry=True, stop_loss_usd=12,
    ),
    cross_engine(
        "jump_momentum", ["UP_JUMP", "DOWN_JUMP"],
        "MA60×MA300 cross, grad(90) min 1.2, |MA2-MA1|>0.8",
        "برگشت گرادیان MA1 بعد از 20 تیک + $8 stop",
        ma_period=60, ma_exit_period=300, direction_lookback_ticks=90,
        ma_exit_grad_lookback=450, ma_grad_min=1.2, ma_diff_min=0.8,
        ma_grad_flip_ticks=20, stop_loss_usd=8,
    ),
    cross_engine(
        "ma3_finish", ["UP_SLOW", "DOWN_SLOW", "UP_FAST", "DOWN_FAST"],
        "MA120×MA900 cross, grad(120), |MA2-MA1|>1.0, align (600), MA3=600",
        "تقاطع MA3 با MA1 بعد از 300 تیک + $12 stop",
        ma_period=120, ma_exit_period=900, direction_lookback_ticks=120,
        ma_exit_grad_lookback=600, ma_diff_min=1.0, ma_dir_align_entry=True,
        ma3_period=600, ma3_ma1_exit_on=True, ma3_ma1_exit_k=300, stop_loss_usd=12,
    ),
    cross_engine(
        "flip_reentry", ["UP_FAST", "DOWN_FAST", "UP_JUMP", "DOWN_JUMP"],
        "MA60×MA600 cross, grad(90), |MA1 grad|>0.8, align با گرادیان MA2 روی 450 تیک",
        "برگشت گرادیان بعد از 45 تیک؛ شروع دوباره بعد از 120 تیک اگر سودده بسته شد + $10 stop",
        ma_period=60, ma_exit_period=600, direction_lookback_ticks=90,
        ma_exit_grad_lookback=450, ma_grad_min=0.8, ma_dir_align_entry=True,
        ma_grad_flip_ticks=45, ma_grad_flip_reentry_on=True,
        ma_grad_flip_reentry_points=120, stop_loss_usd=10,
    ),
    band_engine(
        "cfar600_trend", ["UP_FAST", "DOWN_FAST", "UP_SLOW", "DOWN_SLOW"],
        "CFAR(600,30,α=0.2) روی MA180: |MA−CFAR|>=3.0، شیب MA180 روی 120 تیک حداقل 2.5، هم‌جهتی با گرادیان MA600 روی 300 تیک",
        "عبور از خط CFAR / |diff|<1.0 / برگشت شیب MA (ma_flip)",
        cfar_diff_threshold=3.0, cfar_exit_diff_threshold=1.0,
        cfar_window=600, cfar_guard=30, cfar_alpha=0.2,
        direction_lookback_ticks=120, cfar_confirm_ticks=1, slope_mode="ma",
        signal_source="ma", ma_period=180, ma_exit_period=600,
        ma_exit_grad_lookback=300, ma_grad_min=2.5, ma_dir_align_entry=True,
    ),
    band_engine(
        "cfar300_fast", ["UP_FAST", "DOWN_FAST"],
        "CFAR(300,30,α=0.5) روی MA60: |MA−CFAR|>=3.0، شیب MA60 روی 90 تیک حداقل 2.0، confirm 3 تیک، هم‌جهتی با MA300 روی 450 تیک",
        "عبور از خط / |diff|<1.2 / ma_flip + استاپ 10$",
        cfar_diff_threshold=3.0, cfar_exit_diff_threshold=1.2,
        cfar_window=300, cfar_guard=30, cfar_alpha=0.5,
        direction_lookback_ticks=90, cfar_confirm_ticks=3, slope_mode="ma",
        signal_source="ma", ma_period=60, ma_exit_period=300,
        ma_exit_grad_lookback=450, ma_grad_min=2.0, ma_dir_align_entry=True,
        stop_loss_usd=10,
    ),
    band_engine(
        "cfar120_jump", ["UP_JUMP", "DOWN_JUMP"],
        "CFAR(120,10,α=0.5) روی MA20: |MA−CFAR|>=2.5، شیب MA20 روی 30 تیک حداقل 1.5، confirm 3 تیک",
        "عبور از خط / |diff|<1.0 / ma_flip + استاپ 8$",
        cfar_diff_threshold=2.5, cfar_exit_diff_threshold=1.0,
        cfar_window=120, cfar_guard=10, cfar_alpha=0.5,
        direction_lookback_ticks=30, cfar_confirm_ticks=3, slope_mode="ma",
        signal_source="ma", ma_period=20, ma_exit_period=180,
        ma_exit_grad_lookback=150, ma_grad_min=1.5, stop_loss_usd=8,
    ),
]


def engine_kwargs(eng: dict, thresholds: list | None = None) -> dict:
    kw = _tick_stream_kwargs(eng["settings"])
    if eng["kind"] == "cfar_band" and thresholds is not None:
        kw["cfar_thresholds"] = thresholds
    return kw


def run_engine_on_ticks(eng: dict, ticks: list[Tick],
                        thresholds: list | None = None) -> list[dict]:
    return replay_tick_stream(ticks, **engine_kwargs(eng, thresholds))["trades"]


# --------------------------------------------------------------------------
# Stats helpers
# --------------------------------------------------------------------------

def _day(ts: float) -> str:
    return _dt.datetime.fromtimestamp(float(ts), tz=_dt.timezone.utc).strftime("%Y-%m-%d")


def _median_hold(trades: list[dict]) -> int:
    if not trades:
        return 0
    hs = sorted(float(t["exit_ts"]) - float(t["entry_ts"]) for t in trades)
    return int(hs[len(hs) // 2])


def summarize(trades: list[dict]) -> dict:
    s = _summary(trades)
    return {
        "n": s["trades"], "win_pct": s["win_rate_pct"], "pf": s["profit_factor"],
        "gw": s["gross_profit_usd"], "gl": s["gross_loss_usd"], "net": s["net_usd"],
        "wins": s["wins"], "losses": s["losses"],
    }


def best_pf_days(eng_name: str, month: str, trades: list[dict], top: int = 5) -> list[dict]:
    by_day: dict[str, list[dict]] = {}
    for t in trades:
        by_day.setdefault(_day(t["entry_ts"]), []).append(t)
    rows = []
    for d, ts_ in by_day.items():
        if len(ts_) < 3:
            continue
        s = summarize(ts_)
        if s["gl"] > 0 and s["gw"] > 0:
            rows.append({"engine": eng_name, "month": month, "day": d, **s,
                         "pf": round(s["gw"] / s["gl"], 3)})
    rows.sort(key=lambda r: (r["pf"], r["net"]), reverse=True)
    return rows[:top]


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return round(sxy / math.sqrt(sxx * syy), 4)


# --------------------------------------------------------------------------
# Worker plumbing (ticks/thresholds/labels shared via fork globals)
# --------------------------------------------------------------------------

G_TICKS: dict[str, list[Tick]] = {}
G_LABELS: dict[str, tuple[list[int], list[str]]] = {}
G_THRESHOLDS: dict[tuple[str, tuple], list] = {}


def _band_setting(eng: dict) -> tuple:
    st = eng["settings"]
    return (int(st["cfar_window"]), int(st["cfar_guard"]), float(st["cfar_alpha"]))


def _task(item: tuple[int, str]) -> dict:
    ei, month = item
    eng = ENGINES[ei]
    ticks = G_TICKS[month]
    thr = None
    if eng["kind"] == "cfar_band":
        thr = G_THRESHOLDS[(month, _band_setting(eng))]
    trades = run_engine_on_ticks(eng, ticks, thr)
    idxs, labels = G_LABELS[month]
    allowed = set(eng["allowed"])
    routed = []
    by_regime: dict[str, list[dict]] = {}
    for t in trades:
        lab = label_at(idxs, labels, int(t["entry_tick_index"]))
        by_regime.setdefault(lab, []).append(t)
        if lab in allowed:
            routed.append(t)
    return {
        "engine": eng["name"], "month": month,
        "all": summarize(trades),
        "routed": summarize(routed),
        "buy": summarize([t for t in trades if t["side"] == "buy"]),
        "sell": summarize([t for t in trades if t["side"] == "sell"]),
        "by_regime": {k: summarize(v) for k, v in sorted(by_regime.items())},
        "exit_reasons": dict(Counter(t["reason"] for t in trades)),
        "hold_s": _median_hold(trades),
        "routed_trades": routed,
        "best_days": best_pf_days(eng["name"], month, trades),
    }


def cfar_relations_month(ticks, thr_by_setting):
    """Sampled (mid - CFAR) deviation rows + MA20-vs-MA1800 sign, one month."""
    warm = max(w + g for (w, g, _a) in CFAR_RELATION_SETTINGS)
    mids = [(t.bid + t.ask) / 2.0 for t in ticks]
    pre, _ap = _prefix(mids)
    rows = []
    stack_signs = []
    for i in range(warm, len(ticks), 20):
        row = []
        ok = True
        for s_ in CFAR_RELATION_SETTINGS:
            thr = thr_by_setting[s_][i]
            if thr is None:
                ok = False
                break
            row.append(mids[i] - thr)
        if not ok:
            continue
        rows.append(row)
        s20 = (pre[i + 1] - pre[i + 1 - 20]) / 20
        s1800 = (pre[i + 1] - pre[i + 1 - 1800]) / 1800
        stack_signs.append(1 if s20 > s1800 else (-1 if s20 < s1800 else 0))
    return rows, stack_signs


def finalize_cfar_relations(devs, stack_signs):
    keys = [f"W{w}/G{g}/a{a:g}" for (w, g, a) in CFAR_RELATION_SETTINGS]
    n = len(stack_signs)
    pair = {}
    for i, ki in enumerate(keys):
        for kj in keys[i + 1:]:
            agree = sum(1 for a, b in zip(devs[ki], devs[kj])
                        if (a > 0) == (b > 0)) / max(1, n)
            pair[f"{ki} | {kj}"] = {"corr_dev": pearson(devs[ki], devs[kj]),
                                    "sign_agree_pct": round(100 * agree, 2)}
    per = {}
    nz = max(1, sum(1 for s in stack_signs if s != 0))
    for k in keys:
        above = sum(1 for d in devs[k] if d > 0) / max(1, n)
        agree_stack = sum(1 for d, s in zip(devs[k], stack_signs)
                          if s != 0 and (d > 0) == (s > 0)) / nz
        per[k] = {"pct_mid_above": round(100 * above, 2),
                  "sign_agree_with_MA20-1800_pct": round(100 * agree_stack, 2)}
    return {"samples": n, "per_setting": per, "pairs": pair}


def fmt_money(v: float) -> str:
    return f"{v:+.2f}$"


def write_markdown(path: Path, payload: dict) -> None:
    L: list[str] = []
    L.append("# چند موتور / چند MA / چند CFAR — نتایج اکتبر و نوامبر ۲۰۲۶")
    L.append("")
    L.append("داده: تیک‌های یک‌ثانیه‌ای واقعی Dukascopy (XAUUSD)، لات ۰٫۰۱، کمیسیون ۰. "
             "«رژیم» به‌صورت علّی از دادهٔ گذشته حساب می‌شود (نمونه‌گیری هر ۶۰ تیک): "
             "بازده‌های ۶۰/۳۰۰/۹۰۰/۱۸۰۰/۳۶۰۰ تیک، فاصلهٔ MA20−MA1800 و بهره‌وری حرکت ۹۰۰ تیک. "
             "RANGE یعنی ناحیهٔ نویز/بدون روند (موتورها آنجا معامله نمی‌کنند).")
    L.append("")
    L.append("## توزیع رژیم‌ها")
    L.append("")
    L.append("| ماه | " + " | ".join(payload["regime_distribution"]["labels"]) + " |")
    for m, dist in payload["regime_distribution"]["months"].items():
        row = " | ".join(f"{dist.get(lab, 0):.1f}%" for lab in payload["regime_distribution"]["labels"])
        L.append(f"| {m} | {row} |")
    L.append("")
    L.append("## موتورها — بدون فیلتر رژیم (همهٔ معامله‌ها)")
    L.append("")
    L.append("| موتور | ماه | تعداد | برد٪ | PF | سود کلی | ضرر | سود خالص | نگه‌داری میانه |")
    L.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for eng in payload["engines"]:
        for m in payload["months"]:
            s = eng["months"][m]["all"]
            L.append(f"| {eng['name']} | {m} | {s['n']} | {s['win_pct']} | {s['pf']} | {fmt_money(s['gw'])} | {fmt_money(-s['gl'])} | **{fmt_money(s['net'])}** | {eng['months'][m]['hold_s']}s |")
    L.append("")
    L.append("## موتورها — routed (فقط رژیم مجاز خود موتور)")
    L.append("")
    L.append("| موتور | ماه | تعداد | برد٪ | PF | سود کلی | ضرر | سود خالص |")
    L.append("|---|---|---:|---:|---:|---:|---:|---:|")
    for eng in payload["engines"]:
        for m in payload["months"]:
            s = eng["months"][m]["routed"]
            L.append(f"| {eng['name']} | {m} | {s['n']} | {s['win_pct']} | {s['pf']} | {fmt_money(s['gw'])} | {fmt_money(-s['gl'])} | **{fmt_money(s['net'])}** |")
    p = payload["portfolio_routed"]
    L.append("")
    L.append("## سبد routed همهٔ موتورها (اتحادیهٔ معامله‌ها؛ هم‌پوشانی زمانی ممکن است)")
    L.append("")
    L.append("| ماه | تعداد | برد٪ | PF | سود کلی | ضرر | سود خالص |")
    L.append("|---|---:|---:|---:|---:|---:|---:|")
    for m in payload["months"]:
        s = p[m]
        L.append(f"| {m} | {s['n']} | {s['win_pct']} | {s['pf']} | {fmt_money(s['gw'])} | {fmt_money(-s['gl'])} | **{fmt_money(s['net'])}** |")
    L.append("")
    L.append("## بهترین روزهای PF (حداقل ۳ معامله در روز)")
    L.append("")
    L.append("| موتور | ماه | روز | تعداد | برد٪ | PF | سود خالص |")
    L.append("|---|---|---|---:|---:|---:|---:|")
    for r in payload["top_pf_days"][:15]:
        L.append(f"| {r['engine']} | {r['month']} | {r['day']} | {r['n']} | {r['win_pct']} | {r['pf']} | {fmt_money(r['net'])} |")
    rel = payload.get("cfar_relations")
    if rel:
        L.append("")
        L.append("## رابطهٔ بین CFARها (نمونه‌گیری هر ۲۰ تیک، هر دو ماه)")
        L.append("")
        L.append("| تنظیم CFAR | ٪ تیک بالای خط | توافق علامت با MA20−MA1800 |")
        L.append("|---|---:|---:|")
        for k, v in rel["per_setting"].items():
            L.append(f"| {k} | {v['pct_mid_above']}% | {v['sign_agree_with_MA20-1800_pct']}% |")
        L.append("")
        L.append("| جفت CFAR | همبستگی (mid−CFAR) | توافق علامت |")
        L.append("|---|---:|---:|")
        for k, v in rel["pairs"].items():
            L.append(f"| {k} | {v['corr_dev']} | {v['sign_agree_pct']}% |")
    L.append("")
    L.append("## تعریف موتورها (شروع / اتمام)")
    L.append("")
    for eng in payload["engines"]:
        L.append(f"- **{eng['name']}** — شروع: {eng['starter']}؛ اتمام: {eng['finisher']}. رژیم‌های مجاز: {', '.join(eng['allowed'])}.")
    L.append("")
    L.append("## هشدار")
    L.append("")
    L.append("این نتایج روی همان دو ماهی است که موتورها با آن ساخته/تنظیم شده‌اند (درون‌نمونه). "
             "PF روزانه با تعداد کم معامله می‌تواند خیلی بزرگ شود و به‌تنهایی معنی سودآوری ندارد. "
             "قبل از اتکا، روی ماه‌های دیگر هم اجرا کن. سبد routed هم‌پوشانی زمانی موتورها را حذف نمی‌کند.")
    L.append("")
    path.write_text("\n".join(L), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ticks", nargs="+", required=True,
                    help="LABEL=PATH.pkl entries, e.g. oct=/tmp/oct_ticks.pkl nov=/tmp/nov_ticks.pkl")
    ap.add_argument("--out-json", default="/tmp/multi_engine.json")
    ap.add_argument("--out-md", default=None)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--only-engines", default=None, help="comma-separated engine names")
    ap.add_argument("--skip-cfar-relations", action="store_true")
    args = ap.parse_args(argv)

    month_items: list[tuple[str, str]] = []
    for item in args.ticks:
        lab, _, pth = item.partition("=")
        if not lab or not pth:
            ap.error(f"--ticks entry must be LABEL=PATH, got {item!r}")
        month_items.append((lab, pth))

    engines = ENGINES
    if args.only_engines:
        keep = {x.strip() for x in args.only_engines.split(",") if x.strip()}
        engines = [e for e in ENGINES if e["name"] in keep]

    needed: set[tuple] = set()
    if not args.skip_cfar_relations:
        needed.update(CFAR_RELATION_SETTINGS)
    for e in engines:
        if e["kind"] == "cfar_band":
            needed.add(_band_setting(e))

    distribution: dict[str, dict[str, float]] = {}
    stored: dict[tuple[str, str], dict] = {}
    portfolio: dict[str, list[dict]] = {}
    top_days: list[dict] = []
    rel_devs: dict[str, list[float]] = {f"W{w}/G{g}/a{a:g}": [] for (w, g, a) in CFAR_RELATION_SETTINGS}
    rel_stack: list[int] = []

    for lab, pth in month_items:
        ticks = pickle.loads(Path(pth).read_bytes())
        print(f"[load] {lab}: {len(ticks)} ticks", flush=True)
        mids = [(t.bid + t.ask) / 2.0 for t in ticks]
        pre, apre = _prefix(mids)
        idxs, labels = regime_series(mids, pre, apre)
        c = Counter(labels)
        distribution[lab] = {k: round(100 * v / max(1, len(labels)), 1) for k, v in sorted(c.items())}
        print(f"[regime] {lab}: samples={len(labels)} {distribution[lab]}", flush=True)
        del pre, apre

        thr_by_setting: dict[tuple, list] = {}
        for (w, g, a) in sorted(needed):
            thr_by_setting[(w, g, a)] = compute_cfar_thresholds(ticks, window=w, guard=g, alpha=a)
            print(f"[cfar] {lab} W{w}/G{g}/a{a:g} done", flush=True)

        if not args.skip_cfar_relations:
            rows, stacks = cfar_relations_month(ticks, thr_by_setting)
            for row in rows:
                for k, d in zip(rel_devs, row):
                    rel_devs[k].append(d)
            rel_stack.extend(stacks)

        G_TICKS.clear()
        G_TICKS[lab] = ticks
        G_LABELS.clear()
        G_LABELS[lab] = (idxs, labels)
        G_THRESHOLDS.clear()
        for s_, v_ in thr_by_setting.items():
            G_THRESHOLDS[(lab, s_)] = v_

        tasks = [(ENGINES.index(e), lab) for e in engines]
        month_routed: list[dict] = []
        ctx = mp.get_context("fork")
        with cf.ProcessPoolExecutor(max_workers=max(1, args.workers), mp_context=ctx) as ex:
            for r in ex.map(_task, tasks):
                stored[(r["engine"], lab)] = {k: r[k] for k in ("all", "routed", "buy", "sell", "by_regime", "exit_reasons", "hold_s")}
                month_routed.extend(r["routed_trades"])
                top_days.extend(r["best_days"])
                print(f"[engine] {r['engine']} {lab}: all n={r['all']['n']} PF={r['all']['pf']} net={r['all']['net']} | routed n={r['routed']['n']} PF={r['routed']['pf']} net={r['routed']['net']}", flush=True)
        portfolio[lab] = month_routed

        del ticks, mids, idxs, labels, thr_by_setting, month_routed
        G_TICKS.clear()
        G_LABELS.clear()
        G_THRESHOLDS.clear()
        gc.collect()

    engines_out = []
    for e in engines:
        eo = {"name": e["name"], "kind": e["kind"], "starter": e["starter"],
              "finisher": e["finisher"], "allowed": e["allowed"], "months": {}}
        for lab, _pth in month_items:
            eo["months"][lab] = stored[(e["name"], lab)]
        engines_out.append(eo)
    top_days.sort(key=lambda r: (r["pf"], r["net"]), reverse=True)

    labels_all = sorted({k for d in distribution.values() for k in d} |
                        {"UP_SLOW", "UP_FAST", "UP_JUMP", "DOWN_SLOW", "DOWN_FAST", "DOWN_JUMP", "RANGE", "OTHER"})
    payload: dict = {
        "months": [lab for lab, _ in month_items],
        "regime_distribution": {"labels": labels_all, "months": distribution},
        "engines": engines_out,
        "portfolio_routed": {lab: summarize(tr) for lab, tr in portfolio.items()},
        "top_pf_days": top_days[:30],
        "orders": 0,
    }
    if not args.skip_cfar_relations:
        payload["cfar_relations"] = finalize_cfar_relations(rel_devs, rel_stack)

    Path(args.out_json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[write] {args.out_json}", flush=True)
    if args.out_md:
        write_markdown(Path(args.out_md), payload)
        print(f"[write] {args.out_md}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
