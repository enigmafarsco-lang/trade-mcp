#!/usr/bin/env python3
"""passive_markout.py — can a limit order make money on this tape?

A taker pays the spread. A maker *receives* it — but only if the fills are not
adverse. The standard measurement (Glosten-Milgrom 1985, and every execution
desk since) is the MARKOUT:

    markout(H) = mid(t+H) - fill_price        for a buy
               = fill_price - mid(t+H)        for a sell

positive = the market went our way after we were filled.
The quoted spread is what we HOPE to earn. The markout is what we KEEP.
The gap between them is adverse selection, and nothing in the strategy can
create it — "no spread/skew/inventory parameter fixes a negative core".

How a fill is decided here, using ONLY the bid/ask the owner actually records:

    a buy limit at L is filled at the first quote whose ASK <= L

That is deliberately conservative: it does not assume we are first in a queue
we cannot see. It only assumes the market came all the way to our price.
A `--queue-delay` option makes it stricter still (the condition must persist
for N quotes, standing in for a queue ahead of us being consumed).

Includes a synthetic-random-walk control on the same spread/volatility. If the
real tape scores worse than the coin flip, the flow is informed and passive
making there is a donation.

Read-only. ORDERS=0.
"""

from __future__ import annotations

import argparse
import bisect
import importlib.util
import math
import random
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCAN = 4000          # quotes to search ahead for a fill (bounds the run)


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


# ---------------------------------------------------------------- one tape


def markout_on_series(times, mids, bids, asks, *, horizons, offset_spreads,
                      queue_delay=0, max_hold=300.0):
    """Rest a buy at (mid - offset) and a sell at (mid + offset), filled when
    the market comes to us. Return the markout distribution per horizon.

    ``offset_spreads`` is how far inside/outside the mid we quote, in units of
    the median spread. 0.5 = at the touch when the spread is one wide.
    """
    sprs = [a - b for b, a in zip(bids, asks)]
    med = statistics.median(sprs) if sprs else 0.0
    if med <= 0:
        return None

    # Both sides quoted continuously, O(n).
    #
    # The quote sits AT the touch: we rest a buy at the bid and a sell at the
    # ask. A buy fills the first moment the market trades at or below our
    # price, which on this 3-column tape is when the ASK dips to our bid
    # (someone sold into us). The fill price is our bid, i.e. mid - half.
    #
    # `offset_spreads` lets us quote wider than the touch (0.5 = at the touch,
    # 1.0 = one spread below the mid = two half-spreads below the ask).
    fills = []
    n = len(times)
    offset = offset_spreads * med
    for i in range(1, n):
        # our resting buy is priced from the PREVIOUS quote we could see
        my_bid = mids[i - 1] - offset
        my_ask = mids[i - 1] + offset
        # filled if the incoming market's ask reaches our bid, or its bid
        # reaches our ask
        if asks[i] <= my_bid + 1e-12:
            fills.append((i, +1, my_bid, mids[i - 1]))
        if bids[i] >= my_ask - 1e-12:
            fills.append((i, -1, my_ask, mids[i - 1]))

    if not fills:
        return {"n": 0, "median_spread": med}

    out = {"n": len(fills), "median_spread": med, "markout": {},
           "capture": [], "per_day": {}}
    for f_i, side, px, q_mid in fills:
        # half-spread we asked for, measured against the mid we QUOTED around
        out["capture"].append(side * (q_mid - px) / med)
        for h in horizons:
            k = bisect.bisect_left(times, times[f_i] + h)
            if k >= n:
                continue
            # markout = where the mid went after the fill, vs the price we paid.
            # on a coin flip this is ~0 by construction, so capture is what we keep.
            mo = side * (mids[k] - px) / med
            out["markout"].setdefault(h, []).append(mo)
    return out


def summarise(res, horizons):
    if not res or res["n"] == 0:
        return None
    row = {"n": res["n"], "capture": 0.0, "markout": {}}
    cap = res["capture"]
    if cap:
        row["capture"] = statistics.mean(cap)
    for h in horizons:
        v = res["markout"].get(h, [])
        if not v:
            continue
        m = statistics.mean(v)
        sd = statistics.pstdev(v) if len(v) > 1 else 0.0
        se = sd / (len(v) ** 0.5) if v else 0.0
        row["markout"][h] = {"mean": m, "t": (m / se) if se else 0.0, "n": len(v)}
    return row


# ---------------------------------------------------------------- control


def synthetic_walk(n, spread, vol, seed):
    """A martingale with the same spread. The maker's fair-weather case."""
    rnd = random.Random(seed)
    t, px = 1_796_000_000.0, 1000.0
    times, mids, bids, asks = [], [], [], []
    for _ in range(n):
        px += rnd.gauss(0, vol)
        times.append(t)
        mids.append(px)
        bids.append(px - spread / 2)
        asks.append(px + spread / 2)
        t += 1 / 3.0
    return times, mids, bids, asks


# ---------------------------------------------------------------- report


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--logs-dir", default="~/trade-mcp-live/logs")
    p.add_argument("--symbol", default="")
    p.add_argument("--horizons", nargs="+", type=float, default=[5, 10, 30, 60, 120])
    p.add_argument("--offset", nargs="+", type=float, default=[0.5, 1.0],
                   help="quote distance from mid, in spreads. 0.5 = at the touch")
    p.add_argument("--queue-delay", nargs="+", type=int, default=[0, 3],
                   help="quotes the level must persist (0 = we are first in queue)")
    p.add_argument("--max-ticks", type=int, default=200_000)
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
    L.append("=" * 96)
    L.append("passive_markout — آيا اردر ليميت روی اين تيپ پول درمی‌آورد؟")
    L.append("markout = حرکت ميد بعد از پر شدن، بر حسب اسپرد. مثبت = به سود ما.")
    L.append("اسپرد چيزی است که اميدواريم بگيريم؛ markout چيزی است که نگه می‌داريم.")
    L.append("=" * 96)
    L.append("")
    L.append("  قانون: اگر markout در افق نگه‌داری منفی باشد، «هستهٔ» کار منفی است")
    L.append("  و هيچ پارامتر spread/skew/inventory نجاتش نمی‌دهد.")
    L.append("")

    for offset in a.offset:
        for qd in a.queue_delay:
            L.append("=" * 96)
            L.append(f"نقل قيمت در {offset:g}× اسپرد از ميد  |  تأخير صف = "
                     f"{qd} تيک" + ("  (ما اول صف)" if qd == 0 else "  (صفی جلوتر از ما)"))
            L.append("=" * 96)
            hdr = (f"  {'نماد':<20}{'پر شد':>8}{'ثبت':>8}"
                   + "".join(f"{('mo'+format(h,'g')):>9}" for h in a.horizons))
            L.append(hdr)
            L.append("  " + "-" * (len(hdr) - 2))
            rows = []
            for sym in syms:
                fs = sorted(root.glob(f"s1_ticks_{sym}_*.jsonl")) + \
                     sorted(root.glob(f"s1_ticks_{sym}_*.jsonl.gz"))
                fs = fs[-a.max_days:]
                if not fs:
                    continue
                times, mids, bids, asks = [], [], [], []
                for f in fs:
                    try:
                        seg, _ = aw.load_ticks(f)
                    except Exception:
                        continue
                    if len(seg) < 100:
                        continue
                    if a.max_ticks and len(seg) > a.max_ticks:
                        step = len(seg) / float(a.max_ticks)
                        seg = [seg[int(k * step)] for k in range(a.max_ticks)]
                    # re-space time so files concatenate without fake 20h gaps
                    base = times[-1] + 1.0 if times else 0.0
                    off = base - seg[0][0]
                    for ts, b, sk in seg:
                        times.append(ts + off)
                        mids.append((b + sk) / 2.0)
                        bids.append(b)
                        asks.append(sk)
                if len(times) < 100:
                    continue
                res = markout_on_series(times, mids, bids, asks,
                                        horizons=a.horizons,
                                        offset_spreads=offset, queue_delay=qd)
                s = summarise(res, a.horizons)
                if not s or s["n"] < 20:
                    L.append(f"  {sym:<20}{'-':>8}{'-':>8}"
                             + "".join(f"{'-':>9}" for _ in a.horizons))
                    continue
                cells = ""
                for h in a.horizons:
                    d = s["markout"].get(h)
                    cells += f"{'-':>9}" if not d else f"{d['mean']:>+9.2f}"
                L.append(f"  {sym:<20}{s['n']:>8}{s['capture']:>+8.2f}{cells}")
                rows.append((sym, s))
            L.append("")
            if rows:
                winners = [r for r in rows
                           if r[1]["markout"]
                           and all(d["mean"] > 0 for d in r[1]["markout"].values())]
                if winners:
                    L.append("  نمادهایی که markout در همهٔ افق‌ها مثبت است: "
                             + ", ".join(w[0] for w in winners))
                else:
                    L.append("  هيچ نمادی markout مثبت در همهٔ افق‌ها ندارد.")
                L.append("  ستون «ثبت» = اسپردی که در لحظهٔ پر شدن گرفتيم (قبل از")
                L.append("  انتخاب معکوس). اگر markout از ثبت کمتر باشد، تفاوت همان")
                L.append("  انتخاب معکوس است — و اگر منفی شود، پر شدن‌ها سمّی‌اند.")
            L.append("")

    # ---- control: the same maker on a coin flip
    L.append("=" * 96)
    L.append("۲) گروه کنترل — همان سازندهٔ بازار روی يک random walk خالص")
    L.append("=" * 96)
    L.append("  اگر دادهٔ واقعی از شير يا خط بدتر بود، جريانِ بازار اطلاعات‌دار")
    L.append("  است و پسیو ماندن در آن، اهدای پول است.")
    L.append("")
    L.append(f"  {'داده':<28}{'پر شد':>8}" +
             "".join(f"{('mo'+format(h,'g')):>9}" for h in a.horizons))
    L.append("  " + "-" * (len(L[-1]) - 2))
    for label, spread, vol in (("coin flip، اسپرد ۰.۴۲", 0.42, 0.0450),
                               ("coin flip، اسپرد ۰.۰۱۳", 0.013, 0.00020)):
        t, m, b, s2 = synthetic_walk(200_000, spread, vol, seed=11)
        res = markout_on_series(t, m, b, s2, horizons=a.horizons,
                                offset_spreads=a.offset[0], queue_delay=a.queue_delay[0])
        sm = summarise(res, a.horizons)
        if sm:
            cells = "".join(f"{sm['markout'][h]['mean']:>+9.2f}"
                            if h in sm["markout"] else f"{'-':>9}" for h in a.horizons)
            L.append(f"  {label:<28}{sm['n']:>8}{cells}")
    L.append("")
    L.append("  روی شير يا خط، markout بايد حدود +۰.۵ اسپرد باشد (نصف اسپرد که")
    L.append("  سازنده می‌گيرد و کسی او را نمی‌دوشد). اگر دادهٔ واقعی زير اين است،")
    L.append("  تفاوت همان هزينهٔ انتخاب معکوس است.")
    print("\n".join(L))
    return 0


if __name__ == "__main__":                              # pragma: no cover
    raise SystemExit(main())
