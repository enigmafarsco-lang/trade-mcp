#!/usr/bin/env python3
"""Entry-quality audit: stale-quote / spread / freeze gates (G2) + speed stats (G4 inputs).

For every trade in an exported tick window this measures, at ENTRY time:

  * spread      — bid/ask spread of the tick nearest to entry (points and % of mid)
  * age         — seconds since the previous tick at entry time
  * frozen      — length of the identical-(bid,ask) run in the 60s before entry
  * speed60     — |move over the prior 60s| as % of price (the quantity Studio's
                  dynamic sizing is supposed to scale with)
  * n_ticks_60  — ticks in the prior 60s (thin tape detector)

Then it evaluates three what-if SKIP gates (each alone and combined) against
realized PnL: skip trades with frozen>=N, or spread% >= P, or age >= S seconds.

It also prints journal keys containing 'dyn' (evidence of whether dynamic-lot
decisions are even logged) and speed60 buckets vs PnL — the raw material for
G4 (dynamic_sizing in production). The actual dynamic-lot counterfactual CANNOT
be computed here without the production formula; paste it and we finish G4.

Read-only. Never touches MT5, never sends orders.

Example:
  python3 scripts/audit_entry_gates.py \
      --analysis-dir reports/analysis/2026-11-30_1630-1905 \
      --journal logs/gold_demo_v5_trades.jsonl --journal logs/multi_symbol_aw_v5_trades.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

OPEN_KEYS = ("opened_utc", "opened_at", "open_time", "open_at", "entry_time", "entry_ts", "created_utc", "open")
CLOSE_KEYS = ("closed_utc", "closed_at", "close_time", "exit_time", "exit_ts", "closed")
ENTRY_KEYS = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
PNL_KEYS = ("net_pnl_usd", "pnl_usd", "profit_usd", "pnl", "profit")
SIDE_KEYS = ("side", "type", "action")
LOT_KEYS = ("lot", "lots", "lot_size", "volume", "size", "qty", "quantity")


def _parse_iso(v: Any):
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


def _num(v: Any):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _first(row: dict, keys):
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


def _find_tick_file(analysis_dir: Path, sym: str):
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


def load_rows(journal: Path) -> list[dict]:
    rows = []
    with journal.open("r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def _pct(xs: list[float], q: float):
    if not xs:
        return None
    xs = sorted(xs)
    i = min(len(xs) - 1, max(0, int(round(q / 100.0 * (len(xs) - 1)))))
    return xs[i]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--analysis-dir", required=True, type=Path)
    ap.add_argument("--journal", action="append", required=True, type=Path)
    ap.add_argument("--max-freeze", type=int, default=3, help="what-if gate: skip if identical (bid,ask) run >= N ticks (default 3)")
    ap.add_argument("--max-spread-pct", type=float, default=0.05, help="what-if gate: skip if spread >= P percent of mid (default 0.05)")
    ap.add_argument("--max-age", type=float, default=5.0, help="what-if gate: skip if last tick before entry is older than S seconds (default 5)")
    ap.add_argument("--day", default=None)
    ap.add_argument("--json", action="store_true", help="emit a machine-readable JSON_RESULTS line at the end (used by audit_multi_day.py)")
    args = ap.parse_args()

    summary_path = args.analysis_dir / "summary.json"
    meta = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.exists() else {}
    day = args.day or meta.get("day")
    if not day:
        print("Cannot determine day: pass --day or run inside an exported window (summary.json).", file=sys.stderr)
        return 2
    from_hhmm = meta.get("from_utc") or "00:00"
    to_hhmm = meta.get("to_utc") or "24:00"
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    h0, m0 = (int(x) for x in from_hhmm.split(":")[:2])
    h1, m1 = (int(x) for x in to_hhmm.split(":")[:2])
    win_start, win_end = base + h0 * 3600 + m0 * 60, base + h1 * 3600 + m1 * 60

    trades: list[dict] = []
    dyn_keys: set[str] = set()
    lot_values: set[str] = set()
    for journal in args.journal:
        for r in load_rows(journal):
            for k in r:
                if "dyn" in k.lower():
                    dyn_keys.add(k)
            lot = _first(r, LOT_KEYS)
            if lot is not None:
                lot_values.add(str(lot))
            sym = r.get("symbol") or r.get("sym") or "?"
            side = _side(_first(r, SIDE_KEYS))
            pnl = _num(_first(r, PNL_KEYS))
            o_dt = _parse_iso(_first(r, OPEN_KEYS))
            c_dt = _parse_iso(_first(r, CLOSE_KEYS))
            o = o_dt.timestamp() if o_dt else None
            c = c_dt.timestamp() if c_dt else None
            if o is None and c is not None:
                hold = _num(r.get("hold_seconds") or r.get("hold_sec"))
                o = c - hold if hold is not None else c
            if c is None:
                c = o
            trades.append({"symbol": str(sym), "side": side, "pnl": pnl, "o": o, "c": c})

    print(f"=== window {day} {from_hhmm}-{to_hhmm} UTC | trades parsed={len(trades)} ===")
    print(f"journal keys containing 'dyn'  : {sorted(dyn_keys) or 'NONE (dynamic-lot decisions are NOT logged)'}")
    print(f"lot values seen in journals    : {sorted(lot_values) or 'none'}")

    for t in trades:
        o = t["o"]
        t.update(spread=None, spread_pct=None, age=None, frozen=None,
                 speed60=None, move60_dir=None, n_ticks_60=0, mid0=None, mid60=None)
        if o is None:
            continue
        tick_path = _find_tick_file(args.analysis_dir, t["symbol"])
        if tick_path is None:
            continue
        pre60: list[tuple[float, float, float]] = []   # (ts, bid, ask)
        near: list[tuple[float, float, float]] = []    # within ±2s of entry
        try:
            with gzip.open(tick_path, "rt", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        ts = float(row["ts"]); bid = float(row["bid"]); ask = float(row["ask"])
                    except Exception:
                        continue
                    if o - 60.0 <= ts <= o:
                        pre60.append((ts, bid, ask))
                    if o - 2.0 <= ts <= o + 2.0:
                        near.append((ts, bid, ask))
        except Exception:
            continue
        if not pre60:
            continue
        pre60.sort(key=lambda x: x[0])
        near.sort(key=lambda x: abs(x[0] - o))
        ts0, bid0, ask0 = pre60[-1]
        mid0 = 0.5 * (bid0 + ask0)
        # spread/age from nearest tick to entry (else last pre-entry tick)
        if near:
            _, bidn, askn = near[0]
            t["spread"] = askn - bidn
            t["spread_pct"] = (askn - bidn) / (0.5 * (bidn + askn)) * 100.0
        else:
            t["spread"] = ask0 - bid0
            t["spread_pct"] = (ask0 - bid0) / mid0 * 100.0
        # age: last tick strictly before entry vs entry
        before = [x for x in pre60 if x[0] <= o]
        t["age"] = (o - before[-1][0]) if before else None
        t["n_ticks_60"] = len(pre60)
        # frozen run: identical (bid,ask) suffix inside the 60s pre-entry tape
        suffix = 0
        prev = None
        for _, bid, ask in reversed(pre60):
            cur = (bid, ask)
            if prev is None or cur == prev:
                suffix += 1
                prev = cur
            else:
                break
        t["frozen"] = suffix - 1
        # speed60: move over the prior 60s as % of the 60s-ago price
        mid60 = 0.5 * (pre60[0][1] + pre60[0][2])
        if mid60:
            t["mid0"], t["mid60"] = mid0, mid60
            move = mid0 - mid60
            t["speed60"] = abs(move) / mid60 * 100.0
            t["move60_dir"] = move

    ts_fmt = lambda ts: datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%m-%d %H:%M:%S") if ts else "?"
    print(f"\n{'closed':>19} {'symbol':<16}{'side':<5}{'pnl$':>8}{'spr%':>8}{'age_s':>7}{'frz':>4}{'n60':>5}{'speed60%':>9}")
    for t in trades:
        if t["speed60"] is None and t["spread"] is None:
            print(f"{ts_fmt(t['c']):>19} {t['symbol']:<16}{t['side']:<5}{(t['pnl'] or 0):>8.2f}  (no ticks)")
            continue
        print(f"{ts_fmt(t['c']):>19} {t['symbol']:<16}{t['side']:<5}{(t['pnl'] or 0):>8.2f}"
              f"{(t['spread_pct'] or 0):>8.4f}{(t['age'] if t['age'] is not None else float('nan')):>7.2f}"
              f"{(t['frozen'] if t['frozen'] is not None else -1):>4}{t['n_ticks_60']:>5}{(t['speed60'] or 0):>9.4f}")

    gate_stats: dict[str, dict] = {}

    def _gate(pred, label):
        skipped = [t for t in trades if t["spread"] is not None and pred(t)]
        losers = sum((t["pnl"] or 0) for t in skipped if (t["pnl"] or 0) < 0)
        winners = sum((t["pnl"] or 0) for t in skipped if (t["pnl"] or 0) > 0)
        delta = -losers - winners
        gate_stats[label] = {"n": len(skipped), "saved_losses": -losers, "lost_winners": winners, "net_delta": delta}
        print(f"  gate[{label}]: skip n={len(skipped):3d}  saved_losses={-losers:+.2f}  lost_winners={winners:+.2f}  net_ΔPNL={delta:+.2f}")
        return skipped

    print("\n--- what-if SKIP gates (pnl of skipped trades is removed from the day) ---")
    g_f = _gate(lambda t: (t["frozen"] or 0) >= args.max_freeze, f"frozen>={args.max_freeze}")
    g_s = _gate(lambda t: (t["spread_pct"] or 0) >= args.max_spread_pct, f"spread%>={args.max_spread_pct}")
    g_a = _gate(lambda t: (t["age"] or 0) >= args.max_age, f"age>={args.max_age}s")
    comb = _gate(lambda t: (t["frozen"] or 0) >= args.max_freeze or (t["spread_pct"] or 0) >= args.max_spread_pct or (t["age"] or 0) >= args.max_age,
                 "COMBINED")

    spreads = [t["spread_pct"] for t in trades if t["spread_pct"] is not None]
    frozens = [t["frozen"] for t in trades if t["frozen"] is not None]
    print("\n--- percentiles ---")
    for name, xs in (("spread_pct", spreads), ("frozen", [float(x) for x in frozens])):
        if xs:
            print(f"  {name:>10}: p50={_pct(xs,50):.4f} p75={_pct(xs,75):.4f} p90={_pct(xs,90):.4f} p95={_pct(xs,95):.4f}  n={len(xs)}")

    print("\n--- speed60 buckets vs PnL (raw material for G4 dynamic_sizing) ---")
    edges = [0.0, 0.1, 0.2, 0.35, 0.6, 1.0, 2.0, float("inf")]
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        bucket = [t for t in trades if t["speed60"] is not None and lo <= t["speed60"] < hi]
        if not bucket:
            continue
        wins = sum(1 for t in bucket if (t["pnl"] or 0) > 0)
        pnl = sum((t["pnl"] or 0) for t in bucket)
        hi_s = "inf" if hi == float("inf") else f"{hi:.2f}"
        print(f"  speed60 [{lo:.2f},{hi_s})%: n={len(bucket):3d}  win%={100*wins/len(bucket):5.1f}  ΣPnL={pnl:+.2f}  avg={pnl/len(bucket):+.2f}")

    print("\n--- G4 status: dynamic_sizing in production ---")
    print("  This script cannot compute the dynamic-lot counterfactual without the production formula.")
    print("  To finish G4, paste:  (a) compute_dynamic_l1_lot  (b) compute_dynamic_add_lot")
    print("  and the output of:  grep -rn 'dynamic_sizing\\|VSNAP6_24H' ~/trade-mcp-live --include=*.py | head -50")
    print("  Also useful:  grep -rn 'compute_dynamic' ~/trade-mcp-live --include=*.py -A 25 | head -80")
    if args.json:
        in_win = [t for t in trades if t["spread"] is not None]
        obj = {
            "day": day, "from_utc": from_hhmm, "to_utc": to_hhmm,
            "trades_parsed": len(trades), "with_ticks": len(in_win),
            "pnl_with_ticks": sum((t["pnl"] or 0.0) for t in in_win),
            "gates": gate_stats,
        }
        print("JSON_RESULTS " + json.dumps(obj, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
