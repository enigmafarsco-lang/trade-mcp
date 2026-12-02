#!/usr/bin/env python3
"""Counterfactual SL-floor audit (G1) for the 2026-11-30 missed-impulse review.

Question: if hard stops had a floor of `k * ATR_1m` (ATR computed from 1s tick
mids, Wilder-smoothed), would today's cluster of hard-SL losers have been
stopped out anyway, or would they have caught the recovery?

For every trade in an exported tick window (see export_tick_window.py) this
replays the 1s ticks with a WIDER stop only:

    cf_dist = max(|entry - SL_orig|, k * ATR_1m)      (k from --k, default 1,1.5,2)

Honest limits (read before believing the numbers):
  * The counterfactual replays ONLY the stop-loss. TP / profit-ratchet /
    break-even-lock / partial-bank exits are NOT re-simulated — for trades whose
    counterfactual stop is never touched we report mark-to-market PnL at the end
    of the horizon (--minutes, default 15). That under-counts trades that would
    have banked profit and over-counts still-bleeding ones; treat it as a bound,
    not a backtest.
  * Trades that did NOT exit at/near SL in reality get Δ=+0 by construction
    (their counterfactual exit time is unchanged).
  * PnL is scaled with the symbol's value-per-point = median over the journal
    (pnl / |dir * (exit - entry) * lot|), because the journal does not record a
    contract factor.
  * ATR_1m needs ≥5 mid-bars before entry; entries too early in the window are
    flagged `atr_unavailable` and skipped for the counterfactual.
  * `be_reclaimed` = did mid touch/cross ENTRY within the horizon AFTER the
    original exit — i.e. would the wide stop (not a BE-lock) have survived to a
    flat exit?

Read-only. Never touches MT5, never sends orders.

Example:
  python3 scripts/audit_sl_floor.py \
      --analysis-dir reports/analysis/2026-11-30_1630-1905 \
      --journal logs/gold_demo_v5_trades.jsonl --journal logs/multi_symbol_aw_v5_trades.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import re
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

OPEN_KEYS = ("opened_utc", "opened_at", "open_time", "open_at", "entry_time", "entry_ts", "created_utc", "open")
CLOSE_KEYS = ("closed_utc", "closed_at", "close_time", "exit_time", "exit_ts", "closed")
ENTRY_KEYS = ("avg_entry", "entry_price", "open_price", "price_open", "entry")
EXIT_KEYS = ("exit_price", "close_price", "price_close", "exit")
PNL_KEYS = ("net_pnl_usd", "pnl_usd", "profit_usd", "pnl", "profit")
SIDE_KEYS = ("side", "type", "action")
SL_KEYS = ("sl", "sl_price", "stop_loss", "sl_level", "stop_price", "hard_sl", "sl_price_usd", "stopLoss", "sl_rate")
LOT_KEYS = ("lot", "lots", "lot_size", "volume", "size", "qty", "quantity")
REASON_KEYS = ("exit_reason", "close_reason", "reason", "exit_type", "close_type", "exit_kind", "exit_desc")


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


def _dirn(side: str) -> int:
    return 1 if side == "BUY" else -1 if side == "SELL" else 0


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
                rows.append({"_unparseable": line[:80]})
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    return rows


def inspect(journal: Path, rows: list[dict]) -> None:
    from collections import Counter
    print(f"\n=== {journal}  ({len(rows)} lines) ===")
    key_counter: Counter[tuple[str, ...]] = Counter()
    for r in rows:
        key_counter[tuple(sorted(r))] += 1
    for keys, n in key_counter.most_common(10):
        print(f"keys x{n}: {list(keys)}")
    for r in rows[:2]:
        print("sample:", json.dumps(r, ensure_ascii=False)[:300])


def _classify_exit(reason: Any, exit_p, sl0, d0) -> str:
    r = str(reason or "").lower()
    if r:
        if any(t in r for t in ("hard", "stop", "sl")) and "trail" not in r:
            return "sl"
        if "tp" in r or "take" in r:
            return "tp"
        if "trail" in r:
            return "trail"
        if "be" in r or "break" in r:
            return "be"
        if "partial" in r:
            return "partial"
        if "max" in r and "hold" in r:
            return "maxhold"
    if exit_p is not None and sl0 is not None and d0 and d0 > 0:
        if abs(exit_p - sl0) <= 0.05 * d0:
            return "sl"  # proxy: closed essentially at the stop price
    return "unknown"


def _bars_from_mids(ticks: list[tuple[float, float]]):
    bars: dict[int, list[float]] = {}
    for ts, mid in sorted(ticks):
        key = int(ts // 60) * 60
        b = bars.get(key)
        if b is None:
            bars[key] = [mid, mid, mid, mid]
        else:
            if mid > b[0]:
                b[0] = mid
            elif mid < b[1]:
                b[1] = mid
            b[2] = mid
            b[3] = mid
    return [(k, bars[k][0], bars[k][1], bars[k][2]) for k in sorted(bars)]


def _atr(bars, period: int = 14):
    if len(bars) < 5:
        return None, len(bars)
    trs = []
    prev_c = None
    for _, h, l, c in bars:
        if prev_c is None:
            tr = h - l
        else:
            tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
        prev_c = c
    if len(trs) >= period:
        atr = statistics.fmean(trs[:period])
        for tr in trs[period:]:
            atr = (atr * (period - 1) + tr) / period
        return atr, len(trs)
    return statistics.fmean(trs), len(trs)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--analysis-dir", required=True, type=Path)
    ap.add_argument("--journal", action="append", required=True, type=Path)
    ap.add_argument("--k", default="1.0,1.5,2.0", help="comma-separated ATR multiples for the SL floor")
    ap.add_argument("--minutes", type=float, default=15.0, help="replay horizon after entry (default 15)")
    ap.add_argument("--day", default=None)
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="print one row per trade per k")
    ap.add_argument("--json", action="store_true", help="emit a machine-readable JSON_RESULTS line at the end (used by audit_multi_day.py)")
    args = ap.parse_args()

    ks = [float(x) for x in args.k.split(",") if x.strip()]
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

    # ---- load + parse trades ----
    trades: list[dict] = []
    total_lines = 0
    sl_key_seen = set()
    for journal in args.journal:
        rows = load_rows(journal)
        total_lines += len(rows)
        if args.inspect:
            inspect(journal, rows)
            continue
        for i, r in enumerate(rows):
            if "_unparseable" in r:
                continue
            for k in SL_KEYS:
                if r.get(k) is not None:
                    sl_key_seen.add(k)
            sym = r.get("symbol") or r.get("sym") or "?"
            side = _side(_first(r, SIDE_KEYS))
            pnl = _num(_first(r, PNL_KEYS))
            o_dt, c_dt = _parse_iso(_first(r, OPEN_KEYS)), _parse_iso(_first(r, CLOSE_KEYS))
            entry = _num(_first(r, ENTRY_KEYS))
            exit_p = _num(_first(r, EXIT_KEYS))
            sl0 = _num(_first(r, SL_KEYS))
            lot = _num(_first(r, LOT_KEYS)) or 1.0
            reason = _first(r, REASON_KEYS)
            o = o_dt.timestamp() if o_dt else None
            c = c_dt.timestamp() if c_dt else None
            if o is None and c is not None:
                hold = _num(r.get("hold_seconds") or r.get("hold_sec"))
                o = c - hold if hold is not None else c
            if c is None:
                c = o
            trades.append({
                "journal": journal.name, "idx": i, "symbol": str(sym), "side": side,
                "dirn": _dirn(side), "pnl": pnl, "o": o, "c": c, "entry": entry,
                "exit": exit_p, "sl0": sl0, "lot": lot, "reason": reason,
            })
    if args.inspect:
        return 0
    print(f"=== window {day} {from_hhmm}-{to_hhmm} UTC | trades parsed={len(trades)} from {total_lines} lines ===")
    print(f"SL keys detected in journals: {sorted(sl_key_seen) or 'NONE — SL derived from exit price for hard-SL exits'}")

    # ---- pass 1: symbol value-per-point (median) from journal itself ----
    vp_samples: dict[str, list[float]] = {}
    for t in trades:
        e, x, lot, pnl, d = t["entry"], t["exit"], t["lot"], t["pnl"], t["dirn"]
        if None in (e, x, pnl) or d == 0:
            continue
        denom = d * (x - e) * lot
        if abs(denom) < 1e-12:
            continue
        vp = pnl / denom
        if vp > 0:
            vp_samples.setdefault(t["symbol"], []).append(vp)
    vp_all = [v for vs in vp_samples.values() for v in vs]
    vp_global = statistics.median(vp_all) if vp_all else 1.0
    vp_sym = {s: statistics.median(vs) for s, vs in vp_samples.items()}
    print("value-per-point (median, from journal):", {s: round(v, 4) for s, v in sorted(vp_sym.items())} or "none", f"| global fallback={vp_global:.4f}")

    # ---- pass 2: per-trade tick replay ----
    H = args.minutes * 60.0
    results: list[dict] = []
    for t in trades:
        o, c = t["o"], t["c"]
        e, sl0 = t["entry"], t["sl0"]
        sym = t["symbol"]
        res = dict(t)
        res["vp"] = vp_sym.get(sym, vp_global)
        res["cf"] = {}
        if o is None or e is None or t["dirn"] == 0:
            res["skip"] = "no-timestamps-or-entry"
            results.append(res)
            continue
        tick_path = _find_tick_file(args.analysis_dir, sym)
        if tick_path is None:
            res["skip"] = "no-ticks-in-export"
            results.append(res)
            continue
        t_end = min(o + H, win_end)
        pre_mids: list[tuple[float, float]] = []
        post: list[tuple[float, float]] = []
        try:
            with gzip.open(tick_path, "rt", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                        ts = float(row["ts"]); mid = 0.5 * (float(row["bid"]) + float(row["ask"]))
                    except Exception:
                        continue
                    if o - 1800.0 <= ts < o:
                        pre_mids.append((ts, mid))
                    elif o <= ts <= t_end:
                        post.append((ts, mid))
        except Exception as ex:
            res["skip"] = f"cannot-read:{ex}"
            results.append(res)
            continue
        post.sort(key=lambda x: x[0])
        bars = _bars_from_mids(pre_mids)
        atr, n_bars = _atr(bars)
        res["atr"] = atr
        res["atr_bars"] = n_bars
        res["n_post_ticks"] = len(post)
        d0 = abs(e - sl0) if sl0 is not None else None
        res["d0"] = d0
        res["exit_class"] = _classify_exit(t["reason"], t["exit"], sl0, d0)
        # Journals on this system do NOT store the SL price. For trades whose
        # exit is classified as hard-SL, the exit price IS the stop level
        # (up to slippage, which marginally overstates d0) — derive it so the
        # counterfactual can run at all. Other exit classes are left alone.
        sl_derived = False
        if sl0 is None and res["exit_class"] == "sl" and t["exit"] is not None:
            sl0 = t["exit"]
            sl_derived = True
            d0 = abs(e - sl0)
            res["sl_derived"] = True
            res["d0"] = d0
        else:
            res["sl_derived"] = False
        res["partial_window"] = bool(o < win_start or t_end > win_end)
        # break-even reclaim: mid touched entry within horizon AFTER original close
        reclaim = False
        if c is not None:
            for ts, mid in post:
                if ts > c:
                    if (t["dirn"] > 0 and mid >= e) or (t["dirn"] < 0 and mid <= e):
                        reclaim = True
                        break
        res["be_reclaimed"] = reclaim
        if sl0 is None:
            res["skip"] = "no-sl-in-journal(and exit not hard-SL)"
            results.append(res)
            continue
        if atr is None:
            res["skip"] = "atr_unavailable"
            results.append(res)
            continue
        if not post:
            res["skip"] = "no-ticks-in-horizon"
            results.append(res)
            continue
        for k in ks:
            cf_dist = max(d0, k * atr)
            sl_cf = e - cf_dist if t["dirn"] > 0 else e + cf_dist
            mae = mfe = 0.0
            stopped = False
            stop_ts = None
            for ts, mid in post:
                adverse = (e - mid) if t["dirn"] > 0 else (mid - e)
                favorable = (mid - e) if t["dirn"] > 0 else (e - mid)
                if adverse > mae:
                    mae = adverse
                if favorable > mfe:
                    mfe = favorable
                if t["dirn"] > 0 and mid <= sl_cf:
                    stopped, stop_ts = True, ts
                    break
                if t["dirn"] < 0 and mid >= sl_cf:
                    stopped, stop_ts = True, ts
                    break
            end_mid = post[-1][1] if not stopped else sl_cf
            pnl_cf = t["dirn"] * (end_mid - e) * t["lot"] * res["vp"]
            pnl_act = t["pnl"] if t["pnl"] is not None else None
            res["cf"][k] = {
                "sl_cf": sl_cf, "dist_cf": cf_dist, "stopped": stopped, "stop_ts": stop_ts,
                "pnl_cf": pnl_cf, "delta": (pnl_cf - pnl_act) if pnl_act is not None else None,
                "mae": mae, "mfe": mfe,
            }
        results.append(res)

    # ---- report ----
    k_stats: dict[str, dict] = {}
    n_derived = sum(1 for r in results if r.get("sl_derived"))
    if n_derived:
        print(f"SL derived from exit price for {n_derived} hard-SL trades (journal has no SL key; d0 marginally overstated by slippage)")
    n_hard = sum(1 for r in results if r.get("exit_class") == "sl")
    n_rep = sum(1 for r in results if r.get("cf"))
    print(f"hard-SL total={n_hard}  replayable={n_rep}  (morning trades before window open are counted in replayable=0 due to missing pre-entry ATR)")
    skipped = [r for r in results if r.get("skip")]
    for k in ks:
        print(f"\n--- SL floor k={k}  (cf_dist = max(orig, {k}×ATR_1m), horizon={args.minutes:.0f}m) ---")
        k_stats[str(k)] = {}
        for label, subset in (("hard-SL exits", [r for r in results if r.get("exit_class") == "sl" and k in r.get("cf", {})]),
                              ("all replayable ", [r for r in results if k in r.get("cf", {})])):
            n = len(subset)
            if n == 0:
                print(f"  {label:<16}: n=0")
                continue
            stopped = sum(1 for r in subset if r["cf"][k]["stopped"])
            reclaim = sum(1 for r in subset if r["be_reclaimed"])
            pnl_cf = sum(r["cf"][k]["pnl_cf"] for r in subset)
            pnl_act = sum((r["pnl"] or 0.0) for r in subset)
            delta = sum((r["cf"][k]["delta"] or 0.0) for r in subset)
            mtm = n - stopped
            print(f"  {label:<16}: n={n:3d}  cf_stopped={stopped:3d} (MTM rest={mtm:3d})  be_reclaimed={reclaim:3d}")
            print(f"                   ΣPnL_actual={pnl_act:+.2f}  ΣPnL_cf(MTM)={pnl_cf:+.2f}  Δ={delta:+.2f}")
            if label.startswith("hard"):
                k_stats[str(k)] = {"n": n, "stopped": stopped, "reclaim": reclaim,
                                   "pnl_actual": pnl_act, "pnl_cf": pnl_cf, "delta": delta}
        if args.verbose:
            print(f"  {'time':>19} {'symbol':<16}{'side':<5}{'pnl$':>8}{'cls':>8}{'stopped':>8}{'Δ$':>8}{'reclaim':>8}")
            for r in results:
                if k not in r.get("cf", {}):
                    continue
                cf = r["cf"][k]
                tstr = datetime.fromtimestamp(r["o"], tz=timezone.utc).strftime("%m-%d %H:%M:%S") if r["o"] else "?"
                print(f"  {tstr:>19} {r['symbol']:<16}{r['side']:<5}{(r['pnl'] or 0):>8.2f}{r['exit_class']:>8}"
                      f"{str(cf['stopped']):>8}{(cf['delta'] or 0):>+8.2f}{str(r['be_reclaimed']):>8}")

    print("\n--- skips / coverage ---")
    from collections import Counter
    for reason, n in Counter(r.get("skip") for r in skipped).most_common():
        print(f"  skip[{reason}] = {n}")
    print("\n--- honesty notes ---")
    print("  * Δ>0 means the wider floor would have paid vs the real tight SL (MTM bound, no TP/ratchet replay).")
    print("  * sl_derived trades (journal has no SL key): d0 = |entry − exit| ≥ true SL distance ⇒ CF floor slightly")
    print("    wider than a true k×ATR floor; this biases Δ downward for those trades, not upward.")
    print("  * If almost everything is still `cf_stopped=False` AND `be_reclaimed=True`, G1 likely helps;")
    print("    if cf_stopped≈n with larger losses, G1 hurts. Multi-day windows decide, not one afternoon.")
    if args.json:
        def _in_win(r):
            o = r.get("o"); c = r.get("c") or o
            if o is None:
                return False
            return o < win_end and (c if c is not None else o) >= win_start
        obj = {
            "day": day, "from_utc": from_hhmm, "to_utc": to_hhmm,
            "trades_parsed": len(results),
            "hard_total": sum(1 for r in results if r.get("exit_class") == "sl"),
            "hard_in_window": sum(1 for r in results if r.get("exit_class") == "sl" and _in_win(r)),
            "replayable": sum(1 for r in results if r.get("cf")), "sl_derived": n_derived, "k": k_stats,
        }
        print("JSON_RESULTS " + json.dumps(obj, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
