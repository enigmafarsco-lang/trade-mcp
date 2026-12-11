#!/usr/bin/env python3
"""Plain report per symbol and per engine: trades, wins, losses, win rate, net $.

Deliberately ignores stops, ATR and R. Nothing here depends on the stop fields, so
every wave with a net PnL counts -- coverage is 100% by construction, and there is no
way for a normalized/native unit mix-up to distort the numbers.

Usage:
    python3 scripts/simple_report.py --arm a=out/nas_diag2.json
    python3 scripts/simple_report.py --arm a=out/nas_diag2.json --arm b=out/nas_atr1.json
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _money(v: float) -> str:
    return f"{v:+.2f}$" if abs(v) >= 0.005 else "0.00$"


def _day(wave: dict[str, Any]) -> str:
    ts = wave.get("closed_at")
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")
    iso = str(wave.get("closed_utc") or "")
    return iso[:10] if len(iso) >= 10 else "?"


def _engine(wave: dict[str, Any]) -> str:
    return str(wave.get("engine_label") or wave.get("engine") or "?")


def _is_hard_stop(reason: str) -> bool:
    r = reason.lower()
    return "hard" in r or r in ("sl", "stop_loss")


def _block(waves: list[dict[str, Any]]) -> dict[str, Any]:
    pnls = [float(w.get("net_pnl_usd") or 0.0) for w in waves]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    days = {_day(w) for w in waves}
    hard = [w for w in waves if _is_hard_stop(str(w.get("exit_reason") or ""))]
    hard_pnls = [float(w.get("net_pnl_usd") or 0.0) for w in hard]
    # A loss that did NOT come from a hard stop is the one that escaped the stop.
    loose = [
        (float(w.get("net_pnl_usd") or 0.0), str(w.get("exit_reason") or "?"))
        for w in waves
        if not _is_hard_stop(str(w.get("exit_reason") or "")) and float(w.get("net_pnl_usd") or 0.0) < 0
    ]
    loose_loss, loose_reason = (min(loose) if loose else (0.0, ""))
    return {
        "n": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "win_pct": (100.0 * len(wins) / len(pnls)) if pnls else 0.0,
        "net": sum(pnls),
        "avg_win": (sum(wins) / len(wins)) if wins else 0.0,
        "avg_loss": (sum(losses) / len(losses)) if losses else 0.0,
        "worst": min(pnls) if pnls else 0.0,
        "best": max(pnls) if pnls else 0.0,
        "days": days,
        "hard_n": len(hard),
        "hard_avg": (sum(hard_pnls) / len(hard_pnls)) if hard_pnls else 0.0,
        "hard_worst": min(hard_pnls) if hard_pnls else 0.0,
        "per_trade": (sum(pnls) / len(pnls)) if pnls else 0.0,
        "net_ex_top1": sum(pnls) - sum(sorted(pnls)[-1:]) if pnls else 0.0,
        "net_ex_top3": sum(pnls) - sum(sorted(pnls)[-3:]) if pnls else 0.0,
        "loose_loss": loose_loss,
        "loose_reason": loose_reason,
        "rows": waves,
    }


def _arm(path: Path) -> dict[str, list[dict[str, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    items = data.get("symbols") if isinstance(data, dict) else data
    if isinstance(items, dict):
        items = list(items.values())
    out: dict[str, list[dict[str, Any]]] = {}
    for item in items or []:
        if not isinstance(item, dict) or not item.get("symbol"):
            continue
        usd = float(item.get("usd_per_price_unit") or 1.0)
        waves = list(item.get("waves") or [])
        for w in waves:
            w["_usd"] = usd
        out[str(item["symbol"])] = waves
    return out


def _stamp(wave: dict[str, Any], key: str) -> str:
    iso = str(wave.get(key) or "")
    return f"{iso[5:10]} {iso[11:16]}" if len(iso) >= 16 else "?"


def _past_stop_usd(wave: dict[str, Any]) -> float:
    """How much of the loss came from filling BEYOND the stop level (a gap), in dollars."""
    stop = float(wave.get("stop_at_entry") or 0.0)
    exit_px = float(wave.get("exit_price") or 0.0)
    vol = float(wave.get("total_volume") or 0.0)
    usd = float(wave.get("_usd") or 1.0)
    if not stop or not exit_px or not vol:
        return 0.0
    side = str(wave.get("side") or "")
    over = (stop - exit_px) if side == "buy" else (exit_px - stop)
    return over * vol * usd if over > 0 else 0.0


def _worst(symbol: str, label: str, waves: list[dict[str, Any]], n: int) -> None:
    rows = sorted(waves, key=lambda w: float(w.get("net_pnl_usd") or 0.0))[:n]
    if not rows:
        return
    print(f"\n**بدترین معامله‌ها — {symbol} ({label}):**\n")
    print("| روز | موتور | دلیل بستن | نتیجه | ورود | خروج | نگه‌داری | قیمت ورود | قیمت بستن | حد ضرر | عبور از حد ضرر |")
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for w in rows:
        hold = float(w.get("hold_seconds") or 0.0) / 60.0
        past = _past_stop_usd(w)
        print(
            f"| {_day(w)} | `{_engine(w)}` | `{w.get('exit_reason') or '?'}` "
            f"| {_money(float(w.get('net_pnl_usd') or 0.0))} "
            f"| {_stamp(w, 'opened_utc')} | {_stamp(w, 'closed_utc')} | {hold:.0f}د "
            f"| {float(w.get('avg_entry') or 0.0):.3f} | {float(w.get('exit_price') or 0.0):.3f} "
            f"| {float(w.get('stop_at_entry') or 0.0):.3f} | {_money(past)} |"
        )


def _hour_of(wave: dict[str, Any], offset_hours: int) -> int | None:
    """Entry hour in broker-server time (opened_at, falling back to closed_at)."""
    ts = wave.get("opened_at") or wave.get("closed_at")
    if not isinstance(ts, (int, float)) or ts <= 0:
        return None
    return int(((float(ts) + offset_hours * 3600.0) % 86400.0) // 3600.0)


def _by_hour(symbol: str, label: str, waves: list[dict[str, Any]], offset_hours: int) -> None:
    """Which hours of the day actually pay, in server time -- sessions are not uniform."""
    buckets: dict[int, list[float]] = {}
    for w in waves:
        h = _hour_of(w, offset_hours)
        if h is None:
            continue
        buckets.setdefault(h, []).append(float(w.get("net_pnl_usd") or 0.0))
    if not buckets:
        return
    frame = "UTC" if offset_hours == 0 else f"UTC+{offset_hours}"
    print(f"\n**ساعت‌به‌ساعت — {symbol} ({label}) · همان مبنای ساعت موتور ({frame}):**\n")
    print("| ساعت | معامله | برد / باخت | وین‌ریت | سود خالص |")
    print("|---|---|---|---|---|")
    for hour in sorted(buckets):
        pnls = buckets[hour]
        wins = sum(1 for p in pnls if p > 0)
        print(
            f"| {hour:02d} | {len(pnls)} | {wins} / {len(pnls) - wins} "
            f"| {100.0 * wins / len(pnls):.0f}% | {_money(sum(pnls))} |"
        )
    ranked = sorted(buckets.items(), key=lambda kv: -sum(kv[1]))
    best = " · ".join(f"{h:02d}:۰۰ {_money(sum(v))}" for h, v in ranked[:3])
    worst = " · ".join(f"{h:02d}:۰۰ {_money(sum(v))}" for h, v in ranked[-3:][::-1])
    print(f"\n> سودده‌ترین ساعت‌ها: {best}\n>\n> ضررده‌ترین ساعت‌ها: {worst}")


def _by_hour_combined(
    symbol: str,
    series: list[tuple[str, list[dict[str, Any]]]],
    offset_hours: int,
) -> None:
    """One row per hour, one (count, net) pair per arm -- does the same hour pay twice?"""
    per: list[tuple[str, dict[int, list[float]]]] = []
    for label, waves in series:
        buckets: dict[int, list[float]] = {}
        for w in waves:
            h = _hour_of(w, offset_hours)
            if h is None:
                continue
            buckets.setdefault(h, []).append(float(w.get("net_pnl_usd") or 0.0))
        per.append((label, buckets))
    hours = sorted({h for _l, b in per for h in b})
    if not hours:
        return
    frame = "UTC" if offset_hours == 0 else f"UTC+{offset_hours}"
    print(f"\n**ساعت‌به‌ساعت، مقایسهٔ دوره‌ها — {symbol} ({frame}):**\n")
    head = "| ساعت | " + " | ".join(f"{label} معامله | {label} سود" for label, _b in per) + " |"
    print(head)
    print("|---|" + "---|---|" * len(per))
    for hour in hours:
        cells = []
        for _label, buckets in per:
            pnls = buckets.get(hour) or []
            cells.append("—" if not pnls else str(len(pnls)))
            cells.append("—" if not pnls else _money(sum(pnls)))
        print(f"| {hour:02d} | " + " | ".join(cells) + " |")

    both_win = [
        h for h in hours
        if all((b.get(h) and sum(b[h]) > 0) for _l, b in per)
    ]
    both_lose = [
        h for h in hours
        if all((b.get(h) and sum(b[h]) < 0) for _l, b in per)
    ]
    if both_win:
        print(f"\n> در هر دو دوره سودده: {', '.join(f'{h:02d}' for h in both_win)}")
    if both_lose:
        print(f"> در هر دو دوره ضررده: {', '.join(f'{h:02d}' for h in both_lose)}")


def _month_of(wave: dict[str, Any]) -> str:
    ts = wave.get("closed_at")
    if isinstance(ts, (int, float)) and ts > 0:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m")
    iso = str(wave.get("closed_utc") or "")
    return iso[:7] if len(iso) >= 7 else "?"


def _month_rows(waves: list[dict[str, Any]]) -> list[tuple[str, list[float]]]:
    buckets: dict[str, list[float]] = {}
    for w in waves:
        buckets.setdefault(_month_of(w), []).append(float(w.get("net_pnl_usd") or 0.0))
    return sorted(buckets.items())


def _by_month(symbol: str, label: str, waves: list[dict[str, Any]]) -> None:
    """One row per month -- the only way to see whether an engine pays every month."""
    engines: dict[str, list[dict[str, Any]]] = {}
    for w in waves:
        engines.setdefault(_engine(w), []).append(w)
    blocks = [("کل", waves)] + [(name, engines[name]) for name in sorted(engines, key=lambda k: -len(engines[k]))]
    for name, subset in blocks:
        rows = _month_rows(subset)
        if not rows:
            continue
        print(f"\n**ماه‌به‌ماه — {symbol} / {name} ({label}):**\n")
        print("| ماه | معامله | برد / باخت | وین‌ریت | سود خالص |")
        print("|---|---|---|---|---|")
        for month, pnls in rows:
            wins = sum(1 for p in pnls if p > 0)
            print(
                f"| {month} | {len(pnls)} | {wins} / {len(pnls) - wins} "
                f"| {100.0 * wins / len(pnls):.0f}% | {_money(sum(pnls))} |"
            )


def _by_hour_engine(symbol: str, label: str, waves: list[dict[str, Any]], offset_hours: int) -> None:
    """Net $ per (hour, engine): the screen for 'is there any cell that pays every month'."""
    engines: dict[str, list[dict[str, Any]]] = {}
    for w in waves:
        engines.setdefault(_engine(w), []).append(w)
    order = [name for name in sorted(engines, key=lambda k: -len(engines[k])) if len(engines[name]) >= 25]
    if not order:
        return
    cells: dict[int, dict[str, list[float]]] = {}
    for name in order:
        for w in engines[name]:
            h = _hour_of(w, offset_hours)
            if h is None:
                continue
            cells.setdefault(h, {}).setdefault(name, []).append(float(w.get("net_pnl_usd") or 0.0))
    if not cells:
        return
    frame = "UTC" if offset_hours == 0 else f"UTC+{offset_hours}"
    print(f"\n**ساعت × موتور — {symbol} ({label}, {frame}) · عدد = سود خالص (تعداد):**\n")
    print("| ساعت | " + " | ".join(order) + " |")
    print("|---|" + "---|" * len(order))
    for hour in sorted(cells):
        row = []
        for name in order:
            pnls = cells[hour].get(name) or []
            row.append("—" if not pnls else f"{_money(sum(pnls))} ({len(pnls)})")
        print(f"| {hour:02d} | " + " | ".join(row) + " |")

    winners = [
        (sum(v), h, name, len(v))
        for h, per in cells.items()
        for name, v in per.items()
        if len(v) >= 15 and sum(v) > 0
    ]
    if winners:
        winners.sort(reverse=True)
        print("\n> خانه‌هایی که با حداقل ۱۵ معامله مثبت مانده‌اند: " + " · ".join(
            f"{name} ساعت {h:02d} {_money(net)} ({n})" for net, h, name, n in winners[:6]))
    else:
        print("\n> هیچ خانه‌ای با حداقل ۱۵ معامله مثبت نماند.")


def _cell_months(symbol: str, label: str, waves: list[dict[str, Any]], offset_hours: int) -> None:
    """One row per (engine, hour) cell with its monthly net -- the out-of-sample screen.

    A cell positive on the whole file can be one lucky month. A cell positive in most
    months is a candidate. Pick on the early months, judge on the later ones.
    """
    cells: dict[tuple[str, int], dict[str, list[float]]] = {}
    for w in waves:
        h = _hour_of(w, offset_hours)
        if h is None:
            continue
        cells.setdefault((_engine(w), h), {}).setdefault(_month_of(w), []).append(
            float(w.get("net_pnl_usd") or 0.0)
        )
    months = sorted({m for per in cells.values() for m in per})
    rows = []
    for (engine, hour), per in cells.items():
        pnls = [p for v in per.values() for p in v]
        if len(pnls) < 15:
            continue
        rows.append((sum(pnls), engine, hour, per, len(pnls)))
    if not rows:
        print(f"\n> هیچ خانه‌ای با حداقل ۱۵ معامله نبود — {symbol}")
        return
    rows.sort(reverse=True)
    short_month = {m: m[2:] for m in months}
    print(f"\n**خانه‌های پرحجم، ماه‌به‌ماه — {symbol} ({label}):**\n")
    print("| موتور | ساعت | معامله | " + " | ".join(short_month[m] for m in months) + " | جمع | ماه‌های مثبت |")
    print("|---|---|---|" + "---|" * len(months) + "---|---|")
    for total, engine, hour, per, n in rows:
        cells_txt = []
        for m in months:
            v = per.get(m) or []
            cells_txt.append("—" if not v else _money(sum(v)))
        pos_months = sum(1 for m in months if (per.get(m) and sum(per[m]) > 0))
        traded_months = sum(1 for m in months if per.get(m))
        print(
            f"| `{engine}` | {hour:02d} | {n} | " + " | ".join(cells_txt)
            + f" | {_money(total)} | {pos_months} از {traded_months} |"
        )


def _table(symbol: str, label: str, waves: list[dict[str, Any]], short: bool = False) -> None:
    total = _block(waves)
    engines: dict[str, list[dict[str, Any]]] = {}
    for w in waves:
        engines.setdefault(_engine(w), []).append(w)
    order = sorted(engines, key=lambda k: -len(engines[k]))
    cols = [("کل", total)] + [(name, _block(engines[name])) for name in order]

    print(f"\n## {symbol} — {label}\n")
    print("| معیار | " + " | ".join(name for name, _ in cols) + " |")
    print("|---|" + "---|" * len(cols))

    def row(title: str, render) -> None:
        print(f"| {title} | " + " | ".join(render(b) for _, b in cols) + " |")

    row("معامله", lambda b: str(b["n"]))
    if short:
        row("برد / باخت", lambda b: f"{b['wins']} / {b['losses']}")
        row("وین‌ریت", lambda b: f"{b['win_pct']:.1f}%")
        row("سود خالص", lambda b: _money(b["net"]))
        row("بدون بهترین معامله", lambda b: _money(b["net_ex_top1"]))
        row("بدون ۳ برد بزرگ", lambda b: _money(b["net_ex_top3"]))
        row("روزهای معامله", lambda b: str(len(b["days"])))
        return
    row("برد", lambda b: str(b["wins"]))
    row("باخت", lambda b: str(b["losses"]))
    row("وین‌ریت", lambda b: f"{b['win_pct']:.1f}%")
    row("سود خالص", lambda b: _money(b["net"]))
    row("میانگین سود", lambda b: _money(b["avg_win"]))
    row("میانگین ضرر", lambda b: _money(b["avg_loss"]))
    row("بدترین ضرر", lambda b: _money(b["worst"]))
    row("بهترین سود", lambda b: _money(b["best"]))
    row("سود خالص بدون بهترین معامله", lambda b: _money(b["net_ex_top1"]))
    row("سود خالص بدون ۳ برد بزرگ", lambda b: _money(b["net_ex_top3"]))
    row("روزهای معامله", lambda b: str(len(b["days"])))
    row("معامله در روز", lambda b: f"{b['n'] / max(1, len(b['days'])):.1f}")
    row("متوسط هر معامله", lambda b: _money(b["per_trade"]))
    row("توقف سخت: تعداد", lambda b: str(b["hard_n"]))
    row("توقف سخت: میانگین ضرر", lambda b: _money(b["hard_avg"]))
    row("توقف سخت: بدترین", lambda b: _money(b["hard_worst"]))

    if total["loose_loss"]:
        print(
            f"\n> بدترین ضرری که توقف سخت نبود: {_money(total['loose_loss'])} "
            f"(دلیل بستن: `{total['loose_reason']}`) — این یکی از دست حد ضرر در رفته."
        )

    days: dict[str, list[float]] = {}
    for w in waves:
        days.setdefault(_day(w), []).append(float(w.get("net_pnl_usd") or 0.0))
    if days:
        print(f"\n**روز‌به‌روز — {symbol} ({label}):**\n")
        print("| روز | معامله | سود خالص | برد% |")
        print("|---|---|---|---|")
        for day in sorted(days):
            pnls = days[day]
            wins = sum(1 for p in pnls if p > 0)
            print(f"| {day} | {len(pnls)} | {_money(sum(pnls))} | {100.0 * wins / len(pnls):.0f}% |")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arm", action="append", required=True, metavar="LABEL=JSON")
    parser.add_argument("--short", action="store_true",
                        help="only the five lines that matter: trades, W/L, win%%, net $, days")
    parser.add_argument("--by-month", action="store_true",
                        help="one row per month, per engine -- does the edge repeat every month")
    parser.add_argument("--cell-months", action="store_true",
                        help="per (engine, hour) cell: monthly net, so one lucky month is visible")
    parser.add_argument("--by-hour-engine", action="store_true",
                        help="net $ per (hour, engine) over the whole file -- the edge screen")
    parser.add_argument("--by-hour", action="store_true",
                        help="also break each arm down by entry hour (server time)")
    parser.add_argument("--tz-offset", type=int, default=0,
                        help="hours to add to the tick ts before bucketing (default 0: the "
                             "same frame the engine gates on -- it reads ts as UTC hours and "
                             "compares them with active_server_hours)")
    parser.add_argument("--worst", type=int, default=0, metavar="N",
                        help="also list the N worst trades per symbol (day, engine, reason, $)")
    args = parser.parse_args(argv)

    arms: list[tuple[str, dict[str, list[dict[str, Any]]]]] = []
    for item in args.arm:
        label, _, path = item.partition("=")
        if not path:
            parser.error(f"--arm needs LABEL=JSON, got {item!r}")
        arms.append((label, _arm(Path(path).expanduser())))

    symbols: list[str] = []
    for _label, table in arms:
        for symbol in table:
            if symbol not in symbols:
                symbols.append(symbol)

    for symbol in symbols:
        if args.by_hour and len(arms) > 1:
            present = [(label, table[symbol]) for label, table in arms if symbol in table]
            if present:
                _by_hour_combined(symbol, present, args.tz_offset)
        for label, table in arms:
            if symbol in table:
                _table(symbol, label, table[symbol], short=args.short)
                if args.cell_months:
                    _cell_months(symbol, label, table[symbol], args.tz_offset)
                if args.by_hour_engine:
                    _by_hour_engine(symbol, label, table[symbol], args.tz_offset)
                if args.by_month:
                    _by_month(symbol, label, table[symbol])
                if args.by_hour and len(arms) == 1:
                    _by_hour(symbol, label, table[symbol], args.tz_offset)
                if args.worst > 0 and not args.short:
                    _worst(symbol, label, table[symbol], args.worst)
    print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
