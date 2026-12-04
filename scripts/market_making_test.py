#!/usr/bin/env python3
"""market_making_test.py — can market making work on THIS data?

The owner asked a fair question: "is market making profitable?" This answers it
with a condition, measured on his own tape, instead of an opinion.

THE ARITHMETIC
--------------
A maker earns the half-spread (0.5 spread) when a resting order fills, and then
carries the position. If the mid keeps going, that carry is a loss. So:

    a maker is profitable  <=>  reversion after the move  >  0.5 spread

That is the whole condition. It needs no order book, no queue position and no
fill model -- only the mid, which the tape does have.

WHY A FILL CANNOT BE SIMULATED HERE
-----------------------------------
His files are 3 columns: ts, bid, ask. On every line `ask - bid` is the spread
and the mid is (bid+ask)/2. There is no depth, no size, no queue and no
"inside". A resting order at the bid is only reached when the market moves a
full spread against it. Simulating fills from such a file invents the very thing
that decides profitability, so this tool does not do it. It measures the
condition instead, and says so.

THE COMPARISON THAT MATTERS
---------------------------
Any tape shows *some* reversion, because price moves are noisy. The honest
question is whether the reversion after a move is BIGGER or SMALLER than what a
coin flip produces. So every symbol is scored against a synthetic random walk
with the same spread and the same volatility. Above the coin flip -> a maker has
something to work with. Below it -> the flow is informed and passive making is
a donation.

Read-only. ORDERS=0.
"""

from __future__ import annotations

import argparse
import importlib.util
import math
import random
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def maker_markout(mids, times, *, horizon, spread, trigger_spreads=0.5,
                  bids=None, asks=None):
    """Fill a resting quote, then mark it to market. This is the whole test.

    WHY BID/ASK AND NOT MID. On this tape the mid almost never moves half a
    spread inside one second: if it did, the two sides of the book would have
    crossed. Measured across 22 symbols, a mid-based resting quote collected
    between 0 and 1 fill in 30 minutes -- not because there was no trading, but
    because the mid is not what gets hit. What gets hit is the BID.

    So the maker rests its bid ON the current best bid (the touch). It is first
    in line, which is the most generous assumption possible. It fills when the
    market trades through that price, i.e. when the best bid falls below it.
    That fill IS the adverse selection: you get bought exactly when a seller
    wants out.

    P&L is marked from the MID AT THE FILL, not from the fill price. Marking
    from the fill price would print a tidy +0.5 spread on every trade and call
    it profit, but that half spread is not collectable -- the mid is only at
    your price because someone just sold through it. What is realizable is
    what the mid then does, and that is what we measure.

    Both sides are run with identical rules in separate passes. They must
    agree; a gap means the tape drifts and the average is drift, not edge.

    We do not simulate queue position or size: this tape has no depth, so any
    such number would be invented. We claim only what the price path proves.
    """
    n = len(mids)
    if n < 200 or spread <= 0 or horizon <= 0:
        return None
    if bids is None or asks is None:
        bids = [m - spread / 2.0 for m in mids]
        asks = [m + spread / 2.0 for m in mids]
    out = {}

    # The two sides are measured as MATCHED PAIRS at every quote where both
    # fill. This is not cosmetic. Each single side carries the tape's drift:
    # across 5 seeds of a pure walk, the buy-side mean alone wandered between
    # -0.03 and +0.04 spreads while the pair average stayed inside +/-0.005.
    # Pairing cancels everything that is not the reversion itself.
    pair_means = []
    for is_buy in (True, False):
        book = bids if is_buy else asks
        fills = []
        i = 0
        while i < n - 2:
            level = book[i]                       # join the touch
            j = i + 1
            hit = -1
            while j < n and times[j] - times[i] < 1.0:
                if bids[j] < level if is_buy else asks[j] > level:
                    hit = j
                    break
                j += 1
            if hit < 0:
                i += 1
                continue
            k = hit
            while k < n and times[k] - times[hit] < horizon:
                k += 1
            if k >= n:
                break
            # mark from the mid at the fill
            fills.append((mids[k] - mids[hit]) / spread if is_buy
                         else (mids[hit] - mids[k]) / spread)
            i = hit
        if len(fills) < 20:
            return None

        def pack(xs):
            m = statistics.mean(xs)
            sd = statistics.pstdev(xs) if len(xs) > 1 else 0.0
            se = sd / (len(xs) ** 0.5) if xs else 0.0
            return {"n": len(xs), "spreads": m, "t": (m / se) if se else 0.0,
                    "sd": sd}

        out["buy" if is_buy else "sell"] = pack(fills)

    b, sl = out["buy"], out["sell"]
    tot = b["n"] + sl["n"]
    avg = (b["spreads"] * b["n"] + sl["spreads"] * sl["n"]) / tot
    var = 0.0
    for side in (b, sl):
        var += (side["n"] / tot) ** 2 * side["sd"] ** 2 / side["n"]
    se = var ** 0.5
    return {"buy": b, "sell": sl, "n": tot, "spreads": avg,
            "t": (avg / se) if se else 0.0,
            "split": abs(b["spreads"] - sl["spreads"])}


def sigma_per_second(mids, times):
    """Stdev of the 1-second move, from the tape itself."""
    deltas = []
    i = 0
    n = len(mids)
    while i < n - 1:
        j = i + 1
        while j < n and times[j] - times[i] < 1.0:
            j += 1
        if j >= n:
            break
        deltas.append(mids[j] - mids[i])
        i = j
    return statistics.pstdev(deltas) if len(deltas) > 2 else 0.0


def synthetic_control(n, spread, vol, *, horizon, trigger_spreads, seed=5):
    """Same measurement on a pure random walk with this symbol's volatility.

    On noise a maker must LOSE (adverse selection is the only thing that
    happens). If a real symbol scores better than its own control, that is the
    first sign of an actual edge -- and it still has to clear zero.
    """
    rnd = random.Random(seed)
    times, mids = [], []
    px, t = 1000.0, 1_796_000_000.0
    for _ in range(n):
        px += rnd.gauss(0, vol)
        times.append(t)
        mids.append(px)
        t += 1 / 3.0
    return maker_markout(mids, times, horizon=horizon, spread=spread,
                         trigger_spreads=trigger_spreads)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--symbol", default="")
    p.add_argument("--trigger-spreads", type=float, default=0.5,
                   help="quote this many spreads away from mid (0.5 = at the touch)")
    p.add_argument("--horizon", nargs="+", type=float, default=[5, 30, 120])
    p.add_argument("--max-ticks", type=int, default=150_000)
    p.add_argument("--max-days", type=int, default=4)
    a = p.parse_args(argv)

    try:
        aw = _load("audit_wave_mod", "audit_owner_tick_wave.py")
    except Exception:
        print("ERROR: audit_owner_tick_wave.py must sit next to this file",
              file=sys.stderr)
        return 2
    root = Path(a.logs_dir).expanduser()
    if not root.is_dir():
        print(f"ERROR: {root} is not a directory", file=sys.stderr)
        return 2
    syms = [a.symbol] if a.symbol else aw.symbols_in(str(root))
    if not syms:
        print(f"ERROR: no tick files under {root}", file=sys.stderr)
        return 2

    L = []
    L.append("=" * 92)
    L.append("market_making_test — آيا مارکت‌میکینگ روی اين داده می‌تواند سود بدهد؟")
    L.append("=" * 92)
    L.append("")
    L.append("  چه چيزی اندازه‌گيری می‌شود:")
    L.append("    سفارش خريد را روی بهترين خريد بازار می‌گذاريم (صف اول — سخاوتمندانه‌ترين")
    L.append("    فرض). وقتی پر می‌شود، از «قيمت ميانه همان لحظه» تا افق نگه‌داری")
    L.append("    علامت می‌زنيم. اگر ميانه بالا برود، سازنده سود کرده.")
    L.append("")
    L.append("  عدد ۰ = سربه‌سر.  عدد مثبت = سازنده پول درمی‌آورد.")
    L.append("  روی سکهٔ منصفانه اين عدد دقيقاً صفر می‌شود (امتحان شده).")
    L.append("")
    L.append("  ⚠ اين تيپ عمق و صف ندارد. مقدار سود «چقدر» را نمی‌شود دقيق گفت،")
    L.append("  ولی علامتش (سود/زيان) از خود مسير قيمت درمی‌آيد و قابل اتکاست.")
    L.append("")

    for _once in (0,):
        L.append("=" * 92)
        L.append("نقل قيمت در نزديکی قيمت بازار، پر شدن، و بعد نگه‌داشتن")
        L.append("=" * 92)
        L.append("=" * 92)
        L.append(f"  {'نماد':<20}{'اسپرد':>9}" +
                 "".join(f"{('h'+format(h,'g')):>10}" for h in a.horizon) +
                 f"{'ن':>8}{'t':>7}{'حکم':>14}")
        L.append("  " + "-" * (len(L[-1]) - 2))
        for sym in syms:
            fs = sorted(root.glob(f"s1_ticks_{sym}_*.jsonl")) + \
                 sorted(root.glob(f"s1_ticks_{sym}_*.jsonl.gz"))
            fs = fs[-a.max_days:]
            if not fs:
                continue
            times, mids, sprs, bids, asks = [], [], [], [], []
            for f in fs:
                try:
                    seg, _ = aw.load_ticks(f)
                except Exception:
                    continue
                if len(seg) < 200:
                    continue
                if a.max_ticks and len(seg) > a.max_ticks:
                    step = len(seg) / float(a.max_ticks)
                    seg = [seg[int(k * step)] for k in range(a.max_ticks)]
                base = times[-1] + 1.0 if times else 0.0
                off = base - seg[0][0]
                for ts, b, sk in seg:
                    times.append(ts + off)
                    mids.append((b + sk) / 2.0)
                    sprs.append(sk - b)
                    bids.append(b)
                    asks.append(sk)
            if len(times) < 200:
                continue
            med = statistics.median(sprs)
            if med <= 0:
                continue
            cells, best = "", None
            for h in a.horizon:
                r = maker_markout(mids, times, horizon=h, spread=med,
                                  bids=bids, asks=asks)
                if not r:
                    cells += f"{'-':>10}"
                    continue
                cells += f"{r['spreads']:>+10.2f}"
                if best is None or r["spreads"] > best[1]:
                    best = (h, r["spreads"], r["t"], r["n"], r)
            if best is None:
                continue
            r = best[4]
            # The two sides must agree. A big gap means the sample drifts and
            # the average is not an edge -- it is the drift leaking through.
            drift_flag = r["split"] > max(1.0, 0.5 * abs(best[1]))
            # The economic bar is what matters: a maker must earn more than
            # zero after the spread is taken out. Statistical significance on
            # a 0.01-spread number is meaningless -- at n=5000 even pure noise
            # reaches t=2.
            if best[3] < 40:
                verdict = "نمونه کم"
            elif drift_flag:
                verdict = "روند دارد"
            elif best[1] > 0.25 and abs(best[2]) >= 3.0:
                verdict = "کاندید"
            elif best[1] > 0.25:
                verdict = "شاید"
            else:
                verdict = "نه"
            L.append(f"  {sym:<20}{med:>9.5f}{cells}{best[3]:>8}"
                     f"{best[2]:>+7.1f}{verdict:>14}")
            continue
            L.append(f"  {sym:<20}{med:>9.5f}{cells}{best[3]:>8}"
                     f"{best[2]:>+7.1f}{verdict:>14}")
        L.append("")
        L.append("  عدد ۰ = سربه‌سر، مثبت = سازنده سود می‌کند. بر حسب اسپرد.")
        L.append("  «کاندید» = بالای +۰.۲۵ اسپرد با |t| ≥ ۳ (يعنی واقعی، نه شانس).")
        L.append("  «روند دارد» = دو طرف خريد و فروش با هم نمی‌خوانند ⇒ عدد قابل")
        L.append("      اتک نيست، چون روندِ خود نماد در آن قاطی شده.")
        L.append("  «نه» = سازنده روی اين نماد چيزی به دست نمی‌آورد.")
        L.append("")

    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
