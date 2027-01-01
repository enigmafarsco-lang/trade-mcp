"""سبد درون‌روند با تریگر M1 — نسخهٔ ۲ (رفتارشناسی، نه فیت پارامتر).

چهار تغییر کلیدی نسبت به R51 (که با فرض «M2 شرط ورود + M1 تأیید» نوشته شد):

  ۱) **مسلح‌سازی زودتر (relaxed arm)**: شرط M2 که «آماده‌باش» را روشن می‌کند
     از شرط اصلی موتور **شل‌تر** است (`arm_lo` خیلی کم، فقط رنگ + بستهٔ هم‌جهت).
     پس مسلح‌شدن زودتر رخ می‌دهد و لازم نیست منتظر کندل M2 کامل بمانیم.

  ۲) **تریگر داخل همان کندل M2**: تا وقتی مسلح هستیم، *هر* کندل M1 داخل هر کندل
     M2 می‌تواند تریگر استارت بدهد (`m1_any_inside=True`). اگر کندل M1 تریگر
     نداد (مثلاً درهم‌تنگی یا فاصلهٔ کم خطوط)، مسلح‌سازی روی کندل‌های M2 بعدی
     ادامه دارد تا یا M1 تریگر بدهد یا رنگ عوض شود.

  ۳) **لگ‌های سبد با گیت‌های کندشونده** (نه فقط `step_bars` ثابت):
       - `gap_bars`  : حداقل فاصلهٔ کندلی از لگ قبلی، **صعودی** (لگ‌ها کندتر)
       - `widen_atr` : فاصلهٔ خطوط باید از لگ قبلی **بزرگ‌تر** شده باشد
       - `space_atr` : قیمت باید حداقل این مقدار ATR جلوتر از ورود لگ قبلی باشد
       - `max_run_atr`: اگر از ورود لگ اول بیش از این مقدار ATR جلو رفته باشیم،
         دیگر لگ جدید نمی‌گیریم (تعقیب نکن)
       - `max_basket_bars`: بعد از این تعداد کندل از استارت سبد، لگ جدید نه
       - `profit_gate` : اگر حتی یک لگ قبلی در ضرر شناور است، لگ جدید نه
       - `m1_leg_trigger`: تریگر M1 همان لحظه برای لگ‌های بعدی هم لازم است

  ۴) **قید «هر روند سبد نمی‌خواهد»**: بعد از بسته‌شدن یک سبد، تا رنگ عوض نشود
     (یا `rearm_bars` نگذرد) سبد جدید در همان جهت باز نمی‌شود
     (`one_basket_per_leg`) — این همان جایی است که در ماه‌های بد، سبدهای
     پشت‌سرهم روی یک روند فرسوده باز می‌شدند.

قرارداد بدون نگاه به آینده:
  - مسلح‌سازی در کندل i با بستهٔ همان کندل سنجیده می‌شود.
  - تریگر M1: فقط کندل‌های M1 با ts داخل بازهٔ همان کندل M2.
  - ورود: بازِ کندل M2 بعدی (i+1)؛ خروج: بستهٔ کندلی که شرط خروج در آن بود.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from typing import Any, Sequence

from trade_mcp import scalp_motor as sm
from trade_mcp.scalp_motor import Bar
from trade_mcp.scalp_m1_basket import build_m1


# ---------------------------------------------------------------- جدول M1
def m1_index_rows(m1: Sequence[Bar], m2: Sequence[Bar]) -> list[list[int]]:
    """برای هر کندل M2، فهرست ایندکس کندل‌های M1 داخل آن (بر اساس ts)."""
    n2 = len(m2)
    rows: list[list[int]] = [[] for _ in range(n2)]
    k = 0
    for i2 in range(n2):
        t0 = m2[i2].ts
        t1 = m2[i2 + 1].ts if i2 + 1 < n2 else t0 + 10 ** 9
        while k < len(m1) and m1[k].ts < t0:
            k += 1
        j = k
        while j < len(m1) and m1[j].ts < t1:
            rows[i2].append(j)
            j += 1
    return rows


def m1_triggers(m1: Sequence[Bar], bo: "B2Opts") -> list[int]:
    """تریگر M1 برای هر کندل M1 (۰/±۱) — کاملاً علّی و روی خود M1.

    شرط‌ها: فاصلهٔ EMA روی M1 ≥ آستانه (و/یا ≥ ضریبی از ATR روی M1)،
    بستهٔ کندل در جهت رنگ و آن‌طرف هر دو خط، و اختیاری «پاکی» n کندل.
    """
    n = len(m1)
    out = [0] * n
    if n == 0:
        return out
    closes = [b.close for b in m1]
    ef = sm.ema(closes, bo.m1_ema_fast)
    es = sm.ema(closes, bo.m1_ema_slow)
    a = sm.atr(m1, bo.m1_atr_period)
    for i in range(n):
        if ef[i] is None or es[i] is None:
            continue
        gap = abs(ef[i] - es[i])
        col = 1 if ef[i] > es[i] else -1
        # درهم‌تنگی: فاصلهٔ خطوط کم ⇒ تریگر نمی‌دهیم
        if bo.m1_tangle_atr > 0 and a[i] and gap < bo.m1_tangle_atr * a[i]:
            continue
        if bo.m1_gap_abs > 0 and gap < bo.m1_gap_abs:
            continue
        if bo.m1_clear_bars > 0:
            run, j = 0, i
            while j >= 0 and es[j] is not None:
                if (m1[j].low > es[j]) if col > 0 else (m1[j].high < es[j]):
                    run += 1
                    j -= 1
                else:
                    break
            if run < bo.m1_clear_bars:
                continue
        b = m1[i]
        if col > 0 and b.close > b.open and b.close > ef[i] and b.close > es[i]:
            out[i] = 1
        elif col < 0 and b.close < b.open and b.close < ef[i] and b.close < es[i]:
            out[i] = -1
    return out


def m1_trigger_on_m2(m1s: Sequence[int], rows: Sequence[Sequence[int]],
                     any_inside: bool = True) -> list[int]:
    """برای هر کندل M2: آیا کندل(های) M1 داخلش تریگر می‌دهد؟ (۰/±۱)"""
    out = [0] * len(rows)
    for i2, idxs in enumerate(rows):
        if not idxs:
            continue
        seq = idxs if any_inside else [idxs[-1]]
        for j in seq:
            if m1s[j] != 0:
                out[i2] = m1s[j]
                break
    return out


# ---------------------------------------------------------------- مسلح‌سازی M2
def arm_m2(bars: Sequence[Bar], o: sm.ScalpOpts, bo: "B2Opts"
           ) -> tuple[list[int], list[float]]:
    """مسلح‌سازی شل‌تر از شرط اصلی موتور: رنگ + بستهٔ هم‌جهت (+ دروازهٔ H1 اختیاری).

    خروجی: arm[i] ∈ {0,±1} و gap2[i] = |EMA_fast − EMA_slow|.
    """
    n = len(bars)
    closes = [b.close for b in bars]
    ef = sm.ema(closes, o.ema_fast)
    es = sm.ema(closes, o.ema_slow)
    h1 = sm.h1_direction(bars, bo.h1_ema, bo.h1_slope_bars) if bo.use_h1 else [0] * n
    arm = [0] * n
    gap2 = [0.0] * n
    for i in range(n):
        if ef[i] is None or es[i] is None:
            continue
        gap = abs(ef[i] - es[i])
        gap2[i] = gap
        col = 1 if ef[i] > es[i] else -1
        if bo.arm_lo > 0 and gap < bo.arm_lo:
            continue
        if bo.use_h1 and h1[i] != col:
            continue
        b = bars[i]
        if col > 0 and b.close > b.open and b.close > o_es(es, i):
            arm[i] = 1
        elif col < 0 and b.close < b.open and b.close < o_es(es, i):
            arm[i] = -1
    return arm, gap2


def o_es(es: Sequence[float | None], i: int) -> float:
    """بسته باید آن‌طرف خط کندل (EMA کندل) باشد."""
    v = es[i]
    return v if v is not None else 0.0


# ------------------------------------------------- مسلح‌سازی جزئی داخل کندل M2
def arm_partial_on_m1(m2: Sequence[Bar], m1: Sequence[Bar], rows: Sequence[Sequence[int]],
                      o: sm.ScalpOpts, bo: "B2Opts") -> list[int]:
    """برای هر کندل M2: آیا مسلح‌سازی در **وسط** همان کندل (با بستهٔ جزئی M1) زودتر روشن شد؟

    EMA کندل M2 با جایگزینی بستهٔ همان کندل با بستهٔ M1 جاری محاسبه می‌شود:
        ef_partial = a*m1_close + (1-a)*ef_prev
    این کاملاً علّی است و باعث می‌شود شرط ورود یک کندل M2 زودتر آماده شود.
    """
    n = len(m2)
    out = [0] * n
    if n < 2 or not m1:
        return out
    closes = [b.close for b in m2]
    ef = sm.ema(closes, o.ema_fast)
    es = sm.ema(closes, o.ema_slow)
    af = 2.0 / (o.ema_fast + 1)
    as_ = 2.0 / (o.ema_slow + 1)
    for i in range(1, n):
        idxs = rows[i]
        if not idxs:
            continue
        pf, ps = ef[i - 1], es[i - 1]
        if pf is None or ps is None:
            continue
        for j in idxs:
            c = m1[j].close
            pf = af * c + (1 - af) * pf
            ps = as_ * c + (1 - as_) * ps
            gap = abs(pf - ps)
            col = 1 if pf > ps else -1
            if bo.arm_lo > 0 and gap < bo.arm_lo:
                continue
            b = m2[i]
            ok = (c > b.open and c > ps) if col > 0 else (c < b.open and c < ps)
            if ok:
                out[i] = col
                break
    return out


def m1_entry_points(m2: Sequence[Bar], m1: Sequence[Bar], rows: Sequence[Sequence[int]],
                    m1s: Sequence[int], arm_p: Sequence[int]) -> list[tuple[int, int, int]]:
    """نقاط ورود روی M1: (ایندکس کندل M2، ایندکس کندل M1 تریگر، جهت).

    شرط: مسلح‌سازی جزئی در همان کندل M2 روشن باشد و کندل M1 داخلش تریگر بدهد.
    """
    out: list[tuple[int, int, int]] = []
    for i, idxs in enumerate(rows):
        a = arm_p[i]
        if a == 0:
            continue
        for j in idxs:
            if m1s[j] == a:
                out.append((i, j, a))
                break
    return out


# ---------------------------------------------------------------- پیکربندی
@dataclass(frozen=True)
class B2Opts:
    # --- تریگر M1
    m1_seconds: int = 60
    m1_ema_fast: int = 10
    m1_ema_slow: int = 20
    m1_atr_period: int = 14
    m1_gap_abs: float = 0.0
    m1_tangle_atr: float = 0.15
    m1_clear_bars: int = 0
    m1_any_inside: bool = True
    m1_entry: bool = False      # ورود روی بازِ M1 بعد (به‌جای بازِ M2 بعد)
    # --- مسلح‌سازی (شل)
    arm_lo: float = 0.0
    use_h1: bool = True
    h1_ema: int = 21
    h1_slope_bars: int = 31
    # --- گیت لگ‌های سبد (کندشونده)
    max_legs: int = 4
    gap_bars: tuple[int, ...] = (1, 3, 6)
    widen_atr: float = 0.25
    space_atr: float = 0.6
    max_run_atr: float = 4.0
    max_basket_bars: int = 40
    profit_gate: bool = True
    m1_leg_trigger: bool = True
    # --- هر روند سبد نمی‌خواهد
    one_basket_per_leg: bool = True
    rearm_bars: int = 0
    # --- بستن
    exit_modes: tuple[str, ...] = ("colour",)
    tail_pair_keep_last: bool = True
    tail_requires_pair: bool = False
    sl_atr: float = 8.4
    use_stop: bool = False
    lots: tuple[float, ...] = (0.02, 0.02, 0.02, 0.02)

    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, default=str)


def parse_b2(payload: dict[str, Any]) -> B2Opts:
    d = B2Opts()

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

    return B2Opts(
        m1_seconds=int(num("m1_seconds", d.m1_seconds, 15, 900)),
        m1_ema_fast=int(num("m1_ema_fast", d.m1_ema_fast, 2, 500)),
        m1_ema_slow=int(num("m1_ema_slow", d.m1_ema_slow, 2, 1000)),
        m1_atr_period=int(num("m1_atr_period", d.m1_atr_period, 2, 200)),
        m1_gap_abs=num("m1_gap_abs", d.m1_gap_abs, 0.0, 200.0),
        m1_tangle_atr=num("m1_tangle_atr", d.m1_tangle_atr, 0.0, 10.0),
        m1_clear_bars=int(num("m1_clear_bars", d.m1_clear_bars, 0, 50)),
        m1_any_inside=bool(payload.get("m1_any_inside", d.m1_any_inside)),
        m1_entry=bool(payload.get("m1_entry", d.m1_entry)),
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
        exit_modes=tuple(payload.get("exit_modes") or d.exit_modes),
        tail_pair_keep_last=bool(payload.get("tail_pair_keep_last", d.tail_pair_keep_last)),
        tail_requires_pair=bool(payload.get("tail_requires_pair", d.tail_requires_pair)),
        sl_atr=num("sl_atr", d.sl_atr, 0.0, 50.0),
        use_stop=bool(payload.get("use_stop", d.use_stop)),
        lots=tup("lots", d.lots),
    )


def _at(v: Sequence, i: int, default=0.0):
    if not v:
        return default
    return v[min(max(i, 0), len(v) - 1)]


# ---------------------------------------------------------------- اجرا
def run_b2(m2: Sequence[Bar], o: sm.ScalpOpts, bo: B2Opts,
           ticks: Sequence[Any] | None = None) -> dict[str, Any]:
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

    arm, gap2 = arm_m2(m2, o, bo)
    m1 = build_m1(ticks, m2, o, bo.m1_seconds)
    rows = m1_index_rows(m1, m2)
    m1s = m1_triggers(m1, bo)
    trig = m1_trigger_on_m2(m1s, rows, bo.m1_any_inside)
    arm_p = arm_partial_on_m1(m2, m1, rows, o, bo) if bo.m1_entry else [0] * n

    spread_measured = o.spread_mode == "measured" and any(b.spread > 1e-9 for b in m2[:50])
    sp_flat = o.flat_spread

    def sp_of(b: Bar) -> float:
        return b.spread if spread_measured else sp_flat

    def _exit_why(j: int, side: int, j0: int) -> str:
        if j <= j0:
            return ""
        for mm in bo.exit_modes:
            if mm in ("colour", "ema_cross") and colour[j] == -side:
                return mm
        return ""

    legs_out: list[dict[str, Any]] = []
    baskets: list[dict[str, Any]] = []

    last_exit_bar = -10 ** 9
    last_basket_side = 0
    last_basket_colour_seen = 0

    i = 0
    while i < n - 2:
        if bo.m1_entry:
            side = arm_p[i]
            j1 = -1
            if side != 0:
                for jj in rows[i]:
                    if m1s[jj] == side:
                        j1 = jj
                        break
            if side == 0 or j1 < 0 or j1 + 1 >= len(m1):
                i += 1
                continue
        else:
            side = arm[i]
            j1 = -1
            if side == 0 or trig[i] != side:
                i += 1
                continue
        # --- قید شروع سبد جدید
        if i - last_exit_bar < bo.rearm_bars:
            i += 1
            continue
        if bo.one_basket_per_leg and last_basket_side == side:
            # تا رنگ عوض نشده، سبد جدید در همان جهت باز نمی‌شود
            flipped = any(colour[k] == -side for k in range(last_exit_bar + 1, i + 1))
            if not flipped:
                i += 1
                continue
        ent = i + 1
        if ent >= n:
            break
        atr_i = atr[i] or 0.0
        risk = bo.sl_atr * atr_i
        if bo.m1_entry:
            eb = m1[j1 + 1]
            sp_e = sp_of(m2[i])
            en_px = (eb.open + sp_e) if side > 0 else eb.open
            legs = [{"bar": ent, "ts": eb.ts, "lot": _at(bo.lots, 0, o.lot),
                     "entry": en_px, "spread": sp_e, "signal_bar": i,
                     "m1_entry": True}]
        else:
            legs = [{"bar": ent, "ts": m2[ent].ts, "lot": _at(bo.lots, 0, o.lot),
                     "entry": (m2[ent].open + sp_of(m2[ent])) if side > 0 else m2[ent].open,
                     "spread": sp_of(m2[ent]), "signal_bar": i}]
        exit_map: dict[int, tuple[int, str]] = {}
        j = ent
        while j < n:
            b = m2[j]
            # حد ضرر اختیاری روی لگ اول
            if bo.use_stop and risk > 0 and j > ent:
                if (side > 0 and b.low <= legs[0]["entry"] - risk) or \
                        (side < 0 and b.high >= legs[0]["entry"] + risk):
                    exit_map = {k: (j, "stop") for k in range(len(legs))}
                    break
            why = _exit_why(j, side, ent)
            keep_last = bo.tail_pair_keep_last and (len(legs) >= 2 or not bo.tail_requires_pair)
            if why:
                last_k = len(legs) - 1
                for k in range(len(legs)):
                    if keep_last and k == last_k:
                        continue
                    exit_map[k] = (j, why)
                if not (keep_last and last_k not in exit_map):
                    break
            if keep_last and (len(legs) - 1) not in exit_map and colour[j] == -side:
                exit_map[len(legs) - 1] = (j, "colour_tail")
                break
            # ---------------- لگ جدید
            if len(legs) < bo.max_legs and (len(legs) - 1) not in exit_map \
                    and arm[j] == side and j + 1 < n:
                if bo.m1_leg_trigger and trig[j] != side:
                    j += 1
                    continue
                k_idx = len(legs)
                prev = legs[-1]
                ok = True
                # ۱) فاصلهٔ کندلی کندشونده
                if (j - prev["bar"]) < int(_at(bo.gap_bars, k_idx - 1, 1)):
                    ok = False
                # ۲) فاصلهٔ خطوط باید از لگ قبلی بزرگ‌تر شده باشد
                if ok and bo.widen_atr > 0 and atr[j]:
                    if gap2[j] < gap2[prev["signal_bar"]] + bo.widen_atr * atr[j]:
                        ok = False
                # ۳) پیشروی قیمت نسبت به ورود لگ قبلی
                if ok and bo.space_atr > 0 and atr[j]:
                    adv = side * (b.close - prev["entry"])
                    if adv < bo.space_atr * atr[j]:
                        ok = False
                # ۴) تعقیب نکن: از ورود لگ اول خیلی جلو نرفته باشیم
                if ok and bo.max_run_atr > 0 and atr[j]:
                    run_adv = side * (b.close - legs[0]["entry"])
                    if run_adv > bo.max_run_atr * atr[j]:
                        ok = False
                # ۵) عمر سبد
                if ok and (j - legs[0]["signal_bar"]) > bo.max_basket_bars:
                    ok = False
                # ۶) لگ جدید وقتی سبد در ضرر شناور است نه
                if ok and bo.profit_gate:
                    if any(side * (b.close - lg["entry"]) <= 0 for lg in legs):
                        ok = False
                if ok:
                    nb = m2[j + 1]
                    legs.append({"bar": j + 1, "ts": nb.ts,
                                 "lot": _at(bo.lots, k_idx, o.lot),
                                 "entry": (nb.open + sp_of(nb)) if side > 0 else nb.open,
                                 "spread": sp_of(nb), "signal_bar": j})
            j += 1
        if not exit_map:
            exit_map = {k: (n - 1, "open_end") for k in range(len(legs))}
        rows_out = []
        for k, lg in enumerate(legs):
            xi, reason = exit_map.get(k, (n - 1, "open_end"))
            xi = min(xi, n - 1)
            xb = m2[xi]
            px = xb.close if side > 0 else xb.close + sp_of(xb)
            pts = (px - lg["entry"]) if side > 0 else (lg["entry"] - px)
            usd = pts * lg["lot"] * 100.0
            rows_out.append({**lg, "exit": round(px, 5), "exit_bar": int(xi),
                             "exit_ts": xb.ts, "pts": round(pts, 4), "usd": round(usd, 2),
                             "side": "long" if side > 0 else "short", "reason": reason,
                             "leg_index": k, "bars": int(xi) - lg["bar"],
                             "tail_pair_last": bool(bo.tail_pair_keep_last and k == len(legs) - 1)})
        legs_out.extend(rows_out)
        ex_bar = max(v[0] for v in exit_map.values())
        baskets.append({"side": side, "entry_bar": ent, "n_legs": len(legs),
                        "usd": round(sum(r["usd"] for r in rows_out), 2),
                        "exit_bar": ex_bar,
                        "reasons": [v[1] for v in exit_map.values()],
                        "bars_len": ex_bar - ent})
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
    """آمار بدون زوج دم (لگ آخر هر سبد) — ملاک قضاوت کاربر."""
    legs = [x for x in res["legs"] if not x["tail_pair_last"]]
    wins = [x for x in legs if x["usd"] > 0]
    losses = [-x["usd"] for x in legs if x["usd"] <= 0]
    return {"trades": len(legs), "net": round(sum(x["usd"] for x in legs), 2),
            "wins": len(wins), "losses": len(losses),
            "pf": round(sum(x["usd"] for x in wins) / sum(losses), 3) if losses else None}
