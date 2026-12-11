#!/usr/bin/env python3
"""Does one symbol's move predict another's? The only place direction can come from.

§۵٫۶ measured the core problem: after any tick the price continues 49.4–49.9% of the
time, at every horizon. A symbol's own past carries no direction, so no entry rule built
on its own candles can beat the spread -- which is exactly what eleven configurations of
the M5 engine proved on three symbols.

That leaves one honest source of direction: another instrument. If NAS100 moves and
MICRON follows a minute later, the leader's move is information the follower's price has
not priced yet. This script measures that directly, and in the only unit that matters:
spread.

For every ordered pair (leader -> follower) and every lag in minutes it prints

  corr   correlation of the leader's 1-minute return with the follower's return over
         the next `lag` minutes,
  hit    how often the follower moves in the leader's direction,
  edge   the money a follower trade would have made by following the leader, in units
         of the follower's own spread. Below ~1 spread per trade, the spread eats it.

`--split` repeats everything for the two halves, because a lag that only exists in one
half is a coincidence with a story attached.

Usage:
    python3 scripts/lead_lag.py --logs-dir data_ticks \
        --symbols "NAS100_i" "MICRON TECH CFD_i" --split 2026-09-01
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import statistics
from collections import defaultdict
from itertools import permutations
from pathlib import Path

LAGS = (0, 1, 2, 3, 5, 10)


def _safe_symbol(symbol: str) -> str:
    return "".join(ch if (ch.isalnum() or ch in ("_", "-")) else "_" for ch in symbol)


def _files(logs_dir: Path, symbol: str) -> list[str]:
    token = _safe_symbol(symbol)
    out: set[str] = set()
    for pattern in (f"*{token}_*.jsonl", f"*{token}_*.jsonl.gz"):
        out |= set(glob.glob(str(logs_dir / pattern)))
        out |= set(glob.glob(str(logs_dir / "**" / pattern), recursive=True))
    return sorted(f for f in out if not f.endswith(".done"))


def _minutes(logs_dir: Path, symbol: str) -> tuple[dict[int, float], float]:
    """Close of every M1 bar (last mid seen) and the median spread."""
    closes: dict[int, float] = {}
    spreads: list[float] = []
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
                        bid = float(row["bid"])
                        ask = float(row["ask"])
                    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if ts <= 0 or bid <= 0 or ask < bid:
                        continue
                    closes[int(ts // 60)] = 0.5 * (bid + ask)
                    spreads.append(ask - bid)
        except OSError:
            continue
    return closes, (statistics.median(spreads) if spreads else 0.0)


def _pair(lead: dict[int, float], follow: dict[int, float], lag: int
          ) -> tuple[float, float, float, float, int] | None:
    """corr, hit%, edge-in-spreads for: leader's 1m move -> follower's next `lag` minutes."""
    xs: list[float] = []
    ys: list[float] = []
    for t in set(lead) & set(follow):
        # both legs must be contiguous: a weekend gap is not a move
        if any((t - k) not in lead or (t - k) not in follow for k in range(0, 2)):
            continue
        if any((t + k) not in follow for k in range(1, lag + 1)) or t + lag not in lead:
            continue
        base, now = lead.get(t - 1), lead.get(t)
        if not base or not now:
            continue
        lead_ret = now / base - 1.0
        f0, f1 = follow.get(t), follow.get(t + lag)
        if not f0 or not f1:
            continue
        xs.append(lead_ret)
        ys.append(f1 / f0 - 1.0)
    n = len(xs)
    if n < 200:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sx = statistics.fmean([(x - mx) ** 2 for x in xs]) ** 0.5
    sy = statistics.fmean([(y - my) ** 2 for y in ys]) ** 0.5
    if sx <= 0 or sy <= 0:
        return None
    corr = statistics.fmean([(x - mx) * (y - my) for x, y in zip(xs, ys)]) / (sx * sy)
    follow_dir = statistics.fmean([y if x > 0 else -y for x, y in zip(xs, ys)])
    follow_abs = statistics.fmean([abs(y) for y in ys])
    hit = 100.0 * sum(1 for x, y in zip(xs, ys) if (x > 0) == (y > 0)) / n
    return corr, hit, follow_dir, follow_abs, n


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="data_ticks")
    p.add_argument("--symbols", nargs="+", required=True)
    p.add_argument("--split", default="", help="also print both halves, split on this UTC date")
    args = p.parse_args(argv)

    logs_dir = Path(args.logs_dir).expanduser()
    data: dict[str, tuple[dict[int, float], float]] = {}
    for symbol in args.symbols:
        closes, spread = _minutes(logs_dir, symbol)
        if len(closes) < 5000:
            print(f"{symbol}: only {len(closes)} M1 bars -- skipped")
            continue
        data[symbol] = (closes, spread)
        print(f"{symbol}: {len(closes):,} M1 bars, median spread {spread:.4f}")
    if len(data) < 2:
        print("need at least two symbols")
        return 1

    blocks: list[tuple[str, dict[str, dict[int, float]]]] = [("کل", {s: d[0] for s, d in data.items()})]
    if args.split:
        early: dict[str, dict[int, float]] = {}
        late: dict[str, dict[int, float]] = {}
        stamp = args.split
        for symbol, (closes, _sp) in data.items():
            early[symbol] = {m: v for m, v in closes.items() if _day(m) < stamp}
            late[symbol] = {m: v for m, v in closes.items() if _day(m) >= stamp}
        blocks.append((f"دورهٔ اول (تا {stamp})", early))
        blocks.append((f"دورهٔ دوم (از {stamp})", late))

    for title, series in blocks:
        print(f"\n**{title} — جهتِ یک نماد روی نماد دیگر (واحد: اسپرد خودِ نمادِ پیرو)**\n")
        print("| رهبر → پیرو | فاصله (دقیقه) | همبستگی | برد جهت (٪) | حرکت پیرو (اسپرد) "
              "| سود جهت‌دار (اسپرد) | نمونه |")
        print("|---|---|---|---|---|---|---|")
        rows = []
        for a, b in permutations(series, 2):
            if a == b:
                continue
            spread_b = data[b][1]
            closes_b = series[b]
            price_med = statistics.median(list(closes_b.values())) or 1.0
            spread_frac = spread_b / price_med
            for lag in LAGS:
                got = _pair(series[a], closes_b, lag)
                if not got:
                    continue
                corr, hit, edge, move, n = got
                rows.append((abs(corr), a, b, lag, corr, hit, edge, move, n, spread_frac))
        rows.sort(reverse=True)
        for _a, a, b, lag, corr, hit, edge, move, n, spread_frac in rows:
            in_spreads = edge / spread_frac if spread_frac > 0 else 0.0
            moved = move / spread_frac if spread_frac > 0 else 0.0
            flag = " 🚩" if in_spreads > 1.0 else ""
            print(f"| `{a}` → `{b}` | {lag} | {corr:+.3f} | {hit:.1f} | {moved:.2f} | "
                  f"{in_spreads:+.2f}{flag} | {n:,} |")

    print(
        "\n> «سود هر معامله (اسپرد)» یعنی اگر نماد پیرو را **در جهت حرکت رهبر** بخریم و به "
        "اندازهٔ همان فاصله نگه داریم، چقدر سود می‌شد — تقسیم بر اسپرد متوسط پیرو. "
        "زیر ۱٫۰ اسپرد، هزینه معامله را می‌خورد و علامت 🚩 از ۱٫۰ به بالا."
    )
    return 0


def _day(minute: int) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(minute * 60, tz=timezone.utc).strftime("%Y-%m-%d")


if __name__ == "__main__":
    raise SystemExit(main())
