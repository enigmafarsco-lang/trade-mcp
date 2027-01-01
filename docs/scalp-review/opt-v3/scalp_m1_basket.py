"""سبد درون‌روند با «تریگر شروع M1» (R51 اصلاح‌شده).

تعریف درست (طبق گفتهٔ کاربر):

  * **شرط ورود و جهت را کندل M2 می‌دهد** — دقیقاً همان شرط‌های موتور
    (`ema/slope/gap/clear_bars/h1/ma1/...`). تا وقتی شرط M2 محقق نشده، هیچ
    کاری نمی‌کنیم.
  * **وقتی شرط M2 در کندل i محقق شد، همان لحظه کندل M1 بررسی می‌شود** تا
    «تریگر شروع» تأیید کند (آخرین کندل M1 داخل همان کندل M2 — لحظهٔ بسته‌شدن M2).
    اگر M1 تأیید کرد ⇒ سیگنال می‌خورد و معامله روی **بازِ کندل M2 بعدی** باز می‌شود.
  * **معاملهٔ دوم (و سوم و ...) در همان روند**: بعد از استارت معاملهٔ اول، از
    کندل‌های **M2 بعدی** دوباره شرط M2 سنجیده می‌شود؛ با هر بار محقق‌شدن شرط M2
    (+ تأیید M1 همان لحظه) و رعایت فاصله‌های نزولی، لگ بعدی باز می‌شود.
  * **بستن**: همه با هم و با یک شرط (`exit_modes`)، به‌جز **آخرین معاملهٔ سبد**
    که «پیش از تقاطع EMA10/20» باز مانده و تا تقاطع باز می‌ماند (استثنای زوج دم).

قراردادها (بدون نگاه به آینده):
  - شرط M2 در کندل i با بستهٔ همان کندل سنجیده می‌شود.
  - تریگر M1: آخرین کندل M1 با ts ≤ ts کندل i (لحظهٔ بسته شدن M2).
  - ورود: بازِ کندل M2 بعدی (i+1)؛ خروج: بستهٔ کندلی که شرط خروج در آن برقرار شد.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from typing import Any, Sequence

from trade_mcp import scalp_motor as sm
from trade_mcp.scalp_motor import Bar


# ---------------------------------------------------------------- تریگر M1
def build_m1(ticks: Sequence[Any] | None, m2: Sequence[Bar], o: sm.ScalpOpts,
             m1_sec: int) -> list[Bar]:
    """کندل‌های M1: از تیک اگر بود، وگرنه تقسیم خطی هر M2."""
    if ticks is not None and len(ticks) > 0:
        return sm.build_bars(ticks, m1_sec)
    k = max(1, int(round(o.seconds / m1_sec)))
    out: list[Bar] = []
    for b in m2:
        for j in range(k):
            oo = b.open + (b.close - b.open) * (j / k)
            cc = b.open + (b.close - b.open) * ((j + 1) / k)
            hi, lo = max(oo, cc), min(oo, cc)
            if j == 0:
                hi, lo = max(hi, b.high), min(lo, b.low)
            out.append(Bar(b.ts + j * m1_sec, oo, hi, lo, cc, b.spread))
    return out


def m1_confirm_on_m2(m1: Sequence[Bar], m2: Sequence[Bar], bo: "M1BasketOpts") -> list[int]:
    """برای هر کندل M2: آخرین کندل M1 داخل آن، آیا تریگر تریگر M1 را می‌دهد؟ (۰/±۱)

    شرط‌های تریگر M1 همان خانوادهٔ شروط موتور است (فاصلهٔ EMA، هم‌جهتی، پاکی خط).
    """
    n2 = len(m2)
    out = [0] * n2
    if not m1:
        return out
    closes = [b.close for b in m1]
    ef = sm.ema(closes, bo.m1_ema_fast)
    es = sm.ema(closes, bo.m1_ema_slow)
    a = sm.atr(m1, 14)
    # آخرین کندل M1 هر کندل M2
    j = 0
    last_of_m2 = [0] * n2
    for k, b in enumerate(m1):
        while j < n2 and m2[j].ts <= b.ts:
            last_of_m2[j] = k
            j += 1
    for i2 in range(n2):
        j1 = last_of_m2[i2]
        # اگر برای این M2 کندل M1 نیفتاده بود، از نزدیک‌ترین قبلی استفاده کن
        if m2[i2].ts > m1[j1].ts + 3 * bo.m1_seconds:
            continue
        if ef[j1] is None or es[j1] is None:
            continue
        gap = abs(ef[j1] - es[j1])
        col = 1 if ef[j1] > es[j1] else -1
        if bo.m1_gap_abs > 0 and gap < bo.m1_gap_abs:
            continue
        if bo.m1_gap_atr > 0 and a[j1] and gap < bo.m1_gap_atr * a[j1]:
            continue
        if bo.m1_clear_bars > 0:
            run, kk = 0, j1
            while kk >= 0 and es[kk] is not None:
                good = (m1[kk].low > es[kk]) if col > 0 else (m1[kk].high < es[kk])
                if not good:
                    break
                run += 1
                kk -= 1
            if run < bo.m1_clear_bars:
                continue
        b = m1[j1]
        if col > 0 and b.close > b.open and b.close > ef[j1] and b.close > es[j1]:
            if bo.m1_max_dist_abs <= 0 or abs(b.close - ef[j1]) <= bo.m1_max_dist_abs:
                out[i2] = 1
        elif col < 0 and b.close < b.open and b.close < ef[j1] and b.close < es[j1]:
            if bo.m1_max_dist_abs <= 0 or abs(b.close - ef[j1]) <= bo.m1_max_dist_abs:
                out[i2] = -1
    return out


# ---------------------------------------------------------------- شرط M2
def m2_setup(bars: Sequence[Bar], o: sm.ScalpOpts, bo: "M1BasketOpts"
             ) -> tuple[list[int], list[float]]:
    """شرط و جهت را از M2 می‌دهد — همان خانوادهٔ شروط موتور.

    خروجی:
      sig2[i]: جهت مجاز در کندل i از نگاه M2 (۱/۰/−۱)
      gap2[i]: |EMA10 − EMA20| همان کندل (برای آستانه‌های نزولی)

    شرط‌ها: رنگ هم‌جهت، بستهٔ کندل در جهت رنگ و بالای/زیر هر دو خط، فاصلهٔ خطوط
    ≥ آستانهٔ مسلح‌سازی، اختیاری `clear_bars` و دروازه‌های H1/MA.
    """
    n = len(bars)
    closes = [b.close for b in bars]
    ef = sm.ema(closes, o.ema_fast)
    es = sm.ema(closes, o.ema_slow)
    a = sm.atr(bars, o.atr_period)
    h1 = sm.h1_direction(bars, bo.h1_ema, bo.h1_slope_bars) if bo.use_h1 else [0] * n
    ma = None
    if bo.use_ma_gate:
        ma_c = sm.ema(closes, bo.ma_gate_n)
        ma = [0] * n
        for i in range(n):
            if ma_c[i] is None:
                continue
            back = ma_c[i - bo.ma_gate_slope_bars] if i >= bo.ma_gate_slope_bars else ma_c[i]
            if back is None:
                back = ma_c[i]
            d = ma_c[i] - back
            ma[i] = 1 if d > 0 else (-1 if d < 0 else 0)
    sig2 = [0] * n
    gap2 = [0.0] * n
    for i in range(n):
        if ef[i] is None or es[i] is None:
            continue
        gap = abs(ef[i] - es[i])
        gap2[i] = gap
        col = 1 if ef[i] > es[i] else -1
        b = bars[i]
        arm = bo.arm_thr
        if arm > 0 and gap < arm:
            continue
        if bo.use_clear_bars > 0:
            run, j = 0, i
            while j >= 0 and es[j] is not None:
                good = (bars[j].low > es[j]) if col > 0 else (bars[j].high < es[j])
                if not good:
                    break
                run += 1
                j -= 1
            if run < bo.use_clear_bars:
                continue
        if bo.use_h1 and h1[i] != col:
            continue
        if bo.use_ma_gate and ma is not None and ma[i] != col:
            continue
        if col > 0 and b.close > b.open and b.close > ef[i] and b.close > es[i]:
            sig2[i] = 1
        elif col < 0 and b.close < b.open and b.close < ef[i] and b.close < es[i]:
            sig2[i] = -1
    return sig2, gap2


# ---------------------------------------------------------------- پیکربندی
@dataclass(frozen=True)
class M1BasketOpts:
    # تریگر M1 (فقط «تأیید لحظهٔ شروع»، نه منبع سیگنال)
    m1_confirm: bool = True
    m1_seconds: int = 60
    m1_ema_fast: int = 10
    m1_ema_slow: int = 20
    m1_gap_abs: float = 0.0
    m1_gap_atr: float = 0.0
    m1_clear_bars: int = 0
    m1_max_dist_abs: float = 0.0
    # دروازه‌های M2 (شرط ورود)
    arm_thr: float = 0.0
    use_h1: bool = True
    h1_ema: int = 21
    h1_slope_bars: int = 31
    use_ma_gate: bool = False
    ma_gate_n: int = 202
    ma_gate_slope_bars: int = 4
    use_clear_bars: int = 0
    # سبد نزولی
    max_legs: int = 4
    step_bars: tuple[int, ...] = (1, 2, 3, 4)
    arm_mult: tuple[float, ...] = (1.0, 1.25, 1.6, 2.0)
    step_gap_atr: tuple[float, ...] = (0.0, 0.3, 0.6, 1.0)
    lots: tuple[float, ...] = (0.02, 0.02, 0.02, 0.02)
    # بستن
    close_policy: str = "all_together"
    exit_modes: tuple[str, ...] = ("colour",)
    tail_pair_keep_last: bool = True
    # ریسک
    sl_atr: float = 8.4
    use_stop: bool = True

    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, default=str)


def parse_m1_basket(payload: dict[str, Any]) -> M1BasketOpts:
    d = M1BasketOpts()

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

    return M1BasketOpts(
        m1_confirm=bool(payload.get("m1_confirm", d.m1_confirm)),
        m1_seconds=int(num("m1_seconds", d.m1_seconds, 10, 900)),
        m1_ema_fast=int(num("m1_ema_fast", d.m1_ema_fast, 2, 500)),
        m1_ema_slow=int(num("m1_ema_slow", d.m1_ema_slow, 2, 1000)),
        m1_gap_abs=num("m1_gap_abs", d.m1_gap_abs, 0.0, 200.0),
        m1_gap_atr=num("m1_gap_atr", d.m1_gap_atr, 0.0, 10.0),
        m1_clear_bars=int(num("m1_clear_bars", d.m1_clear_bars, 0, 50)),
        m1_max_dist_abs=num("m1_max_dist_abs", d.m1_max_dist_abs, 0.0, 200.0),
        arm_thr=num("arm_thr", d.arm_thr, 0.0, 200.0),
        use_h1=bool(payload.get("use_h1", d.use_h1)),
        h1_ema=int(num("h1_ema", d.h1_ema, 2, 500)),
        h1_slope_bars=int(num("h1_slope_bars", d.h1_slope_bars, 1, 100)),
        use_ma_gate=bool(payload.get("use_ma_gate", d.use_ma_gate)),
        ma_gate_n=int(num("ma_gate_n", d.ma_gate_n, 2, 200000)),
        ma_gate_slope_bars=int(num("ma_gate_slope_bars", d.ma_gate_slope_bars, 1, 100)),
        use_clear_bars=int(num("use_clear_bars", d.use_clear_bars, 0, 50)),
        max_legs=int(num("max_legs", d.max_legs, 1, 12)),
        step_bars=tup("step_bars", d.step_bars, int),
        arm_mult=tup("arm_mult", d.arm_mult),
        step_gap_atr=tup("step_gap_atr", d.step_gap_atr),
        lots=tup("lots", d.lots),
        close_policy=str(payload.get("close_policy", d.close_policy)),
        exit_modes=tuple(payload.get("exit_modes") or d.exit_modes),
        tail_pair_keep_last=bool(payload.get("tail_pair_keep_last", d.tail_pair_keep_last)),
        sl_atr=num("sl_atr", d.sl_atr, 0.05, 50.0),
        use_stop=bool(payload.get("use_stop", d.use_stop)),
    )


def _at(v: Sequence, i: int, default=0.0):
    if not v:
        return default
    return v[min(i, len(v) - 1)]


def _exit_why(bo: M1BasketOpts, j: int, side: int, colour, ef, es, a1, a2) -> str:
    for m in bo.exit_modes:
        if m in ("colour", "ema_cross") and colour[j] == -side:
            return m
        if m == "ema_grad1_flip" and a1[j] is not None and j > 0 and a1[j - 1] is not None:
            if (side > 0 and a1[j] < a1[j - 1]) or (side < 0 and a1[j] > a1[j - 1]):
                return m
        if m == "ema_grad2_flip" and a2[j] is not None and j > 0 and a2[j - 1] is not None:
            if (side > 0 and a2[j] < a2[j - 1]) or (side < 0 and a2[j] > a2[j - 1]):
                return m
        if m == "ema1_turn" and j > 0 and ef[j] is not None and ef[j - 1] is not None:
            if (side > 0 and ef[j] < ef[j - 1]) or (side < 0 and ef[j] > ef[j - 1]):
                return m
        if m == "ema2_turn" and j > 0 and es[j] is not None and es[j - 1] is not None:
            if (side > 0 and es[j] < es[j - 1]) or (side < 0 and es[j] > es[j - 1]):
                return m
    return ""


def run_m1_basket(m2: Sequence[Bar], o: sm.ScalpOpts, bo: M1BasketOpts,
                  ticks: Sequence[Any] | None = None,
                  run: dict[str, Any] | None = None) -> dict[str, Any]:
    """اجرای کامل: شرط M2 ⇒ تأیید M1 همان لحظه ⇒ ورود بازِ M2 بعد ⇒ سبد نزولی ⇒ بستن."""
    n = len(m2)
    if n < 3:
        return {"baskets": [], "legs": [], "summary": {"trades": 0, "net_usd": 0.0}}

    # ---- اندیکاتورهای M2
    closes = [b.close for b in m2]
    ef = sm.ema(closes, o.ema_fast)
    es = sm.ema(closes, o.ema_slow)
    atr = sm.atr(m2, o.atr_period)
    colour = [0 if (ef[i] is None or es[i] is None) else (1 if ef[i] > es[i] else -1)
              for i in range(n)]

    sig2, gap2 = m2_setup(m2, o, bo)                  # شرط و جهت از M2
    m1c = m1_confirm_on_m2(build_m1(ticks, m2, o, bo.m1_seconds), m2, bo)

    need_g = any(x in bo.exit_modes for x in ("ema_grad1_flip", "ema_grad2_flip"))
    if need_g:
        g1 = sm.gradient(ef, max(1, o.grad_n))
        g2 = sm.gradient(es, max(1, o.grad_n))
        a1 = sm.rolling(g1, max(1, o.grad_avg_n), "avg")
        a2 = sm.rolling(g2, max(1, o.grad_avg_n), "avg")
    else:
        a1 = a2 = [None] * n

    spread_measured = o.spread_mode == "measured" and any(b.spread > 1e-9 for b in m2[:50])
    sp_flat = o.flat_spread

    def sp_of(b: Bar) -> float:
        return b.spread if spread_measured else sp_flat

    legs_out: list[dict[str, Any]] = []
    baskets: list[dict[str, Any]] = []

    # سیگنال نهایی: شرط M2 **و** تأیید M1 همان لحظه
    signal = [0] * n
    for i in range(n):
        if sig2[i] != 0 and (not bo.m1_confirm or m1c[i] == sig2[i]):
            signal[i] = sig2[i]

    i = 0
    while i < n - 1:
        side = signal[i]
        if side == 0 or atr[i] is None:
            i += 1
            continue
        ent = i + 1
        if ent >= n:
            break
        risk = bo.sl_atr * (atr[i] or 0.0)
        legs = [{"bar": ent, "ts": m2[ent].ts, "lot": _at(bo.lots, 0, o.lot),
                 "entry": (m2[ent].open + sp_of(m2[ent])) if side > 0 else m2[ent].open,
                 "spread": sp_of(m2[ent]), "signal_bar": i}]
        exit_map: dict[int, tuple[int, str]] = {}
        j = ent
        while j < n:
            b = m2[j]
            # ۱) حد ضرر سبد
            if bo.use_stop and risk > 0 and j > ent:
                if (side > 0 and b.low <= legs[0]["entry"] - risk) or \
                        (side < 0 and b.high >= legs[0]["entry"] + risk):
                    exit_map = {k: (j, "stop") for k in range(len(legs))}
                    break
            # ۲) شرط خروج
            why = _exit_why(bo, j, side, colour, ef, es, a1, a2) if j > ent else ""
            if why:
                if bo.close_policy == "sequential":
                    exit_map[len(legs) - 1] = (j, why)
                    break
                last = len(legs) - 1
                for k in range(len(legs)):
                    if bo.tail_pair_keep_last and k == last:
                        continue
                    exit_map[k] = (j, why)
                if not (bo.tail_pair_keep_last and last not in exit_map):
                    break
            # استثنای زوج دم: آخرین لگ فقط با تقاطع (colour) بسته می‌شود
            if bo.tail_pair_keep_last and (len(legs) - 1) not in exit_map and colour[j] == -side:
                exit_map[len(legs) - 1] = (j, "colour_tail")
            # ۳) لگ تازه: از کندل‌های M2 بعدی، با شرط M2 + تأیید M1 همان لحظه
            if bo.close_policy == "all_together" and len(legs) < bo.max_legs \
                    and (len(legs) - 1) not in exit_map and signal[j] == side and j + 1 < n:
                k_idx = len(legs)
                prev = legs[-1]
                want_bars = _at(bo.step_bars, k_idx - 1, 1)
                if (j - prev["bar"]) >= int(want_bars):
                    need_gap = bo.arm_thr * _at(bo.arm_mult, k_idx, 1.0)
                    ok_gap = gap2[j] >= need_gap
                    sg = _at(bo.step_gap_atr, k_idx, 0.0)
                    ok_dist = True
                    if sg > 0 and atr[j]:
                        ok_dist = abs(b.close - prev["entry"]) >= sg * atr[j]
                    if ok_gap and ok_dist:
                        nb = m2[j + 1]
                        legs.append({"bar": j + 1, "ts": nb.ts,
                                     "lot": _at(bo.lots, k_idx, o.lot),
                                     "entry": (nb.open + sp_of(nb)) if side > 0 else nb.open,
                                     "spread": sp_of(nb), "signal_bar": j})
            j += 1
        if not exit_map:
            exit_map = {k: (n - 1, "open_end") for k in range(len(legs))}
        rows = []
        for k, lg in enumerate(legs):
            xi, reason = exit_map.get(k, (n - 1, "open_end"))
            xi = min(xi, n - 1)
            xb = m2[xi]
            px = xb.close if side > 0 else xb.close + sp_of(xb)
            pts = (px - lg["entry"]) if side > 0 else (lg["entry"] - px)
            usd = pts * lg["lot"] * 100.0
            rows.append({**lg, "exit": round(px, 5), "exit_bar": int(xi),
                         "exit_ts": xb.ts, "pts": round(pts, 4), "usd": round(usd, 2),
                         "side": "long" if side > 0 else "short", "reason": reason,
                         "leg_index": k, "bars": int(xi) - lg["bar"],
                         "tail_pair_last": bool(bo.tail_pair_keep_last and k == len(legs) - 1)})
        legs_out.extend(rows)
        baskets.append({"side": side, "entry_bar": ent, "n_legs": len(legs),
                        "usd": round(sum(r["usd"] for r in rows), 2),
                        "exit_bar": max(v[0] for v in exit_map.values()),
                        "reasons": [v[1] for v in exit_map.values()]})
        i = max(max(v[0] for v in exit_map.values()), i + 1)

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
