#!/usr/bin/env python3
"""Offline A/B: OLD M5_EMA_PULLBACK_PRO vs NEW (M1 counter-trend veto + M1 counter-trend exit).

Replays every recorded 1-second tick file (`logs/s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl`)
day-by-day, twice per day — once with the NEW M1 guard disabled (old algorithm,
i.e. current deployed behaviour) and once with it enabled (new algorithm) — and prints:

  * one line per trade: old outcome -> new outcome (or "filtered out" / "new trade"),
  * per-day P&L totals OLD vs NEW,
  * a final per-day summary table + grand total.

Strictly causal: both algorithms consume the same tick stream and the same
scale-free CLOSED-M1-bar context attached to each tick by the existing
`load_deduplicated_symbol_segments` pipeline (identical to `--replay`).

Nothing here trades, mutates logs, or writes files. Stdout only.

Usage (from repo root):
    PYTHONPATH=src python3 scripts/offline_m5_m1_counter_ab.py --logs-dir ~/trade-mcp-live/logs
    PYTHONPATH=src python3 scripts/offline_m5_m1_counter_ab.py --logs-dir logs --symbols XAUUSD_i NAS100_i
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from audit_multi_symbol_waves import load_deduplicated_symbol_segments  # noqa: E402
from trade_mcp.m5_candle_trend_engine import (  # noqa: E402
    M5CandleTrendEngine,
    build_m5_pullback_config,
    build_m5_supertrend_config,
)
from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS  # noqa: E402

TICK_RE = re.compile(r"^s1_ticks_(.+)_(\d{8})\.jsonl$")


def discover_files(logs_dir: Path) -> dict[str, dict[str, Path]]:
    """{symbol: {yyyymmdd: path}} for all recorded second-tick files."""
    out: dict[str, dict[str, Path]] = {}
    if not logs_dir.is_dir():
        return out
    for f in sorted(logs_dir.glob("s1_ticks_*.jsonl")):
        m = TICK_RE.match(f.name)
        if not m:
            continue
        sym, day = m.group(1), m.group(2)
        try:
            datetime.strptime(day, "%Y%m%d")
        except ValueError:
            continue
        out.setdefault(sym, {})[day] = f
    return out


NEW_MODE_FLAGS = {"on": (True, True), "veto_only": (True, False), "exit_only": (False, True)}


def build_engine(symbol: str, mid_px: float, *, model: str, risk_mult: float, arm: str,
                 new_mode: str = "on", capital: float = 1000.0) -> M5CandleTrendEngine:
    """Construct the M5 engine exactly the way the live workers do (per symbol family).

    arm: "old" -> M1 counter-trend guard DISABLED (deployed behaviour)
         "new" -> M1 counter-trend guard ENABLED per --new mode
    """
    veto, exit_ = NEW_MODE_FLAGS.get(new_mode, (True, True)) if arm == "new" else (False, False)
    flags = {"m1_counter_veto": veto, "m1_counter_exit": exit_}
    if symbol.upper().startswith("XAUUSD"):
        # Gold demo path (AllWeatherPaperSuite -> M5 engine)
        kw = dict(symbol=symbol, usd_per_price_unit=100.0, volume_min=0.01, volume_step=0.01,
                  digits=2, risk_multiplier=risk_mult, active_server_hours=None)
    else:
        # Multi-symbol paper path (NormalizedAllWeatherV5 -> M5 engine, native prices)
        spec = DEFAULT_ALPARI_SPECS.get(symbol)
        if spec is None:
            usd_unit, digits, vmin, vstep = 1.0, 2, 0.01, 0.01
        else:
            usd_unit = spec.usd_per_price_unit(mid_px)
            digits, vmin, vstep = int(spec.digits), float(spec.volume_min), float(spec.volume_step)
        kw = dict(symbol=symbol, usd_per_price_unit=usd_unit, volume_min=vmin, volume_step=vstep,
                  digits=digits, risk_multiplier=risk_mult, active_server_hours=None)
    builder = build_m5_pullback_config if model == "ema_pullback" else build_m5_supertrend_config
    eng = M5CandleTrendEngine(cfg=builder(**kw), initial_capital_usd=float(capital))
    eng.cfg.m1_counter_veto = flags["m1_counter_veto"]
    eng.cfg.m1_counter_exit = flags["m1_counter_exit"]
    return eng


def replay_day(file: Path, symbol: str, *, model: str, risk_mult: float, arm: str,
               new_mode: str = "on", capital: float = 1000.0) -> tuple[list[dict], dict, float, float]:
    """One full pass over one day file. Returns (closed_trades, meta, last_ts, last_mid)."""
    segs, raw_cnt = load_deduplicated_symbol_segments([file], gap_split_sec=120.0, freeze_split_sec=300.0)
    all_t = [t for seg in segs for t in seg]
    if len(all_t) < 100:
        return [], dict(raw_cnt, active_ticks=len(all_t), skipped=True), 0.0, 0.0
    first_seg = next(iter(segs))
    mid_tick = first_seg[len(first_seg) // 2]
    mid_px = 0.5 * (mid_tick[1] + mid_tick[2])
    eng = build_engine(symbol, mid_px, model=model, risk_mult=risk_mult, arm=arm, new_mode=new_mode, capital=capital)

    trades: list[dict] = []
    last_ts, last_bid, last_ask = 0.0, mid_px, mid_px
    for seg in segs:
        for ts, bid, ask, ctx in seg:
            evs = eng.on_tick(ts=ts, bid=bid, ask=ask, m1_context=ctx)
            for ev in evs:
                if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                    trades.append(ev["wave"])
            last_ts, last_bid, last_ask = ts, bid, ask
    if eng.basket is not None:
        for ev in eng.close_open(last_ts, last_bid, last_ask, reason="eof_day"):
            if ev.get("type") == "CLOSE_ALL" and isinstance(ev.get("wave"), dict):
                w = ev["wave"]
                w["eof_day"] = True
                trades.append(w)
    meta = dict(raw_cnt)
    meta["active_ticks"] = len(all_t)
    meta["skipped"] = False
    return trades, meta, last_ts, 0.5 * (last_bid + last_ask)


def pair_trades(old: list[dict], new: list[dict]) -> list[tuple[dict | None, dict | None]]:
    """Match old->new trades by side and |open time| <= 15 minutes (greedy, time-ordered)."""
    used = [False] * len(new)
    rows: list[tuple[dict | None, dict | None]] = []
    for a in old:
        best_i, best_dt = -1, 901.0
        for i, b in enumerate(new):
            if used[i] or str(a.get("side")) != str(b.get("side")):
                continue
            dt = abs(float(a.get("opened_at", 0.0)) - float(b.get("opened_at", 0.0)))
            if dt < best_dt:
                best_dt, best_i = dt, i
        if best_i >= 0:
            used[best_i] = True
            rows.append((a, new[best_i]))
        else:
            rows.append((a, None))
    for i, b in enumerate(new):
        if not used[i]:
            rows.append((None, b))
    return rows


def fmt_trade(t: dict | None) -> str:
    if t is None:
        return "—"
    ts = float(t.get("opened_at", 0.0))
    hm = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S")
    reason = str(t.get("exit_reason", "?"))
    pnl = float(t.get("net_pnl_usd", 0.0))
    eof = " (باز ماند)" if t.get("eof_day") else ""
    return f"{hm} {str(t.get('side','?')).upper():4s} {reason}{eof} ({pnl:+.2f})"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Offline A/B: old M5 algorithm vs M1-counter-trend fix, per day file.")
    ap.add_argument("--logs-dir", default=str(ROOT / "logs"), help="Directory with s1_ticks_<SYM>_<YYYYMMDD>.jsonl")
    ap.add_argument("--symbols", nargs="*", default=[], help="Only these symbols (default: all discovered)")
    ap.add_argument("--model", default="ema_pullback", choices=("ema_pullback", "supertrend_flip"))
    ap.add_argument("--risk-mult", type=float, default=1.0)
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--new", dest="new_mode", default="on", choices=("on", "veto_only", "exit_only"),
                    help="What the NEW arm enables: on= veto+counter-exit (as shipped), veto_only= entry veto only, exit_only= counter-exit only")
    args = ap.parse_args(argv)

    files = discover_files(Path(args.logs_dir))
    if args.symbols:
        wanted = {s.strip() for s in args.symbols if s.strip()}
        files = {s: d for s, d in files.items() if s in wanted}
    if not files:
        print(f"هیچ فایل s1_ticks_*.jsonl در {args.logs_dir} پیدا نشد.")
        return 2

    print("OFFLINE A/B — M5_EMA_PULLBACK_PRO: OLD (deployed) vs NEW (M1 veto + M1 counter-exit)")
    print(f"logs-dir={args.logs_dir}  model={args.model}  risk={args.risk_mult:g}x  new={args.new_mode}  |  ORDERS=0")
    print("* «باز ماند» = موقع آخرین تیک روز بسته شد (فقط برای حساب‌داری)")
    print("=" * 118)

    summary: list[dict] = []
    grand_old = grand_new = 0.0
    for symbol in sorted(files):
        for day in sorted(files[symbol]):
            file = files[symbol][day]
            old, meta_o, _, _ = replay_day(file, symbol, model=args.model, risk_mult=args.risk_mult, arm="old", new_mode=args.new_mode, capital=args.capital)
            new, meta_n, _, _ = replay_day(file, symbol, model=args.model, risk_mult=args.risk_mult, arm="new", new_mode=args.new_mode, capital=args.capital)
            human_day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
            if meta_o.get("skipped"):
                print(f"\n=== {symbol} | {human_day} | SKIP — تیک فعال کافی نیست ({meta_o.get('active_ticks', 0)}) از فایل {file.name}")
                continue
            rows = pair_trades(old, new)
            print(f"\n=== {symbol} | {human_day} | ticks≈{meta_o.get('active_ticks')} | trades old={len(old)} new={len(new)} ===")
            if not rows:
                print("  (هیچ معامله‌ای در این روز نبود)")
            for i, (a, b) in enumerate(rows, 1):
                a_pnl = float(a["net_pnl_usd"]) if a else None
                b_pnl = float(b["net_pnl_usd"]) if b else None
                a_s = fmt_trade(a)
                b_s = fmt_trade(b) if b else ("حذف شد (M1 مخالف)" if a else "—")
                if a is None:
                    tag = "جدید"
                elif b is None:
                    tag = "حذف شد"
                elif a.get("eof_day") or b.get("eof_day"):
                    tag = "باز ماند"
                elif float(b["net_pnl_usd"]) > float(a["net_pnl_usd"]) + 1e-9:
                    tag = "بهتر"
                elif float(b["net_pnl_usd"]) < float(a["net_pnl_usd"]) - 1e-9:
                    tag = "بدتر"
                else:
                    tag = "یکسان"
                old_s = f"{a_pnl:+.2f}" if a_pnl is not None else "—"
                new_s = f"{b_pnl:+.2f}" if b_pnl is not None else "—"
                print(f" #{i:<2} {str((a or b).get('side','?')).upper():4s} OLD: {a_s:44s} NEW: {b_s:44s} {old_s:>7s} -> {new_s:>7s}  [{tag}]")
            old_sum = round(sum(float(t["net_pnl_usd"]) for t in old), 2)
            new_sum = round(sum(float(t["net_pnl_usd"]) for t in new), 2)
            delta = round(new_sum - old_sum, 2)
            grand_old = round(grand_old + old_sum, 2)
            grand_new = round(grand_new + new_sum, 2)
            print(f"  DAY TOTAL OLD {old_sum:+.2f}$  |  NEW {new_sum:+.2f}$  |  Δ {delta:+.2f}$")
            summary.append({"symbol": symbol, "day": human_day, "n_old": len(old), "n_new": len(new),
                            "old": old_sum, "new": new_sum, "delta": delta})

    print("\n" + "=" * 118)
    print("SUMMARY — P&L per day (OLD vs NEW)")
    print(f"{'SYMBOL':14s} {'DATE':12s} {'TRADES':>8s} {'OLD $':>9s} {'NEW $':>9s} {'Δ $':>9s}")
    print("-" * 118)
    for row in summary:
        print(f"{row['symbol']:14s} {row['day']:12s} {row['n_old']:>3d}→{row['n_new']:<3d} {row['old']:>+9.2f} {row['new']:>+9.2f} {row['delta']:>+9.2f}")
    print("-" * 118)
    print(f"{'GRAND TOTAL':14s} {'':12s} {'':>8s} {grand_old:>+9.2f} {grand_new:>+9.2f} {grand_new - grand_old:>+9.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
