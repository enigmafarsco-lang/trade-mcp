#!/usr/bin/env python3
"""Cross-sectional momentum: rank many symbols, buy the strong ones, sell the weak ones.

`daily_edge.py` tested time-series momentum -- one symbol against its own past -- and found
nothing that survives the rule: every lookback had |t| < 1.5, and a 60-day window on 11
years of gold leaves at most ~50 non-overlapping trades. That is not a coding problem; a
single symbol simply does not have enough independent history to establish a 3-month trend.

The documented momentum effect is **cross-sectional**, not time-series: on a given day you
rank a universe and hold the winners against the losers. That uses every day as a separate
observation of the *ranking*, not of one price path, and it is the version that has
survived decades of out-of-sample testing.

So this script pulls daily closes for a universe, and at every rebalance it

  1. measures each symbol's return over `--lookback` days,
  2. goes long the top slice and short the bottom slice (`--long-only` to skip the shorts),
  3. holds for `--hold` days and books the move as a multiple of that symbol's own spread.

Per-position edge in spreads is the unit that matters: the symbols have wildly different
spreads (gold 0.41, NAS100 1.50), so a dollar average would just measure which symbol is
noisiest.

    PYTHONPATH=src python3 scripts/xsec_momentum.py --universe fx --lookback 60 --hold 21
    PYTHONPATH=src python3 scripts/xsec_momentum.py --symbols XAUUSD_i XAGUSD_i COPPER_i \
        US500_i NAS100_i EURUSD_i USDJPY_i --lookback 60 --hold 21 --split 2023-01-01
    PYTHONPATH=src python3 scripts/xsec_momentum.py --self-test     # no bridge needed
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

# Universes that share a trading calendar closely enough to rank against each other.
UNIVERSES: dict[str, list[str]] = {
    "fx": ["EURUSD_i", "GBPUSD_i", "USDJPY_i", "AUDUSD_i", "USDCHF_i", "USDCAD_i",
           "NZDUSD_i", "EURGBP_i", "EURJPY_i", "GBPJPY_i"],
    "metals": ["XAUUSD_i", "XAGUSD_i", "XAUEUR_i", "XAUGBP_i", "XAGUSD_i", "COPPER_i"],
    "index": ["US500_i", "NAS100_i", "DJIUSD_i", "GER40_i", "UK100_i", "EU50_i", "JP225_i"],
    "energy": ["CRUDEF7_i", "USOUSD", "BRENT_i", "USAHO_i"],
    "mixed": ["XAUUSD_i", "XAGUSD_i", "US500_i", "NAS100_i", "EURUSD_i", "USDJPY_i",
              "GBPUSD_i", "AUDUSD_i"],
}


def _per_rebalance(positions: list[tuple[str, float]]) -> list[float]:
    """One number per rebalance date: the average edge of the positions opened that day.

    Positions opened on the same day are not independent observations -- they share the
    day, the regime and, in a correlated universe like FX, most of the move. Counting 188
    positions as 188 samples overstates the evidence; the number of rebalances is the real
    sample size.
    """
    by_day: dict[str, list[float]] = {}
    for day, edge in positions:
        by_day.setdefault(day, []).append(edge)
    return [statistics.fmean(v) for _d, v in sorted(by_day.items())]


def _stats(edges: list[float]) -> tuple[int, float, float, float] | None:
    n = len(edges)
    if n < 20:
        return None
    wins = sum(1 for e in edges if e > 0)
    mean = statistics.fmean(edges)
    sd = statistics.stdev(edges) if n > 1 else 0.0
    t = mean / (sd / math.sqrt(n)) if sd > 0 else 0.0
    return n, 100.0 * wins / n, mean, t


def _backtest(closes_by_day: dict[str, dict[str, float]], costs: dict[str, float],
              lookback: int, hold: int, slice_frac: float, long_only: bool,
              rng: random.Random | None = None) -> list[tuple[str, float]]:
    """Return (date, edge-in-spreads) per position booked."""
    days = sorted({d for series in closes_by_day.values() for d in series})
    if len(days) < lookback + hold + 2:
        return []
    out: list[tuple[str, float]] = []
    for i in range(lookback, len(days) - hold, hold):
        day, exit_day = days[i], days[i + hold]
        base_day = days[i - lookback]
        scored: list[tuple[float, str]] = []
        for symbol, series in closes_by_day.items():
            base, now, later = series.get(base_day), series.get(day), series.get(exit_day)
            cost = costs.get(symbol, 0.0)
            if not base or not now or not later or cost <= 0:
                continue
            scored.append((now / base - 1.0, symbol))
        if len(scored) < 6:
            continue
        scored.sort()
        take = max(1, int(len(scored) * slice_frac))
        if rng is None:
            picks = [(s, 1) for _r, s in scored[-take:]]
            if not long_only:
                picks += [(s, -1) for _r, s in scored[:take]]
        else:
            # Same count, same sides, same days -- only the *choice* is throwaway. In a
            # market that drifts upward, random picks make money too; that is the baseline
            # the ranking has to beat.
            names = [s for _r, s in scored]
            rng.shuffle(names)
            picks = [(s, 1) for s in names[:take]]
            if not long_only:
                picks += [(s, -1) for s in names[take:2 * take]]
        for symbol, side in picks:
            now, later = closes_by_day[symbol].get(day), closes_by_day[symbol].get(exit_day)
            if not now or not later:
                continue
            out.append((day, side * (later - now) / costs[symbol]))
    return out


def _permutation_p(closes_by_day: dict[str, dict[str, float]], costs: dict[str, float],
                   lookback: int, hold: int, slice_frac: float, long_only: bool,
                   trials: int, seed: int = 13) -> dict[str, float] | None:
    """Real ranking versus random picks, both measured per rebalance."""
    real = _stats(_per_rebalance(_backtest(closes_by_day, costs, lookback, hold,
                                           slice_frac, long_only)))
    if not real:
        return None
    rng = random.Random(seed)
    null: list[float] = []
    for _ in range(trials):
        got = _stats(_per_rebalance(_backtest(closes_by_day, costs, lookback, hold,
                                              slice_frac, long_only, rng=rng)))
        if got:
            null.append(got[3])
    if len(null) < 20:
        return None
    null.sort()
    beaten = sum(1 for t in null if abs(t) >= abs(real[3]))
    return {"t": real[3], "median": statistics.median(null),
            "p95": null[int(0.95 * (len(null) - 1))],
            "p": (1 + beaten) / (1 + len(null)), "trials": len(null)}


def _self_test() -> int:
    """A universe with persistent drift must pay; random walks must not, across seeds.

    One seed is not a test: with ~190 positions a t of 2.5 turns up by chance in a random
    universe about one time in twenty, which is exactly why passing needs t >= 2 AND the
    same sign in both halves AND at least one spread of edge.
    """
    days = sorted({f"2020-{m:02d}-{d:02d}" for m in range(1, 13) for d in range(1, 29)})

    def build(seed: int, persistent: bool) -> tuple[dict[str, dict[str, float]], dict[str, float]]:
        rng = random.Random(seed)
        universe: dict[str, dict[str, float]] = {}
        costs: dict[str, float] = {}
        for n in range(12):
            drift = (n - 6) * 0.0004 if persistent else 0.0
            price = 100.0 + n
            series: dict[str, float] = {}
            for day in days:
                price *= 1 + drift + rng.gauss(0, 0.004)
                series[day] = price
            universe[f"SYM{n}"] = series
            costs[f"SYM{n}"] = price * 0.0002
        return universe, costs

    def run(seed: int, persistent: bool) -> tuple[int, float, float, float]:
        book, costs = build(seed, persistent)
        edges = [e for _d, e in _backtest(book, costs, 20, 10, 0.25, False)]
        got = _stats(edges)
        return got or (0, 0.0, 0.0, 0.0)

    print("\n**آزمون ساختگی — ۵ بذر مختلف**\n")
    print("| جهان | t هر بذر | سود هر موقعیت (اسپرد) |")
    print("|---|---|---|")
    trend_t, walk_t = [], []
    for seed in range(5):
        n, _hit, mean, t = run(seed, True)
        trend_t.append(t)
        print(f"| روند پایدار (بذر {seed}) | {t:+.2f} | {mean:+.2f} |")
    for seed in range(5):
        n, _hit, mean, t = run(seed, False)
        walk_t.append(t)
        print(f"| گشت تصادفی (بذر {seed}) | {t:+.2f} | {mean:+.2f} |")

    trend_ok = all(t >= 5.0 for t in trend_t)
    walk_ok = statistics.fmean([abs(t) for t in walk_t]) < 1.5 and all(abs(t) < 2.5 for t in walk_t)
    print(f"\nself-test: trend t>=5 on every seed {'ok' if trend_ok else 'FAILED'} · "
          f"random |t| mean<1.5 and max<2.5 {'ok' if walk_ok else 'FAILED'}\n")
    return 0 if (trend_ok and walk_ok) else 1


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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+", default=[])
    p.add_argument("--universe", choices=sorted(UNIVERSES), default="")
    p.add_argument("--lookback", type=int, default=60)
    p.add_argument("--hold", type=int, default=21)
    p.add_argument("--slice", type=float, default=0.25, help="fraction of the universe per side")
    p.add_argument("--long-only", action="store_true")
    p.add_argument("--count", type=int, default=3000)
    p.add_argument("--split", default="auto",
                   help="date to cut the two halves; 'auto' = the median rebalance date")
    p.add_argument("--url", default="")
    p.add_argument("--token", default="")
    p.add_argument("--permute", type=int, default=0,
                   help="trials comparing the ranking against random picks, e.g. 200")
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args(argv)

    if args.self_test:
        return _self_test()

    symbols = list(args.symbols) or (UNIVERSES[args.universe] if args.universe else [])
    symbols = list(dict.fromkeys(symbols))
    if len(symbols) < 6:
        p.error("give --symbols (at least 6) or --universe")

    from trade_mcp.bridge.native import NativeBridge

    token, source = token_with_source(args.token, allow_prompt=True)
    if not token:
        print("no API key: run in a terminal to paste it, or save it in ~/.config/trade-mcp/mcp_token")
        return 2
    print(f"[i] key from {source}")
    bridge = NativeBridge(url=resolve_url(args.url), token=token, timeout=60.0)

    closes_by_day: dict[str, dict[str, float]] = {}
    costs: dict[str, float] = {}
    for symbol in symbols:
        try:
            answer = bridge.request("rates", symbol=symbol, timeframe="D1", count=args.count)
        except Exception as exc:                              # noqa: BLE001
            print(f"[!] {symbol}: {exc}")
            continue
        rates = (answer or {}).get("rates") or []
        series: dict[str, float] = {}
        for bar in rates:
            day = _day(bar.get("time_utc") or bar.get("time") or 0.0)
            close = float(bar.get("close") or 0.0)
            if day and close > 0:
                series[day] = close
        if len(series) < args.lookback + args.hold + 10:
            print(f"[!] {symbol}: {len(series)} bars -- skipped")
            continue
        info = {}
        try:
            info = bridge.request("symbol_info", symbol=symbol) or {}
        except Exception:                                     # noqa: BLE001
            pass
        cost = float(info.get("point") or 0.0) * float(info.get("spread") or 0.0)
        if cost <= 0:
            cost = statistics.median(series.values()) * 0.0002   # fallback: 2 bp
        closes_by_day[symbol] = series
        costs[symbol] = cost
        print(f"[i] {symbol}: {len(series):,} bars · cost {cost:.5f}")

    if len(closes_by_day) < 6:
        print("not enough symbols with history")
        return 1

    print(f"\n## {len(closes_by_day)} نماد · نگاه {args.lookback} روز · نگهداری {args.hold} روز "
          f"· {'فقط خرید' if args.long_only else 'خرید و فروش'}\n")
    positions = _backtest(closes_by_day, costs, args.lookback, args.hold, args.slice, args.long_only)
    if not positions:
        print("no positions booked -- the universe has no common history long enough")
        return 1
    days_booked = sorted({d for d, _e in positions})
    split = args.split
    if split == "auto" or (not split and False):
        split = days_booked[len(days_booked) // 2]
    print(f"positions from {days_booked[0]} to {days_booked[-1]} · "
          f"{len(days_booked)} rebalances")
    blocks: list[tuple[str, list[tuple[str, float]]]] = [("کل", positions)]
    if split:
        blocks.append((f"دورهٔ اول (تا {split})",
                       [p for p in positions if p[0] < split]))
        blocks.append((f"دورهٔ دوم (از {split})",
                       [p for p in positions if p[0] >= split]))
    print("\n| دوره | موقعیت | برد (٪) | سود هر موقعیت (اسپرد) | t موقعیت | "
          "**t هر بازتوازن** | بازتوازن |")
    print("|---|---|---|---|---|---|---|")
    for title, rows in blocks:
        edges = [e for _d, e in rows]
        got = _stats(edges)
        per = _stats(_per_rebalance(rows))
        if not got:
            print(f"| {title} | {len(edges)} | — | — | — | — | — |")
            continue
        n, hit, mean, t = got
        flag = " 🚩" if mean >= 1.0 and per is not None and per[3] >= 2.0 else ""
        per_txt = f"{per[3]:+.2f}" if per else "—"
        per_n = f"{per[0]:,}" if per else "—"
        print(f"| {title} | {n:,} | {hit:.1f} | {mean:+.2f}{flag} | {t:+.2f} | "
              f"**{per_txt}** | {per_n} |")
    if args.permute:
        got = _permutation_p(closes_by_day, costs, args.lookback, args.hold, args.slice,
                             args.long_only, args.permute)
        print(f"\n**آزمون جای‌گشت: رتبه‌بندی واقعی در برابر انتخاب تصادفی ({args.permute} بار)**\n")
        if not got:
            print("_داده کافی نیست_\n")
        else:
            verdict = "**رتبه‌بندی بهتر از تصادف**" if got["p"] < 0.05 else "داخل نوسان تصادف"
            print("| t واقعی (هر بازتوازن) | میانهٔ تصادفی | صدک ۹۵ | p | حکم |")
            print("|---|---|---|---|---|")
            print(f"| {got['t']:+.2f} | {got['median']:+.2f} | {got['p95']:+.2f} "
                  f"| {got['p']:.3f} | {verdict} |")

    print("\n> سود هر موقعیت بر حسب اسپرد همان نماد است، تا نماد پراسپردتر نتیجه را نبرد. "
          "قاعدهٔ قبولی: |سود| ≥ ۱ اسپرد **و** |t| ≥ ۲ **و** همان علامت در هر دو دوره.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
