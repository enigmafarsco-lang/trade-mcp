"""پورت دقیق موتور strategy.ts از زیپ optimized-trading-prompt-v4 (R-V4).

ساختار داده همان `Candle {t, open, high, low, close, spread, dayIndex, monthIdx}` است.
تابع‌ها: compute_atr, atr_median_window, ema_series, run_month, floating_pnl.
"""
from __future__ import annotations
import math
from typing import Any


def compute_atr(candles: list[dict], period: int = 14) -> list[float]:
    n = len(candles)
    atr = [0.0] * n
    if n == 0:
        return atr
    prev_close = candles[0]["close"]
    s = 0.0
    for i in range(1, n):
        c = candles[i]
        tr = max(c["high"] - c["low"], abs(c["high"] - prev_close), abs(c["low"] - prev_close))
        if i <= period:
            s += tr
            if i == period:
                atr[i] = s / period
        else:
            atr[i] = atr[i - 1] * (1 - 1 / period) + tr / period
        prev_close = c["close"]
    warm = atr[period] if period < n else 0.15
    for i in range(min(period, n)):
        atr[i] = warm or 0.15
    return atr


def atr_median_window(atr: list[float], i: int, window: int = 60) -> float:
    frm = max(1, i - window)
    sl = [v for v in atr[frm:i] if v > 0]
    if not sl:
        return atr[i] or 0.15
    sl.sort()
    return sl[len(sl) // 2]


def ema_series(candles: list[dict], period: int) -> list[float]:
    k = 2 / (period + 1)
    out = [0.0] * len(candles)
    prev = candles[0]["close"] if candles else 0.0
    for i, c in enumerate(candles):
        prev = c["close"] if i == 0 else c["close"] * k + prev * (1 - k)
        out[i] = prev
    return out


def floating_pnl(legs: list[dict], mid: float, spread: float) -> float:
    fl = 0.0
    for lg in legs:
        price = mid - spread / 2 if lg["side"] == 1 else mid + spread / 2
        fl += lg["side"] * (price - lg["entry"]) * lg["lot"] * 100
    return fl


def round_lot(v: float) -> float:
    return round(v * 100) / 100


DEFAULT_PARAMS: dict[str, Any] = dict(
    arm_atr=1.5, min_arm_body_ratio=0.6, trigger_buffer_atr=0.05, arm_expiry_min=12,
    entry_trend_filter=1, entry_spread_cap=0.28, entry_skip_first_min=0,
    entry_min_to_close_min=10, entry_cooldown_after_loss_min=0,
    entry_max_range_atr=0.0, max_legs=4, leg_spacing_atr=1.0, leg_require_trend=1,
    step_trigger_atr=1.0, step_size_atr=0.22, step_decay=0.85, step_max_steps=6,
    step_lock_offset_atr=0.12, step_lock_floor_atr=0.25, step_min_hold_min=3,
    step_atr_cap=1.8, step_spread_cap=0.35, step_min_to_close_min=10,
    tp_atr=2.4, basket_sl_atr=1.6, basket_mode="fixed", basket_arm_atr=0.0,
    basket_trail_atr=0.0, time_stop_min=0, mfe_giveback_atr=0.0, per_leg_sl_atr=0.0,
    lot_mode="ladder", flat_lot=0.01, ladder_start=0.06, ladder_step=0.01, lot_max=0.06,
    rescue_first_lot=0.01, rescue_min_gain_atr=1.0, commission_per_lot=7.0,
    start_equity=10_000.0,
)

SESSION_MIN = 420  # ۰۸:۰۰–۱۵:۰۰ — موتور آفلاین همین کنوانسیون را دارد


def _ladder_lot(p, leg_number: int) -> float:
    v = p["ladder_start"] - (leg_number - 1) * p["ladder_step"]
    return round_lot(max(0.01, min(p["ladder_start"], v)))


def _rescue_lot(p, fl: float, atr: float, first_leg: bool):
    if first_leg:
        return p["rescue_first_lot"]
    if fl >= 0:
        return None
    denom = 100 * p["rescue_min_gain_atr"] * atr
    if denom <= 0:
        return None
    needed = math.ceil(-fl / denom) * 0.01
    if needed > p["lot_max"] + 1e-9:
        return None
    return round_lot(max(0.01, min(p["lot_max"], needed)))


def lot_for_new_leg(p, leg_number: int, fl: float, atr: float):
    if p["lot_mode"] == "flat":
        return round_lot(p["flat_lot"])
    if p["lot_mode"] == "ladder":
        return _ladder_lot(p, leg_number)
    return _rescue_lot(p, fl, atr, leg_number == 1)


def run_month(candles: list[dict], params: dict | None = None) -> dict:
    p = dict(DEFAULT_PARAMS)
    if params:
        p.update(params)
    n = len(candles)
    atr = compute_atr(candles)
    ema30 = ema_series(candles, 30)
    closed: list[dict] = []
    legs_opened = 0
    next_leg_id = 1
    legs: list[dict] = []
    armed = None
    last_entry_price = None
    cooldown_until = -1
    basket_floor = None
    basket_armed = False
    round_trips = 0
    blocks = dict(trend=0, spread=0, chase=0, cooldown=0)

    def open_leg(side, idx, lot, arm_range_atr, arm_body_ratio, leg_number):
        nonlocal legs_opened, last_entry_price, next_leg_id
        c = candles[idx]
        entry = c["close"] + c["spread"] / 2 if side == 1 else c["close"] - c["spread"] / 2
        a = atr[idx] or 0.15
        fl = floating_pnl(legs, c["close"], c["spread"])
        legs.append(dict(id=next_leg_id, side=side, entry=entry, lot=lot, entry_idx=idx,
                         entry_atr=a, tp_level=entry + side * p["tp_atr"] * a,
                         stop=None, steps=0, next_step_thr=p["step_trigger_atr"],
                         mfe=0.0, mae=0.0, armed=True,
                         diag=dict(leg_number=leg_number, basket_size=len(legs), fl_at_entry=fl,
                                   arm_range_atr=arm_range_atr, arm_body_ratio=arm_body_ratio,
                                   atr_at_entry=a, spread_at_entry=c["spread"],
                                   minute_of_day=idx % SESSION_MIN,
                                   session_trend=(1 if c["close"] > ema30[idx] else -1 if c["close"] < ema30[idx] else 0),
                                   mfe_atr=0.0, mae_atr=0.0, hold_min=0)))
        next_leg_id += 1
        legs_opened += 1
        last_entry_price = entry

    def close_leg(leg, idx, exit_price, reason):
        c = candles[idx]
        ex = exit_price - c["spread"] / 2 if leg["side"] == 1 else exit_price + c["spread"] / 2
        pnl = leg["side"] * (ex - leg["entry"]) * leg["lot"] * 100 - 2 * p["commission_per_lot"] * leg["lot"]
        ea = leg["entry_atr"] or 0.15
        leg["diag"]["mfe_atr"] = leg["mfe"] / ea
        leg["diag"]["mae_atr"] = leg["mae"] / ea
        leg["diag"]["hold_min"] = idx - leg["entry_idx"]
        closed.append(dict(id=leg["id"], side=leg["side"], lot=leg["lot"], entry=leg["entry"],
                           exit=ex, entry_idx=leg["entry_idx"], close_idx=idx,
                           day_index=c["dayIndex"], pnl=pnl, reason=reason, diag=dict(leg["diag"])))

    for i in range(1, n):
        c = candles[i]
        a = atr[i] or 0.15
        minute_in_session = i % SESSION_MIN

        # ۱) خروج‌های درون‌کندلی
        for leg in list(legs):
            if leg["side"] == 1:
                if c["high"] >= leg["tp_level"]:
                    close_leg(leg, i, leg["tp_level"], "tp"); legs = [l for l in legs if l["id"] != leg["id"]]; continue
                if p["per_leg_sl_atr"] > 0 and c["low"] <= leg["entry"] - p["per_leg_sl_atr"] * leg["entry_atr"]:
                    close_leg(leg, i, leg["entry"] - p["per_leg_sl_atr"] * leg["entry_atr"], "leg_sl")
                    legs = [l for l in legs if l["id"] != leg["id"]]; continue
                if leg["stop"] is not None and c["low"] <= leg["stop"]:
                    close_leg(leg, i, leg["stop"], "step"); legs = [l for l in legs if l["id"] != leg["id"]]
            else:
                if c["low"] <= leg["tp_level"]:
                    close_leg(leg, i, leg["tp_level"], "tp"); legs = [l for l in legs if l["id"] != leg["id"]]; continue
                if p["per_leg_sl_atr"] > 0 and c["high"] >= leg["entry"] + p["per_leg_sl_atr"] * leg["entry_atr"]:
                    close_leg(leg, i, leg["entry"] + p["per_leg_sl_atr"] * leg["entry_atr"], "leg_sl")
                    legs = [l for l in legs if l["id"] != leg["id"]]; continue
                if leg["stop"] is not None and c["high"] >= leg["stop"]:
                    close_leg(leg, i, leg["stop"], "step"); legs = [l for l in legs if l["id"] != leg["id"]]

        # ۲) حد ضرر سخت کل سبد + تریل سبد
        if legs:
            total_lot = sum(l["lot"] for l in legs)
            fl = floating_pnl(legs, c["close"], c["spread"])
            unit = a * 100 * total_lot
            hard = -p["basket_sl_atr"] * unit
            if p["basket_mode"] == "ratchet" and p["basket_arm_atr"] > 0:
                if not basket_armed and fl >= p["basket_arm_atr"] * unit:
                    basket_armed = True
                    basket_floor = fl - max(p["basket_trail_atr"], 0.2) * unit
                elif basket_armed and basket_floor is not None:
                    cand = fl - max(p["basket_trail_atr"], 0.2) * unit
                    if cand > basket_floor:
                        basket_floor = cand
                if basket_armed and fl < hard:
                    round_trips += 1
                if basket_armed and basket_floor is not None and fl <= basket_floor:
                    for leg in list(legs):
                        close_leg(leg, i, c["close"], "basket_sl")
                    legs = []; basket_armed = False; basket_floor = None; last_entry_price = None
                    continue
            if legs and fl < hard:
                for leg in list(legs):
                    close_leg(leg, i, c["close"], "basket_sl")
                legs = []; basket_armed = False; basket_floor = None; last_entry_price = None
        if not legs:
            basket_armed = False; basket_floor = None

        # ۳) تایم‌استاپ سبد زیان‌ده
        if legs and p["time_stop_min"] > 0:
            oldest = min(l["entry_idx"] for l in legs)
            fl = floating_pnl(legs, c["close"], c["spread"])
            if i - oldest >= p["time_stop_min"] and fl < 0:
                for leg in list(legs):
                    close_leg(leg, i, c["close"], "time_stop")
                legs = []; basket_armed = False; basket_floor = None; last_entry_price = None

        # ۴) MFE/MAE و بازگشت از سود
        for leg in legs:
            fav = c["high"] - leg["entry"] if leg["side"] == 1 else leg["entry"] - c["low"]
            adv = leg["entry"] - c["low"] if leg["side"] == 1 else c["high"] - leg["entry"]
            if fav > leg["mfe"]:
                leg["mfe"] = fav
            if adv > leg["mae"]:
                leg["mae"] = adv
        if legs and p["mfe_giveback_atr"] > 0:
            for leg in list(legs):
                if (leg["mfe"] / (leg["entry_atr"] or 0.15) >= p["mfe_giveback_atr"]
                        and leg["side"] * (c["close"] - leg["entry"]) <= c["spread"] * 0.5):
                    close_leg(leg, i, c["close"], "mfe_giveback")
                    legs = [l for l in legs if l["id"] != leg["id"]]

        # ۵) استپ ۶ شرطی کندشونده
        for leg in legs:
            profit_atr = (leg["side"] * (c["close"] - leg["entry"])) / a
            hold_min = i - leg["entry_idx"]
            atr_med = atr_median_window(atr, i)
            min_to_close = SESSION_MIN - 1 - minute_in_session
            cond = (profit_atr >= leg["next_step_thr"] and hold_min >= p["step_min_hold_min"]
                    and a <= p["step_atr_cap"] * atr_med and c["spread"] <= p["step_spread_cap"]
                    and min_to_close >= p["step_min_to_close_min"] and leg["steps"] < p["step_max_steps"])
            if cond:
                step_size = p["step_size_atr"] * (p["step_decay"] ** leg["steps"])
                if leg["stop"] is None:
                    lock = max(p["step_lock_offset_atr"] * a, p["step_lock_floor_atr"] * a, c["spread"] + 0.02)
                    leg["stop"] = leg["entry"] + leg["side"] * lock
                else:
                    leg["stop"] = leg["stop"] + leg["side"] * step_size * a
                leg["next_step_thr"] = profit_atr + step_size
                leg["steps"] += 1

        # ۶) پایان جلسه
        is_session_end = (i == n - 1) or (candles[i + 1]["dayIndex"] != c["dayIndex"])
        if is_session_end and legs:
            for leg in list(legs):
                close_leg(leg, i, c["close"], "session_close")
            legs = []; basket_armed = False; basket_floor = None; last_entry_price = None
            continue

        # ۷) ورودها
        if armed and i > armed["expiry_idx"]:
            armed = None
        gate_spread = (p["entry_spread_cap"] == 0) or (c["spread"] <= p["entry_spread_cap"])
        gate_minute = minute_in_session >= p["entry_skip_first_min"]
        min_to_close = SESSION_MIN - 1 - minute_in_session
        gate_time = min_to_close >= max(1, p["entry_min_to_close_min"])
        gate_cooldown = i > cooldown_until
        session_trend = 1 if c["close"] > ema30[i] else -1 if c["close"] < ema30[i] else 0
        if armed and armed["side"] != session_trend and p["entry_trend_filter"] > 0:
            armed = None; blocks["trend"] += 1
        if not legs:
            if not gate_spread: blocks["spread"] += 1
            if not gate_cooldown: blocks["cooldown"] += 1
            if not gate_minute: blocks["cooldown"] += 1
            if gate_spread and gate_minute and gate_cooldown and gate_time and armed is None and i % 2 == 0 and i >= 2:
                m2_high = max(candles[i]["high"], candles[i - 1]["high"])
                m2_low = min(candles[i]["low"], candles[i - 1]["low"])
                rng = m2_high - m2_low
                body = candles[i]["close"] - candles[i - 1]["open"]
                range_atr = rng / a
                body_ratio = abs(body) / rng if rng > 0 else 0.0
                if (range_atr >= p["arm_atr"] and body_ratio >= p["min_arm_body_ratio"]
                        and (p["entry_max_range_atr"] == 0 or range_atr <= p["entry_max_range_atr"])):
                    if p["entry_max_range_atr"] > 0 and range_atr > p["entry_max_range_atr"]:
                        blocks["chase"] += 1
                    side = 1 if body > 0 else -1
                    if p["entry_trend_filter"] == 0 or side == session_trend:
                        armed = dict(side=side,
                                     level=(m2_high if side == 1 else m2_low) + side * p["trigger_buffer_atr"] * a,
                                     expiry_idx=i + p["arm_expiry_min"],
                                     range_atr=range_atr, body_ratio=body_ratio)
                    else:
                        blocks["trend"] += 1
            if armed:
                body_ok = c["close"] > c["open"] if armed["side"] == 1 else c["close"] < c["open"]
                hit = body_ok and (c["close"] > armed["level"] if armed["side"] == 1 else c["close"] < armed["level"])
                if hit:
                    lot = lot_for_new_leg(p, 1, 0.0, a)
                    if lot is not None and gate_spread and gate_cooldown and gate_minute and gate_time:
                        open_leg(armed["side"], i, lot, armed["range_atr"], armed["body_ratio"], 1)
                    armed = None
        elif last_entry_price is not None and len(legs) < p["max_legs"]:
            d = legs[0]["side"]
            pullback = last_entry_price - c["close"] if d == 1 else c["close"] - last_entry_price
            depth_needed = (max(p["leg_spacing_atr"], p["rescue_min_gain_atr"])
                            if p["lot_mode"] == "rescue" else p["leg_spacing_atr"])
            trend_ok = p["leg_require_trend"] == 0 or d == session_trend
            if not trend_ok:
                blocks["trend"] += 1
            if pullback >= depth_needed * a and trend_ok and gate_spread and gate_time:
                fl = floating_pnl(legs, c["close"], c["spread"])
                lot = lot_for_new_leg(p, len(legs) + 1, fl, a)
                if lot is not None:
                    open_leg(d, i, lot, legs[0]["diag"]["arm_range_atr"],
                             legs[0]["diag"]["arm_body_ratio"], len(legs) + 1)

        # cooldown پس از حد ضرر سبد
        if closed:
            last = closed[-1]
            if last["reason"] == "basket_sl" and last["close_idx"] == i and p["entry_cooldown_after_loss_min"] > 0:
                cooldown_until = i + p["entry_cooldown_after_loss_min"]

    return dict(closed=closed, legs_opened=legs_opened, open_end=len(legs),
                round_trips=round_trips, blocks=blocks)
