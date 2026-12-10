#!/usr/bin/env python3
"""Compare the *live* journal with a recorded-tick replay, symbol by symbol.

The replay only covers the handful of symbols we have ticks for, while the live
app traded the whole watchlist.  Comparing the two totals is therefore
misleading: this script keeps them apart.

    python scripts/live_journal_vs_replay.py \
        --journal ~/paper-trades-all-8days.jsonl \
        --ticks out/ticks_9d.json \
        --md out/LIVE-VS-REPLAY-FA.md --json out/live_vs_replay.json

Output sections
  1. symbols the replay also covers   (journal vs replay, side by side)
  2. symbols the replay does NOT cover (live only — where the loss actually is)
  3. totals
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from paper_symbol_report import dedupe, load_journal  # noqa: E402

SECONDS_PER_DAY = 86400.0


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


def _bounds(spec_start: str, spec_end: str, rows: list[dict[str, Any]]) -> tuple[float, float]:
    start = _epoch(spec_start) if spec_start else min(r["closed"] for r in rows)
    end = _epoch(spec_end) if spec_end else max(r["closed"] for r in rows)
    return start, end


def _stats(rows: list[dict[str, Any]], days: float) -> dict[str, Any]:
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
        "per_day": round(len(pnls) / days, 2) if days > 0 else 0.0,
        "days": round(days, 1),
    }


def _load_replay(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("symbols") if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    out: dict[str, dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "")
        if not symbol:
            continue
        waves = item.get("waves") or []
        pnls = [float(w.get("net_pnl_usd") or 0.0) for w in waves]
        out[symbol] = {
            "n": int(item.get("trades") or len(pnls)),
            "wins": int(item.get("wins") or sum(1 for p in pnls if p > 0)),
            "win_rate_pct": item.get("win_rate_pct"),
            "net_usd": item.get("net_pnl_usd"),
            "avg_usd": item.get("avg_per_trade"),
            "delay_note": (item.get("audit") or {}).get("note") if isinstance(item.get("audit"), dict) else None,
        }
    return out


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:+.2f}" if value else "0.00"
    return str(value)


def _row(cells: list[Any]) -> str:
    return "| " + " | ".join(str(c) for c in cells) + " |"


def run(args: argparse.Namespace) -> dict[str, Any]:
    journal_path = Path(args.journal[0]).expanduser()
    rows: list[dict[str, Any]] = []
    skipped_total: Counter[str] = Counter()
    dups = 0
    for raw in args.journal:
        loaded, skipped = load_journal(Path(raw).expanduser())
        kept, dropped = dedupe(loaded)
        skipped_total.update(skipped)
        dups += dropped
        rows.extend(kept)

    for row in rows:
        row["closed"] = _epoch(row["closed"])
    start, end = _bounds(args.start, args.end, rows)
    window = [r for r in rows if start <= r["closed"] < end]
    days = max((end - start) / SECONDS_PER_DAY, 1e-9)

    by_symbol: dict[str, list[dict[str, Any]]] = {}
    for row in window:
        by_symbol.setdefault(row["symbol"], []).append(row)

    replay = _load_replay(Path(args.ticks).expanduser()) if args.ticks else {}
    live_stats = {sym: _stats(rs, days) for sym, rs in by_symbol.items()}

    covered = sorted(set(live_stats) & set(replay))
    live_only = sorted(
        (sym for sym in live_stats if sym not in replay),
        key=lambda s: live_stats[s]["net_usd"],
    )
    missing_live = sorted(sym for sym in replay if sym not in live_stats)

    result = {
        "window_utc": {
            "start": datetime.fromtimestamp(start, tz=timezone.utc).isoformat(timespec="seconds"),
            "end": datetime.fromtimestamp(end, tz=timezone.utc).isoformat(timespec="seconds"),
            "days": round(days, 2),
        },
        "journal": {
            "rows_total": len(rows),
            "rows_in_window": len(window),
            "duplicates_dropped": dups,
            "skipped": dict(skipped_total),
        },
        "live": live_stats,
        "replay": replay,
        "covered": covered,
        "live_only": live_only,
        "replay_only": missing_live,
        "engines": dict(Counter(r["engine"] for r in window).most_common()),
    }
    return result


def _markdown(res: dict[str, Any]) -> str:
    win = res["window_utc"]
    live = res["live"]
    replay = res["replay"]
    lines: list[str] = []
    lines.append(f"# ژورنال لایو در برابر بازپخش تیک — {win['days']} روز\n")
    lines.append(
        f"بازه: `{win['start']}` .. `{win['end']}` · "
        f"ردیف ژورنال: {res['journal']['rows_total']} (تکراری حذف‌شده {res['journal']['duplicates_dropped']})\n"
    )

    lines.append("\n## ۱) نمادهایی که بازپخش هم دارد\n")
    lines.append(_row(["نماد", "لایو n", "لایو برد%", "لایو خالص$", "بازپخش n", "بازپخش برد%", "بازپخش خالص$", "Δn", "Δخالص$"]))
    lines.append(_row(["---"] * 9))
    for sym in res["covered"]:
        lv, rp = live[sym], replay[sym]
        lines.append(_row([
            f"`{sym}`",
            lv["n"], lv["win_rate_pct"], _fmt(lv["net_usd"]),
            rp["n"], rp["win_rate_pct"], _fmt(rp["net_usd"]),
            rp["n"] - lv["n"], _fmt(round((rp["net_usd"] or 0.0) - lv["net_usd"], 2)),
        ]))

    lines.append("\n## ۲) نمادهایی که فقط لایو معامله کرده (بازپخش ندارد)\n")
    lines.append(_row(["نماد", "n", "برد%", "خالص$", "میانگین برد$", "میانگین باخت$", "معامله/روز"]))
    lines.append(_row(["---"] * 7))
    for sym in res["live_only"]:
        lv = live[sym]
        lines.append(_row([
            f"`{sym}`", lv["n"], lv["win_rate_pct"], _fmt(lv["net_usd"]),
            _fmt(lv["avg_win_usd"]), _fmt(lv["avg_loss_usd"]), lv["per_day"],
        ]))

    def _total(symbols: list[str]) -> dict[str, Any]:
        rs = [live[s] for s in symbols]
        n = sum(r["n"] for r in rs)
        wins = sum(r["wins"] for r in rs)
        return {
            "n": n,
            "wins": wins,
            "win_rate_pct": round(100.0 * wins / n, 1) if n else 0.0,
            "net": round(sum(r["net_usd"] for r in rs), 2),
        }

    tot_all, tot_cov, tot_only = _total(list(live)), _total(res["covered"]), _total(res["live_only"])
    lines.append("\n## ۳) جمع‌ها\n")
    lines.append(_row(["گروه", "n", "برد%", "خالص$", "سهم از ضرر"]))
    lines.append(_row(["---"] * 5))
    lines.append(_row(["کل لایو", tot_all["n"], tot_all["win_rate_pct"], _fmt(tot_all["net"]), "۱۰۰٪"]))
    for label, tot in (("سه نماد بازپخش‌شده", tot_cov), ("بقیهٔ نمادها", tot_only)):
        share = f"{100.0 * tot['net'] / tot_all['net']:.0f}٪" if tot_all["net"] else "—"
        lines.append(_row([label, tot["n"], tot["win_rate_pct"], _fmt(tot["net"]), share]))

    if res["replay_only"]:
        lines.append("\n## ۴) در بازپخش هست، در ژورنال نیست\n")
        for sym in res["replay_only"]:
            lines.append(f"- `{sym}`")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--journal", action="append", required=True)
    parser.add_argument("--ticks", default="", help="JSON written by replay_recorded_ticks.py / ticks_6m_report.py")
    parser.add_argument("--start", default="", help="UTC ISO; default = first journal close")
    parser.add_argument("--end", default="", help="UTC ISO (exclusive); default = last journal close + 1s")
    parser.add_argument("--md", default="")
    parser.add_argument("--json", default="")
    args = parser.parse_args(argv)

    res = run(args)
    if args.json:
        out = Path(args.json).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[INFO] JSON: {out}", file=sys.stderr)
    text = _markdown(res)
    if args.md:
        out = Path(args.md).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[INFO] MD: {out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
