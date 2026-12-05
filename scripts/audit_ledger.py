#!/usr/bin/env python3
"""Entry/exit latency + REAL TRADE LEDGER audit (standalone, read-only, ORDERS=0).

One file, stock `python3` 3.10+, no checkout and no third-party package. It reads
the closed-trade JSONL journals the Studio already writes
(`logs/*trades*.jsonl`: gold_demo_v5_trades, multi_symbol_aw_v5_trades, ...) and
answers three questions with the engine's ACTUAL trades:

  * which EXIT REASON loses the money (stop vs trailing vs strategy close),
  * which SYMBOL and which UTC HOUR lose it,
  * how often the next trade opened inside the 180s cooldown (re-entry lockout).

Nothing is replayed, so no assumption about the feed is involved. Rows whose P&L
cannot belong to a real paper basket (a hold the engine cannot produce, or an
exact repeat of symbol+close time+P&L) are reported and priced OUT of the
`clean` totals instead of silently dominating the result.

Usage
-----
  # every *trades*.jsonl in the logs directory
  python3 audit_ledger.py --logs-dir ~/trade-mcp-live/logs

  # one journal, machine-readable
  python3 audit_ledger.py --ledger ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl --json

  # Studio manual-close request -> result latency
  python3 audit_ledger.py --logs-dir ~/trade-mcp-live/logs --close-journal

Exit 2 = bad input / nothing to read. Exit 0 never means a strategy is profitable.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any


def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None

def _epoch(value: Any) -> float:
    """Accept ISO-8601 (with Z) or an epoch number; 0.0 when it cannot be parsed."""
    if value is None:
        return 0.0
    try:
        f = float(value)
        return f if f > 1e9 else 0.0
    except (TypeError, ValueError):
        pass
    s = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0

def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0

LEDGER_OPEN = ("opened_utc", "opened_at", "open_time", "open_at", "entry_time", "entry_ts", "created_utc")

LEDGER_CLOSE = ("closed_utc", "closed_at", "close_time", "exit_time", "exit_ts")

LEDGER_ENTRY = ("avg_entry", "entry_price", "open_price", "price_open", "entry")

LEDGER_EXIT = ("exit_price", "close_price", "price_close", "exit")

LEDGER_PNL = ("net_pnl_usd", "pnl_usd", "profit_usd", "pnl", "profit")

LEDGER_SIDE = ("side", "type", "action")

LEDGER_STOP = ("stop_at_entry", "initial_stop", "stop_final", "stop", "sl", "stop_price", "sl_price")

LEDGER_PEAK = ("peak_favorable", "best_px", "peak_price", "mfe_price", "max_price", "peak")

LEDGER_ATR = ("atr_at_entry", "atr_entry", "atr")

LEDGER_STOP_DIST = ("initial_stop_dist_price", "stop_dist_price", "sl_dist")

LEDGER_SPREAD = ("entry_spread_price", "spread_price", "spread")

LEDGER_QTY = ("total_volume", "volume", "lots", "qty")

LEDGER_REASON = ("exit_reason", "close_reason", "reason")

UNKNOWN_SYMBOL = "?<no symbol in journal>"

STOP_REASONS = frozenset({"hard_sl", "hard_stop_loss", "stop_loss", "broker_sl_hit"})

INSTANT_STOP_SEC = 180.0

CLOCK_SKEW_TOLERANCE_SEC = 60.0

def max_plausible_hold_h() -> float:
    """Longest hold a paper basket can survive: max_hold_bars x M5, plus a weekend gap."""
    return 72.0

def _journal_files(logs: Path, explicit: list[Path] | None) -> list[Path]:
    if explicit:
        return [f for f in explicit if f.is_file()]
    return sorted(p for p in logs.glob("*trades*.jsonl") if p.is_file()) + sorted(
        p for p in logs.glob("*journal*.jsonl") if p.is_file()
    )

def read_ledger_rows(files: list[Path]) -> tuple[list[dict[str, Any]], dict[str, int]]:
    rows: list[dict[str, Any]] = []
    skipped: dict[str, int] = Counter()
    for f in files:
        with f.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    skipped["torn_or_partial_line"] += 1
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    skipped["unparsable_line"] += 1
                    continue
                if not isinstance(row, dict):
                    skipped["not_an_object"] += 1
                    continue
                side = str(_pick(row, LEDGER_SIDE) or "?").lower()
                opened = _epoch(_pick(row, LEDGER_OPEN))
                closed = _epoch(_pick(row, LEDGER_CLOSE))
                if opened <= 0.0 or closed <= 0.0:
                    skipped["no_open_or_close_timestamp"] += 1
                    continue
                rows.append(
                    {
                        "origin": "journal",
                        "symbol": str(row.get("symbol") or row.get("sym") or UNKNOWN_SYMBOL),
                        "no_symbol": not bool(row.get("symbol") or row.get("sym")),
                        "engine": str(row.get("engine") or row.get("model") or "?"),
                        "side": side,
                        "opened": opened,
                        "closed": closed,
                        "entry": _num(_pick(row, LEDGER_ENTRY)),
                        "exit": _num(_pick(row, LEDGER_EXIT)),
                        "pnl": _num(_pick(row, LEDGER_PNL)),
                        "reason": str(_pick(row, LEDGER_REASON) or "?"),
                        "stop": _num(_pick(row, LEDGER_STOP)),
                        "peak": _mfe(row, side, _num(_pick(row, LEDGER_ENTRY))),
                        "peak_key": _peak_key(row),
                        "atr": _num(_pick(row, LEDGER_ATR)),
                        "stop_dist": _num(_pick(row, LEDGER_STOP_DIST)),
                        "spread": _num(_pick(row, LEDGER_SPREAD)),
                        "qty": _num(_pick(row, LEDGER_QTY)),
                        "keys": sorted(row.keys()),
                        "clock_skew": (closed - opened) < -CLOCK_SKEW_TOLERANCE_SEC,
                        "file": f.name,
                    }
                )
    return rows, dict(skipped)

def ledger_verify(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Independent per-record recount, so a disagreement can be localised immediately."""
    per_file: dict[str, dict[str, Any]] = {}
    per_reason: dict[str, dict[str, Any]] = {}
    for r in rows:
        f = per_file.setdefault(r["file"], {"rows": 0, "net": 0.0})
        f["rows"] += 1
        f["net"] = round(f["net"] + r["pnl"], 2)
        g = per_reason.setdefault(f"{r['file']}::{r['reason']}", {"rows": 0, "net": 0.0})
        g["rows"] += 1
        g["net"] = round(g["net"] + r["pnl"], 2)
    return {"per_file": per_file, "per_reason": per_reason}

def ledger_report(rows: list[dict[str, Any]], *, cooldown: float = 180.0) -> dict[str, Any]:
    """Outcome by exit reason, by symbol and by hour: the engine's actual record.

    Unlike the tape replay this needs no assumptions about the feed, so it is the
    honest place to ask "does the exit rule lose money, or is the entry the problem".
    """
    if not rows:
        return {"trades": 0, "cooldown": cooldown}
    rows = sorted(rows, key=lambda r: r["opened"])
    by_reason: dict[str, dict[str, Any]] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    by_hour: dict[int, dict[str, Any]] = {}

    def bump(bucket: dict[Any, dict[str, Any]], key: Any, pnl: float, hold: float) -> None:
        b = bucket.setdefault(key, {"trades": 0, "net": 0.0, "wins": 0, "losses": 0, "holds": [], "size": 0.0})
        b["trades"] += 1
        b["net"] = round(b["net"] + pnl, 2)
        b["wins"] += 1 if pnl > 0 else 0
        b["losses"] += 1 if pnl < 0 else 0
        b["holds"].append(hold)
        b["size"] = round(b.get("size", 0.0) + abs(pnl), 2)

    for r in rows:
        hold = max(0.0, r["closed"] - r["opened"])
        bump(by_reason, r["reason"], r["pnl"], hold)
        bump(by_symbol, r["symbol"], r["pnl"], hold)
        bump(by_hour, datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour, r["pnl"], hold)

    def finish(bucket: dict[Any, dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for key, b in bucket.items():
            b = dict(b)
            b["key"] = key
            b["wr"] = round(100.0 * b["wins"] / b["trades"], 1)
            hs = sorted(b.pop("holds"))
            b["hold_min_med"] = round(hs[len(hs) // 2] / 60.0, 1) if hs else 0.0
            out.append(b)
        return sorted(out, key=lambda x: x["net"])

    nets = [r["pnl"] for r in rows]
    wins = [n for n in nets if n > 0]
    gl = -sum(n for n in nets if n < 0)
    holds = sorted(
        max(0.0, r["closed"] - r["opened"]) for r in rows if not r.get("clock_skew")
    )
    lost = 0
    by_symbol_rows: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_symbol_rows.setdefault(r["symbol"], []).append(r)
    for seq in by_symbol_rows.values():
        seq.sort(key=lambda r: r["opened"])
        lost += sum(1 for a, b in zip(seq, seq[1:], strict=False) if b["opened"] - a["closed"] < cooldown)
    # A "trade" that claims to have been open longer than a paper engine can hold a
    # basket (max_hold_bars=36 x M5 = 3h, plus a weekend gap) is a re-imported broker
    # reading, not a trade. Report it separately instead of letting it dominate.
    max_hold_s = max_plausible_hold_h() * 3600.0
    long_rows = [r for r in rows if (r["closed"] - r["opened"]) > max_hold_s]
    dup_key: Counter = Counter((r["symbol"], round(r["closed"]), round(r["pnl"], 2)) for r in rows)
    dup_rows = [r for r in rows if dup_key[(r["symbol"], round(r["closed"]), round(r["pnl"], 2))] > 1]
    clean = [r for r in rows if r not in long_rows and r not in dup_rows]
    skewed = [r for r in rows if r.get("clock_skew")]
    clean_nets = [r["pnl"] for r in clean]
    total_nets = [r["pnl"] for r in rows]
    notes: list[str] = []
    if len(rows) >= 70 and any(
        key in ("hard_sl", "hard_stop_loss") and b["trades"] / len(rows) > 0.30
        for key, b in by_reason.items()
    ) and lost / max(1, len(rows)) > 0.6:
        notes.append(
            "one exit reason owns >30% of the trades AND most re-entries land inside the cooldown: "
            "the same broker stop is probably being imported once per restart (reconcile-on-startup), "
            "so these rows over-count. Treat the exit-reason split as INFLATED until de-duplicated."
        )
    if long_rows or dup_rows:
        notes.append(
            f"{len(long_rows)} row(s) claim a hold longer than {max_plausible_hold_h():.0f}h and "
            f"{len(dup_rows)} row(s) repeat the same symbol+close time+P&L; they are priced OUT of "
            "`clean_*` below. Check whether a broker reconciliation re-journals closed positions."
        )
    return {
        "notes": notes,
        "max_plausible_hold_h": max_plausible_hold_h(),
        "suspicious_long_rows": len(long_rows),
        "duplicate_rows": len(dup_rows),
        "net_all_rows": round(sum(total_nets), 2),
        "net_clean_rows": round(sum(clean_nets), 2),
        "trades_clean": len(clean),
        "trades": len(rows),
        "net": round(sum(nets), 2),
        "wr": round(100.0 * len(wins) / len(rows), 1),
        "pf": round(sum(wins) / gl, 2) if gl > 0 else None,
        "hold_min_med": round(holds[len(holds) // 2] / 60.0, 1) if holds else 0.0,
        "clock_skew_rows": len(skewed),
        "clock_skew_examples": [
            {
                "symbol": r["symbol"],
                "file": r["file"],
                "closed_utc": datetime.fromtimestamp(r["closed"], tz=timezone.utc).strftime("%m-%d %H:%M"),
                "hold_min": round((r["closed"] - r["opened"]) / 60.0, 1),
            }
            for r in sorted(skewed, key=lambda r: r["closed"] - r["opened"])[:5]
        ],
        "cooldown": cooldown,
        "reentry_inside_cooldown": lost,
        "by_reason": finish(by_reason),
        "by_symbol": finish(by_symbol),
        "by_hour": finish(by_hour),
    }

def _peak_key(row: dict[str, Any]) -> str | None:
    """Which field, if any, carried an in-trade peak? Explains 'not measurable'."""
    for key in LEDGER_PEAK:
        if row.get(key) is not None:
            return key
    return None

def _mfe(row: dict[str, Any], side: str, entry: float) -> float:
    """Largest favourable excursion in price units, whichever way the journal stored it.

    `peak_favorable` is already an excursion; `best_px` is an absolute price, so it has
    to be signed against the entry. Getting this wrong makes every trade look as if it
    never went green, which is exactly the question the audit is here to answer.
    """
    if row.get("peak_favorable") is not None:
        return _num(row["peak_favorable"])
    best = _num(_pick(row, LEDGER_PEAK))
    if best <= 0.0 or entry <= 0.0:
        return 0.0
    # 0.5 x entry is a safe split: no intraday instrument's MFE reaches half its price
    if best > 0.5 * entry:
        return (best - entry) if side != "sell" else (entry - best)
    return best


def stop_slip_geometry(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """How much of the stop loss is the stop LEVEL and how much is the breach past it?

    Now that every M5 close row carries `stop_final`, a stop trade whose realised R is
    above 1.0 lost MORE than its own stop distance. That excess is pure slip: the level
    was right and the fill was late. Rewriting each breached stop to exactly R=1 gives
    the ceiling of what a tighter exit mechanic (limit / market-on-touch / broker stop)
    can recover -- without touching the stop distance itself.
    """
    out: dict[str, Any] = {"rows": 0}
    slips: list[float] = []
    usd_at_stop = 0.0
    usd_actual = 0.0
    breached = 0
    for r in rows:
        if r["reason"] not in STOP_REASONS or r.get("clock_skew"):
            continue
        entry, stop, exit_ = r["entry"], r["stop"], r["exit"]
        if entry <= 0.0 or stop <= 0.0 or exit_ <= 0.0:
            continue
        risk = abs(entry - stop)
        if risk <= 0.0:
            continue
        realised = (exit_ - entry) if r["side"] != "sell" else (entry - exit_)
        r_mult = -realised / risk
        out["rows"] += 1
        usd_actual += r["pnl"]
        # loss at the stop, preserving this trade's own $ per price unit
        per_price = abs(r["pnl"]) / max(1e-12, abs(realised)) if realised else 0.0
        usd_at_stop -= risk * per_price
        if r_mult > 1.0:
            breached += 1
            slips.append(r_mult - 1.0)
    if not out["rows"]:
        return out
    slips.sort()
    out.update({
        "breached": breached,
        "breach_share": round(100.0 * breached / out["rows"], 1),
        "slip_median_r": round(median(slips), 3) if slips else 0.0,
        "slip_p90_r": round(slips[int(0.9 * (len(slips) - 1))], 3) if slips else 0.0,
        "net_actual": round(usd_actual, 2),
        "net_at_stop": round(usd_at_stop, 2),
        "recoverable": round(usd_at_stop - usd_actual, 2),
    })
    return out

def print_slip(sl: dict[str, Any]) -> None:
    if not sl.get("rows"):
        return
    print()
    print("=" * 120)
    print("STOP BREACH COST  |  how much of the loss is the LEVEL and how much is the FILL?")
    print("=" * 120)
    print(f"  stop trades with entry+stop+exit: {sl['rows']}")
    print(f"  filled past their own stop       : {sl['breached']}  ({sl['breach_share']}% of them)")
    print(f"  extra slip beyond the stop       : median +{sl['slip_median_r']:.2f} R, p90 +{sl['slip_p90_r']:.2f} R")
    print(f"  actual on those trades           : ${sl['net_actual']:+.2f}")
    print(f"  same trades filled AT the stop   : ${sl['net_at_stop']:+.2f}")
    print(f"  => recoverable by fill quality   : ${sl['recoverable']:+.2f}")
    print("  this is a CEILING for better fills only; it does not change which trades happen.")

def journal_capability(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Which questions can this journal answer, and which are blocked by a missing field?

    Every audit question costs a field. Reporting a total is not enough: if no row carries
    a peak price, "the entry was bad" and "the exit gave it back" are the same row, and any
    conclusion about stops is a guess dressed as a measurement.
    """
    n = len(rows) or 1
    peak_key = Counter(r.get("peak_key") for r in rows if r.get("peak_key"))
    # A field can exist under a name this script does not know. Showing the real keys of a
    # few losing stop rows turns "0.0% present" into either a real gap or a naming bug.
    stop_rows = [r for r in rows if r["reason"] in STOP_REASONS]
    keys_seen: Counter = Counter()
    for r in stop_rows[:400]:
        for k in r.get("keys") or []:
            keys_seen[k] += 1
    return {
        "stop_row_keys": [k for k, _ in keys_seen.most_common(18)],
        "rows": len(rows),
        "with_stop_price": sum(1 for r in rows if r.get("stop", 0.0) > 0),
        "with_peak": sum(1 for r in rows if r.get("peak_key")),
        "with_atr": sum(1 for r in rows if r.get("atr", 0.0) > 0),
        "with_precise_symbol": sum(1 for r in rows if not r.get("no_symbol")),
        "peak_field": peak_key.most_common(3),
        "pct_stop_price": round(100.0 * sum(1 for r in rows if r.get("stop", 0.0) > 0) / n, 1),
        "pct_peak": round(100.0 * sum(1 for r in rows if r.get("peak_key")) / n, 1),
        "pct_precise_symbol": round(100.0 * sum(1 for r in rows if not r.get("no_symbol")) / n, 1),
    }

def print_capability(cap: dict[str, Any]) -> None:
    if not cap.get("rows"):
        return
    print()
    print("=" * 120)
    print("WHAT THIS JOURNAL CAN ANSWER  |  a missing field blocks a question, it does not answer it")
    print("=" * 120)
    print(f"  rows {cap['rows']}")
    print(f"  stop price present   {cap['pct_stop_price']:>5.1f}%   -> a stop-distance stat describes "
          f"{cap['with_stop_price']} rows, not all of them")
    print(f"  peak / MFE present   {cap['pct_peak']:>5.1f}%   -> 'entered into a reversal' vs "
          f"'gave the profit back' is {'ANSWERABLE' if cap['pct_peak'] > 50 else 'NOT ANSWERABLE'}")
    print(f"  symbol present       {cap['pct_precise_symbol']:>5.1f}%   -> per-symbol ranking "
          f"covers {cap['with_precise_symbol']} rows")
    if cap.get("stop_row_keys"):
        print(f"  real keys on a losing stop row: {', '.join(cap['stop_row_keys'])}")
        print("     (if a peak or stop field appears here under another name, the block above")
        print("      is under-reporting and this list is where the alias belongs)")
    if cap["peak_field"]:
        print(f"  peak field used: {', '.join(f'{k} ({v})' for k, v in cap['peak_field'])}")
    missing = []
    if cap["pct_peak"] <= 50:
        missing.append("peak_favorable (in-trade MFE in price units)")
    if cap["pct_precise_symbol"] < 100:
        missing.append("symbol on the close record")
    if cap["pct_stop_price"] < 100:
        missing.append("stop price at entry on the close record")
    if missing:
        print("  to answer the open questions the journals must start writing:")
        for m in missing:
            print(f"     - {m}")

def stop_anatomy(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the stop really was, relative to the entry that was really filled.

    For every stopped-out trade with a recorded `stop` this answers:
      * did the exit happen AT the stop (R ~= 1) or BEYOND it (R > 1: slippage / gap),
      * was the risk smaller than 1 ATR (R small in ATR terms => noise stop),
      * how much of the in-trade peak was handed back before the stop.
    """
    stopped = [r for r in rows if r["reason"] in STOP_REASONS]
    for r in stopped:
        if r.get("stop", 0.0) <= 0 and r.get("stop_dist", 0.0) > 0 and r["entry"] > 0:
            sgn0 = 1.0 if r["side"] == "buy" else -1.0
            r["stop"] = r["entry"] - sgn0 * r["stop_dist"]
    have_stop = [r for r in stopped if r["entry"] > 0 and r.get("stop", 0.0) > 0]
    rs: list[float] = []
    beyond = 0
    short = 0
    for r in have_stop:
        sgn = 1.0 if r["side"] == "buy" else -1.0
        risk = abs(r["entry"] - r["stop"])
        if risk <= 0:
            continue
        move = sgn * (r["exit"] - r["entry"])
        rr = -move / risk
        rs.append(rr)
        if rr > 1.05:
            beyond += 1
        if rr < 0.95:
            short += 1
    # Stop distance expressed in ATR units: below 1.0 ATR a stop is inside the bar's
    # ordinary range, which is where the "stopped out in 30 seconds" cohort comes from.
    # Only newer journals carry `atr_at_entry`, so this degrades to "n/a" on old files.
    in_atr: list[float] = []
    atr_buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in have_stop:
        if r.get("atr", 0.0) <= 0:
            continue
        units = abs(r["entry"] - r["stop"]) / r["atr"]
        in_atr.append(units)
        key = (
            "<0.75 ATR (inside noise)"
            if units < 0.75
            else "0.75-1.00 ATR"
            if units < 1.0
            else "1.00-1.60 ATR"
            if units < 1.6
            else ">=1.60 ATR"
        )
        atr_buckets[key].append(r)

    spread_mult: list[float] = []
    for r in have_stop:
        if r.get("spread", 0.0) <= 0:
            continue
        spread_mult.append(abs(r["entry"] - r["stop"]) / r["spread"])

    give_back: list[float] = []
    for r in have_stop:
        mfe = float(r.get("peak") or 0.0)
        stop_dist_px = abs(r["entry"] - r["stop"])
        # A "peak" larger than the stop distance by many multiples is not a peak, it is a
        # mismatched field (absolute price, another symbol, another units base). Accepting
        # it silently produced a "handed back 779%" line, which cannot be true.
        if mfe <= 0.0 or (stop_dist_px > 0.0 and mfe > 4.0 * stop_dist_px):
            continue
        sgn = 1.0 if r["side"] == "buy" else -1.0
        give_back.append(100.0 * (mfe - sgn * (r["exit"] - r["entry"])) / mfe)
    return {
        "stop_rows": len(stopped),
        "stop_rows_with_price": len(have_stop),
        "r_median": round(median(rs), 2) if rs else None,
        "r_p10": round(sorted(rs)[len(rs) // 10], 2) if rs else None,
        "r_p90": round(sorted(rs)[min(len(rs) - 1, 9 * len(rs) // 10)], 2) if rs else None,
        "exited_beyond_stop": beyond,
        "exited_before_stop": short,
        "peak_rows": len(give_back),
        "peak_rejected": sum(
            1 for r in have_stop
            if float(r.get("peak") or 0.0) > 0.0
            and abs(r["entry"] - r["stop"]) > 0.0
            and float(r["peak"]) > 4.0 * abs(r["entry"] - r["stop"])
        ),
        "giveback_pct_median": round(median(give_back), 1) if give_back else None,
        "atr_rows": len(in_atr),
        "stop_atr_median": round(median(in_atr), 2) if in_atr else None,
        "atr_buckets": {k: _bucket(v) for k, v in atr_buckets.items()},
        "spread_mult_median": round(median(spread_mult), 1) if spread_mult else None,
        "spread_mult_rows": len(spread_mult),
    }

def fill_quality(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Did the fill land where the engine thought it did?

    Both engines take a market order but P&L is computed from `avg_entry`, so a wide
    spread at entry is a loss that appears on the first tick. When the engine also
    journals its own idea of the spread (`entry_spread_price`), the two are comparable:

      drag_prices = |avg_entry - leg1_entry|      (fill error, in price units)

    A cluster of stop-outs at a few dollars of loss is the signature of the stop being
    only a couple of spreads away, not of the market being wrong.
    """
    drag: list[float] = []
    per_file: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        ref = r.get("leg1_entry") or 0.0
        if ref <= 0.0 or r["entry"] <= 0.0:
            continue
        d = abs(r["entry"] - ref)
        if d <= 0.0:
            continue
        drag.append(d)
        per_file[r["file"]].append(d)
    stop_losers = [
        -r["pnl"]
        for r in rows
        if r["reason"] in STOP_REASONS and r["pnl"] < 0
    ]
    return {
        "rows_with_two_entries": len(drag),
        "fill_drag_median": round(median(drag), 4) if drag else None,
        "fill_drag_p90": round(sorted(drag)[min(len(drag) - 1, 9 * len(drag) // 10)], 4) if drag else None,
        "fill_drag_per_file": {
            k: {"rows": len(v), "median": round(median(v), 4)} for k, v in sorted(per_file.items())
        },
        "stop_loss_median_usd": round(median(stop_losers), 2) if stop_losers else None,
    }

def instant_stop_anatomy(rows: list[dict[str, Any]], window: float | None = None) -> dict[str, Any]:
    """Are the "stopped out in seconds" trades stopped, or filled badly?

    A stop placed at `sl_dist` can only lose `sl_dist` (R=1). When those trades lose
    2-3x the symbol's own typical stop loss, the size on them was larger - i.e. the loss
    is a position-size effect on the fastest trades, not a bad stop level. That is a
    completely different remedy (size, not stop), so the two are separated here instead
    of being lumped into one "instant stop" number.
    """
    if window is None:
        window = INSTANT_STOP_SEC
    stop_median: dict[str, float] = {}
    for sym in {r["symbol"] for r in rows}:
        losses = sorted(-r["pnl"] for r in rows if r["symbol"] == sym and r["reason"] in STOP_REASONS and r["pnl"] < 0)
        if losses:
            stop_median[sym] = median(losses)
    fast = [
        r
        for r in rows
        if r["reason"] in STOP_REASONS
        and not r.get("clock_skew")
        and 0 <= r["closed"] - r["opened"] <= window
    ]
    ratios: list[float] = []
    sizes_fast: list[float] = []
    sizes_other: list[float] = []
    for r in fast:
        med = stop_median.get(r["symbol"], 0.0)
        if med > 0 and r["pnl"] < 0:
            ratios.append(-r["pnl"] / med)
        if r.get("qty", 0.0) > 0:
            sizes_fast.append(r["qty"])
    fast_ids = {id(r) for r in fast}
    for r in rows:
        if id(r) in fast_ids or r["reason"] not in STOP_REASONS:
            continue
        if r.get("qty", 0.0) > 0:
            sizes_other.append(r["qty"])
    return {
        "fast_trades": len(fast),
        "fast_net": round(sum(r["pnl"] for r in fast), 2),
        "x_normal_stop_median": round(median(ratios), 2) if ratios else None,
        "x_normal_stop_rows": len(ratios),
        "size_fast_median": round(median(sizes_fast), 3) if sizes_fast else None,
        "size_slow_stop_median": round(median(sizes_other), 3) if sizes_other else None,
        "size_rows": len(sizes_fast) + len(sizes_other),
    }


def hard_sl_cohort(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Who owns the -$1,647 hard_sl cohort, and which single cut removes most of it?

    The stop anatomy proved the stop *level* is only a small overshoot, yet hard_sl is
    the biggest single loss line in the ledger at a 0% win rate. Two things can be true
    at once: the stop is at the right distance AND the entries that reach it are wrong.
    That makes this a question about *which* entries, so the cohort is broken down by
    engine, symbol, hour, hold time and re-entry-after-stop, and every cut is scored as
    "dollars removed minus dollars of winner killed" so a cut cannot look good by simply
    deleting volume.
    """
    stop = [r for r in rows if r["reason"] in STOP_REASONS and not r.get("clock_skew")]
    total_net = sum(r["pnl"] for r in rows)
    stop_net = sum(r["pnl"] for r in stop)
    winners = sum(r["pnl"] for r in rows if r["pnl"] > 0)
    if not stop:
        return {"trades": 0}

    def deciles(key, label):
        buckets = _group(stop, key)
        out = []
        for name, rs in buckets.items():
            out.append(
                {
                    label: name,
                    "trades": len(rs),
                    "net": round(sum(r["pnl"] for r in rs), 2),
                    "share_of_stop_loss": round(100.0 * sum(r["pnl"] for r in rs) / stop_net, 1)
                    if stop_net
                    else 0.0,
                }
            )
        return sorted(out, key=lambda d: d["net"])

    # Hold time: a stop after 2 minutes and a stop after 6 hours are different failures.
    def hold_bucket(r) -> str:
        m = (r["closed"] - r["opened"]) / 60.0
        if m <= INSTANT_STOP_SEC / 60.0:
            return f"<= {INSTANT_STOP_SEC / 60.0:.0f} min (instant)"
        if m <= 15:
            return "3-15 min"
        if m <= 60:
            return "15-60 min"
        if m <= 240:
            return "1-4 h"
        return "> 4 h"

    # Did an earlier stop on the same symbol fire shortly before this entry?
    prior: dict[str, list[float]] = defaultdict(list)
    chain: list[str] = []
    for r in sorted(rows, key=lambda x: x["opened"]):
        if r["reason"] in STOP_REASONS and not r.get("clock_skew"):
            prior[r["symbol"]].append(r["closed"])
        recent = [c for c in prior[r["symbol"]] if 0 <= r["opened"] - c <= 300.0]
        if r["reason"] in STOP_REASONS and recent:
            chain.append("stop")
        elif r["reason"] in STOP_REASONS:
            chain.append("first")
    chain_counts = Counter(chain)

    # One-symbol-at-a-time "what if we just did not trade it" scored honestly.
    cut_rows = []
    for sym in sorted({r["symbol"] for r in rows}):
        hurt = [r for r in stop if r["symbol"] == sym]
        help_ = [r for r in rows if r["symbol"] == sym and r["pnl"] > 0]
        cut_rows.append(
            {
                "symbol": sym,
                "stop_trades": len(hurt),
                "stop_net": round(sum(r["pnl"] for r in hurt), 2),
                "winner_given_up": round(sum(r["pnl"] for r in help_), 2),
                "net_gain_if_dropped": round(-sum(r["pnl"] for r in hurt) - sum(r["pnl"] for r in help_), 2),
            }
        )
    cut_rows.sort(key=lambda d: -d["net_gain_if_dropped"])

    # Same honest scoring for the engine axis: stop concentration in one engine is the
    # strongest signal in this block, so it must be costed, not just counted.
    eng_rows = []
    for eng in sorted({r["engine"] for r in rows}):
        hurt = [r for r in stop if r["engine"] == eng]
        help_ = [r for r in rows if r["engine"] == eng and r["pnl"] > 0]
        if not hurt:
            continue
        eng_rows.append(
            {
                "engine": eng,
                "stop_trades": len(hurt),
                "stop_net": round(sum(r["pnl"] for r in hurt), 2),
                "winner_given_up": round(sum(r["pnl"] for r in help_), 2),
                "net_gain_if_dropped": round(-sum(r["pnl"] for r in hurt) - sum(r["pnl"] for r in help_), 2),
                "share_of_stop_loss": round(100.0 * sum(r["pnl"] for r in hurt) / stop_net, 1) if stop_net else 0.0,
            }
        )
    eng_rows.sort(key=lambda d: -d["net_gain_if_dropped"])

    return {
        "trades": len(stop),
        "net": round(stop_net, 2),
        "share_of_total_net": round(100.0 * stop_net / total_net, 1) if total_net else None,
        "wr": round(100.0 * len([r for r in stop if r["pnl"] > 0]) / len(stop), 1),
        "by_engine": deciles(lambda r: r["engine"], "engine"),
        "by_symbol": deciles(lambda r: r["symbol"], "symbol"),
        "by_hour": deciles(lambda r: f"{datetime.fromtimestamp(r['closed'], tz=timezone.utc).hour:02d}", "hour"),
        "by_hold": deciles(hold_bucket, "hold"),
        "chain": dict(chain_counts),
        "cut_symbols": cut_rows,
        "cut_engines": eng_rows,
        "winners_total": round(winners, 2),
    }

def print_hard_sl(hs: dict[str, Any]) -> None:
    if not hs.get("trades"):
        return
    print()
    print("=" * 120)
    print("HARD_SL COHORT  |  the stop is at the right distance -- so which entries reach it?")
    print("=" * 120)
    print(f"  {hs['trades']} stop trades   ${hs['net']:+.2f}   WR {hs['wr']:.1f}%"
          f"   ({hs['share_of_total_net']}% of the whole ledger's net)")
    for title, key in (("by engine", "by_engine"), ("by symbol", "by_symbol"),
                       ("by close hour (UTC)", "by_hour"), ("by hold time", "by_hold")):
        print(f"  -- {title}")
        for d in hs[key][:8]:
            name = d.get("engine") or d.get("symbol") or d.get("hour") or d.get("hold")
            print(f"     {str(name):24s} {d['trades']:>4d} trades  ${d['net']:>+9.2f}"
                  f"   {d['share_of_stop_loss']:>5.1f}% of stop loss")
    ch = hs["chain"]
    first, again = ch.get("first", 0), ch.get("stop", 0)
    if first + again:
        print(f"  -- first stop vs re-entry after a stop: first {first}   after a stop {again}"
              f"  ({100.0 * again / (first + again):.0f}% are repeats)")
    print("  -- drop-one-engine, scored honestly (winner given up is subtracted):")
    for d in hs.get("cut_engines", [])[:6]:
        print(f"     {d['engine']:24s} stops {d['stop_trades']:>3d} ${d['stop_net']:>+9.2f}"
              f"  ({d['share_of_stop_loss']:>4.1f}% of stop loss)  winners forgone ${d['winner_given_up']:>+8.2f}"
              f"  net gain if dropped ${d['net_gain_if_dropped']:>+9.2f}")
    print("  -- drop-one-symbol, scored honestly (winner given up is subtracted):")
    for d in hs["cut_symbols"][:6]:
        print(f"     {d['symbol']:18s} stops {d['stop_trades']:>3d} ${d['stop_net']:>+9.2f}"
              f"   winners forgone ${d['winner_given_up']:>+8.2f}   net gain if dropped ${d['net_gain_if_dropped']:>+9.2f}")

def worst_trades(rows: list[dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
    """The individual trades that cost the most, with enough context to explain them.

    An average loss far above the symbol's median stop cannot be a stop: the stop was
    placed there and honoured (R~1). It is either a gap through the stop or a position
    whose size is out of line, and both look identical in an aggregate table.
    """
    stop_median_by_symbol: dict[str, float] = {}
    for sym in {r["symbol"] for r in rows}:
        losses = sorted(-r["pnl"] for r in rows if r["symbol"] == sym and r["reason"] in STOP_REASONS and r["pnl"] < 0)
        if losses:
            stop_median_by_symbol[sym] = median(losses)
    out: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda r: r["pnl"])[:limit]:
        med = stop_median_by_symbol.get(r["symbol"], 0.0)
        mult = round(-r["pnl"] / med, 2) if med > 0 and r["pnl"] < 0 else None
        hold_min = (r["closed"] - r["opened"]) / 60.0
        if r.get("clock_skew"):
            verdict = "clock skew"
        elif hold_min >= 60.0:
            verdict = "held too long"
        elif mult is not None and mult >= 1.8:
            verdict = "gap / oversize"
        else:
            verdict = "normal stop"
        out.append(
            {
                "verdict": verdict,
                "symbol": r["symbol"],
                "utc": datetime.fromtimestamp(r["closed"], tz=timezone.utc).strftime("%m-%d %H:%M"),
                "hold_min": round((r["closed"] - r["opened"]) / 60.0, 1),
                "net": round(r["pnl"], 2),
                "reason": r["reason"],
                "stop_median_for_symbol": round(med, 2) if med else None,
                "x_normal_stop": mult,
                "gap_or_size_suspect": verdict == "gap / oversize",
            }
        )
    return out

def key_census(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Which journal keys actually exist, so nothing is guessed by name again."""
    per_file: dict[str, Counter] = {}
    for r in rows:
        per_file.setdefault(r["file"], Counter()).update(r.get("keys") or [])
    return {f: dict(c.most_common()) for f, c in per_file.items()}

def _group(rows: list[dict[str, Any]], key) -> dict[Any, list[dict[str, Any]]]:
    out: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        out[key(r)].append(r)
    return out

def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

def _bucket(rows: list[dict[str, Any]], *, with_engine: bool = False) -> dict[str, Any]:
    nets = [r["pnl"] for r in rows]
    wins = [n for n in nets if n > 0]
    gl = -sum(n for n in nets if n < 0)
    out: dict[str, Any] = {
        "trades": len(rows),
        "net": round(sum(nets), 2),
        "wr": round(100.0 * len(wins) / len(rows), 1) if rows else 0.0,
        "pf": round(sum(wins) / gl, 2) if gl > 0 else None,
    }
    if with_engine:
        # A symbol filter is only actionable if the damage is concentrated in one engine.
        # If -$300 of -$480 sits in CALM_M1_PRO_SESS, the engine is the fix, not the symbol.
        out["engines"] = Counter(r.get("engine") or "-" for r in rows).most_common(6)
    return out

def _after_stop_reentry(rows: list[dict[str, Any]], window: float = 300.0) -> dict[str, Any]:
    """Did the trade open right after a stop on the SAME symbol lose again?

    This is the "cooldown" question answered from the record instead of the config:
    a 180s cooldown that the engine resets on the next bar is not a cooldown at all.
    """
    last: dict[str, dict[str, Any]] = {}
    tagged: list[dict[str, Any]] = []
    clean: list[dict[str, Any]] = []
    for r in sorted(rows, key=lambda r: r["opened"]):
        prev = last.get(r["symbol"])
        if (
            prev is not None
            and prev["reason"] in STOP_REASONS
            and 0.0 <= r["opened"] - prev["closed"] <= window
        ):
            tagged.append(r)
        else:
            clean.append(r)
        last[r["symbol"]] = r
    return {
        "window_sec": window,
        "after_stop": _bucket(tagged),
        "other": _bucket(clean),
    }

def feed_coverage(logs: Path, symbols: set[str], *, bucket_sec: float = 60.0) -> dict[str, Any]:
    """For each symbol, which minutes of the day does the tick tape even exist?

    This is the control group for `silence_after_close`. If the ticks are missing for
    40 minutes, the engine had nothing to trade and "dead time" is not an engine bug.
    Only `s1_ticks_<sym>_*.jsonl` files are read, and only their timestamps.
    """
    buckets: dict[str, set[int]] = defaultdict(set)
    for path in logs.glob("s1_ticks_*.jsonl"):
        parts = path.stem.split("_")
        sym = "_".join(parts[2:-1]) if len(parts) > 3 else ""
        if sym not in symbols:
            continue
        try:
            with path.open("rb") as fh:
                for line in fh:
                    if not line.endswith(b"\n"):
                        break
                    try:
                        ts = float(json.loads(line).get("ts") or 0.0)
                    except (ValueError, AttributeError):
                        continue
                    if ts > 0.0:
                        buckets[sym].add(int(ts // bucket_sec))
        except OSError:
            continue
    out: dict[str, Any] = {}
    for sym, secs in buckets.items():
        ordered = sorted(secs)
        gaps: list[float] = []
        for a, b in zip(ordered, ordered[1:], strict=False):
            if 1 < (b - a) <= 7200:  # ignore the overnight/weekend join
                gaps.append((b - a) * bucket_sec)
        gaps.sort()
        if gaps:
            mid = len(gaps) // 2
            med = gaps[mid] if len(gaps) % 2 else 0.5 * (gaps[mid - 1] + gaps[mid])
            out[sym] = {
                "median_min": round(med / 60.0, 1),
                "p90_min": round(gaps[int(0.9 * (len(gaps) - 1))] / 60.0, 1),
                "holes_over_10min": sum(1 for g in gaps if g > 600.0),
            }
    return out


def silence_after_close(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """How long each symbol actually goes without a trade after a close.

    This is the third complaint -- "after it closes, it stops trading that symbol for a
    long time" -- measured instead of argued. The engine cooldowns are 15-240s; if the
    real gaps are an hour, the cooldown is not the cause and widening it would not help.
    A gap that contains no ticks at all is a feed/session hole, not the engine, so those
    are reported separately instead of being averaged in.
    """
    by_sym: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if not r.get("clock_skew"):
            by_sym[r["symbol"]].append(r)
    gaps: list[float] = []
    per_symbol: dict[str, dict[str, Any]] = {}
    for sym, rs in by_sym.items():
        rs.sort(key=lambda r: r["opened"])
        local: list[float] = []
        for prev, nxt in zip(rs, rs[1:], strict=False):
            gap = nxt["opened"] - prev["closed"]
            if gap >= 0.0:
                local.append(gap)
        gaps.extend(local)
        if local:
            local.sort()
            per_symbol[sym] = {
                "n": len(local),
                "median_min": round(local[len(local) // 2] / 60.0, 1),
                "p90_min": round(local[int(0.9 * (len(local) - 1))] / 60.0, 1),
                "max_min": round(local[-1] / 60.0, 1),
            }
    gaps.sort()

    def q(frac: float) -> float:
        return round(gaps[int(frac * (len(gaps) - 1))] / 60.0, 1) if gaps else 0.0

    return {
        "pairs": len(gaps),
        "median_min": q(0.5),
        "p75_min": q(0.75),
        "p90_min": q(0.9),
        "max_min": q(1.0),
        "over_10min": sum(1 for g in gaps if g > 600.0),
        "over_60min": sum(1 for g in gaps if g > 3600.0),
        "worst_symbols": sorted(per_symbol.items(), key=lambda kv: -kv[1]["median_min"])[:8],
    }


def _worst_cells(rows: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    cells: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if r["symbol"] == UNKNOWN_SYMBOL:
            continue
        cells[(r["symbol"], datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour)].append(r)
    out = [
        {"symbol": sym, "hour_utc": hr, **_bucket(rs)}
        for (sym, hr), rs in cells.items()
        if len(rs) >= 3
    ]
    return sorted(out, key=lambda c: c["net"])[:limit]

def hypothesis_tests(
    rows: list[dict[str, Any]],
    *,
    bad_symbols: tuple[str, ...] = (),
    drop_hours_utc: tuple[int, ...] = (),
    min_trades: int = 8,
    feed: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Every cheap, structurally-justified variant measured on the SAME real trades.

    A filter here is not a strategy change: it answers only "what would these extra
    trades have added?" so the owner can decide with their own record.
    """
    if not rows:
        return {"base": {"trades": 0}}
    base = _bucket(rows)

    def keep(pred) -> dict[str, Any]:
        return _bucket([r for r in rows if pred(r)])

    hour = {r["reason"]: r for r in ()}  # placeholder, keeps the linter honest
    del hour
    hours = tuple(sorted({datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour for r in rows}))
    by_hour = {h: keep(lambda r, h=h: datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour == h) for h in hours}
    by_symbol = {
        sym: keep(lambda r, sym=sym: r["symbol"] == sym)
        for sym in {r["symbol"] for r in rows}
        if sym != UNKNOWN_SYMBOL
    }
    unknown = [r for r in rows if r["symbol"] == UNKNOWN_SYMBOL]
    unknown_bucket = _bucket(unknown)
    by_reason = {rs: keep(lambda r, rs=rs: r["reason"] == rs) for rs in {r["reason"] for r in rows}}

    # 1) drop the named losing symbols
    sym_drop = (
        _bucket([r for r in rows if r["symbol"] not in set(bad_symbols)], with_engine=True)
        if bad_symbols
        else dict(base, dropped=0, engines=[])
    )
    sym_drop["dropped"] = base["trades"] - sym_drop["trades"]

    # 2) drop thin-hours windows
    hour_drop = (
        keep(lambda r: datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in set(drop_hours_utc))
        if drop_hours_utc
        else dict(base, dropped=0)
    )
    hour_drop["dropped"] = base["trades"] - hour_drop["trades"]

    # 3) both
    both = keep(
        lambda r: r["symbol"] not in set(bad_symbols)
        and datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in set(drop_hours_utc)
    )
    both["dropped"] = base["trades"] - both["trades"]

    # 4) counterfactual: every stop hit is cut at 1/3 of its loss
    stops = {"hard_sl", "hard_stop_loss", "stop_loss", "broker_sl_hit"}
    stop_rows = [r for r in rows if r["reason"] in stops]
    cut = dict(base)
    cut["net"] = round(base["net"] - (2.0 / 3.0) * sum(r["pnl"] for r in stop_rows), 2)
    cut["assumption"] = "every stop loss is 1/3 of its recorded size (give-back exit armed earlier)"
    cut["stop_trades"] = len(stop_rows)
    cut["stop_net"] = round(sum(r["pnl"] for r in stop_rows), 2)

    # 5) what the winners are worth per exit rule: keep only the profitable rules
    winners = {k: v for k, v in by_reason.items() if v["net"] > 0}
    keep_winners = _bucket([r for r in rows if r["reason"] in winners])

    # 7) the instant-stop cohort: entered and stopped out almost immediately
    instant = [
        r
        for r in rows
        if r["reason"] in STOP_REASONS
        and not r.get("clock_skew")
        and r["closed"] - r["opened"] <= INSTANT_STOP_SEC
    ]
    instant_ids = {id(r) for r in instant}
    instant_engines = Counter(r.get("engine") or "-" for r in instant).most_common(8)
    no_instant = _bucket([r for r in rows if id(r) not in instant_ids])
    no_instant["dropped"] = base["trades"] - no_instant["trades"]
    instant_symbols = Counter(r["symbol"] for r in instant).most_common(6)

    # 7b) stops that exited BEFORE the recorded stop price: pure fill/spread cost
    short_exit = [
        r
        for r in rows
        if r["reason"] in STOP_REASONS and r["entry"] > 0 and r.get("stop", 0.0) > 0
        and (1.0 if r["side"] == "buy" else -1.0) * (r["exit"] - r["entry"])
        > -(abs(r["entry"] - r["stop"]))
    ]

    # 8) all stops at breakeven: an arithmetic ceiling, not a forecast
    stops_all = [r for r in rows if r["reason"] in STOP_REASONS]
    breakeven = dict(base)
    breakeven["net"] = round(base["net"] - sum(r["pnl"] for r in stops_all), 2)

    # 9) concentration by day: one bad day or every day?
    by_day = {d: _bucket(rs) for d, rs in _group(rows, lambda r: _day(r["closed"])).items()}
    days_sorted = sorted(by_day.items(), key=lambda kv: kv[1]["net"])

    worst_symbols = sorted(by_symbol.items(), key=lambda kv: kv[1]["net"])[:6]
    return {
        "base": base,
        "drop_bad_symbols": sym_drop,
        "drop_thin_hours": hour_drop,
        "drop_both": both,
        "stops_cut_to_one_third": cut,
        "keep_only_profitable_exit_rules": keep_winners,
        "worst_symbols": [{"symbol": k, **v} for k, v in worst_symbols],
        "unknown_symbol_rows": unknown_bucket,
        "unknown_symbol_engines": Counter(r["engine"] for r in unknown).most_common(8),
        "worst_hours": sorted(by_hour.items(), key=lambda kv: kv[1]["net"])[:6],
        "by_hour": by_hour,
        "instant_stop_cohort": {
            **_bucket(instant),
            "symbols": instant_symbols,
            "by_engine": instant_engines,
        },
        "drop_instant_stops": dict(no_instant, note="market orders filled at the far side of the spread"),
        "after_stop_reentry": _after_stop_reentry(rows),
        "silence_after_close": {**silence_after_close(rows), "feed": feed or {}},
        "stops_at_breakeven": breakeven,
        "worst_cells": _worst_cells(rows),
        "short_stops": {**_bucket(short_exit), "count": len(short_exit)},
        "worst_days": [{"day": d, **v} for d, v in days_sorted[:5]],
        "day_count": len(by_day),
    }


def walk_forward_filter(rows: list[dict[str, Any]], *, min_trades: int = 3,
                        k_values: tuple[int, ...] = (1, 2, 3)) -> dict[str, Any]:
    """The honest version of "drop the losing symbols/hours", for several filter widths.

    B/C/D pick the bad symbols by looking at ALL the days, then report what those same
    days would have made without them. That is circular: the answer is inside the choice.
    Here the filter may only use days BEFORE the one it is applied to -- pick, then test,
    then move on.

    The filter blocks the worst K symbols and worst K hours of the past, not "everything
    that lost": with a strategy that loses in most cells, "everything that lost" blocks
    the whole day and the result is zero trades, which is a shutdown, not a filter. K is
    swept so the cost of each width stays visible.
    """
    days = sorted({_day(r["closed"]) for r in rows})
    if len(days) < 3:
        return {"days": len(days), "skipped": "need at least 3 distinct days"}
    arms: dict[int, dict[str, Any]] = {}
    for k in k_values:
        per_day: dict[str, dict[str, Any]] = {}
        total_base = total_kept = 0.0
        kept_total = total_total = 0
        for day in days[1:]:
            past = [r for r in rows if _day(r["closed"]) < day]
            today = [r for r in rows if _day(r["closed"]) == day]
            if not past or not today:
                continue
            sym_net: dict[str, list[float]] = defaultdict(list)
            for r in past:
                sym_net[r["symbol"]].append(r["pnl"])
            ranked = sorted(
                ((name, sum(v)) for name, v in sym_net.items()
                 if name != UNKNOWN_SYMBOL and len(v) >= min_trades),
                key=lambda kv: kv[1],
            )
            bad_syms = {name for name, net in ranked[:k] if net < 0}
            eng_net: dict[str, list[float]] = defaultdict(list)
            for r in past:
                eng_net[r["engine"]].append(r["pnl"])
            ranked_e = sorted(
                ((name, sum(v)) for name, v in eng_net.items() if len(v) >= min_trades),
                key=lambda kv: kv[1],
            )
            bad_eng = {name for name, net in ranked_e[:k] if net < 0}
            hour_net: dict[int, list[float]] = defaultdict(list)
            for r in past:
                hour_net[datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour].append(r["pnl"])
            ranked_h = sorted(
                ((h, sum(v)) for h, v in hour_net.items() if len(v) >= min_trades), key=lambda kv: kv[1]
            )
            bad_hours = {h for h, net in ranked_h[:k] if net < 0}
            kept = [
                r for r in today
                if r["symbol"] not in bad_syms
                and r["engine"] not in bad_eng
                and datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in bad_hours
            ]
            base = sum(r["pnl"] for r in today)
            keep = sum(r["pnl"] for r in kept)
            per_day[day] = {
                "base": round(base, 2), "kept": round(keep, 2), "delta": round(keep - base, 2),
                "trades": len(today), "kept_trades": len(kept),
                "blocked_symbols": len(bad_syms), "blocked_hours": len(bad_hours),
                "blocked_engines": len(bad_eng),
            }
            total_base += base
            total_kept += keep
            total_total += len(today)
            kept_total += len(kept)
        if not per_day:
            continue
        deltas = [v["delta"] for v in per_day.values()]
        arms[k] = {
            "k": k,
            "net_base": round(total_base, 2),
            "net_kept": round(total_kept, 2),
            "delta": round(total_kept - total_base, 2),
            "kept_share": round((kept_total / total_total) if total_total else 0.0, 3),
            "days_better": sum(1 for d in deltas if d > 0.01),
            "days_worse": sum(1 for d in deltas if d < -0.01),
            "days_inert": sum(1 for d in deltas if abs(d) <= 0.01),
            "worst_day_delta": round(min(deltas), 2),
            "best_day_delta": round(max(deltas), 2),
            "per_day": per_day,
        }
    if not arms:
        return {"days": len(days), "skipped": "no day had enough history"}
    best_k = max(arms, key=lambda k: arms[k]["delta"])
    return {
        "days": len(days),
        "applied_days": len(arms[best_k]["per_day"]),
        "arms": {str(k): v for k, v in arms.items()},
        "best_k": best_k,
        **{key: arms[best_k][key] for key in
           ("net_base", "net_kept", "delta", "kept_share", "days_better", "days_worse",
            "days_inert", "worst_day_delta", "per_day")},
        "note": "filter chosen only from earlier days; this is the out-of-sample number",
    }

def variant_by_day(rows: list[dict[str, Any]], *, bad_symbols: tuple[str, ...],
                   drop_hours: tuple[int, ...]) -> dict[str, Any]:
    """Every hypothesis test, split by day: how many days it helps and how many it hurts.

    A +$697 variant that helps on 2 days and hurts on 6 is not a fix, it is one lucky
    day. This makes that visible instead of hiding it inside one total.
    """
    days = sorted({_day(r["closed"]) for r in rows})
    base_by_day = {d: sum(r["pnl"] for r in rows if _day(r["closed"]) == d) for d in days}
    profitable_rules = {r["reason"] for r in rows if sum(x["pnl"] for x in rows if x["reason"] == r["reason"]) > 0}
    bs, dh = set(bad_symbols), set(drop_hours)
    preds = {
        "drop named symbols": lambda r: r["symbol"] not in bs,
        "drop named hours": lambda r: datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in dh,
        "drop both": lambda r: r["symbol"] not in bs
        and datetime.fromtimestamp(r["closed"], tz=timezone.utc).hour not in dh,
        "keep profitable exit rules (look-ahead)": lambda r: r["reason"] in profitable_rules,
        "drop the stop trades entirely": lambda r: r["reason"] not in STOP_REASONS,
        "drop instant stops": lambda r: not (
            r["reason"] in STOP_REASONS and not r.get("clock_skew")
            and 0 <= r["closed"] - r["opened"] <= INSTANT_STOP_SEC
        ),
        "drop trades opened within 300s of a stop": lambda r: True,
    }
    out: dict[str, Any] = {}
    for name, pred in preds.items():
        if name.startswith("drop trades opened"):
            continue
        kept = [r for r in rows if pred(r)]
        by_day = {d: sum(r["pnl"] for r in kept if _day(r["closed"]) == d) for d in days}
        deltas = [by_day[d] - base_by_day[d] for d in days]
        out[name] = {
            "trades": len(kept),
            "net": round(sum(by_day.values()), 2),
            "delta": round(sum(deltas), 2),
            "days_better": sum(1 for x in deltas if x > 0.01),
            "days_worse": sum(1 for x in deltas if x < -0.01),
            "worst_day_delta": round(min(deltas), 2) if deltas else 0.0,
        }
    return {"days": len(days), "base_net": round(sum(base_by_day.values()), 2), "variants": out}

def print_walk_forward(wf: dict[str, Any], by_day: dict[str, Any]) -> None:
    if not wf or wf.get("skipped"):
        return
    print()
    print("=" * 120)
    print("IS IT A FIX OR A WISH?  |  same filters, chosen only from the past, tested on the next day")
    print("=" * 120)
    print(f"  B/C/D above are in-sample: the filter was picked by looking at all {wf['days']} days,")
    print("  then scored on those same days. The answer is inside the choice.")
    print("  Here the filter is rebuilt each morning from EARLIER days only, then tested on the day.")
    print("  the width blocks the worst K of each of: symbol, engine, hour")
    print(f"  {'width':>10s} {'trades kept':>12s} {'net$':>11s} {'delta$':>10s}"
          f" {'better':>7s} {'worse':>6s} {'worst day':>10s}")
    for key, arm in wf["arms"].items():
        print(f"  worst {key:>2s} sym/h  {100 * arm['kept_share']:>10.0f}% {arm['net_kept']:>+11.2f}"
              f" {arm['delta']:>+10.2f} {arm['days_better']:>7d} {arm['days_worse']:>6d}"
              f" {arm['worst_day_delta']:>+10.2f}")
    print(f"  baseline on the same days: ${wf['net_base']:+.2f}")
    for day, d in wf["per_day"].items():
        print(f"     {day}  base ${d['base']:>+8.2f}  kept ${d['kept']:>+8.2f}  delta ${d['delta']:>+8.2f}"
              f"   blocked {d['blocked_symbols']} sym / {d['blocked_engines']} eng"
              f" / {d['blocked_hours']} h")
    v = by_day.get("variants") or {}
    if v:
        print(f"  -- day-by-day consistency of every in-sample variant (baseline ${by_day['base_net']:+.2f})")
        print(f"     {'variant':42s} {'delta$':>9s} {'better':>7s} {'worse':>6s} {'worst day':>10s}")
        for name, d in v.items():
            print(f"     {name:42s} {d['delta']:>+9.2f} {d['days_better']:>7d} {d['days_worse']:>6d}"
                  f" {d['worst_day_delta']:>+10.2f}")
    if wf.get("kept_share", 1.0) < 0.5:
        print(f"  !! the honest filter kept only {100 * wf['kept_share']:.0f}% of the trades: that is")
        print("     mostly refusing to trade, not a filter that saved the account.")
    print("  READ: a variant that is better on a few days and worse on most is noise, even when")
    print("        its total is positive. The out-of-sample delta is the one to trust.")


def verdict(tests: dict[str, Any], wf: dict[str, Any] | None) -> dict[str, Any]:
    """Label every dollar figure in this report by what actually produced it.

    The run prints a dozen numbers that come from four different kinds of arithmetic, and
    reading them as one prediction is the easiest mistake to make. Each is tagged:
      measurement - a replay/filter that could have been run live
      in-sample   - filter chosen by looking at the same days it is scored on
      look-ahead  - impossible live, the winners are only known afterwards
      ceiling     - arithmetic bound, assumes the change does not alter which trades happen
    """
    base = (tests or {}).get("base") or {}
    items: list[dict[str, Any]] = []

    def add(name: str, net: Any, kind: str, question: str) -> None:
        if isinstance(net, (int, float)):
            items.append({"change": name, "paper_net": net, "kind": kind, "answers": question})

    add("do nothing (the paper account as it stands)", base.get("net"), "recorded",
        "the number the Studio paper account reads today")
    add("stop trading the named symbols", ((tests or {}).get("drop_bad_symbols") or {}).get("net"),
        "in-sample", "those SAME days without them")
    add("stop trading the named hours", ((tests or {}).get("drop_thin_hours") or {}).get("net"),
        "in-sample", "those SAME days without them")
    add("do both", ((tests or {}).get("drop_both") or {}).get("net"),
        "in-sample", "those SAME days without them")
    add("every stop losing a third", ((tests or {}).get("stops_cut_to_one_third") or {}).get("net"),
        "ceiling", "if stops were 1/3 the size and nothing else changed")
    add("no stop ever loses", ((tests or {}).get("stops_at_breakeven") or {}).get("net"),
        "ceiling", "arithmetic maximum with the same trades")
    add("only the exit rules that ended green",
        ((tests or {}).get("keep_only_profitable_exit_rules") or {}).get("net"),
        "look-ahead", "impossible live: the winners are known only afterwards")
    add("no instant stops", ((tests or {}).get("drop_instant_stops") or {}).get("net"),
        "look-ahead", "deletes trades after seeing they lost")
    if wf and not wf.get("skipped"):
        add(f"same filter, chosen from earlier days (worst {wf['best_k']} sym/h)",
            wf.get("net_kept"), "out-of-sample", "filter built from past days, scored on the next")
    return {"baseline": base.get("net"), "items": items}

def print_verdict(v: dict[str, Any], wf: dict[str, Any] | None) -> None:
    if not v or not v.get("items"):
        return
    print()
    print("=" * 120)
    print("HOW TO READ THESE NUMBERS  |  every dollar figure above, labelled by what produced it")
    print("=" * 120)
    print(f"  {'change':54s} {'paper net':>11s}  {'how computed':14s} what it answers")
    print("  " + "-" * 116)
    for it in v["items"]:
        net = it["paper_net"]
        shown = f"${net:+.2f}" if isinstance(net, (int, float)) else str(net)
        print(f"  {it['change']:54s} {shown:>11s}  {it['kind']:14s} {it['answers']}")
    print()
    print("  recorded     = the paper account's own number, nothing recalculated.")
    print("  out-of-sample = the filter used only earlier days; the closest thing to a forecast here.")
    print("  in-sample    = the filter was chosen by looking at the very days it is scored on.")
    print("  look-ahead   = impossible in live trading. ceiling = a bound, not an outcome.")
    print("  Only 'recorded' and 'out-of-sample' rows may be called results.")
    if wf and wf.get("kept_share", 1.0) < 0.5:
        print(f"  !! walk-forward kept only {100 * wf['kept_share']:.0f}% of the trades -> the filter")
        print("     is not a fix, it is mostly refusing to trade.")

def print_hypotheses(tests: dict[str, Any]) -> None:
    if not tests.get("base", {}).get("trades"):
        return
    base = tests["base"]
    print()
    print("=" * 120)
    print("HYPOTHESIS TESTS on the SAME real trades  |  filters + a counterfactual, no replay")
    print("=" * 120)
    print(f"  {'variant':42s} {'trades':>6s} {'net$':>10s} {'delta$':>10s} {'WR':>6s} {'PF':>6s}")
    print("  " + "-" * 88)
    name = {
        "base": "A) as deployed (baseline)",
        "drop_bad_symbols": "B) drop the named losing symbols",
        "drop_thin_hours": "C) drop the named UTC hours",
        "drop_both": "D) drop both (B+C)",
    }
    for key in ("base", "drop_bad_symbols", "drop_thin_hours", "drop_both"):
        v = tests.get(key) or {}
        if not v.get("trades") and key != "base":
            continue
        pf = "-" if v.get("pf") is None else f"{v['pf']:.2f}"
        print(
            f"  {name[key]:42s} {v['trades']:>6d} {v['net']:>+10.2f} {v['net'] - base['net']:>+10.2f} "
            f"{v['wr']:>5.1f}% {pf:>6s}"
        )
    cut = tests.get("stops_cut_to_one_third") or {}
    if cut:
        print()
        print(
            f"  E) counterfactual, every stop cut to 1/3 of its loss ({cut['stop_trades']} stop trades, "
            f"${cut['stop_net']:+.2f} today):  net ${cut['net']:+.2f} "
            f"({cut['net'] - base['net']:+.2f})"
        )
        print("     " + cut["assumption"])
    inst = tests.get("instant_stop_cohort") or {}
    if inst.get("trades"):
        print()
        print(
            f"  G) instant stops (stopped out within {INSTANT_STOP_SEC / 60:.0f} min of entry): "
            f"{inst['trades']} trades, ${inst['net']:+.2f}, WR {inst['wr']:.1f}%"
        )
        print(f"     worst symbols: {', '.join(f'{k}({v})' for k, v in inst['symbols'])}")
        if inst.get("by_engine"):
            print(f"     by engine: {', '.join(f'{k}({v})' for k, v in inst['by_engine'])}")
        print("     " + str((tests.get("drop_instant_stops") or {}).get("note", "")))
        drop = tests.get("drop_instant_stops") or {}
        if drop:
            print(
                f"     without them: {drop['trades']} trades, ${drop['net']:+.2f} "
                f"({drop['net'] - base['net']:+.2f}), WR {drop['wr']:.1f}%"
            )
    be = tests.get("stops_at_breakeven") or {}
    if be:
        print(
            f"  H) every stop exits at 0 instead of its loss: net ${be['net']:+.2f} "
            "(ARITHMETIC CEILING, not a forecast: a different stop changes which trades win)"
        )
    eng_b = (tests.get("drop_bad_symbols") or {}).get("engines") or []
    if eng_b:
        print(
            "     what is left after dropping those symbols, by engine: "
            + ", ".join(f"{k}({v})" for k, v in eng_b)
        )
    rr = (tests.get("after_stop_reentry") or {}).get("after_stop")
    oo = (tests.get("after_stop_reentry") or {}).get("other")
    if rr and oo:
        print(
            f"  I) re-entered within 300s of a stop on the same symbol: {rr['trades']} trades, "
            f"${rr['net']:+.2f}, WR {rr['wr']:.1f}%  |  all other trades: ${oo['net']:+.2f}, WR {oo['wr']:.1f}%"
        )
    sil = tests.get("silence_after_close") or {}
    if sil.get("pairs"):
        print(
            f"  J) dead time between one close and the next entry on the same symbol: "
            f"median {sil['median_min']} min, p75 {sil['p75_min']} min, p90 {sil['p90_min']} min, "
            f"max {sil['max_min']} min"
        )
        print(
            f"     {sil['over_10min']} of {sil['pairs']} gaps are over 10 min and "
            f"{sil['over_60min']} over 60 min. Engine cooldowns are 15-240s, so a long gap here "
            "is the feed or the entry gate, not the cooldown."
        )
        feed = sil.get("feed") or {}
        if feed:
            print("     CONTROL GROUP, same symbols measured on the raw tick tape:")
            for sym, f in list(feed.items())[:6]:
                print(
                    f"       {sym:<24s} tick gaps: median {f['median_min']:>5.1f} min, "
                    f"p90 {f['p90_min']:>6.1f} min, {f['holes_over_10min']} holes over 10 min"
                )
            print(
                "     If the tape's own gaps look like the trade gaps, the engine was not idle -- "
                "the feed was. Only the difference between the two lines is the engine's doing."
            )
    unk = tests.get("unknown_symbol_rows") or {}
    if unk.get("trades"):
        print()
        print(
            f"  RISK) {unk['trades']} rows have no symbol in the journal: ${unk['net']:+.2f}, WR {unk['wr']:.1f}%"
        )
        eng = tests.get("unknown_symbol_engines") or []
        if eng:
            print(f"        engines: {', '.join(f'{k}({v})' for k, v in eng)}")
        print("        they are EXCLUDED from the per-symbol ranking and from worst cells;")
        print("        the all-weather journals must start writing `symbol` on the close record.")
    cells = tests.get("worst_cells") or []
    if cells:
        print()
        print(f"  WORST SYMBOL x HOUR CELLS (>=3 trades)  |  {tests.get('day_count')} trading days in the record")
        for c in cells[:8]:
            print(
                f"    {c['symbol']:>14s} h{c['hour_utc']:02d}  {c['trades']:>3d} trades  "
                f"${c['net']:>+9.2f}  WR {c['wr']:>5.1f}%"
            )
    days = tests.get("worst_days") or []
    if days:
        print("  WORST DAYS (UTC close date)")
        for d in days[:5]:
            print(f"    {d['day']}  {d['trades']:>3d} trades  ${d['net']:>+9.2f}  WR {d['wr']:>5.1f}%")
    win = tests.get("keep_only_profitable_exit_rules") or {}
    if win:
        print(
            f"  F) keep only the profitable exit rules: net ${win['net']:+.2f} "
            f"on {win['trades']} trades (the losing rules are what to fix, not the winning ones)"
        )

def print_fills(fq: dict[str, Any], ledger: dict[str, Any]) -> None:
    if not fq.get("rows_with_two_entries"):
        return
    print()
    print("=" * 120)
    print("FILL QUALITY  |  did the fill land where the engine thought it did?")
    print("=" * 120)
    print(
        f"  rows with both avg_entry and leg1_entry: {fq['rows_with_two_entries']}   "
        f"fill drag median={fq['fill_drag_median']} price units  p90={fq['fill_drag_p90']}"
    )
    for fname, v in fq["fill_drag_per_file"].items():
        print(f"    {fname:42s} rows={v['rows']:>4d}  median drag={v['median']}")
    if fq.get("stop_loss_median_usd") is not None:
        print(f"  median STOP loss: ${fq['stop_loss_median_usd']:.2f}")
        cooldown_trades = ledger.get("reentry_inside_cooldown")
        if cooldown_trades:
            print(f"  trades entered while still cooling down: {cooldown_trades}")

def print_instant(inst: dict[str, Any]) -> None:
    if not inst.get("fast_trades"):
        return
    print()
    print("=" * 120)
    print("INSTANT STOPS  |  a stop level problem, or a size problem on the fastest trades?")
    print("=" * 120)
    print(f"  {inst['fast_trades']} trades closed within {INSTANT_STOP_SEC / 60:.0f} min at a stop: ${inst['fast_net']:+.2f}")
    if inst.get("x_normal_stop_median") is not None:
        x = inst["x_normal_stop_median"]
        verdict = (
            "matches the stop distance -> the LEVEL is the problem (ATR floor helps)"
            if x <= 1.25
            else "far larger than the stop distance -> SIZE / slippage is the problem"
        )
        print(f"  their loss / the symbol's normal stop loss (median, {inst['x_normal_stop_rows']} rows): {x:.2f}x")
        print(f"  => {verdict}")
    if inst.get("size_rows"):
        print(
            f"  journal volume  fast stops median={inst['size_fast_median']}  "
            f"other stops median={inst['size_slow_stop_median']}"
        )

def print_worst(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    print()
    print("=" * 120)
    print("WORST SINGLE TRADES  |  is the loss a stop, a gap, or a position that is too big?")
    print("=" * 120)
    print(
        f"  {'close (UTC)':12s} {'symbol':>12s} {'hold':>7s} {'net$':>9s} {'reason':>18s} "
        f"{'vs symbol stop':>15s}  verdict"
    )
    for r in rows:
        ratio = "n/a" if r.get("x_normal_stop") is None else f"{r['x_normal_stop']:.1f}x"
        print(
            f"  {r['utc']:12s} {r['symbol']:>12s} {r['hold_min']:>6.1f}m {r['net']:>+9.2f} "
            f"{r['reason']:>18s} {ratio:>15s}  {r['verdict']}"
        )

def print_stops(st: dict[str, Any]) -> None:
    if not st.get("stop_rows"):
        return
    print()
    print("=" * 120)
    print("STOP ANATOMY  |  was the exit at the stop, beyond it, or before it?")
    print("=" * 120)
    print(f"  stopped-out trades: {st['stop_rows']}  (with a recorded stop price: {st['stop_rows_with_price']})")
    if st.get("r_median") is not None:
        print(
            f"  realised R multiple of the stop  p10={st['r_p10']}  median={st['r_median']}  p90={st['r_p90']}"
            "   (1.00 = exactly at the stop, >1 = slipped past it, <1 = closed before it)"
        )
        print(f"  exited beyond the stop: {st['exited_beyond_stop']}   exited before the stop: {st['exited_before_stop']}")
    if st.get("stop_atr_median") is not None:
        print(
            f"  stop distance in ATR units (median over {st['atr_rows']} trades): "
            f"{st['stop_atr_median']:.2f} ATR"
        )
        for key in ("<0.75 ATR (inside noise)", "0.75-1.00 ATR", "1.00-1.60 ATR", ">=1.60 ATR"):
            b = st["atr_buckets"].get(key)
            if not b:
                continue
            pf = "-" if b.get("pf") is None else f"{b['pf']:.2f}"
            print(f"    {key:28s} {b['trades']:>4d} trades  ${b['net']:>+9.2f}  WR {b['wr']:>5.1f}%  PF {pf}")
    if st.get("spread_mult_median") is not None:
        print(
            f"  stop distance in spreads (median over {st['spread_mult_rows']} trades): "
            f"{st['spread_mult_median']:.1f}x the entry spread"
            + ("   <-- a stop this close is inside normal fills" if st["spread_mult_median"] < 3.0 else "")
        )
    if st.get("giveback_pct_median") is not None:
        print(
            f"  in-trade peak handed back before the stop (median): {st['giveback_pct_median']}% "
            f"over {st['peak_rows']} trades that were green at some point"
        )
    elif st.get("peak_rejected"):
        print(f"  in-trade peak: {st['peak_rejected']} recorded peaks rejected as impossible"
              " (>4x the stop distance, i.e. a mismatched field)")
    elif not st.get("peak_rows"):
        # Silence here is not "no give-back"; it is "the journal cannot answer". Saying so
        # stops a later reader from treating a missing field as a measured zero.
        print("  in-trade peak: NOT MEASURABLE -- the journals record no peak/MFE price, so")
        print("  'entered into a reversal' and 'was green and gave it back' look identical.")
        print("  This is the one number that would separate a bad ENTRY from a bad EXIT.")

LEDGER_REPORT_VERSION = "2026-12-03.9"
# Printed in the header so an out-of-date copy is visible immediately, without a hash check.
BLOCKS_IN_THIS_VERSION = (
    "HARD_SL COHORT",
    "IS IT A FIX OR A WISH?",
    "HOW TO READ THESE NUMBERS",
    "WHAT THIS JOURNAL CAN ANSWER",
    "STOP BREACH COST",
)


def print_ledger(report: dict[str, Any], files: list[Path]) -> None:
    print()
    print("=" * 120)
    print("REAL TRADE LEDGERS  |  what the live engine actually did  |  no replay, no assumptions")
    print("=" * 120)
    print(f"  script version {LEDGER_REPORT_VERSION}"
          f"   |   blocks: " + ", ".join(BLOCKS_IN_THIS_VERSION))
    for f in files:
        print(f"  input: {f}")
    if not report.get("trades"):
        print("  no closed trades with an open+close timestamp were found")
        return
    if report.get("trades"):
        print(
            f"  rows={report['trades']}  net=${report['net']:+.2f}   |   clean rows={report['trades_clean']}"
            f"  net=${report['net_clean_rows']:+.2f}   |   duplicate rows={report['duplicate_rows']}"
            f"  over-{report['max_plausible_hold_h']:.0f}h rows={report['suspicious_long_rows']}"
        )
    print(
        f"  closed={report['trades']}  net=${report['net']:+.2f}  WR={report['wr']}%  PF={report['pf']}"
        f"  hold_median={report['hold_min_med']}min  re-entry inside {report['cooldown']}s: "
        f"{report['reentry_inside_cooldown']}"
    )
    if report.get("clock_skew_rows"):
        print(
            f"  !! {report['clock_skew_rows']} row(s) CLOSE BEFORE THEY OPEN (a broker-time "
            "`opened_at` mixed with a UTC close): excluded from hold stats and from the "
            "instant-stop cohort"
        )
        for ex in report.get("clock_skew_examples") or []:
            print(f"     {ex['file']:38s} {ex['symbol']:>16s} closed {ex['closed_utc']}  hold {ex['hold_min']}m")
    for note in report.get("notes") or []:
        print(f"  !! {note}")
    for title, key in (
        ("EXIT REASON (worst first)", "by_reason"),
        ("SYMBOL (worst first)", "by_symbol"),
        ("HOUR OF DAY, UTC close (worst first)", "by_hour"),
    ):
        print()
        print(f"  {title}")
        print(f"    {'name':30s} {'trades':>6s} {'net$':>10s} {'WR':>6s} {'wins':>5s} {'losses':>6s} {'hold_min':>9s}")
        for b in report[key][:14]:
            print(
                f"    {str(b['key'])[:30]:30s} {b['trades']:>6d} {b['net']:>+10.2f} {b['wr']:>5.1f}% "
                f"{b['wins']:>5d} {b['losses']:>6d} {b['hold_min_med']:>9.1f}"
            )

def close_latency(logs: Path) -> int:
    req = logs / "paper_close_requests.jsonl"
    res = logs / "paper_close_results.jsonl"
    if not req.is_file() or not res.is_file():
        print(f"\n[close-journal] missing {req.name} / {res.name} in {logs}")
        return 2
    stamp: dict[str, dict[str, dict]] = defaultdict(dict)
    for path in (req, res):
        with path.open("rb") as fh:
            for line in fh:
                if not line.endswith(b"\n"):
                    break
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                rid = row.get("id")
                if not isinstance(rid, str):
                    continue
                stamp[rid]["request" if "status" not in row else "result"] = row
    lat: list[float] = []
    statuses: Counter = Counter()
    for rows in stamp.values():
        asked, done = rows.get("request"), rows.get("result")
        if not done:
            continue
        statuses[done.get("status", "?")] += 1
        if not asked:
            continue
        try:
            t0 = datetime.fromisoformat(str(asked["requested_utc"]).replace("Z", "+00:00")).timestamp()
            t1 = datetime.fromisoformat(str(done["processed_utc"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        lat.append(max(0.0, t1 - t0))
    print()
    print("=" * 120)
    print("STUDIO MANUAL PAPER CLOSE LATENCY (request line -> result line)")
    print("=" * 120)
    print(f"statuses={statuses.most_common()}")
    # The real finding is not the latency: it is WHY they died. A request whose result
    # says `request_predates_worker` was stamped before engine_started_unix, i.e. the
    # Studio wrote it without a worker_session_id and the worker that read it was a
    # *different* process. Those requests can never succeed, no matter how long you wait.
    reasons = Counter()
    for rows in stamp.values():
        done = rows.get("result")
        if done and done.get("status") in {"stale", "rejected", "unconfirmed"}:
            reasons[str(done.get("reason") or done.get("status"))] += 1
    if reasons:
        print("  why they failed (result.reason):")
        for reason, n in reasons.most_common():
            print(f"    {n:>3d}  {reason}")
        if reasons.get("request_predates_worker"):
            print("  -> those requests never named the worker that should run them. The")
            print("     Studio must stamp worker_session_id on the FIRST click, otherwise a")
            print("     restart turns the request into a permanent no-op and the position")
            print("     rides to its hard stop while the user waits.")
    if not lat:
        print("no completed request/result pairs found")
        return 0
    lat.sort()
    print(
        f"pairs={len(lat)}  p50={median(lat):.2f}s  p90={lat[int(0.9 * (len(lat) - 1))]:.2f}s  max={lat[-1]:.2f}s"
    )
    print("The close runs only on the engine quote loop; a missing/stale quote leaves it pending.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--logs-dir", type=Path, required=True, help="the Studio logs directory")
    ap.add_argument("--ledger", nargs="*", type=Path, default=None,
                    help="closed-trade JSONL journals (default: every *trades*.jsonl in --logs-dir)")
    ap.add_argument("--close-journal", action="store_true",
                    help="only the Studio manual-close request/result latency")
    ap.add_argument("--bad-symbols", nargs="*", default=(), help="hypothesis B: drop these symbols")
    ap.add_argument("--drop-hours", nargs="*", type=int, default=(), help="hypothesis C: drop these UTC close hours")
    ap.add_argument("--show-keys", type=int, default=0, metavar="N",
                    help="print the journal schema and N sample rows per file, then stop")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument("--json-out", type=Path, default=None, help="also write the report here")
    ap.add_argument("--version", action="version",
                    version=f"audit_ledger.py {LEDGER_REPORT_VERSION} ({', '.join(BLOCKS_IN_THIS_VERSION)})")
    args = ap.parse_args(argv)

    if not args.logs_dir.is_dir():
        print(f"logs directory missing: {args.logs_dir}", file=sys.stderr)
        return 2
    if args.close_journal:
        report = {"close_journal": close_latency(args.logs_dir)}
    else:
        files = _journal_files(args.logs_dir, args.ledger)
        if not files:
            print(f"no trade journals found in {args.logs_dir}; pass --ledger <file>", file=sys.stderr)
            return 2
        rows, skipped = read_ledger_rows(files)
        if args.show_keys:
            for fname, keys in key_census(rows).items():
                print(f"\n== {fname}")
                print("   keys:", ", ".join(keys))
                for r in [x for x in rows if x["file"] == fname][: args.show_keys]:
                    print(
                        f"   sym={r['symbol']} side={r['side']} entry={r['entry']} exit={r['exit']} "
                        f"stop={r['stop']} peak={r['peak']} pnl={r['pnl']} reason={r['reason']} "
                        f"hold={(r['closed'] - r['opened']) / 60:.1f}min"
                    )
            return 0
        report = {
            "inputs": [str(f) for f in files],
            "skipped": skipped,
            "verify": ledger_verify(rows),
            "ledger": ledger_report(rows),
            "tests": hypothesis_tests(
                rows,
                bad_symbols=tuple(args.bad_symbols),
                drop_hours_utc=tuple(args.drop_hours),
                feed=feed_coverage(
                    args.logs_dir,
                    {r["symbol"] for r in rows if r["symbol"] != UNKNOWN_SYMBOL},
                ),
            ),
            "stops": stop_anatomy(rows),
            "fills": fill_quality(rows),
            "instant": instant_stop_anatomy(rows),
            "worst_trades": worst_trades(rows),
            "hard_sl_cohort": hard_sl_cohort(rows),
            "capability": journal_capability(rows),
            "slip": stop_slip_geometry(rows),
            "walk_forward": walk_forward_filter(rows),
            "by_day": variant_by_day(rows, bad_symbols=tuple(args.bad_symbols),
                                     drop_hours=tuple(args.drop_hours)),
        }
        report["verdict"] = verdict(report["tests"], report["walk_forward"])
        if not args.json:
            print_ledger(report["ledger"], files)
            print_capability(report["capability"])
            print_slip(report["slip"])
            print_hypotheses(report["tests"])
            print_stops(report["stops"])
            print_fills(report["fills"], report["ledger"])
            print_instant(report["instant"])
            print_worst(report["worst_trades"])
            print_hard_sl(report["hard_sl_cohort"])
            print_walk_forward(report["walk_forward"], report["by_day"])
            print_verdict(report["verdict"], report["walk_forward"])
        else:
            print(json.dumps(report, indent=2, default=str))
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"\nreport -> {args.json_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
