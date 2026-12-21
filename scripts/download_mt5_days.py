#!/usr/bin/env python3
"""Download per-day second ticks and M1..M30 candles from local MetaTrader data.

One file per calendar day (named by that date), written under <out-dir>/<SYMBOL>/:

  <SYM>_<YYYY-MM-DD>.jsonl.gz       raw {"ts","bid","ask"} second ticks (archive format)
  <SYM>_<YYYY-MM-DD>.jsonl.gz.done  "done" marker after a day that had ticks (resume)
  <SYM>_<YYYY-MM-DD>.candles.json   M1/M5/M15/M30 OHLC aggregated from that day's ticks

Tick sources, first match wins per day:
  1. local recorder logs s1_ticks_<SYM>_*.jsonl (--logs-dir; auto-detected; both
     YYYYMMDD and YYYYMMDDTHHMMSSZ session names — EVERY session file of the day
     is merged, damaged lines skipped exactly like the studio loader).
     Recorder stamps ARE the chart clock — the same source the studio auto-loads
     and the data the +112.27 baseline was replayed on.
  2. an existing per-day archive (--seed-dir; auto-detected mirrors of the old
     bridge export, e.g. ~/arena-*-trade-mcp/data_ticks/<SYM>/). Archive stamps
     are UTC: they are shifted by --seed-shift-seconds (default +7200 = UTC →
     GMT+2 chart clock, measured against recorder data) before writing, so every
     day file speaks chart clock.
  3. an out-dir file from a previous run (resume)
  4. otherwise an empty day file (no synthetic quotes; missing days stay empty)

Read-only towards every source; ORDERS=0; no orders and no invented ticks.
Example:
  PYTHONPATH=src python3 scripts/download_mt5_days.py \
      --symbols XAUUSD_i --from 2026-06-01 --to 2026-12-13 \
      --seed-dir ~/arena-965dc88e-trade-mcp/data_ticks/XAUUSD_i
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trade_mcp.candle_replay import TIMEFRAMES, aggregate_ticks, load_local_tick_files  # noqa: E402

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _safe_symbol(symbol: str) -> str:
    safe = "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)
    if not safe:
        raise ValueError(f"Invalid symbol: {symbol!r}")
    return safe


def _auto_seed_dirs(home: Path, symbol: str) -> list[Path]:
    dirs: list[Path] = []
    dirs.extend(sorted(home.glob(f"arena-*-trade-mcp/data_ticks/{symbol}")))
    dirs.append(Path("/media/joshua/Linux/Trade/trade-mcp/data_ticks") / symbol)
    return [d for d in dirs if d.is_dir()]


def _auto_log_dirs(home: Path) -> list[Path]:
    dirs = [
        home / "trade-mcp-live" / "logs",
        home / "trade-mcp" / "logs",
        Path("/media/joshua/SATA500/Trade/trade-mcp/logs"),
        Path("/media/joshua/Linux/Trade/trade-mcp/logs"),
    ]
    dirs.extend(sorted(home.glob("arena-*-trade-mcp/logs")))
    return [d for d in dirs if d.is_dir()]


def _seed_days(seed_dirs: list[Path], symbol: str) -> dict[date, Path]:
    found: dict[date, Path] = {}
    for seed_dir in seed_dirs:
        for path in sorted(seed_dir.glob(f"{symbol}_*.jsonl.gz")):
            raw = path.name[len(symbol) + 1: -len(".jsonl.gz")]
            if DAY_RE.match(raw):
                try:
                    found.setdefault(date.fromisoformat(raw), path)
                except ValueError:
                    continue
    return found


def _recorder_days(log_dirs: list[Path], symbol: str) -> dict[date, list[Path]]:
    found: dict[date, list[Path]] = {}
    for log_dir in log_dirs:
        for path in sorted(log_dir.glob(f"s1_ticks_{symbol}_*.jsonl")):
            raw = path.name[len(f"s1_ticks_{symbol}_"): -len(".jsonl")]
            match = re.match(r"(\d{8})", raw)  # 20261125 or 20261125T151317Z
            if match is None:
                continue
            stamp = match.group(1)
            try:
                day = date.fromisoformat(f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:]}")
            except ValueError:
                continue
            if path not in found.setdefault(day, []):
                found[day].append(path)
    return found


def _read_gz_ticks(path: Path) -> list:
    if not path.is_file():
        return []
    try:
        # the same tolerant reader the studio uses: damaged lines skipped, order fixed
        return load_local_tick_files([path])
    except ValueError:
        return []  # empty or unusable archive day


def _read_recorder_ticks(paths: list[Path], day: date) -> tuple[list, int]:
    usable = sorted({path for path in paths if path.is_file()})
    if not usable:
        return [], 0
    file_stats: list[dict] = []
    try:
        ticks = load_local_tick_files(usable, file_stats=file_stats)
    except ValueError:
        ticks = []
    bad_lines = sum(int(stat.get("bad_lines", 0)) for stat in file_stats)
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()
    end = start + 86400.0
    return [tick for tick in ticks if start <= tick.ts < end], bad_lines


def _write_gz(path: Path, rows: list[tuple[float, float, float]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.GzipFile(filename=str(path), mode="wb", mtime=0) as stream:
        if rows:
            payload = "".join(
                json.dumps({"ts": ts, "bid": bid, "ask": ask}, separators=(",", ":")) + "\n"
                for ts, bid, ask in rows
            )
            stream.write(payload.encode("utf-8"))


def _write_candles(path: Path, symbol: str, day: date, ticks: list) -> int:
    timeframes = {
        tf: [candle.payload() for candle in aggregate_ticks(ticks, seconds)]
        for tf, seconds in TIMEFRAMES.items()
    }
    blob = {
        "symbol": symbol,
        "date": day.isoformat(),
        "source": "tick_aggregate",
        "timeframes": timeframes,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(blob, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return sum(len(bars) for bars in timeframes.values())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", nargs="+", default=["XAUUSD_i"], help="symbols to export (default XAUUSD_i)")
    parser.add_argument("--from", dest="date_from", help="first day YYYY-MM-DD (default: earliest source day)")
    parser.add_argument("--to", dest="date_to", help="last day YYYY-MM-DD (default: latest source day)")
    parser.add_argument("--out-dir", type=Path, default=Path.home() / "trade-mcp" / "data_ticks",
                        help="output root; files land in <out-dir>/<SYM>/ (default ~/trade-mcp/data_ticks)")
    parser.add_argument("--seed-dir", action="append", type=Path, default=[],
                        help="existing per-day archive to copy from (repeatable; auto-detected if omitted)")
    parser.add_argument("--seed-shift-seconds", type=float, default=7200.0,
                        help="seconds added to archive (seed) timestamps to reach chart clock "
                             "(default 7200 = UTC→GMT+2, measured against recorder data; "
                             "pass 0 if the archive already stores chart clock)")
    parser.add_argument("--logs-dir", action="append", type=Path, default=[],
                        help="recorder logs directory with s1_ticks_<SYM>_YYYYMMDD.jsonl (repeatable)")
    parser.add_argument("--no-candles", action="store_true", help="only the tick .jsonl.gz files, no M1..M30")
    parser.add_argument("--force", action="store_true", help="rebuild days that already have a .done marker")
    args = parser.parse_args()

    home = Path.home()
    log_dirs = [d for d in ([*args.logs_dir, *_auto_log_dirs(home)] if args.logs_dir else _auto_log_dirs(home))]
    any_seed = False
    any_recorder = False
    exit_code = 0

    for raw_symbol in args.symbols:
        symbol = _safe_symbol(raw_symbol)
        seed_dirs = [d for d in ([*args.seed_dir] if args.seed_dir else _auto_seed_dirs(home, symbol))]
        seed_dirs = [*seed_dirs, *([d for d in _auto_seed_dirs(home, symbol) if d not in seed_dirs] if args.seed_dir else [])]
        seeds = _seed_days(seed_dirs, symbol)
        recorders = _recorder_days(log_dirs, symbol)
        any_seed = any_seed or bool(seeds)
        any_recorder = any_recorder or bool(recorders)

        if args.date_from:
            first = date.fromisoformat(args.date_from)
        elif seeds or recorders:
            first = min([*seeds, *recorders])
        else:
            print(f"{symbol}: no source days found (no --from given, no seed/recorder data)", file=sys.stderr)
            exit_code = 2
            continue
        if args.date_to:
            last = date.fromisoformat(args.date_to)
        elif seeds or recorders:
            last = max([*seeds, *recorders])
        else:
            last = first
        if last < first:
            print("--to must be on or after --from", file=sys.stderr)
            return 2

        out_root = (args.out_dir / symbol).resolve()
        print(f"{symbol}: {len(seeds)} seed day(s) in {len(seed_dirs)} dir(s), "
              f"{len(recorders)} recorder day(s) -> {out_root}")
        day = first
        total_ticks = 0
        written = 0
        skipped = 0
        empty = 0
        while day <= last:
            out_gz = out_root / f"{symbol}_{day.isoformat()}.jsonl.gz"
            out_done = Path(str(out_gz) + ".done")
            out_candles = out_root / f"{symbol}_{day.isoformat()}.candles.json"
            candles_needed = not args.no_candles and (args.force or not out_candles.is_file())
            rewrite = args.force or not out_done.is_file()

            ticks: list = []
            origin = "existing"
            bad_lines = 0
            if rewrite:
                seed_path = seeds.get(day)
                recorder_paths = recorders.get(day)
                if recorder_paths:
                    out_root.mkdir(parents=True, exist_ok=True)
                    ticks, bad_lines = _read_recorder_ticks(recorder_paths, day)
                    _write_gz(out_gz, [(t.ts, t.bid, t.ask) for t in ticks])
                    origin = "recorder"
                elif seed_path is not None:
                    out_root.mkdir(parents=True, exist_ok=True)
                    ticks = _read_gz_ticks(seed_path)
                    if args.seed_shift_seconds:
                        ticks = [replace(t, ts=t.ts + args.seed_shift_seconds) for t in ticks]
                        origin = f"seed{args.seed_shift_seconds:+.0f}s"
                    else:
                        origin = "seed"
                    _write_gz(out_gz, [(t.ts, t.bid, t.ask) for t in ticks])
                elif out_gz.is_file():
                    ticks = _read_gz_ticks(out_gz) if candles_needed else []
                    origin = "existing"
                else:
                    _write_gz(out_gz, [])
                    origin = "empty"
            elif candles_needed and out_gz.is_file():
                ticks = _read_gz_ticks(out_gz)

            if rewrite:
                if ticks:
                    out_done.write_text("done\n", encoding="utf-8")
                    written += 1
                else:
                    empty += 1
                total_ticks += len(ticks)
                bar_count = 0
                if ticks and candles_needed:
                    bar_count = _write_candles(out_candles, symbol, day, ticks)
                detail = f"{origin}: {len(ticks)} ticks"
                if bad_lines:
                    detail += f", {bad_lines} bad line(s) skipped"
                if bar_count:
                    detail += f", candles {bar_count} bars"
                elif args.no_candles:
                    detail += ", candles skipped"
                print(f"  {day.isoformat()}  {detail}")
            else:
                skipped += 1
                if candles_needed and out_gz.is_file():
                    ticks = _read_gz_ticks(out_gz)
                    if ticks:
                        _write_candles(out_candles, symbol, day, ticks)
            day += timedelta(days=1)

        print(f"{symbol}: done — {written} day(s) with ticks ({total_ticks:,} ticks), "
              f"{empty} empty day(s), {skipped} day(s) resumed from .done")

    if not any_seed and not any_recorder and not args.date_from:
        print("No tick sources discovered; pass --seed-dir/--logs-dir or --from/--to.", file=sys.stderr)
        return 2
    print("ORDERS=0 | read-only sources | no synthetic quotes")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
