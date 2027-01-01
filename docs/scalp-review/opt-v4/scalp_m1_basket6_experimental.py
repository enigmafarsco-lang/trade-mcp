"""R56 — «زوج دم مستقل» (پیشنهاد کاربر): لگ آخر سبد با تقاطع بسته نمی‌شود؛ با همان شرطِ
بازشدنِ لگ‌های سبد باز می‌ماند/بسته می‌شود ولی لاتش بزرگ‌تر است (tail_indep + tail_lot_mult).

سبد M1 — نسخهٔ ۵ (R55): «چگالی ورود تابع سن روند».

افزودهٔ R55 (بقیهٔ رفتار عیناً R54 = R52 است):
  **چگالی ورود در ابتدای روند بیشتر و در ادامهٔ روند کمتر است.**

  * «سن روند» = `age = j − run_start[j]` که `run_start` نخستین کندلِ رنگِ فعلی
    روی M2 است (یک بایت، کاملاً علّی).
  * `burst_legs`: سقف لگ‌های مجاز در هر **کندل** به‌عنوان تابع سن:
        dens(age) = clamp(ceil(entry_burst − entry_decay × age), 1, entry_burst)
    یعنی در `age=0` تا `entry_burst` لگ در یک کندل مجاز است و با گذشت سن کم می‌شود.
  * `burst_window`: بعد از این تعداد کندل از ابتدای روند، `dens` به ۱ می‌رسد.
  * `burst_min_btw`: لگ‌های اضافی در یک کندل (بعد از اولی) باید حداقل این فاصله را
    از هم داشته باشند (۰ = همان کندل).
  * `burst_widen_atr`: در حالت burst، شرط بازشدن فاصلهٔ خطوط `widen_atr` صفر می‌شود
    (وگرنه در ابتدای روند که فاصله کوچک است، لگ دوم هرگز باز نمی‌شود).
  * `burst_need_fl`: شرط «سبد در سود نباشد» (fl ≤ 0) برای لگ‌های اضافی؛ و
    `burst_profit_gate`: در `age < burst_window` گیت `profit_gate` خاموش است.
  * `max_legs_per_trend`: سقف کل لگ‌ها در یک روند (جلوگیری از انباشت).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from typing import Any, Sequence

from trade_mcp import scalp_motor as sm
from trade_mcp.scalp_motor import Bar
from trade_mcp.scalp_m1_basket import build_m1
from trade_mcp.scalp_m1_basket2 import (
    arm_m2, m1_index_rows, m1_triggers, m1_trigger_on_m2, _at,
)

LADDER_R54 = (0.06, 0.05, 0.04, 0.03, 0.02, 0.01)

RULE_NAMES = ("colour", "ema2_close", "trail_atr", "tp_atr", "sl_atr", "grad_flip",
              "tail_cross", "m1_colour", "lock_atr", "time_stop")


@dataclass(frozen=True)
class B3Opts:
    # --- ورود (همان R52)
    m1_seconds: int = 60
    m1_ema_fast: int = 10
    m1_ema_slow: int = 20
    m1_atr_period: int = 14
    m1_gap_abs: float = 0.0
    m1_tangle_atr: float = 0.3
    m1_clear_bars: int = 0
    m1_any_inside: bool = True
    arm_lo: float = 0.6
    use_h1: bool = True
    h1_ema: int = 21
    h1_slope_bars: int = 31
    # --- سبد
    max_legs: int = 4
    gap_bars: tuple[int, ...] = (1, 3, 6)
    widen_atr: float = 0.25
    space_atr: float = 0.6
    max_run_atr: float = 4.0
    max_basket_bars: int = 20
    profit_gate: bool = True
    m1_leg_trigger: bool = True
    one_basket_per_leg: bool = True
    rearm_bars: int = 0
    # --- خروج: نردبان قاعده‌ها به‌ازای هر لگ
    leg_rules: tuple[str, ...] = ("ema2_close", "trail_atr", "trail_atr", "trail_atr")
    tail_cross: bool = True           # آخرین لگ سبد چندلگی تا تقاطع می‌ماند
    tail_requires_pair: bool = True   # سبد تک‌لگی: استثنا نه
    trail_atr: float = 1.5
    tp_atr: float = 2.0
    sl_atr: float = 1.5
    lock_arm_atr: float = 1.0   # قاعدهٔ lock_atr: از این سود به بعد تریل فعال شود
    time_stop_bars: int = 12    # قاعدهٔ time_stop: بستن لگ بعد از این تعداد کندل
    lots: tuple[float, ...] = (0.02, 0.02, 0.02, 0.02)
    # --- R54: لات متغیر / نجات‌دهنده و استپ کل سبد
    lot_mode: str = "flat"            # flat | ladder | rescue
    lot_min: float = 0.01
    lot_max: float = 0.06
    lot_step: float = 0.01
    rescue_min_gain_atr: float = 0.15  # اگر |price−BE| کمتر از این×ATR بود، لگ نجات نه
    basket_sl_atr: float = 0.0         # ۰ = خاموش؛ حد ضرر کل سبد روی زیان شناور
    # --- R55: چگالی ورود تابع سن روند
    entry_burst: int = 1                # بیشترین لگ در یک کندل در ابتدای روند
    entry_decay: float = 0.25           # کاهش تراکم با سن (لگ بر کندل)
    burst_window: int = 0               # ۰ = خودکار (ceil((burst−1)/decay))
    burst_min_btw: int = 0              # حداقل فاصلهٔ کندلی بین لگ‌های اضافی
    burst_widen_atr: bool = True        # در burst، widen_atr اعمال نشود
    burst_need_fl: bool = False         # لگ اضافی فقط اگر سبد در سود نباشد (fl ≤ 0)
    burst_profit_gate: bool = True      # در burst، profit_gate خاموش شود
    max_legs_per_trend: int = 0         # ۰ = بی‌سقف
    burst_intra: bool = False           # چند لگ روی یک کندل M2، هر یک با تریگر M1 خودش
    # --- R56: زوج دم مستقل
    tail_indep: bool = False            # ۱ = منطق «زوج دم» عوض می‌شود
    tail_lot_mult: float = 1.5          # لات لگ آخر = لات همان لگ × این ضریب
    tail_lot_abs: float = 0.0           # اگر >۰: لات مطلق لگ آخر (اولویت دارد)
    tail_hedge: bool = False            # ۱ = منطق «زوج دم مهاجر» (مثل موتور اصلی): در تقاطع،
                                        #     لگ آخر بسته نمی‌شود؛ معاملهٔ عکس با لات بزرگ‌تر باز می‌شود

    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, default=str)


def parse_b3(payload: dict[str, Any]) -> B3Opts:
    d = B3Opts()

    def num(k: str, dv: float, lo: float, hi: float) -> float:
        try:
            v = float(payload.get(k, dv))
        except (TypeError, ValueError):
            v = dv
        return max(lo, min(hi, v))

    def tup(k: str, dv: tuple, cast=float) -> tuple:
        v = payload.get(k)
        if isinstance(v, (list, tuple)) and v:
            try:
                return tuple(cast(x) for x in v)
            except (TypeError, ValueError):
                return dv
        return dv

    rules = payload.get("leg_rules")
    if isinstance(rules, (list, tuple)) and rules:
        rules = tuple(str(x) for x in rules if str(x) in RULE_NAMES)
        if not rules:
            rules = d.leg_rules
    else:
        rules = d.leg_rules
    return B3Opts(
        m1_seconds=int(num("m1_seconds", d.m1_seconds, 15, 900)),
        m1_ema_fast=int(num("m1_ema_fast", d.m1_ema_fast, 2, 500)),
        m1_ema_slow=int(num("m1_ema_slow", d.m1_ema_slow, 2, 1000)),
        m1_atr_period=int(num("m1_atr_period", d.m1_atr_period, 2, 200)),
        m1_gap_abs=num("m1_gap_abs", d.m1_gap_abs, 0.0, 200.0),
        m1_tangle_atr=num("m1_tangle_atr", d.m1_tangle_atr, 0.0, 10.0),
        m1_clear_bars=int(num("m1_clear_bars", d.m1_clear_bars, 0, 50)),
        m1_any_inside=bool(payload.get("m1_any_inside", d.m1_any_inside)),
        arm_lo=num("arm_lo", d.arm_lo, 0.0, 200.0),
        use_h1=bool(payload.get("use_h1", d.use_h1)),
        h1_ema=int(num("h1_ema", d.h1_ema, 2, 500)),
        h1_slope_bars=int(num("h1_slope_bars", d.h1_slope_bars, 1, 100)),
        max_legs=int(num("max_legs", d.max_legs, 1, 12)),
        gap_bars=tup("gap_bars", d.gap_bars, int),
        widen_atr=num("widen_atr", d.widen_atr, 0.0, 20.0),
        space_atr=num("space_atr", d.space_atr, 0.0, 20.0),
        max_run_atr=num("max_run_atr", d.max_run_atr, 0.0, 100.0),
        max_basket_bars=int(num("max_basket_bars", d.max_basket_bars, 1, 5000)),
        profit_gate=bool(payload.get("profit_gate", d.profit_gate)),
        m1_leg_trigger=bool(payload.get("m1_leg_trigger", d.m1_leg_trigger)),
        one_basket_per_leg=bool(payload.get("one_basket_per_leg", d.one_basket_per_leg)),
        rearm_bars=int(num("rearm_bars", d.rearm_bars, 0, 5000)),
        leg_rules=rules,
        tail_cross=bool(payload.get("tail_cross", d.tail_cross)),
        tail_requires_pair=bool(payload.get("tail_requires_pair", d.tail_requires_pair)),
        trail_atr=num("trail_atr", d.trail_atr, 0.05, 50.0),
        tp_atr=num("tp_atr", d.tp_atr, 0.05, 50.0),
        sl_atr=num("sl_atr", d.sl_atr, 0.05, 50.0),
        lock_arm_atr=num("lock_arm_atr", d.lock_arm_atr, 0.0, 50.0),
        time_stop_bars=int(num("time_stop_bars", d.time_stop_bars, 1, 5000)),
        lots=tup("lots", d.lots),
        lot_mode=str(payload.get("lot_mode", d.lot_mode)),
        lot_min=num("lot_min", d.lot_min, 0.001, 100.0),
        lot_max=num("lot_max", d.lot_max, 0.001, 100.0),
        lot_step=num("lot_step", d.lot_step, 0.001, 10.0),
        rescue_min_gain_atr=num("rescue_min_gain_atr", d.rescue_min_gain_atr, 0.0, 10.0),
        basket_sl_atr=num("basket_sl_atr", d.basket_sl_atr, 0.0, 50.0),
        entry_burst=int(num("entry_burst", d.entry_burst, 1, 12)),
        entry_decay=num("entry_decay", d.entry_decay, 0.0, 12.0),
        burst_window=int(num("burst_window", d.burst_window, 0, 500)),
        burst_min_btw=int(num("burst_min_btw", d.burst_min_btw, 0, 100)),
        burst_widen_atr=bool(payload.get("burst_widen_atr", d.burst_widen_atr)),
        burst_need_fl=bool(payload.get("burst_need_fl", d.burst_need_fl)),
        burst_profit_gate=bool(payload.get("burst_profit_gate", d.burst_profit_gate)),
        max_legs_per_trend=int(num("max_legs_per_trend", d.max_legs_per_trend, 0, 200)),
        burst_intra=bool(payload.get("burst_intra", d.burst_intra)),
        tail_indep=bool(payload.get("tail_indep", d.tail_indep)),
        tail_lot_mult=num("tail_lot_mult", d.tail_lot_mult, 0.1, 50.0),
        tail_lot_abs=num("tail_lot_abs", d.tail_lot_abs, 0.0, 50.0),
        tail_hedge=bool(payload.get("tail_hedge", d.tail_hedge)),
    )


def _rule_of(bo: B3Opts, k: int, n_legs: int) -> str:
    if bo.tail_cross and k == n_legs - 1 and (n_legs >= 2 or not bo.tail_requires_pair):
        return "tail_cross"
    return str(_at(bo.leg_rules, k, "colour"))


def run_b3(m2: Sequence[Bar], o: sm.ScalpOpts, bo: B3Opts,
           ticks: Sequence[Any] | None = None) -> dict[str, Any]:
    """سبد با خروج مستقل هر لگ."""
    n = len(m2)
    empty = {"baskets": [], "legs": [], "summary": {"trades": 0, "baskets": 0,
                                                    "net_usd": 0.0, "days": 0}}
    if n < 5:
        return empty

    closes = [b.close for b in m2]
    ef = sm.ema(closes, o.ema_fast)
    es = sm.ema(closes, o.ema_slow)
    atr = sm.atr(m2, o.atr_period)
    colour = [0 if (ef[i] is None or es[i] is None) else (1 if ef[i] > es[i] else -1)
              for i in range(n)]
    g1 = sm.gradient(ef, max(1, o.grad_n))
    a1 = sm.rolling(g1, max(1, o.grad_avg_n), "avg")

    arm, gap2 = arm_m2(m2, o, bo)
    m1 = build_m1(ticks, m2, o, bo.m1_seconds)
    rows = m1_index_rows(m1, m2)
    m1s = m1_triggers(m1, bo)
    trig = m1_trigger_on_m2(m1s, rows, bo.m1_any_inside)
    # رنگ M1 در آخرین کندل M1 داخل هر کندل M2 (برای قاعدهٔ خروج سریع M1)
    m1_closes = [b.close for b in m1]
    _ef1 = sm.ema(m1_closes, bo.m1_ema_fast)
    _es1 = sm.ema(m1_closes, bo.m1_ema_slow)
    m1_col = [0] * len(m1)
    for _k in range(len(m1)):
        if _ef1[_k] is not None and _es1[_k] is not None:
            m1_col[_k] = 1 if _ef1[_k] > _es1[_k] else -1
    m1_colour_on_m2 = [0] * n
    for _i2, _idxs in enumerate(rows):
        if _idxs:
            m1_colour_on_m2[_i2] = m1_col[_idxs[-1]]

    spread_measured = o.spread_mode == "measured" and any(b.spread > 1e-9 for b in m2[:50])
    sp_flat = o.flat_spread

    def sp_of(b: Bar) -> float:
        return b.spread if spread_measured else sp_flat

    def leg_exit(j: int, leg: dict, side: int, rule: str, n_legs: int) -> tuple[float, str] | None:
        """قاعدهٔ خروج یک لگ در کندل j ⇒ (قیمت خروج، دلیل) یا None."""
        if j <= leg["bar"]:
            return None
        b = m2[j]
        a = atr[j] or 0.0
        if rule in ("colour", "tail_cross"):
            if colour[j] == -side:
                return (b.close if side > 0 else b.close + sp_of(b)), rule
            return None
        if rule == "ema2_close":
            if es[j] is None:
                return None
            if (side > 0 and b.close < es[j]) or (side < 0 and b.close > es[j]):
                return (b.close if side > 0 else b.close + sp_of(b)), rule
            return None
        if rule == "grad_flip":
            if a1[j] is None or j == 0 or a1[j - 1] is None:
                return None
            if (side > 0 and a1[j] < a1[j - 1]) or (side < 0 and a1[j] > a1[j - 1]):
                return (b.close if side > 0 else b.close + sp_of(b)), rule
            return None
        if rule == "trail_atr":
            if a <= 0:
                return None
            pk = leg["peak"]
            stop = (pk - bo.trail_atr * a) if side > 0 else (pk + bo.trail_atr * a)
            hit = (b.low <= stop) if side > 0 else (b.high >= stop)
            if hit:
                return stop, rule
            return None
        if rule == "tp_atr":
            if a <= 0:
                return None
            lvl = leg["entry"] + side * bo.tp_atr * a
            hit = (b.high >= lvl) if side > 0 else (b.low <= lvl)
            if hit:
                return lvl, rule
            return None
        if rule == "m1_colour":
            if m1_colour_on_m2[j] == -side:
                return (b.close if side > 0 else b.close + sp_of(b)), rule
            return None
        if rule == "time_stop":
            if (j - leg["bar"]) >= bo.time_stop_bars:
                return (b.close if side > 0 else b.close + sp_of(b)), rule
            return None
        if rule == "lock_atr":
            if a <= 0:
                return None
            gain = side * (leg["peak"] - leg["entry"])
            if gain < bo.lock_arm_atr * a:
                return None
            stop = (leg["peak"] - bo.trail_atr * a) if side > 0 else (leg["peak"] + bo.trail_atr * a)
            hit = (b.low <= stop) if side > 0 else (b.high >= stop)
            return (stop, rule) if hit else None
        if rule == "sl_atr":
            if a <= 0:
                return None
            lvl = leg["entry"] - side * bo.sl_atr * a
            hit = (b.low <= lvl) if side > 0 else (b.high >= lvl)
            if hit:
                return lvl, rule
            return None
        return None

    # R55: نخستین کندلِ رنگِ فعلی = «ابتداي روند» و سن روند
    run_start = [0] * n
    for _i in range(n):
        if _i == 0 or colour[_i] != colour[_i - 1] or colour[_i] == 0:
            run_start[_i] = _i
        else:
            run_start[_i] = run_start[_i - 1]
    age = [i - run_start[i] for i in range(n)]
    _bw = bo.burst_window
    if _bw <= 0 and bo.entry_burst > 1 and bo.entry_decay > 0:
        _bw = int(-(-(bo.entry_burst - 1) // bo.entry_decay))  # ceil
    _dens_age = [1] * (max(1, _bw) + 1)
    for _a in range(len(_dens_age)):
        if bo.entry_burst <= 1:
            _dens_age[_a] = 1
        else:
            _v = bo.entry_burst - bo.entry_decay * _a
            _dens_age[_a] = max(1, min(bo.entry_burst, int(-(-_v // 1))))
    dens = [_dens_age[a] if a < len(_dens_age) else 1 for a in age]

    legs_out: list[dict[str, Any]] = []
    baskets: list[dict[str, Any]] = []

    last_exit_bar = -10 ** 9
    last_basket_side = 0

    i = 0
    while i < n - 3:
        side = arm[i]
        if side == 0 or trig[i] != side:
            i += 1
            continue
        if i - last_exit_bar < bo.rearm_bars:
            i += 1
            continue
        if bo.one_basket_per_leg and last_basket_side == side:
            flipped = any(colour[k] == -side for k in range(last_exit_bar + 1, i + 1))
            if not flipped:
                i += 1
                continue
        ent = i + 1
        if ent >= n:
            break

        def _clamp_lot(v: float) -> float:
            v = max(bo.lot_min, min(bo.lot_max, v))
            st = bo.lot_step if bo.lot_step > 0 else 0.01
            return round(round(v / st) * st, 6) or bo.lot_min

        def _tail_lot(leg_lot: float) -> float:
            """R56: لات لگ آخر (زوج دم) — بزرگ‌تر از لات همان لگ در سبد"""
            if bo.tail_lot_abs > 0:
                st = bo.lot_step if bo.lot_step > 0 else 0.01
                return max(bo.lot_min, round(round(bo.tail_lot_abs / st) * st, 6))
            return _clamp_lot(leg_lot * bo.tail_lot_mult)

        def new_leg(k_idx: int, bar: int) -> dict[str, Any]:
            nb = m2[bar]
            px = (nb.open + sp_of(nb)) if side > 0 else nb.open
            if bo.lot_mode == "ladder":
                lot = _clamp_lot(_at(LADDER_R54, k_idx, 0.01))
            elif bo.lot_mode == "rescue" and legs:
                # لات نجات‌دهنده: با بازگشت به BE سبد، کل زیان شناور جبران شود
                tot_lot = sum(lg["lot"] for lg in legs)
                be = sum(lg["entry"] * lg["lot"] for lg in legs) / max(tot_lot, 1e-9)
                fl = sum(side * (px - lg["entry"]) * lg["lot"] * 100.0 for lg in legs)
                gap_px = abs(be - px)
                if fl >= 0 or gap_px < bo.rescue_min_gain_atr * (atr[bar] or 0.0):
                    lot = bo.lot_min
                else:
                    lot = _clamp_lot(-fl / (gap_px * 100.0))
            else:
                lot = _clamp_lot(_at(bo.lots, k_idx, o.lot))
            return {"bar": bar, "ts": nb.ts, "lot": lot,
                    "entry": px, "spread": sp_of(nb), "signal_bar": i if k_idx == 0 else bar - 1,
                    "peak": nb.close, "own_exit": None, "tail_exit": None,
                    "own_rule": str(_at(bo.leg_rules, k_idx, "colour"))}

        legs: list[dict[str, Any]] = []
        legs.append(new_leg(0, ent))
        bar_legs: dict[int, int] = {}
        trend_legs = 0
        # R55: «انفجار ورود» در ابتدای روند — چند لگ روی همان کندل M2،
        # هر یک با تریگر M1 خودش و قیمت ورودِ همان M1 (نه یک قیمت تکراری).
        if bo.entry_burst > 1 and bo.burst_intra and age[i] < _bw:
            _want = dens[i] - 1
            _sp = sp_of(m2[ent])
            for jj in rows[ent]:
                if _want <= 0 or jj + 1 >= len(m1):
                    break
                if m1s[jj] != side:
                    continue
                _nb = m1[jj + 1]
                if _nb.ts >= m2[ent + 1].ts if ent + 1 < n else False:
                    break
                _k = len(legs)
                legs.append({"bar": ent, "ts": _nb.ts, "lot": _clamp_lot(_at(bo.lots, _k, o.lot)),
                             "entry": (_nb.open + _sp) if side > 0 else _nb.open,
                             "spread": _sp, "signal_bar": i, "peak": _nb.close,
                             "own_exit": None, "tail_exit": None,
                             "own_rule": str(_at(bo.leg_rules, _k, "colour"))})
                bar_legs[ent] = bar_legs.get(ent, 0) + 1
                trend_legs += 1
                _want -= 1
        j = ent + 1
        while j < n:
            b = m2[j]
            n_legs_now = len(legs)
            # ۰) حد ضرر کل سبد روی زیان شناور
            if bo.basket_sl_atr > 0 and atr[j]:
                fl = sum(side * (b.close - lg["entry"]) * lg["lot"] * 100.0 for lg in legs)
                if fl <= -bo.basket_sl_atr * atr[j] * sum(lg["lot"] for lg in legs) * 100.0:
                    for lg in legs:
                        if lg["own_exit"] is None:
                            lg["own_exit"] = (j, (b.close if side > 0 else b.close + sp_of(b)), "basket_sl")
                        if lg["tail_exit"] is None:
                            lg["tail_exit"] = lg["own_exit"]
                    break
            # ۱) هر لگ با قاعدهٔ خودش (و ذخیرهٔ اولین برخورد)
            for k, lg in enumerate(legs):
                lg["peak"] = max(lg["peak"], b.close) if side > 0 else min(lg["peak"], b.close)
                if lg["own_exit"] is None:
                    r = leg_exit(j, lg, side, lg["own_rule"], n_legs_now)
                    if r is not None:
                        lg["own_exit"] = (j, r[0], r[1])
                if lg["tail_exit"] is None and not bo.tail_indep:
                    r2 = leg_exit(j, lg, side, "tail_cross", n_legs_now)
                    if r2 is not None:
                        lg["tail_exit"] = (j, r2[0], r2[1])
            # ۱.۵) اگر لگ آخر با تقاطع بسته شد (پایان روند)، لگ‌های بازِ دیگر
            #      هم همان لحظه بسته می‌شوند (وگرنه تا آخر ماه باز می‌مانند)
            if legs[-1]["tail_exit"] is not None:
                _te = legs[-1]["tail_exit"]
                for lg in legs[:-1]:
                    if lg["own_exit"] is None:
                        lg["own_exit"] = (_te[0], _te[1], "basket_end")
            # ۲) لگ جدید فقط وقتی آخرین لگ بسته نشده
            last_lg = legs[-1]
            tail_keeps = (bo.tail_cross and (n_legs_now >= 2 or not bo.tail_requires_pair)
                          and not bo.tail_indep)
            last_open = (last_lg["tail_exit"] is None) if tail_keeps else (last_lg["own_exit"] is None)
            _a = age[j]
            _in_burst = _a < _bw
            _d = dens[j]
            if (last_open and n_legs_now < bo.max_legs and arm[j] == side and j + 1 < n
                    and (not bo.m1_leg_trigger or trig[j] == side)
                    and (bo.max_legs_per_trend == 0 or (n_legs_now + trend_legs) < bo.max_legs_per_trend)):
                k_idx = n_legs_now
                prev = last_lg
                ok = True
                if _in_burst and _d > 1:
                    # حالت burst: تا dens لگ در یک کندل، فاصلهٔ کندلی اختیاری
                    if bar_legs.get(j, 0) >= _d:
                        ok = False
                    elif (j - prev["bar"]) < bo.burst_min_btw:
                        ok = False
                elif (j - prev["bar"]) < int(_at(bo.gap_bars, k_idx - 1, 1)):
                    ok = False
                if ok and bo.widen_atr > 0 and atr[j] and not (_in_burst and bo.burst_widen_atr and _d > 1):
                    if gap2[j] < gap2[prev["signal_bar"]] + bo.widen_atr * atr[j]:
                        ok = False
                if ok and bo.space_atr > 0 and atr[j]:
                    if side * (b.close - prev["entry"]) < bo.space_atr * atr[j]:
                        ok = False
                if ok and bo.max_run_atr > 0 and atr[j]:
                    if side * (b.close - legs[0]["entry"]) > bo.max_run_atr * atr[j]:
                        ok = False
                if ok and (j - legs[0]["signal_bar"]) > bo.max_basket_bars:
                    ok = False
                if ok and bo.profit_gate and not (_in_burst and bo.burst_profit_gate):
                    if any(side * (b.close - lg["entry"]) <= 0 for lg in legs):
                        ok = False
                if ok and _in_burst and bo.burst_need_fl:
                    if sum(side * (b.close - lg["entry"]) * lg["lot"] * 100.0 for lg in legs) > 0:
                        ok = False
                if ok and bo.lot_mode == "rescue":
                    # اگر برای جبران زیان لات بیش از سقف لازم است، لگ جدید نه
                    tot_lot = sum(lg["lot"] for lg in legs)
                    be = sum(lg["entry"] * lg["lot"] for lg in legs) / max(tot_lot, 1e-9)
                    fl = sum(side * (b.close - lg["entry"]) * lg["lot"] * 100.0 for lg in legs)
                    gp = abs(be - b.close)
                    if gp <= 0:
                        ok = False
                    elif fl < 0:
                        need = -fl / (gp * 100.0)
                        if need > bo.lot_max + 1e-9:
                            ok = False
                if ok:
                    legs.append(new_leg(k_idx, j + 1))
                    bar_legs[j] = bar_legs.get(j, 0) + 1
                    if _in_burst and _d > 1:
                        trend_legs += 1
            # ۳) آیا همهٔ لگ‌ها بسته شدند؟ (لگ آخر با قاعدهٔ نهایی‌اش)
            n_legs_now = len(legs)
            tail_keeps = (bo.tail_cross and (n_legs_now >= 2 or not bo.tail_requires_pair)
                          and not bo.tail_indep)
            done = True
            for k, lg in enumerate(legs):
                if k == n_legs_now - 1:
                    done = done and ((lg["tail_exit"] is not None) if tail_keeps
                                     else (lg["own_exit"] is not None))
                else:
                    done = done and (lg["own_exit"] is not None)
            j += 1
            if done:
                break

        n_legs = len(legs)
        tail_keeps = (bo.tail_cross and (n_legs >= 2 or not bo.tail_requires_pair)
                      and not bo.tail_indep)
        tail_marks = (bo.tail_cross and (n_legs >= 2 or not bo.tail_requires_pair))
        rows_out: list[dict[str, Any]] = []
        for k, lg in enumerate(legs):
            _is_tail = (k == n_legs - 1 and (tail_marks or bo.tail_indep)
                        and (n_legs >= 2 or not bo.tail_requires_pair))
            if k == n_legs - 1 and tail_keeps:
                ex = lg["tail_exit"] or (n - 1, m2[n - 1].close if side > 0 else m2[n - 1].close + sp_of(m2[n - 1]), "open_end")
                rule = "tail_cross"
            else:
                ex = lg["own_exit"] or (n - 1, m2[n - 1].close if side > 0 else m2[n - 1].close + sp_of(m2[n - 1]), "open_end")
                rule = lg["own_rule"]
            xi = min(int(ex[0]), n - 1)
            px = ex[1]
            pts = (px - lg["entry"]) if side > 0 else (lg["entry"] - px)
            _lot = _tail_lot(lg["lot"]) if (bo.tail_indep and _is_tail) else lg["lot"]
            usd = pts * _lot * 100.0
            rows_out.append({"bar": lg["bar"], "ts": lg["ts"], "lot": _lot,
                             "entry": lg["entry"], "spread": lg["spread"],
                             "signal_bar": lg["signal_bar"], "exit": round(px, 5),
                             "exit_bar": xi, "exit_ts": m2[xi].ts, "pts": round(pts, 4),
                             "usd": round(usd, 2), "side": "long" if side > 0 else "short",
                             "reason": ex[2], "leg_index": k, "rule": rule,
                             "bars": xi - lg["bar"],
                             "tail_pair_last": bool(_is_tail),
                             "tail_indep": bool(bo.tail_indep and _is_tail)})
        legs_out.extend(rows_out)
        ex_bar = max(r["exit_bar"] for r in rows_out)
        baskets.append({"side": side, "entry_bar": ent, "n_legs": n_legs,
                        "usd": round(sum(r["usd"] for r in rows_out), 2),
                        "exit_bar": ex_bar,
                        "reasons": [r["reason"] for r in rows_out],
                        "rules": [r["rule"] for r in rows_out]})
        last_exit_bar = ex_bar
        last_basket_side = side
        i = max(ex_bar, i + 1)

    net = round(sum(x["usd"] for x in legs_out), 2)
    wins = [x for x in legs_out if x["usd"] > 0]
    losses = [-x["usd"] for x in legs_out if x["usd"] <= 0]
    return {
        "baskets": baskets, "legs": legs_out,
        "summary": {
            "trades": len(legs_out), "baskets": len(baskets), "net_usd": net,
            "wins": len(wins), "losses": len(losses),
            "win_rate": round(100 * len(wins) / len(legs_out), 2) if legs_out else 0.0,
            "gross_profit": round(sum(x["usd"] for x in wins), 2),
            "gross_loss": round(sum(losses), 2),
            "profit_factor": round(sum(x["usd"] for x in wins) / sum(losses), 3) if losses else None,
            "days": len({int(x["exit_ts"] // 86400) for x in legs_out}),
            "avg_legs_per_basket": round(len(legs_out) / len(baskets), 2) if baskets else 0.0,
            "tail_pair_legs": sum(1 for x in legs_out if x["tail_pair_last"]),
        },
    }


def summary_no_tail(res: dict[str, Any]) -> dict[str, Any]:
    legs = [x for x in res["legs"] if not x["tail_pair_last"]]
    wins = [x for x in legs if x["usd"] > 0]
    losses = [-x["usd"] for x in legs if x["usd"] <= 0]
    gp = sum(x["usd"] for x in wins)
    gl = sum(losses)
    return {"trades": len(legs), "net": round(sum(x["usd"] for x in legs), 2),
            "wins": len(wins), "losses": len(losses),
            "pf": round(gp / gl, 3) if gl > 0 else None}
