"""موتور اسکالپ EMA10 / EMA20 (قانون رنگ‌بندی) — pure Python، بدون numpy.

فلسفه (از سه تصویر afraz.trader):
  1. جهت اول را پیدا کن: EMA10 (قرمز) بالای EMA20 (آبی) → فقط خرید؛ زیر آن → فقط فروش.
  2. اگر خطوط در هم پیچیده‌اند (فاصلهٔ کم بر حسب ATR یا دو تقاطع در چند کندل اخیر) → معامله نکن.
  3. ورود: کندل در جهت رنگ به EMA20 (یا EMA10) برمی‌گردد و بسته‌شدنش بالای هر دو خط است
     (برای فروش برعکس). ورود در باز کندل بعد، همان قاعدهٔ پروژه.
  4. خروج: وقتی رنگ برمی‌گردد (EMA10 از طرف معامله رد می‌شود)، در باز کندل بعد بسته می‌شود.
     حد ضرر = ATR × sl_atr، هدف = حد ضرر × rr. اگر در یک کندل هر دو لمس شوند، حد ضرر اول.

داده: کندل‌های bid از تیک‌های واقعی ساخته می‌شوند. اسپرد واقعی هر کندل (میانگین ask-bid) یا
اسپرد ثابت استفاده می‌شود. خرید با ask (bid+spread) و فروش با bid باز می‌شود.
سیگنال فقط با کندل بسته محاسبه می‌شود (بدون نگاه به آینده).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

from trade_mcp.candle_replay import Tick

ROLLOVER_START_S = 21 * 3600  # 21:00 UTC
ROLLOVER_END_S = 22 * 3600 + 1800  # 22:30 UTC
CACHE_LIMIT = 8


@dataclass(frozen=True, slots=True)
class Bar:
    ts: int
    open: float
    high: float
    low: float
    close: float
    spread: float


@dataclass(frozen=True)
class ScalpOpts:
    seconds: int = 120  # M2
    ema_fast: int = 10  # خط قرمز
    ema_slow: int = 20  # خط آبی
    touch_mode: str = "slow"  # "slow": پولبک به EMA20 | "fast": پولبک به EMA10
    pullbacks_needed: int = 1  # 2 = «High 2» (دومین پولبک در یک پای رنگی)
    tangle_atr: float = 0.10  # |EMA10-EMA20| کمتر از این × ATR = درهم‌تنیده
    tangle_lookback: int = 10  # دو تقاطع در این تعداد کندل = درهم‌تنیده
    sl_atr: float = 1.0
    rr: float = 2.0
    exit_mode: str = "colour"  # "colour" | "ema20" | "none"
    spread_mode: str = "measured"  # "measured" (اسپرد واقعی تیک) | "flat"
    flat_spread: float = 0.25
    block_rollover: bool = True
    atr_period: int = 14
    grad_n: int = 3  # گرادیان = تغییر EMA در این تعداد کندل
    grad_avg_n: int = 50  # متوسط گرادیان روی این تعداد کندل
    grad_sum_n: int = 20  # جمع گرادیان روی این تعداد کندل
    min_gap_atr: float = 0.0  # قاعدهٔ فاصله: معامله فقط وقتی |EMA10-EMA20| >= این × ATR (0 = خاموش)
    cross_lookback: int = 0  # قاعدهٔ تقاطع: اگر در این تعداد کندل حتی یک تقاطع بود، معامله نکن (0 = خاموش)
    widen_bars: int = 0  # قاعدهٔ باز شدن: فاصله باید نسبت به k کندل قبل زیاد شده باشد (0 = خاموش)
    widen_atr: float = 0.0  # حداقل افزایش فاصله در k کندل (× ATR)
    widen_abs: float = 0.0  # آستانهٔ باز شدن به واحد قیمت (دلار)؛ اگر >0 به‌جای widen_atr استفاده می‌شود
    entry_mode: str = "pullback"  # "pullback": پولبک به EMA20 | "widen": ورود در اولین کندل باز شدن فاصله در جهت رنگ
    retreat_frac: float = 0.0  # قفل پولبک: اگر فاصله به این کسری از اوج همان پای برگشت، صبر کن تا دوباره باز شود (0 = خاموش)

    def key(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


# ---------------------------------------------------------------- bars

def build_bars(ticks: Sequence[Tick], seconds: int) -> list[Bar]:
    """کندل bid از تیک‌ها. کندل آخر (ناقص) حذف می‌شود."""
    if seconds <= 0:
        raise ValueError("seconds must be positive")
    bars: list[Bar] = []
    cur: list[float] | None = None  # [key, o, h, l, c, spread_sum, n]
    for t in ticks:
        key = int(t.ts // seconds * seconds)
        sp = t.ask - t.bid
        if cur is None or cur[0] != key:
            if cur is not None:
                bars.append(_finish(cur))
            cur = [key, t.bid, t.bid, t.bid, t.bid, sp, 1.0]
        else:
            cur[2] = max(cur[2], t.bid)
            cur[3] = min(cur[3], t.bid)
            cur[4] = t.bid
            cur[5] += sp
            cur[6] += 1
    # آخرین کندل همیشه ناقص است (داده هنوز ادامه دارد) و کنار گذاشته می‌شود
    return bars


def _finish(c: list[float]) -> Bar:
    return Bar(int(c[0]), c[1], c[2], c[3], c[4], c[5] / c[6])


# ---------------------------------------------------------------- indicators

def ema(values: Sequence[float], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out[n - 1] = e
    for i in range(n, len(values)):
        e += k * (values[i] - e)
        out[i] = e
    return out


def atr(bars: Sequence[Bar], n: int) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    prev_close: float | None = None
    trs: list[float] = []
    a: float | None = None
    for i, b in enumerate(bars):
        if prev_close is None:
            tr = b.high - b.low
        else:
            tr = max(b.high - b.low, abs(b.high - prev_close), abs(b.low - prev_close))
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


def gradient(series: Sequence[float | None], n: int) -> list[float | None]:
    """series[i] - series[i-n]."""
    out: list[float | None] = [None] * len(series)
    for i in range(n, len(series)):
        a, b = series[i], series[i - n]
        if a is not None and b is not None:
            out[i] = a - b
    return out


def rolling(series: Sequence[float | None], n: int, how: str) -> list[float | None]:
    """میانگین (how='avg') یا جمع (how='sum') n مقدار آخر؛ فقط وقتی n مقدار معتبر وجود دارد."""
    out: list[float | None] = [None] * len(series)
    window: list[float] = []
    for i, v in enumerate(series):
        if v is None:
            window = []
            continue
        window.append(v)
        if len(window) > n:
            window.pop(0)
        if len(window) == n:
            s = sum(window)
            out[i] = s / n if how == "avg" else s
    return out


def _in_rollover(ts: int) -> bool:
    sod = ts % 86400
    return ROLLOVER_START_S <= sod < ROLLOVER_END_S


# ---------------------------------------------------------------- engine

def run_scalp(bars: Sequence[Bar], o: ScalpOpts) -> dict[str, Any]:
    if o.touch_mode not in ("slow", "fast"):
        raise ValueError("touch_mode must be slow or fast")
    if o.exit_mode not in ("colour", "ema20", "none"):
        raise ValueError("exit_mode must be colour, ema20 or none")
    n = len(bars)
    closes = [b.close for b in bars]
    ef = ema(closes, o.ema_fast)
    es = ema(closes, o.ema_slow)
    a = atr(bars, o.atr_period)
    colour = [0] * n
    sig = [0] * n
    ex_long = [False] * n
    ex_short = [False] * n

    leg, touches = 0, 0
    need = max(1, o.pullbacks_needed)
    locked, peak = False, 0.0
    fired = False
    for i in range(n):
        if ef[i] is None or es[i] is None or a[i] is None:
            continue
        b = bars[i]
        col = 1 if ef[i] > es[i] else -1
        colour[i] = col
        if col != leg:  # پای رنگی جدید: شمارش پولبک‌ها از صفر
            leg, touches = col, 0
            locked, peak = False, 0.0
        gap_now = abs(ef[i] - es[i])
        peak = max(peak, gap_now)
        widening = True
        if o.widen_bars > 0 and i - o.widen_bars >= 0 and ef[i - o.widen_bars] is not None and es[i - o.widen_bars] is not None:
            widening = gap_now - abs(ef[i - o.widen_bars] - es[i - o.widen_bars]) >= o.widen_atr * a[i]
        if o.retreat_frac > 0:
            if locked and widening:
                locked, peak = False, gap_now  # دوباره باز شد: قفل باز می‌شود
            elif not locked and gap_now < o.retreat_frac * peak:
                locked = True  # خطوط جمع شدند (پولبک/مرگ روند): صبر کن
        crosses = 0
        for j in range(max(1, i - o.tangle_lookback + 1), i + 1):
            pf, ps = ef[j - 1], es[j - 1]
            cf, cs = ef[j], es[j]
            if None not in (pf, ps, cf, cs) and (cf - cs) * (pf - ps) < 0:
                crosses += 1
        tangled = abs(ef[i] - es[i]) < o.tangle_atr * a[i] or crosses >= 2
        if o.min_gap_atr > 0 and abs(ef[i] - es[i]) < o.min_gap_atr * a[i]:
            tangled = True  # خطوط نزدیک‌اند: معامله نکن
        if o.widen_bars > 0 and i - o.widen_bars >= 0 and ef[i - o.widen_bars] is not None and es[i - o.widen_bars] is not None:
            gap_then = abs(ef[i - o.widen_bars] - es[i - o.widen_bars])
            if abs(ef[i] - es[i]) - gap_then < o.widen_atr * a[i]:
                tangled = True  # فاصله در حال باز شدن نیست: معامله نکن
        if o.cross_lookback > 0:
            for j in range(max(1, i - o.cross_lookback + 1), i + 1):
                pf, ps = ef[j - 1], es[j - 1]
                cf, cs = ef[j], es[j]
                if None not in (pf, ps, cf, cs) and (cf - cs) * (pf - ps) < 0:
                    tangled = True  # تقاطع در بازهٔ اخیر: معامله نکن
                    break
        if locked:
            tangled = True
        if o.entry_mode == "widen":
            thr = o.widen_abs if o.widen_abs > 0 else o.widen_atr * a[i]
            wide = ((o.widen_atr > 0 or o.widen_abs > 0) and o.widen_bars > 0 and i - o.widen_bars >= 0
                    and ef[i - o.widen_bars] is not None and es[i - o.widen_bars] is not None
                    and gap_now - abs(ef[i - o.widen_bars] - es[i - o.widen_bars]) >= thr)
            if not wide:
                fired = False
            elif not fired and not tangled:
                if col > 0 and b.close > ef[i] and b.close > es[i] and b.close > b.open:
                    sig[i] = 1
                    fired = True
                elif col < 0 and b.close < ef[i] and b.close < es[i] and b.close < b.open:
                    sig[i] = -1
                    fired = True
        else:
            touch = es[i] if o.touch_mode == "slow" else ef[i]
            long_pb = (col > 0 and not tangled and b.low <= touch
                       and b.close > ef[i] and b.close > es[i] and b.close > b.open)
            short_pb = (col < 0 and not tangled and b.high >= touch
                        and b.close < ef[i] and b.close < es[i] and b.close < b.open)
            if long_pb or short_pb:
                touches += 1
            if long_pb and touches >= need:
                sig[i] = 1
            elif short_pb and touches >= need:
                sig[i] = -1
        if o.exit_mode == "colour":
            ex_long[i] = col < 0
            ex_short[i] = col > 0
        elif o.exit_mode == "ema20":
            ex_long[i] = b.close < es[i]
            ex_short[i] = b.close > es[i]

    trades: list[dict[str, Any]] = []
    i = 0
    while i < n - 1:
        side = sig[i]
        if side == 0 or a[i] is None:
            i += 1
            continue
        ent = i + 1
        if o.block_rollover and _in_rollover(bars[ent].ts):
            i += 1
            continue
        t = _simulate(bars, a[i], side, ent, o, ex_long, ex_short)
        if t is None:
            break  # معامله تا آخر داده باز مانده
        t["signal_index"] = i
        t["signal_ts"] = bars[i].ts
        t["colour_at_signal"] = colour[i]
        trades.append(t)
        i = t["exit_index"]

    return {
        "trades": trades,
        "ema_fast": ef,
        "ema_slow": es,
        "atr": a,
        "colour": colour,
        "signals": sig,
    }


def _simulate(bars: Sequence[Bar], risk_atr: float, side: int, ent: int, o: ScalpOpts,
              ex_long: list[bool], ex_short: list[bool]) -> dict[str, Any] | None:
    n = len(bars)
    eb = bars[ent]
    sp_e = eb.spread if o.spread_mode == "measured" else o.flat_spread
    raw = eb.open
    # خرید با ask، فروش با bid
    entry = raw + sp_e if side > 0 else raw
    risk = o.sl_atr * risk_atr
    sl = entry - risk if side > 0 else entry + risk
    tp = entry + o.rr * risk if side > 0 else entry - o.rr * risk
    mfe = mae = 0.0
    pending = False
    exit_bid: float | None = None
    exit_idx = ent
    reason = ""
    j = ent
    while j < n:
        b = bars[j]
        if pending:
            exit_bid = b.open
            reason = "colour_exit" if o.exit_mode == "colour" else "ema20_exit"
            exit_idx = j
            break
        # سطوح را در فضای bid می‌سنجیم
        sl_b = sl if side > 0 else sl - b.spread
        tp_b = tp if side > 0 else tp - b.spread
        if side > 0:
            fav, adv = b.high - entry, entry - b.low
            hit_sl = b.low <= sl_b
            hit_tp = b.high >= tp_b
        else:
            fav, adv = entry - b.low, b.high - entry
            hit_sl = b.high >= sl_b
            hit_tp = b.low <= tp_b
        mfe, mae = max(mfe, fav), max(mae, adv)
        if hit_sl:  # حد ضرر اول وقتی هر دو در یک کندل
            exit_bid, reason, exit_idx = sl_b, "stop", j
            break
        if hit_tp:
            exit_bid, reason, exit_idx = tp_b, "target", j
            break
        if (side > 0 and ex_long[j]) or (side < 0 and ex_short[j]):
            pending = True
        j += 1
    if exit_bid is None:
        return None
    x_sp = bars[exit_idx].spread if o.spread_mode == "measured" else o.flat_spread
    exit_px = exit_bid if side > 0 else exit_bid + x_sp  # بستن خرید با bid، بستن فروش با ask
    pts = (exit_px - entry) if side > 0 else (entry - exit_px)
    r = pts / risk if risk > 0 else 0.0
    return {
        "side": "long" if side > 0 else "short",
        "entry_index": ent,
        "entry_ts": eb.ts,
        "entry": round(entry, 5),
        "exit_index": exit_idx,
        "exit_ts": bars[exit_idx].ts,
        "exit": round(exit_px, 5),
        "sl": round(sl, 5),
        "tp": round(tp, 5),
        "reason": reason,
        "points": round(pts, 5),
        "r": round(r, 4),
        "bars": exit_idx - ent,
        "mfe": round(mfe, 5),
        "mae": round(mae, 5),
        "spread": round(sp_e, 5),
        "hour_utc": datetime.fromtimestamp(eb.ts, tz=timezone.utc).hour,
    }


# ---------------------------------------------------------------- reports

def summarize(trades: Sequence[dict[str, Any]]) -> dict[str, Any]:
    pts = [t["points"] for t in trades]
    wins = [p for p in pts if p > 0]
    losses = [p for p in pts if p <= 0]
    gp, gl = sum(wins), -sum(losses)
    peak = cum = dd = 0.0
    for p in pts:
        cum += p
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    rs = [t["r"] for t in trades]
    return {
        "trades": len(trades),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
        "net_points": round(sum(pts), 4),
        "gross_profit": round(gp, 4),
        "gross_loss": round(gl, 4),
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,  # None = بدون باخت
        "avg_points": round(sum(pts) / len(pts), 4) if pts else 0.0,
        "avg_r": round(sum(rs) / len(rs), 4) if rs else 0.0,
        "max_drawdown_points": round(dd, 4),
        "avg_bars": round(sum(t["bars"] for t in trades) / len(trades), 2) if trades else 0.0,
        "longs": sum(1 for t in trades if t["side"] == "long"),
        "shorts": sum(1 for t in trades if t["side"] == "short"),
    }


def _group(trades: Sequence[dict[str, Any]], key) -> list[dict[str, Any]]:
    groups: dict[Any, list[dict[str, Any]]] = {}
    for t in trades:
        groups.setdefault(key(t), []).append(t)
    rows = []
    for k in sorted(groups):
        s = summarize(groups[k])
        rows.append({"key": k, **{f: s[f] for f in ("trades", "wins", "losses", "win_rate", "net_points", "avg_r")}})
    return rows


def by_hour(trades: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = _group(trades, lambda t: t["hour_utc"])
    have = {r["key"] for r in rows}
    for h in range(24):
        if h not in have:
            rows.append({"key": h, "trades": 0, "wins": 0, "losses": 0, "win_rate": 0.0, "net_points": 0.0, "avg_r": 0.0})
    return sorted(rows, key=lambda r: r["key"])


def by_reason(trades: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return _group(trades, lambda t: t["reason"])


def by_side(trades: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return _group(trades, lambda t: t["side"])


def build_report(trades: Sequence[dict[str, Any]], summary: dict[str, Any]) -> list[str]:
    lines = [f"تعداد معامله: {summary['trades']} (خرید {summary['longs']} · فروش {summary['shorts']})",
             f"برد: {summary['wins']} · باخت: {summary['losses']} · نرخ برد: {summary['win_rate']}٪",
             f"خالص: {summary['net_points']} امتیاز · میانگین R: {summary['avg_r']}",
             f"ضریب سود (PF): {summary['profit_factor']} · بیشترین افت: {summary['max_drawdown_points']} امتیاز"]
    if not trades:
        lines.append("هیچ معامله‌ای با این تنظیمات پیدا نشد.")
    return lines


# ---------------------------------------------------------------- payload

def parse_opts(payload: dict[str, Any]) -> ScalpOpts:
    # SCALP_FORCE_JSON: تنظیم‌های اجباری برای یک اجرای جداگانه (مثلاً نسخهٔ تست روی پورت دیگر)؛ پنل را تغییر نمی‌دهد
    force = os.environ.get("SCALP_FORCE_JSON", "")
    if force:
        payload = {**payload, **json.loads(force)}
    def num(name: str, default: float, lo: float, hi: float) -> float:
        v = payload.get(name, default)
        try:
            f = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{name} must be a number") from exc
        if not (lo <= f <= hi):
            raise ValueError(f"{name} out of range [{lo}, {hi}]")
        return f

    d = ScalpOpts()
    return ScalpOpts(
        seconds=int(num("seconds", d.seconds, 10, 3600)),
        ema_fast=int(num("ema_fast", d.ema_fast, 2, 500)),
        ema_slow=int(num("ema_slow", d.ema_slow, 2, 1000)),
        touch_mode=str(payload.get("touch_mode", d.touch_mode)),
        pullbacks_needed=int(num("pullbacks_needed", d.pullbacks_needed, 1, 5)),
        tangle_atr=num("tangle_atr", d.tangle_atr, 0.0, 5.0),
        tangle_lookback=int(num("tangle_lookback", d.tangle_lookback, 2, 200)),
        sl_atr=num("sl_atr", d.sl_atr, 0.05, 20.0),
        rr=num("rr", d.rr, 0.1, 20.0),
        exit_mode=str(payload.get("exit_mode", d.exit_mode)),
        spread_mode=str(payload.get("spread_mode", d.spread_mode)),
        flat_spread=num("flat_spread", d.flat_spread, 0.0, 50.0),
        block_rollover=bool(payload.get("block_rollover", d.block_rollover)),
        atr_period=int(num("atr_period", d.atr_period, 2, 200)),
        grad_n=int(num("grad_n", d.grad_n, 1, 1000)),
        grad_avg_n=int(num("grad_avg_n", d.grad_avg_n, 1, 20000)),
        grad_sum_n=int(num("grad_sum_n", d.grad_sum_n, 1, 20000)),
        min_gap_atr=num("min_gap_atr", d.min_gap_atr, 0.0, 5.0),
        cross_lookback=int(num("cross_lookback", d.cross_lookback, 0, 500)),
        widen_bars=int(num("widen_bars", d.widen_bars, 0, 500)),
        widen_atr=num("widen_atr", d.widen_atr, 0.0, 5.0),
        retreat_frac=num("retreat_frac", d.retreat_frac, 0.0, 1.0),
        entry_mode=str(payload.get("entry_mode", d.entry_mode)),
        widen_abs=num("widen_abs", d.widen_abs, 0.0, 50.0),
    )


def _r(x: float | None, nd: int = 5) -> float | None:
    return None if x is None else round(x, nd)


def run_payload(ticks: Sequence[Tick], payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    """کل پاسخ /api/scalp: نتیجهٔ کامل موتور + پنجرهٔ نمودار. cache روی تیک‌ها و تنظیمات."""
    opts = parse_opts(payload)
    if not ticks:
        raise LookupError("no ticks")
    bars_key = ("bars", id(ticks), len(ticks), opts.seconds)
    if bars_key not in cache:
        _evict(cache)
        cache[bars_key] = build_bars(ticks, opts.seconds)
    bars = cache[bars_key]
    run_key = ("run", id(ticks), opts.key())
    if run_key not in cache:
        _evict(cache)
        res = run_scalp(bars, opts)
        ef, es = res["ema_fast"], res["ema_slow"]
        gf = gradient(ef, opts.grad_n)
        gs = gradient(es, opts.grad_n)
        res.update({
            "grad_fast": gf, "grad_slow": gs,
            "avg_fast": rolling(gf, opts.grad_avg_n, "avg"), "avg_slow": rolling(gs, opts.grad_avg_n, "avg"),
            "sum_fast": rolling(gf, opts.grad_sum_n, "sum"), "sum_slow": rolling(gs, opts.grad_sum_n, "sum"),
        })
        trades = res["trades"]
        summary = summarize(trades)
        cache[run_key] = {
            "opts": opts, "res": res, "summary": summary,
            "by_hour": by_hour(trades), "by_reason": by_reason(trades), "by_side": by_side(trades),
            "report": build_report(trades, summary),
        }
    run = cache[run_key]
    res = run["res"]
    n = len(bars)

    count = int(payload.get("count", 1000) or 1000)
    count = max(20, min(count, 5000))
    start = payload.get("start", -1)
    try:
        start = int(start)
    except (TypeError, ValueError):
        start = -1
    if start < 0:
        start = max(0, n - count)
    start = min(start, max(0, n - 1))
    end = min(n, start + count)

    def win(arr: list[Any]) -> list[Any]:
        return [_r(v) for v in arr[start:end]]

    window_bars = [[b.ts, round(b.open, 5), round(b.high, 5), round(b.low, 5), round(b.close, 5), round(b.spread, 5)]
                   for b in bars[start:end]]
    sig_rows = [{"i": k - start, "side": "long" if res["signals"][k] > 0 else "short"}
                for k in range(start, end) if res["signals"][k] != 0]
    return {
        "ok": True,
        "engine": "scalp_ema_colour",
        "settings": {k: v for k, v in opts.__dict__.items()},
        "data": {"bars": n, "seconds": opts.seconds,
                 "from": bars[0].ts if bars else None, "to": bars[-1].ts if bars else None},
        "summary": run["summary"],
        "by_hour": run["by_hour"],
        "by_side": run["by_side"],
        "by_reason": run["by_reason"],
        "report": run["report"],
        "trades": res["trades"][-5000:],
        "window": {"start": start, "end": end, "count": end - start, "total": n},
        "bars": window_bars,
        "ema_fast": win(res["ema_fast"]),
        "ema_slow": win(res["ema_slow"]),
        "grad_fast": win(res["grad_fast"]),
        "grad_slow": win(res["grad_slow"]),
        "avg_fast": win(res["avg_fast"]),
        "avg_slow": win(res["avg_slow"]),
        "sum_fast": win(res["sum_fast"]),
        "sum_slow": win(res["sum_slow"]),
        "signals": sig_rows,
        "chart": _full_chart(bars, res, opts),
    }


def _full_chart(bars: Sequence[Bar], res: dict[str, Any], opts: ScalpOpts) -> dict[str, Any]:
    """داده‌های کامل برای نمودار کندلی استودیو: همان قالب /api/candles و معاملات با فیلدهای چارت."""
    trades = []
    for t in res["trades"]:
        trades.append({
            "candle_ts": t["entry_ts"],
            "entry_ts": t["entry_ts"],
            "exit_ts": t["exit_ts"],
            "entry": t["entry"],
            "exit": t["exit"],
            "side": "buy" if t["side"] == "long" else "sell",
            "net_usd": t["points"],
            "reason": t["reason"],
            "r": t["r"],
        })
    return {
        "timeframe_seconds": opts.seconds,
        "bars": [[b.ts, round(b.open, 5), round(b.high, 5), round(b.low, 5), round(b.close, 5), round(b.spread, 5)]
                 for b in bars],
        "ema_fast": [_r(v) for v in res["ema_fast"]],
        "ema_slow": [_r(v) for v in res["ema_slow"]],
        "trades": trades,
    }


def _evict(cache: dict[str, Any]) -> None:
    while len(cache) >= CACHE_LIMIT:
        cache.pop(next(iter(cache)))
