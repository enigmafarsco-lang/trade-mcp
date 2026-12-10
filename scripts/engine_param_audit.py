#!/usr/bin/env python3
"""Dump the engine's actual constants so the "fixed stop" question can be settled.

It imports ``trade_mcp.multi_symbol_aw_v4``, prints

  1. every module-level constant (the hard-coded tables),
  2. the ``NormalizedAllWeatherV5.__init__`` defaults,
  3. every assignment line in the file that mentions stop / target / ATR / trail,
     with line numbers (so a constant can be traced to its use),

and, for each symbol, the *sizing* the engine derives from the live spread.

    PYTHONPATH=src python3 scripts/engine_param_audit.py \
        --symbols NAS100_i "MICRON TECH CFD_i" CRUDEF7_i
"""
from __future__ import annotations

import argparse
import inspect
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

PATTERN = re.compile(r"\b(sl|tp|stop|stops|stop_loss|take|take_profit|target|atr|trail|"
                     r"risk|buffer|spread_ref|be|breakeven)\w*\s*=", re.IGNORECASE)


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", nargs="+", default=["NAS100_i", "MICRON TECH CFD_i", "CRUDEF7_i"])
    parser.add_argument("--module", default="trade_mcp.multi_symbol_aw_v4")
    parser.add_argument("--class-name", default="NormalizedAllWeatherV5")
    parser.add_argument("--max-lines", type=int, default=80)
    args = parser.parse_args(argv)

    try:
        module = __import__(args.module, fromlist=["*"])
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] import {args.module}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    source_path = Path(inspect.getsourcefile(module) or "")
    print(f"module : {args.module}")
    print(f"source : {source_path}")
    print(f"lines  : {len(source_path.read_text(encoding='utf-8').splitlines()) if source_path.exists() else '?'}")
    print()

    print("== 1) module constants ==")
    for name, value in sorted(vars(module).items()):
        if name.startswith("_") or inspect.ismodule(value) or inspect.isclass(value) or callable(value):
            continue
        if isinstance(value, (int, float, str, bool, dict, list, tuple)):
            if isinstance(value, dict) and len(value) > 12:
                print(f"  {name}: dict[{len(value)}] {list(value.items())[:6]} ...")
            else:
                print(f"  {name}: {_fmt(value)}")
    print()

    engine = getattr(module, args.class_name, None)
    if engine is None:
        print(f"[WARN] {args.class_name} not found", file=sys.stderr)
        return 0
    print(f"== 2) {args.class_name}.__init__ defaults ==")
    for name, param in inspect.signature(engine.__init__).parameters.items():
        if name == "self":
            continue
        default = "" if param.default is inspect._empty else f" = {_fmt(param.default)}"
        print(f"  {name}{default}")
    print()

    print(f"== 3) assignments mentioning stop/target/atr/risk (up to {args.max_lines}) ==")
    shown = 0
    if source_path.exists():
        for number, line in enumerate(source_path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if not PATTERN.search(stripped):
                continue
            print(f"  {number:5d}: {stripped[:150]}")
            shown += 1
            if shown >= args.max_lines:
                print("  ... (truncated; raise --max-lines)")
                break
    print()

    print("== 4) sizing derived per symbol (live spread -> lot/price scale) ==")
    try:
        from trade_mcp.multi_symbol_aw_v4 import (  # noqa: PLC0415
            GOLD_REF_SPREAD,
            compute_risk_parity_lot_scale,
            load_alpari_specs,
        )

        specs = load_alpari_specs(ROOT / "reports" / "paper_live" / "alpari_wave_symbols_scan.json")
        print(f"  GOLD_REF_SPREAD = {GOLD_REF_SPREAD}")
        default_spreads = getattr(module, "ACTIVE_MEDIAN_SPREAD_DEFAULTS", None)
        if isinstance(default_spreads, dict):
            print(f"  ACTIVE_MEDIAN_SPREAD_DEFAULTS = {default_spreads}")
        for symbol in args.symbols:
            spec = specs.get(symbol)
            if spec is None:
                print(f"  {symbol:22s} no spec")
                continue
            spread = None
            if isinstance(default_spreads, dict):
                spread = default_spreads.get(symbol)
            if spread is None:
                print(f"  {symbol:22s} spec ok, no default spread entry")
                continue
            price_scale = max(float(spread) / GOLD_REF_SPREAD, 1e-7)
            usd = float(spec.usd_per_price_unit(0.0)) if hasattr(spec, "usd_per_price_unit") else 0.0
            lot_scale, q_lot, sl_usd, clamped = compute_risk_parity_lot_scale(
                price_scale=price_scale,
                usd_per_price_unit=usd,
                volume_min=float(spec.volume_min),
                volume_step=float(spec.volume_step),
            )
            print(f"  {symbol:22s} spread={float(spread):>8.3f} price_scale={price_scale:.6f} "
                  f"lot_scale={lot_scale:.6f} q_lot={q_lot:.4f} sl_usd={sl_usd:.4f} "
                  f"clamped={clamped}")
    except Exception as exc:  # noqa: BLE001
        print(f"  [WARN] sizing table skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
