"""Diagnostics for 2026-07-01 .. 2026-12-27 (UTC): per-month stats, loss and win classes, gate.

    .venv/bin/python scripts/diagnose_2026h2.py

Default configuration per engine (sl 1.5 ATR, rr 2, no extra filters) on the full-year M1 so
indicators have warm-up; trades are kept when entry_ts falls in H2. Primary spread: measured
(session medians). Secondary: flat 0.25. Walk-forward: 60d IS / 20d OOS, step 20d, restricted to H2.
Outputs: reports/diagnostics_2026H2.md and data/diag/trades_<engine>_H2.csv (gitignored).
"""

from __future__ import annotations

import calendar
import csv
import datetime as dt
import pathlib
import random
import statistics
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from validate_12m import ENGINE_SPECS, walk  # noqa: E402
from validate_engines import fmt_pf  # noqa: E402

from trade_mcp.engines import Options, backtest, load_m1_csv  # noqa: E402

H2_START = calendar.timegm((2026, 7, 1, 0, 0, 0, 0, 0, 0))
H2_END = calendar.timegm((2027, 1, 1, 0, 0, 0, 0, 0, 0))
DEFAULT_SL, DEFAULT_RR = 1.5, 2.0


def utc(ts: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)


def session(ts: int) -> str:
    h = utc(ts).hour
    if h == 21:
        return "rollover 21h"
    if 7 <= h < 13:
        return "London 07-13"
    if 13 <= h < 21:
        return "NY 13-21"
    return "Asia 22-07"


def stats(trades) -> dict:
    pnls = [t.pnl for t in trades]
    n = len(pnls)
    if n == 0:
        return {"n": 0}
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gw, gl = sum(wins), -sum(losses)
    eq = pk = dd = 0.0
    streak = worst = 0
    for p in pnls:
        eq += p
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
        streak = streak + 1 if p <= 0 else 0
        worst = max(worst, streak)
    exits = {}
    for t in trades:
        exits[t.reason] = exits.get(t.reason, 0) + 1
    return {
        "n": n,
        "win%": 100 * len(wins) / n,
        "avg_win": statistics.fmean(wins) if wins else 0.0,
        "avg_loss": statistics.fmean(losses) if losses else 0.0,
        "pf": gw / gl if gl else float("inf"),
        "net": sum(pnls),
        "expect": sum(pnls) / n,
        "max_dd": dd,
        "max_loss_streak": worst,
        "avg_bars": statistics.fmean(t.bars_held for t in trades),
        "gross": sum(t.gross for t in trades),
        "spread": sum(t.spread_cost for t in trades),
        "exits": exits,
    }


def fmt_exits(e: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(e.items(), key=lambda kv: -kv[1]))


def loss_class(t) -> str:
    risk = abs(t.entry - t.sl) or 1e-9
    if t.gross > 0:
        return "spread ate a small gain"
    if t.reason == "stop":
        mfe_r = t.mfe / risk
        if mfe_r < 0.5:
            return "stop: wrong from entry (MFE < 0.5R)"
        if mfe_r >= 1.0:
            return "stop after reaching +1R (reversal)"
        return "stop: noise after 0.5-1R move"
    if t.reason == "end_of_data":
        return "open at data end"
    return f"rule exit at a loss ({t.reason})"


def win_class(t) -> str:
    risk = abs(t.entry - t.sl) or 1e-9
    if t.reason == "target":
        return "target hit"
    if t.pnl / risk < 0.25:
        return "rule exit, marginal profit (< 0.25R net)"
    return "rule exit in profit (>= 0.25R net)"


KNOWN_PROBLEMS = """## 0. Known problems and limits per test (state at this run)

- **Spread**: ask-bid of Dukascopy quotes, not broker spread. The review's 0.20-0.30 matrix is below the measured medians (0.57-0.74). Spread is subtracted flat per trade; no slippage (slippage 0 in all rows below).
- **Price**: M1 mid (open/high/low/close of (bid+ask)/2). Entry at next bar open, exit at stop/target touch on bar high/low (stop first when both hit in one bar). No intrabar order.
- **ema_scalp**: default has no gap filter and no body-vs-spread filter. Stops hit 64% of trades; the 36% win rate is close to break-even for rr 2 after spread. 2 of 6 windows pass.
- **rsi2**: only 374 trades in 6 months (about 2 a day), so OOS windows have 27-46 trades each. One window PF 1.81 and another 0.56: the PF is very noisy here. The default has no RSI exit; IS picked SMA5 exit in one window.
- **vwap_ema**: the CSV has no volume, so VWAP is an unweighted typical-price mean. The review's fixed 22:00 UTC anchor, the 07-16 session, the stretch filter and EMA200 bias are options in code but NOT applied in these runs (default anchor 00:00). Results here are the plain engine.
- **momentum**: default static ROC threshold. The adaptive 90th-percentile threshold and the Sortino comparison (15% rule) are NOT built yet, so no decision on that yet.
- **gradient_engine**: no session filter, Q70 level-cross threshold. Trades are the most frequent (about 420 per month) and the spread is 0.33 of ATR on average, so it bleeds in every month.
- **Common**: 6 walk-forward windows only (gate needs 4 of 6). The walk-forward runs on H2 only, so IS windows are 60 days inside H2 and warm-up for indicators is partial. The rollover block is applied at signal time, so a signal at 20:59 can still enter at 21:00 (seen as rollover-21h entries).
- **Not built yet from the second request**: purged K-fold for rsi2, RSI exit-level plateau 65-80, permutation test p<0.01, WFE >= 0.5, friction test, MAE/Calmar for ema_scalp, adaptive vs static momentum by Sortino.
"""


def sign_flip_p(pnls, seed=0, reps=10000) -> float:
    rng = random.Random(seed)
    obs = statistics.fmean(pnls)
    hits = 0
    for _ in range(reps):
        s = sum(p if rng.random() < 0.5 else -p for p in pnls)
        if s / len(pnls) >= obs:
            hits += 1
    return hits / reps


def bootstrap_ci(pnls, seed=0, reps=2000):
    rng = random.Random(seed)
    n = len(pnls)
    means = sorted(statistics.fmean(rng.choice(pnls) for _ in range(n)) for _ in range(reps))
    return means[int(0.025 * reps)], means[int(0.975 * reps)]


def fmt_row(label, s):
    if s["n"] == 0:
        return f"| {label} | 0 | | | | | | | |"
    return (f"| {label} | {s['n']} | {s['win%']:.1f} | {s['avg_win']:.2f} | {s['avg_loss']:.2f} | "
            f"{fmt_pf(s['pf'])} | {s['net']:.2f} | {s['max_dd']:.2f} | {s['expect']:.3f} |")


def main() -> None:
    m1_all = load_m1_csv(ROOT / "data" / "m1" / "XAUUSD_2026_M1_mid.csv")
    h2_bars = [b for b in m1_all if H2_START <= b.ts < H2_END]
    out_dir = ROOT / "data" / "diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    L = ["# 2026-07-01 .. 2026-12-27 (UTC): diagnostics", "",
         "Data: 2026 Dukascopy ticks -> M1 mid (data/m1). Default config per engine: sl 1.5 ATR, rr 2, spread measured "
         "(London 0.57, NY 0.61, Asia 0.71, rollover 0.74; 0.25 in the secondary table). Trades counted by entry time.", ""]
    engines = list(ENGINE_SPECS)
    tf_of = {e: ENGINE_SPECS[e][0] for e in engines}
    all_trades = {}
    for e in engines:
        tf = tf_of[e]
        extra = {"grad_exit": False} if e == "gradient_engine" else ({"rsi2_exit": "none"} if e == "rsi2" else {})
        res = backtest(m1_all, e, tf, sl_atr=DEFAULT_SL, rr=DEFAULT_RR, spread=0.25,
                       opts=Options(spread_model="measured", **extra))
        trades = [t for t in res.trades if H2_START <= t.entry_ts < H2_END]
        all_trades[e] = trades
        with open(out_dir / f"trades_{e}_H2.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["side", "entry_utc", "entry", "exit_utc", "exit", "reason", "pnl", "gross", "spread_cost",
                        "atr", "sl", "tp", "mfe", "mae", "bars", "session"])
            for t in trades:
                w.writerow([t.side, utc(t.entry_ts).isoformat(), t.entry, utc(t.exit_ts).isoformat(), t.exit, t.reason,
                            t.pnl, t.gross, t.spread_cost, t.atr, t.sl, t.tp, t.mfe, t.mae, t.bars_held, session(t.entry_ts)])

    # ---- 1. per-month tables
    L += ["## 1. Per month, default config, measured spread", ""]
    for e in engines:
        trades = all_trades[e]
        L += [f"### {e} ({tf_of[e]})", "",
              "| month | trades | win% | avg win | avg loss | PF | net | max DD | expectancy/trade |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
        months = sorted({utc(t.entry_ts).strftime("%Y-%m") for t in trades})
        for m in months:
            sub = [t for t in trades if utc(t.entry_ts).strftime("%Y-%m") == m]
            L.append(fmt_row(m, stats(sub)))
        L.append(fmt_row("**H2 total**", stats(trades)))
        s = stats(trades)
        if s["n"]:
            L += ["", f"Exits: {fmt_exits(s['exits'])}. Mean hold {s['avg_bars']:.1f} bars. "
                  f"Gross move {s['gross']:.2f} vs spread+slippage {s['spread']:.2f} (price units, summed over trades). "
                  f"Longest losing streak {s['max_loss_streak']}."]
        L.append("")

    # ---- 2. secondary: flat 0.25
    L += ["## 2. H2 total with flat 0.25 spread (review's optimistic figure)", "",
          "| engine | trades | win% | avg win | avg loss | PF | net | max DD | expectancy |", "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for e in engines:
        extra = {"grad_exit": False} if e == "gradient_engine" else ({"rsi2_exit": "none"} if e == "rsi2" else {})
        res = backtest(m1_all, e, tf_of[e], sl_atr=DEFAULT_SL, rr=DEFAULT_RR, spread=0.25, opts=Options(**extra))
        tr = [t for t in res.trades if H2_START <= t.entry_ts < H2_END]
        L.append(fmt_row(e, stats(tr)))
    L.append("")

    # ---- 3. losses
    L += ["## 3. Losing trades: why they lost (default config, measured spread)", ""]
    for e in engines:
        losers = [t for t in all_trades[e] if t.pnl <= 0]
        if not losers:
            continue
        classes = {}
        for t in losers:
            classes.setdefault(loss_class(t), []).append(t)
        L += [f"### {e}: {len(losers)} losing of {len(all_trades[e])}", "",
              "| class | count | share of losses | total loss | mean ATR at entry | mean spread/ATR | sessions |",
              "|---|---:|---:|---:|---:|---:|---|"]
        for c, ts in sorted(classes.items(), key=lambda kv: -len(kv[1])):
            tot = sum(t.pnl for t in ts)
            sp = statistics.fmean(t.spread_cost / t.atr for t in ts if t.atr)
            sess = {}
            for t in ts:
                sess[session(t.entry_ts)] = sess.get(session(t.entry_ts), 0) + 1
            sess_s = ", ".join(f"{k} {v}" for k, v in sorted(sess.items(), key=lambda kv: -kv[1]))
            L.append(f"| {c} | {len(ts)} | {100 * len(ts) / len(losers):.1f}% | {tot:.2f} | "
                     f"{statistics.fmean(t.atr for t in ts):.2f} | {sp:.2f} | {sess_s} |")
        wins = [t for t in all_trades[e] if t.pnl > 0]
        if wins:
            L.append("")
            L.append(f"Spread/ATR of winners {statistics.fmean(t.spread_cost / t.atr for t in wins if t.atr):.2f} vs "
                     f"losers {statistics.fmean(t.spread_cost / t.atr for t in losers if t.atr):.2f}.")
        L.append("")

    # ---- 4. wins and luck
    L += ["## 4. Winning trades: normal or luck?", "",
          "Luck tests per engine (default config, measured spread): sign-flip p-value for mean trade pnl "
          "(p < 0.05 means the mean is unlikely under random sign), and 95% bootstrap CI for the mean. "
          "Also the share of winners in months where that engine lost money.", "",
          "| engine | trades | mean pnl | 95% CI (bootstrap) | sign-flip p | winners in losing months | winner classes |",
          "|---|---:|---:|---|---:|---:|---|"]
    for e in engines:
        tr = all_trades[e]
        if len(tr) < 5:
            L.append(f"| {e} | {len(tr)} | | | | | too few trades |")
            continue
        pnls = [t.pnl for t in tr]
        lo, hi = bootstrap_ci(pnls)
        p = sign_flip_p(pnls)
        month_net = {}
        for t in tr:
            k = utc(t.entry_ts).strftime("%Y-%m")
            month_net[k] = month_net.get(k, 0.0) + t.pnl
        wins = [t for t in tr if t.pnl > 0]
        in_losing = sum(1 for t in wins if month_net[utc(t.entry_ts).strftime("%Y-%m")] < 0)
        cls = {}
        for t in wins:
            cls[win_class(t)] = cls.get(win_class(t), 0) + 1
        cls_s = "; ".join(f"{k}: {v}" for k, v in sorted(cls.items(), key=lambda kv: -kv[1]))
        L.append(f"| {e} | {len(tr)} | {statistics.fmean(pnls):.3f} | [{lo:.3f}, {hi:.3f}] | {p:.3f} | "
                 f"{in_losing}/{len(wins)} | {cls_s} |")
    L.append("")

    # ---- 5. walk-forward gate on H2
    L += ["## 5. Walk-forward gate on H2 (60d IS / 20d OOS, step 20d, grid as in validate_12m)", "",
          "Gate: OOS PF > 1.15 in more than 60% of windows. With 6 windows this means at least 4.", ""]
    for spread_model, spread in (("measured", 0.0), ("flat", 0.25)):
        L += [f"### spread: {spread_model}", "",
              "| engine | window (IS end) | IS-chosen params | IS PF | OOS PF | OOS n | OOS net | verdict |",
              "|---|---|---|---:|---:|---:|---:|---|"]
        for e in engines:
            tf, variants = ENGINE_SPECS[e]
            rows = walk(h2_bars, e, tf, variants, spread_model, spread)
            pfs = [r[3] for r in rows if r[3] is not None]
            passed = sum(1 for p in pfs if p > 1.15)
            for d, lab, ispf, oospf, n, nt in rows:
                verdict = "-" if oospf is None else ("pass" if oospf > 1.15 else ("marginal" if oospf >= 1 else "loss"))
                L.append(f"| {e} | {d} | {lab} | {fmt_pf(ispf) if ispf is not None else '-'} | "
                         f"{fmt_pf(oospf) if oospf is not None else '-'} | {n} | {nt:.2f} | {verdict} |")
            ok = len(pfs) > 0 and passed / len(pfs) > 0.60
            L.append(f"| **{e} total** | | | | | | | **{passed}/{len(pfs)} pass -> {'GATE PASS' if ok else 'GATE FAIL'}** |")
        L.append("")

    L.insert(L.index("## 1. Per month, default config, measured spread"), KNOWN_PROBLEMS)
    out = ROOT / "reports" / "diagnostics_2026H2.md"
    out.write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
