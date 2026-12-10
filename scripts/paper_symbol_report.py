#!/usr/bin/env python3
"""Per-symbol / per-day paper-trade report from Studio JSONL journals (read-only, ORDERS=0).

Reads the closed-trade journals the Trading Studio already writes
(`logs/multi_symbol_aw_v5_trades.jsonl` for the 21 non-gold Alpari paper
symbols, `logs/gold_demo_v5_trades.jsonl` for the gold demo/shadow
journal) and prints exactly one thing:

    how many trades each symbol made on each UTC day,
    how much each symbol made or lost on that day,
    the total per symbol, the total per day, and the grand total.

It never replays a strategy, never reads ticks, never talks to MT5 and never
writes inside `logs/`; it only aggregates rows that the engine itself wrote.

Usage (on the machine that has the logs):

    python3 scripts/paper_symbol_report.py \
        --journal ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl

    # gold journal too (it has no symbol field in older rows):
    python3 scripts/paper_symbol_report.py \
        --journal ~/trade-mcp-live/logs/multi_symbol_aw_v5_trades.jsonl \
        --journal ~/trade-mcp-live/logs/gold_demo_v5_trades.jsonl \
        --default-symbol XAUUSD_i

    # write the Persian Markdown report + CSV matrix:
    python3 scripts/paper_symbol_report.py \
        --journal logs/multi_symbol_aw_v5_trades.jsonl \
        --markdown reports/paper_symbols.md --csv reports/paper_symbols.csv

    # day boundary in broker/Tehran time instead of UTC:
    ... --day-tz Asia/Tehran

Exit codes: 0 = report produced, 2 = no readable trade row (that is an input
problem, not a trading result).

No third-party packages. Python 3.10+.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

try:  # zoneinfo is stdlib on 3.9+, but tzdata may be absent on bare Windows
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

OPEN_KEYS = ("opened_utc", "opened_at", "open_time", "open_at", "entry_time", "entry_ts", "created_utc")
CLOSE_KEYS = ("closed_utc", "closed_at", "close_time", "exit_time", "exit_ts")
PNL_KEYS = ("net_pnl_usd", "pnl_usd", "profit_usd", "pnl", "profit", "net_profit_usd")
SYMBOL_KEYS = ("symbol", "sym", "instrument")
SIDE_KEYS = ("side", "type", "action")
REASON_KEYS = ("exit_reason", "reason", "close_reason")
ENGINE_KEYS = ("engine_label", "engine_name", "engine", "wave_model", "model_name",
                "model", "strategy_name", "strategy", "source")
VOLUME_KEYS = ("total_volume", "volume", "lots", "lot")
WAVE_KEYS = ("wave_id", "trade_id", "id")


def _first(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, ""):
            return value
    return None


def _num(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _timestamp(value: Any) -> datetime | None:
    """Accept an epoch (seconds or milliseconds) or an ISO-8601 string."""
    if value in (None, ""):
        return None
    number = _num(value)
    if number is not None:
        if number > 1e12:  # milliseconds
            number /= 1000.0
        if number > 1e9:
            try:
                return datetime.fromtimestamp(number, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:  # journal rows are UTC; never guess a broker clock
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _money(value: float) -> str:
    if abs(value) < 0.005:
        return "0.00"
    return f"{value:+.2f}"


def load_journal(path: Path, default_symbol: str = "") -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Return normalized closed-trade rows plus counters of what was skipped."""
    rows: list[dict[str, Any]] = []
    skipped = {"unparseable": 0, "no_pnl": 0, "no_close_time": 0, "rows": 0}
    if not path.exists():
        raise FileNotFoundError(path)
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            skipped["rows"] += 1
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                skipped["unparseable"] += 1
                continue
            if not isinstance(obj, dict):
                skipped["unparseable"] += 1
                continue
            # Some writers nest the engine record under "wave"/"trade".
            record = obj
            for wrapper in ("wave", "trade", "closed_trade"):
                if isinstance(obj.get(wrapper), dict):
                    record = {**obj, **obj[wrapper]}
                    break
            pnl = _num(_first(record, PNL_KEYS))
            if pnl is None:
                skipped["no_pnl"] += 1
                continue
            closed = _timestamp(_first(record, CLOSE_KEYS))
            if closed is None:
                skipped["no_close_time"] += 1
                continue
            opened = _timestamp(_first(record, OPEN_KEYS))
            symbol = str(_first(record, SYMBOL_KEYS) or default_symbol or "?").strip() or "?"
            rows.append(
                {
                    "symbol": symbol,
                    "pnl": round(pnl, 4),
                    "closed": closed,
                    "opened": opened,
                    "side": str(_first(record, SIDE_KEYS) or "").upper(),
                    "reason": str(_first(record, REASON_KEYS) or ""),
                    "engine": str(_first(record, ENGINE_KEYS) or "?"),
                    "volume": _num(_first(record, VOLUME_KEYS)) or 0.0,
                    "wave_id": _first(record, WAVE_KEYS),
                    "journal": path.name,
                }
            )
    return rows, skipped


def dedupe(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Drop rows that are the same closed basket written twice.

    Studio has been observed rewriting its journal, so the same basket can
    appear more than once. When a wave id exists it is the safe key; otherwise
    symbol + close second + P&L is used, which is the key the ledger audit uses.
    """
    seen: set[tuple[Any, ...]] = set()
    kept: list[dict[str, Any]] = []
    dropped = 0
    for row in rows:
        # wave ids restart per engine (VSNAP6, SHOCK10, ZSCORE_MR, ...), so a wave id
        # alone is NOT unique. The full key must also carry the close second and P&L;
        # only an exactly rewritten line disappears.
        key: tuple[Any, ...] = (
            row["symbol"],
            row["wave_id"] if row["wave_id"] not in (None, "") else "",
            int(row["closed"].timestamp()),
            round(row["pnl"], 2),
            round(row["volume"], 2),
        )
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        kept.append(row)
    return kept, dropped


JOURNAL_NAMES = (
    "multi_symbol_aw_v5_trades.jsonl",
    "gold_demo_v5_trades.jsonl",
    "champions_paper_trades.jsonl",
    "paper_trades.jsonl",
)

DEFAULT_ROOTS = (
    "~/trade-mcp-live/logs",
    "~/trade-mcp/logs",
    "~/lat-audit/logs",
    "~/logs",
    "/media/joshua/SATA500/Trade/trade-mcp/logs",
    "/media/joshua/SATA500/Trade/trade-mcp-live/logs",
)


def discover_journals(roots: list[str], exclude: Path | None = None) -> tuple[list[Path], list[str]]:
    """Find every known trade journal under the given roots (recursive)."""
    found: list[Path] = []
    notes: list[str] = []
    seen: set[Path] = set()
    expanded: list[Path] = []
    for raw in roots:
        text = str(raw).strip()
        if not text:
            continue
        import glob as _glob

        matches = _glob.glob(str(Path(text).expanduser()))
        expanded.extend(Path(m) for m in (matches or [text]))
    for root in expanded:
        if not root.exists():
            notes.append(f"{root}  ← وجود ندارد")
            continue
        candidates = [root] if root.is_file() else list(root.rglob("*.jsonl"))
        for path in candidates:
            name = path.name
            if name.endswith((".bak", ".bad", ".tmp", ".gz")):
                continue
            if path == exclude:
                continue
            if name not in JOURNAL_NAMES and not name.endswith("_trades.jsonl"):
                continue
            try:
                resolved = path.resolve()
            except OSError:
                resolved = path
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append(path)
    return sorted(found), notes


def write_merged(rows: list[dict[str, Any]], path: Path) -> None:
    """Write one normalized, time-sorted journal so the report has a single input."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rows, key=lambda r: r["closed"])
    with path.open("w", encoding="utf-8") as handle:
        for row in ordered:
            handle.write(
                json.dumps(
                    {
                        "symbol": row["symbol"],
                        "opened_utc": row["opened"].isoformat() if row["opened"] else None,
                        "closed_utc": row["closed"].isoformat(),
                        "net_pnl_usd": row["pnl"],
                        "side": row["side"],
                        "exit_reason": row["reason"],
                        "total_volume": row["volume"],
                        "wave_id": row["wave_id"],
                        "source_journal": row["journal"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )


def build(rows: list[dict[str, Any]], day_tz: str) -> dict[str, Any]:
    tz = timezone.utc
    if day_tz.upper() not in ("UTC", "Z"):
        if ZoneInfo is None:
            raise SystemExit("zoneinfo/tzdata در دسترس نیست؛ با --day-tz UTC اجرا کنید.")
        try:
            tz = ZoneInfo(day_tz)
        except Exception as exc:  # noqa: BLE001 - clear message beats a traceback
            raise SystemExit(f"منطقهٔ زمانی نامعتبر: {day_tz} ({exc})") from exc

    by_symbol_day: dict[str, dict[date, dict[str, float]]] = defaultdict(
        lambda: defaultdict(lambda: {"trades": 0, "wins": 0, "losses": 0, "net": 0.0, "gross_win": 0.0, "gross_loss": 0.0})
    )
    symbols: set[str] = set()
    days: set[date] = set()
    for row in rows:
        day = row["closed"].astimezone(tz).date()
        bucket = by_symbol_day[row["symbol"]][day]
        bucket["trades"] += 1
        bucket["net"] += row["pnl"]
        if row["pnl"] > 0:
            bucket["wins"] += 1
            bucket["gross_win"] += row["pnl"]
        elif row["pnl"] < 0:
            bucket["losses"] += 1
            bucket["gross_loss"] += -row["pnl"]
        symbols.add(row["symbol"])
        days.add(day)

    totals_symbol: dict[str, dict[str, float]] = {}
    for symbol in symbols:
        flat = [b for b in by_symbol_day[symbol].values()]
        trades = sum(int(b["trades"]) for b in flat)
        wins = sum(int(b["wins"]) for b in flat)
        losses = sum(int(b["losses"]) for b in flat)
        net = sum(b["net"] for b in flat)
        gross_win = sum(b["gross_win"] for b in flat)
        gross_loss = sum(b["gross_loss"] for b in flat)
        day_nets = {d: by_symbol_day[symbol][d]["net"] for d in by_symbol_day[symbol]}
        totals_symbol[symbol] = {
            "trades": trades,
            "wins": wins,
            "losses": losses,
            "net": round(net, 2),
            "win_rate_pct": round(100.0 * wins / trades, 1) if trades else 0.0,
            "pf": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
            "avg_per_trade": round(net / trades, 2) if trades else 0.0,
            "active_days": len(day_nets),
            "best_day": round(max(day_nets.values()), 2) if day_nets else 0.0,
            "worst_day": round(min(day_nets.values()), 2) if day_nets else 0.0,
        }

    totals_day: dict[date, dict[str, float]] = {}
    for day in days:
        day_rows = [bucket[day] for bucket in by_symbol_day.values() if day in bucket]
        net = sum(b["net"] for b in day_rows)
        trades = sum(int(b["trades"]) for b in day_rows)
        wins = sum(int(b["wins"]) for b in day_rows)
        losses = sum(int(b["losses"]) for b in day_rows)
        totals_day[day] = {
            "trades": trades,
            "wins": wins,
            "losses": losses,
            "net": round(net, 2),
            "symbols": len(day_rows),
        }

    grand_net = round(sum(t["net"] for t in totals_symbol.values()), 2)
    grand_trades = sum(int(t["trades"]) for t in totals_symbol.values())
    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "day_tz": day_tz,
        "rows": len(rows),
        "symbols": sorted(symbols),
        "days": [day.isoformat() for day in sorted(days)],
        "by_symbol_day": {
            symbol: {day.isoformat(): {k: round(v, 2) if k != "trades" and k != "wins" and k != "losses" else int(v) for k, v in bucket.items()}
                     for day, bucket in per_day.items()}
            for symbol, per_day in by_symbol_day.items()
        },
        "totals_symbol": totals_symbol,
        "totals_day": {day.isoformat(): values for day, values in sorted(totals_day.items())},
        "grand": {"trades": grand_trades, "net": grand_net, "win_rate_pct": round(
            100.0 * sum(t["wins"] for t in totals_symbol.values()) / grand_trades, 1) if grand_trades else 0.0},
    }


def _matrix(report: dict[str, Any], field: str, days: list[str], symbols: list[str], money: bool) -> list[str]:
    header = "| نماد | " + " | ".join(days) + " | جمع |"
    sep = "|---|" + "|".join("---:" for _ in days) + "|---:|"
    lines = [header, sep]
    for symbol in symbols:
        cells = []
        for day in days:
            bucket = report["by_symbol_day"].get(symbol, {}).get(day)
            if not bucket or not bucket["trades"]:
                cells.append("—")
            elif money:
                cells.append(_money(bucket["net"]))
            else:
                cells.append(str(bucket["trades"]))
        total = report["totals_symbol"][symbol]
        cells.append(_money(total["net"]) if money else str(total["trades"]))
        lines.append(f"| {symbol} | " + " | ".join(cells) + " |")
    return lines


def markdown_report(report: dict[str, Any], journals: list[str]) -> str:
    days = list(report["days"])
    # Winners first, then by net descending; this is a report, not a ranking scheme.
    symbols = sorted(report["symbols"], key=lambda s: (-report["totals_symbol"][s]["net"], s))
    profitable = [s for s in symbols if report["totals_symbol"][s]["net"] > 0]
    losing = [s for s in symbols if report["totals_symbol"][s]["net"] < 0]
    flat = [s for s in symbols if report["totals_symbol"][s]["net"] == 0]
    grand = report["grand"]

    lines = [
        "# گزارش سود و ضرر روزانه — تریدهای پیپر چندنمادی",
        "",
        f"- ساخته‌شده (UTC): `{report['generated_utc']}`",
        f"- منبع: {', '.join(f'`{j}`' for j in journals)}",
        f"- مرز روز: `{report['day_tz']}` · تعداد ردیف معامله: **{report['rows']}**",
        f"- بازه: **{days[0] if days else '—'}** تا **{days[-1] if days else '—'}** · "
        f"{len(report['symbols'])} نماد · {len(days)} روز",
        "",
        "> فقط ردیف‌های بسته‌شدهٔ ژورنال خود موتور جمع زده شده‌اند؛ هیچ بازپخشی، هیچ تیک و هیچ سفارشی در کار نیست. "
        "سود/ضرر هر روز بر اساس **زمان بسته‌شدن** معامله است.",
        "",
        "## جمع کل",
        "",
        "| تعداد معامله | نمادهای سودده | نمادهای ضررده | سود خالص | نرخ برد |",
        "|---:|---:|---:|---:|---:|",
        f"| {grand['trades']} | {len(profitable)} | {len(losing)} | **{_money(grand['net'])} $** | {grand['win_rate_pct']}% |",
        "",
    ]
    if profitable:
        lines += [
            "**نمادهای سودده:** " + " · ".join(f"`{s}` ({_money(report['totals_symbol'][s]['net'])}$)" for s in profitable),
            "",
        ]
    if losing:
        lines += [
            "**نمادهای ضررده:** " + " · ".join(f"`{s}` ({_money(report['totals_symbol'][s]['net'])}$)" for s in losing),
            "",
        ]
    if flat:
        lines += ["**سربه‌سر:** " + " · ".join(f"`{s}`" for s in flat), ""]

    lines += ["## سود/ضرر روزانهٔ هر نماد (دلار)", ""] + _matrix(report, "net", days, symbols, money=True)
    lines += ["", "## تعداد معاملات روزانهٔ هر نماد", ""] + _matrix(report, "trades", days, symbols, money=False)
    lines += [
        "",
        "## جمع هر نماد",
        "",
        "| نماد | معامله | برد | باخت | نرخ برد | سود خالص | میانگین/معامله | PF | روز فعال | بهترین روز | بدترین روز |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for symbol in symbols:
        t = report["totals_symbol"][symbol]
        lines.append(
            f"| {symbol} | {t['trades']} | {t['wins']} | {t['losses']} | {t['win_rate_pct']}% | "
            f"{_money(t['net'])} | {_money(t['avg_per_trade'])} | {t['pf'] if t['pf'] is not None else '—'} | "
            f"{t['active_days']} | {_money(t['best_day'])} | {_money(t['worst_day'])} |"
        )
    lines += [
        "",
        "## جمع هر روز",
        "",
        "| روز | نماد فعال | معامله | برد | باخت | سود خالص |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for day in days:
        d = report["totals_day"][day]
        lines.append(f"| {day} | {d['symbols']} | {d['trades']} | {d['wins']} | {d['losses']} | {_money(d['net'])} |")
    lines.append("")
    return "\n".join(lines)


def write_csv(report: dict[str, Any], path: Path) -> None:
    days = list(report["days"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["symbol", "metric"] + days + ["total"])
        for symbol in report["symbols"]:
            net_row = [report["by_symbol_day"][symbol].get(day, {}).get("net", "") for day in days]
            count_row = [report["by_symbol_day"][symbol].get(day, {}).get("trades", "") for day in days]
            writer.writerow([symbol, "net_usd"] + net_row + [report["totals_symbol"][symbol]["net"]])
            writer.writerow([symbol, "trades"] + count_row + [report["totals_symbol"][symbol]["trades"]])
        writer.writerow(["ALL", "net_usd"] + [report["totals_day"][day]["net"] for day in days] + [report["grand"]["net"]])
        writer.writerow(["ALL", "trades"] + [report["totals_day"][day]["trades"] for day in days] + [report["grand"]["trades"]])


def print_hour_days(rows: list[dict[str, Any]], tz_name: str) -> None:
    """Net USD per entry hour x day, one table per symbol."""
    if ZoneInfo is None:
        print("zoneinfo در دسترس نیست؛ --hours-days کار نمی‌کند.", file=sys.stderr)
        return
    tz = ZoneInfo(tz_name)
    days = sorted({(r["opened"] or r["closed"]).astimezone(tz).date() for r in rows})
    labels = [d.strftime("%m-%d") for d in days]
    symbols = sorted({r["symbol"] for r in rows})
    for symbol in symbols:
        grid: dict[tuple[int, Any], float] = defaultdict(float)
        count: dict[tuple[int, Any], int] = defaultdict(int)
        for row in rows:
            if row["symbol"] != symbol:
                continue
            moment = (row["opened"] or row["closed"]).astimezone(tz)
            key = (moment.hour, moment.date())
            grid[key] += row["pnl"]
            count[key] += 1
        print(f"\nHOUR x DAY — {symbol}")
        print(f"{'h':>2s} " + "".join(f"{lab:>7s}" for lab in labels) + f"{'total':>9s}")
        for hour in sorted({h for h, _ in grid}):
            cells = []
            for day in days:
                n = count.get((hour, day), 0)
                cells.append(f"{grid.get((hour, day), 0.0):7.2f}" if n else "      —")
            total = sum(grid[(hour, d)] for d in days if (hour, d) in grid)
            print(f"{hour:2d} " + "".join(cells) + f"{total:9.2f}")
        print()


def print_engines(rows: list[dict[str, Any]], tz_name: str) -> None:
    """Which engine produced the trades, per symbol and per day."""
    if ZoneInfo is None:
        print("zoneinfo در دسترس نیست؛ --engines کار نمی‌کند.", file=sys.stderr)
        return
    tz = ZoneInfo(tz_name)
    by_sym: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {"trades": 0, "wins": 0, "losses": 0, "net": 0.0}
    )
    by_day: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {"trades": 0, "wins": 0, "losses": 0, "net": 0.0}
    )
    for row in rows:
        engine = row.get("engine") or "?"
        day = (row["opened"] or row["closed"]).astimezone(tz).date().isoformat()
        for bucket in (by_sym[(row["symbol"], engine)], by_day[(day, engine)]):
            bucket["trades"] += 1
            bucket["net"] += row["pnl"]
            if row["pnl"] > 0:
                bucket["wins"] += 1
            elif row["pnl"] < 0:
                bucket["losses"] += 1

    def dump(title: str, data: dict[tuple[str, str], dict[str, float]], key_order: list[str]) -> None:
        print(f"\n{title}")
        print(f"{'key':22s} {'engine':24s} {'trades':>6s} {'W':>4s} {'L':>4s} {'win%':>6s} {'net$':>10s} {'avg$':>8s}")
        for key in key_order:
            for engine in sorted({e for k, e in data if k == key}, key=lambda e: -data[(key, e)]["net"]):
                g = data[(key, engine)]
                n = int(g["trades"])
                print(f"{key:22s} {engine:24.24s} {n:6d} {int(g['wins']):4d} {int(g['losses']):4d} "
                      f"{100.0 * g['wins'] / n:6.1f} {g['net']:10.2f} {g['net'] / n:8.2f}")

    symbols = []
    for symbol in sorted({k for k, _ in by_sym}):
        if symbol not in symbols:
            symbols.append(symbol)
    dump("ENGINES — per symbol", by_sym, symbols)
    dump("ENGINES — per day", by_day, sorted({k for k, _ in by_day}))


def print_hours(rows: list[dict[str, Any]], tz_name: str, min_trades: int = 3) -> None:
    """Entry-hour breakdown. Uses opened time when present, else close time."""
    if ZoneInfo is None:
        print("zoneinfo در دسترس نیست؛ --hours کار نمی‌کند.", file=sys.stderr)
        return
    tz = ZoneInfo(tz_name)
    groups: dict[tuple[str, int], dict[str, float]] = defaultdict(
        lambda: {"trades": 0, "wins": 0, "losses": 0, "net": 0.0}
    )
    missing_open = 0
    for row in rows:
        moment = row["opened"] or row["closed"]
        if row["opened"] is None:
            missing_open += 1
        hour = moment.astimezone(tz).hour
        g = groups[(row["symbol"], hour)]
        g["trades"] += 1
        g["net"] += row["pnl"]
        if row["pnl"] > 0:
            g["wins"] += 1
        elif row["pnl"] < 0:
            g["losses"] += 1

    print(f"\nENTRY HOURS  (day tz = {tz_name}; {len(rows) - missing_open}/{len(rows)} rows have an open time)")
    print(f"{'symbol':22s} {'h':>2s} {'trades':>6s} {'W':>4s} {'L':>4s} {'win%':>6s} {'net$':>10s} {'avg$':>8s}")
    symbols = sorted({s for s, _ in groups}, key=lambda x: -sum(g["net"] for (s, _), g in groups.items() if s == x))
    for symbol in symbols:
        for hour in sorted(h for s, h in groups if s == symbol):
            g = groups[(symbol, hour)]
            n = int(g["trades"])
            print(f"{symbol:22s} {hour:2d} {n:6d} {int(g['wins']):4d} {int(g['losses']):4d} "
                  f"{100.0 * g['wins'] / n:6.1f} {g['net']:10.2f} {g['net'] / n:8.2f}")

    print(f"\n{'ALL':22s} {'h':>2s} {'trades':>6s} {'W':>4s} {'L':>4s} {'win%':>6s} {'net$':>10s} {'avg$':>8s}")
    for hour in sorted({h for _, h in groups}):
        n = sum(int(groups[(s, h)]["trades"]) for s, h in groups if h == hour)
        w = sum(int(groups[(s, h)]["wins"]) for s, h in groups if h == hour)
        l = sum(int(groups[(s, h)]["losses"]) for s, h in groups if h == hour)
        net = sum(groups[(s, h)]["net"] for s, h in groups if h == hour)
        print(f"{'ALL':22s} {hour:2d} {n:6d} {w:4d} {l:4d} {100.0 * w / n:6.1f} {net:10.2f} {net / n:8.2f}")

    print(f"\nBAD HOURS  (>= {min_trades} trades and net < 0, per symbol)")
    bad = [(s, h, g) for (s, h), g in groups.items() if g["trades"] >= min_trades and g["net"] < 0]
    if not bad:
        print("  هیچ ساعتی با شرط بالا ضررده نبود.")
    for s, h, g in sorted(bad, key=lambda x: x[2]["net"]):
        print(f"  {s:22s} {h:02d}:00  trades={int(g['trades']):3d}  net={g['net']:+9.2f}  "
              f"win={100.0 * g['wins'] / g['trades']:5.1f}%")
    print()


def print_matrix(report: dict[str, Any]) -> None:
    """Compact fixed-width symbol x day tables (net USD and trade counts)."""
    days = list(report["days"])
    labels = [d[5:] for d in days]
    symbols = sorted(report["symbols"], key=lambda s: -report["totals_symbol"][s]["net"])
    width = max(20, max(len(s) for s in symbols) + 2)

    def block(title: str, field: str) -> None:
        print()
        print(title)
        print(" " * width + "".join(f"{lab:>9s}" for lab in labels) + f"{'total':>10s}")
        for symbol in symbols:
            cells = []
            for day in days:
                bucket = report["by_symbol_day"].get(symbol, {}).get(day)
                if not bucket or not bucket["trades"]:
                    cells.append(" " * 9)
                elif field == "net":
                    cells.append(f"{bucket['net']:9.2f}")
                else:
                    cells.append(f"{bucket['trades']:9d}")
            total = report["totals_symbol"][symbol]
            tail = f"{total['net']:10.2f}" if field == "net" else f"{total['trades']:10d}"
            print(f"{symbol:{width}s}" + "".join(cells) + tail)
        print(" " * width + "".join(f"{'':>9s}" for _ in labels) + f"{'-' * 10:>10s}")
        day_vals = []
        for day in days:
            value = report["totals_day"][day]["net"] if field == "net" else report["totals_day"][day]["trades"]
            day_vals.append(f"{value:9.2f}" if field == "net" else f"{value:9d}")
        grand = report["grand"]["net"] if field == "net" else report["grand"]["trades"]
        tail = f"{grand:10.2f}" if field == "net" else f"{grand:10d}"
        print(f"{'ALL':{width}s}" + "".join(day_vals) + tail)

    block("NET USD  (day = " + report["day_tz"] + ")", "net")
    block("TRADES", "trades")
    print()


def print_console(report: dict[str, Any]) -> None:
    grand = report["grand"]
    print()
    print(f"rows={report['rows']}  symbols={len(report['symbols'])}  days={len(report['days'])}  "
          f"trades={grand['trades']}  net={_money(grand['net'])} USD  win={grand['win_rate_pct']}%")
    print()
    print(f"{'symbol':22s} {'trades':>6s} {'W':>4s} {'L':>4s} {'win%':>6s} {'net$':>10s} {'avg$':>8s} {'PF':>5s}")
    for symbol in sorted(report["symbols"], key=lambda s: -report["totals_symbol"][s]["net"]):
        t = report["totals_symbol"][symbol]
        print(f"{symbol:22s} {t['trades']:6d} {t['wins']:4d} {t['losses']:4d} {t['win_rate_pct']:6.1f} "
              f"{t['net']:10.2f} {t['avg_per_trade']:8.2f} {t['pf'] if t['pf'] is not None else 0:5.2f}")
    print()
    for day in sorted(report["totals_day"]):
        d = report["totals_day"][day]
        print(f"{day}  symbols={d['symbols']:2d}  trades={d['trades']:4d}  net={_money(d['net']):>9s}")
    print()


def self_test() -> int:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "j.jsonl"
        rows = [
            {"symbol": "A_i", "closed_utc": "2026-12-01T10:00:00+00:00", "net_pnl_usd": 5.0, "wave_id": 1},
            {"symbol": "A_i", "closed_utc": "2026-12-01T11:00:00+00:00", "net_pnl_usd": -2.0, "wave_id": 2},
            {"symbol": "B_i", "closed_at": 1796113800, "net_pnl_usd": -1.5, "wave_id": 3},  # 2026-12-01T11:10:00Z
            {"symbol": "B_i", "closed_utc": "2026-12-02T01:00:00+00:00", "pnl_usd": 4.0, "wave_id": 4},
            {"symbol": "B_i", "closed_utc": "2026-12-02T01:00:00+00:00", "pnl_usd": 4.0, "wave_id": 4},  # duplicate
            {"symbol": "C_i", "closed_utc": "2026-12-02T01:00:00+00:00"},  # no pnl
        ]
        path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        loaded, skipped = load_journal(path)
        assert len(loaded) == 5 and skipped["no_pnl"] == 1, (len(loaded), skipped)
        loaded, dropped = dedupe(loaded)
        assert dropped == 1 and len(loaded) == 4, (dropped, len(loaded))
        report = build(loaded, "UTC")
        assert report["grand"]["trades"] == 4
        assert report["grand"]["net"] == 5.0 - 2.0 - 1.5 + 4.0
        assert report["totals_symbol"]["A_i"]["net"] == 3.0
        assert report["totals_day"]["2026-12-01"]["net"] == 1.5
        assert report["totals_day"]["2026-12-02"]["net"] == 4.0
        text = markdown_report(report, [path.name])
        assert "A_i" in text and "جمع کل" in text
    print("self-test OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Per-symbol/day paper P&L from Studio trade journals (read-only).")
    parser.add_argument("--journal", action="append", default=[], help="JSONL trade journal (repeatable)")
    parser.add_argument("--discover", action="store_true", help="Find every multi_symbol/gold trade journal under --roots")
    parser.add_argument("--roots", default="", help="Comma-separated roots for --discover (default: the known Studio logs dirs)")
    parser.add_argument("--merged-out", default="", help="Write all usable rows as one integrated JSONL file")
    parser.add_argument("--default-symbol", default="", help="Symbol for rows that carry none (e.g. XAUUSD_i for the gold journal)")
    parser.add_argument("--day-tz", default="UTC", help="Time zone for the day boundary (default UTC)")
    parser.add_argument("--markdown", default="", help="Write a Persian Markdown report to this path")
    parser.add_argument("--csv", default="", help="Write the symbol x day matrix as CSV")
    parser.add_argument("--json", default="", help="Write the aggregate JSON to this path")
    parser.add_argument("--no-dedupe", action="store_true", help="Keep exact duplicate journal rows")
    parser.add_argument("--matrix", action="store_true", help="Print only the symbol x day matrices (compact, paste-friendly)")
    parser.add_argument("--hours", action="store_true", help="Print entry-hour breakdown per symbol (uses --day-tz)")
    parser.add_argument("--only", default="", help="Comma-separated symbols to keep (e.g. CRUDEF7_i,NAS100_i)")
    parser.add_argument("--engines", action="store_true", help="Print engine breakdown per symbol and per day")
    parser.add_argument("--hours-days", action="store_true", help="Print an hour x day net matrix per selected symbol")
    parser.add_argument("--min-hour-trades", type=int, default=3, help="BAD HOURS threshold (default 3)")
    parser.add_argument("--self-test", action="store_true", help="Run built-in assertions and exit")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    if not args.journal and not args.discover:
        parser.error("حداقل یک --journal یا --discover لازم است (یا --self-test).")

    journal_paths: list[Path] = [Path(raw) for raw in args.journal]
    if args.discover:
        roots = [r for r in args.roots.split(",") if r.strip()] if args.roots else list(DEFAULT_ROOTS)
        exclude = Path(args.merged_out).expanduser().resolve() if args.merged_out else None
        found, notes = discover_journals(roots, exclude=exclude)
        for note in notes:
            print(f"[INFO] {note}", file=sys.stderr)
        if not found:
            print("[ERROR] هیچ ژورنال معامله‌ای زیر این ریشه‌ها پیدا نشد.", file=sys.stderr)
            return 2
        journal_paths.extend(found)

    all_rows: list[dict[str, Any]] = []
    journals: list[str] = []
    for raw_path in journal_paths:
        raw = str(raw_path)
        path = Path(raw).expanduser()
        try:
            file_default = args.default_symbol or ("XAUUSD_i" if path.name.startswith("gold_demo") else "")
            rows, skipped = load_journal(path, file_default)
        except FileNotFoundError:
            print(f"[ERROR] journal not found: {path}", file=sys.stderr)
            return 2
        print(f"[INFO] {path}: rows={skipped['rows']} usable={len(rows)} "
              f"no_pnl={skipped['no_pnl']} no_close_time={skipped['no_close_time']} "
              f"unparseable={skipped['unparseable']}", file=sys.stderr)
        all_rows.extend(rows)
        journals.append(str(path))

    if args.only:
        wanted = [x.strip() for x in args.only.split(",") if x.strip()]
        available = {row["symbol"] for row in all_rows}
        missing = [x for x in wanted if x not in available]
        if missing:
            print(f"[ERROR] symbol(s) not in journal: {', '.join(missing)}", file=sys.stderr)
            print(f"[INFO] available: {', '.join(sorted(available))}", file=sys.stderr)
            return 2
        all_rows = [row for row in all_rows if row["symbol"] in set(wanted)]

    dropped = 0
    if not args.no_dedupe:
        all_rows, dropped = dedupe(all_rows)
        if dropped:
            print(f"[INFO] removed {dropped} duplicate row(s) (same symbol + close second + P&L + volume)", file=sys.stderr)
    if not all_rows:
        print("[ERROR] no readable closed trade with P&L and close time; nothing to report.", file=sys.stderr)
        return 2

    if args.merged_out:
        merged_path = Path(args.merged_out).expanduser()
        write_merged(all_rows, merged_path)
        print(f"[INFO] merged journal: {merged_path}", file=sys.stderr)

    report = build(all_rows, args.day_tz)
    report["deduped_rows"] = dropped
    if args.json:
        out = Path(args.json).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[INFO] JSON: {out}", file=sys.stderr)
    if args.csv:
        out = Path(args.csv).expanduser()
        write_csv(report, out)
        print(f"[INFO] CSV: {out}", file=sys.stderr)
    if args.markdown:
        out = Path(args.markdown).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(markdown_report(report, journals), encoding="utf-8")
        print(f"[INFO] Markdown: {out}", file=sys.stderr)
    if args.matrix:
        print_matrix(report)
    if args.hours:
        print_hours(all_rows, args.day_tz, args.min_hour_trades)
    if args.hours_days:
        print_hour_days(all_rows, args.day_tz)
    if args.engines:
        print_engines(all_rows, args.day_tz)
    if not args.matrix and not args.hours and not args.engines and not args.hours_days:
        print_console(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
