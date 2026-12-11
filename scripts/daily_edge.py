#!/usr/bin/env python3
"""Test direction at the DAILY horizon -- the one horizon nobody measured yet.

Everything else in this repo measured minutes: after any tick the price continues
49.4–49.9% of the time (§۵٫۶), and the index-to-constituent lead-lag is flat
(`lead_lag.py`: |corr| ≤ 0.03, edge ≤ 0.06 spread). Those are statements about minutes.

Daily candles are cheap (`get_chart_history` returns up to 5000 D1 bars), so a decade of
history costs one call and no tick download. This measures two things on that history:

  * own momentum -- long if the last k days were up, short if down;
  * a leader's momentum -- long the follower when *another* symbol rose over k days
    (`--leader`, `--invert` for the inverse relation, e.g. the dollar against gold).

For every lookback k it prints hit%, the money per trade in units of the follower's own
spread, the same number as a percentage of price, and the t-statistic.

Three warnings that make the numbers honest:

  * overlapping windows (`k`-day holds sampled every day) reuse the same move 60 times,
    so the t-statistic is optimistic. `--non-overlap` steps a full k between trades and
    shows what the data can actually support; with 11 years of gold and k=60 that is
    about 50 trades, and nothing below a huge effect can reach |t| = 2.
  * a result that only exists in one half is a curve fit; `--split` prints both.
  * passing needs |edge| ≥ 1 spread AND |t| ≥ 2 AND the same sign in both halves.

    PYTHONPATH=src python3 scripts/daily_edge.py --symbols XAUUSD_i US500_i --split 2025-06-01
    PYTHONPATH=src python3 scripts/daily_edge.py --symbols XAUUSD_i --leader USDInd_i --invert
    PYTHONPATH=src python3 scripts/daily_edge.py --self-test        # no bridge needed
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

DEFAULT_LOOKBACKS = (1, 5, 20, 60)


def _edge_stats(signals: list[int], closes: list[float], stride: int, horizon: int
                ) -> tuple[int, float, float, float] | None:
    """n, hit%, mean edge in price, t -- trading `horizon` days in the signal's direction."""
    deltas: list[float] = []
    i = 0
    while i < len(signals):
        if i + horizon >= len(closes):
            break
        side = signals[i]
        if side:
            deltas.append(side * (closes[i + horizon] - closes[i]))
        i += max(1, stride)
    n = len(deltas)
    if n < 20:
        return None
    wins = sum(1 for d in deltas if d > 0)
    mean = statistics.fmean(deltas)
    sd = statistics.stdev(deltas) if n > 1 else 0.0
    t = mean / (sd / math.sqrt(n)) if sd > 0 else 0.0
    return n, 100.0 * wins / n, mean, t


def _signals(closes: list[float], k: int, skip: int = 0) -> list[int]:
    """+1 if the price k days ago (skipping the last `skip`) was below today's."""
    out: list[int] = []
    for i in range(len(closes)):
        if i - k < 0:
            out.append(0)
            continue
        past = closes[i - k]
        base = closes[i - skip] if skip else closes[i]
        out.append(0 if not past or past == base else (1 if base > past else -1))
    return out


def _leader_series(leader_by_day: dict[str, float], days: list[str]) -> tuple[list[float], list[int]]:
    seq: list[float] = []
    idx: list[int] = []
    for n, day in enumerate(days):
        value = leader_by_day.get(day)
        if value:
            seq.append(value)
            idx.append(n)
    return seq, idx


def _leader_signals(leader_by_day: dict[str, float], days: list[str], k: int, skip: int,
                    invert: bool, seq: list[float] | None = None,
                    idx: list[int] | None = None) -> list[int]:
    """The leader's own k-day move, in time order, mapped onto the follower's days."""
    if seq is None or idx is None:
        seq, idx = _leader_series(leader_by_day, days)
    out = [0] * len(days)
    for pos, n in enumerate(idx):
        if pos - k < 0:
            continue
        past = seq[pos - k]
        base = seq[pos - skip] if skip else seq[pos]
        if not past or past == base:
            continue
        side = 1 if base > past else -1
        out[n] = -side if invert else side
    return out


def _table(title: str, signals: list[int], closes: list[float], cost: float, stride: int,
           lookbacks: tuple[int, ...], skip: int) -> list[tuple[int, int, float, float, float, float]]:
    print(f"\n**{title}**\n")
    ref = statistics.median(closes) if closes else 0.0
    rows: list[tuple[int, int, float, float, float, float]] = []
    for k in lookbacks:
        sig = signals if signals is not None else _signals(closes, k, skip)
        got = _edge_stats(sig, closes, stride, 1)
        if not got:
            continue
        n, hit, edge, t = got
        rows.append((k, n, hit, edge / cost if cost > 0 else 0.0,
                     100.0 * edge / ref if ref else 0.0, t))
    if not rows:
        print("_داده کافی نیست_\n")
        return rows
    print("| نگاه به عقب | معامله | برد جهت (٪) | سود هر معامله (اسپرد) | سود (٪ قیمت) | t |")
    print("|---|---|---|---|---|---|")
    for k, n, hit, edge_in_spreads, edge_pct, t in rows:
        flag = " 🚩" if abs(edge_in_spreads) >= 1.0 and abs(t) >= 2.0 else ""
        print(f"| {k} روز | {n:,} | {hit:.1f} | {edge_in_spreads:+.2f}{flag} "
              f"| {edge_pct:+.3f}٪ | {t:+.2f} |")
    return rows


def _permutation_p(leader_by_day: dict[str, float], days: list[str], closes: list[float],
                   k: int, skip: int, invert: bool, stride: int, horizon: int, trials: int,
                   seed: int = 11) -> dict[str, float] | None:
    """How often does a *misaligned* leader do as well as the real one?

    The null rotates the leader's own series by a random offset. Rotation keeps the leader's
    autocorrelation and keeps the follower's trend intact, so the null still earns whatever a
    rising market hands out -- it only destroys the day-to-day alignment between the two. If
    the real t sits inside that spread, the "edge" was the market, not the leader.
    """
    seq, idx = _leader_series(leader_by_day, days)
    if len(seq) < 4 * (k + horizon) + 20:
        return None
    real = _edge_stats(_leader_signals(leader_by_day, days, k, skip, invert, seq, idx),
                       closes, stride, horizon)
    if not real:
        return None
    rng = random.Random(seed)
    null: list[float] = []
    span = len(seq)
    for _ in range(trials):
        offset = rng.randint(1, span - 1)
        rotated = seq[-offset:] + seq[:-offset]
        got = _edge_stats(_leader_signals(leader_by_day, days, k, skip, invert, rotated, idx),
                          closes, stride, horizon)
        if got:
            null.append(got[3])
    if len(null) < 20:
        return None
    null.sort()
    beaten = sum(1 for t in null if abs(t) >= abs(real[3]))
    return {
        "t": real[3],
        "median": statistics.median(null),
        "p95": null[int(0.95 * (len(null) - 1))],
        "p": (1 + beaten) / (1 + len(null)),
        "trials": len(null),
    }


def _permutation_p_own(closes: list[float], k: int, skip: int, stride: int, horizon: int,
                       trials: int, seed: int = 17) -> dict[str, float] | None:
    """Same question without a leader: is the signal better aligned than a rotated copy of itself?

    The null rotates the signal over the tradable window (the k-day warm-up stays put, so both
    sides see the same number of trades). Rotation keeps the signal's own autocorrelation --
    a 20-day momentum rule is a run of identical signs, and a naive shuffle would destroy that
    and produce a null that is far too easy to beat.
    """
    sig = _signals(closes, k, skip)
    real = _edge_stats(sig, closes, stride, horizon)
    if not real:
        return None
    body = sig[k:]
    if len(body) < horizon + 30:
        return None
    rng = random.Random(seed)
    null: list[float] = []
    for _ in range(trials):
        offset = rng.randint(1, len(body) - 1)
        rotated = sig[:k] + body[-offset:] + body[:-offset]
        got = _edge_stats(rotated, closes, stride, horizon)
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
    """The maths has to find a planted trend and find nothing in a random walk."""
    rng = random.Random(11)
    trending = [100.0]
    for _ in range(1200):
        trending.append(trending[-1] * (1 + rng.gauss(0.0015, 0.004)))
    random_walk = [100.0]
    for _ in range(1200):
        random_walk.append(random_walk[-1] * (1 + rng.gauss(0.0, 0.01)))
    cost, stride, lookbacks = 0.5, 1, (1, 5, 20, 60)
    trend_rows = {r[0]: r for r in _table("آزمون ساختگی — روند کاشته‌شده", None, trending,
                                          cost, stride, lookbacks, 0)}
    walk_rows = {r[0]: r for r in _table("آزمون ساختگی — گشت تصادفی", None, random_walk,
                                         cost, stride, lookbacks, 0)}
    trend_ok = trend_rows.get(5, (0,) * 6)[5] >= 2.0
    walk_ok = all(abs(r[5]) < 2.0 for r in walk_rows.values())

    # A leader that IS tomorrow's follower must beat the rotated null; an unrelated leader
    # must not. Without this the permutation test could pass anything and prove nothing.
    days = [f"d{i:04d}" for i in range(1200)]
    follower = trending
    cheat = {d: follower[min(i + 5, len(follower) - 1)] for i, d in enumerate(days)}
    noise = {d: random_walk[i] for i, d in enumerate(days)}
    p_cheat = _permutation_p(cheat, days, follower, 5, 0, False, 1, 1, 120)
    p_noise = _permutation_p(noise, days, follower, 5, 0, False, 1, 1, 120)
    perm_ok = bool(p_cheat) and bool(p_noise) and p_cheat["p"] < 0.05 and p_noise["p"] >= 0.05
    print(f"\npermutation: planted leader p={p_cheat['p'] if p_cheat else float('nan'):.3f} "
          f"(<0.05 needed) · unrelated leader p={p_noise['p'] if p_noise else float('nan'):.3f} "
          f"(>=0.05 needed) -> {'ok' if perm_ok else 'FAILED'}")

    # An AR(1) series with real momentum must beat the rotated null ... and this check exists
    # because the rotated null is *wide*: with phi=0.08 the naive t is 1.94 but p is only 0.11.
    rng = random.Random(23)
    ar = [100.0]
    r = 0.0
    for _ in range(3000):
        r = 0.15 * r + rng.gauss(0.0, 0.006)
        ar.append(ar[-1] * (1 + r))
    p_ar = _permutation_p_own(ar, 20, 0, 1, 1, 200)
    ar_ok = bool(p_ar) and p_ar["t"] >= 1.8
    print(f"\nowned-permutation: AR(1) phi=0.15 t={p_ar['t'] if p_ar else float('nan'):+.2f} "
          f"p={p_ar['p'] if p_ar else float('nan'):.3f} (t>=1.8 needed) -> "
          f"{'ok' if ar_ok else 'FAILED'}")

    print(f"\nself-test: trend t>=2 at 5d {'ok' if trend_ok else 'FAILED'} · "
          f"random walk |t|<2 {'ok' if walk_ok else 'FAILED'} · "
          f"permutation {'ok' if perm_ok else 'FAILED'} · own-permutation "
          f"{'ok' if ar_ok else 'FAILED'}\n")
    return 0 if (trend_ok and walk_ok and perm_ok and ar_ok) else 1


def _bars(bridge, symbol: str, timeframe: str, count: int) -> list[dict]:
    answer = bridge.request("rates", symbol=symbol, timeframe=timeframe, count=count)
    rates = answer.get("rates") if isinstance(answer, dict) else None
    return rates or []


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+", default=[])
    p.add_argument("--timeframe", default="D1")
    p.add_argument("--count", type=int, default=3000, help="bars to ask for (max 5000)")
    p.add_argument("--lookbacks", nargs="+", type=int, default=list(DEFAULT_LOOKBACKS))
    p.add_argument("--skip", type=int, default=0,
                   help="ignore the last N days of the lookback (12-1 momentum leaves out the "
                        "recent month, which mean-reverts)")
    p.add_argument("--leader", default="",
                   help="use THIS symbol's k-day move as the signal instead of the symbol's own")
    p.add_argument("--invert", action="store_true", help="trade against the leader (dollar vs gold)")
    p.add_argument("--non-overlap", action="store_true",
                   help="sample one trade per lookback window -- the honest t-statistic")
    p.add_argument("--split", default="", help="also print both halves, split on this UTC date")
    p.add_argument("--url", default="")
    p.add_argument("--token", default="")
    p.add_argument("--permute", type=int, default=0,
                   help="trials for the misaligned-leader test, e.g. 200 (leader mode only)")
    p.add_argument("--self-test", action="store_true", help="check the maths, no bridge needed")
    args = p.parse_args(argv)

    if args.self_test:
        return _self_test()
    if not args.symbols:
        p.error("--symbols is required unless --self-test")

    from trade_mcp.bridge.native import NativeBridge

    token, source = token_with_source(args.token, allow_prompt=True)
    if not token:
        print("no API key: run this in a terminal and paste it at the prompt, or save it once with\n"
              "  mkdir -p ~/.config/trade-mcp && printf '%s' '<KEY>' > ~/.config/trade-mcp/mcp_token\n"
              "or pass --token <KEY>. Only printable ASCII is accepted: the key travels in an "
              "HTTP header (latin-1).")
        return 2
    print(f"[i] key from {source}")
    bridge = NativeBridge(url=resolve_url(args.url), token=token, timeout=60.0)

    leader_by_day: dict[str, float] = {}
    if args.leader:
        for bar in _bars(bridge, args.leader, args.timeframe, args.count):
            day = _day(bar.get("time_utc") or bar.get("time") or 0.0)
            close = float(bar.get("close") or 0.0)
            if day and close > 0:
                leader_by_day[day] = close
        if not leader_by_day:
            print(f"leader {args.leader}: no bars")
            return 1
        print(f"[i] leader {args.leader}: {len(leader_by_day):,} daily closes")

    lookbacks = tuple(sorted(set(args.lookbacks)))
    for symbol in args.symbols:
        rates = _bars(bridge, symbol, args.timeframe, args.count)
        if not rates:
            print(f"\n{symbol}: no bars")
            continue
        info: dict = {}
        try:
            info = bridge.request("symbol_info", symbol=symbol) or {}
        except Exception:                                     # noqa: BLE001
            pass
        cost = float(info.get("point") or 0.0) * float(info.get("spread") or 0.0)
        days = [_day(bar.get("time_utc") or bar.get("time") or 0.0) for bar in rates]
        closes = [float(bar.get("close") or 0.0) for bar in rates]
        pairs = [(d, c) for d, c in zip(days, closes) if d and c > 0]
        days = [d for d, _ in pairs]
        closes = [c for _, c in pairs]

        print(f"\n## {symbol} — {len(closes)} کندل {args.timeframe} "
              f"({days[0]} .. {days[-1]}) · هزینه {cost:.4f}")

        def render(title: str, sub_days: list[str], sub_closes: list[float]) -> None:
            if args.leader:
                stride = lookbacks[0] if args.non_overlap else 1
                for k in lookbacks:
                    sig = _leader_signals(leader_by_day, sub_days, k, args.skip, args.invert)
                    got = _edge_stats(sig, sub_closes, k if args.non_overlap else 1,
                                      1)
                    ref = statistics.median(sub_closes) if sub_closes else 0.0
                    if not got:
                        continue
                    n, hit, edge, t = got
                    spreads = edge / cost if cost > 0 else 0.0
                    flag = " 🚩" if abs(spreads) >= 1.0 and abs(t) >= 2.0 else ""
                    print(f"| {k} روز | {n:,} | {hit:.1f} | {spreads:+.2f}{flag} "
                          f"| {100.0 * edge / ref if ref else 0:+.3f}٪ | {t:+.2f} |")
                del stride
            else:
                _table(title, None, sub_closes, cost,
                       lookbacks[0] if args.non_overlap else 1, lookbacks, args.skip)

        if args.leader:
            print(f"\n**{symbol} — پیروِ `{args.leader}`"
                  f"{' (معکوس)' if args.invert else ''}**\n")
            print("| نگاه به عقب | معامله | برد جهت (٪) | سود هر معامله (اسپرد) | سود (٪ قیمت) | t |")
            print("|---|---|---|---|---|---|")
        render(f"{symbol} — کل", days, closes)

        if args.permute and not args.leader:
            print(f"\n**{symbol} — آزمون جای‌گشت: سیگنالِ واقعی در برابر سیگنالِ چرخانده‌شده**\n")
            print("| نگاه به عقب | t واقعی | میانهٔ تصادفی | صدک ۹۵ | p | حکم |")
            print("|---|---|---|---|---|---|")
            for k in lookbacks:
                got = _permutation_p_own(closes, k, args.skip,
                                         k if args.non_overlap else 1, 1, args.permute)
                if not got:
                    print(f"| {k} روز | — | — | — | — | _داده کافی نیست_ |")
                    continue
                verdict = "**بهتر از تصادف**" if got["p"] < 0.05 else "داخل نوسان تصادف"
                print(f"| {k} روز | {got['t']:+.2f} | {got['median']:+.2f} | {got['p95']:+.2f} "
                      f"| {got['p']:.3f} | {verdict} |")

        if args.permute and args.leader:
            print(f"\n**{symbol} — آزمون جای‌گشت: رهبرِ واقعی در برابر رهبرِ چرخانده‌شده**\n")
            print("| نگاه به عقب | t واقعی | میانهٔ تصادفی | صدک ۹۵ | p | حکم |")
            print("|---|---|---|---|---|---|")
            for k in lookbacks:
                got = _permutation_p(leader_by_day, days, closes, k, args.skip, args.invert,
                                     k if args.non_overlap else 1, 1, args.permute)
                if not got:
                    print(f"| {k} روز | — | — | — | — | _داده کافی نیست_ |")
                    continue
                verdict = "**بهتر از تصادف**" if got["p"] < 0.05 else "داخل نوسان تصادف"
                print(f"| {k} روز | {got['t']:+.2f} | {got['median']:+.2f} | {got['p95']:+.2f} "
                      f"| {got['p']:.3f} | {verdict} |")

        if args.split:
            early = [(d, c) for d, c in zip(days, closes) if d < args.split]
            late = [(d, c) for d, c in zip(days, closes) if d >= args.split]
            if args.leader:
                print(f"\n**{symbol} — دورهٔ اول (تا {args.split})**\n")
                print("| نگاه به عقب | معامله | برد جهت (٪) | سود هر معامله (اسپرد) | سود (٪ قیمت) | t |")
                print("|---|---|---|---|---|---|")
            render(f"{symbol} — دورهٔ اول (تا {args.split})", [d for d, _ in early],
                   [c for _, c in early])
            if args.leader:
                print(f"\n**{symbol} — دورهٔ دوم (از {args.split})**\n")
                print("| نگاه به عقب | معامله | برد جهت (٪) | سود هر معامله (اسپرد) | سود (٪ قیمت) | t |")
                print("|---|---|---|---|---|---|")
            render(f"{symbol} — دورهٔ دوم (از {args.split})", [d for d, _ in late],
                   [c for _, c in late])

    print("\n> «سود هر معامله (اسپرد)» = میانگین سود هر معامله ÷ اسپرد همان نماد؛ ستون ٪ همان "
          "عدد به درصد قیمت است، تا معلوم شود این سود در برابر نوسان نماد چقدر است.\n"
          "> قاعدهٔ قبولی: |سود| ≥ ۱ اسپرد **و** |t| ≥ ۲ **و** همان علامت در هر دو دوره. "
          "با `--non-overlap` عدد t قابل اعتماد است؛ بدون آن، پنجره‌های هم‌پوشان t را خوش‌بین می‌کنند.\n")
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
