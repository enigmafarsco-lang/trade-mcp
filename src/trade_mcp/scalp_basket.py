"""سبد پله‌ای اسکالپ (R33/R34) — چند ورود در یک روند، همه با هم بسته می‌شوند.

قواعد دقیق (همان که کاربر گفت):

  * لایهٔ اول وقتی شرط ورود موتور برقرار شد: لات **۰.۰۷**.
  * هر **۲ کندل** بعد لایهٔ بعد با لات نزولی: ۰.۰۶ → ۰.۰۵ → ۰.۰۴ → ۰.۰۳ → ۰.۰۲ → ۰.۰۱ —
    **اما فقط تا وقتی خط آبی و قرمز تقاطع نکرده باشند** (`legs_until_cross`). به‌محض اولین
    تقاطع EMA10/EMA20 در طول سبد، هیچ لایهٔ تازه‌ای باز نمی‌شود؛ سبدِ باز با قاعدهٔ خروجِ
    خودش بسته می‌شود. (R56 — درخواست کاربر: «تا وقتی باید معاملهٔ جدید باز شود که دو خط
    تقاطع نداشته باشند، نه اینکه همین‌طوری معامله باز کند».)
  * سبد **سقف لایه ندارد**؛ بعد از رسیدن به ۰.۰۱ بقیهٔ لایه‌ها هم با ۰.۰۱ باز می‌شوند.
  * خروج (همهٔ لایه‌ها با هم، یک قیمت) — نوعش قابل انتخاب است:
      ۱) `colour` : برگشت رنگ — EMA10 از طرف معامله رد شود (تقاطع).
      ۲) `slope`  : تغییر جهت شیب EMA10/EMA20 با **گارد**؛ `slope(j) = EMA(j) − EMA(j−bars)`
                    و بستن وقتی `slope × جهت سبد < −|گارد|` (شیب صفر بستن نیست).
  * وقتی سبد بسته شد و در کندل بعد شرط ورود هنوز برقرار بود، سبد **از اول** (لات ۰.۰۷)
    دوباره شروع می‌شود؛ پس قفل ورود مجدد روی سبد اعمال نمی‌شود.

هر دلار = حرکت قیمت × لات × ۱۰۰ (۱ لات XAU = ۱۰۰ اونس). ورود خرید روی ask و فروش روی bid
ثبت می‌شود تا اسپرد هر لایه یک‌بار پرداخت شود؛ خروج گروهی یک قیمت واحد برای همهٔ لایه‌ها دارد.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Sequence

from trade_mcp import scalp_motor as sm

# نردبان پیش‌فرض: ۰.۰۷ تا ۰.۰۱ و بعد از آن تا بی‌نهایت ۰.۰۱
LADDER = (0.07, 0.06, 0.05, 0.04, 0.03, 0.02, 0.01)
# نوع اتمام سبد: برگشت رنگ، شیب EMA با گارد، و شش قاعدهٔ ۸ تا ۱۳ که در موتور تک‌کندلی هم هست
EXIT_KINDS = ("colour", "slope", "ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign",
              "ema_cross", "ema1_turn", "ema2_turn")


@dataclass(frozen=True)
class BasketOpts:
    lots: tuple[float, ...] = LADDER   # پله‌های حجم؛ آخرین عدد تا بی‌نهایت تکرار می‌شود
    add_every: int = 2                 # هر چند کندل یک لایهٔ تازه
    max_legs: int = 0                  # ۰ = بدون سقف لایه
    contract_size: float = 100.0       # اونس در هر لات (XAU)
    # colour | slope | ema_grad1_flip | ema_grad2_flip | ema_grad1_sign | ema_cross | ema1_turn | ema2_turn
    exit_mode: str = "colour"
    close_on_colour: bool = True       # در حالت slope هم اگر رنگ برگشت ببندد (پیش‌فرض روشن)
    slope_guard: float = 0.0           # گارد شیب ($ حرکت در هر کندل)؛ ۰ = هر برگشتی کافی است
    slope_src: str = "ema10"           # ema10 | ema20
    slope_bars: int = 1                # شیب = تغییر EMA در این تعداد کندل
    close_on_avg_drop: bool = False    # قاعدهٔ قدیمی (غیرفعال؛ فقط برای مقایسه)
    avg_window: int = 1
    close_on_last_negative: bool = False
    last_neg_bars: int = 2
    sl_atr: float = 6.0                # حد ضرر سبد بر حسب ATR از ورود لایهٔ اول
    use_stop: bool = False             # پیش‌فرض خاموش (قواعد کاربر حد ضرر ندارد)
    use_tick: bool = False             # سنجش سود هر کندل روی تیک
    one_per_leg: bool = False          # پیش‌فرض خاموش: بعد از خروج، سبد از اول تکرار می‌شود
    legs_until_cross: bool = True       # R56: لایهٔ تازه فقط تا وقتی EMA10 و EMA20 تقاطع نکرده‌اند

    def key(self) -> str:
        return str(asdict(self))

    def lot_at(self, idx: int) -> float:
        """حجم لایهٔ شمارهٔ idx (۰ = لایهٔ اول). بعد از آخرین پله، آخرین پله تکرار می‌شود."""
        if idx < len(self.lots):
            return self.lots[idx]
        return self.lots[-1] if self.lots else 0.01


def _lines_ok(ef: Sequence[Any], es: Sequence[Any], i: int, side: int) -> bool:
    """آیا دو خط هنوز به نفع این طرف از هم جدا هستند؟ (تقاطع/بوسه ⇒ False)

    `colour` هیسترزیس دارد (`colour_min_atr`)، ولی کاربر روی چارت «برخورد/تقاطع خودِ خطوط»
    را می‌بیند؛ پس این تابع همان را می‌سنجد.
    """
    try:
        a, b = ef[i], es[i]
    except (IndexError, TypeError):
        return True          # دادهٔ EMA در دست نیست ⇒ دستِ این قید را باز می‌گذاریم
    if a is None or b is None:
        return True
    return (a - b) * side > 0


def _usd(pts: float, lot: float, contract: float) -> float:
    """سود/زیان دلاری یک لایه: حرکت قیمت × لات × اندازهٔ قرارداد."""
    return pts * lot * contract


def run_basket(bars: Sequence[sm.Bar], o: sm.ScalpOpts, b: BasketOpts,
               run: dict[str, Any] | None = None,
               ticks: Sequence[Any] | None = None) -> dict[str, Any]:
    """یک ماه را با سبد پله‌ای اجرا می‌کند. `run` = خروجی run_scalp همان bars.

    برای رفتار «بعد از خروج دوباره از اول»، `run` را با `reentry_lock=False` بسازید.
    """
    if run is None:
        run = sm.run_scalp(bars, o, None, None, None, ticks if b.use_tick else None)
    sig = run["signals"]
    colour = run["colour"]
    ef, es = run["ema_fast"], run["ema_slow"]
    atr = run["atr"]
    n = len(bars)
    eb = o.flat_spread if o.spread_mode != "measured" else None
    tx = sm._tick_arrays(ticks) if (b.use_tick and ticks) else None

    slope_src = ef if b.slope_src == "ema10" else es
    k = max(1, b.slope_bars)
    # آرایه‌های گرادیان متوسط، فقط اگر حالت خروج به آن‌ها نیاز داشته باشد (مثل موتور اصلی)
    need_grad = b.exit_mode in ("ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign")
    g1 = sm.gradient(ef, max(1, o.grad_n)) if need_grad else [None] * n
    g2 = sm.gradient(es, max(1, o.grad_n)) if need_grad else [None] * n
    a1 = sm.rolling(g1, max(1, o.grad_avg_n), "avg") if need_grad else [None] * n
    a2 = sm.rolling(g2, max(1, o.grad_avg_n), "avg") if need_grad else [None] * n
    guard = abs(b.slope_guard)

    leg_of = [0] * n
    _leg = 0
    for _i in range(1, n):
        if colour[_i] != colour[_i - 1] and colour[_i] != 0:
            _leg += 1
        leg_of[_i] = _leg

    baskets: list[dict[str, Any]] = []
    blocked_by_cross = 0      # R56: چند لایه فقط به‌خاطر تقاطع دو خط باز نشد
    i = 0
    while i < n - 1:
        side = sig[i]
        if side == 0 or atr[i] is None:
            i += 1
            continue
        ent = i + 1
        if b.one_per_leg and baskets and leg_of[ent] == baskets[-1]["leg"]:
            i += 1
            continue

        sp0 = eb if eb is not None else bars[ent].spread
        px0 = (bars[ent].open + sp0) if side > 0 else bars[ent].open
        legs: list[dict[str, Any]] = [
            {"bar": ent, "ts": bars[ent].ts, "lot": b.lot_at(0), "entry": px0,
             "pts": 0.0, "usd": 0.0, "spread": sp0}]
        nxt = 1
        anchor = px0
        risk = b.sl_atr * (atr[i] or 0.0)
        exit_reason = ""
        close_bar = ent
        prev_avg: float | None = None
        crossed = False           # R56: آیا در طول این سبد دو خط تقاطع کرده‌اند؟

        j = ent
        while j < n:
            bar = bars[j]
            sp = eb if eb is not None else bar.spread
            ref = bar.close
            if tx is not None:
                from bisect import bisect_left
                tts, tb, _ta = tx
                k0 = bisect_left(tts, bar.ts)
                k1 = bisect_left(tts, bar.ts + o.seconds)
                if k1 > k0:
                    ref = tb[k1 - 1]
            total = 0.0
            for lg in legs:
                pts = (ref - lg["entry"]) if side > 0 else (lg["entry"] - ref)
                lg["pts"] = pts
                lg["usd"] = _usd(pts, lg["lot"], b.contract_size)
                total += lg["usd"]
            avg = total / max(1, len(legs))
            # R56: تقاطع EMA10/EMA20 = پایان اجازهٔ باز کردن معاملهٔ تازه در این سبد
            if colour[j] != side or not _lines_ok(ef, es, j, side):
                crossed = True

            # ---- ۱) حد ضرر سبد (پیش‌فرض خاموش)
            if b.use_stop and risk > 0:
                if (side > 0 and ref <= anchor - risk) or (side < 0 and ref >= anchor + risk):
                    exit_reason, close_bar = "stop", j
                    break
            # ---- ۲) خروج اصلی: نوعِ انتخاب‌شدهٔ کاربر (برگشت رنگ یا هر یک از قاعده‌های ۸ تا ۱۳)
            if b.exit_mode == "slope":
                if j >= k and slope_src[j] is not None and slope_src[j - k] is not None:
                    slope = slope_src[j] - slope_src[j - k]
                    if slope * side < -guard:      # شیب صفر بستن نیست
                        exit_reason, close_bar = "slope_guard", j
                        break
            elif b.exit_mode == "colour":
                if b.close_on_colour and colour[j] == -side:
                    exit_reason, close_bar = "colour", j
                    break
            else:
                # همان موتور خروجِ معاملهٔ تک‌کندلی، فقط برای «سبد»: برگشت شیب گرادیان متوسط
                # EMA10/EMA20، تغییر علامت گرادیان متوسط، تقاطع EMA10/EMA20، تغییر جهت خط
                # EMA10/EMA20 — با همان تابع exit_reason موتور تا معنی دقیقاً یکی باشد.
                why = sm.exit_reason((b.exit_mode,), side, colour[j], ef[j], es[j], ref,
                                     a1, a2, j, efs=ef, ess=es, atr=atr[j],
                                     colour_min_atr=o.colour_min_atr)
                if why:
                    exit_reason, close_bar = (why[:-5] if why.endswith("_exit") else why), j
                    break
            # ---- ۲ب) خروج ۲ — گارد شیب: مستقل از نوع اتمام
            # در پنل، «خروج ۱» و «خروج ۲» دو کلید جدا کنار هم هستند، ولی تا R57 گارد شیب فقط
            # وقتی اثر داشت که نوع اتمام هم «۲ · تغییر شیب EMA با گارد» بود؛ با هر نوع اتمامِ
            # دیگر (مثل ۸) تیک‌زدنش هیچ کاری نمی‌کرد. از R58 مستقل عمل می‌کند:
            # اگر شیبِ خطِ انتخابی در جهت خلاف سبد از این عدد منفی‌تر شود، همهٔ لایه‌ها بسته می‌شوند.
            if b.exit_mode != "slope" and guard > 0 \
                    and j >= k and slope_src[j] is not None and slope_src[j - k] is not None:
                slope2 = slope_src[j] - slope_src[j - k]
                if slope2 * side < -guard:         # شیب صفر بستن نیست
                    exit_reason, close_bar = "slope_guard", j
                    break
            # ---- ۳) اگر با نوع اصلی پیدا نشد، برگشت رنگ به‌عنوان تورِ ایمنی (پیش‌فرض روشن)
            if b.exit_mode != "colour" and b.close_on_colour and colour[j] == -side:
                exit_reason, close_bar = "colour", j
                break
            # ---- ۴) قاعده‌های قدیمی (پیش‌فرض خاموش)
            if b.close_on_avg_drop and len(legs) >= 2 and j > ent + max(1, b.avg_window):
                if prev_avg is not None and avg < prev_avg - 1e-9:
                    exit_reason, close_bar = "avg_drop", j
                    break
            if b.close_on_last_negative and legs and (j - legs[-1]["bar"]) >= max(1, b.last_neg_bars) \
                    and legs[-1]["pts"] < 0:
                exit_reason, close_bar = "last_negative", j
                break
            prev_avg = avg

            # ---- لایهٔ تازه: هر `add_every` کندل — ولی (پیش‌فرض R56) فقط تا تقاطع نشدن دو خط
            _due = ((j - ent) >= max(1, b.add_every) and (j - ent) % max(1, b.add_every) == 0
                    and (b.max_legs == 0 or len(legs) < b.max_legs))
            if _due and b.legs_until_cross and crossed:
                blocked_by_cross += 1      # لحظهٔ لایهٔ تازه بود، ولی دو خط تقاطع کرده‌اند
            if _due and not (b.legs_until_cross and crossed):
                lot = b.lot_at(nxt)
                nxt += 1
                entry_px = (bar.close + sp) if side > 0 else bar.close
                legs.append({"bar": j, "ts": bar.ts, "lot": lot, "entry": entry_px,
                             "pts": 0.0, "usd": 0.0, "spread": sp})
                prev_avg = None
            j += 1

        if not exit_reason:                    # داده تمام شد و سبد باز ماند
            close_bar = min(n - 1, j)
            exit_reason = "open_end"
        xbar = bars[close_bar]
        xsp = eb if eb is not None else xbar.spread
        exit_px = xbar.close if side > 0 else xbar.close + xsp
        gross = 0.0
        for lg in legs:
            pts = (exit_px - lg["entry"]) if side > 0 else (lg["entry"] - exit_px)
            lg["exit"] = exit_px
            lg["pts"] = pts
            lg["usd"] = _usd(pts, lg["lot"], b.contract_size)
            gross += lg["usd"]
        spread_usd = sum(lg["lot"] * b.contract_size * lg["spread"] for lg in legs)
        baskets.append({
            "side": "long" if side > 0 else "short",
            "leg": leg_of[ent],
            "spread_usd": round(spread_usd, 2),
            "gross_usd": round(gross + spread_usd, 2),
            "signal_index": i, "entry_index": ent, "exit_index": close_bar,
            "entry_ts": bars[ent].ts, "exit_ts": xbar.ts,
            "legs": legs, "n_legs": len(legs), "crossed": crossed,
            "lots_total": round(sum(lg["lot"] for lg in legs), 4),
            "usd": round(gross, 2), "reason": exit_reason,
            "bars": close_bar - ent,
        })
        # بعد از خروج: اسکن از کندل خروج ادامه می‌یابد؛ اگر شرط ورود در کندل بعد برقرار بود،
        # سبد تازه از لات اول شروع می‌شود.
        i = max(close_bar, i + 1)
    return {"baskets": baskets, "run": run, "blocked_by_cross": blocked_by_cross}


def basket_summary(res: dict[str, Any]) -> dict[str, Any]:
    """خلاصهٔ سبد — **فقط سبدهای بسته‌شده** در آمار می‌آیند.

    R59: سبدی که تا آخر دادهٔ انتخابی باز مانده (`open_end`) سود/زیانش «شناور» است، نه محقق.
    قبلاً همان عدد داخل خالص/برد/باخت/PF و در جدول ماهانه حساب می‌شد ⇒ آمار یک ماه با زیان
    شناور سبدی که در آن ماه تمام نشده باد می‌کرد. الان جدا می‌شود: `net_usd` = محقق،
    `open_usd` = شناور، `net_incl_open` = جمع هر دو (فقط برای اطلاع).
    """
    bs = res["baskets"]
    # Same closed-row rule as the single engine: open flags, open_end, and an
    # explicitly missing/invalid exit timestamp never enter realized statistics.
    closed = [x for x in bs if sm.is_closed_trade(x)]
    opened = [x for x in bs if not sm.is_closed_trade(x)]
    usd = [x["usd"] for x in closed]
    wins = [v for v in usd if v > 0]
    loss = [-v for v in usd if v < 0]
    breakeven = sum(1 for v in usd if v == 0)
    legs = sum(x["n_legs"] for x in closed)
    open_usd = round(sum(x["usd"] for x in opened), 2)
    from collections import Counter
    return {
        "baskets": len(closed),                  # فقط بسته‌شده‌ها
        "baskets_all": len(bs),
        "open_baskets": len(opened),
        "open_usd": open_usd,                    # شناور سبدهای باز (در هیچ جمعی نمی‌آید)
        "legs": legs,
        "legs_all": sum(x["n_legs"] for x in bs),
        "legs_open": sum(x["n_legs"] for x in opened),
        "avg_legs": round(legs / len(closed), 2) if closed else 0.0,
        "max_legs": max((x["n_legs"] for x in closed), default=0),
        "net_usd": round(sum(usd), 2),
        "net_incl_open": round(sum(usd) + open_usd, 2),
        "wins": len(wins),
        "losses": len(loss),
        "breakeven": breakeven,
        "win_rate": round(100 * len(wins) / len(closed), 1) if closed else 0.0,
        "gross_win": round(sum(wins), 2),
        "gross_loss": round(sum(loss), 2),
        "pf": round(sum(wins) / sum(loss), 3) if loss else None,
        "avg_usd": round(sum(usd) / len(closed), 2) if closed else 0.0,
        "by_reason": dict(Counter(x["reason"] for x in closed).most_common()),
        "avg_bars": round(sum(x["bars"] for x in closed) / len(closed), 1) if closed else 0.0,
        "spread_usd": round(sum(x.get("spread_usd", 0.0) for x in closed), 2),
        "gross_usd": round(sum(x.get("gross_usd", 0.0) for x in closed), 2),
        "lots_total_avg": round(sum(x["lots_total"] for x in closed) / len(closed), 3) if closed else 0.0,
        "blocked_by_cross": int(res.get("blocked_by_cross", 0)),
    }


def _f(payload: dict[str, Any], key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(payload.get(key, default))
    except (TypeError, ValueError):
        v = default
    if v < lo or v > hi:
        raise ValueError(f"{key} out of range [{lo}, {hi}]")
    return v


def _flag(payload: dict, name: str, default: bool) -> bool:
    """فلگ بولی از JSON: رشتهٔ "false"/"0"/"no"/"off" نباید True شود."""
    if name not in payload:
        return default
    v = payload[name]
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        t = v.strip().lower()
        if t in ("false", "0", "no", "off", ""):
            return False
        if t in ("true", "1", "yes", "on"):
            return True
        raise ValueError(f"{name} must be a boolean")
    return bool(v)


def parse_basket(payload: dict[str, Any]) -> BasketOpts:
    """تنظیمات سبد از بدنهٔ درخواست اپ (با اعتبارسنجی، مثل parse_opts موتور)."""
    lots_raw = payload.get("lots", ",".join(f"{x:g}" for x in LADDER))
    if isinstance(lots_raw, (list, tuple)):
        lots = [float(x) for x in lots_raw]
    else:
        lots = [float(x) for x in str(lots_raw).replace("،", ",").split(",") if str(x).strip()]
    if not lots:
        raise ValueError("lots is empty")
    if len(lots) > 60:
        raise ValueError("lots: at most 60 steps")
    for v in lots:
        if not (0.001 <= v <= 100):
            raise ValueError(f"lot out of range [0.001, 100]: {v}")
    src = str(payload.get("slope_src", "ema10"))
    if src not in ("ema10", "ema20"):
        raise ValueError("slope_src must be ema10 or ema20")
    mode = str(payload.get("exit_mode", "colour"))
    if mode not in EXIT_KINDS:
        raise ValueError(f"exit_mode must be one of {', '.join(EXIT_KINDS)}")
    return BasketOpts(
        lots=tuple(lots),
        add_every=int(_f(payload, "add_every", 2, 1, 100)),
        max_legs=int(_f(payload, "max_legs", 0, 0, 500)),
        contract_size=_f(payload, "contract_size", 100.0, 1.0, 10000.0),
        exit_mode=mode,
        close_on_colour=_flag(payload, "close_on_colour", True),
        slope_guard=_f(payload, "slope_guard", 0.0, 0.0, 100.0),
        slope_src=src,
        slope_bars=int(_f(payload, "slope_bars", 1, 1, 100)),
        close_on_avg_drop=_flag(payload, "close_on_avg_drop", False),
        avg_window=int(_f(payload, "avg_window", 1, 1, 100)),
        close_on_last_negative=_flag(payload, "close_on_last_negative", False),
        last_neg_bars=int(_f(payload, "last_neg_bars", 2, 1, 100)),
        sl_atr=_f(payload, "sl_atr", 6.0, 0.0, 50.0),
        use_stop=_flag(payload, "use_stop", False),
        use_tick=_flag(payload, "use_tick", False),
        one_per_leg=_flag(payload, "one_per_leg", False),
        legs_until_cross=_flag(payload, "legs_until_cross", True),
    )


def basket_block(res: dict[str, Any], b: BasketOpts, limit: int | None = None) -> dict[str, Any]:
    """خلاصهٔ سبد + ردیف‌های سبد (برای جدول اپ). هر لایه با ورود/خروج/لات/دلار.

    limit=None یعنی همهٔ سبدها برگردند؛ جدول اپ هیچ سبدی را پنهان نمی‌کند.
    """
    bs = res["baskets"]
    rows = []
    for x in bs[:limit]:
        rows.append({
            "entry_ts": x["entry_ts"], "exit_ts": x["exit_ts"], "side": x["side"],
            "n_legs": x["n_legs"], "lots_total": x["lots_total"], "usd": x["usd"],
            "spread_usd": x.get("spread_usd"), "gross_usd": x.get("gross_usd"),
            "reason": x["reason"], "bars": x["bars"], "crossed": bool(x.get("crossed")),
            "open": not sm.is_closed_trade(x),
            "legs": [{"ts": lg.get("ts"), "lot": lg["lot"], "entry": round(lg["entry"], 3),
                      "exit": round(lg.get("exit", 0.0), 3), "pts": round(lg["pts"], 3),
                      "usd": round(lg["usd"], 2)} for lg in x["legs"]],
        })
    opt_d = asdict(b)
    opt_d["lots"] = list(b.lots)
    return {"opts": opt_d, "summary": basket_summary(res), "baskets": rows,
            "shown": len(rows), "total": len(bs)}
