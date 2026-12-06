#!/usr/bin/env python3
"""wave_audit — اندازه‌گیری مستقل موتور «موج / شلیک» روی داده‌ی واقعی M1 طلا.

این فایل عمداً از ریپوی موج (`scripts/wave_studio.py`) مستقل است تا بتوان
ادعاها را عدد به عدد بازتولید کرد. دو حالت دارد:

  * `legacy`  — دقیقاً همان فرمول‌های `scripts/wave_studio.py` (شامل باگی که
                در گزارش توضیح داده شده) برای اثبات اینکه موتور فعلی روی داده‌ی
                واقعی چه می‌کند.
  * `fixed`   — همان موتور با فرمول درست، و بعد واریانت‌های بهبود پشت سوییچ.

هزینه‌ها صادقانه مدل می‌شوند: نیم‌اسپرد در ورود/خروج، کمیسیون per-lot،
لمس استاپ/تریل با high/low کندل (نه فقط close)، و پر شدن ورود در کندل بعد.

سود هر معامله به‌صورت R (مضرب ریسک ثابت) گزارش می‌شود، چون عدد دلاری بدون
`usd_unit` درستِ نماد گمراه‌کننده است.

اجرا:
    python3 research/waves_audit/wave_audit.py bugs   --csv ~/xauusd_m1_year.csv
    python3 research/waves_audit/wave_audit.py sweep  --csv-a 2023.csv --csv-b 2024.csv --csv-c 2025.csv
"""
from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import json
import math
import statistics
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# ── پارامترهای پیش‌فرض موتور موج (همان مقادیر wave_studio) ──
DEFAULT_MULT = 4.0
DEFAULT_WINDOW = 60.0
DEFAULT_MAX_DUR = 600.0
LOOK = 60  # پنجره‌ی میانگین متحرک علّی در detect_ignition


# ═══════════════════════════ ۱) بارگذاری داده ═══════════════════════════

_TS_FORMATS = (
    "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y%m%d %H%M%S",
)


def _parse_ts(raw: str) -> float | None:
    raw = raw.strip()
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if 631152000.0 <= v <= 4102444800.0 else None


def load_exness_csv(path: str | Path) -> list[dict]:
    """داده‌ی Exness XAUUSDm که در `research/champions_upgrade/replay.py` استفاده شده.

    ستون‌ها: `time_utc,open,high,low,close,tick_volume,spread_avg,spread_min,spread_max`
    برخلاف اکسپورت MT5، اینجا **اسپرد واقعی هر دقیقه** هست (واحد point،
    ۱ point = ۰.۰۰۱ دلار) و کندل‌ها bid هستند. اسپرد در `sp` نگه داشته می‌شود.
    """
    path = Path(path).expanduser()
    opener = gzip.open if path.suffix == ".gz" else open
    bars: list[dict] = []
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        rdr = csv.DictReader(fh)
        for row in rdr:
            try:
                ts = datetime.strptime(row["time_utc"], "%Y-%m-%d %H:%M:%S") \
                    .replace(tzinfo=timezone.utc).timestamp()
                o, h, l, c = (float(row[k]) for k in ("open", "high", "low", "close"))
            except (KeyError, ValueError, TypeError):
                continue
            if not (h >= l and c > 0):
                continue
            try:
                sp = float(row.get("spread_avg") or 0.0) * 0.001
            except (TypeError, ValueError):
                sp = 0.0
            # سقف معقول: اسپرد طلا بالای ۲ دلار یعنی داده‌ی خبری/خراب
            sp = max(0.05, min(sp, 2.0)) if sp > 0 else 0.0
            bars.append({"ts": ts, "o": o, "h": h, "l": l, "c": c,
                         "v": float(row.get("tick_volume") or 0.0), "sp": sp})
    bars.sort(key=lambda b: b["ts"])
    dedup: list[dict] = []
    last = None
    for b in bars:
        if b["ts"] != last:
            dedup.append(b)
            last = b["ts"]
    return dedup


def spread_series(bars: list[dict], default: float = 0.16) -> list[float]:
    """اسپرد هر کندل. اگر داده اسپرد ندارد (اکسپورت MT5) همان ثابت برمی‌گردد."""
    if any(b.get("sp") for b in bars):
        return [b.get("sp") or default for b in bars]
    return [default] * len(bars)


def load_mt5_csv(path: str | Path) -> list[dict]:
    """CSV متاتریدر: `date,time,open,high,low,close[,volume|spread]`.

    اگر `date` و `time` جدا باشند با هم ترکیب می‌شوند. ستون اضافی به `v`
    می‌رود (در اکسپورت‌های MT5 آن ستون معمولاً spread یا tick volume است).
    """
    path = Path(path).expanduser()
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = path.read_text(encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SystemExit(f"cannot decode {path}")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise SystemExit(f"empty {path}")
    delim = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
    rows = list(csv.reader(lines, delimiter=delim))

    # سرآمد یا نه؟
    head = [h.strip().strip("<>").lower().replace(" ", "") for h in rows[0]]
    has_header = any("open" in h for h in head) and any("close" in h for h in head)
    start = 1 if has_header else 0

    bars: list[dict] = []
    for row in rows[start:]:
        if len(row) < 5:
            continue
        if has_header:
            i_date = next((i for i, h in enumerate(head) if "date" in h or h in ("ts", "time")), 0)
            i_time = next((i for i, h in enumerate(head) if h == "time"), None)
            i_o = next(i for i, h in enumerate(head) if h.startswith("open"))
            i_h = next(i for i, h in enumerate(head) if h.startswith("high"))
            i_l = next(i for i, h in enumerate(head) if h.startswith("low"))
            i_c = next(i for i, h in enumerate(head) if h.startswith("close"))
            i_v = next((i for i, h in enumerate(head)
                        if h in ("volume", "vol", "tickvol", "spread", "spreadpoints")), None)
        else:
            # قالب بدون سرآمد: date,time,o,h,l,c,v  یا  datetime,o,h,l,c,v
            i_date, i_time, i_o, i_h, i_l, i_c, i_v = 0, 1, 2, 3, 4, 5, 6
            if len(row) < 7:
                i_date, i_time, i_o, i_h, i_l, i_c, i_v = 0, None, 1, 2, 3, 4, 5
        ts = _parse_ts(f"{row[i_date]} {row[i_time]}") if i_time is not None and i_time < len(row) \
            else _parse_ts(row[i_date])
        if ts is None:
            continue
        try:
            o, h, l, c = (float(row[i_o]), float(row[i_h]), float(row[i_l]), float(row[i_c]))
        except (ValueError, IndexError):
            continue
        if not (h >= l and c > 0):
            continue
        v = 0.0
        if i_v is not None and i_v < len(row):
            try:
                v = float(row[i_v])
            except ValueError:
                v = 0.0
        bars.append({"ts": ts, "o": o, "h": h, "l": l, "c": c, "v": v})
    bars.sort(key=lambda b: b["ts"])
    # حذف ردیف‌های با زمان تکراری: اکسپورت «Save As» متاتریدر گاهی همان کندل
    # را چند هزار بار تکرار می‌کند و کل توزیع حرکت را به صفر می‌برد (B-04).
    dedup: list[dict] = []
    last_ts = None
    for b in bars:
        if b["ts"] == last_ts:
            continue
        dedup.append(b)
        last_ts = b["ts"]
    return dedup


# ═══════════════════════════ ۲) ابزارهای آماری ═══════════════════════════

def pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    v = sorted(vals)
    k = (len(v) - 1) * q / 100.0
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] * (1 - (k - lo)) + v[hi] * (k - lo)


def rolling_median_series(xs: list[float], look: int) -> list[float]:
    """میانه‌ی علّی: در هر اندیس، میانه‌ی `look` مقدار *قبل* از خودِ اندیس."""
    out = [0.0] * len(xs)
    win: list[float] = []
    for i, x in enumerate(xs):
        if win:
            out[i] = win[len(win) // 2]
        if len(win) >= look:
            old = xs[i - look]
            del win[bisect.bisect_left(win, old)]
        bisect.insort(win, x)
    return out


# ═══════════════════════════ ۳) «معمولی» و کف — نسخه‌ی باگ‌دار و درست ═══════════════════════════

def typical_move_legacy(bars: list[dict], window: float = DEFAULT_WINDOW) -> float:
    """کپیِ کلمه‌به‌کلمه‌ی `wave_studio.typical_move` — با باگ B-01.

    `j` هرگز عقب نمی‌آید، پس بعد از یک گپ (آخر هفته/بی‌نقدینگی) و حتی بدون
    گپ، `ts[j] - ts[i]` برای همه‌ی iهای بعدی هزاران دقیقه می‌ماند. نتیجه:
    «میانه‌ی حرکت ۶۰ ثانیه‌ای» در واقع میانه‌ی حرکت چند روزه است.
    """
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    moves = []
    j = 0
    n = len(ts)
    for i in range(n):
        while j < n and ts[j] - ts[i] < window:
            j += 1
        if j >= n:
            break
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return 0.0
    t = pct(moves, 35)
    if t <= 0:
        pos = [m for m in moves if m > 0]
        t = statistics.median(pos) if pos else 0.0
    return t


def horizon_stats(bars: list[dict], window: float = DEFAULT_WINDOW, sample: int = 40000) -> dict:
    """افشاگریِ باگ: افق واقعیِ اندازه‌گیری در نسخه‌ی legacy چند دقیقه است؟"""
    ts = [b["ts"] for b in bars]
    n = len(ts)
    step = max(1, n // sample)
    lags = []
    j = 0
    for i in range(0, n, step):
        while j < n and ts[j] - ts[i] < window:
            j += 1
        if j >= n:
            break
        lags.append((ts[j] - ts[i]) / 60.0)
    return {
        "p05_min": round(pct(lags, 5), 1),
        "p50_min": round(pct(lags, 50), 1),
        "p95_min": round(pct(lags, 95), 1),
        "max_min": round(max(lags), 1) if lags else 0.0,
        "n": len(lags),
    }


def typical_move_fixed(bars: list[dict], window: float = DEFAULT_WINDOW,
                       bar_sec: float = 60.0, gap_tol: float = 2.5) -> float:
    """میانه‌ی حرکتِ «واقعاً window ثانیه‌ای».

    دو تفاوت با نسخه‌ی legacy:
      ۱) پنجره با اشارهگر یکنوا جلو می‌رود ولی اگر فاصله از
         `window * gap_tol` بیشتر شد (گپ داده) آن نمونه رد می‌شود — نه اینکه
         افق اندازه‌گیری بی‌صدا تا چند روز کشیده شود.
      ۲) خودِ بارِ بعدی که از پنجره رد می‌شود گرفته می‌شود (پس افق همیشه بین
         window و window+bar_sec است).
    """
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    n = len(ts)
    tol = max(window * gap_tol, window + bar_sec)
    moves = []
    j = 1
    for i in range(n - 1):
        if j <= i:
            j = i + 1
        while j < n and ts[j] - ts[i] < window:
            j += 1
        if j >= n:
            break
        span = ts[j] - ts[i]
        if span > tol:
            continue  # گپ داده — این نمونه معنی ندارد
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return 0.0
    return pct(moves, 35)


def suggest_floor_fixed(bars: list[dict], window: float = DEFAULT_WINDOW,
                        target_per_day: float = 10.0) -> float:
    """کف قیمتی برای رسیدن به «تعداد هدف سیگنال در روز» — با افق درست.

    نکته: نسخه‌ی legacy کف را در `mult` ضرب می‌کرد و بعد `find_waves`/`detect_ignition`
    دوباره در `mult` ضرب می‌کردند (ضرب دوباره‌ی mult). اینجا کف فقط از خودِ
    توزیع حرکت می‌آید؛ mult یک‌جا اعمال می‌شود.
    """
    if len(bars) < 200:
        return 0.0
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    n = len(ts)
    step = max(1, n // 40000)
    tol = max(window * 2.5, window + 60.0)
    moves = []
    j = 1
    for i in range(0, n, step):
        if j <= i:
            j = i + 1
        while j < n and ts[j] - ts[i] < window:
            j += 1
        if j >= n:
            break
        if ts[j] - ts[i] > tol:
            continue
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return 0.0
    days = max(1.0, (ts[-1] - ts[0]) / 86400.0)
    frac = max(1e-4, min(0.5, target_per_day * days / max(1, len(moves))))
    return pct(moves, (1.0 - frac) * 100.0)


def vol_floor(bars: list[dict], k: float = 0.10, atr_tf: int = 86400,
              atr_period: int = 14) -> float:
    """کف قیمتی از نوسان روزانه — `k × میانه‌ی ATR روزانه`.

    چرا این از کف «تعداد در روز» بهتر است: تعداد سیگنال مستقیماً تابع کف است،
    پس کالیبره‌کردن کف روی تعداد = دایره‌ی باطل (کف را عوض کن، تعداد عوض شود،
    کف را دوباره تنظیم کن). `k × ATR روزانه` مستقل از تعداد سیگنال است، با
    نوسان بازار بزرگ و کوچک می‌شود، و قابل مقایسه بین سال‌هاست.
    """
    d1 = aggregate_tf(bars, atr_tf)
    if len(d1) < atr_period + 5:
        return 0.0
    a = atr_series(d1, atr_period)[atr_period:]
    vals = [x for x in a if x > 0]
    return round(k * statistics.median(vals), 3) if vals else 0.0


# ═══════════════════════════ ۴) تشخیص شلیک (کندل انفجاری) ═══════════════════════════

def detect_ignition(bars: list[dict], mult: float = DEFAULT_MULT,
                    min_move: float = 0.0, look: int = LOOK) -> list[dict]:
    """همان الگوریتم `detect_ignition` (علّی و بدون نگاه به آینده) + فیلدهای اضافی.

    آستانه‌ها: دامنه‌ی کندل ≥ mult×میانه‌ی دامنه‌ی ۶۰ کندل قبل، یا جهش close
    ≥ mult×میانه‌ی |تغییر| — با کف مطلق `min_move`.
    """
    n = len(bars)
    if n < 20:
        return []
    rng = [b["h"] - b["l"] for b in bars]
    chg = [0.0] + [abs(bars[i]["c"] - bars[i - 1]["c"]) for i in range(1, n)]
    rmed = rolling_median_series(rng, look)
    cmed = rolling_median_series(chg, look)
    spots = []
    for i in range(20, n):
        r_med, c_med = rmed[i], cmed[i]
        if r_med <= 0 or c_med <= 0:
            continue
        r_need = max(mult * r_med, min_move)
        c_need = max(mult * c_med, min_move)
        move = bars[i]["c"] - bars[i]["o"]
        by_range = rng[i] >= r_need
        by_jump = chg[i] >= c_need and abs(move) >= 0.3 * rng[i]
        if not (by_range or by_jump):
            continue
        if abs(move) >= 0.3 * rng[i]:
            side = 1 if move > 0 else -1
        else:
            bear_wick = bars[i]["h"] - max(bars[i]["o"], bars[i]["c"])
            bull_wick = min(bars[i]["o"], bars[i]["c"]) - bars[i]["l"]
            side = 1 if bull_wick > bear_wick else -1
        spots.append({"i": i, "ts": bars[i]["ts"], "side": side,
                      "range": rng[i], "rng_x": rng[i] / r_med, "chg_x": chg[i] / c_med})
    return spots


def count_waves_fixed(bars: list[dict], mult: float, min_move: float,
                      window: float = DEFAULT_WINDOW, max_dur: float = DEFAULT_MAX_DUR) -> dict:
    """شمارش موج با زیگزاگ — نسخه‌ی legacy روی داده‌ی واقعی ۲ تا ۵ موج در **سال**
    می‌شمارد چون `floor` از باگ افق بیرون می‌آید. اینجا افق درست است."""
    n = len(bars)
    if n < 20:
        return {"waves": 0, "trends": 0, "threshold": 0.0}
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    typ = typical_move_fixed(bars, window)
    floor = max(mult * typ, min_move)
    if floor <= 0:
        return {"waves": 0, "trends": 0, "threshold": 0.0}
    buf = floor * 0.75
    piv_i, piv_p = [0], [mids[0]]
    d = 0
    hi_i = hi_p = lo_i = lo_p = 0
    hi_p = lo_p = mids[0]
    for i in range(1, n):
        px = mids[i]
        if d >= 0:
            if px > hi_p:
                hi_i, hi_p = i, px
            if hi_p - px >= buf:
                if hi_i != piv_i[-1]:
                    piv_i.append(hi_i); piv_p.append(hi_p)
                d = -1
                lo_i, lo_p = i, px
                hi_i, hi_p = i, px
        if d <= 0:
            if px < lo_p:
                lo_i, lo_p = i, px
            if px - lo_p >= buf:
                if lo_i != piv_i[-1]:
                    piv_i.append(lo_i); piv_p.append(lo_p)
                d = 1
                hi_i, hi_p = i, px
                lo_i, lo_p = i, px
    end_i = hi_i if d >= 0 else lo_i
    end_p = hi_p if d >= 0 else lo_p
    if end_i != piv_i[-1]:
        piv_i.append(end_i); piv_p.append(end_p)
    waves = trends = 0
    for k in range(1, len(piv_i)):
        a, b = piv_i[k - 1], piv_i[k]
        mv = abs(piv_p[k] - piv_p[k - 1])
        if mv < floor:
            continue
        dur = ts[b] - ts[a]
        if dur <= max_dur:
            waves += 1
        else:
            trends += 1
    return {"waves": waves, "trends": trends, "threshold": round(floor, 4),
            "typical": round(typ, 4)}


# ═══════════════════════════ ۵) اندیکاتورهای موردنیاز واریانت‌ها ═══════════════════════════

def aggregate_tf(bars: list[dict], sec: int) -> list[dict]:
    out: list[dict] = []
    cur = None
    key = None
    for b in bars:
        k = int(b["ts"] // sec) * sec
        if k != key:
            if cur is not None:
                out.append(cur)
            cur = {"ts": k, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"]}
            key = k
        else:
            cur["h"] = max(cur["h"], b["h"])
            cur["l"] = min(cur["l"], b["l"])
            cur["c"] = b["c"]
    if cur is not None:
        out.append(cur)
    return out


def atr_series(bars: list[dict], period: int = 14) -> list[float]:
    """ATR وایلدر — علّی. `out[i]` فقط از کندل‌های ≤ i ساخته شده."""
    n = len(bars)
    out = [0.0] * n
    if n == 0:
        return out
    trs = [bars[0]["h"] - bars[0]["l"]]
    for i in range(1, n):
        pc = bars[i - 1]["c"]
        trs.append(max(bars[i]["h"] - bars[i]["l"], abs(bars[i]["h"] - pc), abs(bars[i]["l"] - pc)))
    acc = sum(trs[:period]) / period if n >= period else 0.0
    for i in range(n):
        if i < period:
            out[i] = acc
        else:
            acc = (acc * (period - 1) + trs[i]) / period
            out[i] = acc
    return out


def ema_series(vals: list[float], period: int) -> list[float]:
    out = []
    k = 2.0 / (period + 1.0)
    e = vals[0] if vals else 0.0
    for v in vals:
        e = v * k + e * (1 - k)
        out.append(e)
    return out


def map_tf_to_m1(bars: list[dict], tf_bars: list[dict], values: list[float]) -> list[float | None]:
    """برای هر کندل M1، مقدار آخرین کندل **بسته‌شده‌ی** تایم‌فریم بالاتر (بدون نگاه به آینده)."""
    idx = [b["ts"] for b in tf_bars]
    out: list[float | None] = []
    for b in bars:
        pos = bisect.bisect_right(idx, b["ts"]) - 1
        if pos < 1:
            out.append(None)
        else:
            out.append(values[pos - 1])  # کندل قبلی = بسته‌شده
    return out


# ═══════════════════════════ ۶) شبیه‌ساز معامله ═══════════════════════════

@dataclass
class Costs:
    spread: float = 0.30           # کل اسپرد به واحد قیمت (XAUUSD_i معمول ۰.۲–۰.۴)
    commission_per_lot: float = 7.0
    usd_per_point: float = 100.0   # ارزش ۱ واحد قیمت برای ۱ لات (XAUUSD = 100 اونس)

    @property
    def half_spread(self) -> float:
        return self.spread / 2.0

    @property
    def commission_price(self) -> float:
        return self.commission_per_lot / self.usd_per_point


@dataclass
class Variant:
    name: str
    # استاپ
    stop_mode: str = "range"       # range | atr
    stop_mult: float = 1.2         # range: ضریب دامنه‌ی کندل شلیک / atr: ضریب ATR
    stop_atr_tf: int = 300
    stop_atr_period: int = 14
    # ورود
    entry_mode: str = "close"      # close (کندل بعد) | pullback
    pullback_frac: float = 0.5
    pullback_wait: int = 15        # کندل
    # فیلترها
    htf_filter: bool = False       # هم‌جهتی با EMA روی تایم‌فریم بالاتر
    htf_tf: int = 900
    htf_ema: int = 50
    htf_slope_bars: int = 4
    session_block: tuple[int, ...] = ()   # ساعات UTC ممنوع برای ورود
    session_flat_hour: int | None = None  # ساعت UTC که پوزیشن‌ها بسته می‌شوند
    # خروج
    exit_mode: str = "giveback"    # giveback (۵۰٪ اوج) | chandelier | fixed
    giveback: float = 0.5
    chand_mult: float = 3.0
    chand_atr_tf: int = 300
    be_at_r: float | None = None   # استاپ به نقطه‌ی سربه‌سر در +xR
    tp_r: float | None = None
    max_hold: float = 300.0
    # مدیریت
    cooldown_after_exit: float = 60.0
    real_spread: bool = False      # اگر داده اسپرد هر کندل دارد، از همان استفاده کن
    months_block: tuple[int, ...] = ()   # ماه‌های میلادی که معامله نمی‌شود
    side_allow: tuple[int, ...] = (1, -1)  # فقط این جهت‌ها
    # واقع‌گرایی
    intrabar_stops: bool = True
    pay_costs: bool = True
    # گپ تقویمی: اگر بین دو کندل بیش از این (ثانیه) فاصله باشد، پوزیشن با
    # «گپ» بسته می‌شود و معامله‌ای روی همان گپ باز نمی‌شود. بدون این، یک
    # استاپ روی شنبه/یکشنبه‌ی تعطیل پر می‌شود و استراتژی سود کاذب می‌سازد.
    calendar_gap: float = 600.0


def simulate(bars: list[dict], spots: list[dict], v: Variant, risk_usd: float = 50.0,
             costs: Costs = Costs()) -> dict:
    """شبیه‌سازی تک‌پوزیشن با ورود در «کندل شلیک» و هزینه‌های واقعی.

    سود هر معامله بر حسب R (مضرب ریسک) است: pnl_R = side×(exit−entry)/stop_d.
    """
    n = len(bars)
    if n < 30 or not spots:
        return {"trades": [], "stats": {}}
    spreads = spread_series(bars, costs.spread) if getattr(v, "real_spread", False) else None
    spread_half = costs.half_spread if v.pay_costs else 0.0
    comm = costs.commission_price if v.pay_costs else 0.0

    # اندیکاتورها فقط اگر لازم باشند
    atr_stop = None
    if v.stop_mode == "atr":
        tf = aggregate_tf(bars, v.stop_atr_tf)
        a = atr_series(tf, v.stop_atr_period)
        atr_stop = map_tf_to_m1(bars, tf, a)
    atr_exit = None
    if v.exit_mode == "chandelier":
        tf2 = aggregate_tf(bars, v.chand_atr_tf)
        a2 = atr_series(tf2, v.stop_atr_period)
        atr_exit = map_tf_to_m1(bars, tf2, a2)
    htf_ok = None
    if v.htf_filter:
        tf3 = aggregate_tf(bars, v.htf_tf)
        closes = [b["c"] for b in tf3]
        e = ema_series(closes, v.htf_ema)
        # جهت: موقعیت قیمت نسبت به EMA + شیب EMA در چند کندل
        sig = []
        for k in range(len(tf3)):
            if k < v.htf_slope_bars:
                sig.append(0)
                continue
            slope = e[k] - e[k - v.htf_slope_bars]
            s = 0
            if closes[k] > e[k] and slope > 0:
                s = 1
            elif closes[k] < e[k] and slope < 0:
                s = -1
            sig.append(s)
        htf_ok = map_tf_to_m1(bars, tf3, sig)

    trades = []
    cooldown_until = -1e18
    hour_of = lambda t: datetime.fromtimestamp(t, tz=timezone.utc).hour

    for sp in spots:
        i = sp["i"]
        side = sp["side"]
        t_i = bars[i]["ts"]
        if t_i < cooldown_until:
            continue
        if v.session_block and hour_of(t_i) in v.session_block:
            continue
        if v.months_block and datetime.fromtimestamp(t_i, tz=timezone.utc).month in v.months_block:
            continue
        if side not in v.side_allow:
            continue
        if htf_ok is not None:
            s = htf_ok[i]
            if s is None or s == 0 or s != side:
                continue

        if i > 0 and bars[i]["ts"] - bars[i - 1]["ts"] > v.calendar_gap:
            continue  # سیگنالِ اولین کندلِ بازگشت از گپ = اثر گپ، نه موج
        b = bars[i]
        rng = max(b["h"] - b["l"], 2 * costs.spread)
        if v.stop_mode == "atr":
            a = atr_stop[i] if atr_stop else 0.0
            if not a:
                continue
            stop_d = max(v.stop_mult * a, 2 * costs.spread)
        else:
            stop_d = max(v.stop_mult * rng, 2 * costs.spread)
        if stop_d <= 0:
            continue

        # ── ورود ──
        if spreads is not None:
            spread_half = spreads[i] * 0.5
        if v.entry_mode == "close":
            j = i + 1
            if j >= n:
                continue
            entry = bars[j]["o"] + side * spread_half
            fill_i = j
        else:  # pullback: سفارش لیمیت روی درصدی از دامنه‌ی کندل شلیک
            limit = b["c"] - side * v.pullback_frac * rng
            entry = None
            fill_i = None
            for k in range(i + 1, min(n, i + 1 + v.pullback_wait)):
                bk = bars[k]
                if side == 1:
                    if bk["l"] <= limit - spread_half:
                        entry = min(limit, bk["o"]) + side * spread_half
                        fill_i = k
                        break
                    if bk["l"] <= b["c"] - stop_d:  # استاپ خورده قبل از پر شدن
                        break
                else:
                    if bk["h"] >= limit + spread_half:
                        entry = max(limit, bk["o"]) + side * spread_half
                        fill_i = k
                        break
                    if bk["h"] >= b["c"] + stop_d:
                        break
            if entry is None:
                continue
        if v.session_block and hour_of(bars[fill_i]["ts"]) in v.session_block:
            continue

        stop = entry - side * stop_d
        best = entry
        exit_px = None
        reason = "eof"
        j = fill_i
        mfe = 0.0
        while j < n:
            bk = bars[j]
            hi, lo, cl = bk["h"], bk["l"], bk["c"]
            if j > fill_i and bk["ts"] - bars[j - 1]["ts"] > v.calendar_gap:
                # پر شدن استاپ داخل گپ غیرممکن است؛ خروج روی open بعد از گپ
                exit_px, reason = bk["o"], "gap"
                break
            if v.intrabar_stops:
                # بدبینانه: داخل کندل اول استاپ، بعد تریل
                if side == 1:
                    if lo <= stop:
                        exit_px = min(stop, bk["o"])
                        reason = "stop"
                        break
                    best = max(best, hi)
                else:
                    if hi >= stop:
                        exit_px = max(stop, bk["o"])
                        reason = "stop"
                        break
                    best = min(best, lo)
            else:
                if side == 1:
                    if cl <= stop:
                        exit_px, reason = stop, "stop"
                        break
                    best = max(best, cl)
                else:
                    if cl >= stop:
                        exit_px, reason = stop, "stop"
                        break
                    best = min(best, cl)
            gain = side * (best - entry)
            mfe = max(mfe, gain)
            # تارگت
            if v.tp_r is not None and gain >= v.tp_r * stop_d:
                exit_px = entry + side * v.tp_r * stop_d
                reason = "target"
                break
            # سربه‌سر قفل‌شده
            if v.be_at_r is not None and gain >= v.be_at_r * stop_d:
                stop = max(stop, entry) if side == 1 else min(stop, entry)
            # تریل
            if v.exit_mode == "giveback":
                if gain >= max(2 * costs.spread, 0.5 * rng) and (gain - side * (cl - entry)) >= v.giveback * gain:
                    exit_px, reason = cl, "trail"
                    break
            elif v.exit_mode == "none":
                pass  # فقط استاپ و خروج زمانی
            elif v.exit_mode == "chandelier":
                a = atr_exit[j] if atr_exit else 0.0
                if a:
                    new_stop = best - side * v.chand_mult * a
                    stop = max(stop, new_stop) if side == 1 else min(stop, new_stop)
            if bars[j]["ts"] - bars[fill_i]["ts"] >= v.max_hold:
                exit_px, reason = cl, "timeout"
                break
            if v.session_flat_hour is not None and hour_of(bars[j]["ts"]) == v.session_flat_hour:
                exit_px, reason = cl, "session"
                break
            j += 1
        if exit_px is None:
            j = min(j, n - 1)
            exit_px, reason = bars[j]["c"], "eof"
        exit_px -= side * spread_half
        gross_R = side * (exit_px - entry) / stop_d
        cost_R = (2 * spread_half + comm) / stop_d if v.pay_costs else 0.0
        # spread دوبار حساب نشود: نیم‌اسپرد قبلاً در entry/exit اعمال شد
        net_R = gross_R - (comm / stop_d if v.pay_costs else 0.0)
        trades.append({
            "entry_ts": bars[fill_i]["ts"], "exit_ts": bars[j]["ts"], "side": side,
            "entry": entry, "exit": exit_px, "stop_d": stop_d,
            "R": net_R, "pnl": net_R * risk_usd, "reason": reason,
            "mfe_R": mfe / stop_d if stop_d else 0.0,
            "hold_s": bars[j]["ts"] - bars[fill_i]["ts"],
            "hour": hour_of(t_i),
        })
        cooldown_until = bars[j]["ts"] + v.cooldown_after_exit

    return {"trades": trades, "stats": trade_stats(trades)}


def trade_stats(trades: list[dict], risk_usd: float = 50.0) -> dict:
    if not trades:
        return {"n": 0, "net_usd": 0.0, "net_R": 0.0, "pf": 0.0, "win_pct": 0.0,
                "expectancy_R": 0.0, "max_dd_usd": 0.0, "sharpe_ish": 0.0, "avg_win_R": 0.0,
                "avg_loss_R": 0.0, "median_stop_d": 0.0, "median_mfe_R": 0.0}
    Rs = [t["R"] for t in trades]
    gp = sum(r for r in Rs if r > 0)
    gl = -sum(r for r in Rs if r <= 0)
    wins = [r for r in Rs if r > 0]
    losses = [r for r in Rs if r <= 0]
    # دراوداون روی منحنی سود دلاری
    eq = 0.0
    peak = 0.0
    dd = 0.0
    for r in Rs:
        eq += r * risk_usd
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    sd = statistics.pstdev(Rs) if len(Rs) > 1 else 0.0
    return {
        "n": len(Rs),
        "net_usd": round(sum(Rs) * risk_usd, 2),
        "net_R": round(sum(Rs), 3),
        "pf": round(gp / gl, 3) if gl > 0 else (999.0 if gp > 0 else 0.0),
        "win_pct": round(100.0 * len(wins) / len(Rs), 1),
        "expectancy_R": round(sum(Rs) / len(Rs), 4),
        "max_dd_usd": round(dd, 2),
        "sharpe_ish": round((sum(Rs) / len(Rs)) / sd, 3) if sd > 0 else 0.0,
        "avg_win_R": round(sum(wins) / len(wins), 3) if wins else 0.0,
        "avg_loss_R": round(sum(losses) / len(losses), 3) if losses else 0.0,
        "median_stop_d": round(statistics.median(t.get("stop_d", 0.0) for t in trades), 3),
        "median_mfe_R": round(statistics.median(t.get("mfe_R", 0.0) for t in trades), 3),
        "reasons": {r: sum(1 for t in trades if t["reason"] == r)
                    for r in sorted({t["reason"] for t in trades})},
        "median_hold_min": round(statistics.median(t.get("hold_s", 0.0) for t in trades) / 60.0, 1),
    }


def monthly(trades: list[dict]) -> list[dict]:
    buckets: dict[str, list[float]] = {}
    for t in trades:
        k = datetime.fromtimestamp(t["exit_ts"], tz=timezone.utc).strftime("%Y-%m")
        buckets.setdefault(k, []).append(t["R"])
    return [{"month": k, "n": len(v), "R": round(sum(v), 2),
             "wr": round(100.0 * sum(1 for r in v if r > 0) / len(v), 1)}
            for k, v in sorted(buckets.items())]


def max_consecutive_losses(trades: list[dict]) -> int:
    best = cur = 0
    for t in trades:
        if t["R"] <= 0:
            cur += 1
            best = max(best, cur)
        else:
            cur = 0
    return best


# ═══════════════════════════ ۷) خروجی‌های CLI ═══════════════════════════

def cmd_bugs(args) -> None:
    bars = load_mt5_csv(args.csv)
    days = (bars[-1]["ts"] - bars[0]["ts"]) / 86400.0
    print(f"data: {args.csv}  bars={len(bars):,}  days={days:.0f}")
    print(f"  range: {datetime.fromtimestamp(bars[0]['ts'], tz=timezone.utc):%Y-%m-%d}"
          f" → {datetime.fromtimestamp(bars[-1]['ts'], tz=timezone.utc):%Y-%m-%d}")

    hs = horizon_stats(bars, DEFAULT_WINDOW)
    print(f"\n[B-01] افق واقعی اندازه‌گیری در typical_move (هدف: ۱ دقیقه):")
    print(f"  p05={hs['p05_min']:.0f}min  p50={hs['p50_min']:.0f}min  "
          f"p95={hs['p95_min']:.0f}min  max={hs['max_min']:.0f}min  n={hs['n']:,}")

    legacy_typ = typical_move_legacy(bars)
    fixed_typ = typical_move_fixed(bars)
    print(f"  typical_move legacy={legacy_typ:.2f} $   fixed={fixed_typ:.2f} $")
    print(f"  (نسبت خطا: ×{legacy_typ / fixed_typ:.0f})" if fixed_typ else "")

    legacy_floor = suggest_floor_fixed(bars, DEFAULT_WINDOW, 10.0) * DEFAULT_MULT  # legacy = fixed*mult
    fixed_floor = suggest_floor_fixed(bars, DEFAULT_WINDOW, 10.0)
    print(f"\n[B-02] کف خودکار (min_move) — legacy={legacy_floor:.2f}$  "
          f"fixed={fixed_floor:.2f}$  (mult={DEFAULT_MULT} دو بار ضرب می‌شد)")

    for label, mm in (("legacy", legacy_floor), ("fixed", fixed_floor), ("بدون کف", 0.0)):
        spots = detect_ignition(bars, DEFAULT_MULT, mm if label != "بدون کف" else 0.01)
        print(f"  سیگنال شلیک با آستانه‌ی {label:8s}: {len(spots):,} "
              f"({len(spots) / max(days, 1):.2f} در روز)")

    legacy_waves = count_waves_fixed(bars, DEFAULT_MULT, legacy_floor)
    fixed_waves = count_waves_fixed(bars, DEFAULT_MULT, fixed_floor)
    print(f"\n[B-03] شمارش موج: legacy={legacy_waves['waves']} موج / {legacy_waves['trends']} روند"
          f"   fixed={fixed_waves['waves']} موج / {fixed_waves['trends']} روند")

    spots = detect_ignition(bars, DEFAULT_MULT, fixed_floor)
    legacy_v = Variant(name="legacy-equivalent", intrabar_stops=False, pay_costs=False,
                       exit_mode="giveback", giveback=0.5)
    real_v = Variant(name="realistic")
    for v in (legacy_v, real_v):
        res = simulate(bars, spots, v, risk_usd=args.risk)
        s = res["stats"]
        print(f"\n  [{v.name}] n={s['n']} net=${s['net_usd']} PF={s['pf']} "
              f"WR={s['win_pct']}% expR={s['expectancy_R']} DD=${s['max_dd_usd']}")
        print(f"     reasons={s.get('reasons')} median stop={s['median_stop_d']} "
              f"median MFE={s['median_mfe_R']}R")


# پارامترهای کف‌گذاری روی خط فرمان قابل تغییرند
K = 0.10  # k × میانه ATR روزانه

VARIANTS: dict[str, Variant] = {
    "base": Variant(name="base"),
    "base_real_spread": Variant(name="base_real_spread", real_spread=True),
    "no_costs": Variant(name="no_costs", pay_costs=False),
    "costs_no_intrabar": Variant(name="costs_no_intrabar", intrabar_stops=False),
    "no_costs_no_intrabar_no_gap": Variant(name="naked", intrabar_stops=False,
                                           pay_costs=False, calendar_gap=1e9),
    "atr_stop_1.0": Variant(name="atr_stop_1.0", stop_mode="atr", stop_mult=1.0),
    "atr_stop_1.5": Variant(name="atr_stop_1.5", stop_mode="atr", stop_mult=1.5),
    "atr_stop_2.0": Variant(name="atr_stop_2.0", stop_mode="atr", stop_mult=2.0),
    "atr_stop_3.0": Variant(name="atr_stop_3.0", stop_mode="atr", stop_mult=3.0),
    "pullback_38": Variant(name="pullback_38", entry_mode="pullback", pullback_frac=0.382),
    "pullback_50": Variant(name="pullback_50", entry_mode="pullback", pullback_frac=0.5),
    "pullback_62": Variant(name="pullback_62", entry_mode="pullback", pullback_frac=0.618),
    "htf_m15": Variant(name="htf_m15", htf_filter=True, htf_tf=900),
    "htf_h1": Variant(name="htf_h1", htf_filter=True, htf_tf=3600),
    "chand_2atr": Variant(name="chand_2atr", exit_mode="chandelier", chand_mult=2.0),
    "chand_3atr": Variant(name="chand_3atr", exit_mode="chandelier", chand_mult=3.0),
    "chand_4atr": Variant(name="chand_4atr", exit_mode="chandelier", chand_mult=4.0),
    "be_at_1r": Variant(name="be_at_1r", be_at_r=1.0),
    "tp_1r": Variant(name="tp_1r", tp_r=1.0),
    "tp_2r": Variant(name="tp_2r", tp_r=2.0),
    "tp_3r": Variant(name="tp_3r", tp_r=3.0),
    "hold_15m": Variant(name="hold_15m", max_hold=900.0),
    "hold_60m": Variant(name="hold_60m", max_hold=3600.0),
    "hold_180m": Variant(name="hold_180m", max_hold=10800.0),
    "hold_30m": Variant(name="hold_30m", max_hold=1800.0),
    # خروج فقط با استاپ/زمان — بدون تریل
    "pure_5m": Variant(name="pure_5m", exit_mode="none", max_hold=300.0),
    "pure_30m": Variant(name="pure_30m", exit_mode="none", max_hold=1800.0),
    "pure_60m": Variant(name="pure_60m", exit_mode="none", max_hold=3600.0),
    "pure_180m": Variant(name="pure_180m", exit_mode="none", max_hold=10800.0),
    # ترکیب خروج زمانی + فیلترهای جهت
    "pure60_atr1_htf": Variant(name="pure60_atr1_htf", exit_mode="none", max_hold=3600.0,
                               stop_mode="atr", stop_mult=1.0, htf_filter=True),
    "pure60_htf": Variant(name="pure60_htf", exit_mode="none", max_hold=3600.0, htf_filter=True),
    "pure60_london_sell": Variant(name="pure60_london_sell", exit_mode="none", max_hold=3600.0,
                                  session_block=(0, 1, 2, 3, 4, 5, 6, 17, 18, 19, 20, 21, 22, 23)),
    "sell_only": Variant(name="sell_only", side_allow=(-1,)),
    "pure180_sell_london": Variant(name="pure180_sell_london", exit_mode="none", max_hold=10800.0,
                                   side_allow=(-1,), session_block=(0,1,2,3,4,5,6,17,18,19,20,21,22,23)),
    "no_rollover": Variant(name="no_rollover", session_block=(21, 22, 23)),
    "no_asia": Variant(name="no_asia", session_block=(0, 1, 2, 3, 4, 5)),
    "only_london_ny": Variant(name="only_london_ny", session_block=(0, 1, 2, 3, 4, 5, 6, 20, 21, 22, 23)),
    "flat_2100": Variant(name="flat_2100", session_flat_hour=21),
    # ترکیب‌های «تک‌تغییر روی base»
    "atr1.0_htf": Variant(name="atr1.0_htf", stop_mode="atr", stop_mult=1.0, htf_filter=True),
    "atr1.0_pull": Variant(name="atr1.0_pull", stop_mode="atr", stop_mult=1.0,
                           entry_mode="pullback", pullback_frac=0.5),
    "atr1.0_htf_pull": Variant(name="atr1.0_htf_pull", stop_mode="atr", stop_mult=1.0,
                               htf_filter=True, entry_mode="pullback", pullback_frac=0.5),
    "atr1.0_htf_chand": Variant(name="atr1.0_htf_chand", stop_mode="atr", stop_mult=1.0,
                                htf_filter=True, exit_mode="chandelier", chand_mult=3.0),
    "atr1.0_htf_pull_chand": Variant(name="atr1.0_htf_pull_chand", stop_mode="atr", stop_mult=1.0,
                                     htf_filter=True, entry_mode="pullback", pullback_frac=0.5,
                                     exit_mode="chandelier", chand_mult=3.0),
    "atr1.0_htf_chand_be": Variant(name="atr1.0_htf_chand_be", stop_mode="atr", stop_mult=1.0,
                                   htf_filter=True, exit_mode="chandelier", chand_mult=3.0,
                                   be_at_r=1.0),
}


def cmd_sweep(args) -> None:
    files = [p for p in (args.csv_a, args.csv_b, args.csv_c, args.csv_d) if p]
    if not files:
        raise SystemExit("give at least --csv-a")
    names = [n for n in (args.variants or "base").split(",") if n in VARIANTS]
    if not names:
        print(f"unknown variant(s). available:\n  {', '.join(VARIANTS)}")
        return
    rows = []
    for path in files:
        bars = load_mt5_csv(path)
        if args.floor == "atr":
            mm = vol_floor(bars, args.k)
        else:
            mm = suggest_floor_fixed(bars, DEFAULT_WINDOW, args.target_per_day)
        spots = detect_ignition(bars, args.mult, mm)
        costs = Costs(spread=args.cost_spread, commission_per_lot=args.cost_comm)
        label = Path(path).stem
        print(f"\n=== {label}: {len(bars):,} bars · floor={mm:.2f}$ · "
              f"signals={len(spots):,} ({len(spots) / max(1, (bars[-1]['ts'] - bars[0]['ts']) / 86400):.2f}/day) ===",
              flush=True)
        print(f"{'variant':22s} {'n':>5s} {'net$':>9s} {'PF':>6s} {'WR%':>6s} "
              f"{'expR':>7s} {'DD$':>8s} {'maxLS':>5s} {'stop':>6s} {'MFE':>5s}")
        for nm in names:
            v = VARIANTS[nm]
            res = simulate(bars, spots, v, risk_usd=args.risk, costs=costs)
            s = res["stats"]
            ml = max_consecutive_losses(res["trades"])
            print(f"{nm:22s} {s['n']:5d} {s['net_usd']:9.0f} {s['pf']:6.2f} {s['win_pct']:6.1f} "
                  f"{s['expectancy_R']:7.3f} {s['max_dd_usd']:8.0f} {ml:5d} "
                  f"{s['median_stop_d']:6.2f} {s['median_mfe_R']:5.2f}", flush=True)
            rows.append({"file": label, "variant": nm, **{k: s.get(k) for k in (
                "n", "net_usd", "pf", "win_pct", "expectancy_R", "max_dd_usd",
                "median_stop_d", "median_mfe_R")}, "max_consec_losses": ml})
        if args.monthly_base:
            base = simulate(bars, spots, VARIANTS["base"], risk_usd=args.risk, costs=costs)
            print("\n  ماه‌به‌ماه (base):")
            for m in monthly(base["trades"]):
                print(f"    {m['month']}  n={m['n']:3d}  R={m['R']:+6.2f}  wr={m['wr']:5.1f}%")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print(f"\nwritten: {args.json}")


# ═══════════════════════════ ۸) اسکن لبه (edge scan) ═══════════════════════════
#
# سؤال بنیادی: بعد از یک کندل شلیک، میانگین حرکت ۵/۱۵/۳۰/۶۰ دقیقه‌ی بعد در
# جهت سیگنال چقدر است؟ اگر این عدد از هزینه‌ی رفت‌وبرگشت کمتر باشد، هیچ
# ترکیبی از استاپ/تریل/تارگت نمی‌تواند سود سازد. این اسکن قبل از هر طراحی
# لایه‌ی خروج انجام می‌شود.

def edge_scan(bars: list[dict], spots: list[dict], horizons=(5, 15, 30, 60, 180),
              costs: Costs = Costs(), min_stop_atr: float = 0.0) -> list[dict]:
    n = len(bars)
    ts = [b["ts"] for b in bars]
    closes = [b["c"] for b in bars]
    cost_px = costs.spread + costs.commission_price   # رفت‌وبرگشت کامل
    rows = []
    for side in (+1, -1):
        for h in horizons:
            vals = []
            for sp in spots:
                if sp["side"] != side:
                    continue
                i = sp["i"]
                j = i + h
                if j >= n:
                    continue
                if ts[j] - ts[i] > h * 60 * 3:   # گپ تقویمی
                    continue
                vals.append(side * (closes[j] - closes[i]))
            if not vals:
                continue
            mean = statistics.mean(vals)
            sd = statistics.pstdev(vals) if len(vals) > 1 else 0.0
            t = mean / (sd / math.sqrt(len(vals))) if sd > 0 else 0.0
            rows.append({"side": side, "hold_min": h, "n": len(vals),
                         "mean_$": round(mean, 3),
                         "net_$": round(mean - cost_px, 3),
                         "hit_pct": round(100.0 * sum(1 for v in vals if v > 0) / len(vals), 1),
                         "t": round(t, 2),
                         "breakeven_needed": round(cost_px, 3)})
    return rows


def _day_anchors(bars: list[dict]) -> tuple[list[float | None], list[float | None]]:
    """(close روز قبل, open روز جاری) برای هر کندل — علّی، بدون نگاه به آینده."""
    prev_close: list[float | None] = [None] * len(bars)
    day_open: list[float | None] = [None] * len(bars)
    cur_day = None
    pc = None
    od = None
    for i, b in enumerate(bars):
        d = datetime.fromtimestamp(b["ts"], tz=timezone.utc).date()
        if d != cur_day:
            if od is not None:
                pc = last_close
            cur_day = d
            od = b["o"]
            prev_close[i] = pc
            day_open[i] = od
            last_close = b["c"]
            continue
        prev_close[i] = pc
        day_open[i] = od
        last_close = b["c"]
    return prev_close, day_open


def edge_conditional(bars: list[dict], spots: list[dict], hold_min: int = 60,
                     costs: Costs = Costs()) -> list[dict]:
    """لبه را به شرط‌های ساده تفکیک می‌کند: سشن، جهت، قدرت سیگنال، هم‌جهتی روزانه."""
    n = len(bars)
    ts = [b["ts"] for b in bars]
    closes = [b["c"] for b in bars]
    pc, od = _day_anchors(bars)
    cost_px = costs.spread + costs.commission_price
    groups: dict[tuple, list[float]] = {}
    for sp in spots:
        i = sp["i"]
        j = i + hold_min
        if j >= n or ts[j] - ts[i] > hold_min * 60 * 3:
            continue
        side = sp["side"]
        fwd = side * (closes[j] - closes[i])
        h = datetime.fromtimestamp(ts[i], tz=timezone.utc).hour
        sess = ("asia" if 0 <= h < 7 else "london" if 7 <= h < 12 else
                "overlap" if 12 <= h < 17 else "ny" if 17 <= h < 21 else "rollover")
        strength = ("weak" if sp["rng_x"] < 2 else "mid" if sp["rng_x"] < 4 else "strong")
        trend = "na"
        if pc[i] is not None:
            trend = "with" if (closes[i] - pc[i]) * side > 0 else "against"
        for key in (("all",),
                    ("side", "buy" if side > 0 else "sell"),
                    ("sess", sess),
                    ("side+sess", f"{'buy' if side > 0 else 'sell'}/{sess}"),
                    ("strength", strength),
                    ("trend", trend),
                    ("sess+trend", f"{sess}/{trend}")):
            groups.setdefault(key, []).append(fwd)
    out = []
    for k, v in groups.items():
        if len(v) < 40:
            continue
        mean = statistics.mean(v)
        sd = statistics.pstdev(v) if len(v) > 1 else 0.0
        out.append({"group": "/".join(k), "n": len(v), "mean": round(mean, 3),
                    "net": round(mean - cost_px, 3),
                    "t": round(mean / (sd / math.sqrt(len(v))), 2) if sd > 0 else 0.0})
    return sorted(out, key=lambda r: -r["net"])


def cmd_edge_cond(args) -> None:
    files = [p for p in (args.csv_a, args.csv_b, args.csv_c) if p]
    for hold in (15, 60, 180):
        print(f"\n######## forward {hold} min ########")
        agg: dict[str, list[dict]] = {}
        for path in files:
            bars = load_mt5_csv(path)
            mm = vol_floor(bars, args.k)
            spots = detect_ignition(bars, args.mult, mm)
            rows = edge_conditional(bars, spots, hold, Costs(spread=args.cost_spread,
                                                             commission_per_lot=args.cost_comm))
            print(f"\n-- {Path(path).stem}")
            print(f"{'group':26s} {'n':>6s} {'gross$':>8s} {'net$':>8s} {'t':>6s}")
            for r in rows:
                print(f"{r['group']:26s} {r['n']:6d} {r['mean']:8.3f} {r['net']:8.3f} {r['t']:6.2f}")
                agg.setdefault(r["group"], []).append(r)
        print(f"\n-- پایداری بین سه سال (گروه‌هایی که در هر سه سال n≥40 دارند)")
        print(f"{'group':26s} {'yrs':>4s} {'net$اول':>9s} {'net$دوم':>9s} {'net$سوم':>9s} {'میانگین':>8s}")
        for g, rs in sorted(agg.items()):
            if len(rs) < len(files):
                continue
            nets = [r["net"] for r in rs]
            print(f"{g:26s} {len(rs):4d} " + " ".join(f"{x:9.3f}" for x in nets) +
                  f" {statistics.mean(nets):8.3f}")


def cmd_edge(args) -> None:
    for path in [p for p in (args.csv_a, args.csv_b, args.csv_c) if p]:
        bars = load_mt5_csv(path)
        mm = vol_floor(bars, args.k)
        spots = detect_ignition(bars, args.mult, mm)
        costs = Costs(spread=args.cost_spread, commission_per_lot=args.cost_comm)
        days = (bars[-1]["ts"] - bars[0]["ts"]) / 86400.0
        print(f"\n=== {Path(path).stem}: {len(bars):,} bars · floor={mm:.2f}$ · "
              f"{len(spots):,} signals ({len(spots)/max(days,1):.1f}/day) · "
              f"round-trip cost=${costs.spread + costs.commission_price:.3f} ===")
        print(f"{'side':6s} {'hold':>5s} {'n':>6s} {'mean$':>8s} {'net$':>8s} {'hit%':>6s} {'t':>6s}")
        for r in edge_scan(bars, spots, costs=costs):
            side = "buy" if r["side"] > 0 else "sell"
            print(f"{side:6s} {r['hold_min']:4d}m {r['n']:6d} {r['mean_$']:8.3f} "
                  f"{r['net_$']:8.3f} {r['hit_pct']:6.1f} {r['t']:6.2f}", flush=True)
        # همان اسکن، فقط سیگنال‌های قوی‌تر
        strong = [sp for sp in spots if sp["rng_x"] >= args.strong]
        if strong:
            print(f"  -- فقط سیگنال‌های قوی (rng_x ≥ {args.strong}): {len(strong):,} عدد")
            for r in edge_scan(bars, strong, costs=costs, horizons=(15, 60, 180)):
                side = "buy" if r["side"] > 0 else "sell"
                print(f"{side:6s} {r['hold_min']:4d}m {r['n']:6d} {r['mean_$']:8.3f} "
                      f"{r['net_$']:8.3f} {r['hit_pct']:6.1f} {r['t']:6.2f}", flush=True)


# ═══════════════════════════ ۹) آزمون کنترل ═══════════════════════════
#
# اگر «فروش در سشن آسیا بعد از سیگنال» سود می‌دهد، باید بفهمیم سود از
# *سیگنال* است یا فقط از *سشن*. کنترل: همان معامله ولی با ورود در هر دقیقه‌ی
# تصادفیِ همان سشن (بدون سیگنال). اگر کنترل هم همان سود را بدهد، آشکارساز
# شلیک هیچ ارزش افزوده‌ای ندارد.

def session_forward_baseline(bars: list[dict], hours: tuple[int, ...], side: int,
                             hold_min: int, costs: Costs = Costs(),
                             step: int = 7) -> dict:
    n = len(bars)
    ts = [b["ts"] for b in bars]
    closes = [b["c"] for b in bars]
    cost_px = costs.spread + costs.commission_price
    vals = []
    for i in range(0, n - hold_min - 1, step):
        h = datetime.fromtimestamp(ts[i], tz=timezone.utc).hour
        if h not in hours:
            continue
        j = i + hold_min
        if j >= n or ts[j] - ts[i] > hold_min * 60 * 3:
            continue
        vals.append(side * (closes[j] - closes[i]))
    if not vals:
        return {"n": 0}
    mean = statistics.mean(vals)
    sd = statistics.pstdev(vals) if len(vals) > 1 else 0.0
    return {"n": len(vals), "gross": round(mean, 3), "net": round(mean - cost_px, 3),
            "t": round(mean / (sd / math.sqrt(len(vals))), 2) if sd else 0.0}


def cmd_control(args) -> None:
    cases = [("asia 0-7 sell", (0, 1, 2, 3, 4, 5, 6), -1),
             ("london 7-12 sell", (7, 8, 9, 10, 11), -1),
             ("ny 17-21 buy", (17, 18, 19, 20), +1),
             ("all hours sell", tuple(range(24)), -1)]
    holds = (15, 60, 180)
    for path in [p for p in (args.csv_a, args.csv_b, args.csv_c) if p]:
        bars = load_mt5_csv(path)
        mm = vol_floor(bars, args.k)
        spots = detect_ignition(bars, args.mult, mm)
        costs = Costs(spread=args.cost_spread, commission_per_lot=args.cost_comm)
        print(f"\n=== {Path(path).stem} · cost ${costs.spread + costs.commission_price:.3f}")
        print(f"{'case':20s} {'hold':>5s} | {'BASELINE (any minute)':^34s} | {'AFTER SIGNAL':^34s}")
        print(f"{'':20s} {'':>5s} | {'n':>6s} {'net$':>8s} {'t':>6s} {'':>11s} | "
              f"{'n':>6s} {'net$':>8s} {'t':>6s} {'':>11s}")
        for label, hours, side in cases:
            for hold in holds:
                base = session_forward_baseline(bars, hours, side, hold, costs)
                sub = [sp for sp in spots if sp["side"] == side and
                       datetime.fromtimestamp(sp["ts"], tz=timezone.utc).hour in hours]
                sig = edge_scan(bars, sub, horizons=(hold,), costs=costs)
                sig = next((r for r in sig if r["side"] == side), None)
                bs = f"{base['n']:6d} {base['net']:8.3f} {base['t']:6.2f}" if base["n"] else " "*22
                ss = (f"{sig['n']:6d} {sig['net_$']:8.3f} {sig['t']:6.2f}"
                      if sig else " "*22)
                print(f"{label:20s} {hold:4d}m | {bs:34s} | {ss:34s}")




# ═══════════════════════════ ۱۰) دریافت داده ═══════════════════════════
#
# داده‌ی آزمون این گزارش اکسپورت M1 متاتریدر است. برای تکرار:
#   https://github.com/tiumbj/M1_XAUUSD  (DAT_MT_XAUUSD_M1_2023/2024/2025.csv)
# حداقل ۲۰۰٬۰۰۰ کندل و حداقل ۳۰ روز لازم است. فایل <60k کندل = «از نظر آماری
# تصمیم‌ساز نیست» و نباید برای انتخاب واریانت استفاده شود.


def cmd_data(args) -> None:
    p = Path(args.csv).expanduser()
    bars = load_mt5_csv(p)
    if not bars:
        raise SystemExit("هیچ کندلی خوانده نشد")
    ts = [b["ts"] for b in bars]
    gaps = [b2 - a for a, b2 in zip(ts, ts[1:])]
    big = [g for g in gaps if g > 900]
    uniq = len(set(ts))
    days = (ts[-1] - ts[0]) / 86400.0
    print(f"file        : {p}")
    print(f"bars        : {len(bars):,}")
    print(f"unique ts   : {uniq:,}  ({100.0 * uniq / len(bars):.1f}%)")
    print(f"range       : {datetime.fromtimestamp(ts[0], tz=timezone.utc):%Y-%m-%d %H:%M} → "
          f"{datetime.fromtimestamp(ts[-1], tz=timezone.utc):%Y-%m-%d %H:%M} UTC")
    print(f"days        : {days:.0f}")
    print(f"bar spacing : median {statistics.median(gaps):.0f}s · "
          f"max {max(gaps):.0f}s · gaps>15min: {len(big)}")
    print(f"median bar range: {statistics.median(b['h'] - b['l'] for b in bars):.3f}")
    print(f"vol floor k=0.10: ${vol_floor(bars, 0.10):.3f}")
    flags = []
    if uniq < 0.9 * len(bars):
        flags.append("زمان‌های تکراری زیاد — پارسر ساعت/تاریخ را از دست داده "
                     "(همان باگ B-01؛ فایل را با سرآمد ذخیره کن)")
    if days < 60:
        flags.append("کمتر از ۶۰ روز — برای انتخاب پارامتر کافی نیست")
    if len(bars) < 60_000:
        flags.append("کمتر از ۶۰ هزار کندل — نتیجه‌اش تصمیم‌ساز نیست")
    if max(gaps) > 4 * 86400:
        flags.append("گپ بیش از ۴ روز در داده")
    print("\nhealth:")
    print("\n".join(f"  ⚠ {f}" for f in flags) if flags else "  OK — داده برای آزمون مناسب است")


# ═══════════════════════════ ۱۱) اجرای استودیو در بستر پیش‌نمایش ═══════════════════════════
#
# استودیو خودش سرور نیست؛ فقط نشان می‌دهد پورت/هاست درست است. برای اجرای واقعی
# روی sample از داده‌ی موجود استفاده کن:
#   python3 scripts/champions_replay_studio.py --mt5-csv <file> --host 0.0.0.0 --port 8798


def main() -> int:
    ap = argparse.ArgumentParser(description="audit the wave/ignition engine on real M1 gold data")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bugs", help="reproduce the measurement bugs and their blast radius")
    b.add_argument("--csv", required=True)
    b.add_argument("--risk", type=float, default=50.0)
    b.set_defaults(func=cmd_bugs)

    s = sub.add_parser("sweep", help="run variants across multiple years")
    s.add_argument("--csv-a", required=True)
    s.add_argument("--csv-b")
    s.add_argument("--csv-c")
    s.add_argument("--csv-d")
    s.add_argument("--variants", default="base")
    s.add_argument("--mult", type=float, default=DEFAULT_MULT)
    s.add_argument("--target-per-day", type=float, default=10.0)
    s.add_argument("--floor", default="atr", choices=("atr", "count"),
                   help="atr = k×median daily ATR (recommended); count = legacy target-signals-per-day")
    s.add_argument("--k", type=float, default=K)
    s.add_argument("--cost-spread", type=float, default=0.30)
    s.add_argument("--cost-comm", type=float, default=7.0)
    s.add_argument("--risk", type=float, default=50.0)
    s.add_argument("--monthly-base", action="store_true")
    s.add_argument("--json", default="")
    s.set_defaults(func=cmd_sweep)

    e = sub.add_parser("edge", help="measure forward returns after ignition signals (the edge itself)")
    e.add_argument("--csv-a", required=True)
    e.add_argument("--csv-b")
    e.add_argument("--csv-c")
    e.add_argument("--mult", type=float, default=DEFAULT_MULT)
    e.add_argument("--k", type=float, default=K)
    e.add_argument("--strong", type=float, default=3.0)
    e.add_argument("--cost-spread", type=float, default=0.30)
    e.add_argument("--cost-comm", type=float, default=7.0)
    e.set_defaults(func=cmd_edge)

    ec = sub.add_parser("edge-cond", help="forward-return scan split by session/side/strength/trend")
    ec.add_argument("--csv-a", required=True)
    ec.add_argument("--csv-b")
    ec.add_argument("--csv-c")
    ec.add_argument("--mult", type=float, default=DEFAULT_MULT)
    ec.add_argument("--k", type=float, default=K)
    ec.add_argument("--cost-spread", type=float, default=0.30)
    ec.add_argument("--cost-comm", type=float, default=7.0)
    ec.set_defaults(func=cmd_edge_cond)

    ct = sub.add_parser("control", help="is the session 'edge' the signal or just the session?")
    ct.add_argument("--csv-a", required=True)
    ct.add_argument("--csv-b")
    ct.add_argument("--csv-c")
    ct.add_argument("--mult", type=float, default=DEFAULT_MULT)
    ct.add_argument("--k", type=float, default=K)
    ct.add_argument("--cost-spread", type=float, default=0.30)
    ct.add_argument("--cost-comm", type=float, default=7.0)
    ct.set_defaults(func=cmd_control)

    d = sub.add_parser("data", help="sanity-check an MT5 CSV before trusting any result")
    d.add_argument("--csv", required=True)
    d.set_defaults(func=cmd_data)

    a = ap.parse_args()
    a.func(a)
    return 0


if __name__ == "__main__":
    sys.exit(main())


