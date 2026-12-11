#!/usr/bin/env python3
"""Test direction at the DAILY horizon -- the one horizon nobody measured yet.

Everything this repo measured is 1 to 30 minutes (§۵٫۶): after any tick the price
continues 49.4–49.9% of the time, and the index-to-constituent lead-lag is flat
(`lead_lag.py`: |corr| ≤ 0.03, edge ≤ 0.06 spread). That is a statement about minutes,
not about days. Trend and cross-asset effects are documented at *daily* horizons, and
they have never been tested here -- because ticks were the only data we had.

Daily candles are cheap: `get_chart_history` returns up to 5000 D1 bars, so two decades
of one symbol without a single tick download.

For every symbol and every lookback k it prints

  hit   how often the next day went the same way as the last k days,
  edge  the money that "long if up over k days, short if down" made per trade, in
        units of that symbol's own spread -- below ~1 spread, the cost eats it,
  t     the t-statistic of that per-trade edge (|t| < 2 is noise at this sample size).

`--split` repeats it for the two halves, because a momentum number that only exists in
one half is a curve fit with a story.

    PYTHONPATH=src python3 scripts/daily_edge.py --symbols XAUUSD_i US500_i NAS100_i \\
        "MICRON TECH CFD_i" --split 2026-06-01
    PYTHONPATH=src python3 scripts/daily_edge.py --self-test     # no bridge needed
"""

from __future__ import annotations

import argparse
import math
import random
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from _bridge_env import resolve_url, token_with_source  # noqa: E402

LOOKBACKS = (1, 5, 20, 60)


def _stats(signal: list[int], closes: list[float], k: int, horizon: int = 1
           ) -> tuple[int, float, float, float] | None:
    """Trade `horizon` days in the direction of the last k days. Returns n, hit%, edge, t."""
    deltas: list[float] = []
    for i in range(k, len(closes) - horizon):
        base = closes[i - k]
        if not base:
            continue
        side = 1 if closes[i] > base else -1
        deltas.append(side * (closes[i + horizon] - closes[i]))
    n = len(deltas)
    if n < 30:
        return None
    wins = sum(1 for d in deltas if d > 0)
    mean = statistics.fmean(deltas)
    sd = statistics.stdev(deltas) if n > 1 else 0.0
    t = mean / (sd / math.sqrt(n)) if sd > 0 else 0.0
    return n, 100.0 * wins / n, mean, t


def _rows(closes: list[float], cost: float) -> list[tuple[int, int, float, float, float]]:
    out = []
    for k in LOOKBACKS:
        got = _stats([], closes, k)
        if not got:
            continue
        n, hit, edge, t = got
        out.append((k, n, hit, edge / cost if cost > 0 else 0.0, t))
    return out


def _table(title: str, closes: list[float], cost: float) -> None:
    rows = _rows(closes, cost)
    print(f"\n**{title}**\n")
    if not rows:
        print("_داده کافی نیست_\n")
        return
    print("| نگاه به عقب | معامله | برد جهت (٪) | سود هر معامله (اسپرد) | t |")
    print("|---|---|---|---|---|")
    for k, n, hit, edge, t in rows:
        flag = " 🚩" if abs(edge) >= 1.0 and abs(t) >= 2.0 else ""
        print(f"| {k} روز | {n:,} | {hit:.1f} | {edge:+.2f}{flag} | {t:+.2f} |")


def _self_test() -> int:
    """The maths has to find a planted trend and find nothing in a random walk."""
    rng = random.Random(11)
    trending = [100.0]
    for _ in range(400):
        trending.append(trending[-1] * (1 + rng.gauss(0.0015, 0.004)))
    random_walk = [100.0]
    for _ in range(400):
        random_walk.append(random_walk[-1] * (1 + rng.gauss(0.0, 0.01)))
    cost = 0.5
    print("\nplanted drift (should be strongly positive at short lookbacks)")
    _table("آزمون ساختگی — روند کاشته‌شده", trending, cost)
    print("\nrandom walk (should hover around zero)")
    _table("آزمون ساختگی — گشت تصادفی", random_walk, cost)
    trend_rows = {k: (edge, t) for k, _n, _h, edge, t in _rows(trending, cost)}
    walk_rows = {k: (edge, t) for k, _n, _h, edge, t in _rows(random_walk, cost)}
    trend_ok = trend_rows.get(5, (0.0, 0.0))[1] >= 2.0
    walk_ok = all(abs(t) < 2.0 for _e, t in walk_rows.values())
    print(f"\nself-test: trend t>=2 at 5d {'ok' if trend_ok else 'FAILED'} · "
          f"random walk |t|<2 {'ok' if walk_ok else 'FAILED'}\n")
    return 0 if (trend_ok and walk_ok) else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+", default=[])
    p.add_argument("--timeframe", default="D1")
    p.add_argument("--count", type=int, default=3000, help="bars to ask for (max 5000)")
    p.add_argument("--split", default="", help="also print both halves, split on this UTC date")
    p.add_argument("--url", default="")
    p.add_argument("--token", default="")
    p.add_argument("--self-test", action="store_true", help="check the maths, no bridge needed")
    args = p.parse_args(argv)

    if args.self_test:
        return _self_test()
    if not args.symbols:
        p.error("--symbols is required unless --self-test")

    from trade_mcp.bridge.native import NativeBridge  # imported late so --self-test needs no bridge

    token, source = token_with_source(args.token)
    if not token:
        print("no API key found. Copy it from the terminal (Tools > Options > MCP) and save it "
              "once:\n"
              "  mkdir -p ~/.config/trade-mcp && printf '%s' '<KEY>' > ~/.config/trade-mcp/mcp_token\n"
              "or pass --token <KEY>. Only printable ASCII is accepted: the key travels in an "
              "HTTP header, so a pasted sentence fails with a latin-1 error.")
        return 2
    print(f"[i] key from {source}")
    bridge = NativeBridge(url=resolve_url(args.url), token=token, timeout=60.0)

    for symbol in args.symbols:
        try:
            bars = bridge.request("rates", symbol=symbol, timeframe=args.timeframe, count=args.count)
        except Exception as exc:                                  # noqa: BLE001
            print(f"\n{symbol}: {exc}")
            continue
        rates = bars.get("rates") if isinstance(bars, dict) else None
        if not rates:
            print(f"\n{symbol}: no bars")
            continue
        info = {}
        try:
            info = bridge.request("symbol_info", symbol=symbol) or {}
        except Exception:                                         # noqa: BLE001
            pass
        point = float(info.get("point") or 0.0)
        spread_points = float(info.get("spread") or 0.0)
        cost = point * spread_points
        stamps = [_day(bar.get("time_utc") or bar.get("time") or 0.0) for bar in rates]
        closes = [float(bar.get("close") or 0.0) for bar in rates]
        pairs = [(s, c) for s, c in zip(stamps, closes) if s and c > 0]
        stamps = [s for s, _ in pairs]
        closes = [c for _, c in pairs]
        print(f"\n## {symbol} — {len(closes)} کندل {args.timeframe} "
              f"({stamps[0]} .. {stamps[-1]}) · هزینه {cost:.4f}")
        _table(f"{symbol} — کل", closes, cost)
        if args.split:
            early = [c for s, c in zip(stamps, closes) if s < args.split]
            late = [c for s, c in zip(stamps, closes) if s >= args.split]
            _table(f"{symbol} — دورهٔ اول (تا {args.split})", early, cost)
            _table(f"{symbol} — دورهٔ دوم (از {args.split})", late, cost)

    print("\n> «سود هر معامله (اسپرد)» = میانگین سود هر معامله تقسیم بر اسپرد همان نماد. "
          "قاعدهٔ قبولی: |سود| ≥ ۱ اسپرد **و** |t| ≥ ۲ **و** همان علامت در هر دو دوره.\n")
    return 0


def _day(value: object) -> str:
    try:
        ts = float(value)                                     # type: ignore[arg-type]
    except (TypeError, ValueError):
        return ""
    if ts > 1e11:
        ts /= 1000.0
    if ts <= 0:
        return ""
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


if __name__ == "__main__":
    raise SystemExit(main())
