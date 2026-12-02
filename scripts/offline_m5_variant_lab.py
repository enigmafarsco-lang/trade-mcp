#!/usr/bin/env python3
"""Variant lab — 20 candidate fixes for the "entry into the reversal / ride the hard stop" problem.

Replays every recorded second-tick file (logs/s1_ticks_<SYM>_<YYYYMMDD>.jsonl) once per
variant, OLD baseline = deployed algorithm (M1 flags off, no guards), and prints a single
comparison table: trades, total P&L, Δ vs OLD, and ★ when the variant beats OLD on EVERY day.

Variants are grouped:
  A) config-only (sl/trail/BE/cooldown geometry),
  B) entry guards (block a bad entry; strictly causal, M1 ctx = closed M1 bars),
  C) closed-bar exit guards (cut winners/losers on a defined rule).

Strictly causal everywhere. Nothing trades; stdout only. Expect ~10-20 minutes for the full
matrix (21 symbols x 2 days x 20 variants). Use --symbols / --variant to narrow.

Usage:
    PYTHONPATH=src python3 scripts/offline_m5_variant_lab.py --logs-dir ~/trade-mcp-live/logs
    PYTHONPATH=src python3 scripts/offline_m5_variant_lab.py --logs-dir logs --variant V13
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from offline_m5_m1_counter_ab import discover_files, build_engine  # noqa: E402
from audit_multi_symbol_waves import load_deduplicated_symbol_segments  # noqa: E402

Bar = tuple[int, float, float, float, float]


# ---------- Variant definitions ----------

def v01():
    return {"name": "V01 m1_veto_only", "desc": "ورود ممنوع در جهت مخالف bias M1 (فلگ فعلی؛ بدون counter-exit)", "overrides": {}, "new_mode": "veto_only"}

def v02():
    return {"name": "V02 sl_1.2atr", "desc": "حدضرر 1.6→1.2×ATR (جایزه همان)", "overrides": {"sl_atr_mult": 1.2}}

def v03():
    return {"name": "V03 trail_1.1atr", "desc": "trail نزدیک‌تر 1.6→1.1×ATR (بانک بیشتر)", "overrides": {"trail_dist_atr": 1.1}}

def v04():
    return {"name": "V04 be_arm_1.0atr", "desc": "BE زودتر 1.5→1.0×ATR", "overrides": {"be_arm_atr": 1.0}}

def v05():
    return {"name": "V05 streak_3", "desc": "counter_streak 5→3 (خروج سریع‌تر)", "overrides": {"counter_streak_exit_bars": 3}}

def v06():
    return {"name": "V06 max_hold_12", "desc": "max_hold 36→12 کندل", "overrides": {"max_hold_bars": 12}}

def v07():
    return {"name": "V07 anti_climax_2.2", "desc": "بار رنج سیگنال 2.6→2.2×ATR", "overrides": {"max_bar_range_atr": 2.2}}

def v08():
    return {"name": "V08 streak_2", "desc": "counter_streak 5→2 (aggressive)", "overrides": {"counter_streak_exit_bars": 2}}

def v09():
    return {"name": "V09 tight_combo", "desc": "trail 1.3 + be_arm 1.2 + streak 4", "overrides": {"trail_dist_atr": 1.3, "be_arm_atr": 1.2, "counter_streak_exit_bars": 4}}

def v10():
    def eg(eng, side, ctx, bar):
        bias = int((ctx or {}).get("bias") or 0)
        return bias != (1 if side == "buy" else -1)
    return {"name": "V10 m1_align", "desc": "ورود فقط با M1 هم‌جهت (bias=0 را هم رد می‌کند)", "entry_guard": eg}

def v11():
    state = {"run": 0}

    def eg(eng, side, ctx, bar):
        bias = int((ctx or {}).get("bias") or 0) if isinstance(ctx, dict) else 0
        want = 1 if side == "buy" else -1
        state["run"] = state["run"] + 1 if bias == want else 0
        return state["run"] < 2
    return {"name": "V11 m1_align_2x", "desc": "bias M1 هم‌جهت در ۲ ارزیابی پشت‌سرهم M5 (≈۱۰ دقیقه تأیید)", "entry_guard": eg}

def v12():
    def eg(eng, side, ctx, bar):
        if not isinstance(ctx, dict):
            return False
        try:
            close = float(ctx.get("last_close") or 0.0)
            atr_m1 = float(ctx.get("atr_m1") or 0.0)
        except (TypeError, ValueError):
            return False
        if atr_m1 <= 0.0 or close <= 0.0:
            return False
        if side == "buy":
            res = ctx.get("resistance")
            if res is not None and close < float(res) and (float(res) - close) <= 0.5 * atr_m1:
                return True
            return False
        sup = ctx.get("support")
        if sup is not None and close > float(sup) and (close - float(sup)) <= 0.5 * atr_m1:
            return True
        return False
    return {"name": "V12 sr_clearance", "desc": "ورود ممنوع: BUY زیر مقاومت M1 / SELL بالای حمایت (≤0.5×ATR_m1)", "entry_guard": eg}

def v13():
    def eg(eng, side, ctx, bar):
        ef, es, atr = eng._ema_f, eng._ema_s, eng._atr
        if ef is None or es is None or not atr:
            return True
        return abs(float(ef) - float(es)) < 0.6 * float(atr)
    return {"name": "V13 ema_sep_0.6", "desc": "ورود فقط وقتی EMA8 و EMA21 حداقل 0.6×ATR فاصله دارند", "entry_guard": eg}

def v14():
    def eg(eng, side, ctx, bar):
        es, pes, atr = eng._ema_s, eng._prev_ema_s, eng._atr
        if es is None or atr is None:
            return True
        slope = float(es) - (float(pes) if pes is not None else float(es))
        return abs(slope) < 0.08 * float(atr)
    return {"name": "V14 slope_0.08", "desc": "ورود فقط با شیب EMA21 ≥ 0.08×ATR (شتاب واقعی)", "entry_guard": eg}

def v15():
    def eg(eng, side, ctx, bar):
        if not isinstance(ctx, dict):
            return True
        want = 1 if side == "buy" else -1
        return not (bool(ctx.get("pullback_resume")) and int(ctx.get("bias") or 0) == want)
    return {"name": "V15 pullback_resume", "desc": "ورود فقط در پولبک-ری‌زوم هم‌جهت M1 (BULL/BEAR_PB_RESUME)", "entry_guard": eg}

def v16():
    def eg(eng, side, ctx, bar):
        _o, h, lo, c = bar[1], bar[2], bar[3], bar[4]
        rng = max(h - lo, 1e-9)
        pos = (c - lo) / rng
        return pos < 0.66 if side == "buy" else pos > 0.34
    return {"name": "V16 upper_third_close", "desc": "BUY فقط با بسته‌شدن در ثلث بالایی رنج کندل (و برعکس SELL)", "entry_guard": eg}

def v17():
    def eg(eng, side, ctx, bar):
        o, h, lo, c = bar[1], bar[2], bar[3], bar[4]
        rng = max(h - lo, 1e-9)
        if side == "buy":
            return (h - max(o, c)) / rng >= 0.6
        return (min(o, c) - lo) / rng >= 0.6
    return {"name": "V17 wick_reject_block", "desc": "ورود ممنوع: ویک رد‌کنندهٔ ≥60% رنج در سمت معامله", "entry_guard": eg}

def v18():
    state = {"run": 0}

    def bx(eng, ts, bid, ask, bar, ctx):
        basket = eng.basket
        if basket is None:
            return None
        bias = int((ctx or {}).get("bias") or 0) if isinstance(ctx, dict) else 0
        against = 1 if basket["side"] == "sell" else -1
        state["run"] = state["run"] + 1 if bias == against else 0
        return "m1_persist2" if state["run"] >= 2 else None
    return {"name": "V18 m1_exit_2x", "desc": "خروج وقتی bias M1 مخالف در ۲ کندل M5 بسته‌شدهٔ متوالی", "bar_exit_guard": bx}

def v19():
    def bx(eng, ts, bid, ask, bar, ctx):
        basket = eng.basket
        if basket is None:
            return None
        atr_e = float(basket.get("atr_entry") or 0.0)
        if atr_e <= 0.0:
            return None
        if basket["side"] == "buy":
            peak = float(basket["best_px"]) - float(basket["avg_entry"])
            counter = bar[4] < bar[1]
        else:
            peak = float(basket["avg_entry"]) - float(basket["best_px"])
            counter = bar[4] > bar[1]
        return "mfe_lock" if (peak >= 1.5 * atr_e and counter) else None
    return {"name": "V19 mfe_lock_1.5", "desc": "بعد از MFE ≥1.5×ATR، اولین کندل خلاف → خروج (بانک سود)", "bar_exit_guard": bx}

def v20():
    def bx(eng, ts, bid, ask, bar, ctx):
        basket = eng.basket
        if basket is None:
            return None
        if int(basket.get("bars_held", 0)) >= 8 and eng.unrealized_pnl_usd(bid, ask) <= 0.0:
            return "time_stop"
        return None
    return {"name": "V20 time_stop_8", "desc": "اگر بعد از 8 کندل هنوز زیر آب/صفر → خروج time_stop", "bar_exit_guard": bx}


# ---------- Combo variants built on module-level guard factories (fresh state per pass) ----------

def eg_ema_sep():
    def eg(eng, side, ctx, bar):
        ef, es, atr = eng._ema_f, eng._ema_s, eng._atr
        if ef is None or es is None or not atr:
            return True
        return abs(float(ef) - float(es)) < 0.6 * float(atr)
    return eg

def eg_pullback_resume():
    def eg(eng, side, ctx, bar):
        if not isinstance(ctx, dict):
            return True
        want = 1 if side == "buy" else -1
        return not (bool(ctx.get("pullback_resume")) and int(ctx.get("bias") or 0) == want)
    return eg

def eg_upper_third():
    def eg(eng, side, ctx, bar):
        o, h, lo, c = bar[1], bar[2], bar[3], bar[4]
        rng = max(h - lo, 1e-9)
        pos = (c - lo) / rng
        return pos < 0.66 if side == "buy" else pos > 0.34
    return eg

def eg_align_2x():
    state = {"run": 0}

    def eg(eng, side, ctx, bar):
        bias = int((ctx or {}).get("bias") or 0) if isinstance(ctx, dict) else 0
        want = 1 if side == "buy" else -1
        state["run"] = state["run"] + 1 if bias == want else 0
        return state["run"] < 2
    return eg

def compose_entry(*factories):
    guards = [f() for f in factories]

    def eg(eng, side, ctx, bar):
        return any(g(eng, side, ctx, bar) for g in guards)
    return eg

def v21():
    return {"name": "V21 pb_resume+upper3rd", "desc": "ترکیب V15+V16 (دو فیلتر ورود)", "entry_guard": compose_entry(eg_pullback_resume, eg_upper_third)}

def v22():
    return {"name": "V22 ema_sep+upper3rd", "desc": "ترکیب V13+V16", "entry_guard": compose_entry(eg_ema_sep, eg_upper_third)}

def v23():
    return {"name": "V23 sep+3rd+resume", "desc": "ترکیب V13+V16+V15 (هر سه فیلتر ورود)", "entry_guard": compose_entry(eg_ema_sep, eg_upper_third, eg_pullback_resume)}

def v24():
    return {"name": "V24 align2x+upper3rd", "desc": "ترکیب V11+V16 (تأیید M1 + کیفیت کندل)", "entry_guard": compose_entry(eg_align_2x, eg_upper_third)}

def v25():
    return {"name": "V25 pb_resume+align2x", "desc": "ترکیب V15+V11 (هر دو فیلتر M1)", "entry_guard": compose_entry(eg_pullback_resume, eg_align_2x)}


VARIANTS: list[Callable[[], dict[str, Any]]] = [v01, v02, v03, v04, v05, v06, v07, v08, v09, v10,
                                               v11, v12, v13, v14, v15, v16, v17, v18, v19, v20,
                                               v21, v22, v23, v24, v25]


def replay_pass(segs, symbol: str, *, risk_mult: float, capital: float, variant_factory):
    all_t = [t for seg in segs for t in seg]
    first_seg = next(iter(segs))
    mid_tick = first_seg[len(first_seg) // 2]
    mid_px = 0.5 * (mid_tick[1] + mid_tick[2])

    if variant_factory is None:  # OLD baseline
        eng = build_engine(symbol, mid_px, model="ema_pullback", risk_mult=risk_mult, arm="old", capital=capital)
    else:
        variant = variant_factory()
        mode = variant.get("new_mode", "on")
        eng = build_engine(symbol, mid_px, model="ema_pullback", risk_mult=risk_mult, arm="new",
                           new_mode=mode, capital=capital)
        for k, v in (variant.get("overrides") or {}).items():
            setattr(eng.cfg, k, v)
        if variant.get("entry_guard") is not None:
            eng.cfg.entry_guard = variant["entry_guard"]
        if variant.get("bar_exit_guard") is not None:
            eng.cfg.bar_exit_guard = variant["bar_exit_guard"]
        # config-only variants on top of rejected immediate counter-exit: disable it
        if variant.get("new_mode") is None and not variant.get("keep_counter_exit"):
            eng.cfg.m1_counter_exit = False
            eng.cfg.m1_counter_veto = False
    trades: list[dict] = []
    last_ts = last_bid = last_ask = 0.0
    last_bid = last_ask = mid_px
    for seg in segs:
        for ts, bid, ask, ctx in seg:
            for ev in eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=ctx):
                if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                    trades.append(ev["wave"])
            last_ts, last_bid, last_ask = ts, bid, ask
    if eng.basket is not None:
        for ev in eng.close_open(last_ts, last_bid, last_ask, reason="eof_day"):
            if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                trades.append(ev["wave"])
    return trades


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Variant lab: 20 candidate fixes vs deployed M5 algorithm.")
    ap.add_argument("--logs-dir", default=str(ROOT / "logs"))
    ap.add_argument("--symbols", nargs="*", default=[])
    ap.add_argument("--variant", default="", help="Only one variant, e.g. V13 (default: all)")
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--capital", type=float, default=1000.0)
    args = ap.parse_args(argv)

    files = discover_files(Path(args.logs_dir))
    if args.symbols:
        wanted = {s.strip() for s in args.symbols if s.strip()}
        files = {s: d for s, d in files.items() if s in wanted}
    if not files:
        print(f"هیچ فایل تیکی در {args.logs_dir} پیدا نشد.")
        return 2

    # Preload segments once per (symbol, day) — reused by every variant.
    preloaded: list[tuple[str, str, list]] = []
    for symbol in sorted(files):
        for day in sorted(files[symbol]):
            segs, raw = load_deduplicated_symbol_segments([files[symbol][day]], gap_split_sec=120.0, freeze_split_sec=300.0)
            n_ticks = sum(len(s) for s in segs)
            if n_ticks < 100:
                print(f"SKIP {symbol} {day} (ticks فعال کافی نیست: {n_ticks})")
                continue
            preloaded.append((symbol, day, segs))
    if not preloaded:
        print("دادهٔ کافی نیست.")
        return 2

    print("M5 VARIANT LAB — OLD (deployed) vs candidates")
    print(f"logs-dir={args.logs_dir}  days={sorted({d for _, d, _ in preloaded})}  symbols={sorted({s for s, _, _ in preloaded})}")
    print("OLD = الگوریتم فعلی (بدون M1 guard) | همهٔ تغییرات strictly causal | ORDERS=0")
    print("=" * 128)

    # OLD baseline per day, once
    old_by_day: dict[tuple[str, str], list[dict]] = {}
    old_total = 0.0
    for symbol, day, segs in preloaded:
        trades = replay_pass(segs, symbol, risk_mult=args.risk_mult, capital=args.capital, variant_factory=None)
        old_by_day[(symbol, day)] = trades
        old_total += sum(float(t["net_pnl_usd"]) for t in trades)
    old_n = sum(len(v) for v in old_by_day.values())
    print(f"OLD baseline: trades={old_n}  total={old_total:+.2f}$")
    print("=" * 128)

    variant_fns = [v for v in VARIANTS if not args.variant or v()["name"].lower().startswith(args.variant.lower())]
    results: list[dict[str, Any]] = []
    for vfn in variant_fns:
        variant = vfn()
        v_total = 0.0
        v_n = 0
        wins = 0
        day_pnls: list[float] = []
        day_olds: list[float] = []
        for symbol, day, segs in preloaded:
            trades = replay_pass(segs, symbol, risk_mult=args.risk_mult, capital=args.capital, variant_factory=vfn)
            tot = sum(float(t["net_pnl_usd"]) for t in trades)
            old_tot = sum(float(t["net_pnl_usd"]) for t in old_by_day[(symbol, day)])
            v_total += tot
            v_n += len(trades)
            day_pnls.append(tot)
            day_olds.append(old_tot)
            wins += 1 if tot > old_tot else 0
        delta = v_total - old_total
        all_days_win = all(p > o for p, o in zip(day_pnls, day_olds))
        results.append({"name": variant["name"], "desc": variant.get("desc", ""), "trades": v_n,
                        "total": v_total, "delta": delta, "wins": wins, "days": len(preloaded),
                        "star": all_days_win})
        print(f"{variant['name']:26s} trades={v_n:3d}  total={v_total:+9.2f}$  Δ={delta:+9.2f}$  روزهای بهتر={wins}/{len(preloaded)}{'  ★ همه روزها' if all_days_win else ''}")

    print("=" * 128)
    best = sorted(results, key=lambda r: r["delta"], reverse=True)
    print("TOP 5 از نظر Δ:")
    for r in best[:5]:
        print(f"  {r['name']:26s} Δ={r['delta']:+9.2f}$  trades={r['trades']:3d}  {'★' if r['star'] else ''}")
    print("WORST 3:")
    for r in best[-3:]:
        print(f"  {r['name']:26s} Δ={r['delta']:+9.2f}$  trades={r['trades']:3d}")
    print()
    print("همهٔ این اعداد از همین ۲ روز نمونه‌اند؛ هیچ‌کدام به‌تنهایی مجوز دیپلوی نیست.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
