#!/usr/bin/env python3
"""Export ~1 year of Alpari gold M1 history from YOUR MetaTrader 5 terminal.

Runs on YOUR computer (Windows + MT5 installed + logged into Alpari).
Read-only: it only copies price history. It NEVER logs in, never trades,
never sends orders. ORDERS=0.

Output: a .csv.gz in the exact format the offline replay expects, plus a
.spec.json sidecar describing your broker's symbol (contract size, tick
value, point, ...) so the test uses YOUR broker's pricing, not a guess.

Usage (PowerShell or cmd, from this folder):
    python export_mt5_data.py --days 365
    python export_mt5_data.py --days 365 --symbol XAUUSD
    python export_mt5_data.py --terminal "C:\\Program Files\\Alpari MT5\\terminal64.exe"

Requires:  pip install MetaTrader5 numpy   (Windows only)
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def die(msg: str, code: int = 1):
    print("\n[ERROR] " + msg, flush=True)
    sys.exit(code)


def main():
    ap = argparse.ArgumentParser(description="Export gold M1 history from MT5 (read-only).")
    ap.add_argument("--days", type=int, default=365, help="how many days back (default 365)")
    ap.add_argument("--symbol", default=None, help="exact MT5 symbol (auto-detect gold if omitted)")
    ap.add_argument("--out", default="alpari_gold_m1.csv.gz", help="output .csv.gz path")
    ap.add_argument("--terminal", default=None, help="path to terminal64.exe (optional)")
    ap.add_argument("--time-shift-hours", type=float, default=0.0,
                    help="shift bar timestamps by N hours (only if your feed is server-time; default 0 = UTC)")
    args = ap.parse_args()

    try:
        import MetaTrader5 as mt5
    except ImportError:
        die("MetaTrader5 package not installed. Run:  python -m pip install MetaTrader5 numpy\n"
            "      (This package only works on Windows with the MT5 terminal installed.)")
    try:
        import numpy as np
    except ImportError:
        die("numpy not installed. Run:  python -m pip install numpy")

    init_kw = {}
    if args.terminal:
        init_kw["path"] = args.terminal
    if not mt5.initialize(**init_kw):
        die(f"MT5 initialize() failed: {mt5.last_error()}\n"
            "      Make sure the MT5 terminal is installed and logged into your Alpari account.\n"
            "      If you have several terminals, pass --terminal \"C:\\path\\to\\terminal64.exe\".")

    try:
        # --- pick the gold symbol ---
        if args.symbol:
            symbol = args.symbol
        else:
            all_syms = mt5.symbols_get()
            if not all_syms:
                die(f"symbols_get() returned nothing: {mt5.last_error()}")
            cands = [s.name for s in all_syms
                     if ("XAU" in s.name.upper()) or ("GOLD" in s.name.upper())]
            if not cands:
                die("No gold-like symbol found (XAU/GOLD). Use --symbol to set it manually.")

            def score(nm: str) -> int:
                u = nm.upper()
                if u == "XAUUSD":
                    return 0
                if u.startswith("XAUUSD"):
                    return 1
                if "XAU" in u and "USD" in u:
                    return 2
                if "XAU" in u:
                    return 3
                return 4
            cands.sort(key=lambda nm: (score(nm), nm))
            symbol = cands[0]
            print("Gold-like symbols found: " + ", ".join(cands), flush=True)
            print(f"Auto-selected: {symbol}  (override with --symbol if wrong)", flush=True)

        if not mt5.symbol_select(symbol, True):
            die(f"symbol_select({symbol}) failed: {mt5.last_error()}")
        info = mt5.symbol_info(symbol)
        if info is None:
            die(f"symbol_info({symbol}) is None: {mt5.last_error()}")

        point = float(info.point) or 0.01
        spec = {
            "symbol": symbol,
            "point": point,
            "digits": int(info.digits),
            "currency_profit": getattr(info, "currency_profit", "USD") or "USD",
            "trade_contract_size": float(info.trade_contract_size or 100.0),
            "trade_tick_size": float(info.trade_tick_size or point),
            "trade_tick_value": float(info.trade_tick_value or 0.0),
            "trade_calc_mode": int(getattr(info, "trade_calc_mode", 4)),
            "volume_min": float(info.volume_min or 0.01),
            "volume_max": float(info.volume_max or 50.0),
            "volume_step": float(info.volume_step or 0.01),
        }
        print(f"Symbol spec: point={point} digits={spec['digits']} "
              f"contract_size={spec['trade_contract_size']} tick_value={spec['trade_tick_value']} "
              f"currency_profit={spec['currency_profit']}", flush=True)

        # --- copy history month by month (helps MT5 sync deep history) ---
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=args.days)
        rows: dict[int, tuple] = {}
        cur = datetime(start.year, start.month, 1, tzinfo=timezone.utc)
        chunks = []
        while cur < now:
            nxt = (cur.replace(day=28) + timedelta(days=4)).replace(day=1)
            chunks.append((cur, min(nxt, now)))
            cur = nxt
        print(f"Requesting {len(chunks)} monthly chunks from {start:%Y-%m-%d} to {now:%Y-%m-%d} ...",
              flush=True)
        for a, b in chunks:
            rates = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M1, a, b)
            if rates is None or len(rates) == 0:
                time.sleep(1.0)  # let the terminal download history, retry once
                rates = mt5.copy_rates_range(symbol, mt5.TIMEFRAME_M1, a, b)
            n = 0 if rates is None else len(rates)
            if rates is not None:
                for r in rates:
                    ts = int(r["time"]) + int(args.time_shift_hours * 3600)
                    rows[ts] = (ts, float(r["open"]), float(r["high"]), float(r["low"]),
                                float(r["close"]), float(r["tick_volume"]), int(r["spread"]))
            print(f"  {a:%Y-%m}: {n} bars", flush=True)

        if not rows:
            die("No history downloaded. In MT5: open the gold M1 chart, set "
                "Tools > Options > Charts > 'Max bars in chart' to a large value, "
                "scroll the chart back to load history, then re-run this script.")

        ordered = [rows[k] for k in sorted(rows)]
        out = Path(args.out)
        with gzip.open(out, "wt", newline="") as f:
            w = csv.writer(f)
            w.writerow(["time_utc", "open", "high", "low", "close", "tick_volume", "spread_points"])
            for ts, o, h, l, c, v, sp in ordered:
                dt = datetime.fromtimestamp(ts, tz=timezone.utc)
                # normalize spread to the harness unit: 1 spread_point = $0.001
                sp_norm = int(round(sp * point / 0.001))
                w.writerow([dt.strftime("%Y-%m-%d %H:%M:%S"), o, h, l, c, int(v), sp_norm])

        base = str(out)
        for suf in (".csv.gz", ".csv"):
            if base.endswith(suf):
                base = base[: -len(suf)]
                break
        spec_path = Path(base + ".spec.json")
        spec_path.write_text(json.dumps(spec, indent=2))

        first = datetime.fromtimestamp(ordered[0][0], tz=timezone.utc)
        last = datetime.fromtimestamp(ordered[-1][0], tz=timezone.utc)
        spreads_usd = sorted(sp * point for _, _, _, _, _, _, sp in ordered)
        med = spreads_usd[len(spreads_usd) // 2]
        print("\n=== EXPORT OK ===", flush=True)
        print(f"bars      : {len(ordered)}", flush=True)
        print(f"range UTC : {first:%Y-%m-%d %H:%M} .. {last:%Y-%m-%d %H:%M}", flush=True)
        print(f"spread USD: median={med:.3f} min={spreads_usd[0]:.3f} max={spreads_usd[-1]:.3f}", flush=True)
        print(f"data file : {out}", flush=True)
        print(f"spec file : {spec_path}", flush=True)
        print("\nSanity check: compare the range above with your MT5 chart. If the hours look", flush=True)
        print("shifted (server time vs UTC), re-run with --time-shift-hours -2 or -3 as needed.", flush=True)
        print("\nNext step — run the offline test:", flush=True)
        print(f"    python run_offline_test.py --data {out}", flush=True)
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()
