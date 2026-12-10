#!/usr/bin/env python3
"""Side-by-side table for A/B arms produced by replay_recorded_ticks.py.

    python scripts/ab_compare.py --arm fixed=out/nas_nov_atr0.json \
                                 --arm atr1.1=out/nas_nov_atr1.1.json \
                                 --arm atr1.5=out/nas_nov_atr1.5.json

One table per symbol; the arms are columns, so nothing is summed across symbols.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
import sys
from pathlib import Path
from typing import Any


def _load(path: Path) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("symbols") if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    out: dict[str, dict[str, Any]] = {}
    for item in items or []:
        if not isinstance(item, dict) or not item.get("symbol"):
            continue
        pnls = [float(w.get("net_pnl_usd") or 0.0) for w in (item.get("waves") or [])]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        item = dict(item)
        item["_avg_win"] = round(sum(wins) / len(wins), 2) if wins else 0.0
        item["_avg_loss"] = round(sum(losses) / len(losses), 2) if losses else 0.0
        item["_has_waves"] = bool(pnls)
        reasons: Counter[str] = Counter()
        for wave in item.get("waves") or []:
            for key in ("exit_reason", "reason", "close_reason"):
                if wave.get(key):
                    reasons[str(wave[key])] += 1
                    break
        item["_reasons"] = reasons
        item["_payoff"] = (
            round((sum(wins) / len(wins)) / abs(sum(losses) / len(losses)), 2)
            if wins and losses else 0.0
        )
        out[str(item["symbol"])] = item
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arm", action="append", required=True, metavar="LABEL=JSON")
    parser.add_argument("--keys", action="store_true",
                        help="print the keys carried by each wave, then exit")
    args = parser.parse_args(argv)

    arms: list[tuple[str, dict[str, dict[str, Any]]]] = []
    for item in args.arm:
        label, _, path = item.partition("=")
        if not path:
            parser.error(f"--arm needs LABEL=JSON, got {item!r}")
        arms.append((label, _load(Path(path).expanduser())))

    if args.keys:
        for label, table in arms:
            for symbol, item in table.items():
                waves = item.get("waves") or []
                keys = sorted(waves[0]) if waves else []
                print(f"{label} · {symbol}: {len(waves)} waves · keys={keys}")
        return 0

    symbols: list[str] = []
    for _label, table in arms:
        for symbol in table:
            if symbol not in symbols:
                symbols.append(symbol)

    for symbol in symbols:
        print(f"\n## {symbol}\n")
        print("| معیار | " + " | ".join(label for label, _ in arms) + " |")
        print("|---|" + "---|" * len(arms))

        def row(name: str, getter) -> str:
            cells = []
            for _label, table in arms:
                item = table.get(symbol)
                cells.append("—" if not item else getter(item))
            return f"| {name} | " + " | ".join(cells) + " |"

        print(row("معامله", lambda i: str(i.get("trades", 0))))
        print(row("نرخ برد", lambda i: f"{i.get('win_rate_pct', 0.0)}%"))
        print(row("خالص $", lambda i: f"{float(i.get('net_pnl_usd') or 0.0):+.2f}"))
        print(row("میانگین $", lambda i: f"{float(i.get('avg_per_trade') or 0.0):+.2f}"))
        print(row("PF", lambda i: f"{i.get('profit_factor')}" if i.get("profit_factor") else "—"))
        print(row("میانگین برد $", lambda i: f"{i.get('_avg_win', 0.0):+.2f}" if i.get("_has_waves") else "—"))
        print(row("میانگین باخت $", lambda i: f"{i.get('_avg_loss', 0.0):+.2f}" if i.get("_has_waves") else "—"))
        print(row("نسبت برد/باخت", lambda i: f"{i.get('_payoff', 0.0):.2f}" if i.get("_has_waves") else "—"))
        print(row("نرخ برد سربه‌سر", lambda i: f"{100.0 / (1.0 + i['_payoff']):.1f}%" if i.get("_has_waves") and i.get("_payoff") else "—"))
        print(row("حاشیه تا سربه‌سر", lambda i: f"{i.get('win_rate_pct', 0.0) - 100.0 / (1.0 + i['_payoff']):+.1f} واحد" if i.get("_has_waves") and i.get("_payoff") else "—"))
        print(row("بیشترین افت $", lambda i: f"{float(i.get('max_dd_usd') or 0.0):.2f}"))
        for label, table in arms:
            item = table.get(symbol) or {}
            reasons = item.get("_reasons") or {}
            if reasons:
                summary = " · ".join(f"`{r}` {n}" for r, n in list(reasons.most_common(6)))
                print(f"\n**دلیل بستن — {label}:** {summary}")
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
