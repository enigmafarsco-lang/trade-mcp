#!/usr/bin/env python3
"""Per-trade MAE/MFE analysis for trades journals against an exported tick window.

Reads closed-trade journals (JSONL, one trade per line — the same files Studio
writes under logs/, e.g. multi_symbol_aw_v5_trades.jsonl / gold_demo_v5_trades.jsonl)
and an analysis window produced by export_tick_window.py, then prints a per-trade
table:

  time  symbol  side  pnl$ | MAE (max adverse excursion, price points)
                           | MFE (max favorable excursion, price points)
                           | spread@entry | frozen ticks in the 60s before entry
                           | adverse as % of entry price | partial/out-of-window flags

Read-only. Never touches MT5, never sends orders. Ticks come from the exported
<analysis-dir>/ticks_*.jsonl.gz; trades outside the exported window are reported
but not measured (re-export a wider window for them).

Example:
  python3 scripts/analyze_trade_journal.py \
      --analysis-dir reports/analysis/2026-11-30_1630-1715 \
      --journal logs/gold_demo_v5_trades.jsonl --journal logs/multi_symbol_aw_v5_trades.jsonl

Use --inspect first if the journal schema is unknown — it prints the key
histogram per journal instead of metrics.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

OPEN_KEYS = ("opened_utc", "opened_at", "open_time", "open_at", "entry_time", "entry_ts", "created_utc", "open")
CLOSE_KEYS = ("closed_utc", "closed_at", "close_time", "exit_time", "exit_ts", "closed")
ENTRY_KEYS = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
EXIT_KEYS = ("exit_price", "close_price", "price_close", "exit")
PNL_KEYS = ("net_pnl_usd", "pnl_usd", "profit_usd", "pnl", "profit")
SIDE_KEYS = ("side", "type", "action")


def _parse_iso(v: Any) -> datetime | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    try:
        f = float(s)
        if f > 1e9:
            return datetime.fromtimestamp(f, tz=timezone.utc)
    except ValueError:
        pass
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _first(row: dict[str, Any], keys) -> datetime | float | str | None:
    for k in keys:
        v = row.get(k)
        if v is not None:
            return v
    return None


def _side(v: Any) -> str:
    s = str(v or "").upper()
    if "BUY" in s or s == "0":
        return "BUY"
    if "SELL" in s or s == "1":
        return "SELL"
    return s or "?"


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _find_tick_file(analysis_dir: Path, sym: str) -> Path | None:
    norm = lambda s: re.sub(r"[^A-Za-z0-9]", "", str(s)).upper()
    target = norm(sym)
    if not target:
        return None
    cands = []
    for p in analysis_dir.glob("ticks_*.jsonl.gz"):
        stem = norm(p.name[len("ticks_"):-len(".jsonl.gz")])
        if stem == target or stem == target + "I" or target == stem + "I":
            return p
        if target in stem or stem in target:
            cands.append(p)
    return sorted(cands, key=lambda p: len(p.name))[0] if cands else None


def load_rows(journal: Path) -> list[dict[str, Any]]:
    rows = []
    with journal.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                rows.append({"_unparseable": line[:80]})
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def inspect(journal: Path, rows: list[dict[str, Any]]) -> None:
    print(f"\n=== {journal}  ({len(rows)} lines) ===")
    key_counter: Counter[tuple[str, ...]] = Counter()
    for r in rows:
        key_counter[tuple(sorted(r))] += 1
    for keys, n in key_counter.most_common(10):
        print(f"keys x{n}: {list(keys)}")
    for r in rows[:2]:
        print("sample:", json.dumps(r, ensure_ascii=False)[:300])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--analysis-dir", required=True, type=Path)
    ap.add_argument("--journal", action="append", required=True, type=Path)
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--day", default=None)
    args = ap.parse_args()

    summary_path = args.analysis_dir / "summary.json"
    day = args.day
    if summary_path.exists():
        meta = json.loads(summary_path.read_text(encoding="utf-8"))
        day = day or meta.get("day")
    if not day:
        print("Cannot determine day: pass --day or run inside an exported window (summary.json).", file=sys.stderr)
        return 2

    # Window bounds from summary.json if present, else whole day
    meta = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    from_hhmm = meta.get("from_utc") or "00:00"
    to_hhmm = meta.get("to_utc") or "24:00"
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    h0, m0 = (int(x) for x in from_hhmm.split(":")[:2])
    h1, m1 = (int(x) for x in to_hhmm.split(":")[:2])
    win_start, win_end = base + h0 * 3600 + m0 * 60, base + h1 * 3600 + m1 * 60

    any_rows = False
    totals = {"trades": 0, "pnl": 0.0, "analyzed": 0, "out_of_window": 0}
    for journal in args.journal:
        rows = load_rows(journal)
        if args.inspect:
            inspect(journal, rows)
            continue
        any_rows = True
        print(f"\n=== {journal}  ({len(rows)} trades) ===")
        print(f"{'closed':>19} {'symbol':<18} {'side':<4} {'pnl$':>9} | MAE / MFE (pts)  spr@entry  fr60  adv%entry  flags")
        for r in rows:
            if "_unparseable" in r:
                print(f"UNPARSEABLE LINE: {r['_unparseable']}")
                continue
            sym = r.get("symbol") or r.get("sym") or "?"
            side = _side(_first(r, SIDE_KEYS))
            pnl = _num(_first(r, PNL_KEYS))
            open_dt = _parse_iso(_first(r, OPEN_KEYS))
            close_dt = _parse_iso(_first(r, CLOSE_KEYS))
            entry = _num(_first(r, ENTRY_KEYS))
            exitp = _num(_first(r, EXIT_KEYS))
            o = open_dt.timestamp() if open_dt else None
            c = close_dt.timestamp() if close_dt else None
            if o is None and c is not None:
                hold = _num(r.get("hold_seconds") or r.get("hold_sec"))
                if hold is not None:
                    o = c - hold
            if o is None:
                o = c
            if c is None:
                c = o
            flags = []
            if o is None or c is None:
                flags.append("no-timestamps")
            if c < win_start or o >= win_end:
                totals["out_of_window"] += 1
                print(f"{str(close_dt):>19} {str(sym):<18} {side:<4} {pnl if pnl is not None else float('nan'):>9.2f} | OUT OF EXPORTED WINDOW")
                continue
            partial = bool(o < win_start or c > win_end)
            totals["trades"] += 1
            totals["pnl"] += (pnl or 0.0)
            tick_path = _find_tick_file(args.analysis_dir, sym)
            if tick_path is None or entry is None:
                why = "no ticks in export" if tick_path is None else "journal lacks entry price"
                print(f"{str(close_dt):>19} {str(sym):<18} {side:<4} {pnl if pnl is not None else float('nan'):>9.2f} | {why}")
                continue
            lo, hi = max(o, win_start), min(c, win_end)
            mae = mfe = 0.0
            n = 0
            spr_entry = None
            frozen_60s = None
            pre_entry: list[tuple[float, float, float]] = []
            try:
                with gzip.open(tick_path, "rt", encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            row = json.loads(line)
                            ts = float(row["ts"]); bid = float(row["bid"]); ask = float(row["ask"])
                        except Exception:
                            continue
                        if lo <= ts <= hi:
                            mid = 0.5 * (bid + ask)
                            if side == "SELL":
                                adverse, favorable = mid - entry, entry - mid
                            else:
                                adverse, favorable = entry - mid, mid - entry
                            mae = max(mae, adverse); mfe = max(mfe, favorable); n += 1
                            if spr_entry is None:
                                spr_entry = ask - bid
                        elif ts < o and ts >= o - 60.0:
                            pre_entry.append((ts, bid, ask))
            except Exception as e:
                print(f"{str(close_dt):>19} {str(sym):<18} {side:<4} {pnl if pnl is not None else float('nan'):>9.2f} | cannot read {tick_path.name}: {e}")
                continue
            if n == 0:
                print(f"{str(close_dt):>19} {str(sym):<18} {side:<4} {pnl if pnl is not None else float('nan'):>9.2f} | no ticks in [open,close]∩window")
                continue
            if pre_entry:
                suffix = 0; prev = None
                for ts, bid, ask in reversed(pre_entry):
                    if prev is None or (bid, ask) == prev:
                        suffix += 1; prev = (bid, ask)
                    else:
                        break
                frozen_60s = suffix - 1
            if partial:
                flags.append("partial")
            totals["analyzed"] += 1
            pnl_s = f"{pnl:+.2f}" if pnl is not None else "n/a"
            print(f"{str(close_dt):>19} {str(sym):<18} {side:<4} {pnl_s:>9} | {mae:.5f} / {mfe:.5f}  {spr_entry:.5f}  {frozen_60s!s:>4}  {mae/entry*100 if entry else 0:.3f}%  {','.join(flags)}")
    if not args.inspect:
        print(f"\nTOTALS: analyzed={totals['analyzed']} trades_in_window={totals['trades']} out_of_window={totals['out_of_window']} realized_pnl={totals['pnl']:+.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
