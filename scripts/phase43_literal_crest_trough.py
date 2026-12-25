#!/usr/bin/env python3
"""
Phase 43 (Method 2): Literal MA900 Crest-to-Trough Turning Point Lab
====================================================================
Exact, causal, tick-level evaluation on 5,685,013 clean ticks (Sep-Dec 2026).
Includes self_test, exact tick-by-tick floating drawdown, NO-PULSE control group,
train/test quartile prediction (Sep -> Oct-Dec), and fixed-horizon drift analysis.
"""
import glob
import math
import os
import pickle
import random
import sys
import time
from array import array
from itertools import accumulate
from operator import attrgetter, itemgetter, lt, sub

MONTHS = (
    ("Sep", "sep", "09", 1_490_000),
    ("Oct", "oct", "10", 1_460_000),
    ("Nov", "nov", "11", 1_630_000),
    ("Dec", "dec", "12", 1_090_000),
)
EXPECTED_TOTAL = 5_685_013
EQUITY = 2000.0
WARMUP = 2000
DELTAS = (0.10, 0.30, 1.00)
MAIN_DELTA = 0.30
GS_LEVEL = 350
MOVE_LEVEL = 7000  # 3.50 USD in 1/2000 USD units
COST_LOT, COST_HALF, COST_FIVE = 0.05, 0.50, 5.00
HORIZONS = (100, 300, 600, 1000, 2000, 4000, 8000)
GROUPS = (
    ("NO-PULSE", lambda tr: not (tr["sign"] or tr["move"])),
    ("GS-SIGN", lambda tr: tr["sign"]),
    ("GS-MOVE", lambda tr: tr["move"]),
)


def find_file(tag, num):
    patterns = (
        f"/tmp/{tag}_ticks.pkl",
        f"/tmp/xauusd_2026_{num}*.pkl",
        f"/tmp/*{tag}*tick*.pkl",
        f"/tmp/*2026[-_]{num}*.pkl",
        f"/tmp/{tag}*.pkl",
    )
    for pattern in patterns:
        hits = [p for p in sorted(glob.glob(pattern)) if "raw" not in os.path.basename(p).lower()]
        if hits:
            return hits[0]
    sys.exit(f"File for month {num} not found in /tmp.")


def columns(raw):
    if isinstance(raw, dict):
        if "bid" in raw and "ask" in raw:
            return array("d", map(float, raw["bid"])), array("d", map(float, raw["ask"]))
        for key in ("ticks", "data", "rows"):
            if key in raw:
                return columns(raw[key])
        sys.exit(f"Unrecognized dict structure. keys={list(raw)[:10]}")
    first = raw[0]
    if isinstance(first, dict):
        if "bid" not in first or "ask" not in first:
            sys.exit(f"Missing bid/ask keys. keys={list(first)}")
        get_b, get_a = itemgetter("bid"), itemgetter("ask")
    elif hasattr(first, "bid") and hasattr(first, "ask"):
        get_b, get_a = attrgetter("bid"), attrgetter("ask")
    else:
        sample = raw[::max(1, len(raw) // 2000)]
        prices = []
        for c in range(len(first)):
            vals = [row[c] for row in sample]
            if all(isinstance(v, (int, float)) and 500.0 < v < 20000.0 for v in vals):
                prices.append((sum(vals) / len(vals), c))
        if len(prices) < 2:
            sys.exit(f"Could not locate bid/ask columns. first={first!r}")
        prices.sort()
        get_b, get_a = itemgetter(prices[0][1]), itemgetter(prices[-1][1])
    return array("d", map(float, map(get_b, raw))), array("d", map(float, map(get_a, raw)))


def load():
    bid, ask, bounds = array("d"), array("d"), []
    for name, tag, num, approx in MONTHS:
        path = find_file(tag, num)
        with open(path, "rb") as fh:
            raw = pickle.load(fh)
        b, a = columns(raw)
        del raw
        if abs(len(b) - approx) > 0.05 * approx:
            sys.exit(f"{path}: {len(b):,} ticks; expected ~{approx:,}.")
        bounds.append((name, len(bid), len(bid) + len(b)))
        bid.extend(b)
        ask.extend(a)
        print(f"  {name}: {len(b):>9,}  {path}")
    note = "OK" if len(bid) == EXPECTED_TOTAL else f"!! expected {EXPECTED_TOTAL:,}"
    print(f"  Total: {len(bid):,}  {note}")
    return bid, ask, bounds


def moving_average(prefix, window):
    scale = 1.0 / (2000.0 * window)
    out = array("d", [0.0]) * (window - 1)
    out.extend((hi - lo) * scale for hi, lo in zip(prefix[window:], prefix))
    return out


def self_test(two_mid, m900, m300):
    rng = random.Random(43)
    worst, broken = 0.0, 0
    for _ in range(400):
        t = rng.randrange(WARMUP, len(two_mid))
        for window, line in ((900, m900), (300, m300)):
            direct = sum(two_mid[t - window + 1:t + 1]) / (2000.0 * window)
            worst = max(worst, abs(direct - line[t]))
        step = sum(two_mid[t - 899:t + 1]) - sum(two_mid[t - 900:t])
        broken += step != two_mid[t] - two_mid[t - 900]
    if worst > 1e-6 or broken:
        sys.exit(f"self_test failed: err={worst:.2e}, broken={broken}")
    print(f"  self_test MAs: OK (max err {worst:.1e} USD)")


def count_pulses(series, level, lo, hi):
    count, live, half = 0, False, level // 2
    for v in series[lo:hi]:
        size = abs(v)
        if live:
            live = size >= half
        elif size >= level:
            count, live = count + 1, True
    return count


def turning_points(line, start, delta):
    out, state = [], 0
    hi = lo = line[start]
    hi_i = lo_i = start
    for i, v in enumerate(line[start:], start):
        if state == 1:
            if v > hi:
                hi, hi_i = v, i
            elif v <= hi - delta:
                out.append((i, -1, hi_i))
                state, lo, lo_i = -1, v, i
        elif state == -1:
            if v < lo:
                lo, lo_i = v, i
            elif v >= lo + delta:
                out.append((i, 1, lo_i))
                state, hi, hi_i = 1, v, i
        else:
            if v > hi:
                hi, hi_i = v, i
            if v < lo:
                lo, lo_i = v, i
            if v <= hi - delta:
                out.append((i, -1, hi_i))
                state, lo, lo_i = -1, v, i
            elif v >= lo + delta:
                out.append((i, 1, lo_i))
                state, hi, hi_i = 1, v, i
    return out


def fast_exit(line, sig, end, d, delta):
    ext = line[sig]
    if d < 0:
        for j in range(sig + 1, end):
            v = line[j]
            if v < ext:
                ext = v
            elif v >= ext + delta:
                return j
    else:
        for j in range(sig + 1, end):
            v = line[j]
            if v > ext:
                ext = v
            elif v <= ext - delta:
                return j
    return end


def build_trades(market, points, delta, mode):
    bid, ask, two_mid, m900, m300, gs, move = market
    trades = []
    for k in range(1, len(points) - 1):
        prev_sig, _, prev_ext = points[k - 1]
        sig, d, ext = points[k]
        out = points[k + 1][0]
        if mode == "X300":
            out = fast_exit(m300, sig, out, d, delta)
        e, x = sig + 1, out + 1
        if x >= len(bid):
            break
        if d < 0:
            side, entry, near, far = ask[e:x + 1], bid[e], max, min
            pnl, mfe, mae = entry - side[-1], entry - min(side), entry - max(side)
            inner = max(map(sub, side, accumulate(side, min)))
            sign = max(gs[prev_sig:sig + 1]) >= GS_LEVEL
            push = max(move[prev_sig:sig + 1]) >= MOVE_LEVEL
        else:
            side, entry, near, far = bid[e:x + 1], ask[e], min, max
            pnl, mfe, mae = side[-1] - entry, max(side) - entry, min(side) - entry
            inner = max(map(sub, accumulate(side, max), side))
            sign = min(gs[prev_sig:sig + 1]) <= -GS_LEVEL
            push = min(move[prev_sig:sig + 1]) <= -MOVE_LEVEL
        before = two_mid[prev_sig:e + 1]
        a_val = near(before)
        a_idx = prev_sig + before.index(a_val)
        after = two_mid[a_idx:x + 1]
        b_val = far(after)
        trades.append({
            "e": e, "d": d, "dur": x - e, "pnl": pnl, "mfe": mfe, "mae": mae, "inner": inner,
            "gross": d * (two_mid[x] - two_mid[e]) / 2000.0,
            "swing": abs(a_val - b_val) / 2000.0,
            "lost_in": abs(a_val - two_mid[e]) / 2000.0,
            "lost_out": abs(two_mid[x] - b_val) / 2000.0,
            "wave": after.index(b_val),
            "height": abs(m900[ext] - m900[prev_ext]),
            "length": ext - prev_ext,
            "sign": sign, "move": push,
        })
    return trades


def avg(rows, key):
    return sum(tr[key] for tr in rows) / len(rows)


def mean_t(values):
    n = len(values)
    if n < 2:
        return (values[0] if n else 0.0), 0.0
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    return mean, (mean / math.sqrt(var / n) if var > 0 else 0.0)


def profit_factor(net):
    win = sum(v for v in net if v > 0)
    loss = -sum(v for v in net if v < 0)
    return win / loss if loss > 0 else math.inf


def float_drawdown(rows, cost):
    closed = peak = worst = 0.0
    for tr in rows:
        worst = max(worst, peak - (closed + tr["mae"] - cost), tr["inner"])
        peak = max(peak, closed + tr["mfe"] - cost)
        closed += tr["pnl"] - cost
        peak = max(peak, closed)
    return worst


def print_anatomy(sets, start):
    print("\n[1] Anatomy (avg USD per trade, Oct-Dec, exit X900)")
    print(f"{'delta':>5} {'N':>6} {'swing':>7} {'lost_in':>8} {'lost_out':>9} {'kept':>7} {'kept%':>6} {'wave<900':>9}")
    for delta in DELTAS:
        rows = [tr for tr in sets[delta, "X900"] if tr["e"] >= start]
        if not rows:
            continue
        swing, kept = avg(rows, "swing"), avg(rows, "gross")
        short = 100.0 * sum(tr["wave"] < 900 for tr in rows) / len(rows)
        print(f"{delta:5.2f} {len(rows):6d} {swing:7.2f} {avg(rows, 'lost_in'):8.2f} {avg(rows, 'lost_out'):9.2f} "
              f"{kept:+7.2f} {100.0 * kept / swing:5.1f}% {short:8.1f}%")

    print(f"\n[2] delta={MAIN_DELTA:.2f} by actual wave length (diagnostic only)")
    rows = [tr for tr in sets[MAIN_DELTA, "X900"] if tr["e"] >= start]
    for lo, hi in ((0, 900), (900, 1800), (1800, 3600), (3600, math.inf)):
        part = [tr for tr in rows if lo <= tr["wave"] < hi]
        if part:
            print(f"  {lo:>5} .. {hi:<5} N={len(part):<6} swing={avg(part, 'swing'):6.2f}  kept={avg(part, 'gross'):+6.2f}")


def print_matrix(sets, bounds):
    start = bounds[1][1]
    print("\n[3] Trade matrix, Oct-Dec, 0.01 lot (gross/tr is before spread/comm)")
    print(f"{'delta':>5} {'exit':<4} {'group':<8} {'N':>5} {'WR%':>5} {'ticks':>6} {'gross/tr':>8} {'net/tr':>7} "
          f"{'t':>5} {'PF5L':>5} {'PF.50':>5} {'net5L':>9} {'net.50':>9} {'net5.00':>10} {'DD$':>7} {'DD%':>5} "
          f"{'Oct':>8} {'Nov':>8} {'Dec':>8}")
    passed = []
    for (delta, mode), trades in sets.items():
        for label, keep in GROUPS:
            rows = [tr for tr in trades if tr["e"] >= start and keep(tr)]
            name = f"{delta:5.2f} {mode:<4} {label:<8}"
            if len(rows) < 10:
                print(f"{name} {len(rows):5d}   insufficient sample")
                continue
            net = [tr["pnl"] - COST_LOT for tr in rows]
            half = [tr["pnl"] - COST_HALF for tr in rows]
            five = sum(tr["pnl"] - COST_FIVE for tr in rows)
            mean_net, t_net = mean_t(net)
            months = [sum(v for tr, v in zip(rows, net) if lo <= tr["e"] < hi) for _, lo, hi in bounds[1:]]
            dd = float_drawdown(rows, COST_LOT)
            win = 100.0 * sum(v > 0 for v in net) / len(net)
            print(f"{name} {len(rows):5d} {win:5.1f} {avg(rows, 'dur'):6.0f} {avg(rows, 'gross'):+8.2f} "
                  f"{mean_net:+7.2f} {t_net:+5.1f} {profit_factor(net):5.2f} {profit_factor(half):5.2f} "
                  f"{sum(net):+9.2f} {sum(half):+9.2f} {five:+10.2f} {dd:7.2f} {100.0 * dd / EQUITY:5.1f} "
                  + " ".join(f"{m:+8.2f}" for m in months))
            if len(rows) >= 100 and t_net >= 2.8 and min(months) > 0 and sum(half) > 0:
                passed.append(name.strip())
    return passed


def print_quartiles(trades, start):
    print(f"\n[4] Previous MA900 wave predicting next wave (delta={MAIN_DELTA:.2f}, X900, Sep edges -> Oct-Dec)")
    train = [tr for tr in trades if tr["e"] < start]
    test = [tr for tr in trades if tr["e"] >= start]
    if len(train) < 8:
        print("  insufficient train sample")
        return
    for key in ("height", "length"):
        vals = sorted(tr[key] for tr in train)
        edges = [0.0, *(vals[len(vals) * q // 4] for q in (1, 2, 3)), math.inf]
        print(f"{key:<7} {'from':>9} {'to':>9} {'N':>5} {'swing':>7} {'gross/tr':>8} {'net/tr':>7} {'t':>5} {'PF5L':>5}")
        for q in range(4):
            rows = [tr for tr in test if edges[q] <= tr[key] < edges[q + 1]]
            if len(rows) < 10:
                continue
            net = [tr["pnl"] - COST_LOT for tr in rows]
            mean_net, t_net = mean_t(net)
            print(f"Q{q + 1:<6} {edges[q]:9.2f} {edges[q + 1]:9.2f} {len(rows):5d} {avg(rows, 'swing'):7.2f} "
                  f"{avg(rows, 'gross'):+8.2f} {mean_net:+7.2f} {t_net:+5.1f} {profit_factor(net):5.2f}")


def print_drift(trades, two_mid, start):
    print(f"\n[5] Fixed-horizon drift in trade direction (no exit rule), delta={MAIN_DELTA:.2f}")
    print(f"{'group':<8} " + " ".join(f"{h:>13}" for h in HORIZONS))
    for label, keep in GROUPS:
        events = [(tr["e"], tr["d"]) for tr in trades if tr["e"] >= start and keep(tr)]
        cells = []
        for h in HORIZONS:
            moves, free = [], 0
            for e, d in events:
                if e >= free and e + h < len(two_mid):
                    moves.append(d * (two_mid[e + h] - two_mid[e]) / 2000.0)
                    free = e + h
            mean, t = mean_t(moves)
            cells.append(f"{mean:+6.2f} ({t:+4.1f})" if len(moves) >= 10 else f"{'--':>13}")
        print(f"{label:<8} " + " ".join(cells))


def main():
    t0 = time.time()
    print("Loading data:")
    bid, ask, bounds = load()
    print(f"  Avg spread: {(sum(ask) - sum(bid)) / len(bid):.3f} USD | ask<bid: {sum(map(lt, ask, bid)):,}")

    two_mid = array("q", (round((b + a) * 1000.0) for b, a in zip(bid, ask)))
    prefix = array("q", accumulate(two_mid, initial=0))
    m900, m300 = moving_average(prefix, 900), moving_average(prefix, 300)
    self_test(two_mid, m900, m300)

    signs = array("i", [0])
    signs.extend((x > y) - (x < y) for x, y in zip(two_mid[1:], two_mid))
    sign_prefix = array("i", accumulate(signs, initial=0))
    gs = array("i", [0]) * 999
    gs.extend(map(sub, sign_prefix[1000:], sign_prefix))

    move = array("i", [0]) * 1000
    move.extend(map(sub, two_mid[1000:], two_mid))

    print("\n[0] Independent pulse counts (ref: Phase 41 had ~1,260 trades)")
    for label, series, level in (("GS-SIGN", gs, GS_LEVEL), ("GS-MOVE", move, MOVE_LEVEL)):
        counts = [count_pulses(series, level, lo, hi) for _, lo, hi in bounds]
        cells = "  ".join(f"{b[0]}={c}" for b, c in zip(bounds, counts))
        print(f"  {label}: {cells}  total={sum(counts)}")

    market = (bid, ask, two_mid, m900, m300, gs, move)
    sets = {}
    for delta in DELTAS:
        points = turning_points(m900, WARMUP, delta)
        for mode in ("X900", "X300"):
            sets[delta, mode] = build_trades(market, points, delta, mode)

    start = bounds[1][1]
    print_anatomy(sets, start)
    passed = print_matrix(sets, bounds)
    print_quartiles(sets[MAIN_DELTA, "X900"], start)
    print_drift(sets[MAIN_DELTA, "X900"], two_mid, start)

    print("\nResult:")
    if passed:
        for name in passed:
            print(f"  PASS: {name}")
    else:
        print("  NO ROW passed (N>=100, t>=2.8, all 3 OOS months >0, net@0.50 >0).")
    print(f"({time.time() - t0:.1f}s)")


if __name__ == "__main__":
    main()
