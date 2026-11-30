#!/usr/bin/env python3
"""Counterfactual audit: would a higher-timeframe (lookback) trend gate skip losing trades?

For every in-window journaled trade, computes the net mid-price move over the
PRE-ENTRY lookback window (default 15min) from the exported 1s ticks, labels the
trade as:

  agree        — trade direction == pre-entry trend (or trend FLAT: neutral)
  countertrend — trade direction opposite pre-entry trend   → "would-skip"

and reports ΣPnL for the two groups, overall and per engine. Purely read-only;
no MT5, no orders, no changes to Studio or journals.

Example:
  python3 scripts/audit_trend_gate.py \
      --analysis-dir ~/trade-mcp-live/reports/analysis/2026-11-30_1630-1905 \
      --journal ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl \
      --journal ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_trade_journal import _find_tick_file, _num, _parse_iso, _side  # noqa: E402


def load_ticks(path: Path):
    ts, mid = [], []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
                ts.append(float(r["ts"]))
                mid.append(0.5 * (float(r["bid"]) + float(r["ask"])))
            except Exception:
                continue
    return ts, mid


def trades(paths: list[Path]) -> list[dict[str, Any]]:
    out = []
    for p in paths:
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        o = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    o["_journal"] = p.name
                    out.append(o)
        except OSError as e:
            print(f"WARNING: cannot read {p}: {e}", file=sys.stderr)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--analysis-dir", required=True, type=Path)
    ap.add_argument("--journal", action="append", required=True, type=Path)
    ap.add_argument("--lookback", type=int, default=900, help="pre-entry trend lookback in seconds (default 900 = 15min)")
    ap.add_argument("--trend-min", type=float, default=0.05, help="min |move| %% over lookback to call a trend (default 0.05%%)")
    args = ap.parse_args()

    summary_path = args.analysis_dir / "summary.json"
    meta = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    day = meta.get("day")
    from_hhmm = meta.get("from_utc", "00:00")
    to_hhmm = meta.get("to_utc", "24:00")
    if not day:
        print("summary.json not found or missing day — pass an exported window.", file=sys.stderr)
        return 2
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    h0, m0 = (int(x) for x in from_hhmm.split(":")[:2])
    h1, m1 = (int(x) for x in to_hhmm.split(":")[:2])
    win_start, win_end = base + h0 * 3600 + m0 * 60, base + h1 * 3600 + m1 * 60

    rows = trades(args.journal)
    # cache ticks per symbol (they are small in an exported window)
    cache: dict[str, tuple[list[float], list[float]]] = {}

    def ticks_for(sym: str):
        if sym not in cache:
            p = _find_tick_file(args.analysis_dir, sym)
            cache[sym] = load_ticks(p) if p else ([], [])
        return cache[sym]

    groups: dict[str, list[float]] = {"agree": [], "countertrend": [], "flat": []}
    by_engine: dict[str, dict[str, list[float]]] = {}
    print(f"{'closed':>19} {'symbol':<18} {'side':<4} {'trend%':>7} {'verdict':<13} {'pnl$':>8} {'engine'}")
    for r in rows:
        sym = r.get("symbol") or r.get("sym") or "?"
        side = _side(r.get("side") or r.get("type"))
        pnl = _num(r.get("net_pnl_usd") or r.get("pnl_usd") or r.get("pnl") or r.get("profit_usd"))
        opened = _parse_iso(r.get("opened_utc") or r.get("opened_at") or r.get("created_utc"))
        closed = _parse_iso(r.get("closed_utc") or r.get("closed_at") or r.get("exit_time"))
        if opened is None or closed is None:
            continue
        o_ts = opened.timestamp()
        if not (win_start <= o_ts < win_end):
            continue
        tick_path = _find_tick_file(args.analysis_dir, sym)
        if tick_path is None:
            print(f"{str(closed):>19} {str(sym):<18} {side:<4} {'n/a':>7} NO-TICKS     {pnl if pnl is not None else float('nan'):>8.2f} {r.get('_journal','?')}")
            continue
        ts, mid = ticks_for(sym)
        j = bisect_left(ts, o_ts)
        i = bisect_left(ts, o_ts - args.lookback)
        j = min(j, len(ts) - 1)
        trend_pct = None
        if j > i and mid[i] > 0:
            trend_pct = (mid[j] - mid[i]) / mid[i] * 100.0
        pnl_v = pnl or 0.0
        eng = str(r.get("_engine") or r.get("engine") or "?")
        if trend_pct is None or abs(trend_pct) < args.trend_min:
            verdict = "flat"
        elif (trend_pct > 0) == (side == "BUY"):
            verdict = "agree"
        else:
            verdict = "countertrend"
        groups[verdict].append(pnl_v)
        by_engine.setdefault(eng, {"agree": [], "countertrend": [], "flat": []})[verdict].append(pnl_v)
        trend_s = f"{trend_pct:+.2f}" if trend_pct is not None else "n/a"
        pnl_s = f"{pnl_v:+.2f}"
        print(f"{str(closed):>19} {str(sym):<18} {side:<4} {trend_s:>7} {verdict:<13} {pnl_s:>8} {eng}")

    print("\n=== Summary: ΣPnL by verdict (in-window trades only) ===")
    for k in ("agree", "flat", "countertrend"):
        v = groups[k]
        print(f"{k:<13} n={len(v):3d}  ΣPnL={sum(v):+8.2f}$  avg={sum(v)/len(v) if v else 0:+.2f}$")
    kept = sum(groups["agree"]) + sum(groups["flat"])
    lost = sum(groups["countertrend"])
    print(f"\nWhat-if countertrend were skipped: ΣPnL {groups['agree'] and kept + 0 or kept:+.2f}$ vs with countertrend {sum(groups['agree'])+sum(groups['flat'])+lost:+.2f}$  (Δ = {-lost:+.2f}$)")
    print("\n=== By engine ===")
    for eng, g in sorted(by_engine.items(), key=lambda kv: -sum(sum(x) for x in kv[1].values())):
        a = sum(g["agree"]); c = sum(g["countertrend"]); f = sum(g["flat"])
        print(f"{eng:<22} agree={a:+8.2f}$ (n={len(g['agree'])})  countertrend={c:+8.2f}$ (n={len(g['countertrend'])})  flat={f:+8.2f}$ (n={len(g['flat'])})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
