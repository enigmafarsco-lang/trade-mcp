"""سبد مقیاس‌پذیر اسکالپ — همان ورودهای موتور EMA10/EMA20، ولی چند لایه با حجم پله‌ای
و بستنِ **همهٔ لایه‌ها با هم** (یک سبد) بر اساس یکی از این دو قاعده:

  ۱) «افت شیب میانگین سود» (راه‌کار ۱ کاربر): هر `add_every` کندل یک لایهٔ تازه با حجم بعدی
     نردبان باز می‌شود؛ وقتی میانگین سود هر معاملهٔ سبد پایین آمد (شیبش منفی شد) یا آخرین
     معامله بعد از دو کندل منفی ماند، همهٔ لایه‌ها با هم بسته می‌شوند.
  ۲) «تغییر جهت شیب EMA10/EMA20» (راه‌کار ۲): با یک **گارد** — شیب باید به اندازهٔ `slope_guard`
     خلاف سبد برود، نه همین که صفر شد. (رفع ایراد قبلی: شیب در اپ بود ولی فرمول و گارد نداشت.)

همهٔ اعداد دلاری با `usd_per_price_unit = lot × contract_size` حساب می‌شوند
(`lot` هر لایه از نردبان می‌آید)، و اسپرد مثل موتور اصلی در قیمت ورود/خروج لحاظ می‌شود.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Sequence

from trade_mcp import scalp_motor as sm


@dataclass(frozen=True)
class BasketOpts:
    lots: tuple[float, ...] = (0.07, 0.6, 0.05)   # نردبان حجم هر لایه (لات)
    add_every: int = 2            # هر چند کندل یک لایهٔ تازه
    max_legs: int = 6             # سقف تعداد لایه‌ها
    contract_size: float = 100.0  # اونس در هر لات (XAU)
    close_on_colour: bool = True  # خروج پایه: برگشت رنگ
    close_on_avg_drop: bool = True     # راه‌کار ۱: افت میانگین سود
    avg_window: int = 1                # شیب میانگین روی این تعداد کندل سنجیده شود
    close_on_last_negative: bool = True  # راه‌کار ۱: آخرین لایه بعد از این تعداد کندل منفی بماند
    last_neg_bars: int = 2
    slope_guard: float = 0.0      # راه‌کار ۲: گارد شیب (دلار حرکت در هر کندل)؛ ۰ = خاموش
    slope_src: str = "ema10"      # ema10 | ema20
    slope_bars: int = 1           # شیب = تغییر EMA در این تعداد کندل
    sl_atr: float = 6.0           # حد ضرر سبد بر حسب ATR (از قیمت اولین لایه)
    use_stop: bool = True
    use_tick: bool = False        # محاسبهٔ سود هر کندل روی تیک (دقیق‌تر، کندتر)
    one_per_leg: bool = True      # در هر پای رنگی فقط یک سبد (همان قفل ورود مجدد R28)

    def key(self) -> str:
        return str(asdict(self))


def _usd(pts: float, lot: float, contract: float) -> float:
    """سود/زیان دلاری یک لایه: حرکت قیمت × لات × اندازهٔ قرارداد."""
    return pts * lot * contract


def run_basket(bars: Sequence[sm.Bar], o: sm.ScalpOpts, b: BasketOpts,
               run: dict[str, Any] | None = None,
               ticks: Sequence[Any] | None = None) -> dict[str, Any]:
    """یک ماه را با سبد پله‌ای اجرا می‌کند. `run` = خروجی run_scalp برای همان bars (سیگنال‌ها)."""
    if run is None:
        run = sm.run_scalp(bars, o, None, None, None, ticks if b.use_tick else None)
    sig = run["signals"]
    colour = run["colour"]
    ef, es = run["ema_fast"], run["ema_slow"]
    atr = run["atr"]
    n = len(bars)
    eb = o.flat_spread if o.spread_mode != "measured" else None
    tx = None
    if b.use_tick and ticks:
        tx = sm._tick_arrays(ticks)

    slope_src = ef if b.slope_src == "ema10" else es
    k = max(1, b.slope_bars)
    # شمارهٔ پای رنگی هر کندل (تقاطع = پای تازه) — برای قفل «یک سبد در هر پای»
    leg_of = [0] * n
    _leg = 0
    for _i in range(1, n):
        if colour[_i] != colour[_i - 1] and colour[_i] != 0:
            _leg += 1
        leg_of[_i] = _leg

    baskets: list[dict[str, Any]] = []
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
        _sp0 = eb if eb is not None else bars[ent].spread
        _px0 = (bars[ent].open + _sp0) if side > 0 else bars[ent].open
        # لایهٔ اول همان کندلِ ورود باز می‌شود؛ لایه‌های بعدی هر `add_every` کندل
        legs: list[dict[str, Any]] = [{"bar": ent, "ts": bars[ent].ts, "lot": b.lots[0],
                                       "entry": _px0, "pts": 0.0, "usd": 0.0, "spread": _sp0}]
        lot_idx = 1
        exit_reason = ""
        close_bar = ent
        prev_avg: float | None = None
        avg_hist: list[float] = []
        risk = b.sl_atr * atr[i]
        anchor = None
        j = ent
        while j < n:
            bar = bars[j]
            sp = eb if eb is not None else bar.spread
            if anchor is None:
                anchor = (bar.open + sp) if side > 0 else bar.open
            # قیمت مرجع برای سنجش سود: بستهٔ کندل (یا تیک آخر همان کندل)
            ref = bar.close
            if tx is not None:
                tts, tb, ta = tx
                from bisect import bisect_left
                k0 = bisect_left(tts, bar.ts)
                k1 = bisect_left(tts, bar.ts + o.seconds)
                if k1 > k0:
                    ref = tb[k1 - 1]
            # سود دلاری هر لایه در همین کندل
            total = 0.0
            for lg in legs:
                pts = (ref - lg["entry"]) if side > 0 else (lg["entry"] - ref)
                lg["pts"] = pts
                lg["usd"] = _usd(pts, lg["lot"], b.contract_size)
                total += lg["usd"]
            n_legs = max(1, len(legs))
            avg = total / n_legs
            # ---- ۱) حد ضرر سبد
            if b.use_stop and risk > 0:
                if (side > 0 and ref <= anchor - risk) or (side < 0 and ref >= anchor + risk):
                    exit_reason = "stop"
                    close_bar = j
                    break
            # ---- ۲) برگشت رنگ (قاعدهٔ پایه)
            if b.close_on_colour and colour[j] == -side:
                exit_reason = "colour"
                close_bar = j
                break
            # ---- ۳) گارد شیب EMA (راه‌کار ۲)
            if b.slope_guard > 0 and j >= k and slope_src[j] is not None and slope_src[j - k] is not None:
                slope = slope_src[j] - slope_src[j - k]
                if slope * side <= -abs(b.slope_guard):
                    exit_reason = "slope_guard"
                    close_bar = j
                    break
            # ---- ۴) افت شیب میانگین سود (راه‌کار ۱)
            if b.close_on_avg_drop and len(legs) >= 2 and j > ent + max(1, b.avg_window):
                if prev_avg is not None and avg < prev_avg - 1e-9:
                    exit_reason = "avg_drop"
                    close_bar = j
                    break
            # ---- ۵) آخرین لایه منفی ماند (راه‌کار ۱)
            if b.close_on_last_negative and legs:
                last = legs[-1]
                if (j - last["bar"]) >= max(1, b.last_neg_bars) and last["pts"] < 0:
                    exit_reason = "last_negative"
                    close_bar = j
                    break
            prev_avg = avg
            avg_hist.append(avg)
            # ---- لایهٔ تازه هر `add_every` کندل، تا وقتی رنگ هم‌جهت است
            if (len(legs) < b.max_legs and b.lots and (j - ent) >= max(1, b.add_every)
                    and (j - ent) % max(1, b.add_every) == 0 and colour[j] == side):
                lot = b.lots[min(lot_idx, len(b.lots) - 1)]
                lot_idx += 1
                entry = (bar.close + sp) if side > 0 else bar.close
                legs.append({"bar": j, "ts": bar.ts, "lot": lot, "entry": entry, "pts": 0.0,
                             "usd": 0.0, "spread": sp})
                prev_avg = None          # میانگین با لایهٔ تازه از نو حساب می‌شود
            j += 1
        if not legs:
            i = ent
            continue
        if not exit_reason:          # داده تمام شد و سبد باز ماند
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
            "legs": legs, "n_legs": len(legs),
            "lots_total": round(sum(lg["lot"] for lg in legs), 4),
            "usd": round(gross, 2), "reason": exit_reason,
            "bars": close_bar - ent,
        })
        i = close_bar
    return {"baskets": baskets, "run": run}


def basket_summary(res: dict[str, Any]) -> dict[str, Any]:
    bs = res["baskets"]
    usd = [x["usd"] for x in bs]
    wins = [v for v in usd if v > 0]
    loss = [-v for v in usd if v <= 0]
    legs = sum(x["n_legs"] for x in bs)
    from collections import Counter
    return {
        "baskets": len(bs),
        "legs": legs,
        "avg_legs": round(legs / len(bs), 2) if bs else 0.0,
        "net_usd": round(sum(usd), 2),
        "wins": len(wins),
        "losses": len(loss),
        "win_rate": round(100 * len(wins) / len(bs), 1) if bs else 0.0,
        "gross_win": round(sum(wins), 2),
        "gross_loss": round(sum(loss), 2),
        "pf": round(sum(wins) / sum(loss), 3) if loss else None,
        "avg_usd": round(sum(usd) / len(bs), 2) if bs else 0.0,
        "by_reason": dict(Counter(x["reason"] for x in bs).most_common()),
        "avg_bars": round(sum(x["bars"] for x in bs) / len(bs), 1) if bs else 0.0,
        "spread_usd": round(sum(x.get("spread_usd", 0.0) for x in bs), 2),
        "gross_usd": round(sum(x.get("gross_usd", 0.0) for x in bs), 2),
        "lots_total_avg": round(sum(x["lots_total"] for x in bs) / len(bs), 3) if bs else 0.0,
    }


def _f(payload: dict[str, Any], key: str, default: float, lo: float, hi: float) -> float:
    try:
        v = float(payload.get(key, default))
    except (TypeError, ValueError):
        v = default
    if v < lo or v > hi:
        raise ValueError(f"{key} out of range [{lo}, {hi}]")
    return v


def parse_basket(payload: dict[str, Any]) -> BasketOpts:
    """تنظیمات سبد از بدنهٔ درخواست اپ (همه با اعتبارسنجی، مثل parse_opts موتور)."""
    lots_raw = payload.get("lots", "0.07,0.6,0.05")
    if isinstance(lots_raw, (list, tuple)):
        lots = [float(x) for x in lots_raw]
    else:
        lots = [float(x) for x in str(lots_raw).replace("،", ",").split(",") if str(x).strip()]
    if not lots:
        raise ValueError("lots is empty")
    if len(lots) > 12:
        raise ValueError("lots: at most 12 legs")
    for v in lots:
        if not (0.001 <= v <= 100):
            raise ValueError(f"lot out of range [0.001, 100]: {v}")
    src = str(payload.get("slope_src", "ema10"))
    if src not in ("ema10", "ema20"):
        raise ValueError("slope_src must be ema10 or ema20")
    return BasketOpts(
        lots=tuple(lots),
        add_every=int(_f(payload, "add_every", 2, 1, 50)),
        max_legs=int(_f(payload, "max_legs", 6, 1, 12)),
        contract_size=_f(payload, "contract_size", 100.0, 1.0, 10000.0),
        close_on_colour=bool(payload.get("close_on_colour", True)),
        close_on_avg_drop=bool(payload.get("close_on_avg_drop", True)),
        avg_window=int(_f(payload, "avg_window", 1, 1, 50)),
        close_on_last_negative=bool(payload.get("close_on_last_negative", True)),
        last_neg_bars=int(_f(payload, "last_neg_bars", 2, 1, 50)),
        slope_guard=_f(payload, "slope_guard", 0.0, 0.0, 100.0),
        slope_src=src,
        slope_bars=int(_f(payload, "slope_bars", 1, 1, 50)),
        sl_atr=_f(payload, "sl_atr", 6.0, 0.0, 50.0),
        use_stop=bool(payload.get("use_stop", True)),
        use_tick=bool(payload.get("use_tick", False)),
        one_per_leg=bool(payload.get("one_per_leg", True)),
    )


def basket_block(res: dict[str, Any], b: BasketOpts, limit: int = 600) -> dict[str, Any]:
    """خلاصهٔ سبد + ردیف‌های سبد (برای جدول اپ). هر لایه با ورود/خروج/لات/دلار."""
    bs = res["baskets"]
    rows = []
    for x in bs[:limit]:
        rows.append({
            "entry_ts": x["entry_ts"], "exit_ts": x["exit_ts"], "side": x["side"],
            "n_legs": x["n_legs"], "lots_total": x["lots_total"], "usd": x["usd"],
            "spread_usd": x.get("spread_usd"), "gross_usd": x.get("gross_usd"),
            "reason": x["reason"], "bars": x["bars"],
            "legs": [{"ts": lg.get("ts"), "lot": lg["lot"], "entry": round(lg["entry"], 3),
                      "exit": round(lg.get("exit", 0.0), 3), "pts": round(lg["pts"], 3),
                      "usd": round(lg["usd"], 2)} for lg in x["legs"]],
        })
    opt_d = asdict(b)
    opt_d["lots"] = list(b.lots)          # برای JSON اپ: لیست، نه تاپل
    return {"opts": opt_d, "summary": basket_summary(res), "baskets": rows,
            "shown": len(rows), "total": len(bs)}
