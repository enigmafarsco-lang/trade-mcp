#!/usr/bin/env python3
"""Replay the studio's M5 engine, unchanged, on the same tick files used by m1_wave_rider_offline.py.

The studio engine chooses its own entries AND exits (M5 pullback or supertrend, hard stop, break-even,
trail, supertrend flip, counter streak, max hold). Nothing here changes its rules: this script only
calls the studio's own replay driver (offline_m5_m1_counter_ab.replay_day) and reports the closed trades.

Read-only: it reads the tick files and writes one JSON report. It needs the studio checkout
(its src/ and scripts/ directories) and that checkout's dependencies (the mcp package).

This is a head-to-head against another strategy on the same data, not part of the pre-set verdict
of m1_wave_rider_offline.py. Sizing differs (the studio sizes lots by its own risk rule), so compare
per trade and by cell, not by total dollars.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

GATE_CELLS = 0.60  # same thresholds as m1_wave_rider_offline.py: >=60% of cells, >=2/3 of days positive
GATE_DAYS = 2.0 / 3.0


def load_studio(studio_root: str):
    """Import the studio's replay driver from a checkout. Fails with a clear message if missing."""
    root = Path(studio_root).expanduser().resolve()
    for sub in ("src", "scripts"):
        path = root / sub
        if not path.is_dir():
            raise SystemExit(f"studio checkout not found: {path} (expected src/ and scripts/ under {root})")
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    try:
        import offline_m5_m1_counter_ab as studio_replay  # noqa: PLC0415 - imported after path setup
    except ImportError as exc:  # missing dependency, e.g. mcp
        raise SystemExit(f"cannot import the studio replay driver: {exc}. Install the studio's requirements first.") from exc
    return studio_replay


def stress_tape(src: Path, dst: Path, k: float) -> None:
    """Copy a tick file with the spread widened by k spreads: bid down k/2 spread, ask up k/2 spread.
    A round trip then pays k extra spreads, the same as the wave-rider stress (one extra spread per trade
    at k=1). Rows without a usable bid/ask are passed through unchanged, as the studio loader does."""
    with src.open("r", encoding="utf-8") as fin, dst.open("w", encoding="utf-8") as fout:
        for line in fin:
            s = line.strip()
            if not s:
                continue
            try:
                row = json.loads(s)
                bid, ask = float(row["bid"]), float(row["ask"])
            except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                fout.write(line)
                continue
            half = 0.5 * k * max(0.0, ask - bid)
            row["bid"], row["ask"] = bid - half, ask + half
            fout.write(json.dumps(row) + "\n")


def summarize(trades: list[dict]) -> dict:
    nets = [float(t.get("net_pnl_usd", 0.0)) for t in trades]
    wins = sum(1 for x in nets if x > 0)
    return {
        "trades": len(trades),
        "net_usd": round(sum(nets), 2),
        "net_per_trade": round(sum(nets) / len(nets), 4) if nets else None,
        "win_pct": round(100.0 * wins / len(nets), 2) if nets else None,
        "median_hold_s": round(median(float(t.get("hold_seconds", 0.0)) for t in trades), 1) if trades else None,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--studio", required=True, help="studio checkout root (contains src/ and scripts/)")
    p.add_argument("--logs-dir", required=True, help="directory with s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl files")
    p.add_argument("--days", nargs="+", required=True, help="closed days, YYYY-MM-DD")
    p.add_argument("--model", choices=("ema_pullback", "supertrend_flip"), default="ema_pullback")
    p.add_argument("--symbols", nargs="*", help="optional subset of symbols, e.g. XAUUSD_i NAS100_i")
    p.add_argument("--out", required=True, help="JSON report path")
    p.add_argument("--stress-spread", type=float, default=0.0,
                   help="widen the spread by this many spreads per round trip (1.0 matches the wave-rider stress)")
    args = p.parse_args(argv)

    replay = load_studio(args.studio)
    days = {d.replace("-", "") for d in args.days}
    logs = Path(args.logs_dir).expanduser()
    files = replay.discover_files(logs)
    if not files:
        raise SystemExit(f"no s1_ticks_<SYMBOL>_<YYYYMMDD>.jsonl files in {logs}")

    trades_all: list[dict] = []
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    skipped: list[str] = []
    tmp = tempfile.TemporaryDirectory(prefix="studio-stress-") if args.stress_spread > 0 else None
    for sym in sorted(files):
        if args.symbols and sym not in args.symbols:
            continue
        for day in sorted(files[sym]):
            if day not in days:
                continue
            path = files[sym][day]
            if tmp is not None:
                stressed = Path(tmp.name) / path.name
                stress_tape(path, stressed, args.stress_spread)
                path = stressed
            trades, meta, _, _ = replay.replay_day(
                path, sym, model=args.model, risk_mult=1.0, arm="old")  # arm old = deployed behaviour
            if meta.get("skipped"):
                skipped.append(f"{sym} {day}")
                continue
            for t in trades:
                row = {"symbol": sym, "day": day, "side": t.get("side"), "exit_reason": t.get("exit_reason"),
                       "net_pnl_usd": float(t.get("net_pnl_usd", 0.0)),
                       "hold_seconds": float(t.get("hold_seconds", 0.0)), "opened_utc": t.get("opened_utc")}
                trades_all.append(row)
                cells[(sym, day)].append(row)

    by_cell = {f"{s} {d}": summarize(v) for (s, d), v in sorted(cells.items())}
    by_symbol = {s: summarize([r for r in trades_all if r["symbol"] == s])
                 for s in sorted({r["symbol"] for r in trades_all})}
    by_day = {d: summarize([r for r in trades_all if r["day"] == d]) for d in sorted({r["day"] for r in trades_all})}
    positive_cells = sum(1 for v in by_cell.values() if (v["net_usd"] or 0) > 0)
    positive_days = sum(1 for v in by_day.values() if (v["net_usd"] or 0) > 0)
    report = {
        "schema": "studio_replay_compare/1",
        "studio": str(Path(args.studio).expanduser().resolve()),
        "model": args.model,
        "stress_spread": args.stress_spread,
        "arm": "old (M1 counter-trend guard off, as deployed)",
        "days": sorted(args.days),
        "skipped_cells": skipped,
        "overall": summarize(trades_all),
        "by_symbol": by_symbol,
        "by_day": by_day,
        "by_cell": by_cell,
        "exit_reasons": dict(Counter(r["exit_reason"] for r in trades_all)),
        "gate_no_stress": {
            "cells_positive": f"{positive_cells}/{len(by_cell)}",
            "cells_positive_ge_60pct": bool(by_cell) and positive_cells / len(by_cell) >= GATE_CELLS,
            "days_positive": f"{positive_days}/{len(by_day)}",
            "days_positive_ge_two_thirds": bool(by_day) and positive_days / len(by_day) >= GATE_DAYS,
            "note": ("stress net is the run with --stress-spread 1.0; the gate needs that run too"
                     if args.stress_spread == 0 else f"this run is stressed by {args.stress_spread} spread(s)"),
        },
    }
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    o = report["overall"]
    print(f"studio {args.model} | trades {o['trades']} | net ${o['net_usd']:,.2f} | "
          f"per trade ${o['net_per_trade']} | win {o['win_pct']}%")
    print(f"cells positive {report['gate_no_stress']['cells_positive']} | "
          f"days positive {report['gate_no_stress']['days_positive']} | exits {report['exit_reasons']}")
    print(f"REPORT={out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
