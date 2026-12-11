#!/usr/bin/env python3
"""Multi-symbol audit of the pristine Champions mother engine. Research only; ORDERS=0.

This runner deliberately does NOT reuse ``load_m1_any`` because that loader was
written for the gold kit and clips every spread to [0.05, 2.0] price units.  It
loads public Dukascopy/OANDA BID M1 bars, applies an explicitly documented
constant active-session spread scenario per symbol, and runs the unmodified
``ChampionsPaperEngine`` mother (M5 momentum + H1 Donchian), with no pyramid or
children leverage.

Configurations
--------------
A. ``gold_literal_fixed001``
   Literal gold transfer: min H1 ATR = 5.0 price units, stop caps $12/$25 per
   0.01 lot, fixed 0.01 lot.
B. ``gold_literal_risk15``
   Same literal A parameters, except the engine's normal 1.5% risk sizing
   (0.01..0.10 lot, 12% DD governor).  This isolates position sizing.
C. ``relative_adaptive_fixed001``
   Fixed 0.01 lot; H1 ATR gate = prior-year median close * 0.0015; stop caps
   derived from prior-year ATR/spread (see ``adaptive_caps``), not from gold's
   absolute price scale.

Prior calendar-year data are used only to calibrate configuration C and the
static USD/CAD tick-value conversion.  Test-year bars are never used to choose
those parameters.

Examples
--------
  python3 multi_symbol_champion_audit.py \
      --data-dir /tmp/champion-nongold-data --symbols EURUSD NAS100 \
      --years 2025 --configs gold_literal_fixed001 relative_adaptive_fixed001 \
      --out /tmp/audit.json

  # Spread stress for one run (doubles every bar's assumed spread):
  python3 multi_symbol_champion_audit.py ... --spread-multiplier 2
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import statistics as stats
import sys
import time
from dataclasses import dataclass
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


# --------------------------------------------------------------------------- symbols
@dataclass(frozen=True)
class SymbolInfo:
    root: str                 # public-data root / file stem
    broker_symbol: str        # Alpari-style symbol the economics emulate
    source_kind: str          # dukascopy | oanda (public BID M1 provider)
    digits: int
    point: float
    tick_size: float
    contract_size: float
    currency_profit: str
    spread_price: float       # documented scenario, price units (constant)
    spread_basis: str

    def file_path(self, data_dir: Path, year: int) -> Path:
        if self.source_kind == "dukascopy":
            name = f"{self.root}_M1_BID_{year}_UTC.csv.gz"
        else:
            name = f"{self.root}_OANDA_M1_BID_{year}_UTC.csv.gz"
        return data_dir / name

    def spec(self, conversion_price: float | None = None) -> dict[str, Any]:
        """MT5-like spec whose tick_value/tick_size gives USD PnL per price unit.

        For USD-profit symbols this is simply contract_size.  For USD/CAD the
        profit currency is CAD, so the (static, engine-compatible) tick value
        uses the prior-year median USD/CAD rate supplied by the caller.
        """
        if self.currency_profit == "USD":
            tick_value = self.contract_size * self.tick_size
        elif self.root == "USDCAD":
            rate = float(conversion_price or 1.36)
            tick_value = self.contract_size * self.tick_size / rate
        else:  # pragma: no cover - current symbol table has no other case
            raise ValueError(f"unsupported profit currency {self.currency_profit}")
        return {
            "symbol": self.broker_symbol,
            "point": self.point,
            "digits": self.digits,
            "currency_profit": self.currency_profit,
            "trade_contract_size": float(self.contract_size),
            "trade_tick_size": float(self.tick_size),
            "trade_tick_value": float(tick_value),
            "trade_calc_mode": 0,
            "volume_min": 0.01,
            "volume_max": 50.0,
            "volume_step": 0.01,
        }


SYMBOLS: dict[str, SymbolInfo] = {
    # Public BID data: Dukascopy files in pyronmitchell9713-hue/EURGBP.
    # Spreads are scenarios, not observed ask data; see report caveats.
    "EURUSD": SymbolInfo("EURUSD", "EURUSD_i", "dukascopy", 5, 0.00001, 0.00001,
                         100_000.0, "USD", 0.00012,
                         "0.00012 scenario used by the old multi-symbol lab mock spec"),
    "GBPUSD": SymbolInfo("GBPUSD", "GBPUSD_i", "dukascopy", 5, 0.00001, 0.00001,
                         100_000.0, "USD", 0.00021,
                         "0.00021 Alpari active-session median recorded in arena/eda8c090"),
    "AUDUSD": SymbolInfo("AUDUSD", "AUDUSD_i", "dukascopy", 5, 0.00001, 0.00001,
                         100_000.0, "USD", 0.00015,
                         "0.00015 explicit audit scenario (not broker-observed)"),
    "USDCAD": SymbolInfo("USDCAD", "USDCAD_i", "dukascopy", 5, 0.00001, 0.00001,
                         100_000.0, "CAD", 0.00025,
                         "0.00025 explicit audit scenario (not broker-observed)"),
    # Public BID data: OANDA files in the same repository.
    "NAS100": SymbolInfo("NAS100", "NAS100_i", "oanda", 1, 0.1, 0.1,
                         1.0, "USD", 3.90,
                         "3.90 Alpari active-session median recorded in arena/eda8c090"),
    "SPX500": SymbolInfo("SPX500", "US500_i", "oanda", 1, 0.1, 0.1,
                         1.0, "USD", 1.30,
                         "1.30 Alpari active-session median for US500_i in arena/eda8c090"),
    "WTICO": SymbolInfo("WTICO", "WTI_i", "oanda", 2, 0.01, 0.01,
                        1000.0, "USD", 0.07,
                        "0.07 Alpari scan value for WTI_i in arena/eda8c090"),
    "XAGUSD": SymbolInfo("XAGUSD", "XAGUSD_i", "oanda", 3, 0.001, 0.001,
                         5000.0, "USD", 0.028,
                         "0.028 Alpari active-session median recorded in arena/eda8c090"),
    # Gold control on the same public-data footing (not the user's Alpari year).
    "XAUUSD": SymbolInfo("XAUUSD", "XAUUSD_i", "oanda", 2, 0.01, 0.01,
                         100.0, "USD", 0.40,
                         "0.40 Alpari active-session median recorded in arena/eda8c090"),
}

CONFIGS = ("gold_literal_fixed001", "gold_literal_risk15", "relative_adaptive_fixed001")


# --------------------------------------------------------------------------- data
def load_public_m1(path: Path) -> list[list[float]]:
    """Fast loader for time_utc,open,high,low,close,volume CSV.GZ (UTC)."""
    bars: list[list[float]] = []
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        if not header or "open" not in header or "close" not in header:
            raise ValueError(f"unexpected header in {path}: {header}")
        idx = {name.strip().lower(): i for i, name in enumerate(header)}
        ti, oi, hi, li, ci = (idx["time_utc"], idx["open"], idx["high"], idx["low"], idx["close"])
        vi = idx.get("volume", idx.get("tick_volume"))
        for row in reader:
            if not row:
                continue
            try:
                ts = datetime.strptime(row[ti].strip(), "%Y-%m-%d %H:%M:%S") \
                    .replace(tzinfo=timezone.utc).timestamp()
                bars.append([ts, float(row[oi]), float(row[hi]), float(row[li]), float(row[ci]),
                             float(row[vi]) if vi is not None and row[vi] else 0.0])
            except (ValueError, IndexError):
                continue
    bars.sort(key=lambda b: b[0])
    # Public files should already be unique/sorted; fail loudly in metadata if not.
    return bars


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


def calibration(bars: list[list[float]], info: SymbolInfo, conversion_price: float | None) -> dict[str, Any]:
    """Prior-year scale statistics used by configuration C (no test-year peeking)."""
    closes = [b[4] for b in bars]
    med_close = stats.median(closes) if closes else 0.0
    spec = info.spec(conversion_price=med_close if info.root == "USDCAD" else conversion_price)
    # Resolve the same multiplier the engine will use (auto pricing basis).
    probe = ChampionsPaperEngine(spec=spec, symbol=info.broker_symbol,
                                 enable_accel_engines=False, fixed_lot=0.01)
    mult = float(probe.multiplier)
    m5_atrs = [a for a in atr_series(resample(bars, 300), 14) if a]
    h1_atrs = [a for a in atr_series(resample(bars, 3600), 14) if a]
    return {
        "bars": len(bars),
        "median_close": med_close,
        "multiplier_usd_per_price_unit_per_lot": mult,
        "m5_atr14_median": stats.median(m5_atrs) if m5_atrs else 0.0,
        "h1_atr14_median": stats.median(h1_atrs) if h1_atrs else 0.0,
        "h1_atr14_p90": _quantile(h1_atrs, 0.90),
    }


def adaptive_caps(cal: dict[str, Any], info: SymbolInfo) -> dict[str, float]:
    """Volatility/spread-relative stop caps at 0.01 lot (configuration C).

    M5 follows the old multi-symbol lab formula:
      distance = max(median M5 ATR * 3.5, spread * 6), USD clamped to [1.5, 12].
    H1 sets the cap at the prior-year 90th percentile of the engine's natural
    2.5*ATR stop (floored at 4 spreads), USD clamped to [2.5, 50], so the cap
    stops binding merely because a symbol's price scale differs from gold.
    """
    mult = float(cal["multiplier_usd_per_price_unit_per_lot"])
    m5_dist = max(float(cal["m5_atr14_median"]) * 3.5, info.spread_price * 6.0)
    m5_usd = min(12.0, max(1.5, m5_dist * 0.01 * mult))
    h1_dist = max(float(cal["h1_atr14_p90"]) * 2.5, info.spread_price * 4.0)
    h1_usd = min(50.0, max(2.5, h1_dist * 0.01 * mult))
    return {"m5_base_stop_usd_001": round(m5_usd, 4),
            "h1_base_stop_usd_001": round(h1_usd, 4)}


# --------------------------------------------------------------------------- metrics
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
    for p in after:  # replay returns close order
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
    """Same qualification spirit as the old lab; applied to the mother engine."""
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
    passed = [k for k, v in checks.items() if v]
    failed = [k for k, v in checks.items() if not v]
    if not failed:
        return "QUALIFIES_ON_PUBLIC_DATA"
    return "not_qualified: " + ",".join(failed) + f" (passed {len(passed)}/{len(checks)})"


# --------------------------------------------------------------------------- run
def run_one(*, info: SymbolInfo, year: int, config: str, bars: list[list[float]],
            cal: dict[str, Any], commission: float, spread_multiplier: float,
            capital: float) -> dict[str, Any]:
    conversion = float(cal["median_close"]) if info.root == "USDCAD" else None
    spec = info.spec(conversion_price=conversion)
    spreads = [info.spread_price * spread_multiplier] * len(bars)
    kw: dict[str, Any] = dict(symbol=info.broker_symbol, spec=spec,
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
    elif config == "relative_adaptive_fixed001":
        caps = adaptive_caps(cal, info)
        kw.update(fixed_lot=0.01,
                  min_h1_atr=round(float(cal["median_close"]) * 0.0015, 8), **caps)
        param_note = (f"relative: ATR gate=prior median*{0.0015}; caps from prior-year ATR/spread; "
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
    return {
        "symbol": info.root,
        "broker_symbol": info.broker_symbol,
        "year": year,
        "config": config,
        "parameter_note": param_note,
        "engine_parameters": {
            "min_h1_atr": kw.get("min_h1_atr"),
            "m5_base_stop_usd_001": kw.get("m5_base_stop_usd_001"),
            "h1_base_stop_usd_001": kw.get("h1_base_stop_usd_001"),
            "fixed_lot": kw.get("fixed_lot"),
            "risk_pct": kw.get("risk_pct"),
            "max_lot_engine_default": 0.10,
            "initial_capital_usd": capital,
            "commission_per_lot_usd": commission,
            "spread_price": round(info.spread_price * spread_multiplier, 8),
            "spread_multiplier": spread_multiplier,
            "spread_basis": info.spread_basis,
        },
        "spec": spec,
        "effective_multiplier": cal["multiplier_usd_per_price_unit_per_lot"]
        if config != "gold_literal_fixed001" else None,
        "calibration_prior_year": cal,
        "data": {"bars": len(bars),
                 "first_utc": datetime.fromtimestamp(bars[0][0], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if bars else None,
                 "last_utc": datetime.fromtimestamp(bars[-1][0], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ") if bars else None},
        "summary": full,
        "qualification_without_stress": verdict(full, halves, None),
        "halves": halves,
        "by_engine": engine_split(trades),
        "silence_top": dict(sorted(res.silence.items(), key=lambda kv: -kv[1])[:12]),
        "elapsed_s": elapsed,
        "trades": trades,
    }


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--symbols", nargs="+", default=["EURUSD", "GBPUSD", "AUDUSD", "USDCAD",
                                                     "NAS100", "SPX500", "WTICO", "XAGUSD", "XAUUSD"])
    ap.add_argument("--years", nargs="+", type=int, default=[2025])
    ap.add_argument("--configs", nargs="+", default=list(CONFIGS), choices=list(CONFIGS))
    ap.add_argument("--commission", type=float, default=7.0)
    ap.add_argument("--capital", type=float, default=1000.0)
    ap.add_argument("--spread-multiplier", type=float, default=1.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--keep-trades", action="store_true", help="keep full trade lists in JSON")
    args = ap.parse_args()

    data_dir = Path(args.data_dir).expanduser()
    payload: dict[str, Any] = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ"),
        "orders_submitted": 0,
        "engine": "pristine ChampionsPaperEngine mother only (M5+H1); accel off; no pyramid/children",
        "public_data_warning": "BID M1 only; constant spread scenario; not Alpari _i tick data",
        "source_repository": "https://github.com/pyronmitchell9713-hue/EURGBP",
        "runs": [],
        "input_files": {},
    }

    for root in args.symbols:
        info = SYMBOLS[root]
        for year in args.years:
            test_path = info.file_path(data_dir, year)
            cal_path = info.file_path(data_dir, year - 1)
            if not test_path.exists() or not cal_path.exists():
                payload["runs"].append({"symbol": root, "year": year, "ok": False,
                                        "error": f"missing test/calibration file: {test_path} / {cal_path}"})
                print(f"[skip] {root} {year}: missing data", flush=True)
                continue
            for p in (test_path, cal_path):
                payload["input_files"][str(p)] = {"sha256": file_sha256(p), "bytes": p.stat().st_size}
            print(f"[load] {root} {year} + prior-year calibration ...", flush=True)
            bars = load_public_m1(test_path)
            cal_bars = load_public_m1(cal_path)
            # Calibration conversion uses prior-year median for USDCAD inside calibration().
            cal0 = calibration(cal_bars, info, None)
            # Recompute spec multiplier with the actual run conversion (prior median).
            cal = calibration(cal_bars, info, cal0["median_close"])
            del cal_bars
            for config in args.configs:
                print(f"[run] {root} {year} {config} spreadx{args.spread_multiplier} ...", flush=True)
                run = run_one(info=info, year=year, config=config, bars=bars, cal=cal,
                              commission=args.commission,
                              spread_multiplier=args.spread_multiplier, capital=args.capital)
                run["ok"] = True
                if not args.keep_trades:
                    run["trades"] = f"omitted ({len(run['trades'])} trades; rerun --keep-trades)"
                payload["runs"].append(run)
                s = run["summary"]
                print(f"[done] {root} {year} {config}: n={s['trades']} net={s['net_after_cost_usd']} "
                      f"PF={s['pf']} DD={s['max_dd_usd_after']} ({run['elapsed_s']}s)", flush=True)
            del bars

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"DONE -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
