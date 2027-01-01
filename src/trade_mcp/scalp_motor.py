"""موتور اسکالپ EMA10 / EMA20 (قانون رنگ‌بندی) — pure Python، بدون numpy.

فلسفه (از سه تصویر afraz.trader):
  1. تنظیم چارت: تایم‌فریم M2، EMA10 (قرمز)، EMA20 (آبی).
  2. جهت اول را پیدا کن: EMA10 قرمز بالای EMA20 آبی → فقط خرید؛ زیر آن → فقط فروش.
     خط‌ها در هم پیچیده‌اند (تقاطع‌های پشت‌سرهم یا فاصلهٔ ناچیز) → معامله نکن.
  3. فاصله را دائم اندازه بگیر: gap = |EMA10 − EMA20|. در هر پای رنگی (از یک تقاطع تا تقاطع بعد)
     تا وقتی این فاصله از یک عدد بزرگ‌تر نشود، پای رنگی «مسلح» نیست؛ ورود ممنوع.
     آستانه یا به دلار (gap_abs) است یا به ضریبی از ATR (gap_atr) — هر کدام ۰ = خاموش.
  4. ورود: بعد از مسلح‌شدن، کندل باید در جهت رنگ به EMA10 (یا EMA20) برگردد و بسته‌شدنش
     بالای هر دو خط باشد (برای فروش برعکس). ورود در باز کندل بعد.
  5. تکرار معامله در یک پای رنگی: با پیش‌فرض جدید (one_per_leg=False) بعد از بسته‌شدن هر معامله،
     اگر دوباره «۳ کندل پاک + فاصلهٔ کافی» برقرار بود، معاملهٔ تازه همان پای رنگی شروع می‌شود؛
     فقط هم‌زمانیِ دو معامله ممنوع است. با one_per_leg=True تا تقاطع بعدی ورود جدید نمی‌شود؛
     این همان چیزی است که ورودهای تکراری و اشتباه نسخهٔ قبل را حذف می‌کند.
  6. خروج: وقتی رنگ برمی‌گردد (EMA10 از طرف معامله رد می‌شود)، در باز کندل بعد بسته می‌شود.
     حد ضرر = ATR × sl_atr، هدف = حد ضرر × rr. اگر در یک کندل هر دو لمس شوند، حد ضرر اول.

حالت‌های قدیمی برای مقایسه باقی مانده‌اند: entry_mode = "pullback" (پولبک بدون قاعدهٔ فاصله) و
entry_mode = "widen" (باز شدن فاصله بدون پولبک) — هر دو آگاهانه ساده‌تر و برای مقایسه‌اند.

داده: کندل‌های bid از تیک‌های واقعی ساخته می‌شوند. اسپرد واقعی هر کندل (میانگین ask-bid) یا
اسپرد ثابت استفاده می‌شود. خرید با ask (bid+spread) و فروش با bid باز می‌شود.
سیگنال فقط با کندل بسته محاسبه می‌شود (بدون نگاه به آینده).
"""

from __future__ import annotations

import json
import os
from bisect import bisect_left
from dataclasses import asdict, dataclass
from itertools import accumulate
from datetime import datetime, timezone
from typing import Any, Sequence

from trade_mcp.candle_replay import Tick

ROLLOVER_START_S = 21 * 3600  # 21:00 UTC
ROLLOVER_END_S = 22 * 3600 + 1800  # 22:30 UTC
CACHE_LIMIT = 8
BUILD = "R62"   # نسخهٔ موتور؛ در /api/scalp برگردانده می‌شود تا صفحهٔ کهنه از سرور کهنه تشخیص داده شود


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
    seconds: int = 120  # M2 (تصویر ۱)
    ema_fast: int = 10  # خط قرمز
    ema_slow: int = 20  # خط آبی
    touch_mode: str = "fast"  # "fast": پولبک به EMA10 (قرمز) | "slow": پولبک به EMA20 (آبی)
    pullbacks_needed: int = 1  # 2 = «High 2» (دومین پولبک در یک پای رنگی)
    tangle_atr: float = 0.10  # |EMA10-EMA20| کمتر از این × ATR = درهم‌تنیده
    tangle_lookback: int = 10  # دو تقاطع در این تعداد کندل = درهم‌تنیده
    sl_atr: float = 6.0  # حد ضرر = ۵–۶ برابر نویز اندازه‌گیری‌شده (ATR)؛ عمداً بزرگ
    sl_abs: float = 0.0  # حد ضرر ثابت به دلار؛ اگر > 0 بر sl_atr اولویت دارد
    rr: float = 2.0
    exit_mode: str = "colour"  # سازگاری با نسخهٔ قبل: "colour" | "ema20" | "none"
    colour_min_atr: float = 0.5  # برای سوییچ «برگشت رنگ با فاصله»: |EMA10−EMA20| ≥ این × ATR
    # شرط‌های خروج (هر تعداد که روشن باشد، هر کدام اول رخ داد معامله را می‌بندد):
    #   colour           برگشت رنگ (EMA10 از طرف معامله رد شود)
    #   close            بسته‌شدن کندل از EMA20
    #   stop             حد ضرر (× ATR)
    #   tick_grad1_flip  تغییر جهت شیب «نمودار گرادیان متوسط MA1» (MA تیک)
    #   tick_grad2_flip  تغییر جهت شیب «نمودار گرادیان متوسط MA2» (MA تیک)
    #   tick_grad1_sign  تغییر علامت (+/−) گرادیان متوسط MA1 (MA تیک)
    #   tick_ma_cross    تقاطع MA1 و MA2 (MA تیک)
    #   tick_ma1_turn    برگشت شیب «نمودار خودِ MA1 تیک» (خط، نه گرادیانش)
    #   tick_ma2_turn    برگشت شیب «نمودار خودِ MA2 تیک» (خط، نه گرادیانش)
    #   ema_grad1_flip   تغییر جهت شیب گرادیان متوسط EMA10 (مدل EMA)
    #   ema_grad2_flip   تغییر جهت شیب گرادیان متوسط EMA20 (مدل EMA)
    #   ema_grad1_sign   تغییر علامت (+/−) گرادیان متوسط EMA10 (مدل EMA)
    #   ema_cross        تقاطع EMA10 و EMA20
    #   ema1_turn        تغییر جهت خودِ خط EMA10 (سقف/کف زدن خط، نه گرادیان متوسطش)
    #   ema2_turn        تغییر جهت خودِ خط EMA20
    # None = از exit_mode قدیمی خوانده می‌شود · () = هیچ قاعدهٔ خروجی روشن نیست (فقط هدف)
    exit_modes: tuple[str, ...] | None = None
    # MA تیک (همان نمودارهای MA1/MA2 استودیو، بر حسب «تعداد تیک»)
    tick_ma1_n: int = 20
    tick_g1_n: int = 4
    tick_g1_avg_n: int = 50
    tick_ma2_n: int = 1000
    tick_g2_n: int = 4
    tick_g2_avg_n: int = 50
    spread_mode: str = "measured"  # "measured" (اسپرد واقعی تیک) | "flat"
    flat_spread: float = 0.25
    block_rollover: bool = True
    atr_period: int = 14
    grad_n: int = 3  # گرادیان = تغییر EMA در این تعداد کندل
    grad_avg_n: int = 50  # متوسط گرادیان روی این تعداد کندل
    grad_sum_n: int = 20  # جمع گرادیان روی این تعداد کندل
    min_gap_atr: float = 0.0  # کف فاصله در لحظهٔ ورود بر حسب ATR (0 = خاموش)
    cross_lookback: int = 0  # قاعدهٔ تقاطع: اگر در این تعداد کندل حتی یک تقاطع بود، معامله نکن (0 = خاموش)
    widen_bars: int = 0  # قاعدهٔ باز شدن: فاصله باید نسبت به k کندل قبل زیاد شده باشد (0 = خاموش)
    widen_atr: float = 0.0  # حداقل افزایش فاصله در k کندل (× ATR)
    widen_abs: float = 0.0  # آستانهٔ باز شدن به واحد قیمت (دلار)؛ اگر >0 به‌جای widen_atr استفاده می‌شود
    # "gap_pullback" = قانون تصاویر: فاصله بعد از تقاطع از یک عدد رد شود، بعد پولبک و ورود
    # "pullback"     = نسخهٔ قدیمی: فقط پولبک، بدون قاعدهٔ فاصله
    # "widen"        = نسخهٔ قدیمی: فقط باز شدن فاصله، بدون پولبک
    entry_mode: str = "gap_pullback"
    retreat_frac: float = 0.0  # محافظ جمع‌شدن: اگر فاصله به این کسری از اوج همان پای برگشت، ورود نکن (0 = خاموش)
    gap_abs: float = 0.6  # «آن عدد» به دلار: میانگین فاصله باید از این بیشتر شود (0 = خاموش)
    gap_atr: float = 0.0  # همان آستانه به ضریبی از ATR؛ اگر > 0 با gap_abs سنجیده می‌شود (max)
    min_gap_abs: float = 0.5  # کف فاصلهٔ لحظه‌ای در کندل ورود به دلار (0 = خاموش)

    # خاموش = وقتی معامله بسته شد، اگر شرط‌ها دوباره برقرار شد همان پای رنگی هم می‌تواند
    # معاملهٔ تازه بگیرد (حتی از کندل بعدِ خروج). روشن = تا تقاطع بعدی فقط یک ورود.
    one_per_leg: bool = False
    gap_avg_bars: int = 5  # فاصله به «طور متوسط» سنجیده می‌شود: میانگین فاصلهٔ این تعداد کندل (1 = بدون میانگین)
    gap_rising: bool = False  # (قدیمی) میانگین فاصله باید نسبت به gap_avg_bars کندل قبل بیشتر شده باشد
    gap_above_avg: bool = True  # قاعدهٔ کاربر: فاصلهٔ لحظه‌ای باید از میانگینِ خودش (gap_avg_bars) بیشتر شده باشد
    clear_bars: int = 3  # چند کندل پشت‌سرهم (شامل کندل سیگنال) باید خط آبی را قطع نکرده باشند (0 = خاموش)
    require_pullback: bool = False  # شرط «لمس خط قرمز»؛ خاموش = فقط بسته‌شدن کندل در جهت روند کافی است
    max_dist_abs: float = 4.0  # حداکثر فاصلهٔ بسته‌شدن کندل از EMA10 به دلار (≈۱×ATR؛ 0 = خاموش)
    max_dist_atr: float = 0.0  # همان حد به ضریبی از ATR (0 = خاموش)

    # «فیلتر H1 / F1»: معامله فقط هم‌جهت با کندل‌های بستهٔ H1
    #   صعودی = close > EMA20(H1) و شیب EMA20 مثبت ؛ نزولی = برعکس ؛ وگرنه خنثی (ورود ممنوع)
    # «MA1» (خط تیک): معامله فقط هم‌جهت با شیب همین خط
    ma1_filter: bool = False
    ma1_n: int = 2000          # پنجرهٔ MA1 روی تیک‌ها (تعداد تیک)
    ma1_slope_bars: int = 1    # شیب MA1 روی این تعداد کندل M2 سنجیده شود

    h1_filter: bool = False
    h1_mode: str = "aligned"   # "aligned": فقط هم‌جهت (فلتر درخواستی کاربر) | "counter": فقط خلاف جهت (F1 اعتبارسنجی‌شدهٔ پروژه)
    h1_ema: int = 20           # EMA روی کندل‌های H1
    h1_slope_bars: int = 3     # شیب EMA20 روی این تعداد کندل H1

    # «شرط خروج»های برگرفته از کامیت مرجع (V8-SLOPE-EXIT / V3-48H-CAP / V10-PRO-LADDER):
    #   fstop_r / fstop_usd  = BASKET_FLOAT_STOP — بستن وقتی زیان شناور از آستانه رد شود
    #                          (آستانه‌های خودِ کامیت −۱۰۰/−۲۰۰/−۳۰۰ دلار ⇒ fstop_usd)
    #   brake_sec            = BRAKE_EXIT — بستن وقتی mid در `brake_sec` ثانیهٔ اخیر خلاف جهت معامله بگردد
    #   max_hold_min         = TIME_CAP_48H — سقف زمان نگه‌داری (نسخهٔ اسکالپ: دقیقه)
    #   fri_flat_hour        = WEEKEND_FLATTEN — جمعه از این ساعت UTC ببند و ورود نکن (−۱ = خاموش)
    fstop_r: float = 0.0
    fstop_usd: float = 0.0
    usd_per_price_unit: float = 1.0   # ارزش یک واحد قیمت برای حجم معامله (XAU ۰.۰۱ لات ⇒ ۱ دلار)
    lot: float = 0.01                 # «حجم لات» — قابل تنظیم؛ با آن ارزش هر ۱ دلار حرکت قیمت
    contract_size: float = 100.0      # اونس در هر لات (XAU استاندارد = ۱۰۰ اونس)
    brake_sec: int = 0
    brake_min_bars: int = 1    # ترمز فقط بعد از این تعداد کندل باز بودن معامله فعال شود
    max_hold_min: float = 0.0
    fri_flat_hour: int = -1
    # R49: اگر True باشد، در یک کندل که هم حد ضرر و هم پنجرهٔ جمعه را دارد، **حد ضرر** اول می‌شود.
    fri_flat_after_stop: bool = True

    # «حد سود دلاری» + «نردبان پله‌ای افت سود» (درخواست کاربر: هدف ۱$ تا ۱۰$ و بعد نسخهٔ پله‌ای)
    #   tp_usd           = هدف سود ثابت به دلار؛ همان لحظه که سود باز به این عدد برسد ببند (۰ = خاموش)
    #                      مثال: tp_usd=1 ⇒ اولین دلار سود ⇒ خروج؛ اگر هرگز نرسید، «برگشت رنگ» می‌بندد
    #   tp_ladder_step   = گام نردبان سود به دلار: وقتی سود به پلهٔ k رسید، اگر «میانگین سود»
    #                      یک پله پایین بیاید (به (k−۱)×گام) ببند (۰ = خاموش)
    #   tp_ladder_avg_bars = میانگین سود روی چند کندل بسته سنجیده شود (۱ = خودِ سود لحظه‌ای)
    tp_usd: float = 0.0
    tp_ladder_step: float = 0.0
    tp_ladder_avg_bars: int = 1

    # «خروج روی تیک ثانیه»: شرط‌های خروج روی مسیر واقعی قیمت (هر تیک یک‌ثانیه‌ای) سنجیده شوند،
    # نه فقط روی سقف/کف و بستهٔ کندل M2. خاموش = رفتار قبلی (کندلی). روشن = اولویت لمس‌ها به ترتیب
    # واقعیِ تیک‌ها حل می‌شود، نردبان سود هر ثانیه نمونه می‌گیرد و پنجرهٔ میانگینش به ثانیه تبدیل
    # می‌شود (`tp_ladder_avg_bars × seconds`)، و پر شدن سفارش در همان تیک با اسپرد همان تیک است.
    tick_exits: bool = False

    # شرط‌های خروج «هزینه‌محور» (درخواست کاربر: با لات ۰.۰۱ اسپرد بخش بزرگی از حرکت را می‌خورد)
    #   tp_net_usd   = هدف سود **خالص** پس از کسر هزینهٔ رفت‌وبرگشت (اسپرد + کمیسیون)
    #                  یعنی حرکت لازم = هدف + هزینه؛ ۰ = خاموش
    #   tp_move_usd  = هدف روی **حرکت خام قیمت** (همان چیزی که روی چارت می‌بینی)؛ سود خالص
    #                  می‌شود «حرکت − اسپرد»؛ ۰ = خاموش
    #   commission_usd = کمیسیون هر رفت‌وبرگشت به دلار (۰ = فقط اسپرد)
    tp_net_usd: float = 0.0
    tp_move_usd: float = 0.0
    commission_usd: float = 0.0

    # «قفل ورود مجدد»: اگر معامله با یک قاعدهٔ سود/زمان (نه برگشت رنگ) بسته شد و رنگ هنوز هم‌جهت
    # معامله بود ⇒ همان روند ادامه دارد و نباید بلافاصله معاملهٔ تازه باز شود. تا «پولبک تازه» به
    # خط ورود و گذشتِ `reentry_wait_bars` کندل از کندل خروج، ورود در همان پای رنگی ممنوع است.
    reentry_lock: bool = True
    reentry_wait_bars: int = 2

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


def _in_fri_flat(ts: int, hour_utc: int) -> bool:
    """WEEKEND_FLATTEN کامیت مرجع: جمعه از این ساعت UTC به بعد (بستن اجباری + ورود ممنوع)."""
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.weekday() == 4 and dt.hour >= hour_utc


# ---------------------------------------------------------------- engine

ENTRY_MODES = ("gap_pullback", "pullback", "widen")
EXIT_MODES = ("colour", "colour_gap", "close", "stop", "target", "brake",
              "tick_grad1_flip", "tick_grad2_flip", "tick_grad1_sign", "tick_ma_cross",
              "tick_ma1_turn", "tick_ma2_turn",
              "ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign", "ema_cross",
              "ema1_turn", "ema2_turn")
# نام‌های قدیمی = مدل EMA
_EXIT_ALIAS = {"grad1_flip": "ema_grad1_flip", "grad2_flip": "ema_grad2_flip",
               "grad1_sign": "ema_grad1_sign", "ma_cross": "ema_cross"}
TICK_EXITS = ("tick_grad1_flip", "tick_grad2_flip", "tick_grad1_sign", "tick_ma_cross",
              "tick_ma1_turn", "tick_ma2_turn")
# سازگاری با نسخهٔ قدیمی (وقتی لیست سوییچ‌ها فرستاده نمی‌شود): همان رفتار قبلی، شامل هدف R:R
_LEGACY_EXIT = {"colour": ("colour", "stop", "target"), "ema20": ("close", "stop", "target"),
                "none": ("stop", "target")}


def exit_modes_of(o: "ScalpOpts") -> tuple[str, ...]:
    """شرط‌های خروجِ فعال. اگر لیست تازه خالی باشد، مقدار قدیمی exit_mode به کار می‌رود."""
    if o.exit_modes is None:
        return _LEGACY_EXIT.get(o.exit_mode, ("colour",))
    modes = tuple(_EXIT_ALIAS.get(m, m) for m in o.exit_modes)
    return tuple(m for m in modes if m in EXIT_MODES)


EXIT_LABELS = {
    "colour": "برگشت رنگ",
    "colour_gap": "برگشت رنگ با فاصله (|EMA10−EMA20| ≥ آستانه×ATR)",
    "target": "هدف R:R (بستن با نسبت سود/ریسک)",
    "close": "بسته‌شدن کندل از EMA20",
    "stop": "حد ضرر",
    "brake": "ترمز برگشت (شیب خلاف جهت در N ثانیهٔ اخیر)",
    "target_usd": "حد سود دلاری (tp_usd)",
    "profit_ladder": "نردبان پله‌ای افت سود (میانگین سود یک پله افت کرد)",
    "tick_grad1_flip": "برگشت شیب گرادیان متوسط MA1 (تیک)",
    "tick_grad2_flip": "برگشت شیب گرادیان متوسط MA2 (تیک)",
    "tick_grad1_sign": "تغییر علامت گرادیان متوسط MA1 (تیک)",
    "tick_ma_cross": "تقاطع MA1/MA2 (تیک)",
    "tick_ma1_turn": "برگشت شیب نمودار MA1 (تیک)",
    "tick_ma2_turn": "برگشت شیب نمودار MA2 (تیک)",
    "ema_grad1_flip": "برگشت شیب گرادیان متوسط EMA10",
    "ema_grad2_flip": "برگشت شیب گرادیان متوسط EMA20",
    "ema_grad1_sign": "تغییر علامت گرادیان متوسط EMA10",
    "ema_cross": "تقاطع EMA10/EMA20",
    "ema1_turn": "تغییر جهت خط EMA10",
    "ema2_turn": "تغییر جهت خط EMA20",
}


def _turned(arr: Sequence[float | None], i: int, long_side: bool) -> bool:
    """آیا «نمودار» در کندل i برمی‌گردد؟ (خرید: سقف زده؛ فروش: کف زده)"""
    if i < 2 or None in (arr[i], arr[i - 1], arr[i - 2]):
        return False
    down = arr[i] < arr[i - 1] and arr[i - 1] >= arr[i - 2]
    up = arr[i] > arr[i - 1] and arr[i - 1] <= arr[i - 2]
    return down if long_side else up


def exit_reason(modes: Sequence[str], side: int, colour: int, ef: float | None, es: float | None,
                close: float, a1: Sequence[float | None], a2: Sequence[float | None], i: int,
                tg1: Sequence[float | None] | None = None, tg2: Sequence[float | None] | None = None,
                tm1: Sequence[float | None] | None = None,
                tm2: Sequence[float | None] | None = None,
                efs: Sequence[float | None] | None = None,
                ess: Sequence[float | None] | None = None,
                te: dict[str, Any] | None = None,
                atr: float | None = None,
                colour_min_atr: float = 0.5,
                brake: Sequence[int] | None = None) -> str:
    """اولین قاعدهٔ خروجی که در کندل i برای این سمت برقرار است ("" = هیچ).

    side=+1 خرید، −1 فروش. a1/a2 = «نمودار گرادیان متوسط» EMA10/EMA20 (مدل EMA).
    tg1/tg2 = «نمودار گرادیان متوسط» MA1/MA2 تیک، tm1/tm2 = خودِ خطوط MA1/MA2 تیک.
    همهچیز با بستهٔ کندل سنجیده می‌شود و فقط وقتی خروج می‌دهد که حرکت خلاف جهت معامله برگردد.
    """
    long_side = side > 0
    if ef is None or es is None:
        return ""
    if "colour_gap" in modes and ((colour < 0) if long_side else (colour > 0)):
        # «برگشت واقعی»: فقط وقتی دو خط از هم جدا شده‌اند (نه بوسهٔ خطوط)
        if atr and abs(ef - es) >= colour_min_atr * atr:
            return "colour_gap_exit"
    if "colour" in modes and ((colour < 0) if long_side else (colour > 0)):
        return "colour_exit"
    if "ema_cross" in modes and ((ef < es) if long_side else (ef > es)):
        return "ema_cross_exit"
    if "close" in modes and ((close < es) if long_side else (close > es)):
        return "close_exit"
    if "brake" in modes and brake is not None and 0 <= i < len(brake):
        # BRAKE_EXIT (کامیت مرجع): اگر شیب `brake_sec` ثانیهٔ اخیر خلاف جهت معامله باشد، ببند
        if (brake[i] < 0) if long_side else (brake[i] > 0):
            return "brake_exit"
    if "ema_grad1_sign" in modes and i >= 1 and a1[i] is not None and a1[i - 1] is not None:
        if (a1[i] < 0 <= a1[i - 1]) if long_side else (a1[i] > 0 >= a1[i - 1]):
            return "ema_grad1_sign_exit"
    if "ema_grad1_flip" in modes and _turned(a1, i, long_side):
        return "ema_grad1_flip_exit"
    if "ema_grad2_flip" in modes and _turned(a2, i, long_side):
        return "ema_grad2_flip_exit"
    if "ema1_turn" in modes and efs is not None and _turned(efs, i, long_side):
        return "ema1_turn_exit"
    if "ema2_turn" in modes and ess is not None and _turned(ess, i, long_side):
        return "ema2_turn_exit"
    if te is not None:
        # قاعده‌های تیک روی «رخدادِ همان کندل»: همان چیزی که در نمودار دیده می‌شود
        def hit(key: str) -> bool:
            arr = te.get(key)
            return bool(arr[i]) if arr is not None and 0 <= i < len(arr) else False
        if "tick_grad1_sign" in modes and hit("grad1_dn" if long_side else "grad1_up"):
            return "tick_grad1_sign_exit"
        if "tick_grad1_flip" in modes and hit("grad1_peak" if long_side else "grad1_trough"):
            return "tick_grad1_flip_exit"
        if "tick_grad2_flip" in modes and hit("grad2_peak" if long_side else "grad2_trough"):
            return "tick_grad2_flip_exit"
        if "tick_ma_cross" in modes and hit("cross_dn" if long_side else "cross_up"):
            return "tick_ma_cross_exit"
        if "tick_ma1_turn" in modes and hit("ma1_peak" if long_side else "ma1_trough"):
            return "tick_ma1_turn_exit"
        if "tick_ma2_turn" in modes and hit("ma2_peak" if long_side else "ma2_trough"):
            return "tick_ma2_turn_exit"
    elif tg1 is not None:
        if "tick_grad1_sign" in modes and i >= 1 and tg1[i] is not None and tg1[i - 1] is not None:
            if (tg1[i] < 0 <= tg1[i - 1]) if long_side else (tg1[i] > 0 >= tg1[i - 1]):
                return "tick_grad1_sign_exit"
        if "tick_grad1_flip" in modes and _turned(tg1, i, long_side):
            return "tick_grad1_flip_exit"
        if "tick_grad2_flip" in modes and tg2 is not None and _turned(tg2, i, long_side):
            return "tick_grad2_flip_exit"
        if "tick_ma_cross" in modes and tm1 is not None and tm2 is not None \
                and tm1[i] is not None and tm2[i] is not None:
            if (tm1[i] < tm2[i]) if long_side else (tm1[i] > tm2[i]):
                return "tick_ma_cross_exit"
        # «برگشت شیب نمودار MA1/MA2» = سقف/کف زدن خودِ خط MA (خط بنفش)، نه گرادیانش
        if "tick_ma1_turn" in modes and tm1 is not None and _turned(tm1, i, long_side):
            return "tick_ma1_turn_exit"
        if "tick_ma2_turn" in modes and tm2 is not None and _turned(tm2, i, long_side):
            return "tick_ma2_turn_exit"
    return ""


def _sma_full(mids: Sequence[float], w: int) -> list[float | None]:
    """میانگین متحرک ساده روی همهٔ تیک‌ها (O(n) با مجموع تجمعی)."""
    n = len(mids)
    w = max(1, w)
    if n == 0:
        return []
    c = list(accumulate(mids, initial=0.0))
    return [None] * (w - 1) + [(c[i + 1] - c[i - w + 1]) / w for i in range(w - 1, n)]


def _diff_full(x: Sequence[float | None], g: int) -> list[float | None]:
    """x[i] − x[i−g] در هر تیک."""
    n = len(x)
    g = max(1, g)
    if g >= n:
        return [None] * n
    return [None] * g + [(None if (a is None or b is None) else a - b) for a, b in zip(x[g:], x)]


def _roll_full(x: Sequence[float | None], w: int) -> list[float | None]:
    """میانگین متحرک w مقدار آخر (فقط جایی که حداقل یک مقدار معتبر هست)."""
    n = len(x)
    w = max(1, w)
    if not n:
        return []
    vals = [0.0 if v is None else v for v in x]
    nums = [0 if v is None else 1 for v in x]
    cv = list(accumulate(vals, initial=0.0))
    cn = list(accumulate(nums, initial=0))
    out: list[float | None] = [None] * n
    for i in range(w - 1, n):
        k = cn[i + 1] - cn[i - w + 1]
        if k:
            out[i] = (cv[i + 1] - cv[i - w + 1]) / k
    return out


def _tick_events(*arrays: Sequence[float | None]) -> tuple[list[list[int]], list[list[int]]]:
    """سقف/کف محلی و عبور از صفر برای هر آرایه، در **دقت تیک** (نه فقط بستهٔ کندل)."""
    peaks: list[list[int]] = []
    troughs: list[list[int]] = []
    for arr in arrays:
        pk: list[int] = []
        tr: list[int] = []
        prev: float | None = arr[0] if arr else None
        prev_sgn = 0
        for i in range(1, len(arr)):
            cur = arr[i]
            sgn = 0
            if cur is not None and prev is not None:
                d = cur - prev
                sgn = 1 if d > 0 else (-1 if d < 0 else 0)
            if sgn and prev_sgn and sgn != prev_sgn:
                if prev_sgn > 0:
                    pk.append(i - 1)      # سقف همان تیک قبلی است که صعود تمام شد
                else:
                    tr.append(i - 1)
            if sgn:
                prev_sgn = sgn
            prev = cur
        peaks.append(pk)
        troughs.append(tr)
    return peaks, troughs


def _zero_crosses(arr: Sequence[float | None]) -> tuple[list[int], list[int]]:
    """عبور گرادیان از صفر: (مثبت→منفی، منفی→مثبت) در دقت تیک."""
    dn: list[int] = []
    up: list[int] = []
    prev = 0
    for i, v in enumerate(arr):
        if v is None or v == 0:
            continue
        sgn = 1 if v > 0 else -1
        if prev and sgn != prev:
            (dn if sgn < 0 else up).append(i)
        prev = sgn
    return dn, up


def tick_exit_features(ticks: Sequence[Tick], bars: Sequence[Bar], o: "ScalpOpts") -> dict[str, Any]:
    """MA1/MA2 تیک (همان نمودارهای استودیو) + «گرادیان متوسط»شان + **رخداد هر کندل**.

    MA1 = میانگین متحرک سادهٔ mid روی `tick_ma1_n` تیک؛ گرادیان = MA1[i] − MA1[i−G]؛
    «گرادیان متوسط» = میانگین همان گرادیان روی `tick_g1_avg_n` تیک (و همین برای MA2).

    خروجی:
      * ma1 / ma2 / grad1 / grad2 — مقدار در **آخرین تیک هر کندل** (برای نمایش و تولتیپ).
      * events — برای هر کندل، آیا در **داخل همان کندل** سقف/کف خط یا عبور از صفر رخ داده است.
        تشخیص در دقت تیک انجام می‌شود، پس خروج روی همان کندلی می‌افتد که در نمودار دیده می‌شود
        (قبلاً فقط بستهٔ کندل نمونه‌برداری می‌شد و رخدادهای داخل کندل گم می‌شدند).
    """
    ev_keys = ("ma1_peak", "ma1_trough", "ma2_peak", "ma2_trough",
               "grad1_peak", "grad1_trough", "grad2_peak", "grad2_trough",
               "cross_dn", "cross_up", "grad1_dn", "grad1_up")
    out: dict[str, Any] = {"ma1": [None] * len(bars), "ma2": [None] * len(bars),
                           "grad1": [None] * len(bars), "grad2": [None] * len(bars),
                           "events": {k: [False] * len(bars) for k in ev_keys}}
    n = len(ticks)
    if not n or not bars:
        return out
    mids = [(t.bid + t.ask) / 2.0 for t in ticks]
    ts = [t.ts for t in ticks]
    ma1 = _sma_full(mids, o.tick_ma1_n)
    ma2 = _sma_full(mids, o.tick_ma2_n)
    g1 = _diff_full(ma1, o.tick_g1_n)
    g2 = _diff_full(ma2, o.tick_g2_n)
    a1 = _roll_full(g1, o.tick_g1_avg_n)
    a2 = _roll_full(g2, o.tick_g2_avg_n)
    (p_ma1, p_ma2, p_a1, p_a2), (t_ma1, t_ma2, t_a1, t_a2) = _tick_events(ma1, ma2, a1, a2)
    g1dn, g1up = _zero_crosses(a1)
    # نگاشت تیک → کندل: هر رخداد به کندلی که در آن اتفاق افتاده نسبت داده می‌شود
    bar_ts = [b.ts for b in bars]
    nb = len(bars)
    bar_of = [0] * n
    j = 0
    for i, t in enumerate(ts):
        while j + 1 < nb and bar_ts[j + 1] <= t:
            j += 1
        bar_of[i] = j

    def mark(key: str, idxs: Sequence[int]) -> None:
        flags = out["events"][key]
        for k in idxs:
            if 0 <= k < n:
                flags[bar_of[k]] = True

    mark("ma1_peak", p_ma1)
    mark("ma1_trough", t_ma1)
    mark("ma2_peak", p_ma2)
    mark("ma2_trough", t_ma2)
    mark("grad1_peak", p_a1)
    mark("grad1_trough", t_a1)
    mark("grad2_peak", p_a2)
    mark("grad2_trough", t_a2)
    mark("grad1_dn", g1dn)
    mark("grad1_up", g1up)

    # مقدار در بستهٔ هر کندل (آخرین تیک قبل از شروع کندل بعد)
    step = (bars[1].ts - bars[0].ts) if len(bars) > 1 else 60
    ends = [bars[i + 1].ts if i + 1 < nb else bars[i].ts + step for i in range(nb)]
    k = 0
    for bi in range(nb):
        end = ends[bi]
        while k + 1 < n and ts[k + 1] < end:
            k += 1
        if k >= n or ts[k] < bars[bi].ts:
            continue
        out["ma1"][bi] = _r(ma1[k], 6)
        out["ma2"][bi] = _r(ma2[k], 6)
        out["grad1"][bi] = _r(a1[k], 8)
        out["grad2"][bi] = _r(a2[k], 8)
    # تقاطع MA1/MA2: تغییر علامت بین دو بستهٔ پشت‌سرهم — همان چیزی که در نمودار پله‌ای دیده می‌شود.
    # (تشخیص در دقت تیک باعث می‌شد تقاطع‌های ریزِ داخل کندل که تا بستهٔ کندل برمی‌گردند هم خروج بدهند،
    #  در حالی که روی نمودار هیچ تقاطعی دیده نمی‌شود.)
    m1b, m2b = out["ma1"], out["ma2"]
    for bi in range(1, len(bars)):
        a0, b0, a1v, b1v = m1b[bi - 1], m2b[bi - 1], m1b[bi], m2b[bi]
        if None in (a0, b0, a1v, b1v):
            continue
        d0, d1 = a0 - b0, a1v - b1v
        if d0 >= 0 and d1 < 0:
            out["events"]["cross_dn"][bi] = True
        elif d0 <= 0 and d1 > 0:
            out["events"]["cross_up"][bi] = True
    return out


def tick_ma_direction(ticks: Sequence[Tick], bars: Sequence[Bar], seconds: int,
                      n: int, slope_bars: int = 1) -> list[int]:
    """جهت «MA1» (میانگین متحرک mid روی تیک‌ها با پنجرهٔ n) در بستهٔ هر کندل.

    +1 صعودی، -1 نزولی، 0 ناشناخته. علّی: فقط تیک‌های تا پایان همان کندل، و شیب با
    مقدار MA1 در `slope_bars` کندل قبل سنجیده می‌شود. با مجموع تجمعی، هر کندل O(1) است.
    """
    m = len(ticks)
    nb = len(bars)
    if m == 0 or nb == 0:
        return []
    pref = [0.0] * (m + 1)
    acc = 0.0
    for i, t in enumerate(ticks):
        acc += 0.5 * (t.bid + t.ask)
        pref[i + 1] = acc

    def ma_at(end: int) -> float | None:      # end = شمارهٔ تیک بعد از آخرین تیک کندل
        if end < n or n <= 0:
            return None
        return (pref[end] - pref[end - n]) / n

    ends: list[int] = []
    j = 0
    for b in bars:
        stop = b.ts + seconds
        while j < m and ticks[j].ts < stop:
            j += 1
        ends.append(j)
    vals = [ma_at(e) for e in ends]
    out: list[int] = []
    for k in range(nb):
        cur = vals[k]
        prev = vals[k - slope_bars] if k >= slope_bars else None
        if cur is None or prev is None:
            out.append(0)
        elif cur > prev:
            out.append(1)
        elif cur < prev:
            out.append(-1)
        else:
            out.append(0)
    return out


def tick_reversal(ticks: Sequence[Tick], bars: Sequence[Bar], seconds: int,
                  lookback_sec: int) -> list[int]:
    """جهت mid در بستهٔ هر کندل نسبت به `lookback_sec` ثانیه قبل: +1/−1/0 (علّی).

    همان چیزی که قاعدهٔ خروج «ترمز» (BRAKE_EXIT) کامیت مرجع می‌سنجد:
    `sign * (mid[t] − mid[t − lookback_sec]) < 0` یعنی شیب کوتاه‌مدت خلاف جهت معامله شده است.
    فقط تیک‌های داخل همان کندل و `lookback_sec` ثانیه قبلش خوانده می‌شوند (بدون نگاه به آینده).
    """
    m, nb = len(ticks), len(bars)
    if m == 0 or nb == 0:
        return []
    tses = [t.ts for t in ticks]
    out: list[int] = [0] * nb
    for k, b in enumerate(bars):
        now_cut = b.ts + seconds
        j = bisect_left(tses, now_cut) - 1
        k2 = bisect_left(tses, now_cut - lookback_sec) - 1
        if j <= k2 or k2 < 0:
            continue
        d = (0.5 * (ticks[j].bid + ticks[j].ask)) - (0.5 * (ticks[k2].bid + ticks[k2].ask))
        out[k] = 1 if d > 0 else (-1 if d < 0 else 0)
    return out


def h1_direction(bars: Sequence[Bar], ema_n: int = 20, slope_bars: int = 3) -> list[int]:
    """جهت H1 برای هر کندل، فقط از کندل‌های **بستهٔ** H1 (بدون نگاه به آینده).

    کندل‌های هر ساعت (ts // 3600) با هم جمع می‌شوند؛ برای کندلی که در ساعت h است،
    آخرین ساعتِ کامل‌شده h-1 است. جهت: +1 صعودی (close > EMA20 و شیب مثبت)،
    -1 نزولی (close < EMA20 و شیب منفی)، 0 خنثی/بدون تاریخچهٔ کافی.
    """
    n = len(bars)
    if n == 0:
        return []
    hour_of = [b.ts // 3600 for b in bars]
    closes: dict[int, float] = {}
    order: list[int] = []
    for b, h in zip(bars, hour_of):
        if h not in closes:
            order.append(h)
        closes[h] = b.close          # آخرین close هر ساعت
    ema_by_hour: dict[int, float] = {}
    emas: list[float] = []
    k = 2.0 / (ema_n + 1.0)
    e: float | None = None
    for h in order:
        c = closes[h]
        e = c if e is None else e + k * (c - e)
        emas.append(e)
        ema_by_hour[h] = e
    idx_of = {h: i for i, h in enumerate(order)}
    dirs: list[int] = []
    for h in hour_of:
        i = idx_of.get(h - 1)
        if i is None or i < max(ema_n, slope_bars):
            dirs.append(0)
            continue
        prev_h = order[i]
        close_prev = closes[prev_h]
        ema_prev = ema_by_hour[prev_h]
        slope = ema_prev - ema_by_hour.get(order[i - slope_bars], ema_prev)
        if close_prev > ema_prev and slope > 0:
            dirs.append(1)
        elif close_prev < ema_prev and slope < 0:
            dirs.append(-1)
        else:
            dirs.append(0)
    return dirs


def run_scalp(bars: Sequence[Bar], o: ScalpOpts, tick_feat: dict[str, list[Any]] | None = None,
              ma1_dir: Sequence[int] | None = None,
              brake_dir: Sequence[int] | None = None,
              ticks: Sequence[Tick] | None = None) -> dict[str, Any]:
    """شبیه‌ساز کامل قواعد. خروجی: معاملات + آرایه‌های تشخیصی هر کندل."""
    if o.touch_mode not in ("slow", "fast"):
        raise ValueError("touch_mode must be slow or fast")
    if o.spread_mode not in ("measured", "flat"):
        raise ValueError("spread_mode must be measured or flat")
    if o.h1_mode not in ("aligned", "counter", "off"):
        raise ValueError("h1_mode must be aligned, counter or off")
    if o.exit_mode not in ("colour", "ema20", "none"):
        raise ValueError("exit_mode must be colour, ema20 or none")
    modes = exit_modes_of(o)
    for m in (o.exit_modes or ()):
        if _EXIT_ALIAS.get(m, m) not in EXIT_MODES:
            raise ValueError(f"exit mode must be one of {', '.join(EXIT_MODES)}")
    if o.entry_mode not in ENTRY_MODES:
        raise ValueError(f"entry_mode must be one of {', '.join(ENTRY_MODES)}")
    if o.entry_mode == "gap_pullback" and o.require_pullback and o.clear_bars > 0 and o.touch_mode == "slow":
        raise ValueError(
            "touch_mode=slow با قاعدهٔ «کندل‌های پاک» جمع نمی‌شود: پولبک به EMA20 یعنی همان کندل خط آبی را "
            "قطع می‌کند. برای این قاعده لمس باید به EMA10 (fast) باشد."
        )
    n = len(bars)
    closes = [b.close for b in bars]
    ef = ema(closes, o.ema_fast)
    es = ema(closes, o.ema_slow)
    a = atr(bars, o.atr_period)
    colour = [0] * n
    sig = [0] * n
    ex_long = [False] * n
    ex_short = [False] * n
    gap: list[float | None] = [None] * n          # |EMA10 - EMA20| هر کندل
    armed = [False] * n                            # پای رنگی مسلح شده؟ (میانگین فاصله از آستانه رد شده)
    leg_of = [0] * n                               # شمارهٔ پای رنگی (از یک تقاطع تا تقاطع بعد)
    from_cross = [None] * n                        # چند کندل از شروع پای رنگی گذشته
    tangled_at = [False] * n                       # خطوط در هم پیچیده / ورود ممنوع
    block = [""] * n                               # چرا در این کندل ورود نبود ("" = مانعی نبود)
    rx_long = [""] * n                             # دلیل خروج برای معاملهٔ خرید در این کندل ("": نه)
    rx_short = [""] * n                            # دلیل خروج برای معاملهٔ فروش در این کندل
    h1_dir = h1_direction(bars, o.h1_ema, o.h1_slope_bars) if o.h1_filter else [0] * n
    ma1v = list(ma1_dir) if (o.ma1_filter and ma1_dir is not None) else [0] * n
    # «ترمز» (BRAKE_EXIT): جهت mid در `brake_sec` ثانیهٔ اخیر، در بستهٔ هر کندل
    brk = list(brake_dir) if (o.brake_sec > 0 and brake_dir is not None) else None
    # «پولبک به خط ورود» در هر کندل (مستقل از این‌که شرط پولبک روشن باشد یا نه) — برای قفل ورود مجدد
    touch_long = [False] * n
    touch_short = [False] * n
    # قاعده‌هایی که «زودهنگام» می‌بندند (نه به‌خاطر برگشت رنگ) ⇒ اگر رنگ هم‌جهت مانده باشد،
    # روند ادامه دارد و ورود فوری مجدد در همان پای رنگی یعنی دوبار سوار شدن روی یک حرکت.
    early_exits = {"target_usd", "target", "profit_ladder", "time_cap", "float_stop",
                   "brake_exit", "fri_flat", "stop", "tp_net", "tp_move"}
    arm_thr_at = [None] * n                        # آستانهٔ مسلح‌شدن همان کندل (دلار)
    floor_at = [None] * n                          # کف فاصلهٔ ورود همان کندل (دلار)
    for i in range(n):
        if ef[i] is not None and es[i] is not None:
            gap[i] = abs(ef[i] - es[i])
    # میانگین فاصله روی gap_avg_bars کندل: «فاصله به طور متوسط»
    gap_smooth: list[float | None] = rolling(gap, max(1, o.gap_avg_bars), "avg")
    modes = exit_modes_of(o)
    # «نمودار گرادیان متوسط MA1/MA2»: گرادیان EMA (دلار بر کندل) و میانگین متحرک همان گرادیان
    need_grad = bool({"grad1_flip", "grad1_sign", "grad2_flip",
                      "ema_grad1_flip", "ema_grad2_flip", "ema_grad1_sign"} & set(modes))
    g1 = gradient(ef, max(1, o.grad_n)) if need_grad else [None] * n
    g2 = gradient(es, max(1, o.grad_n)) if need_grad else [None] * n
    a1 = rolling(g1, max(1, o.grad_avg_n), "avg") if need_grad else [None] * n
    a2 = rolling(g2, max(1, o.grad_avg_n), "avg") if need_grad else [None] * n
    # «MA1/MA2 تیک» (نمودارهای جدا) برای شرط‌های خروج تیک: نمونه‌برداری در بستهٔ هر کندل
    if set(TICK_EXITS) & set(modes) and tick_feat:
        tg1, tg2 = tick_feat.get("grad1"), tick_feat.get("grad2")
        tm1, tm2 = tick_feat.get("ma1"), tick_feat.get("ma2")
    else:
        tg1 = tg2 = tm1 = tm2 = None
    te = tick_feat.get("events") if (tick_feat and set(TICK_EXITS) & set(modes)) else None
    # کندلی که خط آبی (EMA کند) را قطع نکرده: در روند صعودی کل دامنه‌اش بالای آبی، در نزولی زیر آبی
    clear_above = [False] * n
    clear_below = [False] * n
    for i in range(n):
        if ef[i] is None or es[i] is None:
            continue
        clear_above[i] = bars[i].low > es[i]
        clear_below[i] = bars[i].high < es[i]

    def clear_run(idx: int, up: bool) -> int:
        """چند کندل پشت‌سرهم (تا idx) خط آبی را قطع نکرده‌اند."""
        flags = clear_above if up else clear_below
        run = 0
        j = idx
        while j >= 0 and flags[j]:
            run += 1
            j -= 1
        return run

    need = max(1, o.pullbacks_needed)
    prev_col = 0
    leg = 0
    bars_since = 0
    gap_peak = 0.0
    leg_armed = False
    leg_traded = False
    touches = 0
    fired = False
    for i in range(n):
        if ef[i] is None or es[i] is None or a[i] is None:
            continue
        b = bars[i]
        col = 1 if ef[i] > es[i] else -1
        colour[i] = col
        gap_now = abs(ef[i] - es[i])
        gap[i] = gap_now
        if col != prev_col:  # تقاطع رنگی: پای جدید، همه‌چیز از صفر
            leg += 1
            bars_since = 0
            gap_peak = 0.0
            leg_armed = False
            leg_traded = False
            touches = 0
            fired = False
        prev_col = col
        bars_since += 1
        gap_peak = max(gap_peak, gap_now)
        leg_of[i] = leg
        from_cross[i] = bars_since

        # ---- مسلح‌شدن پای رنگی: میانگینِ فاصلهٔ دو خط باید از یک عدد رد شود
        #      ("بعد از هر تقاطع وقتی این فاصله زیاد شد و از یک عددی بیشتر شد، معامله را شروع کن")
        arm_thr = max(o.gap_abs if o.gap_abs > 0 else 0.0, o.gap_atr * a[i] if o.gap_atr > 0 else 0.0)
        floor_thr = max(o.min_gap_abs if o.min_gap_abs > 0 else 0.0, o.min_gap_atr * a[i] if o.min_gap_atr > 0 else 0.0)
        arm_thr_at[i] = round(arm_thr, 5)
        floor_at[i] = round(floor_thr, 5)
        gap_meas = gap_smooth[i] if gap_smooth[i] is not None else gap_now
        # «آن عدد» روی خودِ فاصلهٔ لحظه‌ای سنجیده می‌شود (همان چیزی که روی نمودار دیده می‌شود)
        if not leg_armed and (gap_now >= arm_thr or gap_meas >= arm_thr):
            leg_armed = True
        armed[i] = leg_armed
        # میانگین فاصله باید در حال زیاد شدن باشد (نه جمع‌شدن خط‌ها)
        gap_up = True
        if o.gap_above_avg and o.gap_avg_bars > 1 and gap_smooth[i] is not None:
            # قاعدهٔ کاربر: «وقتی فاصلهٔ دو خط نسبت به میانگینش زیاد شد» ⇒ فاصلهٔ لحظه‌ای > میانگین
            gap_up = gap_now > gap_smooth[i]
        elif o.gap_rising and o.gap_avg_bars > 1:
            back = i - o.gap_avg_bars
            gap_up = back >= 0 and gap_smooth[back] is not None and gap_meas > gap_smooth[back]

        # ---- درهم‌تنیدگی (تصویر ۲، ردیف سوم): فاصلهٔ ناچیز یا تقاطع‌های پشت‌سرهم ⇒ معامله نکن
        crosses = 0
        for j in range(max(1, i - o.tangle_lookback + 1), i + 1):
            pf, ps = ef[j - 1], es[j - 1]
            cf, cs = ef[j], es[j]
            if None not in (pf, ps, cf, cs) and (cf - cs) * (pf - ps) < 0:
                crosses += 1
        tangled = gap_now < o.tangle_atr * a[i] or crosses >= 2
        if o.min_gap_atr > 0 and gap_now < o.min_gap_atr * a[i]:
            tangled = True
        if o.widen_bars > 0 and i - o.widen_bars >= 0 and ef[i - o.widen_bars] is not None and es[i - o.widen_bars] is not None:
            gap_then = abs(ef[i - o.widen_bars] - es[i - o.widen_bars])
            if gap_now - gap_then < o.widen_atr * a[i]:
                tangled = True  # فاصله در حال باز شدن نیست: معامله نکن
        if o.cross_lookback > 0:
            for j in range(max(1, i - o.cross_lookback + 1), i + 1):
                pf, ps = ef[j - 1], es[j - 1]
                cf, cs = ef[j], es[j]
                if None not in (pf, ps, cf, cs) and (cf - cs) * (pf - ps) < 0:
                    tangled = True  # تقاطع در بازهٔ اخیر: معامله نکن
                    break
        if o.retreat_frac > 0 and gap_now < o.retreat_frac * gap_peak:
            tangled = True  # فاصله از اوج پای برگشته (خط‌ها جمع شده‌اند): صبر کن
        # ---- فیلتر H1 (F1): فقط هم‌جهت با کندل‌های بستهٔ H1
        # ---- فیلتر «MA1»: معامله فقط هم‌جهت با شیب خط MA1 (تیک)
        ma1_block = ""
        if o.ma1_filter:
            if ma1v[i] != col:
                tangled = True
                ma1_block = "ma1_counter" if ma1v[i] != 0 else "ma1_neutral"
        h1_block = ""
        if o.h1_filter:
            if o.h1_mode == "counter":
                # F1 اعتبارسنجی‌شدهٔ پروژه: فقط وقتی H1 هم‌جهت است ورود ممنوع (خنثی مجاز است)
                if h1_dir[i] == col:
                    tangled = True
                    h1_block = "h1_counter"
            else:
                # هم‌جهتی سخت‌گیرانه (درخواست کاربر): خنثی هم ورود ممنوع
                if h1_dir[i] != col:
                    tangled = True
                    h1_block = "h1_counter" if h1_dir[i] != 0 else "h1_neutral"
        tangled_at[i] = tangled

        if o.entry_mode == "widen":
            # نسخهٔ قدیمی برای مقایسه: فقط باز شدن فاصله، بدون شرط پولبک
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
            # قانون تصاویر: کندل در جهت رنگ بالای/زیر هر دو خط بسته می‌شود؛
            # اگر require_pullback روشن باشد، باید قبلاً به خط هم برگشته باشد (لمس خط قرمز/آبی)
            touch = es[i] if o.touch_mode == "slow" else ef[i]
            touch_long[i] = b.low <= touch     # کندل به خط ورود برگشته (پولبک واقعی)
            touch_short[i] = b.high >= touch
            close_long = (col > 0 and b.close > ef[i] and b.close > es[i] and b.close > b.open)
            close_short = (col < 0 and b.close < ef[i] and b.close < es[i] and b.close < b.open)
            if o.require_pullback:
                long_pb = close_long and b.low <= touch
                short_pb = close_short and b.high >= touch
            else:
                long_pb = close_long
                short_pb = close_short
            gate = True
            if o.entry_mode == "gap_pullback":
                # تا فاصله از آستانه رد نشود پای رنگی مسلح نیست؛ و در هر پای فقط یک معامله
                gate = leg_armed and not (o.one_per_leg and leg_traded)
                if not leg_armed:
                    long_pb = short_pb = False  # پولبک قبل از باز شدن فاصله شمرده نمی‌شود
                if arm_thr > 0 and gap_now < arm_thr:
                    # «آن عدد» روی خودِ کندل ورود هم سنجیده می‌شود؛ وگرنه پای رنگی که یک بار مسلح شده
                    # تا آخر پای ورود می‌داد، حتی وقتی فاصله دوباره کم شده بود ⇒ تغییر آستانه بی‌اثر می‌شد.
                    gate = False
                    long_pb = short_pb = False
                if not gap_up:
                    gate = False  # میانگین فاصله در حال زیاد شدن نیست: ورود نکن
                if floor_thr > 0 and gap_now < floor_thr:
                    gate = False  # فاصلهٔ لحظه‌ای زیر کف عددی است: خط‌ها دوباره به هم چسبیده‌اند
                    long_pb = short_pb = False
                entry_cut = False       # R49: این فیلتر حذف شد (نگاه به آینده داشت — پایین توضیح داده شده)
                if o.clear_bars > 0:
                    # «کندل‌ها خط‌ها را قطع نکنند»: چند کندل پشت‌سرهم کامل بالای خط آبی (خرید) یا زیر آن (فروش)
                    # فقط از کندل‌های **بستهٔ** تا i استفاده می‌شود؛ هیچ داده‌ای از کندل ورود خوانده نمی‌شود.
                    if col > 0 and clear_run(i, True) < o.clear_bars:
                        long_pb = False
                    if col < 0 and clear_run(i, False) < o.clear_bars:
                        short_pb = False
                # «کندل ورود نباید از خط‌ها دور باشد»: فاصلهٔ بسته‌شدن از EMA10 سقف دارد
                dist_lim = max(o.max_dist_abs if o.max_dist_abs > 0 else 0.0,
                               o.max_dist_atr * a[i] if o.max_dist_atr > 0 else 0.0)
                too_far = dist_lim > 0 and abs(b.close - ef[i]) > dist_lim
                # سقف فاصله باید روی «قیمت واقعیِ ورود» (بازِ کندل بعد) هم سنجیده شود؛
                # وگرنه کندل سیگنال نزدیک خط است ولی معامله چند دلار دورتر باز می‌شود.
                far_entry = (
                    dist_lim > 0 and i + 1 < n and abs(bars[i + 1].open - ef[i]) > dist_lim
                )
                if too_far or far_entry:
                    long_pb = short_pb = False
                # دلیل نبودِ ورود در این کندل (برای بازبینی روی نمودار)
                if ma1_block:
                    block[i] = ma1_block
                elif h1_block:
                    block[i] = h1_block
                elif not leg_armed:
                    block[i] = "not_armed"
                elif arm_thr > 0 and gap_now < arm_thr:
                    block[i] = "gap_below_thr"
                elif not gap_up:
                    block[i] = "gap_falling"
                elif floor_thr > 0 and gap_now < floor_thr:
                    block[i] = "gap_small"
                elif tangled:
                    block[i] = "tangled"
                elif o.one_per_leg and leg_traded:
                    block[i] = "leg_done"
                elif clear_run(i, col > 0) < o.clear_bars and o.clear_bars > 0:
                    block[i] = "cut_lines"
                elif entry_cut:
                    block[i] = "entry_cut_removed"
                elif too_far:
                    block[i] = "far_from_line"
                elif far_entry:
                    block[i] = "entry_far_from_line"
                elif not (long_pb or short_pb):
                    block[i] = "no_pullback" if o.require_pullback else "no_close"
                else:
                    block[i] = "signal"
            if long_pb or short_pb:
                touches += 1
            if long_pb and touches >= need and gate and not tangled:
                sig[i] = 1
                leg_traded = True
            elif short_pb and touches >= need and gate and not tangled:
                sig[i] = -1
                leg_traded = True
        # ---- شرط‌های خروج: اولین قاعده‌ای که در این کندل برقرار شود، دلیل خروج همان معامله است
        if col != 0:
            rx_long[i] = exit_reason(modes, 1, col, ef[i], es[i], b.close, a1, a2, i,
                                     tg1, tg2, tm1, tm2, ef, es, te,
                                     atr=a[i], colour_min_atr=o.colour_min_atr, brake=brk)
            rx_short[i] = exit_reason(modes, -1, col, ef[i], es[i], b.close, a1, a2, i,
                                      tg1, tg2, tm1, tm2, ef, es, te,
                                      atr=a[i], colour_min_atr=o.colour_min_atr, brake=brk)
        ex_long[i] = bool(rx_long[i])
        ex_short[i] = bool(rx_short[i])

    trades: list[dict[str, Any]] = []
    open_signal: int | None = None   # سیگنالی که معامله‌اش تا آخر داده بسته نشد
    lock_leg = -1                    # پای رنگیِ قفل‌شده (بعد از خروج زودهنگام در ادامهٔ روند)
    lock_side = 0
    lock_exit = -1
    fresh_pb = False                 # بعد از آن خروج، پولبک تازه رخ داده؟
    wait = max(0, o.reentry_wait_bars)
    i = 0
    while i < n - 1:
        # ---- به‌روزرسانی قفل ورود مجدد روی همین کندل
        if lock_exit >= 0:
            if leg_of[i] != lock_leg or colour[i] == -lock_side:
                lock_exit, fresh_pb = -1, False           # پای رنگی عوض شد یا رنگ برگشت ⇒ قفل باز
            elif i > lock_exit and ((lock_side > 0 and touch_long[i]) or (lock_side < 0 and touch_short[i])):
                fresh_pb = True                           # پولبک تازه به خط ورود ⇒ ستاپ جدید
        side = sig[i]
        if side == 0 or a[i] is None:
            i += 1
            continue
        if o.reentry_lock and lock_exit >= 0 and side == lock_side \
                and (not fresh_pb or i - lock_exit < wait):
            # همان روند ادامه دارد و هنوز ستاپ تازه نداشته‌ایم ⇒ ورود نکن (باگ قبلی: زنجیرهٔ ورود فوری)
            block[i] = "reentry_lock"
            i += 1
            continue
        ent = i + 1
        if o.block_rollover and _in_rollover(bars[ent].ts):
            i += 1
            continue
        if o.fri_flat_hour >= 0 and _in_fri_flat(bars[ent].ts, o.fri_flat_hour):
            block[i] = "fri_flat"   # WEEKEND_FLATTEN: در پنجرهٔ بستن جمعه ورود نمی‌کنیم
            i += 1
            continue
        t = _simulate(bars, a[i], side, ent, o, ex_long, ex_short, rx_long, rx_short,
                      use_stop=("stop" in modes), use_target=("target" in modes),
                      ticks=ticks if o.tick_exits else None)
        if t is None:
            open_signal = i   # معامله تا آخر داده باز مانده
            break
        t["signal_index"] = i
        t["signal_ts"] = bars[i].ts
        t["colour_at_signal"] = colour[i]
        t["gap_at_signal"] = round(gap[i] or 0.0, 5)
        t["gap_smooth_signal"] = round(gap_smooth[i] or 0.0, 5) if gap_smooth[i] is not None else None
        t["gap_atr_at_signal"] = round((gap[i] or 0.0) / a[i], 3) if a[i] else None
        t["dist_at_signal"] = round(abs(bars[i].close - ef[i]), 3) if ef[i] is not None else None
        # فاصلهٔ واقعیِ قیمت ورود از خط قرمز (همان چیزی که روی نمودار دیده می‌شود)
        _d_ent = abs(t["entry"] - ef[i]) if ef[i] is not None else None
        t["h1_dir"] = h1_dir[i]
        t["ma1_dir"] = ma1v[i]
        t["h1_mode"] = o.h1_mode if o.h1_filter else None
        t["dist_at_entry"] = round(_d_ent, 3) if _d_ent is not None else None
        t["dist_atr_at_entry"] = round(_d_ent / a[i], 3) if (_d_ent is not None and a[i]) else None
        t["bars_from_cross"] = from_cross[i]
        t["clear_bars_at_signal"] = clear_run(i, side > 0)
        t["clear_bars_at_entry"] = clear_run(ent, side > 0)
        t["leg"] = leg_of[i]
        t["lot"] = o.lot                      # R44: لات هر معامله (برای جدول‌ها و «زوج دم»)
        t["usd_per_unit"] = o.usd_per_price_unit
        t["reentry_locked"] = False
        trades.append(t)
        # قفل: خروج زودهنگام + رنگِ هم‌جهت (شرایط ادامهٔ معامله برقرار) ⇒ ورود مجدد ممنوع تا ستاپ تازه
        if o.reentry_lock and t["reason"] in early_exits \
                and colour[t["exit_index"]] == (1 if side > 0 else -1):
            lock_leg, lock_side, lock_exit, fresh_pb = leg_of[t["exit_index"]], side, t["exit_index"], False
            t["reentry_locked"] = True
        else:
            lock_leg, lock_side, lock_exit, fresh_pb = -1, 0, -1, False
        i = t["exit_index"]

    # سیگنال‌هایی که به معامله تبدیل نشدند و دلیلشان (برای بازبینی نقطه‌به‌نقطه)
    used = {t["signal_index"] for t in trades}
    in_trade: dict[int, int] = {}
    for k, t in enumerate(trades):
        for j in range(t["entry_index"], t["exit_index"] + 1):
            in_trade.setdefault(j, k)
    skipped: list[dict[str, Any]] = []
    for k in range(n):
        if not sig[k] or k in used:
            continue
        if k in in_trade or (open_signal is not None and k > open_signal):
            why = "trade_open"
        elif tangled_at[k]:
            why = "tangled"
        else:
            why = block[k] or "no_entry"
        skipped.append({"index": k, "ts": bars[k].ts,
                        "side": "long" if sig[k] > 0 else "short", "why": why,
                        "open_trade": in_trade.get(k)})

    return {
        "trades": trades,
        "open_signal": open_signal,          # معاملهٔ بازِ پایان داده (در هیچ جمعی نیست)
        "skipped_signals": skipped,
        "ema_fast": ef,
        "ema_slow": es,
        "atr": a,
        "colour": colour,
        "signals": sig,
        "gap": gap,
        "gap_smooth": gap_smooth,
        "armed": armed,
        "leg": leg_of,
        "bars_from_cross": from_cross,
        "tangled": tangled_at,
        "block": block,
        "exit_long": rx_long,
        "exit_short": rx_short,
        "arm_thr": arm_thr_at,
        "floor": floor_at,
        "h1_dir": h1_dir,
        "ma1_dir": ma1v,
        "brake": brk if brk is not None else [0] * n,
    }


_TICK_CACHE: dict[tuple[int, int], tuple[list[float], list[float], list[float]]] = {}


def _tick_arrays(ticks: Sequence[Tick]) -> tuple[list[float], list[float], list[float]]:
    """(ts, bid, ask) به‌صورت لیست برای حلقهٔ تیک؛ یک‌بار برای هر مجموعهٔ تیک ساخته می‌شود."""
    key = (id(ticks), len(ticks), _ticks_fingerprint(ticks))
    got = _TICK_CACHE.get(key)
    if got is None:
        if len(_TICK_CACHE) >= CACHE_LIMIT:
            _TICK_CACHE.clear()
        got = ([t.ts for t in ticks], [t.bid for t in ticks], [t.ask for t in ticks])
        _TICK_CACHE[key] = got
    return got


def _simulate(bars: Sequence[Bar], risk_atr: float, side: int, ent: int, o: ScalpOpts,
              ex_long: list[bool], ex_short: list[bool],
              rx_long: Sequence[str] | None = None, rx_short: Sequence[str] | None = None,
              use_stop: bool = True, use_target: bool = True,
              ticks: Sequence[Tick] | None = None) -> dict[str, Any] | None:
    n = len(bars)
    eb = bars[ent]
    sp_e = eb.spread if o.spread_mode == "measured" else o.flat_spread
    raw = eb.open
    # خرید با ask، فروش با bid
    entry = raw + sp_e if side > 0 else raw
    risk = o.sl_abs if o.sl_abs > 0 else o.sl_atr * risk_atr
    sl = entry - risk if side > 0 else entry + risk
    tp = entry + o.rr * risk if side > 0 else entry - o.rr * risk
    # «حد ضرر شناور» (BASKET_FLOAT_STOP کامیت مرجع): بر حسب R و/یا دلار؛ هر کدام کوچک‌تر بود
    fstop_dist = 0.0
    if o.fstop_r > 0:
        fstop_dist = o.fstop_r * risk
    if o.fstop_usd > 0:
        d_usd = o.fstop_usd / (o.usd_per_price_unit if o.usd_per_price_unit > 0 else 1.0)
        fstop_dist = min(fstop_dist, d_usd) if fstop_dist > 0 else d_usd
    fs = entry - fstop_dist if side > 0 else entry + fstop_dist
    # «سقف زمان» (TIME_CAP_48H کامیت مرجع) بر حسب کندل همین تایم‌فریم
    hold_cap_bars = 0
    if o.max_hold_min > 0:
        hold_cap_bars = max(1, int(-(-o.max_hold_min * 60 // o.seconds)))
    # «حد سود دلاری»: ۱$ … ۱۰$ (درخواست کاربر). سود باز به دلار = حرکت قیمت × ارزش هر واحد
    usd_pt = o.usd_per_price_unit if o.usd_per_price_unit > 0 else 1.0
    tp_usd_dist = (o.tp_usd / usd_pt) if o.tp_usd > 0 else 0.0
    tpu = entry + tp_usd_dist if side > 0 else entry - tp_usd_dist
    # هزینهٔ رفت‌وبرگشت به دلار: اسپرد همان لحظه + کمیسیون. اسپرد در قیمتِ ورود/خروج
    # خودش حساب شده است؛ `comm` فقط کمیسیون است تا هدف «خالص» بی‌کم‌وکاست همان چیزی باشد
    # که به حساب می‌نشیند.
    comm = o.commission_usd if o.commission_usd > 0 else 0.0
    # هدف سود خالص: حرکت لازم = هدف + کمیسیون (اسپرد از قبل در دو طرف معامله است)
    tp_net_dist = ((o.tp_net_usd + comm) / usd_pt) if o.tp_net_usd > 0 else 0.0
    tpn = entry + tp_net_dist if side > 0 else entry - tp_net_dist
    # هدف حرکت خام: حرکتِ **دیده‌شده روی چارت** از قیمت bidِ لحظهٔ ورود سنجیده می‌شود
    # (خرید با ask وارد می‌شود، پس bidِ ورود = entry − اسپرد). نتیجه: سود خالص = حرکت − اسپرد.
    tp_move_dist = (o.tp_move_usd / usd_pt) if o.tp_move_usd > 0 else 0.0
    entry_bid0 = entry - sp_e if side > 0 else entry
    tpm = entry_bid0 + tp_move_dist if side > 0 else entry_bid0 - tp_move_dist
    # «نردبان پله‌ای سود»: سود به پله‌های `step` دلاری تقسیم می‌شود؛ وقتی سود به پلهٔ k رسید،
    # افتِ «میانگین سود» به (k−۱)×گام ⇒ خروج (سود را پله‌پله نگه می‌دارد)
    ladder_step = o.tp_ladder_step if o.tp_ladder_step > 0 else 0.0
    ladder_n = max(1, o.tp_ladder_avg_bars)
    # «خروج روی تیک ثانیه»: مسیر واقعی قیمت داخل هر کندل (هر تیک ≈ یک ثانیه) به‌جای
    # فقط سقف/کف و بستهٔ کندل. با روشن بودن این گزینه اولویت لمس‌ها با ترتیب واقعی تیک‌ها
    # حل می‌شود (قبلاً «حد ضرر اول» بود، حتی اگر هدف ثانیه‌ها جلوتر خورده بود)، پر شدن سفارش
    # در همان تیک با اسپرد همان تیک است، و نردبان سود هر ثانیه نمونه می‌گیرد.
    tt = tb = ta = None
    if ticks is not None and len(ticks) > 0:
        tt, tb, ta = _tick_arrays(ticks)
    ladder_win = max(1, ladder_n * (o.seconds if tt is not None else 1))
    measured = o.spread_mode == "measured"
    close_profits: list[float] = []
    peak_usd = 0.0
    mfe = mae = 0.0
    exit_bid: float | None = None
    exit_sp: float | None = None
    exit_idx = ent
    reason = ""
    j = ent
    while j < n:
        b = bars[j]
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
        mfe, mae = max(mfe, fav), max(mae, adv)   # سقف/کف کندل خودش از همین تیک‌هاست
        if tt is None:
            # ---------------- مسیر کندلی (رفتار قبلی، بدون تغییر)
            _fri_hit = o.fri_flat_hour >= 0 and _in_fri_flat(b.ts, o.fri_flat_hour)
            if _fri_hit and not o.fri_flat_after_stop:
                # WEEKEND_FLATTEN: بستن اجباری در پنجرهٔ جمعه (ترتیب قدیمی: قبل از حد ضرر)
                exit_bid, reason, exit_idx = b.close, "fri_flat", j
                break
            if use_stop and hit_sl:  # حد ضرر اول وقتی هر دو در یک کندل
                exit_bid, reason, exit_idx = sl_b, "stop", j
                break
            if fstop_dist > 0:
                fs_b = fs if side > 0 else fs - b.spread
                hit_fs = (b.low <= fs_b) if side > 0 else (b.high >= fs_b)
                if hit_fs:
                    exit_bid, reason, exit_idx = fs_b, "float_stop", j
                    break
            if tp_net_dist > 0:
                tpn_b = tpn if side > 0 else tpn - b.spread
                hit_tpn = (b.high >= tpn_b) if side > 0 else (b.low <= tpn_b)
                if hit_tpn:   # هدف خالص (پس از اسپرد و کمیسیون)
                    exit_bid, reason, exit_idx = tpn_b, "tp_net", j
                    break
            if tp_move_dist > 0:
                hit_tpm = (b.high >= tpm) if side > 0 else (b.low <= tpm)
                if hit_tpm:   # هدف حرکت خام (اسپرد از سود آن کم می‌شود)
                    exit_bid, reason, exit_idx = tpm, "tp_move", j
                    break
            if tp_usd_dist > 0:
                tpu_b = tpu if side > 0 else tpu - b.spread
                hit_tpu = (b.high >= tpu_b) if side > 0 else (b.low <= tpu_b)
                if hit_tpu:   # هدف دلاری دقیقاً روی همان سطح بسته می‌شود
                    exit_bid, reason, exit_idx = tpu_b, "target_usd", j
                    break
            if use_target and hit_tp:
                exit_bid, reason, exit_idx = tp_b, "target", j
                break
            if ladder_step:
                # سود «خالص» هر لحظه: برای فروش، اسپرد بستن (خرید به ask) کم می‌شود
                prof_now = (fav if side > 0 else fav - b.spread) * usd_pt
                peak_usd = max(peak_usd, prof_now)
                close_profits.append((side * (b.close - entry) - (0.0 if side > 0 else b.spread)) * usd_pt)
                if len(close_profits) > ladder_win:
                    del close_profits[0]
                steps_done = int(peak_usd // ladder_step)
                if steps_done >= 1:
                    avg_profit = sum(close_profits) / len(close_profits)
                    if avg_profit <= (steps_done - 1) * ladder_step:
                        exit_bid, reason, exit_idx = b.close, "profit_ladder", j
                        break
            if _fri_hit:
                # R49: حد ضرر/هدف اول بررسی شد؛ اگر هیچ‌کدام نبود، فرار جمعه در پایان کندل
                exit_bid, reason, exit_idx = b.close, "fri_flat", j
                break
        else:
            # ---------------- مسیر تیک ثانیه (به ترتیب زمان داخل همین کندل)
            k0 = bisect_left(tt, b.ts)
            k1 = bisect_left(tt, b.ts + o.seconds)
            if side > 0:
                for k in range(k0, k1):
                    bid_k = tb[k]
                    sp_k = (ta[k] - bid_k) if measured else o.flat_spread
                    if bid_k > entry:
                        if bid_k - entry > mfe:
                            mfe = bid_k - entry
                    elif entry - bid_k > mae:
                        mae = entry - bid_k
                    _fri_k = o.fri_flat_hour >= 0 and _in_fri_flat(tt[k], o.fri_flat_hour)
                    if _fri_k and not o.fri_flat_after_stop:
                        exit_bid, exit_sp, reason, exit_idx = bid_k, sp_k, "fri_flat", j
                        break
                    if use_stop and bid_k <= sl:
                        exit_bid, exit_sp, reason, exit_idx = sl, sp_k, "stop", j
                        break
                    if fstop_dist > 0 and bid_k <= fs:
                        exit_bid, exit_sp, reason, exit_idx = fs, sp_k, "float_stop", j
                        break
                    if tp_net_dist > 0 and bid_k >= tpn:
                        exit_bid, exit_sp, reason, exit_idx = tpn, sp_k, "tp_net", j
                        break
                    if tp_move_dist > 0 and bid_k >= tpm:
                        exit_bid, exit_sp, reason, exit_idx = tpm, sp_k, "tp_move", j
                        break
                    if tp_usd_dist > 0 and bid_k >= tpu:
                        exit_bid, exit_sp, reason, exit_idx = tpu, sp_k, "target_usd", j
                        break
                    if use_target and bid_k >= tp:
                        exit_bid, exit_sp, reason, exit_idx = tp, sp_k, "target", j
                        break
                    if ladder_step:
                        prof_now = (bid_k - entry) * usd_pt   # خرید: ورود ask، خروج bid ⇒ اسپرد داخل عدد است
                        if prof_now > peak_usd:
                            peak_usd = prof_now
                        close_profits.append(prof_now)
                        if len(close_profits) > ladder_win:
                            del close_profits[0]
                        steps_done = int(peak_usd // ladder_step)
                        if steps_done >= 1 and \
                                sum(close_profits) / len(close_profits) <= (steps_done - 1) * ladder_step:
                            exit_bid, exit_sp, reason, exit_idx = bid_k, sp_k, "profit_ladder", j
                            break
                    if _fri_k:
                        # R49: حد ضرر/هدف اول؛ اگر هیچ‌کدام نبود، فرار جمعه
                        exit_bid, exit_sp, reason, exit_idx = bid_k, sp_k, "fri_flat", j
                        break
            else:
                for k in range(k0, k1):
                    bid_k = tb[k]
                    sp_k = (ta[k] - bid_k) if measured else o.flat_spread
                    if bid_k < entry:
                        if entry - bid_k > mfe:
                            mfe = entry - bid_k
                    elif bid_k - entry > mae:
                        mae = bid_k - entry
                    _fri_k2 = o.fri_flat_hour >= 0 and _in_fri_flat(tt[k], o.fri_flat_hour)
                    if _fri_k2 and not o.fri_flat_after_stop:
                        exit_bid, exit_sp, reason, exit_idx = bid_k, sp_k, "fri_flat", j
                        break
                    if use_stop and bid_k >= sl - sp_k:
                        exit_bid, exit_sp, reason, exit_idx = sl - sp_k, sp_k, "stop", j
                        break
                    if fstop_dist > 0 and bid_k >= fs - sp_k:
                        exit_bid, exit_sp, reason, exit_idx = fs - sp_k, sp_k, "float_stop", j
                        break
                    if tp_net_dist > 0 and bid_k <= tpn - sp_k:
                        exit_bid, exit_sp, reason, exit_idx = tpn - sp_k, sp_k, "tp_net", j
                        break
                    if tp_move_dist > 0 and bid_k <= tpm:
                        exit_bid, exit_sp, reason, exit_idx = tpm, sp_k, "tp_move", j
                        break
                    if tp_usd_dist > 0 and bid_k <= tpu - sp_k:
                        exit_bid, exit_sp, reason, exit_idx = tpu - sp_k, sp_k, "target_usd", j
                        break
                    if use_target and bid_k <= tp - sp_k:
                        exit_bid, exit_sp, reason, exit_idx = tp - sp_k, sp_k, "target", j
                        break
                    if ladder_step:
                        # فروش: بستن با ask ⇒ سود خالص = حرکت − اسپرد همان تیک
                        prof_now = (entry - bid_k - sp_k) * usd_pt
                        if prof_now > peak_usd:
                            peak_usd = prof_now
                        close_profits.append(prof_now)
                        if len(close_profits) > ladder_win:
                            del close_profits[0]
                        steps_done = int(peak_usd // ladder_step)
                        if steps_done >= 1 and \
                                sum(close_profits) / len(close_profits) <= (steps_done - 1) * ladder_step:
                            exit_bid, exit_sp, reason, exit_idx = bid_k, sp_k, "profit_ladder", j
                            break
                    if _fri_k2:
                        exit_bid, exit_sp, reason, exit_idx = bid_k, sp_k, "fri_flat", j
                        break
            if exit_bid is not None:
                break
        if (side > 0 and ex_long[j]) or (side < 0 and ex_short[j]):
            # خروج در همان کندلی که قاعده در آن برقرار شده (بستهٔ همان کندل)، نه کندل بعد:
            # وگرنه علامتِ خروج یک کندل بعد از تقاطع/برگشتی می‌افتد که در نمودار دیده می‌شود.
            why = (rx_long[j] if side > 0 else rx_short[j]) if (rx_long if side > 0 else rx_short) else ""
            why = why or "rule_exit"
            if why == "brake_exit" and (j - ent) < max(0, o.brake_min_bars):
                j += 1
                continue   # ترمز قبل از «باز شدن» معامله اعمال نمی‌شود
            exit_bid = b.close
            reason = why
            exit_idx = j
            break
        if hold_cap_bars and j - ent >= hold_cap_bars:
            # TIME_CAP: بعد از سقف زمان با بستهٔ همین کندل بسته می‌شود
            exit_bid, reason, exit_idx = b.close, "time_cap", j
            break
        j += 1
    if exit_bid is None:
        return None
    x_sp = bars[exit_idx].spread if o.spread_mode == "measured" else o.flat_spread
    if exit_sp is not None:
        x_sp = exit_sp   # در حالت تیک، اسپرد همان تیکِ خروج
    exit_px = exit_bid if side > 0 else exit_bid + x_sp  # بستن خرید با bid، بستن فروش با ask
    pts = (exit_px - entry) if side > 0 else (entry - exit_px)
    r = pts / risk if risk > 0 else 0.0
    # اپ همین امتیازِ نمایش‌داده‌شده (گرد به ۵ رقم) را در جمع کل ضرب می‌کند.
    # مقدار حسابداری بدون گردِ دلاری هم در ردیف نگه داشته می‌شود تا headline،
    # ماه/روز و نمودار همه از یک مقدار، نه از حاصل گردِ رد به رد، بسازند.
    points = round(pts, 5)
    accounting_usd = points * usd_pt - comm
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
        "points": points,
        "accounting_usd": accounting_usd,
        "r": round(r, 4),
        "bars": exit_idx - ent,
        "mfe": round(mfe, 5),
        "mfe_net": round(mfe - (0.0 if side > 0 else x_sp), 5),
        "mae": round(mae, 5),
        # هزینهٔ واقعیِ رفت‌وبرگشت این معامله: اسپرد (ورود برای خرید، خروج برای فروش) + کمیسیون
        "spread_paid": round(sp_e if side > 0 else x_sp, 5),
        "cost_usd": round((sp_e if side > 0 else x_sp) * usd_pt + comm, 2),
        "net_usd": round(accounting_usd, 2),
        "spread": round(sp_e, 5),
        "hour_utc": datetime.fromtimestamp(eb.ts, tz=timezone.utc).hour,
    }


# ---------------------------------------------------------------- reports


def _num(value: Any) -> float | None:
    """عددِ قابل استفاده در آمار؛ null/رشتهٔ خالی را صفرِ واقعی حساب نمی‌کند."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_closed_trade(trade: dict[str, Any]) -> bool:
    """معاملهٔ باز یا مارک‌به‌بازِ پایان داده را از آمار بسته‌شده‌ها بیرون نگه می‌دارد.

    ردیف‌های قدیمی تست/کتابخانه ممکن است `exit_ts` نداشته باشند؛ فقط وقتی صریحاً باز
    علامت خورده‌اند یا زمان خروج ندارندِ صریح، حذف می‌شوند.
    """
    if trade.get("open") is True or trade.get("open") == 1 or trade.get("reason") == "open_end":
        return False
    if "exit_ts" in trade:
        exit_ts = _num(trade.get("exit_ts"))
        if exit_ts is None or exit_ts <= 0:
            return False
    return True


def trade_net_usd(trade: dict[str, Any], ppu: float = 1.0) -> float:
    """یک منبع واحد برای سود/زیان دلاریِ هر ردیف.

    موتور تکی `net_usd` را بعد از کمیسیون می‌دهد؛ لگ‌های زوج `usd` را می‌دهند.
    فقط برای ردیف‌های قدیمی/تستی که هیچ‌کدام را ندارند از `points × PPU` استفاده می‌شود.
    این تابع از ضرب دوبارهٔ امتیاز در لاتِ فرم جلوگیری می‌کند و برای لات‌های متفاوت زوج
    هم همان عددی را می‌دهد که خودِ معامله ثبت کرده است.
    """
    # accounting_usd نگه‌دارندهٔ مقدار دقیق پیش از گرد کردن برای نمایش است.
    # بنابراین جمع ردیف‌ها با مجموع امتیاز × PPU و با headline یکی می‌شود.
    for key in ("accounting_usd", "net_usd", "usd"):
        value = _num(trade.get(key))
        if value is not None:
            return value
    points = _num(trade.get("points")) or 0.0
    unit = _num(trade.get("usd_per_unit"))
    if unit is None or unit <= 0:
        unit = ppu if ppu and ppu > 0 else 1.0
    return points * unit


def _drawdown(values: Sequence[float]) -> float:
    peak = cumulative = result = 0.0
    for value in values:
        cumulative += value
        peak = max(peak, cumulative)
        result = max(result, peak - cumulative)
    return result


def summarize(trades: Sequence[dict[str, Any]], ppu: float = 1.0) -> dict[str, Any]:
    """آمارِ *معاملات بسته‌شده*؛ هم امتیاز و هم دلار با همان ردیف‌ها محاسبه می‌شود.

    فیلدهای قدیمی `net_points`/`gross_profit`/... برای نمودار و سازگاری API حفظ شده‌اند،
    ولی `net_usd` و فیلدهای دلاریِ جدید منبع نمایش مالی هستند. برد/باخت و PF نیز با
    سود خالص دلاری سنجیده می‌شوند؛ معاملهٔ صفر (سربه‌سر) باخت نیست.
    """
    rows = [t for t in trades if is_closed_trade(t)]
    # ترتیب همین فهرست معاملاتِ اپ ملاک افت است. مرتب‌کردن دوباره با exit_ts
    # در زوج‌های هم‌پوشان افت را عوض می‌کند و با عدد مرجع اپ نمی‌خواند.
    ordered = rows
    pts = [_num(t.get("points")) or 0.0 for t in ordered]
    usd = [trade_net_usd(t, ppu) for t in ordered]
    point_wins = [p for p in pts if p > 0]
    point_losses = [p for p in pts if p < 0]
    wins = [p for p in usd if p > 0]
    losses = [p for p in usd if p < 0]
    gp, gl = sum(wins), -sum(losses)
    point_gp, point_gl = sum(point_wins), -sum(point_losses)
    rs = [_num(t.get("r")) for t in ordered if _num(t.get("r")) is not None]
    bars = [_num(t.get("bars")) or 0.0 for t in ordered]
    return {
        "trades": len(ordered),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(ordered) - len(wins) - len(losses),
        "win_rate": round(len(wins) / len(ordered) * 100, 2) if ordered else 0.0,
        # فیلدهای امتیاز: فقط برای نمایش/سازگاری، نه برای جمع دلاری.
        "net_points": round(sum(pts), 4),
        "gross_profit": round(point_gp, 4),
        "gross_loss": round(point_gl, 4),
        "profit_factor_points": round(point_gp / point_gl, 3) if point_gl > 0 else None,
        "avg_points": round(sum(pts) / len(pts), 4) if pts else 0.0,
        "max_drawdown_points": round(_drawdown(pts), 4),
        # فیلدهای مالیِ canonical: همین‌ها باید در کارت/جدول/ماه/روز استفاده شوند.
        "net_usd": round(sum(usd), 2),
        "gross_profit_usd": round(gp, 2),
        "gross_loss_usd": round(gl, 2),
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,  # None = بدون باخت
        "avg_usd": round(sum(usd) / len(usd), 2) if usd else 0.0,
        "max_drawdown_usd": round(_drawdown(usd), 2),
        "avg_r": round(sum(rs) / len(rs), 4) if rs else 0.0,
        "r_n": len(rs),                       # چند معامله R واقعی دارند (بقیه لگ زوج‌اند)
        "avg_bars": round(sum(bars) / len(bars), 2) if bars else 0.0,
        "longs": sum(1 for t in ordered if t.get("side") in ("long", "buy")),
        "shorts": sum(1 for t in ordered if t.get("side") in ("short", "sell")),
    }


_GROUP_FIELDS = (
    "trades", "wins", "losses", "breakeven", "win_rate", "net_points", "net_usd",
    "gross_profit_usd", "gross_loss_usd", "avg_usd", "max_drawdown_usd",
    "profit_factor", "avg_r",
)


def _group(trades: Sequence[dict[str, Any]], key, ppu: float = 1.0) -> list[dict[str, Any]]:
    groups: dict[Any, list[dict[str, Any]]] = {}
    for t in trades:
        if is_closed_trade(t):
            groups.setdefault(key(t), []).append(t)
    rows = []
    for k in sorted(groups):
        s = summarize(groups[k], ppu=ppu)
        rows.append({"key": k, **{f: s[f] for f in _GROUP_FIELDS}})
    return rows


def by_hour(trades: Sequence[dict[str, Any]], ppu: float = 1.0) -> list[dict[str, Any]]:
    rows = _group(trades, lambda t: t["hour_utc"], ppu=ppu)
    have = {r["key"] for r in rows}
    empty = summarize([], ppu=ppu)
    for h in range(24):
        if h not in have:
            rows.append({"key": h, **{f: empty[f] for f in _GROUP_FIELDS}})
    return sorted(rows, key=lambda r: r["key"])


def by_reason(trades: Sequence[dict[str, Any]], ppu: float = 1.0) -> list[dict[str, Any]]:
    return _group(trades, lambda t: t["reason"], ppu=ppu)


def by_side(trades: Sequence[dict[str, Any]], ppu: float = 1.0) -> list[dict[str, Any]]:
    return _group(trades, lambda t: t["side"], ppu=ppu)


def build_report(trades: Sequence[dict[str, Any]], summary: dict[str, Any]) -> list[str]:
    """گزارش متنی از همان آمار بسته‌شده؛ بدون R و بدون تفکیک موتور/زوج."""
    lines = [f"آمار معاملات بسته‌شده — تعداد: {summary['trades']} (خرید {summary['longs']} · فروش {summary['shorts']})",
             f"برد: {summary['wins']} · باخت: {summary['losses']} · نرخ برد: {summary['win_rate']}٪"]
    if summary.get("breakeven"):
        lines[1] += f" · سربه‌سر: {summary['breakeven']}"
    if "net_usd" in summary:
        lines.append(f"خالص: {summary['net_usd']} دلار · {summary['net_points']} امتیاز · "
                     f"سود: {summary.get('gross_profit_usd', summary.get('gross_profit', 0))} · "
                     f"ضرر: {summary.get('gross_loss_usd', summary.get('gross_loss', 0))}")
        lines.append(f"ضریب سود (PF): {summary.get('profit_factor_usd', summary.get('profit_factor'))} · بیشترین افت: "
                     f"{summary.get('max_drawdown_usd', summary.get('max_drawdown_points', 0))} دلار")
    else:
        # سازگاری با خلاصه‌های قدیمی که فقط امتیاز دارند.
        lines.append(f"خالص: {summary['net_points']} امتیاز · سود: {summary['gross_profit']} · ضرر: {summary['gross_loss']}")
        lines.append(f"ضریب سود (PF): {summary['profit_factor']} · بیشترین افت: {summary['max_drawdown_points']} امتیاز")
    if not trades or not summary["trades"]:
        lines.append("هیچ معاملهٔ بسته‌ای با این تنظیمات پیدا نشد.")
    return lines


# ---------------------------------------------------------------- payload

def _modes_from(v: Any) -> tuple[str, ...]:
    """لیست شرط‌های خروج را از JSON (لیست یا رشتهٔ با کاما) می‌خواند."""
    if v is None:
        return ()
    if isinstance(v, str):
        parts = [x.strip() for x in v.split(",")]
    else:
        parts = [str(x).strip() for x in v]
    return tuple(x for x in parts if x)


def parse_opts(payload: dict[str, Any]) -> ScalpOpts:
    # SCALP_FORCE_JSON: تنظیم‌های اجباری برای یک اجرای جداگانه (مثلاً نسخهٔ تست روی پورت دیگر)؛ پنل را تغییر نمی‌دهد
    force = os.environ.get("SCALP_FORCE_JSON", "")
    if force:
        payload = {**payload, **json.loads(force)}
    def choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
        """رشتهٔ حالت‌دار: مقدار نامعتبر باید خطا بدهد، نه بی‌صدا به شاخهٔ دیگر بیفتد."""
        v = str(payload.get(name, default))
        if v not in allowed:
            raise ValueError(f"{name} must be one of {', '.join(allowed)}")
        return v

    def flag(name: str, default: bool) -> bool:
        """فلگ‌های بولی از JSON: رشتهٔ "false"/"0"/"no" نباید True شود (باگ bool(\"false\"))."""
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
        touch_mode=choice("touch_mode", d.touch_mode, ("slow", "fast")),
        pullbacks_needed=int(num("pullbacks_needed", d.pullbacks_needed, 1, 5)),
        tangle_atr=num("tangle_atr", d.tangle_atr, 0.0, 5.0),
        tangle_lookback=int(num("tangle_lookback", d.tangle_lookback, 2, 200)),
        sl_atr=num("sl_atr", d.sl_atr, 0.05, 50.0),
        sl_abs=num("sl_abs", d.sl_abs, 0.0, 200.0),
        rr=num("rr", d.rr, 0.1, 20.0),
        exit_mode=str(payload.get("exit_mode", d.exit_mode)),
        exit_modes=(None if "exit_modes" not in payload else _modes_from(payload.get("exit_modes"))),
        spread_mode=choice("spread_mode", d.spread_mode, ("measured", "flat")),
        flat_spread=num("flat_spread", d.flat_spread, 0.0, 50.0),
        block_rollover=flag("block_rollover", d.block_rollover),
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
        gap_abs=num("gap_abs", d.gap_abs, 0.0, 200.0),
        gap_atr=num("gap_atr", d.gap_atr, 0.0, 10.0),
        min_gap_abs=num("min_gap_abs", d.min_gap_abs, 0.0, 200.0),
        one_per_leg=flag("one_per_leg", d.one_per_leg),
        gap_avg_bars=int(num("gap_avg_bars", d.gap_avg_bars, 1, 200)),
        gap_rising=flag("gap_rising", d.gap_rising),
        clear_bars=int(num("clear_bars", d.clear_bars, 0, 50)),
        require_pullback=flag("require_pullback", d.require_pullback),
        gap_above_avg=flag("gap_above_avg", d.gap_above_avg),
        max_dist_abs=num("max_dist_abs", d.max_dist_abs, 0.0, 200.0),
        max_dist_atr=num("max_dist_atr", d.max_dist_atr, 0.0, 20.0),
        ma1_filter=flag("ma1_filter", d.ma1_filter),
        ma1_n=int(num("ma1_n", d.ma1_n, 2, 200_000)),
        ma1_slope_bars=int(num("ma1_slope_bars", d.ma1_slope_bars, 1, 100)),
        h1_filter=flag("h1_filter", d.h1_filter),
        h1_mode=choice("h1_mode", d.h1_mode, ("aligned", "counter", "off")),
        h1_ema=int(num("h1_ema", d.h1_ema, 2, 500)),
        h1_slope_bars=int(num("h1_slope_bars", d.h1_slope_bars, 1, 100)),
        # شرط‌های خروجِ کامیت مرجع
        fstop_r=num("fstop_r", d.fstop_r, 0.0, 20.0),
        fstop_usd=num("fstop_usd", d.fstop_usd, 0.0, 100_000.0),
        # «حجم لات» تعیین‌کنندهٔ ارزش هر واحد قیمت است: ۰.۰۱ لات XAU = ۱ اونس ⇒ هر ۱$ حرکت = ۱$ سود.
        # اگر `lot` در پیام باشد همان مبنا است؛ وگرنه مقدار صریح usd_per_price_unit (سازگاری با اسکریپت‌ها).
        usd_per_price_unit=(num("lot", d.lot, 0.01, 1000.0) * num("contract_size", d.contract_size, 1.0, 10_000.0)
                            if "lot" in payload
                            else num("usd_per_price_unit", d.usd_per_price_unit, 0.01, 10_000.0)),
        lot=num("lot", d.lot, 0.01, 1000.0),
        contract_size=num("contract_size", d.contract_size, 1.0, 10_000.0),
        brake_sec=int(num("brake_sec", d.brake_sec, 0, 86_400)),
        brake_min_bars=int(num("brake_min_bars", d.brake_min_bars, 0, 500)),
        max_hold_min=num("max_hold_min", d.max_hold_min, 0.0, 20_000.0),
        fri_flat_hour=int(num("fri_flat_hour", d.fri_flat_hour, -1, 23)),
        fri_flat_after_stop=flag("fri_flat_after_stop", d.fri_flat_after_stop),
        tp_usd=num("tp_usd", d.tp_usd, 0.0, 100_000.0),
        tp_ladder_step=num("tp_ladder_step", d.tp_ladder_step, 0.0, 100_000.0),
        tp_ladder_avg_bars=int(num("tp_ladder_avg_bars", d.tp_ladder_avg_bars, 1, 1000)),
        tick_exits=flag("tick_exits", d.tick_exits),
        tp_net_usd=num("tp_net_usd", d.tp_net_usd, 0.0, 100_000.0),
        tp_move_usd=num("tp_move_usd", d.tp_move_usd, 0.0, 100_000.0),
        commission_usd=num("commission_usd", d.commission_usd, 0.0, 1_000.0),
        reentry_lock=flag("reentry_lock", d.reentry_lock),
        reentry_wait_bars=int(num("reentry_wait_bars", d.reentry_wait_bars, 0, 500)),
        colour_min_atr=num("colour_min_atr", d.colour_min_atr, 0.0, 5.0),
        # پنجره‌های «MA1/MA2 تیک» — همیشه از پنل می‌آمدند ولی اینجا نادیده گرفته می‌شدند،
        # پس قاعده‌های تیک روی ۲۰/۱۰۰۰ اجرا می‌شدند در حالی که نمودار ۸۶۰/۲۵۰۰ می‌کشید.
        tick_ma1_n=int(num("tick_ma1_n", d.tick_ma1_n, 2, 100_000)),
        tick_g1_n=int(num("tick_g1_n", d.tick_g1_n, 1, 10_000)),
        tick_g1_avg_n=int(num("tick_g1_avg_n", d.tick_g1_avg_n, 1, 100_000)),
        tick_ma2_n=int(num("tick_ma2_n", d.tick_ma2_n, 2, 200_000)),
        tick_g2_n=int(num("tick_g2_n", d.tick_g2_n, 1, 10_000)),
        tick_g2_avg_n=int(num("tick_g2_avg_n", d.tick_g2_avg_n, 1, 100_000)),
    )


# کلیدهای دلیلِ «چرا در این کندل ورود نشد» — همان رشته‌های block، برای ارسال به نمودار به‌صورت کد عددی
BLOCK_KEYS: list[str] = [
    "",            # 0: مانعی نبود
    "not_armed",   # 1
    "gap_falling",  # 2
    "gap_small",   # 3
    "tangled",     # 4
    "leg_done",    # 5
    "cut_lines",   # 6
    "no_pullback",  # 7
    "no_close",    # 8
    "far_from_line",  # 9
    "signal",      # 10
    "gap_below_thr",  # 11 — فاصلهٔ همین کندل از «آن عدد» کمتر است
    "entry_cut_removed",  # 12 — (R49) این شرط حذف شد: نگاه به آینده داشت
    "h1_counter",   # 13 — فیلتر H1: H1 بسته خلاف جهت معامله است
    "h1_neutral",   # 14 — فیلتر H1: H1 خنثی / تاریخچهٔ کافی نیست
    "ma1_counter",  # 15 — فیلتر MA1: شیب MA1 خلاف جهت معامله است
    "ma1_neutral",  # 16 — فیلتر MA1: شیب MA1 صفر / تاریخچهٔ کافی نیست
    "fri_flat",     # 17 — WEEKEND_FLATTEN: داخل پنجرهٔ بستن جمعه ورود نمی‌کنیم
    "reentry_lock",  # 18 — بعد از خروج سود در حال ادامهٔ روند: منتظر پولبک تازه بمان
]
_BLOCK_CODE = {k: i for i, k in enumerate(BLOCK_KEYS)}


def block_code(why: str) -> int:
    """رشتهٔ دلیل موتور ⇒ کد عددی برای نمودار."""
    return _BLOCK_CODE.get(why, 0)


def _block_summary(block: Sequence[str]) -> list[dict[str, Any]]:
    """چرا در کندل‌های این اجرا ورودی نیامد: شمارش دلیل‌ها (برای شفافیت، نه انتخاب پارامتر)."""
    counts: dict[str, int] = {}
    total = 0
    for why in block:
        if not why:
            continue
        counts[why] = counts.get(why, 0) + 1
        total += 1
    return [{"key": k, "bars": v, "share": round(v / total * 100, 1) if total else 0.0}
            for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]


def _r(x: float | None, nd: int = 5) -> float | None:
    return None if x is None else round(x, nd)


def with_default_exits(payload: dict[str, Any]) -> dict[str, Any]:
    """پیش‌فرض سرور = پیش‌فرض اندازه‌گیری‌شدهٔ اپ.

    R39 این پیش‌فرض را روی «۱۰ · تغییر علامت گرادیان EMA10» گذاشت. R50 آن را به ستینگ مرجع
    کارفرما برگرداند: «حد ضرر + هدف» (`sl_atr=8.4`, `rr=0.2`)، همان ترکیبی که همهٔ عددهای
    §۴۷–§۴۹ از آن درآمده‌اند. فقط وقتی اعمال می‌شود که کلاینت هیچ لیست خروجی نفرستد.
    """
    if "exit_modes" in payload:
        return payload
    return {**payload, "exit_modes": ["stop", "target"]}


# ---------------------------------------------------------------- زوج دم (hedge pair)
def tail_pair(bars: Sequence[Bar], res: dict[str, Any], opts: Any,
              lot_add: float = 0.015, contract: float = 100.0) -> dict[str, Any]:
    """«زوج دم»: در هر تقاطع EMA10/EMA20 اگر آخرین معاملهٔ موتور در همان لحظه در ضرر باشد،
    یک معاملهٔ عکس با لات = لات آن معامله + ``lot_add`` باز می‌شود و هر دو با هم یک زوج‌اند.

    خروج زوج فقط یک شرط دارد: در هر تقاطع بعدی، اگر مجموع سود/زیان دو لگ مثبت بود، هر دو بسته می‌شوند.
    هیچ حد ضرر/هدف/زمانی برای زوج اعمال نمی‌شود.
    """
    n = len(bars)
    if n < 3 or not res.get("trades"):
        return {"on": True, "lot_add": lot_add, "summary": {"pairs": 0, "closed": 0, "wins": 0, "losses": 0,
                                        "points": 0.0, "usd": 0.0, "usd_closed": 0.0,
                                        "usd_open": 0.0, "avg_lot": 0.0,
                                        "max_lot": 0.0, "avg_bars": 0.0, "open_end": 0},
                "pairs": []}
    colour = list(res.get("colour") or [])
    if len(colour) < n:                      # رنگ از خود موتور؛ اگر نبود از EMAها
        ef, es = res["ema_fast"], res["ema_slow"]
        colour = [(1 if ef[i] >= es[i] else -1) if (ef[i] is not None and es[i] is not None) else 0
                  for i in range(n)]
    crosses = [i for i in range(1, n) if colour[i] and colour[i - 1] and colour[i] != colour[i - 1]]
    trades = res["trades"]
    used: set[int] = set()
    pairs: list[dict[str, Any]] = []
    open_pairs: list[dict[str, Any]] = []

    def _pnl(price: float, leg: dict[str, Any]) -> float:
        d = 1.0 if leg["side"] == "long" else -1.0
        return (price - leg["entry"]) * d * leg["lot"] * contract

    def _close(pair: dict[str, Any], ci: int, reason: str) -> None:
        px = bars[ci].close
        tot = 0.0
        for leg in pair["legs"]:
            leg["exit"] = round(px, 3)
            leg["exit_ts"] = bars[ci].ts
            leg["exit_bar"] = ci
            leg["usd"] = round(_pnl(px, leg), 2)
            tot += leg["usd"]
        pair["exit_ts"] = bars[ci].ts
        pair["exit"] = round(px, 3)
        pair["usd"] = round(tot, 2)
        # «امتیاز» معادلِ لات‌وزن‌شده: دلار ÷ ارزش هر ۱ واحد قیمت برای ۱ لات کامل
        pair["points"] = round(tot / contract, 3)
        pair["bars"] = ci - pair["bar"]
        pair["reason"] = reason
        pairs.append(pair)

    for ci in crosses:
        px = bars[ci].close
        # ۱) خروج: هر زوجِ باز، در این تقاطع، اگر مجموع دو لگ مثبت شد بسته می‌شود (تنها شرط خروج)
        for pair in list(open_pairs):
            if sum(_pnl(px, leg) for leg in pair["legs"]) > 0:
                _close(pair, ci, "pair_profit")
                open_pairs.remove(pair)
        # ۲) ورود: آخرین معاملهٔ موتور تا این تقاطع، اگر در ضرر باشد و قبلاً جفت نشده باشد
        last_k, last_t = -1, None
        for k in range(len(trades) - 1, -1, -1):
            if trades[k]["entry_ts"] <= bars[ci].ts:
                last_k, last_t = k, trades[k]
                break
        if last_t is None or last_k in used:
            continue
        # فیکس B-1: معامله‌ای که تا این تقاطع **بسته شده** دیگر «وضعیت باز» ندارد؛
        # زوج‌گرفتن با آن یعنی بازنویسی خروجِ واقعیِ یک معاملهٔ تمام‌شده (نگاه به آینده در حساب).
        _real_exit = last_t.get("exit_ts")
        if _real_exit is None or float(_real_exit) <= bars[ci].ts:
            continue
        d = 1.0 if last_t["side"] == "long" else -1.0
        if (px - last_t["entry"]) * d >= 0:
            continue
        used.add(last_k)
        base_lot = float(last_t.get("lot") or opts.lot)
        hedge_side = "short" if last_t["side"] == "long" else "long"
        open_pairs.append({
            "bar": ci, "entry_ts": bars[ci].ts, "entry": round(px, 3), "side": hedge_side,
            "legs": [
                {"role": "اصل", "side": last_t["side"], "entry": last_t["entry"],
                 "entry_ts": last_t["entry_ts"], "lot": round(base_lot, 3),
                 "trade_index": last_k},
                {"role": "زوج", "side": hedge_side, "entry": round(px, 3),
                 "entry_ts": bars[ci].ts, "lot": round(base_lot + lot_add, 3)},
            ],
        })
    for pair in list(open_pairs):
        if n:
            _close(pair, n - 1, "open_end")
    pairs.sort(key=lambda p: p["bar"])

    closed = [p for p in pairs if p["reason"] != "open_end"]
    usd = sum(p["usd"] for p in pairs)
    usd_closed = sum(p["usd"] for p in closed)
    lots = [l["lot"] for p in pairs for l in p["legs"]]
    return {"on": True, "lot_add": lot_add,
            "summary": {"pairs": len(pairs), "closed": len(closed),
                        "wins": sum(1 for p in pairs if p["usd"] > 0),
                        "losses": sum(1 for p in pairs if p["usd"] <= 0),
                        "points": round(sum(p["points"] for p in pairs), 2),
                        "usd": round(usd, 2),
                        "usd_closed": round(usd_closed, 2),
                        "usd_open": round(usd - usd_closed, 2),
                        "avg_lot": round(sum(lots) / len(lots), 3) if lots else 0.0,
                        "max_lot": round(max(lots), 3) if lots else 0.0,
                        "avg_bars": round(sum(p["bars"] for p in pairs) / len(pairs), 1) if pairs else 0.0,
                        "open_end": sum(1 for p in pairs if p["reason"] == "open_end")},
            "pairs": pairs}


def merge_tail_pairs(res: dict[str, Any], tp_pair: dict[str, Any], opts: Any,
                     contract: float = 100.0, keep_engine_exit: bool = True) -> dict[str, Any]:
    """R44c: «زوج دم» معاملهٔ جدا نیست — لگ‌هایش داخل همان فهرست معاملات موتور و همان جمع کل می‌آیند.

    - لگ «اصل» همان معاملهٔ موتور است، ولی خروجش با خروج زوج جایگزین می‌شود (دلیل: ``tail_pair``).
    - لگ «زوج» یک معاملهٔ تازه در همان فهرست است (لات = لات قبلی + اختلاف).
    - ``points`` هر معامله به «امتیاز معادل لات پایه» تبدیل می‌شود تا جمع‌ها با همان ضریب دلاریِ
      موتور (``usd_per_price_unit``) درست دربیایند؛ اختلاف خام قیمت در ``price_points`` می‌ماند.
    """
    ppu = float(getattr(opts, "usd_per_price_unit", 0) or 0) or (opts.lot * contract) or 1.0
    rows = [dict(t) for t in res["trades"]]
    for t in rows:
        t.setdefault("price_points", t.get("points"))
        if _num(t.get("accounting_usd")) is None:
            # ردیف‌های قدیمی/تستی با دلار ثبت‌شده می‌آیند؛ همان مقدار را دقیق
            # نگه می‌داریم و فقط نبودن دلار را با points × PPU بازسازی می‌کنیم.
            t["accounting_usd"] = trade_net_usd(t, ppu)
        # ردیف، خلاصه و گروه‌ها از accounting_usd یکسان استفاده می‌کنند.
        t["net_usd"] = round(trade_net_usd(t, ppu), 2)
    by_index = {i: t for i, t in enumerate(rows)}
    used: set[int] = set()
    extra: list[dict[str, Any]] = []
    for pair in tp_pair.get("pairs", []):
        # زوجی که تا پایان دادهٔ انتخاب‌شده بسته نشده، «محقق» نیست ⇒ نه لگ اصلش عوض می‌شود نه لگ زوجش
        # حساب می‌شود (وگرنه با بریدن بازه در آخر ماه، زیانِ شناور به‌غلط در همان ماه ثبت می‌شد).
        if pair.get("reason") == "open_end":
            continue
        for leg in pair["legs"]:
            usd = float(leg.get("usd") or 0.0)
            if keep_engine_exit and leg.get("role") == "اصل":
                # R49: خروج واقعی موتور حفظ می‌شود؛ زوج فقط لگ دوم را اضافه می‌کند.
                # ردیف «اصل» دست‌نخورده می‌ماند (خروج/سود/زیان/دلیل/R واقعی خودش) و فقط برچسب نقش می‌گیرد.
                if leg.get("trade_index") in by_index:
                    t = dict(by_index[leg["trade_index"]])
                    t["tail_pair_role"] = "اصل"
                    t["pair_lot_add"] = round(float(leg.get("lot") or 0) - float(t.get("lot") or 0), 3)
                    by_index[leg["trade_index"]] = t
                    used.add(leg["trade_index"])
                continue
            if leg.get("role") == "اصل" and leg.get("trade_index") in by_index:
                k = leg["trade_index"]
                t = dict(by_index[k])
                t["exit"] = leg["exit"]
                t["exit_ts"] = leg["exit_ts"]
                t["points"] = round(usd / ppu, 4)
                t["accounting_usd"] = t["points"] * ppu
                t["usd"] = round(usd, 2)
                t["net_usd"] = round(t["accounting_usd"], 2)
                t["lot"] = leg["lot"]
                t["reason"] = "tail_pair"
                t["tail_pair_role"] = "اصل"
                t["r_engine"] = t.get("r")     # R اصلیِ موتور (با خروج واقعی خودش)
                t["r"] = None                  # بعد از بازنویسی خروج، R دیگر معنا ندارد
                by_index[k] = t
                used.add(k)
                continue
            e_ts, x_ts = leg["entry_ts"], leg["exit_ts"]
            price_pts = (leg["exit"] - leg["entry"]) * (1 if leg["side"] == "long" else -1)
            normalized_points = round(usd / ppu, 4)
            accounting_usd = normalized_points * ppu
            extra.append({
                "entry_ts": e_ts, "exit_ts": x_ts,
                "entry": leg["entry"], "exit": leg["exit"],
                "side": leg["side"], "lot": leg["lot"],
                "points": normalized_points, "price_points": round(price_pts, 3),
                "accounting_usd": accounting_usd,
                "usd": round(usd, 2), "net_usd": round(accounting_usd, 2), "r": None,  # هج ریسک تعریف‌شده ندارد ⇒ R ندارد
                "bars": max(1, int(round((x_ts - e_ts) / max(1, opts.seconds)))),
                "hour_utc": int((e_ts // 3600) % 24),
                "reason": "tail_pair", "tail_pair_role": "زوج",
                "sl": None, "tp": None, "signal_ts": e_ts, "entry_index": None, "exit_index": None,
                "gap_at_signal": None, "gap_atr_at_signal": None,
                "dist_at_signal": None, "dist_entry": None, "dist_atr_entry": None,
                "bars_from_cross": None, "clear_bars_at_signal": None,
                "clear_bars_at_entry": None, "h1_dir": None, "ma1_dir": None,
                "leg": None, "reentry_locked": False,
            })
    merged = [by_index[i] for i in sorted(by_index)] + extra
    merged.sort(key=lambda t: (t["entry_ts"], 0 if t.get("tail_pair_role") == "اصل" else 1))
    summary = summarize(merged, ppu=ppu)
    legs = max(res["leg"]) if res.get("leg") else 0
    summary["legs"] = legs
    summary["entries_per_leg"] = round(summary["trades"] / legs, 3) if legs else 0.0
    summary["open_position"] = res.get("open_signal") is not None
    gaps = [t["gap_at_signal"] for t in merged if t.get("gap_at_signal") is not None]
    summary["avg_gap_signal"] = round(sum(gaps) / len(gaps), 3) if gaps else None
    gsa = [t["gap_atr_at_signal"] for t in merged if t.get("gap_atr_at_signal") is not None]
    summary["avg_gap_atr"] = round(sum(gsa) / len(gsa), 3) if gsa else None
    cb = [t["clear_bars_at_signal"] for t in merged if t.get("clear_bars_at_signal") is not None]
    summary["avg_clear_bars"] = round(sum(cb) / len(cb), 2) if cb else None
    # net_usd از summarize و همان ردیف‌های merged می‌آید؛ دوباره از امتیاز ضرب نمی‌شود.
    summary["engine_trades"] = len(rows)
    summary["tail_pair_trades"] = len(merged) - len(rows)
    _open = [p for p in tp_pair.get("pairs", []) if p.get("reason") == "open_end"]
    summary["tail_pairs_open"] = len(_open)
    summary["tail_pairs_closed"] = len(tp_pair.get("pairs", [])) - len(_open)
    summary["tail_pairs_open_usd_not_counted"] = round(sum(p.get("usd") or 0.0 for p in _open), 2)
    return {"trades": merged, "summary": summary,
            "by_hour": by_hour(merged, ppu=ppu), "by_reason": by_reason(merged, ppu=ppu),
            "by_side": by_side(merged, ppu=ppu),
            "report": build_report(merged, summary), "ppu": ppu}


def run_payload(ticks: Sequence[Tick], payload: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    """کل پاسخ /api/scalp: نتیجهٔ کامل موتور + پنجرهٔ نمودار. cache روی تیک‌ها و تنظیمات."""
    opts = parse_opts(payload)
    if not ticks:
        raise LookupError("no ticks")
    _fp = _ticks_fingerprint(ticks)          # id() تنها کافی نیست (بازاستفادهٔ id پس از GC)
    bars_key = ("bars", _fp, id(ticks), len(ticks), opts.seconds)
    if bars_key not in cache:
        _evict(cache)
        cache[bars_key] = build_bars(ticks, opts.seconds)
    bars = cache[bars_key]
    feat_key = ("tickfeat", _fp, id(ticks), opts.seconds, opts.tick_ma1_n, opts.tick_g1_n,
                opts.tick_g1_avg_n, opts.tick_ma2_n, opts.tick_g2_n, opts.tick_g2_avg_n)
    tick_feat = None
    if set(TICK_EXITS) & set(exit_modes_of(opts)):
        if feat_key not in cache:
            _evict(cache)
            cache[feat_key] = tick_exit_features(ticks, bars, opts)
        tick_feat = cache[feat_key]
    _brk = None
    if opts.brake_sec > 0:
        brk_key = ("brake", id(ticks), len(ticks), opts.seconds, opts.brake_sec)
        if brk_key not in cache:
            _evict(cache)
            cache[brk_key] = tick_reversal(ticks, bars, opts.seconds, opts.brake_sec)
        _brk = cache[brk_key]
    run_key = ("run", _fp, id(ticks), opts.key())
    if run_key not in cache:
        _evict(cache)
        _ma1 = (tick_ma_direction(ticks, bars, opts.seconds, opts.ma1_n, opts.ma1_slope_bars)
                if opts.ma1_filter else None)
        res = run_scalp(bars, opts, tick_feat, _ma1, _brk, ticks if opts.tick_exits else None)
        ef, es = res["ema_fast"], res["ema_slow"]
        gf = gradient(ef, opts.grad_n)
        gs = gradient(es, opts.grad_n)
        res.update({
            "grad_fast": gf, "grad_slow": gs,
            "avg_fast": rolling(gf, opts.grad_avg_n, "avg"), "avg_slow": rolling(gs, opts.grad_avg_n, "avg"),
            "sum_fast": rolling(gf, opts.grad_sum_n, "sum"), "sum_slow": rolling(gs, opts.grad_sum_n, "sum"),
        })
        trades = res["trades"]
        _ppu = opts.usd_per_price_unit if opts.usd_per_price_unit > 0 else (opts.lot * opts.contract_size) or 1.0
        summary = summarize(trades, ppu=_ppu)
        legs = max(res["leg"]) if res["leg"] else 0
        summary["legs"] = legs
        summary["entries_per_leg"] = round(summary["trades"] / legs, 3) if legs else 0.0
        summary["open_position"] = res.get("open_signal") is not None
        gaps = [t["gap_atr_at_signal"] for t in trades if t.get("gap_atr_at_signal") is not None]
        summary["avg_gap_atr"] = round(sum(gaps) / len(gaps), 3) if gaps else None
        gs = [t["gap_at_signal"] for t in trades if t.get("gap_at_signal") is not None]
        summary["avg_gap_signal"] = round(sum(gs) / len(gs), 3) if gs else None
        cb = [t["clear_bars_at_signal"] for t in trades if t.get("clear_bars_at_signal") is not None]
        summary["avg_clear_bars"] = round(sum(cb) / len(cb), 2) if cb else None
        cache[run_key] = {
            "opts": opts, "res": res, "summary": summary,
            "by_hour": by_hour(trades, ppu=_ppu), "by_reason": by_reason(trades, ppu=_ppu),
            "by_side": by_side(trades, ppu=_ppu),
            "report": build_report(trades, summary),
        }
    run = cache[run_key]
    res = run["res"]
    # ---- سبد چندلایه (R33): اگر اپ بخواهد، همان ورودی‌ها با نردبان حجم و خروج گروهی هم اجرا می‌شود
    # ---- زوج دم (R44): اختیاری، با تنظیم‌های همین اجرا
    tp_pair = None
    _keep = False
    _tpc = payload.get("tail_pair")
    if isinstance(_tpc, dict) and _tpc.get("on"):
        _add = _tpc.get("lot_add", 0.015)
        _keep = bool(_tpc.get("keep_engine_exit", True))   # R49: پیش‌فرض = حفظ خروج واقعی موتور
        try:
            _add = max(0.001, min(1.0, float(_add)))
        except (TypeError, ValueError):
            _add = 0.015
        tp_pair = tail_pair(bars, res, opts, lot_add=_add)

    merged = None
    if tp_pair and tp_pair.get("pairs"):
        merged = merge_tail_pairs(res, tp_pair, opts, keep_engine_exit=_keep)

    basket = None
    bp = payload.get("basket")
    if isinstance(bp, dict) and bp.get("on", True):
        from dataclasses import replace as _replace
        from trade_mcp import scalp_basket as _sb
        bopts = _sb.parse_basket(bp)
        # R52: هر موتور ستینگ خودش را دارد. اگر اپ بلوک `basket.settings` را بفرستد، سبد با همان
        # تنظیم‌ها (تایم‌فریم/ورود/خروج/لات/اسپرد) اجرا می‌شود و تنظیم‌های «تکی» رویش اثر ندارد.
        _bs = bp.get("settings")
        b_opts = opts
        if isinstance(_bs, dict) and _bs:
            _flat = {k: v for k, v in payload.items() if k not in ("basket", "tail_pair")}
            b_opts = parse_opts({**_flat, **_bs})
        bk_key = ("basket", id(ticks), b_opts.key(), json.dumps(bp, sort_keys=True, default=str))
        if bk_key not in cache:
            _evict(cache)
            b_bars = bars
            if b_opts.key() == opts.key():
                run_b = res
            else:
                bl_key = ("bars", _fp, id(ticks), len(ticks), b_opts.seconds)
                if bl_key not in cache:
                    _evict(cache)
                    cache[bl_key] = build_bars(ticks, b_opts.seconds)
                b_bars = cache[bl_key]
                rb_key = ("run_engine", id(ticks), b_opts.key())
                if rb_key not in cache:
                    _evict(cache)
                    _ma1b2 = (tick_ma_direction(ticks, b_bars, b_opts.seconds, b_opts.ma1_n,
                                                b_opts.ma1_slope_bars) if b_opts.ma1_filter else None)
                    cache[rb_key] = run_scalp(b_bars, b_opts, None, _ma1b2, None,
                                              ticks if b_opts.tick_exits else None)
                run_b = cache[rb_key]
            # قاعدهٔ کاربر: بعد از خروجِ سبد، اگر شرط ورود هنوز برقرار بود سبد از اول تکرار می‌شود
            # ⇒ قفل ورود مجدد روی سبد اعمال نمی‌شود (فقط برای همین اجرای سبد).
            if not bopts.one_per_leg and b_opts.reentry_lock:
                nl_key = ("run_nolock", id(ticks), b_opts.key())
                if nl_key not in cache:
                    _evict(cache)
                    _ma1n = (tick_ma_direction(ticks, b_bars, b_opts.seconds, b_opts.ma1_n,
                                               b_opts.ma1_slope_bars) if b_opts.ma1_filter else None)
                    cache[nl_key] = run_scalp(b_bars, _replace(b_opts, reentry_lock=False),
                                              None, _ma1n, None,
                                              ticks if b_opts.tick_exits else None)
                run_b = cache[nl_key]
            cache[bk_key] = _sb.basket_block(_sb.run_basket(b_bars, b_opts, bopts, run=run_b), bopts)
            cache[bk_key]["engine"] = {
                "seconds": b_opts.seconds, "lot": b_opts.lot, "sl_atr": b_opts.sl_atr, "rr": b_opts.rr,
                "spread_mode": b_opts.spread_mode, "flat_spread": b_opts.flat_spread,
                "clear_bars": b_opts.clear_bars, "ma1_filter": b_opts.ma1_filter,
                "h1_filter": b_opts.h1_filter, "exit_modes": list(exit_modes_of(b_opts)),
                "own_settings": b_opts.key() != opts.key(),
            }
        basket = cache[bk_key]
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
    # R44c: «زوج دم» جدا نیست — همان فهرست و همان جمع، با تفکیک در tail_pair
    # run برای اجرای تکی هم با summarize دلاری و گروه‌بندی بسته‌شده‌ها ساخته شده است.
    view = merged or {"trades": res["trades"], "summary": dict(run["summary"]),
                      "by_hour": run["by_hour"], "by_reason": run["by_reason"],
                      "by_side": run["by_side"], "report": run["report"]}
    res_view = res if merged is None else {**res, "trades": merged["trades"]}
    # فهرست پاسخ هم مثل خلاصه فقط معاملات اجراییِ بسته‌شده است؛ زوجِ باز جدا
    # در tail_pair باقی می‌ماند و هیچ ردیف شناوری وارد جدول نمی‌شود.
    closed_trades = [t for t in view["trades"] if is_closed_trade(t)]
    sig_rows = [{"i": k - start, "side": "long" if res["signals"][k] > 0 else "short"}
                for k in range(start, end) if res["signals"][k] != 0]
    return {
        "ok": True,
        "build": BUILD,
        "engine": "scalp_ema_colour",
        "settings": {k: v for k, v in opts.__dict__.items()},
        "data": {"bars": n, "seconds": opts.seconds,
                 "from": bars[0].ts if bars else None, "to": bars[-1].ts if bars else None},
        "summary": view["summary"],
        "engine_summary": run["summary"],
        "tail_pair": tp_pair,
        "by_hour": view["by_hour"],
        "by_side": view["by_side"],
        "by_reason": view["by_reason"],
        "report": view["report"],
        "basket": basket,
        # فهرست کامل بسته‌شده‌ها؛ هیچ برش last-5000 یا ردیف باز در پاسخ نیست.
        "trades": closed_trades,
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
        "reason": res["block"][start:end],
        "block_reasons": _block_summary(res["block"]),
        "arm_thr": [_r(v, 3) for v in res["arm_thr"][start:end]],
        "floor": [_r(v, 3) for v in res["floor"][start:end]],
        "gap": win(res["gap"]),
        "gap_smooth": win(res["gap_smooth"]),
        "armed": [bool(v) for v in res["armed"][start:end]],
        "crosses": [k - start for k in _crosses(res) if start <= k < end],
        "chart": _full_chart(bars, res_view, opts, tick_feat),
    }


def _crosses(res: dict[str, Any]) -> list[int]:
    """شمارهٔ کندل‌هایی که EMA10 و EMA20 در آن‌ها تقاطع کرده‌اند (مرز پای رنگی)."""
    ef, es = res["ema_fast"], res["ema_slow"]
    out: list[int] = []
    for i in range(1, len(ef)):
        a, b = ef[i - 1], es[i - 1]
        c, d = ef[i], es[i]
        if None not in (a, b, c, d) and (c - d) * (a - b) < 0:
            out.append(i)
    return out


def _full_chart(bars: Sequence[Bar], res: dict[str, Any], opts: ScalpOpts,
                tick_feat: dict[str, Any] | None = None) -> dict[str, Any]:
    """داده‌های کامل برای نمودار کندلی استودیو: همان قالب /api/candles و معاملات با فیلدهای چارت."""
    trades = []
    _ppu = opts.usd_per_price_unit if opts.usd_per_price_unit > 0 else (opts.lot * opts.contract_size) or 1.0
    for t in res["trades"]:
        if not is_closed_trade(t):
            continue
        # چارت و جدول‌ها باید دقیقا همان ردیف و همان سود خالص را ببینند؛ نه points.
        _net = trade_net_usd(t, _ppu)
        trades.append({
            "candle_ts": t["entry_ts"],
            "signal_ts": t["entry_ts"] if t.get("signal_ts") is None else t["signal_ts"],
            "entry_ts": t["entry_ts"],
            "exit_ts": t["exit_ts"],
            "entry": t["entry"],
            "exit": t["exit"],
            "side": "buy" if t["side"] in ("long", "buy") else "sell",
            "points": t.get("points"),
            "price_points": t.get("price_points", t.get("points")),
            "usd": t.get("usd", _net),
            "accounting_usd": _net,
            "net_usd": round(_net, 2),
            "lot": round(float(t.get("lot") or opts.lot), 3),
            "reason": t["reason"],
            "open": bool(t.get("open")) or t.get("reason") == "open_end",
            "r": t.get("r"),
            "sl": t.get("sl"),
            "tp": t.get("tp"),
            "bars": t.get("bars", 0),
            "hour_utc": t.get("hour_utc"),
            "entry_index": t.get("entry_index"),
            "exit_index": t.get("exit_index"),
            "tail_pair_role": t.get("tail_pair_role"),
            "gap": t.get("gap_at_signal"),
            "dist": t.get("dist_at_signal"),
            "dist_entry": t.get("dist_at_entry"),
            "dist_atr_entry": t.get("dist_atr_at_entry"),
            "h1_dir": t.get("h1_dir"),
            "ma1_dir": t.get("ma1_dir"),
            "gap_atr": t.get("gap_atr_at_signal"),
            "bars_from_cross": t.get("bars_from_cross"),
            "clear_bars": t.get("clear_bars_at_signal"),
            "clear_bars_entry": t.get("clear_bars_at_entry"),
        })
    return {
        "timeframe_seconds": opts.seconds,
        "bars": [[b.ts, round(b.open, 5), round(b.high, 5), round(b.low, 5), round(b.close, 5), round(b.spread, 5)]
                 for b in bars],
        "ema_fast": [_r(v) for v in res["ema_fast"]],
        "ema_slow": [_r(v) for v in res["ema_slow"]],
        "gap": [_r(v) for v in res["gap"]],
        "gap_smooth": [_r(v) for v in res["gap_smooth"]],
        "armed": [bool(v) for v in res["armed"]],
        "tangled": [bool(v) for v in res["tangled"]],
        "colour": list(res["colour"]),
        "h1_dir": list(res.get("h1_dir") or []),
        "ma1_dir": list(res.get("ma1_dir") or []),
        "atr": [_r(v) for v in res["atr"]],
        "signals": list(res["signals"]),
        "arm_thr": [_r(v, 3) for v in res["arm_thr"]],
        "floor": [_r(v, 3) for v in res["floor"]],
        "skipped_signals": res.get("skipped_signals") or [],
        "crosses": _crosses(res),
        "reason": [block_code(v) for v in res["block"]],
        "block_keys": BLOCK_KEYS,
        "trades": trades,
        # «نمودار MA1/MA2 تیک» و رخدادهای داخل هر کندل — همان چیزی که قاعده‌های خروج تیک می‌بینند
        "tick_ma1": ([_r(v, 6) for v in tick_feat["ma1"]] if tick_feat else None),
        "tick_ma2": ([_r(v, 6) for v in tick_feat["ma2"]] if tick_feat else None),
        "tick_grad1": ([_r(v, 8) for v in tick_feat["grad1"]] if tick_feat else None),
        "tick_grad2": ([_r(v, 8) for v in tick_feat["grad2"]] if tick_feat else None),
        "tick_events": ({k: [bool(x) for x in v] for k, v in tick_feat["events"].items()}
                        if tick_feat else None),
    }


_FP_MEMO: dict[tuple[int, int], tuple[Any, ...]] = {}


def _ticks_fingerprint(ticks: Sequence[Tick]) -> tuple[Any, ...]:
    """اثر انگشتِ محتواییِ دادهٔ تیک — نه فقط ``id`` و نه چند اندیس نمونه.

    کش قبلاً فقط با ``id(ticks)`` کلید می‌خورد؛ اگر پایتون همان شناسه را برای لیست تازه
    بازاستفاده می‌کرد، نتیجهٔ کهنه به دادهٔ نو نسبت داده می‌شد. نمونه‌برداری چند اندیس هم
    کافی نیست (دو جریان هم‌طول با تفاوت در اندیس‌های میانی کلید یکسان می‌گرفتند). اینجا
    مجموعِ bid/ask روی **همهٔ** تیک‌ها با تعداد و زمان سر و ته ترکیب می‌شود: هر تغییرِ یک تیک
    (۰٫۰۱ دلار) مجموع را عوض می‌کند. یک‌بار برای هر مجموعه حساب و در ``_FP_MEMO`` نگه داشته
    می‌شود تا هر درخواست هزینهٔ O(n) ندهد.
    """
    key = (id(ticks), len(ticks))
    got = _FP_MEMO.get(key)
    if got is not None:
        return got
    if not ticks:
        return (0, 0.0, 0.0, 0.0, 0.0)
    sb = sa = 0.0
    for t in ticks:
        sb += t.bid
        sa += t.ask
    got = (len(ticks), float(ticks[0].ts), float(ticks[-1].ts),
           round(sb, 4), round(sa, 4))
    if len(_FP_MEMO) >= 16:
        _FP_MEMO.clear()
    _FP_MEMO[key] = got
    return got


def _evict(cache: dict[str, Any]) -> None:
    while len(cache) >= CACHE_LIMIT:
        cache.pop(next(iter(cache)))
