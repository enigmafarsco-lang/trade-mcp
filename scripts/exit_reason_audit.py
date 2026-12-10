#!/usr/bin/env python3
"""How each symbol's live trades actually ended — one table per symbol.

The journal records ``exit_reason``, so the fixed-stop question can be answered
from real live trades instead of a replay:

    python scripts/exit_reason_audit.py --journal ~/paper-trades-all-8days.jsonl \
        --md out/EXIT-REASONS-FA.md --json out/exit_reasons.json

Per symbol (never summed across symbols): trades, wins, win rate, net USD and
average per trade, split by exit reason, plus a "losses by reason" line.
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


def _epoch(value: Any) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:+.2f}" if value else "0.00"
    return str(value)


STOP_MARKERS = ("hard_sl", "hard_stop", "stop_loss", "sl_hit")


def _is_stop(reason: str) -> bool:
    lowered = reason.lower()
    return any(marker in lowered for marker in STOP_MARKERS)


def _stop_leak(block: dict[str, Any], nominal: float) -> dict[str, Any]:
    """Realised stop losses vs the constant risk the engine designs for."""
    stops = [(reason, st) for reason, st in block["reasons"].items() if _is_stop(reason)]
    n = sum(st["n"] for _r, st in stops)
    realised = round(sum(st["net_usd"] for _r, st in stops), 2)
    worst = min((st["worst_usd"] for _r, st in stops), default=0.0)
    designed = round(-nominal * n, 2)
    return {
        "stops": n,
        "designed_usd": designed,
        "realised_usd": realised,
        "leak_usd": round(realised - designed, 2),
        "avg_usd": round(realised / n, 2) if n else 0.0,
        "worst_usd": worst,
        "worst_x": round(abs(worst) / nominal, 2) if nominal and worst else 0.0,
        "reasons": [reason for reason, _st in stops],
    }


def build(journal_paths: list[str], start: str, end: str, nominal_risk: float = 5.6) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    dropped = 0
    for path in journal_paths:
        loaded, _skipped = load_journal(Path(path).expanduser())
        kept, dup = dedupe(loaded)
        dropped += dup
        rows.extend(kept)
    for row in rows:
        row["closed"] = _epoch(row["closed"])
    if start:
        lo = _epoch(start)
        rows = [r for r in rows if r["closed"] >= lo]
    if end:
        hi = _epoch(end)
        rows = [r for r in rows if r["closed"] < hi]

    per_symbol: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        per_symbol[row["symbol"]][row["reason"] or "?"].append(row)

    symbols: dict[str, Any] = {}
    for symbol, reasons in per_symbol.items():
        table = {}
        for reason, group in reasons.items():
            pnls = [g["pnl"] for g in group]
            wins = [p for p in pnls if p > 0]
            table[reason] = {
                "n": len(pnls),
                "wins": len(wins),
                "win_rate_pct": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
                "net_usd": round(sum(pnls), 2),
                "avg_usd": round(sum(pnls) / len(pnls), 2) if pnls else 0.0,
                "worst_usd": round(min(pnls), 2) if pnls else 0.0,
                "best_usd": round(max(pnls), 2) if pnls else 0.0,
            }
        all_pnls = [r["pnl"] for group in reasons.values() for r in group]
        block = {
            "n": len(all_pnls),
            "net_usd": round(sum(all_pnls), 2),
            "reasons": dict(sorted(table.items(), key=lambda kv: -kv[1]["n"])),
            "volumes": sorted({round(float(r["volume"] or 0.0), 3) for group in reasons.values() for r in group}),
        }
        block["stop_leak"] = _stop_leak(block, nominal_risk)
        symbols[symbol] = block
    return {
        "rows": len(rows),
        "duplicates_dropped": dropped,
        "window": {"start": start or "journal start", "end": end or "journal end"},
        "symbols": symbols,
    }


def markdown(res: dict[str, Any]) -> str:
    out = ["# دلیل بسته‌شدن معامله‌ها، به تفکیک نماد (لایو)\n"]
    out.append(f"ردیف‌ها: {res['rows']} · تکراری حذف‌شده: {res['duplicates_dropped']} · "
               f"بازه: {res['window']['start']} .. {res['window']['end']}\n")
    for symbol, block in res["symbols"].items():
        out.append(f"\n## {symbol}\n")
        out.append(f"کل معامله: {block['n']} · خالص: {_fmt(block['net_usd'])}$ · "
                   f"حجم‌ها: {', '.join(str(v) for v in block['volumes']) or '—'}\n")
        leak = block["stop_leak"]
        if leak["stops"]:
            out.append(
                f"توقف‌ها: {leak['stops']} · طراحی (۵٫۶$ هر کدام): {_fmt(leak['designed_usd'])}$ · "
                f"واقعی: {_fmt(leak['realised_usd'])}$ · نشتی: {_fmt(leak['leak_usd'])}$ · "
                f"میانگین هر توقف: {_fmt(leak['avg_usd'])}$ · بدترین: {_fmt(leak['worst_usd'])}$ "
                f"({leak['worst_x']}×)\n"
            )
        out.append("| دلیل بستن | معامله | برد | وین‌ریت | خالص $ | میانگین $ | بدترین $ | بهترین $ |")
        out.append("|---|---|---|---|---|---|---|---|")
        for reason, st in block["reasons"].items():
            out.append(
                f"| `{reason}` | {st['n']} | {st['wins']} | {st['win_rate_pct']}% | "
                f"{_fmt(st['net_usd'])} | {_fmt(st['avg_usd'])} | "
                f"{_fmt(st['worst_usd'])} | {_fmt(st['best_usd'])} |"
            )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--journal", action="append", required=True)
    parser.add_argument("--nominal-risk", type=float, default=5.6,
                        help="risk per trade the engine designs for (GOLD_REF_SL_RISK_USD)")
    parser.add_argument("--start", default="", help="UTC ISO")
    parser.add_argument("--end", default="", help="UTC ISO (exclusive)")
    parser.add_argument("--md", default="")
    parser.add_argument("--json", default="")
    args = parser.parse_args(argv)

    res = build(args.journal, args.start, args.end, args.nominal_risk)
    if args.json:
        path = Path(args.json).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[INFO] JSON: {path}", file=sys.stderr)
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
