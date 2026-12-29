"""Validation for the XAUUSD engines: walk-forward, falsification, friction, variants.

    .venv/bin/python scripts/validate_engines.py [--out reports/validation.md]

Everything is pure Python and offline. No orders are sent. Results are per 1 oz.

Walk-forward: rolling windows of 28 calendar days in-sample and 14 days out-of-sample,
stepping 14 days. Parameters (sl_atr x rr) are chosen by in-sample profit factor and
applied unchanged out-of-sample. Trades are attributed to the window by ENTRY time, and
each run uses the full warm-up history before the window so indicators are not reset.
"""

from __future__ import annotations

import argparse
import bisect
import math
import pathlib
import random
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.engines import (  # noqa: E402
    DEFAULT_TF,
    ENGINES,
    Options,
    backtest,
    load_m1_csv,
    resample,
)

DAY = 86400
SL_GRID = [1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5]
RR_GRID = [1.5, 2.0, 2.5, 3.0]


def metrics(trades) -> dict:
    pnls = [t.pnl for t in trades]
    n = len(pnls)
    if n == 0:
        return {"n": 0, "pf": 0.0, "net": 0.0, "exp": 0.0, "sharpe": 0.0, "win": 0.0}
    wins = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p <= 0)
    sd = statistics.pstdev(pnls) if n > 1 else 0.0
    return {
        "n": n,
        "pf": (wins / losses) if losses else (math.inf if wins else 0.0),
        "net": sum(pnls),
        "exp": sum(pnls) / n,
        "sharpe": (sum(pnls) / n / sd) if sd else 0.0,  # per-trade Sharpe, not annualised
        "win": 100.0 * sum(1 for p in pnls if p > 0) / n,
    }


def in_range(trades, lo: int, hi: int):
    return [t for t in trades if lo <= t.entry_ts < hi]


def walk_forward(bars, engine: str, tf: str, opts: Options | None = None, train_days=28, test_days=14):
    first, last = bars[0].ts, bars[-1].ts
    windows = []
    start = first
    while start + (train_days + test_days) * DAY <= last + DAY:
        tr_lo, tr_hi = start, start + train_days * DAY
        te_lo, te_hi = tr_hi, tr_hi + test_days * DAY
        windows.append((tr_lo, tr_hi, te_lo, te_hi))
        start += test_days * DAY

    rows = []
    for tr_lo, tr_hi, te_lo, te_hi in windows:
        lo_idx = bisect.bisect_left([b.ts for b in bars], tr_lo)
        hi_idx = bisect.bisect_left([b.ts for b in bars], te_hi)
        seg = bars[lo_idx:hi_idx]
        best = None
        for sl in SL_GRID:
            for rr in RR_GRID:
                res = backtest(seg, engine, tf, sl_atr=sl, rr=rr, opts=opts)
                m = metrics(in_range(res.trades, tr_lo, tr_hi))
                if m["n"] < 20:
                    continue
                if best is None or m["pf"] > best[0]["pf"]:
                    best = (m, sl, rr)
        if best is None:
            rows.append({"window": (tr_lo, te_lo), "params": None})
            continue
        _, sl, rr = best
        res = backtest(seg, engine, tf, sl_atr=sl, rr=rr, opts=opts)
        oos = metrics(in_range(res.trades, te_lo, te_hi))
        is_m = metrics(in_range(res.trades, tr_lo, tr_hi))
        rows.append({"window": (tr_lo, te_lo), "params": (sl, rr), "is": is_m, "oos": oos})
    return rows


def day(ts: int) -> str:
    import datetime as dt

    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def fmt_pf(x: float) -> str:
    return "inf" if math.isinf(x) else f"{x:.2f}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(ROOT / "datasets" / "3month.csv"))
    ap.add_argument("--out", default=str(ROOT / "reports" / "validation.md"))
    ap.add_argument("--mc", type=int, default=200, help="random-timing null simulations")
    args = ap.parse_args()
    random.seed(42)
    bars = load_m1_csv(args.csv)
    L: list[str] = [
        "# XAUUSD engines: validation (offline)",
        "",
        f"Data: `{pathlib.Path(args.csv).name}`, {len(bars):,} M1 bars, "
        f"{day(bars[0].ts)} to {day(bars[-1].ts)} UTC. Spread 0.25 per trade unless stated.",
        "Not financial advice. Not a live-trading result. Sample is short (~14 weeks).",
        "",
    ]

    # 1. Walk-forward per engine (default timeframe, plain logic) --------------------
    L += ["## 1. Walk-forward (28d train / 14d test, rolling 14d)", ""]
    wfe_summary = []
    for eng in ENGINES:
        tf = DEFAULT_TF[eng]
        rows = walk_forward(bars, eng, tf)
        L += [f"### {eng} ({tf})", "", "| window (test start) | params sl x rr | IS PF | IS n | OOS PF | OOS n | OOS net |", "|---|---|---:|---:|---:|---:|---:|"]
        is_sh, oos_sh, oos_net, oos_n = [], [], 0.0, 0
        for r in rows:
            if r["params"] is None:
                L.append(f"| {day(r['window'][1])} | no param set with >=20 IS trades | | | | | |")
                continue
            sl, rr = r["params"]
            i_, o_ = r["is"], r["oos"]
            L.append(f"| {day(r['window'][1])} | {sl} x {rr} | {fmt_pf(i_['pf'])} | {i_['n']} | {fmt_pf(o_['pf'])} | {o_['n']} | {o_['net']:.2f} |")
            if i_["n"]:
                is_sh.append(i_["sharpe"])
            if o_["n"]:
                oos_sh.append(o_["sharpe"])
            oos_net += o_["net"]
            oos_n += o_["n"]
        wfe = (statistics.mean(oos_sh) / statistics.mean(is_sh)) if is_sh and oos_sh and statistics.mean(is_sh) else float("nan")
        L += ["", f"Pooled OOS: {oos_n} trades, net {oos_net:.2f}. WFE (mean OOS / mean IS per-trade Sharpe) = {wfe:.2f}.", ""]
        wfe_summary.append((eng, tf, oos_n, round(oos_net, 2), wfe))

    L += ["### Summary", "", "| engine | TF | OOS trades | OOS net | WFE |", "|---|---|---:|---:|---:|"]
    for eng, tf, n, net, wfe in wfe_summary:
        L.append(f"| {eng} | {tf} | {n} | {net} | {wfe:.2f} |")
    L.append("")

    # 2. Falsification on full sample (default configs) -----------------------------
    L += ["## 2. Falsification (full sample, default configs)", ""]
    L += ["| engine | TF | strategy net | strategy PF | null: random timing, same count & sides, mean net | null p-value (net) | sign-flipped PF |", "|---|---|---:|---:|---:|---:|---:|"]
    for eng in ENGINES:
        tf = DEFAULT_TF[eng]
        base = backtest(bars, eng, tf)
        m = metrics(base.trades)
        # signals used by the strategy, reconstructed from the run (same logic as backtest)
        from trade_mcp.engines import signals

        tf_bars = resample(bars, tf)
        sig = signals(tf_bars, eng)
        active_idx = [i for i, s in enumerate(sig) if s != 0]
        longs = sum(1 for i in active_idx if sig[i] > 0)
        shorts = len(active_idx) - longs
        nulls = []
        for _ in range(args.mc):
            picks = random.sample(range(len(tf_bars)), len(active_idx))
            sides = [1] * longs + [-1] * shorts
            random.shuffle(sides)
            null_sig = [0] * len(tf_bars)
            for p, sd in zip(picks, sides, strict=False):
                null_sig[p] = sd
            nulls.append(metrics(backtest(bars, eng, tf, sig_override=null_sig).trades)["net"])
        p_val = (sum(1 for x in nulls if x >= m["net"]) + 1) / (len(nulls) + 1)
        flipped = [-s for s in sig]
        fm = metrics(backtest(bars, eng, tf, sig_override=flipped).trades)
        L.append(
            f"| {eng} | {tf} | {m['net']:.2f} | {fmt_pf(m['pf'])} | {statistics.mean(nulls):.2f} | {p_val:.3f} | {fmt_pf(fm['pf'])} |"
        )
    L += [
        "",
        "Null: the same number of entries and the same long/short mix, placed at random bars, with identical stop/target/spread rules.",
        "Sign flip: every signal reversed. If the flipped version is also profitable, the edge is not directional and the test is suspicious.",
        "",
    ]

    # 3. Friction stress -------------------------------------------------------------
    L += ["## 3. Execution friction (1 extra bar of delay + 0.10 slippage per side)", ""]
    L += ["| engine | TF | base PF | stressed PF | base net | stressed net | stressed trades |", "|---|---|---:|---:|---:|---:|---:|"]
    for eng in ENGINES:
        tf = DEFAULT_TF[eng]
        b = metrics(backtest(bars, eng, tf).trades)
        s = metrics(backtest(bars, eng, tf, opts=Options(delay_bars=1, slippage=0.10)).trades)
        L.append(f"| {eng} | {tf} | {fmt_pf(b['pf'])} | {fmt_pf(s['pf'])} | {b['net']:.2f} | {s['net']:.2f} | {s['n']} |")
    L.append("")

    # 4. RSI(2) exit alternatives and plateau ------------------------------------------
    L += ["## 4. rsi2 exit alternatives and RSI-level plateau (M15, full sample)", ""]
    L += ["| exit | trades | win % | net | PF | max DD |", "|---|---:|---:|---:|---:|---:|"]
    variants = [
        ("baseline: stop/target only", Options()),
        ("time stop 8 bars", Options(rsi2_exit="time", time_stop_bars=8)),
        ("exit SMA5 (close)", Options(rsi2_exit="sma5")),
    ]
    for lvl in (65, 70, 72, 75, 80):
        variants.append((f"exit RSI2 {lvl} (short at {100 - lvl})", Options(rsi2_exit="level", rsi2_exit_level=float(lvl))))
    for label, o in variants:
        r = backtest(bars, "rsi2", "M15", opts=o)
        s = r.summary()
        L.append(f"| {label} | {s['trades']} | {s['win_rate']} | {s['net_points']} | {s['profit_factor']} | {s['max_drawdown_points']} |")
    L.append("")

    # 5. Refinement variants (full sample) ------------------------------------------
    L += ["## 5. Refinement variants (full sample, plain = no filter)", ""]
    L += ["| label | engine | TF | trades | win % | net | PF | max DD |", "|---|---|---|---:|---:|---:|---:|---:|"]
    specs = [
        ("plain", "vwap_ema", "M5", Options()),
        ("session 07-16 UTC", "vwap_ema", "M5", Options(session_utc=(7, 16))),
        ("stretch <= 2.5 ATR", "vwap_ema", "M5", Options(max_vwap_stretch_atr=2.5)),
        ("EMA200 bias M15", "vwap_ema", "M5", Options(ema200_tf="M15")),
        ("EMA200 bias H1", "vwap_ema", "M5", Options(ema200_tf="H1")),
        ("all three (07-16, 2.5 ATR, EMA200 H1)", "vwap_ema", "M5", Options(session_utc=(7, 16), max_vwap_stretch_atr=2.5, ema200_tf="H1")),
        ("plain", "ema_scalp", "M5", Options()),
        ("EMA gap > 0.35 ATR", "ema_scalp", "M5", Options(min_ema_gap_atr=0.35)),
        ("body >= 1.5 spread", "ema_scalp", "M5", Options(min_body_spread=1.5)),
        ("buy/sell-stop entry at signal bar extreme", "ema_scalp", "M5", Options(entry="stop")),
        ("plain", "momentum", "M5", Options()),
        ("normalised ROC/ATR >= 1.5", "momentum", "M5", Options(momentum_norm=1.5)),
        ("plain", "rsi2", "M15", Options()),
    ]
    for label, eng, tf, o in specs:
        s = backtest(bars, eng, tf, opts=o).summary()
        L.append(f"| {label} | {eng} | {tf} | {s['trades']} | {s['win_rate']} | {s['net_points']} | {s['profit_factor']} | {s['max_drawdown_points']} |")
    L.append("")

    out = pathlib.Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(L) + "\n"
    out.write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
