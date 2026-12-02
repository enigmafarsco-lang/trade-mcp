#!/usr/bin/env python3
"""Audit big 1-second-tick impulses vs journal entries: missed / caught / wrong-side.

For every symbol in an exported window (export_tick_window.py output), finds the
largest non-overlapping H-minute price impulses (default H=5) and cross-checks the
trade journals:

  direction  symbol   start  Δpts  Δ%   class    journal trade (if any)
  UP/DOWN    XAUUSD_i 16:58  18.4  0.5% caught  BUY 16:58:40 +250.92
  UP/DOWN    ...                        wrong    SELL 16:49:07 -8.64
  UP/DOWN    ...                        missed   (no journal entry)

Read-only. Never touches MT5 / never sends orders.

Example:
  python3 scripts/audit_missed_impulses.py \
      --analysis-dir reports/analysis/2026-11-30_1630-1905 \
      --journal logs/gold_demo_v5_trades.jsonl --journal logs/multi_symbol_aw_v5_trades.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_trade_journal import _find_tick_file, _num, _parse_iso, _side, CLOSE_KEYS, ENTRY_KEYS, OPEN_KEYS, PNL_KEYS, SIDE_KEYS  # noqa: E402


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


def find_impulses(ts: list[float], mid: list[float], horizon_s: float, min_pct: float, top_k: int):
    n = len(ts)
    cand = []
    for i in range(n):
        j = bisect_left(ts, ts[i] + horizon_s)
        if j >= n:
            break
        dpct = (mid[j] - mid[i]) / mid[i] * 100.0
        dpts = mid[j] - mid[i]
        cand.append((abs(dpct), dpct, dpts, ts[i], ts[j], i, j))
    cand.sort(key=lambda c: -c[0])
    picked = []
    for c in cand:
        if c[0] < min_pct:
            break
        _, _, _, t0, t1, _, _ = c
        overlap = any(not (t1 <= p[3] or t0 >= p[4]) for p in picked)
        if overlap:
            continue
        picked.append(c)
        if len(picked) >= top_k:
            break
    picked.sort(key=lambda c: c[3])
    return picked


def journal_rows(paths: list[Path]) -> list[dict[str, Any]]:
    rows = []
    for p in paths:
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        obj["_journal"] = p.name
                        rows.append(obj)
        except OSError as e:
            print(f"WARNING: cannot read journal {p}: {e}", file=sys.stderr)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--analysis-dir", required=True, type=Path)
    ap.add_argument("--journal", action="append", required=True, type=Path)
    ap.add_argument("--horizon", type=int, default=300, help="impulse horizon in seconds (default 300 = 5min)")
    ap.add_argument("--min-pct", type=float, default=0.20, help="minimum |move| %% to count as impulse (default 0.20)")
    ap.add_argument("--top-k", type=int, default=3, help="impulses per symbol (default 3)")
    ap.add_argument("--grace", type=int, default=60, help="seconds before impulse start that still count as 'entry during move' (default 60)")
    args = ap.parse_args()

    rows = journal_rows(args.journal)
    trades_by_symbol: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        trades_by_symbol.setdefault(str(r.get("symbol") or r.get("sym") or "").upper(), []).append(r)

    totals = {"caught": 0, "wrong": 0, "missed": 0, "impulse_pts_up": 0.0, "impulse_pts_down": 0.0}
    print(f"{'symbol':<22} {'impulse':>19} {'dir':<4} {'d%':>6} {'class':<6} trade")
    for tf in sorted(args.analysis_dir.glob("ticks_*.jsonl.gz")):
        sym = tf.name[len("ticks_"):-len(".jsonl.gz")]
        ts, mid = load_ticks(tf)
        if len(ts) < 10:
            continue
        imps = find_impulses(ts, mid, args.horizon, args.min_pct, args.top_k)
        jrows = trades_by_symbol.get(sym.upper(), [])
        def norm(s: str) -> str:
            import re
            return re.sub(r"[^A-Za-z0-9]", "", s).upper()
        if not jrows:
            for cand in trades_by_symbol.items():
                if norm(cand[0]) == norm(sym) or norm(cand[0]) == norm(sym).rstrip("I") or norm(sym) == norm(cand[0]).rstrip("I"):
                    jrows = cand[1]
                    break
        for c in imps:
            _, dpct, dpts, t0, t1, _, _ = c
            direction = "UP" if dpct >= 0 else "DOWN"
            totals["impulse_pts_up" if direction == "UP" else "impulse_pts_down"] += abs(dpts)
            cls = "missed"
            trade_desc = ""
            best_trade: dict[str, Any] | None = None
            grace_start = t0 - args.grace
            for r in jrows:
                o = _parse_iso(r.get("opened_utc") or r.get("opened_at") or r.get("opened"))
                cl = _parse_iso(r.get("closed_utc") or r.get("closed_at"))
                o_ts = o.timestamp() if o else None
                c_ts = cl.timestamp() if cl else None
                if o_ts is None:
                    hold = _num(r.get("hold_seconds") or r.get("hold_sec"))
                    o_ts = (c_ts - hold) if (c_ts is not None and hold is not None) else c_ts
                if o_ts is None:
                    continue
                if grace_start <= o_ts <= t1:
                    best_trade = r
                    break
            if best_trade is not None:
                sd = _side((best_trade.get("side") or best_trade.get("type")))
                want = "BUY" if direction == "UP" else "SELL"
                cls = "caught" if sd == want else "wrong"
                pnl = best_trade.get("net_pnl_usd")
                pnl_s = f"{pnl:+.2f}" if isinstance(pnl, (int, float)) else "n/a"
                opened = best_trade.get("opened_utc") or best_trade.get("opened_at")
                trade_desc = f"{sd} @{opened} {pnl_s}$ [{best_trade.get('_journal', '?')}]"
            totals[cls] += 1
            t_str = datetime.fromtimestamp(t0, tz=timezone.utc).strftime("%H:%M:%S")
            print(f"{sym:<22} {t_str:>19} {direction:<4} {dpct:>+5.2f}% {cls:<6} {trade_desc}")
    print(f"\nTOTALS: caught={totals['caught']} wrong-side={totals['wrong']} missed={totals['missed']} | impulse magnitude up={totals['impulse_pts_up']:.2f} down={totals['impulse_pts_down']:.2f} (price points)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
