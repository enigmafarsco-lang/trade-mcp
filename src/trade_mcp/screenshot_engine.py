"""XAUUSD engine built from the four screenshot strategies (pure Python, no pandas/numpy).

Shapes covered (from the uploaded screenshots):
  b2/b3/b4  EMA10 (red) / EMA20 (blue) colour rule on M2: only longs when EMA10 > EMA20,
            only shorts when EMA10 < EMA20, no trade when the lines are interwoven.
            Pullback entry: candle touches the slow (or fast) EMA and closes back above both
            lines (a "خرید اسکلپ" candle). Exit when the colour flips.                 -> color_pullback
  b1        VWAP + EMA: short when a bar closes below VWAP and EMA; exit when it closes above
            both. The long mirror is implied by the chart but is not drawn; it is included and
            flagged as an extension.                                                    -> vwap_cross
  a1        M5 chart: BO POINT (close beyond the last confirmed swing high/low), the second
            entry after the break ("2nd buy"/"2nd sell" retest), breakeven ("be") and the red
            long-term MA as a macro bias filter.                                       -> structure_bo
  Not implemented (labels with no definition in the screenshots): BCH, TR, MM, DB, w, ch, ioi.

Rules (same as the rest of the project): signals use closed bars only; an entry fills at the OPEN of
the next bar; spread is paid on entry and exit; one position at a time; entries are skipped in the
21:00-22:30 UTC rollover window. Exits: stop-loss, take-profit at rr x risk, optional breakeven, and
an optional signal exit (colour flip / close back through both lines) filled at the next bar's open.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass, field

from trade_mcp.engines import (
    TF_STEPS,
    Bar,
    Options,
    Result,
    Trade,
    _bar_spread,
    _daily_vwap,
    in_rollover,
    resample,
)

ENGINES = ("color_pullback", "vwap_cross", "structure_bo")
STOP_PAD = 0.05  # buy stop placed this far above the signal high (sell stop below the low)


@dataclass(frozen=True)
class ScreenOpts:
    engine: str = "color_pullback"
    tf: str = "M2"  # b2: the chart is on M2
    ema_fast: int = 10  # b2: red line
    ema_slow: int = 20  # b2: blue line
    touch_mode: str = "slow"  # "slow" = low touches EMA20; "fast" = low touches EMA10
    exit_mode: str = "colour"  # "colour" = exit when EMA10/EMA20 colour flips; "none" = SL/TP only
    tangle_atr: float = 0.10  # |EMA10-EMA20| below this x ATR = interwoven
    tangle_lookback: int = 10  # EMA10/EMA20 crossing at least twice in N bars = interwoven
    vwap_ema: int = 20  # b1 gives no period; 20 is an assumption
    vwap_anchor_hour: int = 22  # fixed VWAP anchor (project decision)
    pivot_k: int = 3  # swing fractal half-width for BO POINT (a1)
    bo_entry: str = "both"  # "break" | "retest" | "both" (a1: BO POINT and 2nd entry)
    retest_tol_atr: float = 0.20
    macro_tf: str = "M5"  # a1: red line on M5
    macro_ema: int = 200  # 0 disables the macro bias filter
    sl_atr: float = 1.0
    rr: float = 2.0
    be_r: float | None = None  # a1 "be": move stop to entry after this many R in profit
    spread_model: str = "measured25"  # "flat" | "measured" (2026) | "measured25" (2025)
    flat_spread: float = 0.25
    block_rollover: bool = True
    atr_period: int = 14
    entry_mode: str = "next_open"  # "next_open" (project rule) | "stop" (variant: buy stop above signal high)
    stop_valid_bars: int = 2  # a stop order that is not hit within this many bars is cancelled
    high2: bool = False  # color_pullback: enter only on the 2nd pullback of a colour leg ("High 2")
    use_ioi: bool = True  # structure_bo: inside-outside-inside trigger
    use_mm: bool = True  # structure_bo: measured-move target for BO breakouts


def ema(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n  # SMA seed
    out[n - 1] = e
    for i in range(n, len(values)):
        e += k * (values[i] - e)
        out[i] = e
    return out


def atr(bars: list[Bar], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    prev_close = None
    trs: list[float] = []
    a: float | None = None
    for i, b in enumerate(bars):
        tr = b.high - b.low if prev_close is None else max(b.high - b.low, abs(b.high - prev_close), abs(b.low - prev_close))
        prev_close = b.close
        if a is None:
            trs.append(tr)
            if len(trs) == n:
                a = sum(trs) / n
                out[i] = a
        else:
            a = (a * (n - 1) + tr) / n
            out[i] = a
    return out


def _macro_index(tf_bars: list[Bar], macro_bars: list[Bar], macro_tf: str) -> list[int]:
    """Index of the last macro bar that is complete at each tf bar's open (-1 if none)."""
    step = TF_STEPS[macro_tf.upper()]
    ends = [b.ts + step for b in macro_bars]
    return [bisect.bisect_right(ends, b.ts) - 1 for b in tf_bars]


@dataclass
class Plan:
    sig: list[int] = field(default_factory=list)  # +1 long, -1 short, 0 none (decided on closed bar i)
    ex_long: list[bool] = field(default_factory=list)  # exit a long at next bar open
    ex_short: list[bool] = field(default_factory=list)
    trigger: list[float | None] = field(default_factory=list)  # stop-entry price; None = next bar open
    tp_override: list[float | None] = field(default_factory=list)  # explicit target (e.g. measured move)


def build_plan(m1: list[Bar], o: ScreenOpts) -> tuple[list[Bar], list[float | None], Plan]:
    if o.engine not in ENGINES:
        raise ValueError(f"unknown screenshot engine '{o.engine}'")
    tf_bars = resample(m1, o.tf)
    n = len(tf_bars)
    closes = [b.close for b in tf_bars]
    a = atr(tf_bars, o.atr_period)
    plan = Plan([0] * n, [False] * n, [False] * n, [None] * n, [None] * n)

    macro = None
    if o.macro_ema:
        mbars = resample(m1, o.macro_tf)
        mema = ema([b.close for b in mbars], o.macro_ema)
        idx = _macro_index(tf_bars, mbars, o.macro_tf)
        macro = [(mema[k] if k >= 0 else None) for k in idx]

    def macro_ok(i: int, side: int) -> bool:
        if macro is None:
            return True
        m = macro[i]
        if m is None:
            return False
        return closes[i] > m if side > 0 else closes[i] < m

    if o.engine == "color_pullback":
        ef = ema(closes, o.ema_fast)
        es = ema(closes, o.ema_slow)
        leg, touches = 0, 0
        need = 2 if o.high2 else 1
        for i in range(n):
            if ef[i] is None or es[i] is None or a[i] is None:
                continue
            b = tf_bars[i]
            colour = 1 if ef[i] > es[i] else -1
            if colour != leg:  # a new colour leg starts; pullbacks are counted per leg
                leg, touches = colour, 0
            # interwoven: lines nearly on top of each other, or crossed twice recently
            crosses = 0
            for j in range(max(1, i - o.tangle_lookback + 1), i + 1):
                if None not in (ef[j], es[j], ef[j - 1], es[j - 1]) and (ef[j] - es[j]) * (ef[j - 1] - es[j - 1]) < 0:
                    crosses += 1
            tangled = abs(ef[i] - es[i]) < o.tangle_atr * a[i] or crosses >= 2
            touch = es[i] if o.touch_mode == "slow" else ef[i]
            long_pb = colour > 0 and not tangled and b.low <= touch and b.close > ef[i] and b.close > es[i] and b.close > b.open
            short_pb = colour < 0 and not tangled and b.high >= touch and b.close < ef[i] and b.close < es[i] and b.close < b.open
            if long_pb or short_pb:
                touches += 1
            if long_pb and touches >= need and macro_ok(i, 1):
                plan.sig[i] = 1
                plan.trigger[i] = b.high + STOP_PAD if o.entry_mode == "stop" else None
            elif short_pb and touches >= need and macro_ok(i, -1):
                plan.sig[i] = -1
                plan.trigger[i] = b.low - STOP_PAD if o.entry_mode == "stop" else None
            if o.exit_mode == "colour":
                plan.ex_long[i] = colour < 0
                plan.ex_short[i] = colour > 0

    elif o.engine == "vwap_cross":
        vw = _daily_vwap(tf_bars, o.vwap_anchor_hour)
        e = ema(closes, o.vwap_ema)
        below = [None if (vw[i] is None or e[i] is None) else (closes[i] < vw[i] and closes[i] < e[i]) for i in range(n)]
        above = [None if (vw[i] is None or e[i] is None) else (closes[i] > vw[i] and closes[i] > e[i]) for i in range(n)]
        for i in range(1, n):
            if below[i] is None or above[i] is None or below[i - 1] is None or above[i - 1] is None:
                continue
            if below[i] and not below[i - 1] and macro_ok(i, -1):
                plan.sig[i] = -1
            if above[i] and not above[i - 1] and macro_ok(i, 1):
                plan.sig[i] = 1
            plan.ex_short[i] = bool(above[i])
            plan.ex_long[i] = bool(below[i])

    else:  # structure_bo
        ef = ema(closes, o.ema_fast)
        es = ema(closes, o.ema_slow)
        k = o.pivot_k
        last_hi = last_lo = None
        broken_hi = broken_lo = True
        bo_dir, bo_level, retest_open = 0, 0.0, False
        for i in range(n):
            b = tf_bars[i]
            if a[i] is None:
                continue
            # a pivot at p = i-k is confirmed only once bar i has closed (no look-ahead)
            p = i - k
            if p - k >= 0:
                win = tf_bars[p - k : p + k + 1]
                if tf_bars[p].high == max(x.high for x in win):
                    last_hi, broken_hi = tf_bars[p].high, False
                if tf_bars[p].low == min(x.low for x in win):
                    last_lo, broken_lo = tf_bars[p].low, False
            tol = o.retest_tol_atr * a[i]
            # breakouts (BO POINT)
            if last_hi is not None and not broken_hi and b.close > last_hi:
                broken_hi = True
                bo_dir, bo_level, retest_open = 1, last_hi, True
                if o.bo_entry in ("break", "both") and macro_ok(i, 1):
                    plan.sig[i] = 1
                    if o.use_mm and last_lo is not None:
                        plan.tp_override[i] = last_hi + (last_hi - last_lo)  # measured move: breakout + leg 1
                    continue
            if last_lo is not None and not broken_lo and b.close < last_lo:
                broken_lo = True
                bo_dir, bo_level, retest_open = -1, last_lo, True
                if o.bo_entry in ("break", "both") and macro_ok(i, -1):
                    plan.sig[i] = -1
                    if o.use_mm and last_hi is not None:
                        plan.tp_override[i] = last_lo - (last_hi - last_lo)
                    continue
            # inside-outside-inside (a1): outside bar at i-1 engulfs base i-2, inside bar i sits in i-1.
            # Stop order beyond the inside bar, in the direction of the EMA colour.
            if o.use_ioi and plan.sig[i] == 0 and i >= 2 and ef[i] is not None and es[i] is not None:
                p1, p2 = tf_bars[i - 1], tf_bars[i - 2]
                outside = p1.high > p2.high and p1.low < p2.low
                inside = b.high < p1.high and b.low > p1.low
                if outside and inside:
                    colour = 1 if ef[i] > es[i] else -1
                    if colour > 0 and macro_ok(i, 1):
                        plan.sig[i], plan.trigger[i] = 1, b.high
                    elif colour < 0 and macro_ok(i, -1):
                        plan.sig[i], plan.trigger[i] = -1, b.low
            # second entry: retest of the broken level that holds ("2nd buy" / "2nd sell")
            if retest_open and o.bo_entry in ("retest", "both"):
                if bo_dir > 0:
                    if b.close < bo_level - tol:
                        retest_open = False  # failed break
                    elif b.low <= bo_level + tol and b.close > bo_level and b.close > b.open and macro_ok(i, 1):
                        plan.sig[i] = 1
                        retest_open = False
                else:
                    if b.close > bo_level + tol:
                        retest_open = False
                    elif b.high >= bo_level - tol and b.close < bo_level and b.close < b.open and macro_ok(i, -1):
                        plan.sig[i] = -1
                        retest_open = False

    return tf_bars, a, plan


def simulate(tf_bars: list[Bar], a: list[float | None], plan: Plan, o: ScreenOpts) -> list[Trade]:
    opts = Options(spread_model=o.spread_model)
    trades: list[Trade] = []
    n = len(tf_bars)
    i = 0
    while i < n - 1:
        s = plan.sig[i]
        if s == 0 or a[i] is None:
            i += 1
            continue
        side = s
        trig = plan.trigger[i] if plan.trigger else None
        if trig is None:
            ent = i + 1
            raw = tf_bars[ent].open
        else:  # stop order: filled at the trigger (or the open if it gapped through) within the valid window
            ent, raw = None, 0.0
            for j in range(i + 1, min(n, i + 1 + o.stop_valid_bars)):
                b = tf_bars[j]
                if side > 0 and b.high >= trig:
                    ent, raw = j, max(b.open, trig)
                    break
                if side < 0 and b.low <= trig:
                    ent, raw = j, min(b.open, trig)
                    break
            if ent is None:
                i += 1
                continue
        if o.block_rollover and in_rollover(tf_bars[ent].ts):
            i += 1
            continue
        sp = _bar_spread(opts, tf_bars[ent].ts, o.flat_spread)
        e = raw + side * sp / 2  # ask on buys, bid on sells
        risk = o.sl_atr * a[i]
        sl = e - side * risk
        tp = e + side * o.rr * risk
        tp_ov = plan.tp_override[i] if plan.tp_override else None
        if tp_ov is not None and (tp_ov - e) * side > 0:  # explicit target only if it is on the right side
            tp = tp_ov
        mfe = mae = 0.0
        be_done = False
        pending = False
        exit_px = None
        reason = ""
        j = ent
        while j < n:
            b = tf_bars[j]
            if pending:
                exit_px = b.open - side * sp / 2
                reason = "signal_exit"
                break
            fav = (b.high - e) if side > 0 else (e - b.low)
            adv = (e - b.low) if side > 0 else (b.high - e)
            mfe, mae = max(mfe, fav), max(mae, adv)
            hit_sl = b.low <= sl if side > 0 else b.high >= sl
            hit_tp = b.high >= tp if side > 0 else b.low <= tp
            if hit_sl:  # stop first when both are inside one bar (conservative)
                exit_px = sl - side * sp / 2
                reason = "breakeven" if be_done else "stop"
                break
            if hit_tp:
                exit_px = tp - side * sp / 2
                reason = "target"
                break
            if o.be_r and not be_done and mfe >= o.be_r * risk:
                sl = e
                be_done = True
            if (side > 0 and plan.ex_long[j]) or (side < 0 and plan.ex_short[j]):
                pending = True
            j += 1
        if exit_px is None:  # still open at the end of data
            break
        pnl = side * (exit_px - e)
        trades.append(
            Trade(
                side="long" if side > 0 else "short",
                entry_ts=tf_bars[ent].ts,
                entry=e,
                exit_ts=tf_bars[j].ts,
                exit=exit_px,
                reason=reason,
                pnl=pnl,
                sig_ts=tf_bars[i].ts,
                atr=a[i],
                sl=e - side * risk,
                tp=tp,
                gross=pnl + sp,
                spread_cost=sp,
                mfe=mfe,
                mae=mae,
                bars_held=j - ent,
            )
        )
        i = j
    return trades


def run_screen_engine(m1: list[Bar], o: ScreenOpts) -> Result:
    tf_bars, a, plan = build_plan(m1, o)
    res = Result(engine=o.engine, timeframe=o.tf.upper())
    res.trades = simulate(tf_bars, a, plan, o)
    return res
