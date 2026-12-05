#!/usr/bin/env python3
"""موتور اسپایک — روی تیک واقعی، ورود در جهت اسپایک، پله‌پله اضافه کردن، خروج با مرگ شتاب.

    sh ./spikebot XAUUSD_i --date 2026-12-04 --hours 8-20

منطق (کاملاً علّی، فقط تیک‌های گذشته):

  ۱) تشخیص: در `trigger_sec` ثانیه‌ی اخیر، قیمت بیش از `trigger_mult` برابر
     «حرکت معمول» جابه‌جا شد → اسپایک.

  ۲) ورود: همان لحظه، در جهت حرکت. خرید = ask، فروش = bid.
     استاپ = `stop_atr` × نوسان اخیر (ATR تیکی).

  ۳) اضافه کردن: هر بار قیمت `add_step` × استاپ در جهت سود رفت،
     یک معامله‌ی دیگر — تا سقف `max_positions`.

  ۴) خروج هر معامله: وقتی قیمت از بهترین نقطه `retrace_frac` از حرکت
     برگشت، یا استاپ خورد. هر معامله استاپ خودش را دارد.

  ۵) ریسک: دلار ثابت در هر معامله. لات = ریسک ÷ (فاصله استاپ × $/واحد).

هیچ سفارشی نمی‌رود. ORDERS=0.
"""
from __future__ import annotations

import argparse
import json
import random
import os
import statistics
import sys
from dataclasses import dataclass
from dataclasses import replace as dataclasses_replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-05.13"


@dataclass
class SpikeParams:
    trigger_sec: float = 60.0      # هم‌واحد با اسکن
    baseline_sec: float = 60.0     # پنجره‌ی «معمول»، هم‌واحد با اسکن
    trigger_mult: float = 4.0
    atr_sec: float = 60.0
    stop_atr: float = 1.5
    add_step: float = 0.5      # چند برابر استاپ در سود → اضافه کن
    max_positions: int = 3
    retrace_frac: float = 0.5   # برگشت نصف اوج → خروج
    max_hold_sec: float = 900.0
    disarm_sec: float = 120.0
    risk_usd: float = 50.0
    usd_per_unit: float = 10.0
    commission_per_lot: float = 0.0
    min_stop_usd: float = 0.0   # کف استاپ به دلار
    min_move_usd: float = 0.0   # حرکت مطلق لازم — نسبت تنها کافی نیست
    cooldown_sec: float = 20.0
    # ── تریل فقط وقتی مسلح می‌شود که اوج واقعاً ارزش محافظت داشته باشد ──
    # قبلاً با هر اوج مثبتی (حتی ۰.۰۱) مسلح می‌شد و نویزِ نصف‌اسپرد
    # معامله را می‌بست: ۲۲۰ از ۲۳۴ خروج با میانگین −۴.۵۳.
    trail_arm_spread: float = 6.0   # اوج ≥ ۶× اسپرد
    trail_arm_atr: float = 1.0      # یا ≥ ۱× نوسان پنجره
    slip_usd: float = 0.0           # لغزش هر پر کردن، به دلار
    # خروج با زمان ثابت: صفر = خاموش. اگر >۰ باشد استاپ و تریل هر دو
    # غیرفعال می‌شوند و معامله دقیقاً در آن ثانیه بسته می‌شود.
    # مطالعه‌ی ورود نشان داد لبه در ۱۸۰ ثانیه است و بعد از آن برمی‌گردد.
    fixed_hold_sec: float = 0.0


def _pct(vals: list[float], q: float) -> float:
    """صدک q از ۰ تا ۱۰۰، بدون numpy."""
    if not vals:
        return 0.0
    v = sorted(vals)
    k = (len(v) - 1) * (q / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    frac = k - lo
    return v[lo] * (1 - frac) + v[hi] * frac


def mid_of(t: dict[str, Any]) -> float:
    return 0.5 * (t["bid"] + t["ask"])


def run_spike(ticks: list[dict[str, Any]], p: SpikeParams) -> dict[str, Any]:
    """اجرای موتور روی یک سری تیک."""
    if len(ticks) < 100:
        return {"trades": [], "signals": 0}

    ts = [t["ts"] for t in ticks]
    bids = [t["bid"] for t in ticks]
    asks = [t["ask"] for t in ticks]
    mids = [0.5 * (b + a) for b, a in zip(bids, asks)]

    n = len(ticks)

    # ── «معمول» باید با اسکن یکی باشد ──
    # اسکن: میانه‌ی |حرکت| در ۶۰ ثانیه، روی کل روز.
    # نسخه‌ی قبلی صدک ۲۵ در ۳۰ ثانیه بود → آستانه ۹ برابر پایین‌تر
    # و ۹۷۹ سیگنال در روز به‌جای ۱۰۵. اینجا با اسکن هم‌واحد می‌شود.
    moves = []
    j = 0
    for i in range(n):
        while j < n and ts[j] - ts[i] < p.baseline_sec:
            j += 1
        if j >= n:
            break
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return {"trades": [], "signals": 0}
    # «معمول» با نسبت تنها کافی نیست: در بازار کاملاً آرام، هر حرکت
    # کوچکی نسبت بزرگی می‌سازد. کف مطلق هم لازم است.
    # صدک ۳۵ در برابر میانه:
    #   * میانه با ۱۰۵ اسپایک در ۴۳۲۰۰ ثانیه تقریباً آلوده نمی‌شود
    #   * ولی در روز آرام یا بازه‌ی کوتاه، اسپایک سهم بزرگی می‌شود و
    #     آستانه را بالاتر از خودِ اسپایک می‌برد (همان باگی که دیدیم)
    #   * صدک ۳۵ = «حرکتِ یک دقیقه‌ی کمی آرام‌تر از معمولی»
    # «معمول» با نسبت تنها کافی نیست: در بازار کاملاً آرام، هر حرکت
    # کوچکی نسبت بزرگی می‌سازد. کف مطلق هم لازم است.
    # صدک ۳۵ در برابر میانه:
    #   * در روز واقعی، اسپایک‌ها ۲.۵٪ نمونه‌اند و میانه را آلوده نمی‌کنند
    #   * در روز کاملاً آرام یا بازه‌ی کوتاه، بخش صافِ داده اکثریت است و
    #     صدک ۳۵ صفر می‌شود؛ آن‌وقت نمی‌شود اسپایک را از «هیچ» جدا کرد.
    #   * پس اگر صفر شد، از میانه استفاده کن — که در آن حالت عددی مثبت است.
    typical = _pct(moves, 35)
    if typical <= 0.0:
        typical = statistics.median([m for m in moves if m > 0]) if any(m > 0 for m in moves) else 0.0
    if typical <= 0.0:
        return {"trades": [], "signals": 0}

    # ── نوسان تیکی (ATR ساده روی پنجره‌ی atr_sec) ──
    def local_atr(i: int) -> float:
        """دامنه‌ی حرکت در `atr_sec` اخیر — نباید صفر شود.

        قبلاً میانه‌ی |تغییر تیک‌به‌تیک| × جذر تعداد بود. در بازار صاف
        میانه صفر است → استاپ صفر → معامله در همان تیک استاپ می‌خورد.
        حالا دامنه (سقف−کف) پنجره، با کفِ اسپرد.
        """
        lo = i
        while lo > 0 and ts[i] - ts[lo] < p.atr_sec:
            lo -= 1
        seg = mids[lo:i + 1]
        spread_now = max(asks[i] - bids[i], 1e-9)
        if len(seg) < 3:
            return max(typical, spread_now)
        rng = max(seg) - min(seg)
        return max(rng * 0.5, typical, spread_now * 2.0)

    trades: list[dict[str, Any]] = []
    open_pos: list[dict[str, Any]] = []
    signals = 0
    cooldown_until = 0.0
    last_signal_i = -1
    armed = True
    last_fire_ts = -1e9

    i = 0
    k = 0
    while i < n:
        t = ticks[i]
        price_mid = mids[i]

        # ── مدیریت پوزیشن‌های باز ──
        for pos in list(open_pos):
            sgn = 1.0 if pos["side"] == "buy" else -1.0
            # اوج مطلوب نسبت به میانه‌ی ورود
            exc = sgn * (price_mid - pos["entry_mid"])
            if exc > pos["mfe"]:
                pos["mfe"] = exc
            if exc < pos["mae"]:
                pos["mae"] = exc

            # ── استاپ همیشه اول. هیچ معامله‌ای بدون استاپ نمی‌ماند. ──
            if pos["side"] == "buy":
                best = max(pos["best"], price_mid)
                pos["best"] = best
                # استاپ: پر کردن روی قیمت بازار، نه روی خودِ استاپ.
                # (قبلاً pos["stop"] پر می‌شد — خوش‌بینانه، چون تیک از
                #  استاپ می‌پرد و شما بدتر پر می‌شوید.)
                if bids[i] <= pos["stop"]:
                    _close(pos, bids[i] - p.slip_usd, ts[i], "stop", p, trades)
                    open_pos.remove(pos)
                    continue
            else:
                best = min(pos["best"], price_mid)
                pos["best"] = best
                if asks[i] >= pos["stop"]:
                    _close(pos, asks[i] + p.slip_usd, ts[i], "stop", p, trades)
                    open_pos.remove(pos)
                    continue

            # ── خروج با زمان ثابت: استاپ بالا فعال است، تریل نیست ──
            if p.fixed_hold_sec > 0:
                if ts[i] - pos["opened"] >= p.fixed_hold_sec:
                    px = (bids[i] - p.slip_usd) if pos["side"] == "buy" else (asks[i] + p.slip_usd)
                    _close(pos, px, ts[i], "fixed", p, trades)
                    open_pos.remove(pos)
                    continue
                continue          # تریل و تایم‌اوت خاموش

            peak = sgn * (best - pos["entry_mid"])   # بیشترین سود شناور
            # ── مسلح کردن تریل ──
            arm = max(p.trail_arm_spread * pos["spread0"], p.trail_arm_atr * pos["atr0"])
            if not pos["trail_on"] and peak >= arm:
                pos["trail_on"] = True
                pos["arm_level"] = arm
            if pos["trail_on"]:
                now = sgn * (price_mid - pos["entry_mid"])
                if (peak - now) >= p.retrace_frac * peak:
                    px = (bids[i] - p.slip_usd) if pos["side"] == "buy" else (asks[i] + p.slip_usd)
                    _close(pos, px, ts[i], "trail", p, trades)
                    open_pos.remove(pos)
                    continue

            # تایم‌اوت
            if ts[i] - pos["opened"] > p.max_hold_sec:
                px = (bids[i] - p.slip_usd) if pos["side"] == "buy" else (asks[i] + p.slip_usd)
                _close(pos, px, ts[i], "timeout", p, trades)
                open_pos.remove(pos)

        # ── تشخیص اسپایک (علّی: فقط عقب نگاه می‌کند) ──
        # آخرین تیکی که حداقل trigger_sec قبل از این است
        lo = i
        while lo > 0 and ts[i] - ts[lo] < p.trigger_sec:
            lo -= 1
        move = price_mid - mids[lo]
        thr = p.trigger_mult * typical

        signal_dir = 0
        # «مسلح» شدن: بعد از هر ورود، تا وقتی حرکت به زیر آستانه برنگردد
        # سیگنال جدید نمی‌گیریم. وگرنه هر تیک یک اسپایک جدید حساب می‌شود
        # و در ۱۲۰ تیک اسپایک ۹۱۹ سیگنال می‌گیریم.
        # مسلح: حرکت باید به زیر نصف آستانه برگردد و از آخرین سیگنال
        # دست‌کم disarm_sec گذشته باشد. قبلاً فقط حرکت کافی بود، و در
        # نوسان معمولی هر ثانیه مسلح می‌شد → ۹۷۹ سیگنال در روز.
        if (abs(move) < thr * 0.5 and ts[i] - last_fire_ts >= p.disarm_sec):
            armed = True
        big_enough = abs(move) >= max(thr, p.min_move_usd)
        if big_enough and ts[i] >= cooldown_until and armed:
            signal_dir = 1 if move > 0 else -1
            armed = False

        if signal_dir and last_signal_i != i:
            signals += 1
            last_signal_i = i
            last_fire_ts = ts[i]
            a = local_atr(i)
            stop_dist = max(p.stop_atr * a, p.min_stop_usd)
            if stop_dist > 0 and len(open_pos) < p.max_positions:
                side = "buy" if signal_dir > 0 else "sell"
                # فقط اگر پوزیشن بازِ مخالف نیست
                if not any(q["side"] != side for q in open_pos):
                    _open(side, bids[i], asks[i], price_mid, stop_dist, ts[i], p, open_pos,
                          atr0=a)
                    cooldown_until = ts[i] + p.cooldown_sec
        elif signal_dir:
            # اضافه کردن اگر همان جهت و در سود کافی
            same = [q for q in open_pos if q["side"] == ("buy" if signal_dir > 0 else "sell")]
            if same and len(open_pos) < p.max_positions:
                lastp = same[-1]
                fav = ((price_mid - lastp["entry_mid"]) if signal_dir > 0
                       else (lastp["entry_mid"] - price_mid))
                if fav >= p.add_step * lastp["stop_dist"]:
                    _open("buy" if signal_dir > 0 else "sell",
                          bids[i], asks[i], price_mid, lastp["stop_dist"], ts[i], p, open_pos,
                          atr0=lastp["atr0"])

        i += 1

    # بستن آخرین‌ها
    for pos in list(open_pos):
        px = bids[-1] if pos["side"] == "buy" else asks[-1]
        _close(pos, px, ts[-1], "eof", p, trades)
        open_pos.remove(pos)

    return {"trades": trades, "signals": signals}


def _open(side, bid, ask, mid, stop_dist, t, p: SpikeParams, open_pos,
          atr0: float = 0.0):
    entry = (ask + p.slip_usd) if side == "buy" else (bid - p.slip_usd)
    lots = p.risk_usd / (stop_dist * p.usd_per_unit) if p.usd_per_unit > 0 else 0.0
    if lots <= 0:
        return
    stop = entry - stop_dist if side == "buy" else entry + stop_dist
    open_pos.append({
        "side": side, "entry": entry, "entry_mid": mid, "stop": stop,
        "stop_dist": stop_dist, "lots": lots, "best": mid, "opened": t,
        "spread0": max(ask - bid, 1e-9), "atr0": max(atr0, 1e-9),
        "trail_on": False, "arm_level": 0.0, "mfe": 0.0, "mae": 0.0,
    })


def _close(pos, px, t, reason, p: SpikeParams, out):
    if pos["side"] == "buy":
        gross = (px - pos["entry"]) * pos["lots"] * p.usd_per_unit
    else:
        gross = (pos["entry"] - px) * pos["lots"] * p.usd_per_unit
    cost = p.commission_per_lot * pos["lots"]
    out.append({
        "side": pos["side"], "entry": round(pos["entry"], 3),
        "exit": round(px, 3), "lots": round(pos["lots"], 4),
        "pnl": round(gross - cost, 2), "reason": reason,
        "opened": pos["opened"], "closed": t, "hold": round(t - pos["opened"], 1),
        "stop_dist": round(pos["stop_dist"], 3),
        "mfe": round(pos["mfe"] * pos["lots"] * p.usd_per_unit, 2),
        "mae": round(pos["mae"] * pos["lots"] * p.usd_per_unit, 2),
    })


def summarize(trades) -> dict[str, Any]:
    if not trades:
        return {"n": 0, "net": 0.0, "wr": 0.0, "wins": 0, "losses": 0,
                "gross_w": 0.0, "gross_l": 0.0, "avg_w": 0.0, "avg_l": 0.0,
                "hold": 0.0, "max_dd": 0.0, "ceiling": 0.0, "mfe_med": 0.0,
                "mfe_pos": 0}
    w = [t["pnl"] for t in trades if t["pnl"] > 0]
    l = [t["pnl"] for t in trades if t["pnl"] <= 0]
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for t in sorted(trades, key=lambda x: x["closed"]):
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    mfe = [t.get("mfe", 0.0) for t in trades]
    return {
        "n": len(trades), "net": round(sum(t["pnl"] for t in trades), 2),
        "ceiling": round(sum(mfe), 2),
        "mfe_med": round(statistics.median(mfe), 2) if mfe else 0.0,
        "mfe_pos": sum(1 for m in mfe if m > 0),
        "wins": len(w), "losses": len(l),
        "wr": round(100.0 * len(w) / len(trades), 1),
        "gross_w": round(sum(w), 2), "gross_l": round(sum(l), 2),
        "avg_w": round(sum(w) / len(w), 2) if w else 0.0,
        "avg_l": round(sum(l) / len(l), 2) if l else 0.0,
        "hold": round(sum(t["hold"] for t in trades) / len(trades), 1),
        "max_dd": round(dd, 2),
    }




# ────────────────────── مطالعه‌ی ورود ──────────────────────
# آیا نقطه‌ای که موتور وارد می‌شود، اصلاً اطلاعاتی دارد؟
# برای هر سیگنال، بدون هیچ استاپ و تریلی، بازده‌ی خام را در چند افق
# اندازه می‌گیریم — در جهت سیگنال و در خلاف آن. اگر «خلاف» بهتر بود،
# یعنی تشخیص دیر است و آنچه می‌خریم سقفِ موج است، نه شروعش.
# هیچ هزینه‌ای لحاظ نمی‌شود؛ بعداً اسپرد از آن کم می‌شود.

HORIZONS = (5.0, 10.0, 30.0, 60.0, 180.0)


def _prep(ticks, p):
    ts = [t["ts"] for t in ticks]
    mids = [0.5 * (t["bid"] + t["ask"]) for t in ticks]
    n = len(ticks)
    moves = []
    j = 0
    for i in range(n):
        while j < n and ts[j] - ts[i] < p.baseline_sec:
            j += 1
        if j >= n:
            break
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return None
    typical = _pct(moves, 35)
    if typical <= 0.0:
        pos = [m for m in moves if m > 0]
        typical = statistics.median(pos) if pos else 0.0
    if typical <= 0.0:
        return None
    return ts, mids, n, typical


def _fwd(ts, mids, n, i, h, d):
    """بازده خام در جهت d، دقیقاً h ثانیه بعد. None اگر داده تمام شود."""
    k = i
    while k < n and ts[k] - ts[i] < h:
        k += 1
    if k >= n:
        return None
    return d * (mids[k] - mids[i])


def entry_study(ticks: list[dict[str, Any]], p: SpikeParams,
                null_draws: int = 4000, seed: int = 11) -> dict[str, Any]:
    """آیا نقطه‌ی ورود بهتر از یک ورود تصادفی است؟

    برای هر سیگنال: بازده خام در جهت موج، بدون استاپ و تریل، در چند افق.
    برای مقایسه: همان تعداد ورود تصادفی (زمان تصادفی، جهت تصادفی) از
    همان روز، همان افق‌ها. «خلاف سیگنال» را حساب نمی‌کنیم — آن دقیقاً
    منفیِ خودش است و هیچ چیزی ثابت نمی‌کند.
    """
    prep = _prep(ticks, p)
    if prep is None:
        return {"n": 0}
    ts, mids, n, typical = prep
    thr = p.trigger_mult * typical

    sig: dict[float, list[tuple[float, float]]] = {h: [] for h in HORIZONS}
    move_sizes = []
    armed = True
    last_fire = -1e9
    idx = []

    for i in range(n):
        t = ts[i]
        lo = i
        while lo > 0 and t - ts[lo] < p.trigger_sec:
            lo -= 1
        move = mids[i] - mids[lo]
        if abs(move) < thr * 0.5 and t - last_fire >= p.disarm_sec:
            armed = True
        if abs(move) >= max(thr, p.min_move_usd) and armed:
            armed = False
            last_fire = t
            idx.append(i)
            move_sizes.append(abs(move))
            d = 1.0 if move > 0 else -1.0
            sp = ticks[i]["ask"] - ticks[i]["bid"]
            for h in HORIZONS:
                v = _fwd(ts, mids, n, i, h, d)
                if v is not None:
                    sig[h].append((v, v - sp))
    if not idx:
        return {"n": 0}

    # ── ورود تصادفی: همان روز، همان افق، جهت سکه‌ای ──
    rnd = random.Random(seed)
    null: dict[float, list[tuple[float, float]]] = {h: [] for h in HORIZONS}
    for _ in range(null_draws):
        i = rnd.randrange(n)
        d = 1.0 if rnd.random() < 0.5 else -1.0
        sp = ticks[i]["ask"] - ticks[i]["bid"]
        for h in HORIZONS:
            v = _fwd(ts, mids, n, i, h, d)
            if v is not None:
                null[h].append((v, v - sp))

    def agg(v, j):
        x = [a[j] for a in v]
        if not x:
            return (0, 0.0, 0.0)
        return (len(x), statistics.mean(x), 100.0 * sum(1 for q in x if q > 0) / len(x))

    out: dict[str, Any] = {"n": len(idx), "horizons": {},
                           "move_med": statistics.median(move_sizes)}
    for h in HORIZONS:
        sn, sm, sw = agg(sig[h], 0)
        _, smn, swn = agg(sig[h], 1)          # پس از اسپرد
        nn, nm, nw = agg(null[h], 0)
        _, nmn, _ = agg(null[h], 1)
        out["horizons"][h] = {
            "n": sn, "mean": sm, "win": sw, "net_mean": smn, "net_win": swn,
            "null_mean": nm, "null_net": nmn, "null_win": nw, "null_n": nn,
        }
    return out




# ─────────────────── سقف در برابر سقفِ تصادفی ───────────────────
# ستون «سقف» به‌تنهایی بی‌معنی است: هر ورودی، حتی سکه‌ای، اگر نگهش
# داری بالاخره یک اوج می‌بیند. پس سقف سیگنال را با سقف ورود تصادفی
# از همان روز مقایسه می‌کنیم. اگر سیگنال سقف بلندتری نداشته باشد،
# «پول در موج هست» غلط است — موجی که این ورود می‌بیند از موج تصادفی
# بهتر نیست، و هیچ خروجی نمی‌تواند آن را بسازد.
#
# MFE = بیشترین سود شناور در جهت معامله، تا افق مشخص.
# برای هر دو گروه یکسان حساب می‌شود، با همان اسپرد کم‌شده.

def ceiling_null(ticks: list[dict[str, Any]], p: SpikeParams,
                 null_draws: int = 3000, seed: int = 23) -> dict[str, Any]:
    """سقف در جهت سیگنال، در جهت مخالف، و در زمان تصادفی.

    ستون «سقف» به‌تنهایی و حتی در برابر زمان تصادفی، گمراه‌کننده است:
    سیگنال وقتی شلیک می‌شود که نوسان بالا رفته، و نوسانِ بالا خودش MFE
    بزرگ‌تر می‌سازد — بدون هیچ اطلاعاتی از جهت. در یک گام تصادفی خالص
    این سوگیری p=۳٪ می‌سازد و آدم خیال می‌کند لبه پیدا کرده.

    کنترلِ درست: همان لحظه، جهت مخالف. همان زمان، همان نوسان، فقط
    جهت برعکس. اگر «جهت سیگنال» از «جهت مخالف» بهتر نباشد، سیگنال
    هیچ اطلاعاتی از جهت ندارد. در گام تصادفی این دو دقیقاً یکی‌اند.
    """
    prep = _prep(ticks, p)
    if prep is None:
        return {"n": 0}
    ts, mids, n, typical = prep
    thr = p.trigger_mult * typical
    hs = (60.0, 120.0, 300.0, 600.0)

    def mfe(i: int, h: float, d: float) -> float | None:
        k = i
        best = 0.0
        while k < n and ts[k] - ts[i] < h:
            e = d * (mids[k] - mids[i])
            if e > best:
                best = e
            k += 1
        if k >= n:
            return None
        return best

    fwd: dict[float, list[tuple[float, float]]] = {h: [] for h in hs}
    idx = []
    armed = True
    last_fire = -1e9
    for i in range(n):
        t = ts[i]
        lo = i
        while lo > 0 and t - ts[lo] < p.trigger_sec:
            lo -= 1
        move = mids[i] - mids[lo]
        if abs(move) < thr * 0.5 and t - last_fire >= p.disarm_sec:
            armed = True
        if abs(move) >= max(thr, p.min_move_usd) and armed:
            armed = False
            last_fire = t
            idx.append(i)
            d = 1.0 if move > 0 else -1.0
            sp = ticks[i]["ask"] - ticks[i]["bid"]
            for h in hs:
                a = mfe(i, h, d)
                b = mfe(i, h, -d)
                if a is None or b is None:
                    continue
                fwd[h].append((a - sp, b - sp))
    if not idx:
        return {"n": 0}

    rnd = random.Random(seed)
    nul: dict[float, list[float]] = {h: [] for h in hs}
    for _ in range(null_draws):
        i = rnd.randrange(n)
        d = 1.0 if rnd.random() < 0.5 else -1.0
        sp = ticks[i]["ask"] - ticks[i]["bid"]
        for h in hs:
            v = mfe(i, h, d)
            if v is not None:
                nul[h].append(v - sp)

    brnd = random.Random(seed + 1)
    out: dict[str, Any] = {"n": len(idx), "h": {}}
    for h in hs:
        rows = fwd[h]
        b = nul[h]
        if not rows or not b:
            continue
        same = [a for a, _c in rows]
        opp = [c for _a, c in rows]
        paired = [a - c for a, c in rows]
        m_same = statistics.mean(same)
        m_opp = statistics.mean(opp)
        m_pair = statistics.mean(paired)
        se = 0.0
        pv = 0.0
        if len(paired) > 1:
            se = (statistics.variance(paired) / len(paired)) ** 0.5
        if len(paired) > 1 and len(b) >= len(paired):
            reps = 400
            draws = []
            for _ in range(reps):
                samp = [b[brnd.randrange(len(b))] for _ in range(len(paired))]
                draws.append(statistics.mean(samp))
            # نالِ زوجی: تفاضل دو نمونه‌ی مستقل از همان توزیع
            half = max(1, len(paired) // 2)
            nd = []
            for _ in range(reps):
                s1 = statistics.mean([b[brnd.randrange(len(b))] for _ in range(half)])
                s2 = statistics.mean([b[brnd.randrange(len(b))] for _ in range(half)])
                nd.append(s1 - s2)
            nd.sort()
            pv = sum(1 for d in nd if d >= m_pair) / reps
        out["h"][h] = {
            "same": m_same, "opp": m_opp, "pair": m_pair,
            "null": statistics.mean(b), "se": se, "p": pv,
            "sig_pos": 100.0 * sum(1 for x in same if x > 0) / len(same),
        }
    return out



# ─────────────── نالِ درست: همان روز، مسیر درهم‌ریخته ───────────────
# «صفر» خط پایه‌ی درستی نیست. در گام تصادفی خالص، بعد از یک حرکت سریع
# جهت مخالف بهتر است (بازگشت به میانگین)، پس اختلاف زوجیِ منفی طبیعی
# است: ۱۰ دانه، ۱۸۰ سیگنال → −0.06 در ۶۰s و −0.44 در ۳۰۰s.
# خط پایه را از خودِ همان روز می‌سازیم: بازده‌های تیک‌به‌تیک را
# درهم می‌ریزیم و مسیر را از نو می‌سازیم. نوسان و اسپرد حفظ می‌شود،
# ساختار ترتیب از بین می‌رود. هر چیزی که سنجه در آن مسیر بدهد،
# سوگیریِ سنجه است، نه لبه.

def surrogate(ticks: list[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    rnd = random.Random(seed)
    mids = [0.5 * (t["bid"] + t["ask"]) for t in ticks]
    if len(mids) < 3:
        return ticks
    rets = [mids[i] - mids[i - 1] for i in range(1, len(mids))]
    rnd.shuffle(rets)
    px = mids[0]
    out = [dict(ticks[0])]
    for i, r in enumerate(rets, start=1):
        px += r
        t = dict(ticks[i])
        sp = ticks[i]["ask"] - ticks[i]["bid"]
        t["bid"] = px
        t["ask"] = px + sp
        out.append(t)
    return out

# ────────────────────────── جارو ──────────────────────────
# اهرم عوض شده: حالا خروج مهم‌تر از تشخیص است. پس یک اجرا، همه‌ی
# ترکیب‌ها را روی همان تیک‌ها می‌سنجد. هر عدد از پُر کردن واقعی
# (bid/ask) می‌آید، نه از ریاضیات فرضی. «سقف» ستون داوری است:
# اگر بهترین ترکیب هم از سقفش فاصله‌ی زیادی داشته باشد، مشکل خروج است.
# اگر ترکیبی روی کل روز مثبت شود، همان جواب است.

def run_sweep(days: list[tuple[str, list[dict[str, Any]]]],
              base: SpikeParams) -> list[dict[str, Any]]:
    """ترکیب ورود × خروج. استاپ در همه‌ی ترکیب‌ها فعال است."""
    rows: list[dict[str, Any]] = []
    triggers = [(60.0, 4.0), (60.0, 6.0), (60.0, 8.0), (120.0, 4.0), (120.0, 6.0)]
    exits = [("fixed", h) for h in (30.0, 60.0, 120.0, 180.0, 300.0)]
    exits += [("trail", f) for f in (0.3, 0.4, 0.5, 0.7)]

    for tsec, tmult in triggers:
        for kind, val in exits:
            all_t: list[dict[str, Any]] = []
            sig = 0
            for _dstr, ticks in days:
                pp = dataclasses_replace(
                    base, trigger_sec=tsec, baseline_sec=tsec, trigger_mult=tmult,
                    fixed_hold_sec=(val if kind == "fixed" else 0.0),
                    retrace_frac=(val if kind == "trail" else 0.5),
                )
                r = run_spike(ticks, pp)
                sig += r["signals"]
                all_t.extend(r["trades"])
            sm = summarize(all_t)
            rows.append({
                "trigger": f"{tsec:.0f}s/{tmult:.0f}x",
                "exit": (f"{val:.0f}s" if kind == "fixed" else f"trail {val:.1f}"),
                "signals": sig, **sm,
            })
    return rows


def run_best_per_day(days: list[tuple[str, list[dict[str, Any]]]],
                     base: SpikeParams, tsec: float, tmult: float,
                     kind: str, val: float) -> list[dict[str, Any]]:
    """همان بهترین ترکیب، جدا برای هر روز — باید روی همه مثبت بماند."""
    out = []
    for dstr, ticks in days:
        pp = dataclasses_replace(
            base, trigger_sec=tsec, baseline_sec=tsec, trigger_mult=tmult,
            fixed_hold_sec=(val if kind == "fixed" else 0.0),
            retrace_frac=(val if kind == "trail" else 0.5),
        )
        r = run_spike(ticks, pp)
        sm = summarize(r["trades"])
        out.append({"date": dstr, "signals": r["signals"], **sm})
    return out


# ────────────────────────── خط فرمان ──────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="spike engine on real ticks (ORDERS=0)")
    ap.add_argument("symbol")
    ap.add_argument("--dates", required=True, help="YYYY-MM-DD,YYYY-MM-DD,...")
    ap.add_argument("--hours", default="8-20")
    # پیش‌فرض باید با SpikeParams یکی باشد. قبلاً ۳۰ بود و دیتاکلاس ۶۰،
    # پس سربرگ ۳۰s چاپ می‌کرد در حالی که «معمول» در ۶۰s حساب می‌شد.
    ap.add_argument("--trigger-sec", type=float, default=60.0)
    ap.add_argument("--trigger-mult", type=float, default=4.0)
    ap.add_argument("--stop-atr", type=float, default=1.5)
    ap.add_argument("--add-step", type=float, default=0.5)
    ap.add_argument("--max-positions", type=int, default=3)
    ap.add_argument("--retrace-frac", type=float, default=0.5)
    ap.add_argument("--risk-usd", type=float, default=50.0)
    ap.add_argument("--commission-per-lot", type=float, default=0.0)
    ap.add_argument("--min-move", type=float, default=1.0,
                    help="حداقل حرکت مطلق به دلار (برای بازار آرام)")
    ap.add_argument("--slip", type=float, default=0.0,
                    help="لغزش هر پر کردن به دلار (۰ = بدترین حالت صفر)")
    ap.add_argument("--trail-arm-spread", type=float, default=6.0,
                    help="تریل فقط وقتی اوج ≥ این‌قدر × اسپرد")
    ap.add_argument("--trail-arm-atr", type=float, default=1.0,
                    help="یا اوج ≥ این‌قدر × نوسان پنجره")
    ap.add_argument("--max-hold", type=float, default=900.0)
    ap.add_argument("--study", action="store_true",
                    help="فقط مطالعه‌ی ورود: بازده خام بعد از هر سیگنال")
    ap.add_argument("--fixed-hold", type=float, default=0.0,
                    help="خروج در این ثانیه، بدون استاپ و تریل (۰ = خاموش)")
    ap.add_argument("--sweep", action="store_true",
                    help="جارو: ۳۲ ترکیب ورود/خروج روی همان تیک‌ها")
    args = ap.parse_args()

    from tick_feed import ReadOnlyTickFeed, load_ticks
    from daytrade_mt5_readonly_check import loopback_native, exact_symbol, find, number
    from trade_mcp.config import Config, load_dotenv
    from trade_mcp.multi_symbol_aw_v4 import DEFAULT_ALPARI_SPECS

    sym = args.symbol
    for cand in [Path.cwd() / ".env", Path.home() / "trade-mcp-live" / ".env",
                 Path.home() / "lat-audit" / ".env", ROOT / ".env"]:
        if cand.is_file():
            load_dotenv(cand)
    for bare, full in (("MCP_URL", "TRADE_MCP_MCP_URL"), ("MCP_TOKEN", "TRADE_MCP_MCP_TOKEN")):
        if os.environ.get(bare) and not os.environ.get(full):
            os.environ[full] = os.environ[bare]
    cfg = Config.from_env()
    if not cfg.mcp_token:
        print("✗ توکن MT5 پیدا نشد.", file=sys.stderr)
        return 2
    spec = DEFAULT_ALPARI_SPECS.get(sym)
    if spec is None:
        print(f"✗ {sym} در جدول اسپک نیست.", file=sys.stderr)
        return 2
    digits = int(spec.digits)

    print("=" * 90)
    print(f"SPIKE ENGINE  —  {sym}   [v{SCRIPT_VERSION}]")
    print("=" * 90)
    print(f"  تشخیص {args.trigger_mult}× معمول در {args.trigger_sec:.0f}s  |  "
          f"استاپ {args.stop_atr}×ATR  |  اضافه هر {args.add_step}×استاپ تا {args.max_positions}")
    print(f"  خروج: تریل {args.retrace_frac:.0%} از اوج، فقط بعد از اوج ≥ "
          f"{max(args.trail_arm_spread*0.45, 0):.2f} دلار")
    print(f"  حداقل حرکت {args.min_move:.2f} دلار  |  ریسک {args.risk_usd:.0f} USD/معامله")
    print(f"  ORDERS=0")
    print()

    dates = [d.strip() for d in args.dates.split(",") if d.strip()]
    h0, h1 = (float(x) for x in args.hours.split("-"))

    rows: list[dict[str, Any]] = []
    per_day: list[dict[str, Any]] = []
    all_trades: list[dict[str, Any]] = []
    studies: list[dict[str, Any]] = []
    ceilings: list[dict[str, Any]] = []
    sweep_days: list[tuple[str, list[dict[str, Any]]]] = []
    total_signals = 0

    with loopback_native():
        feed = ReadOnlyTickFeed(cfg.mcp_url, cfg.mcp_token, sym, timeout=120.0)
        try:
            feed.client.connect()
        except Exception as e:
            print(f"✗ اتصال: {e}", file=sys.stderr)
            return 2
        usd_unit = 0.0
        try:
            row = feed.client.call_tool("get_marketwatch_symbols",
                                        {"symbol": sym, "limit": 10, "include_hidden": True})
            from trade_mcp.mcpclient import McpHttpClient
            r = exact_symbol(McpHttpClient.structured_content(row), sym)
            ts_, tv = (number(find(r, "trade_tick_size", "tick_size")),
                       number(find(r, "trade_tick_value", "tick_value")))
            if ts_ > 0 and tv > 0:
                usd_unit = tv / ts_
        except Exception:
            pass
        if usd_unit <= 0:
            usd_unit = float(spec.contract_size)
        print(f"  $/واحد: {usd_unit:.2f}   digits {digits}")
        print()

        p = SpikeParams(
            trigger_sec=args.trigger_sec, trigger_mult=args.trigger_mult,
            stop_atr=args.stop_atr, add_step=args.add_step,
            max_positions=args.max_positions, retrace_frac=args.retrace_frac,
            risk_usd=args.risk_usd, usd_per_unit=usd_unit,
            commission_per_lot=args.commission_per_lot,
            min_move_usd=args.min_move, slip_usd=args.slip,
            trail_arm_spread=args.trail_arm_spread,
            trail_arm_atr=args.trail_arm_atr,
            max_hold_sec=args.max_hold,
            fixed_hold_sec=args.fixed_hold,
        )

        for dstr in dates:
            d = datetime.strptime(dstr, "%Y-%m-%d")
            start = d + timedelta(hours=h0)
            end = d + timedelta(hours=h1)
            print(f"  دانلود {dstr} {h0:.0f}:00–{h1:.0f}:00 ...", flush=True)
            ticks = load_ticks(feed, start, end, chunk_minutes=15)
            if len(ticks) < 100:
                print(f"    ✗ فقط {len(ticks)} تیک — رد شد")
                per_day.append({"date": dstr, "ticks": len(ticks), "n": 0,
                                "net": 0.0, "wins": 0, "losses": 0, "signals": 0})
                continue
            studies.append(entry_study(ticks, p))
            ceilings.append(ceiling_null(ticks, p))
            for sseed in (101, 202):
                ceilings.append(ceiling_null(surrogate(ticks, sseed), p))
            sweep_days.append((dstr, ticks))
            if args.study:
                print(f"    (مطالعه) {len(ticks)} تیک")
                continue
            r = run_spike(ticks, p)
            s = summarize(r["trades"])
            total_signals += r["signals"]
            for t in r["trades"]:
                t["date"] = dstr
            all_trades.extend(r["trades"])
            per_day.append({"date": dstr, "ticks": len(ticks), "n": s["n"],
                            "net": s["net"], "wins": s["wins"], "losses": s["losses"],
                            "signals": r["signals"], "wr": s["wr"],
                            "avg_w": s["avg_w"], "avg_l": s["avg_l"]})
            print(f"    {len(ticks)} تیک  {r['signals']} سیگنال  "
                  f"{s['n']} معامله  {s['net']:+.2f}", flush=True)

    print()
    print("=" * 90)
    print("  روز به روز")
    print("=" * 90)
    print(f"  {'تاریخ':<12s}{'تیک':>9s}{'سیگنال':>8s}{'معامله':>8s}"
          f"{'برد':>6s}{'باخت':>6s}{'خالص':>12s}")
    print("  " + "-" * 62)
    for r in per_day:
        print(f"  {r['date']:<12s}{r['ticks']:>9d}{r.get('signals',0):>8d}"
              f"{r['n']:>8d}{r.get('wins',0):>6d}{r.get('losses',0):>6d}"
              f"{r['net']:>+12.2f}")

    s = summarize(all_trades)
    print("  " + "-" * 62)
    print(f"  {'جمع':<12s}{sum(r['ticks'] for r in per_day):>9d}{total_signals:>8d}"
          f"{s['n']:>8d}{s['wins']:>6d}{s['losses']:>6d}{s['net']:>+12.2f}")
    print()

    print("=" * 90)
    print("  جزئیات")
    print("=" * 90)
    print(f"  نرخ برد:        {s['wr']:.1f}٪")
    print(f"  میانگین برد:    {s['avg_w']:+.2f}")
    print(f"  میانگین باخت:   {s['avg_l']:+.2f}")
    if s["avg_w"] and s["avg_l"]:
        be = abs(s["avg_l"]) / (s["avg_w"] + abs(s["avg_l"]))
        print(f"  سربه‌سر لازم:   {100*be:.1f}٪   حاشیه: {s['wr']-100*be:+.1f} واحد")
    print(f"  جمع سود:        {s['gross_w']:+.2f}")
    print(f"  جمع ضرر:        {s['gross_l']:+.2f}")
    print(f"  بیشترین افت:    {s['max_dd']:+.2f}")
    print()
    print(f"  سقف ممکن (MFE):  {s['ceiling']:+.2f}   ← اگر هر معامله دقیقاً روی")
    print(f"                   اوجش بسته می‌شد. میانه سود شناور هر معامله: {s['mfe_med']:+.2f}")
    if s["n"]:
        print(f"  معامله‌هایی که اصلاً سود شناور دیدند: {s['mfe_pos']} از {s['n']}")
    print(f"  میانگین مدت:    {s['hold']:.1f} ثانیه")
    print()

    if all_trades:
        print("  دلیل خروج:")
        rs: dict[str, list[float]] = {}
        for t in all_trades:
            rs.setdefault(t["reason"], []).append(t["pnl"])
        for r_, v in sorted(rs.items(), key=lambda kv: -sum(kv[1])):
            print(f"    {r_:<10s} {len(v):>4d}  {sum(v):>+10.2f}  "
                  f"(میانگین {sum(v)/len(v):>+8.2f})")
        print()
        longs = [t for t in all_trades if t["side"] == "buy"]
        shorts = [t for t in all_trades if t["side"] == "sell"]
        print(f"  خرید: {len(longs):>4d}  {sum(t['pnl'] for t in longs):>+10.2f}")
        print(f"  فروش: {len(shorts):>4d}  {sum(t['pnl'] for t in shorts):>+10.2f}")

    # ── مطالعه‌ی ورود ──
    print()
    print("=" * 90)
    print("  مطالعه‌ی ورود — آیا نقطه‌ی ورود اطلاعاتی دارد؟")
    print("=" * 90)
    tot = sum(x.get("n", 0) for x in studies)
    if not tot:
        print("  سیگنالی نبود.")
    else:
        print(f"  {tot} سیگنال  |  میانه اندازه‌ی حرکت هنگام سیگنال: "
              f"{statistics.median([x['move_med'] for x in studies if x.get('n')]):.2f}")
        print()
        print(f"  {'افق':>6s} {'سیگنال':>10s} {'بعد اسپرد':>11s} "
              f"{'تصادفی':>10s} {'تصادفی−اسپرد':>13s} {'اختلاف':>10s}")
        print("  " + "-" * 64)
        for h in HORIZONS:
            rows = [x["horizons"][h] for x in studies if x.get("n")]
            if not rows:
                continue
            nn = sum(r["n"] for r in rows)
            if not nn:
                continue
            sm = sum(r["mean"] * r["n"] for r in rows) / nn
            snm = sum(r["net_mean"] * r["n"] for r in rows) / nn
            nm = sum(r["null_mean"] * r["null_n"] for r in rows) / max(1, sum(r["null_n"] for r in rows))
            nnm = sum(r["null_net"] * r["null_n"] for r in rows) / max(1, sum(r["null_n"] for r in rows))
            print(f"  {h:>5.0f}s {sm:>+10.3f} {snm:>+11.3f} {nm:>+10.3f} "
                  f"{nnm:>+13.3f} {snm-nnm:>+10.3f}")
        print()
        print("  «سیگنال» = سود خام اگر بلافاصله در جهت موج وارد شوی و دقیقاً")
        print("  بعد از آن افق ببندی، بدون استاپ و تریل. «تصادفی» = همان کار")
        print("  ولی در زمان و جهت تصادفی، از همان روز. «اختلاف» = چیزی که")
        print("  سیگنال اضافه می‌کند. اگر اختلاف بعد از اسپرد مثبت نباشد،")
        print("  نقطه‌ی ورود اطلاعاتی ندارد و هیچ استاپی نجاتش نمی‌دهد.")

    # ── جهت: سیگنال در برابر جهت مخالف، و در برابر مسیر درهم‌ریخته ──
    print()
    print("=" * 90)
    print("  آیا سیگنال جهت را می‌داند؟ (همان لحظه، جهت مخالف = کنترل)")
    print("=" * 90)
    real_c = ceilings[0::3]
    null_c = ceilings[1::3] + ceilings[2::3]
    tot = sum(x.get("n", 0) for x in real_c)
    tot_n = sum(x.get("n", 0) for x in null_c)
    if not tot:
        print("  سیگنالی نبود.")
    else:
        print(f"  {tot} سیگنال روی روز واقعی  |  {tot_n} سیگنال روی مسیر درهم‌ریخته")
        print()
        print(f"  {'افق':>7s} {'واقعی':>10s} {'درهم‌ریخته':>12s} "
              f"{'سیگنال':>9s} {'مخالف':>9s} {'خطا':>7s} {'p':>6s}")
        print("  " + "-" * 66)
        for h in (60.0, 120.0, 300.0, 600.0):
            rr = [x["h"][h] for x in real_c if x.get("n") and h in x["h"]]
            nn = [x["h"][h] for x in null_c if x.get("n") and h in x["h"]]
            if not rr:
                continue
            pair_r = statistics.mean([r["pair"] for r in rr])
            pair_n = statistics.mean([r["pair"] for r in nn]) if nn else 0.0
            same_r = statistics.mean([r["same"] for r in rr])
            opp_r = statistics.mean([r["opp"] for r in rr])
            se = max(r["se"] for r in rr)
            pv = max(r["p"] for r in rr)
            print(f"  {h:>6.0f}s {pair_r:>+10.3f} {pair_n:>+12.3f} "
                  f"{same_r:>+9.3f} {opp_r:>+9.3f} {se:>7.3f} {pv:>5.0%}")
        print()
        print("  ستون «واقعی» = سیگنال منها جهت مخالف، زوج‌به‌زوج.")
        print("  ستون «درهم‌ریخته» = همین سنجه روی همان روز با ترتیب بازده‌ها")
        print("  درهم. این خط پایه است: هر قدر سنجه در آن مثبت باشد،")
        print("  سوگیریِ سنجه است نه لبه‌ی بازار.")
        print()
        print("  شرط لبه: «واقعی» باید از «درهم‌ریخته» به‌روشنی بهتر باشد")
        print("  و p ≤ ۵٪. اگر برابر باشند، سیگنال جهت را نمی‌داند و")
        print("  هیچ خروجی‌ای نمی‌سازد.")

    if args.sweep and sweep_days:
        print()
        print("=" * 90)
        print("  جارو — ترکیب ورود × خروج، همان تیک‌ها، پُر کردن واقعی")
        print("=" * 90)
        print(f"  {'ورود':>12s} {'خروج':>9s} {'سیگنال':>7s} {'معامله':>7s} "
              f"{'برد':>5s} {'نرخ':>6s} {'خالص':>11s} {'سقف':>11s} {'افت':>9s}")
        print("  " + "-" * 84)
        rows = run_sweep(sweep_days, p)
        for r in sorted(rows, key=lambda x: -x["net"]):
            print(f"  {r['trigger']:>12s} {r['exit']:>9s} {r['signals']:>7d} "
                  f"{r['n']:>7d} {r['wins']:>5d} {r['wr']:>5.1f}% "
                  f"{r['net']:>+11.2f} {r['ceiling']:>+11.2f} {r['max_dd']:>9.2f}")
        print()
        best = max(rows, key=lambda x: x["net"])
        pos = [r for r in rows if r["net"] > 0]
        print(f"  ترکیب‌های مثبت: {len(pos)} از {len(rows)}")
        print()
        # همان ترکیب، روز به روز — برازش روی مجموع پنهان می‌ماند
        bt, bx = best["trigger"], best["exit"]
        tsec, tmult = (float(x.rstrip("sx")) for x in bt.split("/"))
        kind = "fixed" if not bx.startswith("trail") else "trail"
        val = float(bx.split()[-1].rstrip("s"))
        print(f"  بهترین ترکیب روز به روز — ورود {bt} / خروج {bx}:")
        print(f"  {'تاریخ':<12s}{'سیگنال':>8s}{'معامله':>8s}{'برد':>6s}{'باخت':>6s}{'خالص':>12s}{'سقف':>12s}")
        print("  " + "-" * 64)
        for r in run_best_per_day(sweep_days, p, tsec, tmult, kind, val):
            print(f"  {r['date']:<12s}{r['signals']:>8d}{r['n']:>8d}"
                  f"{r['wins']:>6d}{r['losses']:>6d}{r['net']:>+12.2f}{r['ceiling']:>+12.2f}")
        print()
        print("  ⓘ سقف = اگر هر معامله دقیقاً روی اوجش بسته می‌شد.")
        print("    اگر سقف مثبت باشد ولی خالص منفی، پول در موج هست و")
        print("    خروج آن را از دست می‌دهد → مشکل خروج.")
        print("    اگر سقف هم منفی باشد، ورود غلط است → مشکل ورود.")
        print("    اگر بهترین ترکیب فقط روی یک روز مثبت باشد، برازش است نه لبه.")

    print()
    print("  هیچ چیزی تغییر نکرد. ORDERS=0.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
