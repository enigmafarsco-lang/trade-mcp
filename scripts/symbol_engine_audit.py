#!/usr/bin/env python3
"""Per-symbol engine/model audit of the live journal — one section per symbol.

No cross-symbol totals on purpose: a symbol's numbers only mean something next
to the model that produced them.

    python scripts/symbol_engine_audit.py \
        --journal ~/paper-trades-all-8days.jsonl \
        --md out/SYMBOL-ENGINES-FA.md --json out/symbol_engines.json

For each symbol it prints, for every engine label found in the journal:
trades, wins, win rate, net USD, average per trade, average win/loss and the
first/last close.  The model a symbol actually ran is the label with the most
trades, printed on the symbol's header line.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from paper_symbol_report import dedupe, load_journal  # noqa: E402


def __epoch(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def _stats(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [r["pnl"] for r in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    net = sum(pnls)
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    return {
        "n": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
        "net_usd": round(net, 2),
        "avg_usd": round(net / len(pnls), 2) if pnls else 0.0,
        "avg_win_usd": round(gross_win / len(wins), 2) if wins else 0.0,
        "avg_loss_usd": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "first_utc": _iso(min(r["closed"] for r in rows)) if rows else "",
        "last_utc": _iso(max(r["closed"] for r in rows)) if rows else "",
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:+.2f}" if value else "0.00"
    return str(value)


def build(journal_paths: list[str], start: str, end: str) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    skipped: dict[str, int] = {}
    dropped = 0
    for path in journal_paths:
        loaded, sk = load_journal(Path(path).expanduser())
        kept, dup = dedupe(loaded)
        rows.extend(kept)
        dropped += dup
        for key, value in sk.items():
            skipped[key] = skipped.get(key, 0) + int(value)
    for row in rows:
        row["closed"] = __epoch(row["closed"])

    lo = __epoch(start) if start else None
    hi = __epoch(end) if end else None
    if lo is not None:
        rows = [r for r in rows if r["closed"] >= lo]
    if hi is not None:
        rows = [r for r in rows if r["closed"] < hi]

    by_symbol: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        by_symbol[row["symbol"]][row["engine"] or "?"].append(row)

    symbols: dict[str, Any] = {}
    for symbol in sorted(by_symbol, key=lambda s: -(len(by_symbol[s].get(max(by_symbol[s], key=lambda e: len(by_symbol[s][e])), [])))):
        engines = by_symbol[symbol]
        per_engine = {label: _stats(engines[label]) for label in engines}
        primary = max(per_engine, key=lambda label: per_engine[label]["n"])
        symbols[symbol] = {
            "primary_engine": primary,
            "all_rows": _stats([r for rows_ in engines.values() for r in rows_]),
            "engines": dict(sorted(per_engine.items(), key=lambda kv: -kv[1]["n"])),
        }
    return {
        "window": {"start": start or "journal start", "end": end or "journal end"},
        "rows": len(rows),
        "duplicates_dropped": dropped,
        "skipped": skipped,
        "symbols": symbols,
    }


def markdown(res: dict[str, Any]) -> str:
    out = ["# مدل/موتور هر نماد در ژورنال لایو (تفکیک‌شده)\n"]
    out.append(
        f"ردیف‌های تحلیل‌شده: {res['rows']} · تکراری حذف‌شده: {res['duplicates_dropped']} · "
        f"بازه: {res['window']['start']} .. {res['window']['end']}\n"
    )
    for symbol, block in res["symbols"].items():
        primary = block["primary_engine"]
        total = block["all_rows"]
        out.append(f"\n## {symbol}\n")
        out.append(
            f"مدل غالب: `{primary}` · معامله: {total['n']} · برد {total['win_rate_pct']}% · "
            f"خالص {_fmt(total['net_usd'])}$ · {total['first_utc']} .. {total['last_utc']}\n"
        )
        if len(block["engines"]) == 1:
            out.append("\nهمهٔ معامله‌ها با یک مدل زده شده‌اند.\n")
            continue
        out.append("")
        out.append("| موتور/مدل | معامله | برد | باخت | وین‌ریت | خالص $ | میانگین $ | میانگین برد $ | میانگین باخت $ | PF |")
        out.append("|---|---|---|---|---|---|---|---|---|---|")
        for label, st in block["engines"].items():
            pf = "—" if st["profit_factor"] is None else f"{st['profit_factor']:.2f}"
            out.append(
                f"| `{label}` | {st['n']} | {st['wins']} | {st['losses']} | {st['win_rate_pct']}% | "
                f"{_fmt(st['net_usd'])} | {_fmt(st['avg_usd'])} | {_fmt(st['avg_win_usd'])} | "
                f"{_fmt(st['avg_loss_usd'])} | {pf} |"
            )
    return "\n".join(out) + "\n"


def brief(res: dict[str, Any]) -> str:
    """One line per symbol: what the live app actually ran, and how it did."""
    lines = []
    for symbol, block in res["symbols"].items():
        total = block["all_rows"]
        models = ",".join(block["engines"])
        lines.append(
            f"{symbol:22} {block['primary_engine']:14} n={total['n']:4} "
            f"win={total['win_rate_pct']:5}% net={total['net_usd']:+9.2f}  models={models}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--journal", action="append", required=True)
    parser.add_argument("--start", default="", help="UTC ISO")
    parser.add_argument("--end", default="", help="UTC ISO (exclusive)")
    parser.add_argument("--brief", action="store_true", help="one line per symbol on stdout")
    parser.add_argument("--md", default="")
    parser.add_argument("--json", default="")
    args = parser.parse_args(argv)

    res = build(args.journal, args.start, args.end)
    if args.json:
        path = Path(args.json).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[INFO] JSON: {path}", file=sys.stderr)
    if args.brief:
        print(brief(res))
        return 0
    text = markdown(res)
    if args.md:
        path = Path(args.md).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"[INFO] MD: {path}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
