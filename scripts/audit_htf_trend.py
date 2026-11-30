#!/usr/bin/env python3
"""Counterfactual audit, v2: does the SIDE of a trade align with the SLOW trend?

Unlike audit_trend_gate.py (single move over a short lookback), this builds
1-minute mid-price bars from the exported 1s ticks and computes two EMAs
(fast/slow, default 9/21). For every in-window journaled trade it classifies:

  agree         — trade direction == slow-trend direction (EMA_fast vs EMA_slow,
                  separation >= --flat-eps % of price)
  countertrend  — trade direction opposite slow trend
  flat          — EMAs too close together to call a trend
  insufficient  — fewer than --warmup pre-entry bars available (start of export)

It then reports ΣPnL per group overall and per engine / per symbol, plus the
what-if Δ of skipping countertrend trades. Purely read-only: no MT5, no
orders, no journal edits, no strategy changes.

Note on history: exported tick windows start at --from, so EMAs only see data
inside the window. Trades soon after the window start are tagged "insufficient".
For full-day accuracy, re-export from earlier (e.g. --from 00:00 or 14:00).

Example:
  python3 scripts/audit_htf_trend.py \
      --analysis-dir reports/analysis/2026-11-30_1630-1905 \
      --journal logs/multi_symbol_aw_v5_trades.jsonl \
      --journal logs/gold_demo_v5_trades.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from bisect import bisect_right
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


def build_bars(ts, mid):
    """1-minute bars: (minute_epoch, close_mid) using last tick of each minute."""
    bars = []
    cur_min, cur_close = None, None
    for t, m in zip(ts, mid):
        mnt = int(t) // 60 * 60
        if cur_min is None or mnt == cur_min:
            cur_min, cur_close = mnt, m
            continue
        bars.append((cur_min, cur_close))
        cur_min, cur_close = mnt, m
    if cur_min is not None:
        bars.append((cur_min, cur_close))
    return bars


def ema_series(closes, period):
    k = 2.0 / (period + 1)
    out, prev = [], closes[0]
    for c in closes:
        prev = c * k + prev * (1 - k)
        out.append(prev)
    return out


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
    ap.add_argument("--fast", type=int, default=9, help="fast EMA period in bars (1 bar = 1 minute)")
    ap.add_argument("--slow", type=int, default=21, help="slow EMA period in bars")
    ap.add_argument("--flat-eps", type=float, default=0.02, help="min EMA separation %% of price to call a trend (default 0.02)")
    ap.add_argument("--warmup", type=int, default=30, help="min pre-entry bars required (default 30)")
    args = ap.parse_args()

    summary_path = args.analysis_dir / "summary.json"
    meta = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    day = meta.get("day")
    from_hhmm = meta.get("from_utc", "00:00")
    to_hhmm = meta.get("to_utc", "24:00")
    if not day:
        print("summary.json not found or missing 'day' — pass an exported window.", file=sys.stderr)
        return 2
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    h0, m0 = (int(x) for x in from_hhmm.split(":")[:2])
    h1, m1 = (int(x) for x in to_hhmm.split(":")[:2])
    win_start, win_end = base + h0 * 3600 + m0 * 60, base + h1 * 3600 + m1 * 60

    rows = trades(args.journal)
    cache: dict[str, list[tuple[float, float]] | None] = {}

    def bars_for(sym: str):
        if sym not in cache:
            p = _find_tick_file(args.analysis_dir, sym)
            if not p:
                cache[sym] = None
            else:
                ts, mid = load_ticks(p)
                cache[sym] = build_bars(ts, mid)
        return cache[sym]

    groups: dict[str, list[float]] = {"agree": [], "countertrend": [], "flat": [], "insufficient": []}
    by_engine: dict[str, dict[str, list[float]]] = {}
    by_symbol: dict[str, dict[str, float]] = {}
    n_no_ticks = 0
    n_no_times = 0
    n_unknown_sym = 0

    print(f"window {day} {from_hhmm}-{to_hhmm} UTC | EMA{args.fast}/EMA{args.slow} on 1m bars | trend-eps {args.flat_eps}% | warmup {args.warmup} bars\n")
    print(f"{'closed':>19} {'symbol':<18} {'side':<4} {'emaDiff%':>8} {'verdict':<13} {'pnl$':>8} {'engine'}")
    for r in rows:
        sym = r.get("symbol") or r.get("sym") or "?"
        side = _side(r.get("side") or r.get("type"))
        pnl = _num(r.get("net_pnl_usd") or r.get("pnl_usd") or r.get("pnl") or r.get("profit_usd"))
        eng = str(r.get("engine") or r.get("_engine") or r.get("model") or "?")
        opened = _parse_iso(r.get("opened_utc") or r.get("opened_at") or r.get("created_utc"))
        if opened is None:
            n_no_times += 1
            if sym == "?":
                n_unknown_sym += 1
            continue
        o_ts = opened.timestamp()
        if not (win_start <= o_ts < win_end):
            continue
        bars = bars_for(sym) if sym != "?" else None
        if bars is None:
            n_no_ticks += 1
            if sym == "?":
                n_unknown_sym += 1
            pnl_v = pnl or 0.0
            print(f"{str(opened):>19} {str(sym):<18} {side:<4} {'n/a':>8} {'NO-TICKS':<13} {pnl_v:>+8.2f} {eng}")
            continue
        cut = bisect_right([b[0] for b in bars], int(o_ts) // 60 * 60 - 60)
        pre = bars[:cut]
        pnl_v = pnl or 0.0
        if len(pre) < args.warmup:
            verdict = "insufficient"
            diff_s = "n/a"
        else:
            closes = [b[1] for b in pre]
            ef = ema_series(closes, args.fast)[-1]
            es = ema_series(closes, args.slow)[-1]
            diff = (ef - es) / es * 100.0 if es else 0.0
            if abs(diff) < args.flat_eps:
                verdict = "flat"
            elif (diff > 0) == (side == "BUY"):
                verdict = "agree"
            else:
                verdict = "countertrend"
            diff_s = f"{diff:+.3f}"
        groups[verdict].append(pnl_v)
        by_engine.setdefault(eng, {k: [] for k in groups})[verdict].append(pnl_v)
        d = by_symbol.setdefault(str(sym), {})
        d[verdict] = d.get(verdict, 0.0) + pnl_v
        d[verdict + "_n"] = d.get(verdict + "_n", 0) + 1
        print(f"{str(opened):>19} {str(sym):<18} {side:<4} {diff_s:>8} {verdict:<13} {pnl_v:>+8.2f} {eng}")

    print("\n=== Summary: ΣPnL by verdict (in-window trades with ticks) ===")
    for k in ("agree", "flat", "countertrend", "insufficient"):
        v = groups[k]
        n = len(v)
        print(f"{k:<13} n={n:3d}  ΣPnL={sum(v):+8.2f}$  avg={(sum(v)/n if n else 0.0):+.2f}$")
    counter = sum(groups["countertrend"])
    kept = sum(groups["agree"]) + sum(groups["flat"])
    allp = kept + counter
    print(f"\nWhat-if countertrend trades had been skipped: Δ = {-counter:+.2f}$ "
          f"(kept {kept:+.2f}$ vs baseline {allp:+.2f}$)")
    print(f"Excluded: {n_no_ticks} without tick file/symbol, {n_no_times} without parsed open time "
          f"(of which journal symbol was '?': {n_unknown_sym})")

    print("\n=== By engine: agree vs countertrend (ΣPnL) ===")
    for eng, g in sorted(by_engine.items(), key=lambda kv: -sum(sum(x) for x in kv[1].values())):
        a, c, f, ins = sum(g["agree"]), sum(g["countertrend"]), sum(g["flat"]), sum(g["insufficient"])
        print(f"{eng:<28} agree={a:+8.2f}$ (n={len(g['agree'])})  countertrend={c:+8.2f}$ (n={len(g['countertrend'])})  flat={f:+8.2f}$ (n={len(g['flat'])})  insuf={ins:+8.2f}$ (n={len(g['insufficient'])})")

    print("\n=== By symbol: countertrend wins/losses ===")
    ct_items = [(s, d) for s, d in by_symbol.items() if d.get("countertrend_n", 0)]
    if not ct_items:
        print("(no countertrend-classified trades with ticks)")
    for s, d in sorted(ct_items, key=lambda kv: kv[1].get("countertrend", 0.0)):
        print(f"{s:<18} countertrend ΣPnL={d.get('countertrend',0.0):+8.2f}$ over n={int(d.get('countertrend_n',0))} trades")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
