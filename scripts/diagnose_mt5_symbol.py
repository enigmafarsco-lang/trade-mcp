#!/usr/bin/env python3
"""Diagnose one MT5 symbol before exporting: name, Market Watch, M1/tick history.

Run this on **Windows Python** where the ``MetaTrader5`` package is installed
(the same interpreter that runs ``scripts/export_mt5_data.py``):

    python scripts/diagnose_mt5_symbol.py --pattern CRUDE --from 2026-06-01 --to 2026-12-10
    python scripts/diagnose_mt5_symbol.py --symbol CRUDEF7_i

It answers the 4401 question directly:

  * is the symbol visible/selected in Market Watch?
  * what is its real name (CRUDEF7_i vs CRUDE_F7_i vs a futures contract)?
  * how many M1 bars does the broker actually have for the range?
  * are there ticks at all, and how far back?

No orders, read-only.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone

try:
    import MetaTrader5 as mt5
except ImportError:
    sys.exit(
        "MetaTrader5 package is not installed in this interpreter.\n"
        "Run this script with the Windows Python that has MetaTrader5, e.g.\n"
        r"  C:\Users\<you>\AppData\Local\Programs\Python\Python311\python.exe scripts\diagnose_mt5_symbol.py ..."
    )


def _dt(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def _show_symbol(name: str, dt_from: datetime, dt_to: datetime) -> None:
    info = mt5.symbol_info(name)
    print(f"\n=== {name} ===")
    if info is None:
        print(f"  symbol_info: None  last_error={mt5.last_error()}")
        return
    for key in ("name", "path", "description", "visible", "select", "digits", "point",
                "trade_contract_size", "volume_min", "volume_step", "trade_mode",
                "currency_profit", "session_deals", "start_time", "expiration_time"):
        print(f"  {key:18s} = {getattr(info, key, None)}")

    if not info.visible or not info.select:
        print("  -> symbol is not in Market Watch; selecting it now")
        print("     symbol_select:", mt5.symbol_select(name, True))

    # M1 history
    rates = mt5.copy_rates_range(name, mt5.TIMEFRAME_M1, dt_from, dt_to)
    if rates is None:
        print(f"  M1 bars: None  last_error={mt5.last_error()}")
    else:
        print(f"  M1 bars: {len(rates)}")
        if len(rates):
            print(f"    first: {datetime.fromtimestamp(int(rates[0]['time']), tz=timezone.utc)}")
            print(f"    last : {datetime.fromtimestamp(int(rates[-1]['time']), tz=timezone.utc)}")

    # tick history, probe one week to avoid a multi-GB allocation
    probe_to = min(dt_to, dt_from + timedelta(days=7))
    ticks = mt5.copy_ticks_range(name, dt_from, probe_to, mt5.COPY_TICKS_ALL)
    if ticks is None:
        print(f"  ticks (first 7 days): None  last_error={mt5.last_error()}")
    else:
        print(f"  ticks (first 7 days): {len(ticks)}")
        if len(ticks):
            print(f"    first: {datetime.fromtimestamp(int(ticks[0]['time_msc']) / 1000, tz=timezone.utc)}")
            print(f"    last : {datetime.fromtimestamp(int(ticks[-1]['time_msc']) / 1000, tz=timezone.utc)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", default="", help="exact symbol name")
    parser.add_argument("--pattern", default="", help="substring to search, e.g. CRUDE")
    parser.add_argument("--from", dest="dt_from", default="2026-06-01")
    parser.add_argument("--to", dest="dt_to", default="2026-12-10")
    args = parser.parse_args(argv)

    if not mt5.initialize():
        print(f"mt5.initialize() failed: {mt5.last_error()}", file=sys.stderr)
        return 2
    try:
        dt_from, dt_to = _dt(args.dt_from), _dt(args.dt_to)
        names: list[str] = []
        if args.symbol:
            names = [args.symbol]
        elif args.pattern:
            names = sorted(s.name for s in mt5.symbols_get() if args.pattern.upper() in s.name.upper())
            print(f"symbols matching {args.pattern!r}: {len(names)}")
            for name in names:
                print(f"  {name}")
        else:
            parser.error("pass --symbol or --pattern")

        for name in names:
            _show_symbol(name, dt_from, dt_to)
    finally:
        mt5.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
