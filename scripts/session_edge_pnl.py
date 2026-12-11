#!/usr/bin/env python3
"""Do trades take place at the session edges pay? Structural buckets, not mined hours.

The hour filter is the easiest way to fake an edge: 200 trades over 8 hours is 25 per
hour, so the worst-looking hour is usually just bad luck. A structural boundary is a
different claim -- the first and last minutes of a session carry the widest spread and
the thinnest book, and that is a mechanism, not a coincidence.

So this script does not care about clock hours. For every trading day it finds the first
and the last tick in the log and puts each trade into one of five buckets:

    first 15m · first hour · middle · last hour · last 15m

The boundary is detected from the data, so a DST shift moves the session instead of
silently relabelling an ordinary hour as a boundary.

Usage:
    python3 scripts/session_edge_pnl.py --logs-dir data_ticks \
        --json out/micron_m5_g9.json --json out/micron_m5_g8.json
    python3 scripts/session_edge_pnl.py --logs-dir data_ticks \
        --json out/micron_drop.json --split 2026-09-01
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _safe_symbol(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _files(logs_dir: Path, symbol: str) -> list[str]:
    token = _safe_symbol(symbol)
    out: set[str] = set()
    for pattern in (f"*{token}_*.jsonl", f"*{token}_*.jsonl.gz"):
        out |= set(glob.glob(str(logs_dir / pattern)))
        out |= set(glob.glob(str(logs_dir / "**" / pattern), recursive=True))
    return sorted(f for f in out if not f.endswith(".done"))


def _session_bounds(logs_dir: Path, symbol: str) -> dict[str, tuple[int, int]]:
    """First and last recorded minute of every UTC day, in epoch minutes."""
    bounds: dict[str, tuple[int, int]] = {}
    for name in _files(logs_dir, symbol):
        opener = gzip.open if name.endswith(".gz") else open
        try:
            with opener(name, "rt", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                        ts = float(row.get("ts") or (float(row.get("time_msc") or 0.0) / 1000.0))
                        if ts <= 0:
                            continue
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    minute = int(ts // 60)
                    day = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
                    lo, hi = bounds.get(day, (minute, minute))
                    bounds[day] = (min(minute, lo), max(minute, hi))
        except OSError:
            continue
    return bounds


def _bucket(open_ts: float, bounds: dict[str, tuple[int, int]]) -> str:
    if open_ts <= 0:
        return "?"
    minute = int(open_ts // 60)
    day = datetime.fromtimestamp(open_ts, tz=timezone.utc).strftime("%Y-%m-%d")
    span = bounds.get(day)
    if not span:
        return "?"
    lo, hi = span
    from_start = minute - lo
    to_end = hi - minute
    if from_start < 15:
        return "first15"
    if to_end < 15:
        return "last15"
    if from_start < 60:
        return "first60"
    if to_end < 60:
        return "last60"
    return "middle"


ORDER = ("first15", "first60", "middle", "last60", "last15")
FA = {
    "first15": "اولین ۱۵ دقیقه",
    "first60": "اولین ساعت",
    "middle": "میانی",
    "last60": "آخرین ساعت",
    "last15": "آخرین ۱۵ دقیقه",
    "?": "بدون مرز",
}


def _hold(bucket: str, holds: dict[str, list[float]], reasons: dict[str, list[str]]) -> str:
    hs = holds.get(bucket) or []
    rs = reasons.get(bucket) or []
    if not hs:
        return "— | —"
    med = sorted(hs)[len(hs) // 2]
    top = max(set(rs), key=rs.count) if rs else "?"
    return f"{med:.0f} | `{top}`"


def _stats(pnls: list[float]) -> str:
    if not pnls:
        return "| 0 | — | 0.00$ | 0.00$ | 0.00$ |"
    wins = sum(1 for p in pnls if p > 0)
    ordered = sorted(pnls)
    net = sum(pnls) + 0.0
    return (
        f"| {len(pnls)} | {100.0 * wins / len(pnls):.1f}% | {net:+.2f}$ "
        f"| {net - ordered[-1]:+.2f}$ | {net - sum(ordered[-3:]):+.2f}$ |"
    )


def _day_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def _table(title: str, buckets: dict[str, list[float]], short: bool = False) -> None:
    print(f"\n{title}\n")
    if short:
        print("| ناحیه | معامله | وین‌ریت | سود خالص | بدون ۳ برد بزرگ |")
        print("|---|---|---|---|---|")
        for name in ORDER:
            pnls = buckets[name]
            if not pnls:
                print(f"| {FA[name]} | 0 | — | 0.00$ | 0.00$ |")
                continue
            wins = sum(1 for x in pnls if x > 0)
            ordered = sorted(pnls)
            net = sum(pnls) + 0.0
            print(f"| {FA[name]} | {len(pnls)} | {100.0 * wins / len(pnls):.1f}% | {net:+.2f}$ "
                  f"| {net - sum(ordered[-3:]):+.2f}$ |")
        return
    print("| ناحیه | معامله | وین‌ریت | سود خالص | بدون بهترین | بدون ۳ برد بزرگ | نگه‌داری (دقیقه) | دلیل بستن |")
    print("|---|---|---|---|---|---|---|---|")
    for name in ORDER:
        print(f"| {FA[name]} {_stats(buckets[name])} {_hold(name, holds, reasons)}")
    edges = buckets["first15"] + buckets["last15"]
    widened = buckets["first60"] + buckets["last60"]
    print(f"| **لبه‌ها (۱۵ دقیقهٔ اول+آخر)** {_stats(edges)} — | — |")
    print(f"| **لبه‌ها (ساعت اول+آخر)** {_stats(widened)} — | — |")


def _arm(path: Path, logs_dir: Path, bounds_cache: dict[str, dict[str, tuple[int, int]]],
         split: str = "") -> None:
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data if isinstance(data, list) else [data]
    for result in rows:
        if not isinstance(result, dict):
            continue
        symbol = str(result.get("symbol") or "?")
        if symbol not in bounds_cache:
            bounds_cache[symbol] = _session_bounds(logs_dir, symbol)
        bounds = bounds_cache[symbol]
        buckets: dict[str, list[float]] = {name: [] for name in ORDER}
        holds: dict[str, list[float]] = {name: [] for name in ORDER}
        reasons: dict[str, list[str]] = {name: [] for name in ORDER}
        for wave in result.get("waves") or []:
            opened = wave.get("opened_at") or wave.get("closed_at") or 0.0
            try:
                opened = float(opened)
            except (TypeError, ValueError):
                opened = 0.0
            key = _bucket(opened, bounds)
            if key in buckets:
                buckets[key].append(float(wave.get("net_pnl_usd") or 0.0))
                try:
                    holds[key].append(float(wave.get("hold_seconds") or 0.0) / 60.0)
                except (TypeError, ValueError):
                    holds[key].append(0.0)
                reasons[key].append(str(wave.get("exit_reason") or "?"))

        total = sum(len(v) for v in buckets.values())
        if split:
            early: dict[str, list[float]] = {name: [] for name in ORDER}
            late: dict[str, list[float]] = {name: [] for name in ORDER}
            for wave in result.get("waves") or []:
                opened = wave.get("opened_at") or wave.get("closed_at") or 0.0
                try:
                    opened = float(opened)
                except (TypeError, ValueError):
                    opened = 0.0
                key = _bucket(opened, bounds)
                if key not in early:
                    continue
                target = early if _day_of(opened) < split else late
                target[key].append(float(wave.get("net_pnl_usd") or 0.0))
            n_e = sum(len(v) for v in early.values())
            n_l = sum(len(v) for v in late.values())
            print(f"\n**{symbol} — {path.name} · دورهٔ اول تا {split} ({n_e} معامله)**")
            _table("دورهٔ اول:", early, short=True)
            print(f"\n**{symbol} — {path.name} · دورهٔ دوم از {split} ({n_l} معامله)**")
            _table("دورهٔ دوم:", late, short=True)
            continue
        print(f"\n**{symbol} — {path.name} ({total} معامله):**\n")
        print("| ناحیه | معامله | وین‌ریت | سود خالص | بدون بهترین | بدون ۳ برد بزرگ | نگه‌داری (دقیقه) | دلیل بستن |")
        print("|---|---|---|---|---|---|---|---|")
        for name in ORDER:
            print(f"| {FA[name]} {_stats(buckets[name])} {_hold(name, holds, reasons)} |")
        edges = buckets["first15"] + buckets["last15"]
        widened = buckets["first60"] + buckets["last60"]
        print(f"| **لبه‌ها (۱۵ دقیقهٔ اول+آخر)** {_stats(edges)}")
        print(f"| **لبه‌ها (ساعت اول+آخر)** {_stats(widened)}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="data_ticks")
    p.add_argument("--json", action="append", required=True, metavar="PATH")
    p.add_argument("--split", default="",
                   help="also print the buckets per period, split on this UTC date")
    args = p.parse_args(argv)

    logs_dir = Path(args.logs_dir).expanduser()
    cache: dict[str, dict[str, tuple[int, int]]] = {}
    for name in args.json:
        path = Path(name).expanduser()
        if not path.exists():
            print(f"missing: {path}")
            continue
        _arm(path, logs_dir, cache, args.split)
    print(
        "\n> مرز سشن از خود تیک‌ها تشخیص داده می‌شود، نه از ساعت روی ساعت. "
        "«بدون ۳ برد بزرگ» روی این خانه‌ها سخت‌گیرانه است چون هر خانه معاملهٔ کمی دارد.\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
