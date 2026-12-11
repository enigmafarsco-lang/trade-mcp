#!/usr/bin/env python3
"""Multi-symbol audit of the pristine Champions mother engine on REAL Alpari MT5 data.

Research only; ORDERS=0. No trading, no orders, no login.

Data contract (produced by ExportSymbolsM1.mq5, corrected version):
  <SYMBOL>_m1_2024_2026.csv[.gz]  columns:
      time_utc,open,high,low,close,tick_volume,spread_points,spread_price
      (bid OHLC; spread_price = MqlRates.spread * SYMBOL_POINT, per bar)
  <SYMBOL>_m1_2024_2026.spec.json  real MT5 symbol specification.

Differences vs the public-data audit (multi_symbol_champion_audit.py):
  * real per-bar spread from the broker export (not a constant scenario);
  * real spec (contract/tick) from MT5; tick_value converted to USD with a
    static prior-year median FX rate when the profit currency is not USD
    (same documented device the public audit used for USD/CAD);
  * configuration C's spread terms use the prior-year MEDIAN spread_price;
  * an extra run per test year: C under spread x2 (stress).

Configurations (identical parameters to the public audit):
  A. gold_literal_fixed001      literal gold transfer, fixed 0.01 lot
  B. gold_literal_risk15        same, engine risk sizing 1.5% (0.01..0.10)
  C. relative_adaptive_fixed001 prior-year calibrated relative caps, 0.01 lot
  C_stress                      C with every bar's spread doubled

The engine starts cold at each test-year boundary, exactly as in the public
audit, so numbers stay comparable. 2026 is year-to-date of the export.

Examples
--------
  python3 alpari_champion_audit.py \
      --data-dir "/path/to/MQL5/Files" \
      --out ~/alpari_champion_audit_2025_2026.json --workers 8
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import statistics as stats
import sys
import time
from array import array
from bisect import bisect_left
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
KIT = HERE.parent / "research" / "champions_upgrade"
sys.path.insert(0, str(KIT / "snapshot" / "src"))
sys.path.insert(0, str(KIT))

from replay import replay  # noqa: E402
from trade_mcp.champions_paper_engine import ChampionsPaperEngine  # noqa: E402
from trade_mcp.m1_momentum import atr_series  # noqa: E402

DEFAULT_SYMBOLS = [
    "XAUUSD_i", "XAGUSD_i", "WTI_i", "BRN_i",
    "NAS100_i", "US500_i", "US30_i", "GER40_i", "JP225_i",
    "EURUSD_i", "GBPUSD_i", "AUDUSD_i", "NZDUSD_i", "USDCAD_i",
    "USDCHF_i", "USDJPY_i", "EURJPY_i", "GBPJPY_i", "EURGBP_i",
    "BITCOIN_i", "ETHEREUM_i",
]

# USD value of 1 unit of profit currency, from a reference pair's median close:
#   ("pair", invert?) -> rate = median or 1/median
USD_RATE_REF = {
    "JPY": ("USDJPY_i", True),
    "CHF": ("USDCHF_i", True),
    "CAD": ("USDCAD_i", True),
    "GBP": ("GBPUSD_i", False),
    "EUR": ("EURUSD_i", False),
    "AUD": ("AUDUSD_i", False),
    "NZD": ("NZDUSD_i", False),
}


# --------------------------------------------------------------------------- data
class SymbolData:
    """One symbol's full export held as flat columns; year slices on demand."""

    def __init__(self, symbol: str, data_dir: Path):
        self.symbol = symbol
        csv_path = data_dir / f"{symbol}_m1_2024_2026.csv"
        gz_path = data_dir / f"{symbol}_m1_2024_2026.csv.gz"
        self.path = csv_path if csv_path.exists() else gz_path
        self.spec_path = data_dir / f"{symbol}_m1_2024_2026.spec.json"
        self.ts: array = array("d")
        self.o: array = array("d")
        self.h: array = array("d")
        self.l: array = array("d")
        self.c: array = array("d")
        self.v: array = array("d")
        self.sp: array = array("d")
        self.bad_rows = 0
        self.dupe_rows = 0
        self._median_close_cache: dict[int, float] = {}

    def load(self) -> None:
        opener = gzip.open if str(self.path).endswith(".gz") else open
        last_ts = -1.0
        with opener(self.path, "rt", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if not header:
                raise ValueError(f"empty file: {self.path}")
            idx = {name.strip().lower(): i for i, name in enumerate(header)}
            need = ["time_utc", "open", "high", "low", "close", "spread_price"]
            if any(k not in idx for k in need):
                raise ValueError(f"unexpected header in {self.path}: {header}")
            ti, oi, hi, li, ci = (idx["time_utc"], idx["open"], idx["high"],
                                  idx["low"], idx["close"])
            vi = idx.get("tick_volume", idx.get("volume"))
            si = idx["spread_price"]
            for row in reader:
                if not row:
                    continue
                try:
                    ts = datetime.strptime(row[ti].strip(), "%Y-%m-%d %H:%M:%S") \
                        .replace(tzinfo=timezone.utc).timestamp()
                    vals = (float(row[oi]), float(row[hi]), float(row[li]),
                            float(row[ci]),
                            float(row[vi]) if vi is not None and row[vi] else 0.0,
                            float(row[si]))
                except (ValueError, IndexError):
                    self.bad_rows += 1
                    continue
                if ts <= last_ts:  # duplicate / out-of-order guard
                    self.dupe_rows += 1
                    continue
                last_ts = ts
                self.ts.append(ts)
                self.o.append(vals[0]); self.h.append(vals[1]); self.l.append(vals[2])
                self.c.append(vals[3]); self.v.append(vals[4]); self.sp.append(vals[5])
        if not len(self.ts):
            raise ValueError(f"no usable bars in {self.path}")

    def year_slice(self, year: int) -> tuple[list[list[float]], list[float]]:
        start = datetime(year, 1, 1, tzinfo=timezone.utc).timestamp()
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp()
        a = bisect_left(self.ts, start)
        b = bisect_left(self.ts, end)
        bars = [[self.ts[i], self.o[i], self.h[i], self.l[i], self.c[i], self.v[i]]
                for i in range(a, b)]
        spreads = [self.sp[i] for i in range(a, b)]
        return bars, spreads

    def median_close(self, year: int) -> float:
        if year not in self._median_close_cache:
            start = datetime(year, 1, 1, tzinfo=timezone.utc).timestamp()
            end = datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp()
            a = bisect_left(self.ts, start)
            b = bisect_left(self.ts, end)
            self._median_close_cache[year] = stats.median(self.c[a:b]) if b > a else 0.0
        return self._median_close_cache[year]

    def spec_json(self) -> dict[str, Any]:
        return json.loads(self.spec_path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- helpers
def resample(bars: list[list[float]], seconds: int) -> list[list[float]]:
    out: list[list[float]] = []
    cur: list[float] | None = None
    count = 0
    for b in bars:
        key = int(b[0] // seconds * seconds)
        if cur is None or int(cur[0]) != key:
            if cur is not None and count >= max(2, seconds // 60 - 1):
                out.append(cur)
            cur = [float(key), b[1], b[2], b[3], b[4], b[5]]
            count = 1
        else:
            cur[2] = max(cur[2], b[2])
            cur[3] = min(cur[3], b[3])
            cur[4] = b[4]
            cur[5] += b[5]
            count += 1
    if cur is not None and count >= max(2, seconds // 60 - 1):
        out.append(cur)
    return out


def _quantile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    pos = (len(s) - 1) * q
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    if lo == hi:
        return s[lo]
    return s[lo] * (hi - pos) + s[hi] * (pos - lo)


def trade_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0, "net_after_cost_usd": 0.0, "gross_usd": 0.0,
                "commission_usd": 0.0, "pf": None, "win_rate_pct": None,
                "expectancy_r_after_cost": None, "max_dd_usd_after": 0.0,
                "net_without_best_trade_usd": 0.0, "best_trade_usd": 0.0,
                "worst_trade_usd": 0.0, "avg_volume": None}
    after = [float(t["net_after_cost_usd"]) for t in trades]
    gross = [float(t["net_pnl_usd"]) for t in trades]
    wins = [p for p in after if p > 0]
    losses = [p for p in after if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    eq = peak = dd = 0.0
    for p in after:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    rs = [float(t["r_after_cost"]) for t in trades if t.get("r_after_cost") is not None]
    best = max(after)
    return {
        "trades": len(trades),
        "net_after_cost_usd": round(sum(after), 4),
        "gross_usd": round(sum(gross), 4),
        "commission_usd": round(sum(float(t.get("commission_usd", 0.0)) for t in trades), 4),
        "pf": round(gp / gl, 4) if gl > 0 else (99.0 if gp > 0 else None),
        "win_rate_pct": round(100.0 * len(wins) / len(after), 2),
        "expectancy_r_after_cost": round(sum(rs) / len(rs), 4) if rs else None,
        "max_dd_usd_after": round(dd, 4),
        "net_without_best_trade_usd": round(sum(after) - best, 4),
        "best_trade_usd": round(best, 4),
        "worst_trade_usd": round(min(after), 4),
        "avg_volume": round(sum(float(t["volume"]) for t in trades) / len(trades), 4),
    }


def split_metrics(trades: list[dict[str, Any]], start_ts: float, end_ts: float) -> dict[str, Any]:
    mid = start_ts + (end_ts - start_ts) / 2.0
    by_open = sorted(trades, key=lambda t: float(t.get("opened_at", 0)))
    first = [t for t in by_open if float(t.get("opened_at", 0)) < mid]
    second = [t for t in by_open if float(t.get("opened_at", 0)) >= mid]
    return {"first_half_by_open_time": trade_metrics(first),
            "second_half_by_open_time": trade_metrics(second),
            "midpoint_utc": datetime.fromtimestamp(mid, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")}


def engine_split(trades: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for t in trades:
        key = "M5" if str(t.get("engine", "")).startswith("M5") else "H1"
        out.setdefault(key, []).append(t)
    return {k: trade_metrics(v) for k, v in sorted(out.items())}


def verdict(full: dict[str, Any], halves: dict[str, Any], stress_net: float | None) -> str:
    h1 = halves["first_half_by_open_time"]
    h2 = halves["second_half_by_open_time"]
    checks = {
        "net>0": full["net_after_cost_usd"] > 0,
        "PF>=1.25": (full["pf"] or 0) >= 1.25,
        "n>=30": full["trades"] >= 30,
        "without_best>0": full["net_without_best_trade_usd"] > 0,
        "both_halves>0": h1["net_after_cost_usd"] > 0 and h2["net_after_cost_usd"] > 0,
    }
    if stress_net is not None:
        checks["stress_net>0"] = stress_net > 0
    failed = [k for k, v in checks.items() if not v]
    if not failed:
        return "QUALIFIES"
    return "not_qualified: " + ",".join(failed) + f" (passed {len(checks) - len(failed)}/{len(checks)})"


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- per-symbol work
def build_engine_spec(raw: dict[str, Any], usd_rate: float) -> dict[str, Any]:
    """MT5 spec -> engine spec, tick_value expressed in USD (static conversion)."""
    return {
        "symbol": raw["symbol"],
        "point": float(raw["point"]),
        "digits": int(raw["digits"]),
        "currency_profit": raw.get("currency_profit", "USD"),
        "trade_contract_size": float(raw["trade_contract_size"]),
        "trade_tick_size": float(raw["trade_tick_size"]),
        "trade_tick_value": float(raw["trade_tick_value"]) * usd_rate,
        "trade_calc_mode": int(raw.get("trade_calc_mode", 0)),
        "volume_min": float(raw.get("volume_min", 0.01)),
        "volume_max": float(raw.get("volume_max", 50.0)),
        "volume_step": float(raw.get("volume_step", 0.01)),
    }


def calibration(cal_bars: list[list[float]], cal_spreads: list[float],
                spec: dict[str, Any], symbol: str) -> dict[str, Any]:
    closes = [b[4] for b in cal_bars]
    probe = ChampionsPaperEngine(spec=spec, symbol=symbol,
                                 enable_accel_engines=False, fixed_lot=0.01)
    mult = float(probe.multiplier)
    m5_atrs = [a for a in atr_series(resample(cal_bars, 300), 14) if a]
    h1_atrs = [a for a in atr_series(resample(cal_bars, 3600), 14) if a]
    return {
        "bars": len(cal_bars),
        "median_close": stats.median(closes) if closes else 0.0,
        "median_spread_price": stats.median(cal_spreads) if cal_spreads else 0.0,
        "multiplier_usd_per_price_unit_per_lot": mult,
        "m5_atr14_median": stats.median(m5_atrs) if m5_atrs else 0.0,
        "h1_atr14_median": stats.median(h1_atrs) if h1_atrs else 0.0,
        "h1_atr14_p90": _quantile(h1_atrs, 0.90),
    }


def adaptive_caps(cal: dict[str, Any]) -> dict[str, float]:
    """Same formulas as the public audit; spread = prior-year median spread_price."""
    mult = float(cal["multiplier_usd_per_price_unit_per_lot"])
    spread = float(cal["median_spread_price"])
    m5_dist = max(float(cal["m5_atr14_median"]) * 3.5, spread * 6.0)
    m5_usd = min(12.0, max(1.5, m5_dist * 0.01 * mult))
    h1_dist = max(float(cal["h1_atr14_p90"]) * 2.5, spread * 4.0)
    h1_usd = min(50.0, max(2.5, h1_dist * 0.01 * mult))
    return {"m5_base_stop_usd_001": round(m5_usd, 4),
            "h1_base_stop_usd_001": round(h1_usd, 4)}


def run_one(*, symbol: str, year: int, config: str, spread_multiplier: float,
            bars: list[list[float]], spreads: list[float], spec: dict[str, Any],
            cal: dict[str, Any], commission: float, capital: float,
            keep_trades: bool) -> dict[str, Any]:
    kw: dict[str, Any] = dict(symbol=symbol, spec=spec,
                              enable_accel_engines=False,
                              initial_capital_usd=capital)
    if config == "gold_literal_fixed001":
        kw.update(fixed_lot=0.01, min_h1_atr=5.0,
                  m5_base_stop_usd_001=12.0, h1_base_stop_usd_001=25.0)
        param_note = "literal gold: ATR gate 5.0 price units; caps $12/$25 per 0.01 lot; fixed 0.01"
    elif config == "gold_literal_risk15":
        kw.update(risk_pct=1.5, min_h1_atr=5.0,
                  m5_base_stop_usd_001=12.0, h1_base_stop_usd_001=25.0)
        param_note = "literal gold parameters; risk sizing 1.5% (0.01..0.10, DD governor 12%)"
    elif config in ("relative_adaptive_fixed001", "relative_adaptive_stress2"):
        caps = adaptive_caps(cal)
        kw.update(fixed_lot=0.01,
                  min_h1_atr=round(float(cal["median_close"]) * 0.0015, 8), **caps)
        param_note = (f"relative: ATR gate=prior median*0.0015; caps from prior-year ATR/spread; "
                      f"fixed 0.01; caps={caps}")
    else:
        raise ValueError(config)

    factory = lambda: ChampionsPaperEngine(**kw)  # noqa: E731
    t0 = time.time()
    res = replay(bars, spreads, engine_factory=factory, commission_per_lot=commission)
    elapsed = round(time.time() - t0, 2)
    trades = res.trades
    start_ts = bars[0][0] if bars else 0.0
    end_ts = bars[-1][0] + 60.0 if bars else 0.0
    halves = split_metrics(trades, start_ts, end_ts)
    full = trade_metrics(trades)
    nonpos = sum(1 for s in spreads if s <= 0)
    out = {
        "symbol": symbol,
        "year": year,
        "config": config,
        "ok": True,
        "parameter_note": param_note,
        "engine_parameters": {
            "min_h1_atr": kw.get("min_h1_atr"),
            "m5_base_stop_usd_001": kw.get("m5_base_stop_usd_001"),
            "h1_base_stop_usd_001": kw.get("h1_base_stop_usd_001"),
            "fixed_lot": kw.get("fixed_lot"),
            "risk_pct": kw.get("risk_pct"),
            "initial_capital_usd": capital,
            "commission_per_lot_usd": commission,
            "spread_multiplier": spread_multiplier,
            "spread_basis": "real per-bar spread_price from MT5 export (x2 in stress run)",
        },
        "spec_used": spec,
        "calibration_prior_year": cal,
        "data": {"bars": len(bars),
                 "first_utc": datetime.fromtimestamp(bars[0][0], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if bars else None,
                 "last_utc": datetime.fromtimestamp(bars[-1][0], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if bars else None,
                 "median_spread_price": round(stats.median(spreads), 8) if spreads else 0.0,
                 "pct_spread_nonpositive": round(100.0 * nonpos / len(spreads), 3) if spreads else 0.0},
        "summary": full,
        "qualification_without_stress": verdict(full, halves, None),
        "halves": halves,
        "by_engine": engine_split(trades),
        "silence_top": dict(sorted(res.silence.items(), key=lambda kv: -kv[1])[:12]),
        "elapsed_s": elapsed,
    }
    out["trades"] = trades if keep_trades else f"omitted ({len(trades)} trades; rerun --keep-trades)"
    return out


def process_symbol(task: dict[str, Any]) -> dict[str, Any]:
    symbol = task["symbol"]
    data_dir = Path(task["data_dir"])
    result: dict[str, Any] = {"symbol": symbol, "runs": [], "input_files": {}}
    try:
        data = SymbolData(symbol, data_dir)
        if not data.path.exists():
            raise FileNotFoundError(f"missing CSV: {data.path}")
        if not data.spec_path.exists():
            raise FileNotFoundError(f"missing spec: {data.spec_path}")
        t0 = time.time()
        data.load()
        print(f"[load] {symbol}: {len(data.ts)} bars "
              f"(bad={data.bad_rows} dupe={data.dupe_rows}) in {time.time() - t0:.0f}s", flush=True)
        raw_spec = data.spec_json()
        result["input_files"][str(data.path)] = {"sha256": file_sha256(data.path),
                                                 "bytes": data.path.stat().st_size}
        result["input_files"][str(data.spec_path)] = {"sha256": file_sha256(data.spec_path),
                                                      "bytes": data.spec_path.stat().st_size}
        # USD conversion for the profit currency (static, per calibration year).
        profit_ccy = str(raw_spec.get("currency_profit", "USD"))
        ref_close_cache: dict[str, float] = {}

        def usd_rate(year: int) -> float:
            if profit_ccy == "USD":
                return 1.0
            ref_sym, invert = USD_RATE_REF[profit_ccy]
            if ref_sym == symbol:
                med = data.median_close(year)
            else:
                if ref_sym not in ref_close_cache:
                    ref = SymbolData(ref_sym, data_dir)
                    ref.load()
                    ref_close_cache[ref_sym] = 0.0
                    ref_close_cache[f"{ref_sym}:obj"] = ref  # keep alive
                ref = ref_close_cache[f"{ref_sym}:obj"]
                med = ref.median_close(year)  # type: ignore[attr-defined]
            if med <= 0:
                raise ValueError(f"no reference median for {profit_ccy} in {year}")
            return (1.0 / med) if invert else med

        for year in task["years"]:
            cal_bars, cal_spreads = data.year_slice(year - 1)
            bars, spreads = data.year_slice(year)
            if not cal_bars or not bars:
                for cfg, mult in task["run_plan"]:
                    result["runs"].append({
                        "symbol": symbol, "year": year, "config": cfg, "ok": False,
                        "error": f"missing data: calibration bars={len(cal_bars)} test bars={len(bars)}"})
                print(f"[skip] {symbol} {year}: cal={len(cal_bars)} test={len(bars)}", flush=True)
                continue
            spec = build_engine_spec(raw_spec, usd_rate(year - 1))
            cal = calibration(cal_bars, cal_spreads, spec, symbol)
            cal["usd_rate_profit_ccy"] = usd_rate(year - 1)
            cal["prior_year"] = year - 1
            del cal_bars, cal_spreads
            stress_net: float | None = None
            pending_c: dict[str, Any] | None = None
            for cfg, mult in task["run_plan"]:
                run_spreads = [s * mult for s in spreads] if mult != 1.0 else spreads
                print(f"[run] {symbol} {year} {cfg} ...", flush=True)
                run = run_one(symbol=symbol, year=year, config=cfg, spread_multiplier=mult,
                              bars=bars, spreads=run_spreads, spec=spec, cal=cal,
                              commission=task["commission"], capital=task["capital"],
                              keep_trades=task["keep_trades"])
                s = run["summary"]
                print(f"[done] {symbol} {year} {cfg}: n={s['trades']} net={s['net_after_cost_usd']} "
                      f"PF={s['pf']} DD={s['max_dd_usd_after']} ({run['elapsed_s']}s)", flush=True)
                if cfg == "relative_adaptive_stress2":
                    stress_net = float(s["net_after_cost_usd"])
                if cfg == "relative_adaptive_fixed001":
                    pending_c = run
                result["runs"].append(run)
            if pending_c is not None:
                pending_c["qualification_with_stress"] = verdict(
                    pending_c["summary"], pending_c["halves"], stress_net)
            del bars, spreads
    except Exception as exc:  # keep other symbols going
        result["error"] = f"{type(exc).__name__}: {exc}"
        print(f"[error] {symbol}: {result['error']}", flush=True)
    return result


# --------------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, help="folder with *_m1_2024_2026.csv + .spec.json (MQL5/Files)")
    ap.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS)
    ap.add_argument("--years", nargs="+", type=int, default=[2025, 2026])
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 1))
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep-trades", action="store_true")
    args = ap.parse_args()

    run_plan = [("gold_literal_fixed001", 1.0), ("gold_literal_risk15", 1.0),
                ("relative_adaptive_fixed001", 1.0), ("relative_adaptive_stress2", 2.0)]

    payload: dict[str, Any] = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
        "orders_submitted": 0,
        "engine": "pristine ChampionsPaperEngine mother only (M5+H1); accel off; no pyramid/children",
        "data_basis": "Alpari MT5 M1 export: bid OHLC + real per-bar spread_price; times are UTC as exported (server offset at export time)",
        "assumptions": {
            "commission_per_lot_usd_round_turn": args.commission,
            "capital_usd": args.capital,
            "non_usd_profit_conversion": "static prior-year median FX rate (documented per run in calibration)",
            "warmup": "engine cold at test-year start (same protocol as public audit)",
            "swap": "unmodeled (same as public audit)",
            "2026": "year-to-date of export, not a full calendar year",
        },
        "runs": [],
        "input_files": {},
    }

    tasks = [{"symbol": s, "data_dir": str(Path(args.data_dir).expanduser()),
              "years": args.years, "run_plan": run_plan,
              "commission": args.commission, "capital": args.capital,
              "keep_trades": args.keep_trades} for s in args.symbols]

    t0 = time.time()
    if args.workers > 1:
        with ProcessPoolExecutor(max_workers=args.workers) as ex:
            results = list(ex.map(process_symbol, tasks))
    else:
        results = [process_symbol(t) for t in tasks]

    for res in results:
        payload["input_files"].update(res.get("input_files", {}))
        if "error" in res:
            payload["runs"].append({"symbol": res["symbol"], "ok": False, "error": res["error"]})
        payload["runs"].extend(res.get("runs", []))

    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"DONE in {time.time() - t0:.0f}s -> {out}", flush=True)

    # Compact paste-able summary.
    print("\n=== SUMMARY (paste this back) ===", flush=True)
    print("symbol,year,config,n,net,pf,dd,win%,expR,wo_best", flush=True)
    for run in payload["runs"]:
        if not run.get("ok"):
            print(f"{run.get('symbol')},{run.get('year')},{run.get('config')},ERROR: {run.get('error')}", flush=True)
            continue
        s = run["summary"]
        print(f"{run['symbol']},{run['year']},{run['config']},{s['trades']},{s['net_after_cost_usd']},"
              f"{s['pf']},{s['max_dd_usd_after']},{s['win_rate_pct']},{s['expectancy_r_after_cost']},"
              f"{s['net_without_best_trade_usd']}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
