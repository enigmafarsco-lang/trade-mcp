#!/usr/bin/env python3
"""Phase-1 diagnostic screening of 6 FX symbols using the downloaded M1 data.

Protocol supplied by the operator (SYMBOL-SCREENING v0.1):
  * Same DNA as FROZEN_V2 Arm B: counter-H1 entry + pyramid + basket VWAP+δ exit
  * r_gold = 50 pips / median(ATR_H1_gold), computed from downloaded gold M1
  * δ_symbol = r_gold * median(ATR_H1_symbol), fitted on TRAIN only (walk-forward)
  * DD_KILL = -$15,000 account-level unchanged; legs_block = 16 unchanged
  * FROZEN_V2 gold lock untouched; no paper/live orders

Corrections to the draft kit (honest accounting, no lookahead):
  * H1 trend uses CLOSED H1 bars only (bar_close <= t)
  * bid/ask entries and exits use the real <SPREAD> column; spread is therefore
    NOT charged a second time (only 0.3 pip slippage per leg)
  * USD-per-pip is derived from the downloaded data (quote conversion), not
    assumed to be $10 for cross pairs
  * δ is frozen from TRAIN ATR before evaluating TEST

Data: data/symbol_screen/ (created by scripts/download_symbol_screen.py from
public GitHub repository ankushchhajed7-cmd/INVESTOR-ID, Exness-MT5Trial17).
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "symbol_screen"
CANDIDATES = ["EURGBP", "AUDNZD", "EURUSD", "USDCAD", "AUDUSD", "GBPUSD"]
CONVERSION = {"USD": "USD", "EUR": "EURUSD", "GBP": "GBPUSD", "AUD": "AUDUSD",
              "NZD": "NZDUSD", "CAD": "USDCAD", "CHF": "USDCHF", "JPY": "USDJPY"}
INVERTED_QUOTES = {"CAD", "CHF", "JPY"}
PIP_GOLD = 0.1          # FROZEN_V2 pip=$0.1 -> 50 pips = $5.00
PIP_FX = 0.0001
DELTA_GOLD_PIPS = 50.0
SLIPPAGE_PIPS = 0.3
VOL = 0.01              # per leg, same as FROZEN_V2
DD_KILL_USD = -15000.0
LEGS_BLOCK = 16
H1_EMA = 20
H1_THRESH_PIPS = 1.0    # screening kit threshold (gold frozen gate = 10 pips)
THROW_ATR_RATIO = 0.6
WIN = 60
SPLIT = "2026-10-01"
PASS_PF_BOTH = 1.2
PASS_PF_TEST = 1.5
PASS_DELTA_HIT_PCT = 55.0
PASS_SPREAD_DELTA_PCT = 35.0


@dataclass
class SymbolData:
    symbol: str
    df: pd.DataFrame
    meta: dict[str, Any]
    pip: float
    usd_per_pip: float
    h1: pd.DataFrame


def load(symbol: str, data_dir: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    df = pd.read_csv(data_dir / f"{symbol}_m1.csv.gz", parse_dates=["time"])
    meta = json.loads((data_dir / f"{symbol}_meta.json").read_text(encoding="utf-8"))
    return df, meta


def h1_table(df: pd.DataFrame, pip: float, thresh_pips: float) -> pd.DataFrame:
    g = df.set_index("time").resample("1h")
    h1 = pd.DataFrame({"high": g["high"].max(), "low": g["low"].min(),
                       "close": g["close"].last()}).dropna().reset_index()
    h1["atr14"] = (h1["high"] - h1["low"]).rolling(14).mean()
    h1["bar_close"] = h1["time"] + pd.Timedelta(hours=1)
    closes = h1["close"].to_numpy(dtype=float)
    k = 2.0 / (H1_EMA + 1)
    ema = np.empty(len(closes), dtype=float)
    e = closes[0]
    for i, c in enumerate(closes):
        e = c * k + e * (1.0 - k)
        ema[i] = e
    s = pd.Series(closes)
    ma20 = s.rolling(20).mean().to_numpy()
    diff = np.full(len(closes), np.nan)
    diff[19:] = ema[19:] - ma20[19:]
    thr = thresh_pips * pip
    h1["trend"] = np.where(np.isnan(diff), "FLAT",
                           np.where(diff > thr, "BULL",
                                    np.where(diff < -thr, "BEAR", "FLAT")))
    return h1


def pip_for(symbol: str) -> float:
    return PIP_GOLD if symbol == "XAUUSD" else (0.01 if "JPY" in symbol else PIP_FX)


def usd_per_pip_for(symbol: str, metas: dict[str, dict[str, Any]],
                    dfs: dict[str, pd.DataFrame]) -> float:
    """USD value of 1 pip per 1.0 standard lot (100k FX units / 100 oz gold)."""
    if symbol == "XAUUSD":
        return 10.0     # 100 oz * $0.1
    quote = symbol[3:]
    conv = CONVERSION[quote]
    rate = 1.0 if conv == "USD" else float(dfs[conv]["close"].median())
    unit_usd = (1.0 / rate) if quote in INVERTED_QUOTES else rate
    return 100000.0 * pip_for(symbol) * unit_usd


def run_window(sd: SymbolData, t0: pd.Timestamp, t1: pd.Timestamp,
               delta_pips: float, slippage_pips: float = SLIPPAGE_PIPS) -> dict[str, Any]:
    df = sd.df[(sd.df["time"] >= t0) & (sd.df["time"] < t1)].reset_index(drop=True)
    h1 = sd.h1
    ts = df["time"].to_numpy()
    op = df["open"].to_numpy(dtype=float)
    hi_all = df["high"].to_numpy(dtype=float)
    lo_all = df["low"].to_numpy(dtype=float)
    cl = df["close"].to_numpy(dtype=float)
    # <SPREAD> column is in broker points; point=1e-5 for FX (10 pts/pip),
    # 0.001 for XAUUSDm (100 pts per $0.1 pip).
    spread_pips = (df["spread"].to_numpy(dtype=float) * sd.meta["point"]) / sd.pip
    bc = h1["bar_close"].to_numpy()
    trend_arr = h1["trend"].to_numpy()
    atr_arr = h1["atr14"].to_numpy(dtype=float)
    j = np.searchsorted(bc, ts, side="right") - 1
    n = len(df)
    pip, usd = sd.pip, sd.usd_per_pip

    legs: list[dict[str, float]] = []
    direction: str | None = None
    gp = gl = equity = peak = maxdd = worst_float = 0.0
    n_baskets = n_legs = delta_hits = dd_kills = 0
    reasons: dict[str, int] = {}

    def close_basket(why: str, i: int) -> None:
        nonlocal legs, direction, gp, gl, equity, peak, maxdd, n_baskets, delta_hits, dd_kills
        if not legs:
            return
        sign = 1.0 if direction == "BUY" else -1.0
        exit_mid = float(cl[i])
        exit_fill = exit_mid - (spread_pips[i] * pip / 2.0 if direction == "BUY"
                                else -spread_pips[i] * pip / 2.0)
        basket_pnl = 0.0
        for leg in legs:
            pnl = (sign * (exit_fill - leg["entry"]) / pip * usd * VOL
                   - slippage_pips * usd * VOL)
            gp += max(pnl, 0.0)
            gl += max(-pnl, 0.0)
            basket_pnl += pnl
        equity += basket_pnl
        peak, maxdd = max(peak, equity), max(maxdd, peak - equity)
        n_baskets += 1
        reasons[why] = reasons.get(why, 0) + 1
        if why == "TP_DELTA":
            delta_hits += 1
        elif why == "DD_KILL":
            dd_kills += 1
        legs = []
        direction = None

    for i in range(WIN, n):
        jj = int(j[i])
        trend = str(trend_arr[jj]) if jj >= H1_EMA else "FLAT"
        atr_pips = (atr_arr[jj] / pip) if jj >= 0 and not math.isnan(atr_arr[jj]) else 0.0
        hi60 = float(np.max(hi_all[i - WIN:i + 1]))
        lo60 = float(np.min(lo_all[i - WIN:i + 1]))
        throw_up = (cl[i] - lo60) / pip
        throw_dn = (hi60 - cl[i]) / pip
        cand = None
        if trend == "BULL" and throw_up >= THROW_ATR_RATIO * max(atr_pips, 1.0):
            if cl[i] < op[i] and cl[i] < cl[i - 1]:
                cand = "SELL"
        elif (trend == "BEAR" and throw_dn >= THROW_ATR_RATIO * max(atr_pips, 1.0)
              and cl[i] > op[i] and cl[i] > cl[i - 1]):
            cand = "BUY"

        if cand is not None and len(legs) < LEGS_BLOCK:
            n_same = sum(1 for lg in legs if ("BUY" if lg["sign"] > 0 else "SELL") == cand)
            if (not legs) or (direction == cand and n_same >= 1):
                sign = 1.0 if cand == "BUY" else -1.0
                entry = cl[i] + sign * (spread_pips[i] * pip / 2.0)
                legs.append({"sign": sign, "entry": entry, "t": i})
                direction = cand
                n_legs += 1

        if legs:
            sign = 1.0 if direction == "BUY" else -1.0
            vwap = sum(lg["entry"] for lg in legs) / len(legs)  # equal 0.01 volume
            mid = float(cl[i])
            exit_mid_fill = mid - (spread_pips[i] * pip / 2.0 if direction == "BUY"
                                   else -spread_pips[i] * pip / 2.0)
            float_usd = sum(sign * (exit_mid_fill - lg["entry"]) / pip * usd * VOL
                            - slippage_pips * usd * VOL for lg in legs)
            worst_float = min(worst_float, float_usd)
            if float_usd <= DD_KILL_USD:
                close_basket("DD_KILL", i)
            elif sign * (exit_mid_fill - vwap) / pip >= delta_pips:
                close_basket("TP_DELTA", i)
    if legs:
        close_basket("END_OF_DATA", n - 1)

    return {
        "bars": n, "delta_pips": round(delta_pips, 2),
        "spread_med_pips": round(float(np.median(spread_pips)), 2) if n else 0.0,
        "spread_to_delta_pct": round(100 * float(np.median(spread_pips)) / delta_pips, 1)
                               if delta_pips > 0 and n else 0.0,
        "n_legs": n_legs, "n_baskets": n_baskets,
        "net_usd": round(equity, 2), "gp_legs_usd": round(gp, 2),
        "gl_legs_usd": round(gl, 2),
        "pf_legs": round(gp / gl, 2) if gl > 0 else 99.0,
        "maxdd_closed_usd": round(maxdd, 2), "worst_float_usd": round(worst_float, 2),
        "delta_hit_pct": round(100.0 * delta_hits / n_baskets, 1) if n_baskets else 0.0,
        "dd_kills": dd_kills, "reasons": reasons,
        "range_utc": [str(df["time"].iloc[0]), str(df["time"].iloc[-1])] if n else [],
    }


def robustness(symbols: list[str], r_gold: float, dfs: dict[str, pd.DataFrame],
               metas: dict[str, dict[str, Any]], args: argparse.Namespace) -> dict[str, Any]:
    """Out-of-sample stability checks for candidate symbols (still proxy only)."""
    out: dict[str, Any] = {"note": "diagnostic robustness only; NOT production GS",
                           "symbols": {}}
    splits = ["2026-09-15", "2026-10-01", "2026-10-15", "2026-11-01"]
    for sym in symbols:
        df, meta = dfs[sym], metas[sym]
        pip = pip_for(sym)
        sd = SymbolData(symbol=sym, df=df, meta=meta, pip=pip,
                        usd_per_pip=usd_per_pip_for(sym, metas, dfs),
                        h1=h1_table(df, pip, args.thresh_pips))
        t0, t1 = df["time"].iloc[0], df["time"].iloc[-1]
        entry: dict[str, Any] = {"splits": {}, "slippage": {}, "delta_scale": {},
                                 "test_halves": {}}
        for sp in splits:
            t_sp = pd.Timestamp(sp)
            tr_h1 = sd.h1[(sd.h1["bar_close"] > t0) & (sd.h1["bar_close"] <= t_sp)]
            atr = float(tr_h1["atr14"].median()) / pip
            delta = max(3.0, round(r_gold * atr, 1))
            tr = run_window(sd, t0, t_sp, delta)
            te = run_window(sd, t_sp, t1, delta)
            ok = bool(tr["pf_legs"] >= PASS_PF_BOTH and te["pf_legs"] >= PASS_PF_BOTH
                      and te["pf_legs"] >= PASS_PF_TEST
                      and te["delta_hit_pct"] >= PASS_DELTA_HIT_PCT
                      and te["spread_to_delta_pct"] <= PASS_SPREAD_DELTA_PCT)
            entry["splits"][sp] = {"delta": delta, "train_pf": tr["pf_legs"],
                                   "train_net": tr["net_usd"], "train_baskets": tr["n_baskets"],
                                   "test_pf": te["pf_legs"], "test_net": te["net_usd"],
                                   "test_baskets": te["n_baskets"],
                                   "spread_to_delta_pct": te["spread_to_delta_pct"],
                                   "pass": ok}
        t_sp = pd.Timestamp(SPLIT)
        tr_h1 = sd.h1[(sd.h1["bar_close"] > t0) & (sd.h1["bar_close"] <= t_sp)]
        atr = float(tr_h1["atr14"].median()) / pip
        delta = max(3.0, round(r_gold * atr, 1))
        for slip in (0.3, 1.0, 2.0):
            te = run_window(sd, t_sp, t1, delta, slippage_pips=slip)
            entry["slippage"][str(slip)] = {"test_pf": te["pf_legs"],
                                            "test_net": te["net_usd"]}
        for mult in (0.75, 1.0, 1.25):
            d2 = max(3.0, round(mult * r_gold * atr, 1))
            tr = run_window(sd, t0, t_sp, d2)
            te = run_window(sd, t_sp, t1, d2)
            entry["delta_scale"][str(mult)] = {"delta": d2, "train_pf": tr["pf_legs"],
                                               "test_pf": te["pf_legs"],
                                               "test_net": te["net_usd"]}
        mid = pd.Timestamp("2026-10-30")
        e1 = run_window(sd, t_sp, mid, delta)
        e2 = run_window(sd, mid, t1, delta)
        entry["test_halves"] = {
            "early": {"pf": e1["pf_legs"], "net": e1["net_usd"], "baskets": e1["n_baskets"]},
            "late": {"pf": e2["pf_legs"], "net": e2["net_usd"], "baskets": e2["n_baskets"]},
        }
        out["symbols"][sym] = entry
        print(f"\n=== robustness {sym} (δ={delta}) ===")
        for sp, v in entry["splits"].items():
            print(f"  split {sp}: TRAIN PF {v['train_pf']:6.2f} ({v['train_baskets']:3d} b) | "
                  f"TEST PF {v['test_pf']:6.2f} ({v['test_baskets']:3d} b) pass={v['pass']}")
        print("  slippage: " + " | ".join(f"{k}p -> PF {v['test_pf']:.2f}"
                                          for k, v in entry["slippage"].items()))
        print("  δ scale : " + " | ".join(f"×{k} ({v['delta']}p) -> "
                                          f"TR {v['train_pf']:.2f}/TE {v['test_pf']:.2f}"
                                          for k, v in entry["delta_scale"].items()))
        print(f"  test halves: early PF {entry['test_halves']['early']['pf']:.2f} "
              f"| late PF {entry['test_halves']['late']['pf']:.2f}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", type=Path, default=DATA)
    ap.add_argument("--split", default=SPLIT)
    ap.add_argument("--thresh-pips", type=float, default=H1_THRESH_PIPS)
    ap.add_argument("--all", action="store_true",
                    help="screen every forex pair downloaded in data_dir")
    ap.add_argument("--robust", action="store_true",
                    help="run split/cost/delta robustness checks on candidate symbols")
    ap.add_argument("--symbols", default="",
                    help="comma-separated symbols for --robust (default: all PASS from --all report)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()
    if args.out is None:
        args.out = DATA / ("robustness_report.json" if args.robust else
                           "screening_report_all.json" if args.all else
                           "screening_report.json")

    manifest = json.loads((args.data_dir / "manifest.json").read_text(encoding="utf-8"))
    available = sorted(s for s in manifest["symbols"] if s != "XAUUSD")
    targets = available if args.all else CANDIDATES
    if args.robust:
        if args.symbols:
            targets = [s.strip() for s in args.symbols.split(",") if s.strip()]
        else:
            full = json.loads((DATA / "screening_report_all.json").read_text(encoding="utf-8"))
            targets = [s for s, v in full["symbols"].items() if v["verdict"] == "PASS"]
    needed = sorted({"XAUUSD"} | (set(CONVERSION.values()) - {"USD"}) | set(targets))
    dfs, metas = {}, {}
    for s in needed:
        dfs[s], metas[s] = load(s, args.data_dir)
    split = pd.Timestamp(args.split)

    # r_gold from downloaded gold M1 bars (same source/broker as all FX symbols).
    gold_pip = PIP_GOLD
    gold_h1 = h1_table(dfs["XAUUSD"], gold_pip, args.thresh_pips)
    gold_atr_med_pips = float(gold_h1["atr14"].median()) / gold_pip
    r_gold = DELTA_GOLD_PIPS / gold_atr_med_pips
    print(f"r_gold = {DELTA_GOLD_PIPS:.1f} / median(ATR_H1_gold={gold_atr_med_pips:.2f} pips)"
          f" = {r_gold:.4f}  (XAUUSDm Exness-MT5Trial17, pip=$0.1) | "
          f"symbols={len(targets)} split={args.split}")
    if args.robust:
        rep = robustness(targets, r_gold, dfs, metas, args)
        rep["r_gold"] = round(r_gold, 6)
        args.out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"\nreport -> {args.out}")
        return 0

    report: dict[str, Any] = {
        "protocol": "SYMBOL-SCREENING v0.1 (diagnostic, pre-locked criteria)",
        "source": "github:ankushchhajed7-cmd/INVESTOR-ID data/m1 (Exness-MT5Trial17)",
        "scope": "all_forex" if args.all else "phase1_six",
        "split": args.split, "h1_thresh_pips": args.thresh_pips,
        "r_gold": round(r_gold, 6), "median_atr_h1_gold_pips": round(gold_atr_med_pips, 2),
        "criteria": {"pf_both": PASS_PF_BOTH, "pf_test": PASS_PF_TEST,
                     "delta_hit_pct": PASS_DELTA_HIT_PCT,
                     "spread_to_delta_pct": PASS_SPREAD_DELTA_PCT,
                     "dd_kill_usd": DD_KILL_USD, "legs_block": LEGS_BLOCK},
        "symbols": {},
    }
    print(f"{'SYM':8s} {'δ(p)':>6s} {'sp/δ%':>6s} | "
          f"{'TRAIN net':>10s} {'PF':>6s} {'hit%':>5s} | "
          f"{'TEST net':>10s} {'PF':>6s} {'hit%':>5s} {'float':>9s}  VERDICT")
    for sym in targets:
        df, meta = dfs[sym], metas[sym]
        pip = pip_for(sym)
        sd = SymbolData(symbol=sym, df=df, meta=meta, pip=pip,
                        usd_per_pip=usd_per_pip_for(sym, metas, dfs),
                        h1=h1_table(df, pip, args.thresh_pips))
        t0, t1 = df["time"].iloc[0], df["time"].iloc[-1]
        # δ fitted on TRAIN ATR only, then frozen for TEST (no lookahead).
        train_h1 = sd.h1[(sd.h1["bar_close"] > t0) & (sd.h1["bar_close"] <= split)]
        atr_train_pips = float(train_h1["atr14"].median()) / pip
        delta_pips = max(3.0, round(r_gold * atr_train_pips, 1))
        tr = run_window(sd, t0, split, delta_pips)
        te = run_window(sd, split, t1, delta_pips)
        reasons_ok = (tr["pf_legs"] >= PASS_PF_BOTH and te["pf_legs"] >= PASS_PF_BOTH
                      and te["pf_legs"] >= PASS_PF_TEST
                      and te["delta_hit_pct"] >= PASS_DELTA_HIT_PCT
                      and te["spread_to_delta_pct"] <= PASS_SPREAD_DELTA_PCT)
        verdict = "PASS" if reasons_ok else "REJECT"
        row = {"delta_pips": delta_pips, "atr_h1_train_pips": round(atr_train_pips, 2),
               "usd_per_pip_lot": round(sd.usd_per_pip, 3),
               "train": tr, "test": te, "verdict": verdict}
        report["symbols"][sym] = row
        print(f"{sym:8s} {delta_pips:6.2f} {te['spread_to_delta_pct']:6.1f} | "
              f"{tr['net_usd']:10.2f} {tr['pf_legs']:6.2f} {tr['delta_hit_pct']:5.1f} | "
              f"{te['net_usd']:10.2f} {te['pf_legs']:6.2f} {te['delta_hit_pct']:5.1f} "
              f"{te['worst_float_usd']:9.2f}  {verdict}")
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\nreport -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
