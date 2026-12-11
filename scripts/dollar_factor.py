#!/usr/bin/env python3
"""The dollar factor: one series, eleven years, one honest test of dollar momentum.

`daily_edge.py` produced the strangest result of the project. Feeding it the 20-day momentum of
`USDInd_i` and inverting, five pairs answered with a perfect mirror image:

    EURUSD  +1.66 spreads  t=+1.92      USDJPY  -1.94  t=-2.00
    GBPUSD  +1.26          t=+1.35      USDCHF  -1.65  t=-2.02
    AUDUSD  +1.21          t=+1.35

That is not five results, it is one result and one sign error. EURUSD is quoted XXX/USD, so a
stronger dollar pushes it *down*; USDJPY is quoted USD/XXX, so a stronger dollar pushes it *up*.
"Invert" is right for the first three and wrong for the last two. The pairs that were inverted
correctly made money at t ~ 1.3-1.9 and the pairs that were inverted wrongly lost almost exactly
the same amount at t ~ -2.0. The market was consistent; the sign convention was mine.

So this script fixes the convention in advance -- long dollar = long USD/XXX and short XXX/USD --
and stops treating the pairs as five separate tests. They are not: they are five views of one
dollar factor, so averaging them into a single series is what makes the sample honest. The
correlation that inflated five t-stats into an illusion of five findings is averaged away, and
what is left is one number with ~2,900 daily observations spanning 2015-2026 instead of the five
years `USDInd_i` happens to cover.

    PYTHONPATH=src python3 scripts/dollar_factor.py                      # the whole test
    PYTHONPATH=src python3 scripts/dollar_factor.py --lookbacks 5 20 60 --permute 500
    PYTHONPATH=src python3 scripts/dollar_factor.py --self-test          # no bridge needed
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

# +1 when the symbol rises with the dollar (USD is the base), -1 when it falls with it.
DOLLAR_SIGN: dict[str, int] = {
    "EURUSD_i": -1, "GBPUSD_i": -1, "AUDUSD_i": -1, "NZDUSD_i": -1,
    "USDJPY_i": +1, "USDCHF_i": +1, "USDCAD_i": +1,
}
# Only the pairs the terminal serves back to 2015. USDCHF_i (1,544 bars) and USDCAD_i (1,284)
# would cut the common window to 2022 -- precisely the period that produced the illusion, so
# including them would defeat the point of an eleven-year test.
DEFAULT_UNIVERSE = ["EURUSD_i", "GBPUSD_i", "AUDUSD_i", "USDJPY_i"]


def _stats(edges: list[float]) -> tuple[int, float, float, float] | None:
    n = len(edges)
    if n < 40:
        return None
    wins = sum(1 for e in edges if e > 0)
    mean = statistics.fmean(edges)
    sd = statistics.stdev(edges) if n > 1 else 0.0
    t = mean / (sd / math.sqrt(n)) if sd > 0 else 0.0
    return n, 100.0 * wins / n, mean, t


def _signals(level: list[float], k: int) -> list[int]:
    out = [0] * len(level)
    for i in range(k, len(level)):
        past, now = level[i - k], level[i]
        out[i] = 0 if past == now else (1 if now > past else -1)
    return out


def _trade(level: list[float], k: int, start: int = 0, stop: int | None = None
           ) -> list[float]:
    """Next-day factor return taken in the sign of the k-day momentum, in basis points."""
    stop = len(level) - 1 if stop is None else stop
    sig = _signals(level, k)
    return [sig[i] * (level[i + 1] - level[i]) * 10_000.0
            for i in range(max(k, start), stop)]


def _permutation_p(level: list[float], k: int, trials: int, seed: int = 31) -> dict | None:
    """Rotate the signal over the tradable window: same autocorrelation, no alignment."""
    real = _stats(_trade(level, k))
    if not real:
        return None
    sig = _signals(level, k)
    body = sig[k:]
    if len(body) < 60:
        return None
    rng = random.Random(seed)
    null: list[float] = []
    for _ in range(trials):
        offset = rng.randint(1, len(body) - 1)
        rotated = [0] * k + body[-offset:] + body[:-offset]
        got = _stats([rotated[i] * (level[i + 1] - level[i]) * 10_000.0
                      for i in range(k, len(level) - 1)])
        if got:
            null.append(got[3])
    if len(null) < 20:
        return None
    null.sort()
    beaten = sum(1 for t in null if abs(t) >= abs(real[3]))
    return {"t": real[3], "median": statistics.median(null),
            "p95": null[int(0.95 * (len(null) - 1))], "p": (1 + beaten) / (1 + len(null))}


def _self_test() -> int:
    """A factor with planted momentum must be found; a random walk must not."""
    print("\n**آزمون ساختگی**\n")
    print("| جهان | t | p |")
    print("|---|---|---|")
    results = {}
    for label, phi in (("مومنتوم کاشته‌شده (فی=۰٫۲۵)", 0.25), ("گشت تصادفی", 0.0)):
        rng = random.Random(41)
        level, r = [0.0], 0.0
        for _ in range(2900):
            r = phi * r + rng.gauss(0.0, 0.005)   # AR(1) on returns, NOT a running sum
            level.append(level[-1] + r)
        got = _permutation_p(level, 20, 200)
        results[label] = got
        print(f"| {label} | {got['t']:+.2f} | {got['p']:.3f} |")
    planted = results["مومنتوم کاشته‌شده (فی=۰٫۲۵)"]
    walk = results["گشت تصادفی"]
    ok = planted["p"] < 0.05 and walk["p"] >= 0.05
    print(f"\nself-test: planted p<0.05 {'ok' if planted['p'] < 0.05 else 'FAILED'} · "
          f"random p>=0.05 {'ok' if walk['p'] >= 0.05 else 'FAILED'}\n")
    return 0 if ok else 1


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
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--symbols", nargs="+", default=DEFAULT_UNIVERSE)
    p.add_argument("--lookbacks", nargs="+", type=int, default=[5, 20, 60])
    p.add_argument("--count", type=int, default=3200)
    p.add_argument("--split", default="auto")
    p.add_argument("--permute", type=int, default=300)
    p.add_argument("--url", default="")
    p.add_argument("--token", default="")
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args(argv)

    if args.self_test:
        return _self_test()

    from trade_mcp.bridge.native import NativeBridge

    token, source = token_with_source(args.token, allow_prompt=True)
    if not token:
        print("no API key: run in a terminal and paste it at the prompt")
        return 2
    print(f"[i] key from {source}")
    bridge = NativeBridge(url=resolve_url(args.url), token=token, timeout=60.0)

    closes: dict[str, dict[str, float]] = {}
    for symbol in args.symbols:
        series: dict[str, float] = {}
        try:
            answer = bridge.request("rates", symbol=symbol, timeframe="D1", count=args.count)
        except Exception as exc:                              # noqa: BLE001
            print(f"[!] {symbol}: {exc}")
            continue
        for bar in (answer or {}).get("rates") or []:
            day = _day(bar.get("time_utc") or bar.get("time") or 0.0)
            close = float(bar.get("close") or 0.0)
            if day and close > 0:
                series[day] = close
        if len(series) < 400:
            print(f"[!] {symbol}: {len(series)} bars -- skipped")
            continue
        closes[symbol] = series
        print(f"[i] {symbol}: {len(series):,} bars · sign {DOLLAR_SIGN.get(symbol, 0):+d}")

    if len(closes) < 3:
        print("need at least three pairs")
        return 1

    common = sorted(set.intersection(*[set(s) for s in closes.values()]))
    if len(common) < 500:
        print(f"only {len(common)} common days -- not enough")
        return 1
    print(f"[i] {len(common):,} روز مشترک ({common[0]} .. {common[-1]})")

    # Equal-weighted dollar factor: every pair contributes its daily log return with the sign
    # that makes "up" mean a stronger dollar.
    level = [0.0]
    per_pair: dict[str, list[float]] = {s: [] for s in closes}
    for i in range(1, len(common)):
        step = 0.0
        for symbol, series in closes.items():
            signed = DOLLAR_SIGN.get(symbol, 0) * math.log(series[common[i]] / series[common[i - 1]])
            per_pair[symbol].append(signed)
            step += signed
        level.append(level[-1] + step / len(closes))

    # Per pair, under the corrected sign and traded on the factor's own momentum. This is the
    # table that reproduces -- on eleven years -- what five separate t-stats said in five years.
    ref_k = 20
    sig_ref = _signals(level, ref_k)
    print(f"\n**هر جفت‌ارز با علامتِ درست، معامله با مومنتومِ {ref_k} روزهٔ فاکتور**\n")
    print("| نماد | علامت دلاری | سود روزانه (bps) | t |")
    print("|---|---|---|---|")
    for symbol in closes:
        series = per_pair[symbol]
        pnl = [sig_ref[i] * series[i + 1] * 10_000.0 for i in range(ref_k, len(series) - 1)]
        got = _stats(pnl)
        if got:
            _n, _h, mean, t = got
            print(f"| {symbol} | {DOLLAR_SIGN.get(symbol, 0):+d} | {mean:+.3f} | {t:+.2f} |")
    print("\n> ستون علامت: ‎−۱‎ یعنی جفت‌ارز با دلارِ قوی‌تر پایین می‌آید (XXX/USD)، "
          "‎+۱‎ یعنی بالا می‌آید (USD/XXX). اگر علامت‌ها درست باشد، همهٔ tها هم‌علامت‌اند.")

    split = args.split
    if split == "auto":
        split = common[len(common) // 2]
    cut = next((i for i, d in enumerate(common) if d >= split), None) if split else None
    print(f"\n**فاکتور دلار — نگاه {'، '.join(str(k) for k in args.lookbacks)} روزه · "
          f"برش {split}**\n")
    print("| نگاه | معامله | برد (٪) | سود روزانه (bps) | t | نیمهٔ اول | نیمهٔ دوم | p |")
    print("|---|---|---|---|---|---|---|---|")
    verdict_rows = []
    for k in args.lookbacks:
        got = _stats(_trade(level, k))
        early = _stats(_trade(level, k, stop=cut)) if cut else None
        late = _stats(_trade(level, k, start=cut)) if cut else None
        perm = _permutation_p(level, k, args.permute) if args.permute else None
        if not got:
            continue
        n, hit, mean, t = got
        e1 = f"{early[2]:+.2f} (t {early[3]:+.2f})" if early else "—"
        e2 = f"{late[2]:+.2f} (t {late[3]:+.2f})" if late else "—"
        same_sign = bool(early and late and early[2] > 0 and late[2] > 0)
        flag = " 🚩" if perm and perm["p"] < 0.05 and same_sign else ""
        print(f"| {k} روز | {n:,} | {hit:.1f} | {mean:+.3f}{flag} | {t:+.2f} | {e1} | {e2} "
              f"| {perm['p']:.3f} |" if perm else
              f"| {k} روز | {n:,} | {hit:.1f} | {mean:+.3f} | {t:+.2f} | {e1} | {e2} | — |")
        verdict_rows.append((k, mean, t, perm, same_sign))

    sharpe = [(k, mean * math.sqrt(252) / 100.0) for k, mean, _t, _p, _s in verdict_rows]
    print("\n**شارپ سالانه‌شده (اگر هر روز معامله شود)**\n")
    print("| نگاه | شارپ |")
    print("|---|---|")
    for k, s in sharpe:
        print(f"| {k} روز | {s:.2f} |")

    best = max(verdict_rows, key=lambda r: abs(r[2])) if verdict_rows else None
    print("\n> قاعده: |t| ≥ ۲ **و** هر دو نیمه هم‌علامت **و** p < ۰٫۰۵ (جای‌گشت). "
          "🚩 فقط وقتی هر سه با هم.")
    if best:
        k, mean, t, perm, same_sign = best
        passed = abs(t) >= 2.0 and same_sign and perm and perm["p"] < 0.05
        print(f"> بهترین نگاه: **{k} روز** · t = {t:+.2f} · "
              f"{'هر دو نیمه هم‌علامت' if same_sign else 'دو نیمه هم‌علامت نیستند'} · "
              f"p = {perm['p']:.3f}" if perm else f"> بهترین نگاه: {k} روز")
        print(f"> حکم: **{'لبهٔ واقعی' if passed else 'تأیید نشد'}**\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
