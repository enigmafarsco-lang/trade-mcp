#!/usr/bin/env python3
"""Turn an existing V5 replay JSON into the report the user actually asked for.

Reads one or more `--out` files produced by `scripts/backtest_v5_csv.py`
(a list of per-symbol result objects, or a single object) and writes:

  * a month-by-month table per symbol: trades, wins, losses,
    gross profit, gross loss, net, profit factor;
  * an entry-hour table plus an SVG histogram (winning vs losing counts)
    with a net-P&L panel underneath;
  * a Markdown file combining all symbols.

No rerun, no MT5, no network. Example:

    python scripts/analyze_v5_json.py \
        --json ~/alpari-6m/v5_6m.json \
        --md ~/alpari-6m/report.md \
        --svg-dir ~/alpari-6m/svg \
        --hours-tz Asia/Tehran
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


def _load(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    raise SystemExit(f"{path}: expected an object or a list of objects")


def _month_rows(result: dict) -> list[dict]:
    rows: dict[str, dict] = defaultdict(
        lambda: {"trades": 0, "wins": 0, "losses": 0, "profit": 0.0, "loss": 0.0}
    )
    for wave in result.get("waves") or []:
        pnl = float(wave.get("net_pnl_usd") or 0.0)
        closed = float(wave.get("closed_at") or wave.get("opened_at") or 0.0)
        month = datetime.fromtimestamp(closed, tz=timezone.utc).strftime("%Y-%m")
        row = rows[month]
        row["trades"] += 1
        if pnl > 0:
            row["wins"] += 1
            row["profit"] += pnl
        elif pnl < 0:
            row["losses"] += 1
            row["loss"] += -pnl
    out = []
    for month in sorted(rows):
        row = rows[month]
        net = row["profit"] - row["loss"]
        pf = (row["profit"] / row["loss"]) if row["loss"] > 0 else None
        out.append({**row, "month": month, "net": net, "pf": pf})
    return out


def _hour_rows(result: dict, tz: ZoneInfo) -> list[dict]:
    rows: dict[int, dict] = defaultdict(lambda: {"trades": 0, "wins": 0, "losses": 0, "net": 0.0})
    for wave in result.get("waves") or []:
        pnl = float(wave.get("net_pnl_usd") or 0.0)
        opened = float(wave.get("opened_at") or 0.0)
        hour = datetime.fromtimestamp(opened, tz=timezone.utc).astimezone(tz).hour
        row = rows[hour]
        row["trades"] += 1
        row["net"] += pnl
        if pnl > 0:
            row["wins"] += 1
        elif pnl < 0:
            row["losses"] += 1
    return [{"hour": h, **rows[h]} for h in range(24) if h in rows]


def _svg(result: dict, hours: list[dict], path: Path, tz_name: str) -> None:
    """Two-panel SVG: win/loss counts per entry hour + net P&L per hour."""
    wins = {row["hour"]: row["wins"] for row in hours}
    losses = {row["hour"]: row["losses"] for row in hours}
    net = {row["hour"]: row["net"] for row in hours}

    width, height = 1200, 620
    left, right = 70, 30
    plot_w = width - left - right
    top_y, top_h = 50, 290
    bot_y, bot_h = 380, 180
    max_count = max(max(wins.values(), default=0), max(losses.values(), default=0), 1)
    max_abs_net = max((abs(v) for v in net.values()), default=0.0) or 1.0
    slot = plot_w / 24.0
    bar_w = slot * 0.34

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" font-family="DejaVu Sans, Arial, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{left}" y="26" font-size="17" font-weight="bold">'
        f'{result.get("symbol", "?")} — entry hour distribution ({tz_name})</text>',
        f'<text x="{left}" y="44" font-size="12" fill="#555">'
        f'trades={result.get("trades", 0)}  win={result.get("win_rate_pct", 0)}%  '
        f'net={float(result.get("net_pnl_usd", 0.0)):+.2f}$  PF={result.get("profit_factor", 0)}</text>',
        f'<text x="{left}" y="{top_y - 8}" font-size="12" fill="#333">trade count</text>',
    ]
    for frac in (0.25, 0.5, 0.75, 1.0):
        y = top_y + top_h - frac * top_h
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + plot_w}" y2="{y:.1f}" stroke="#e5e5e5"/>')
        parts.append(
            f'<text x="{left - 8}" y="{y + 4:.1f}" font-size="10" text-anchor="end" fill="#666">'
            f'{int(round(frac * max_count))}</text>'
        )
    for hour in range(24):
        x0 = left + hour * slot
        h_win = (wins.get(hour, 0) / max_count) * top_h
        h_loss = (losses.get(hour, 0) / max_count) * top_h
        parts.append(
            f'<rect x="{x0 + slot * 0.08:.1f}" y="{top_y + top_h - h_win:.1f}" '
            f'width="{bar_w:.1f}" height="{h_win:.1f}" fill="#2e9e5b"/>'
        )
        parts.append(
            f'<rect x="{x0 + slot * 0.08 + bar_w:.1f}" y="{top_y + top_h - h_loss:.1f}" '
            f'width="{bar_w:.1f}" height="{h_loss:.1f}" fill="#c0392b"/>'
        )
        parts.append(
            f'<text x="{x0 + slot / 2:.1f}" y="{top_y + top_h + 16}" font-size="10" '
            f'text-anchor="middle" fill="#444">{hour:02d}</text>'
        )
    parts.append(f'<line x1="{left}" y1="{top_y + top_h}" x2="{left + plot_w}" y2="{top_y + top_h}" stroke="#999"/>')

    zero = bot_y + bot_h / 2
    parts.append(f'<text x="{left}" y="{bot_y - 10}" font-size="12" fill="#333">net P&amp;L by entry hour ($)</text>')
    parts.append(f'<line x1="{left}" y1="{zero}" x2="{left + plot_w}" y2="{zero}" stroke="#999"/>')
    for hour in range(24):
        value = net.get(hour, 0.0)
        x0 = left + hour * slot
        h = (value / max_abs_net) * (bot_h / 2)
        color = "#2e9e5b" if value >= 0 else "#c0392b"
        y = zero - h if h >= 0 else zero
        parts.append(
            f'<rect x="{x0 + slot * 0.18:.1f}" y="{y:.1f}" width="{slot * 0.64:.1f}" '
            f'height="{abs(h):.1f}" fill="{color}" opacity="0.85"/>'
        )
        if abs(value) > 0.15 * max_abs_net:
            ty = (zero - h - 4) if h >= 0 else (zero - h + 12)
            parts.append(
                f'<text x="{x0 + slot / 2:.1f}" y="{ty:.1f}" font-size="9" text-anchor="middle" '
                f'fill="#333">{value:+.1f}</text>'
            )
    parts.append(
        f'<text x="{left}" y="{bot_y + bot_h + 26}" font-size="11" fill="#555">'
        f'green = winning trades, red = losing trades (top); net USD (bottom)</text>'
    )
    parts.append("</svg>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts), encoding="utf-8")


def _markdown(result: dict, months: list[dict], hours: list[dict], tz_name: str, svg_name: str) -> str:
    symbol = result.get("symbol", "?")
    lines = [
        f"## {symbol}",
        "",
        f"- bars: {result.get('bars', 0)} · trades: {result.get('trades', 0)} · "
        f"win: {result.get('win_rate_pct', 0)}% · net: {float(result.get('net_pnl_usd', 0.0)):+.2f}$ · "
        f"PF: {result.get('profit_factor', 0)} · maxDD: {float(result.get('max_dd_usd', 0.0)):.2f}$",
        f"- model: `{result.get('model', '?')}` · spread median: {result.get('spread_median_price', 0)} · "
        f"first: {result.get('first_bar_utc', '?')} · last: {result.get('last_bar_utc', '?')}",
        "",
        "| month | trades | wins | losses | profit $ | loss $ | net $ | PF |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    total = {"trades": 0, "wins": 0, "losses": 0, "profit": 0.0, "loss": 0.0}
    for row in months:
        pf_text = f"{row['pf']:.2f}" if row["pf"] is not None else "—"
        lines.append(
            f"| {row['month']} | {row['trades']} | {row['wins']} | {row['losses']} | "
            f"{row['profit']:.2f} | {row['loss']:.2f} | {row['net']:+.2f} | {pf_text} |"
        )
        for key in ("trades", "wins", "losses", "profit", "loss"):
            total[key] += row[key]
    net = total["profit"] - total["loss"]
    pf = (total["profit"] / total["loss"]) if total["loss"] > 0 else None
    pf_text = f"{pf:.2f}" if pf is not None else "—"
    lines.append(
        f"| **total** | **{total['trades']}** | **{total['wins']}** | **{total['losses']}** | "
        f"**{total['profit']:.2f}** | **{total['loss']:.2f}** | **{net:+.2f}** | **{pf_text}** |"
    )
    lines += [
        "",
        f"![{symbol} hourly]({svg_name})",
        "",
        f"| hour ({tz_name}) | trades | wins | losses | win % | net $ |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for row in hours:
        lines.append(
            f"| {row['hour']:02d} | {row['trades']} | {row['wins']} | {row['losses']} | "
            f"{100.0 * row['wins'] / row['trades']:.1f} | {row['net']:+.2f} |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="append", required=True, help="replay JSON (repeatable)")
    parser.add_argument("--hours-tz", default="Asia/Tehran")
    parser.add_argument("--md", default="", help="write the Markdown report here")
    parser.add_argument("--svg-dir", default="", help="write one SVG per symbol here")
    args = parser.parse_args(argv)

    tz = ZoneInfo(args.hours_tz)
    sections: list[str] = [
        "# V5 replay report",
        "",
        f"Generated from existing replay JSON — no rerun. Hours are **{args.hours_tz}**.",
        "`profit` is the sum of winning trades, `loss` is the sum of losing trades.",
        "",
    ]
    for raw_path in args.json:
        path = Path(raw_path).expanduser()
        for result in _load(path):
            if not result.get("ok", True):
                print(f"[SKIP] {path}: {result.get('reason', 'not ok')}", file=sys.stderr)
                continue
            months = _month_rows(result)
            hours = _hour_rows(result, tz)
            symbol = str(result.get("symbol", "?"))
            safe = symbol.replace(" ", "_").replace("/", "_")
            svg_name = f"hourly_{safe}.svg"
            if args.svg_dir:
                _svg(result, hours, Path(args.svg_dir).expanduser() / svg_name, args.hours_tz)
            sections.append(_markdown(result, months, hours, args.hours_tz, svg_name))

    text = "\n".join(sections)
    if args.md:
        out = Path(args.md).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"[INFO] wrote {out}", file=sys.stderr)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
