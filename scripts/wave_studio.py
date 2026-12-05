#!/usr/bin/env python3
"""استودیوی موج — داده‌ی آفلاین را روی وب می‌آورد، موج‌ها را می‌شمارد، و با
کشیدن موس روی یک ناحیه، داده‌ی همان ناحیه را برای کپی می‌دهد.

    python3 scripts/wave_studio.py --csv /path/xauusd_m1_year.csv --symbol XAUUSD_i --port 8797
    python3 scripts/wave_studio.py --ticks-dir ~/trade-mcp-live/logs --symbol XAUUSD_i
    python3 scripts/wave_studio.py --demo          # داده‌ی ساختگی، برای آزمون

صفحه در http://127.0.0.1:8797 بالا می‌آید.

سه چیز که این اپ می‌دهد و جای دیگری نبود:

  ۱) شمارش موج روز به روز — کدام روز موج داشت، چند تا، چقدر بزرگ، چه ساعتی.
     «امکان داره توی یه روز اصلا موج نباشه» اینجا ستون است، نه استثنا.

  ۲) کشیدن موس روی نمودار → همان بازه انتخاب می‌شود و متنِ داده‌ی خام
     (زمان، open، high، low، close، حجم) در کلیپ‌بورد کپی می‌شود، و همان
     بازه به موتور موج داده می‌شود تا بگوید در آن ناحیه چند موج هست.

  ۳) موتور موج (همان `spike_engine`) روی همان داده اجرا می‌شود و معامله‌های
     واقعی‌اش روی نمودار می‌آیند: نقطه توپر ورود، توخالی خروج، برچسب دلاری.

هیچ سفارشی نمی‌رود. ORDERS=0. هیچ چیزی روی سیستم زنده تغییر نمی‌کند.

فرمت‌های ورودی که می‌شناسد:
  * CSV متاتریدر: ستون‌های تاریخ/ساعت یا datetime، open high low close (volume)
  * CSV ساده: ts,open,high,low,close[,volume]
  * JSONL تیک: {ts|time|time_ms, bid, ask}
  * دایرکتوری s1_ticks_<SYMBOL>_*.jsonl
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import statistics
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

SCRIPT_VERSION = "2026-12-07.7"

# ── تایم‌فریم‌های قابل انتخاب ──
TFS: dict[str, int] = {
    "M1": 60, "M5": 300, "M15": 900, "M30": 1800,
    "H1": 3600, "H4": 14400, "D1": 86400,
}
MAX_SENT = 20000          # بیشتر از این، مرورگر کند می‌شود

# ── پارامترهای موج که از رابط کاربری قابل تغییرند ──
DEFAULT_MULT = 4.0
DEFAULT_WINDOW = 60.0
DEFAULT_MIN_MOVE = 0.0   # ۰ = خودکار از خود داده
DEFAULT_MULT = 4.0
DEFAULT_MAX_DUR = 600.0


# ═══════════════════════════ بارگذاری داده ═══════════════════════════

def _num(s: str) -> float | None:
    if s is None:
        return None
    s = s.strip().replace("\u200c", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_ts(raw: str) -> float | None:
    """هر قالبی که متاتریدر می‌دهد. بدون فرض منطقه‌ی محلی — UTC می‌گیریم."""
    raw = raw.strip()
    if not raw:
        return None
    # متاتریدر پیش‌فرض «YYYY.MM.DD» می‌دهد، ولی بعضی بروکرها و بعضی
    # تنظیمات «DD.MM.YYYY». ترتیب مهم است: قالب لهستانی با نقطه گذاشته
    # شد تا اول برده شود؛ اگر نبود، تاریخ ۰۳/۱۲/۲۰۲۶ به‌اشتباه سال ۱۷۹۶
    # خوانده می‌شد (همین باگ در تست ۹ پیدا شد).
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y.%m.%d", "%Y-%m-%d",
                # «2026.12.01 08:00:00» با نقطه و خط‌تیره قاطی — اکسپورت‌ها
                # هر ترکیبی می‌سازند
                "%Y.%m.%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
                "%Y.%m.%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S.%f",
                "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y",
                "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
                "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M",
                "%Y%m%d %H%M%S", "%Y%m%d"):
        try:
            dt = datetime.strptime(raw, fmt)
        except ValueError:
            continue
        # تاریخِ بی‌معنی را قبول نکن: ۱۷۹۶ یا ۲۱۰۰ یعنی قالب اشتباه بوده
        if not (1990 <= dt.year <= 2100):
            continue
        return dt.replace(tzinfo=timezone.utc).timestamp()
    try:
        return float(raw)
    except ValueError:
        return None


def _norm_head(h: str) -> str:
    """نام ستون را به شکل قابل مقایسه درمی‌آورد.

    BOM یونیکد (\ufeff) روی ستون اول می‌نشیند و بی‌صدا همه‌چیز را می‌شکند،
    پس حذف می‌شود. همین‌طور < > و " ' که بعضی اکسپورت‌ها می‌گذارند.
    """
    h = h.replace("\ufeff", "")
    h = h.strip().strip('<>"\' ').strip().lower()
    for ch in (" ", "_", "-", "."):
        h = h.replace(ch, "")
    return h


def _find_cols(head: list[str]) -> tuple[dict, bool]:
    """شماره‌ی ستون‌ها را از سرآمد پیدا می‌کند.

    هر چیزی که «time» یا «date» داشته باشد ستون زمان است — `time_utc`،
    `datetime`، `bar_time`، `Date`، همه. قبلاً فقط `time` و `date` دقیق
    شناخته می‌شدند، پس اکسپورت واقعی متاتریدر (`time_utc`) با KeyError
    می‌افتاد.
    """
    idx: dict[str, int] = {}
    pure_time = None
    for i, raw in enumerate(head):
        h = _norm_head(raw)
        if not h:
            continue
        if h in ("open", "o"):
            idx["open"] = i
        elif h in ("high", "h"):
            idx["high"] = i
        elif h in ("low", "l"):
            idx["low"] = i
        elif h in ("close", "c", "last"):
            idx["close"] = i
        elif h in ("volume", "vol", "tickvol", "tickvolume", "v", "spread",
                   "spreadpoints"):
            idx.setdefault("volume", i)
        elif h == "time":
            pure_time = i
        elif "time" in h or "date" in h or h in ("dt", "ts", "timestamp"):
            idx.setdefault("date", i)
    if pure_time is not None:
        # ستون «time» خالی وقتی ستون تاریخ هم هست = ساعت جدا
        if "date" in idx:
            idx["time"] = pure_time
        else:
            idx["date"] = pure_time
    return idx, bool(idx)


def load_csv_text(raw: bytes) -> tuple[list[dict], str]:
    """همان `load_csv` ولی از بایت — برای فایلی که از مرورگر آپلود می‌شود."""
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return [], "انکودینگ ناشناخته"
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], "خالی"
    # سرآمد را از میان ۳۰ خط اول پیدا کن، نه فقط خط اول — بعضی اکسپورت‌ها
    # چند خط عنوان دارند.
    for cut in range(0, min(30, len(lines))):
        delim = "\t" if "\t" in lines[cut] else (";" if ";" in lines[cut] else ",")
        probe = next(csv.reader([lines[cut]], delimiter=delim))
        idx, _ = _find_cols(probe)
        if "close" in idx and ("open" in idx or "high" in idx):
            lines = lines[cut:]
            break
    else:
        # سرآمدی نبود؟ با حدسِ ستون از روی شکل داده بخوان — اکسپورت بدون
        # سرآمد هم باید کار کند، وگرنه همان «خوانده نشد» تکرار می‌شود.
        pass
    tmp = "\n".join(lines)
    return _parse_candles(tmp)


def _parse_candles(text: str) -> tuple[list[dict], str]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    delim = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
    rdr = list(csv.reader(lines, delimiter=delim))
    return _rows_to_bars(rdr)


def _rows_to_bars(rdr: list[list[str]]) -> tuple[list[dict], str]:
    """ردیف‌های CSV → کندل. مشترکِ خواندن از فایل و از آپلود مرورگر."""
    if not rdr:
        return [], "خالی"
    rows: list[dict] = []
    idx, has_header = _find_cols(rdr[0])
    # سرآمد واقعی آن است که ستون قیمت داشته باشد؛ وگرنه ردیف اول داده است
    if not ("close" in idx and ("open" in idx or "high" in idx)):
        has_header = False
        idx = {}
    start = 1 if has_header else 0

    def num(row, k):
        c = idx.get(k)
        if c is None or c >= len(row):
            return None
        return _num(row[c])

    def stamp(row) -> float | None:
        """زمان ردیف، از هر ستونی که هست."""
        if idx.get("time") is not None and idx.get("date") is not None:
            d, t = idx["date"], idx["time"]
            if d < len(row) and t < len(row):
                v = _parse_ts(f"{row[d]} {row[t]}")
                if v is not None:
                    return v
        if idx.get("date") is not None and idx["date"] < len(row):
            v = _parse_ts(row[idx["date"]])
            if v is not None:
                return v
        # افتادن روی ستون اول/دوم — هرگز استثنا نده
        for j in (0, 1):
            if j < len(row):
                v = _parse_ts(row[j])
                if v is not None:
                    return v
        return None

    for row in rdr[start:]:
        if len(row) < 4:
            continue
        ts = stamp(row)
        if idx:
            o, h, l, c = num(row, "open"), num(row, "high"), num(row, "low"), num(row, "close")
            v = num(row, "volume") or 0.0
        else:
            # بدون سرآمد: ستون o/h/l/c را با *شکل داده* پیدا کن، نه با شماره.
            # قالب‌های واقعی: `datetime,o,h,l,c`، `ts,iso,o,h,l,c`،
            # `o,h,l,c,v`. حدس زدن شماره‌ی ثابت، دومی را می‌شکست.
            nums = [_num(x) for x in row]
            cand = None
            for k in range(len(row) - 3):
                quad = nums[k:k + 4]
                if any(q is None for q in quad):
                    continue
                if quad[1] >= quad[2] and quad[2] > 0:
                    cand = k
                    break
            if cand is None:
                continue
            o, h, l, c = nums[cand:cand + 4]
            v = nums[cand + 4] if len(nums) > cand + 4 and nums[cand + 4] is not None else 0.0
        if None in (ts, o, h, l, c):
            continue
        if h < l or c <= 0:
            continue
        rows.append({"ts": float(ts), "o": float(o), "h": float(h),
                     "l": float(l), "c": float(c), "v": float(v or 0.0)})
    rows.sort(key=lambda r: r["ts"])
    head_note = ",".join(rdr[0][:8]) if has_header else "بدون سرآمد"
    return rows, f"{len(rows):,} کندل · {head_note}"


def load_csv(path: Path) -> tuple[list[dict], str]:
    """CSV کندل را می‌خواند — هر قالبی که متاتریدر و اکسپورت‌هایش می‌دهند.

    سه چیز که نسخه‌ی اول را می‌شکست:
      ۱) سرآمد `time_utc` (اکسپورت واقعی متاتریدر) شناخته نمی‌شد → KeyError
      ۲) BOM یونیکد ستون اول را `\ufeffdate` می‌کرد
      ۳) انکودینگ ANSI (اکسپورت با FILE_ANSI)
    حالا هر سه پوشش داده شده و در بدترین حالت روی ستون اول می‌افتد،
    نه اینکه استثنا بدهد.
    """
    rows: list[dict] = []
    raw = path.read_bytes()
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        return [], "انکودینگ ناشناخته"
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return [], "خالی"
    delim = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
    rdr = list(csv.reader(lines, delimiter=delim))
    if not rdr:
        return [], "خالی"

    return _rows_to_bars(rdr)


def load_jsonl_ticks(path: Path) -> list[dict]:
    out = []
    for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        ts = d.get("ts") or d.get("time") or d.get("time_ms")
        bid, ask = _num(str(d.get("bid"))), _num(str(d.get("ask")))
        if bid is None or ask is None or ask < bid:
            continue
        if isinstance(ts, str):
            # ISO با کسر ثانیه: «2026-12-04T07:00:00.088». strptime با
            # %S آن را نمی‌خورد، پس کسر را جدا می‌کنیم — وگرنه همه‌ی
            # تیک‌های ضبط‌شده دور ریخته می‌شدند.
            raw_ts = ts.strip()
            frac = 0.0
            if "." in raw_ts and "T" in raw_ts:
                head, dot_tail = raw_ts.rsplit(".", 1)
                digits = "".join(c for c in dot_tail if c.isdigit())
                if digits:
                    frac = float("0." + digits)
                    raw_ts = head
            ts = _parse_ts(raw_ts.replace("T", " "))
            if ts is not None:
                ts = float(ts) + frac
        if ts is None:
            continue
        ts = float(ts)
        if ts > 1e11:      # میلی‌ثانیه
            ts /= 1000.0
        out.append({"ts": ts, "bid": bid, "ask": ask})
    out.sort(key=lambda r: r["ts"])
    return out


def ticks_to_bars(ticks: list[dict], sec: int = 60) -> list[dict]:
    """تیک را به کندل sec-ثانیه‌ای می‌ریزد. معامله در موتور روی تیک است،
    کندل فقط برای دیدن و انتخاب با موس."""
    if not ticks:
        return []
    bars: dict[int, dict] = {}
    for t in ticks:
        m = 0.5 * (t["bid"] + t["ask"])
        k = int(t["ts"] // sec) * sec
        b = bars.get(k)
        if b is None:
            bars[k] = {"ts": k, "o": m, "h": m, "l": m, "c": m, "v": 1.0}
        else:
            b["h"] = max(b["h"], m)
            b["l"] = min(b["l"], m)
            b["c"] = m
            b["v"] += 1.0
    return [bars[k] for k in sorted(bars)]


def demo_bars(days: int = 6, seed: int = 3) -> list[dict]:
    """داده‌ی ساختگی با چند روز که موج دارند و یک روز که ندارد.

    این فقط برای آزمون خود اپ است، نه برای نتیجه‌گیری. برچسبش هم
    «ساختگی» در صفحه نوشته می‌شود.
    """
    import random
    rnd = random.Random(seed)
    out = []
    t0 = 1764800000.0
    px = 3650.0
    for d in range(days):
        # روز ۳ عمداً بدون موج
        n_spikes = 0 if d == 2 else rnd.randint(1, 4)
        spikes = sorted(rnd.uniform(0, 40000) for _ in range(n_spikes))
        si = 0
        for m in range(0, 720, 1):
            t = t0 + d * 86400 + m * 60
            drift = rnd.gauss(0, 0.35)
            if si < len(spikes) and m * 60 >= spikes[si]:
                drift += rnd.choice([1, -1]) * rnd.uniform(3.0, 9.0)
                if rnd.random() < 0.15:
                    si += 1
            o = px
            px += drift
            h = max(o, px) + abs(rnd.gauss(0, 0.12))
            l = min(o, px) - abs(rnd.gauss(0, 0.12))
            out.append({"ts": t, "o": o, "h": h, "l": l, "c": px,
                        "v": float(rnd.randint(40, 200))})
    return out


# ═══════════════════════════ موتور موج ═══════════════════════════

def prep_series(bars: list[dict]) -> tuple[list[float], list[float]]:
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    return ts, mids


def _pct(vals, q):
    if not vals:
        return 0.0
    v = sorted(vals)
    k = (len(v) - 1) * (q / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] * (1 - (k - lo)) + v[hi] * (k - lo)


def typical_move(ts: list[float], mids: list[float], window: float) -> float:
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
    t = _pct(moves, 35)
    if t <= 0:
        pos = [m for m in moves if m > 0]
        t = statistics.median(pos) if pos else 0.0
    return t


def suggest_floor(bars: list[dict], window: float = DEFAULT_WINDOW,
                  mult: float = DEFAULT_MULT, target_per_day: float = 10.0) -> float:
    """کف دلاری را از خود داده پیشنهاد می‌دهد تا تعداد موج در روز معقول باشد.

    یک عدد ثابت (مثلاً ۱ دلار) در بازار طلا بی‌معنی است: هر نویزی موج
    می‌شود و روزی ۱۴۷ «موج» می‌دهد. اینجا آستانه از توزیع حرکت‌های
    خودِ داده گرفته می‌شود، طوری که به تعداد هدف در روز برسیم.
    """
    if len(bars) < 200:
        return DEFAULT_MIN_MOVE
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    moves = []
    j = 0
    n = len(ts)
    for i in range(0, n, max(1, n // 40000)):
        while j < n and ts[j] - ts[i] < window:
            j += 1
        if j >= n:
            break
        moves.append(abs(mids[j] - mids[i]))
    if not moves:
        return DEFAULT_MIN_MOVE
    moves.sort()
    days = max(1.0, (ts[-1] - ts[0]) / 86400.0)
    want_total = target_per_day * days
    # سهم بالایی که «want_total» حرکت را می‌دهد
    frac = max(1e-4, min(0.5, want_total / max(1, len(moves))))
    q = (1.0 - frac) * 100.0
    return round(_pct(moves, q) * mult, 2)


def detect_ignition(bars: list[dict], mult: float = DEFAULT_MULT,
                    window: float = DEFAULT_WINDOW,
                    min_move: float = DEFAULT_MIN_MOVE) -> dict:
    """لحظه‌ی شلیک: کندلی که از آستانه رد می‌شود — **همان کندل**، نه بعدش.

    این همان چیزی است که مالک می‌خواهد و تعریفِ زیگزاگ نمی‌داد. در داده‌ی
    خودش، کندل ۱۳:۳۰ روز ۱۲-۰۴ دامنه‌اش ۵۵ دلار است در برابر میانه‌ی
    ۲.۶۵ دلار — ۲۱ برابر. زیگزاگ این را فقط **بعد از برگشت** تأیید
    می‌کند، پس «موج خوابیده و دارد آرام می‌شود» تازه شروع به معامله
    می‌کرد. تشخیص با دامنه‌ی کندل، همان کندل را می‌گیرد.

    آستانه‌ها (هر کدام که اول بزند، همان لحظه):
      * دامنه‌ی کندل  ≥ mult × میانه‌ی دامنه‌ی کندل‌های قبل
      * یا جهشِ close    ≥ mult × میانه‌ی |تغییر| close
      * به‌علاوه کف مطلق min_move
    """
    if len(bars) < 20:
        return {"spots": [], "rng_med": 0.0, "chg_med": 0.0, "warmup": 0}
    n = len(bars)
    rng = [b["h"] - b["l"] for b in bars]
    chg = [0.0] + [abs(bars[i]["c"] - bars[i - 1]["c"]) for i in range(1, n)]

    # میانگین متحرک علّی: فقط ۶۰ کندل قبل، نه کل داده — وگرنه «معمول»
    # بعد از یک موج بزرگ خودش بالا می‌رود و موج بعدی را نمی‌بیند.
    look = 60
    warm = min(20, n - 1)
    spots = []
    rng_med_now = 0.0
    chg_med_now = 0.0
    for i in range(warm, n):
        lo = max(0, i - look)
        rr = sorted(rng[lo:i])
        cc = sorted(chg[lo:i])
        if not rr or not cc:
            continue
        r_med = rr[len(rr) // 2]
        c_med = cc[len(cc) // 2]
        rng_med_now, chg_med_now = r_med, c_med
        if r_med <= 0 or c_med <= 0:
            continue
        r_thr = mult * r_med
        c_thr = mult * c_med

        # کف مطلق: اگر صفر باشد، کف همان آستانه‌ی نسبی است
        r_need = max(r_thr, min_move if min_move > 0 else 0.0)
        c_need = max(c_thr, min_move if min_move > 0 else 0.0)

        by_range = rng[i] >= r_need
        # جهت از خود کندل: بدنه‌ی بزرگ به سمت بالا یا پایین
        move = bars[i]["c"] - bars[i]["o"]
        bear_wick = bars[i]["h"] - max(bars[i]["o"], bars[i]["c"])
        bull_wick = min(bars[i]["o"], bars[i]["c"]) - bars[i]["l"]
        by_jump = (chg[i] >= c_need and abs(move) >= 0.3 * rng[i])
        if not (by_range or by_jump):
            continue
        # کدام جهت غالب است؟ بدنه، یا سایه‌ی طرف مقابل در اسپایک برگشتی
        if abs(move) >= 0.3 * rng[i]:
            side = 1 if move > 0 else -1
        else:
            # کندلِ دو طرفه با سایه‌ی نامتقارن
            side = 1 if bull_wick > bear_wick else -1
        spots.append({
            "i": i,
            "ts": bars[i]["ts"],
            "side": "up" if side > 0 else "down",
            "range": round(rng[i], 3),
            "move": round(move, 3),
            "chg": round(chg[i], 3),
            "rng_x": round(rng[i] / r_med, 1),
            "chg_x": round(chg[i] / c_med, 1),
            "why": ("دامنه" if by_range else "") + ("+جهش" if by_jump else ""),
            "price": bars[i]["c"],
        })
    return {"spots": spots, "warmup": warm,
            "rng_med": round(rng_med_now, 3), "chg_med": round(chg_med_now, 3),
            "r_thr": round(mult * rng_med_now, 3) if rng_med_now else 0.0,
            "c_thr": round(mult * chg_med_now, 3) if chg_med_now else 0.0}


def find_waves(bars: list[dict], mult: float = DEFAULT_MULT,
               window: float = DEFAULT_WINDOW, max_dur: float = DEFAULT_MAX_DUR,
               min_move: float = DEFAULT_MIN_MOVE) -> dict:
    """موج‌ها را با زیگزاگ پیدا می‌کند — نه با «بزرگ‌ترین حرکت از هر نقطه».

    نسخه‌ی اول همین اپ از هر نقطه بزرگ‌ترین حرکتِ تا ۲۰ دقیقه بعد را
    می‌گرفت و به قله می‌پرید. نتیجه: یک روند آرام کل روز را می‌بلعید و
    روزهایی که موج داشتند «صفر موج» گزارش می‌شدند.

    زیگزاگ درست است: مسیر را دنبال می‌کند، هر برگشت به اندازه‌ی آستانه یک
    پا می‌سازد. هر پا که در ≤ max_dur ثانیه تمام شود **موج** است؛ بلندتر
    **روند**. تعریف آستانه همان چیزی است که روی تیک سنجیدیم:
    mult × «معمول» (میانه‌ی حرکت window ثانیه)، با کف مطلق min_move.
    """
    if len(bars) < 20:
        return {"typical": 0.0, "threshold": 0.0, "waves": [], "trends": [], "days": []}
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    n = len(mids)
    typ = typical_move(ts, mids, window)
    thr = mult * typ
    # کف خودکار: وقتی min_move=۰ است، کف همان آستانه‌ی نسبی است. کف
    # مطلقِ ثابت در بازار واقعی خطرناک است: ۱ دلار روی XAUUSD آن‌قدر
    # پایین است که هر نویزی موج شمرده می‌شود و ۱۴۷ «موج» در روز می‌دهد.
    floor = max(thr, min_move) if (thr > 0 or min_move > 0) else 0.0
    if floor <= 0:
        return {"typical": round(typ, 4), "threshold": 0.0,
                "waves": [], "trends": [], "days": day_summary(bars, [])}

    # ── زیگزاگ ──
    # هر پیوت با «برگشت به اندازه‌ی آستانه» تأیید می‌شود، ولی خودِ پیوت
    # روی اکسترمم ثبت می‌شود — پس طول پای درست است، نه طول انتظار.
    # بافر روی *برگشت* اعمال می‌شود، نه روی اندازه‌ی موج، و باید کوچک‌تر
    # از آستانه باشد.
    buf = floor * 0.75
    piv_i = [0]
    piv_p = [mids[0]]
    d = 0
    hi_i, hi_p = 0, mids[0]
    lo_i, lo_p = 0, mids[0]
    for i in range(1, n):
        px = mids[i]
        if d >= 0:
            if px > hi_p:
                hi_i, hi_p = i, px
            if hi_p - px >= buf:
                if hi_i != piv_i[-1]:
                    piv_i.append(hi_i)
                    piv_p.append(hi_p)
                d = -1
                lo_i, lo_p = i, px
                hi_i, hi_p = i, px
        if d <= 0:
            if px < lo_p:
                lo_i, lo_p = i, px
            if px - lo_p >= buf:
                if lo_i != piv_i[-1]:
                    piv_i.append(lo_i)
                    piv_p.append(lo_p)
                d = 1
                hi_i, hi_p = i, px
                lo_i, lo_p = i, px

    end_i = hi_i if d >= 0 else lo_i
    end_p = hi_p if d >= 0 else lo_p
    if end_i != piv_i[-1]:
        piv_i.append(end_i)
        piv_p.append(end_p)

    waves, trends = [], []
    for k in range(1, len(piv_i)):
        a, b = piv_i[k - 1], piv_i[k]
        mv = piv_p[k] - piv_p[k - 1]
        if abs(mv) < floor:
            continue
        # «مدت» = زمانِ بخش عمده‌ی حرکت، نه فاصله‌ی دو پیوت.
        # یک اسپایک ۱۰ دلاری بعد از دو ساعت خزش، پای زیگزاگش از کف آن
        # خزش شروع می‌شود و ۷۲۰۰ ثانیه «روند» شمرده می‌شد. اسپایکِ
        # ناگهانی آن است که در چند دقیقه تمام می‌شود.
        spent, burst = _burst_span(ts, mids, a, b, abs(mv) * 0.8)
        dur = spent
        rec = {"start_ts": burst[0], "end_ts": burst[1], "peak_ts": ts[b],
               "leg_start_ts": ts[a], "leg_sec": round(ts[b] - ts[a], 1),
               "dur": round(dur, 1), "move": round(mv, 3),
               "mult": round(abs(mv) / typ, 1) if typ > 0 else 0.0,
               "side": "up" if mv > 0 else "down"}
        (waves if dur <= max_dur else trends).append(rec)

    return {"typical": round(typ, 4), "threshold": round(floor, 4),
            "waves": waves, "trends": trends, "days": day_summary(bars, waves)}


def _tf_name(sec: int) -> str:
    for k, v in TFS.items():
        if v == sec:
            return k
    if sec <= 0:
        return "خام"
    if sec < 3600:
        return f"{sec // 60}m"
    if sec < 86400:
        return f"{sec // 3600}h"
    return f"{sec // 86400}d"


def _burst_span(ts: list[float], mids: list[float], a: int, b: int,
                need: float) -> tuple[float, tuple[float, float]]:
    """چند ثانیه طول کشید تا ۸۰٪ حرکتِ یک پا انجام شود، و از کجا شروع شد.

    برای «موج ناگهانی» این معیار درست است: اگر ۱۰ دلار در دو ساعت خزش و
    بعد در ۳ دقیقه جمع شود، مدتی که مهم است ۳ دقیقه است، نه دو ساعت.
    """
    if b <= a:
        return ts[b] - ts[a], (ts[a], ts[b])
    p0, p1 = mids[a], mids[b]
    d = 1.0 if p1 >= p0 else -1.0
    total = d * (p1 - p0)
    if total <= 0:
        return ts[b] - ts[a], (ts[a], ts[b])
    target = p0 + d * need
    k = a
    while k < b and d * (mids[k] - p0) < need:
        k += 1
    if k >= b:
        k = b
    # کف/سقف واقعی قبل از شروع جهش: یک قدم عقب‌تر، تا مدت صفر نشود
    if k > a:
        k -= 1
    _ = target
    return max(ts[b] - ts[k], ts[a + 1] - ts[a] if a + 1 <= b else ts[b] - ts[a]), (ts[k], ts[b])


def day_summary(bars: list[dict], waves: list[dict]) -> list[dict]:
    """روز به روز: تیک/کندل، تعداد موج، بزرگ‌ترین، مجموع حرکت."""
    days: dict[str, dict] = {}
    for b in bars:
        d = datetime.fromtimestamp(b["ts"], tz=timezone.utc).strftime("%Y-%m-%d")
        r = days.setdefault(d, {"date": d, "bars": 0, "waves": 0, "biggest": 0.0,
                                "total_move": 0.0, "up": 0, "down": 0,
                                "first": None, "last": None})
        r["bars"] += 1
        r["first"] = b["ts"] if r["first"] is None else min(r["first"], b["ts"])
        r["last"] = b["ts"] if r["last"] is None else max(r["last"], b["ts"])
    for w in waves:
        d = datetime.fromtimestamp(w["start_ts"], tz=timezone.utc).strftime("%Y-%m-%d")
        r = days.get(d)
        if r is None:
            continue
        r["waves"] += 1
        r["biggest"] = max(r["biggest"], abs(w["move"]))
        r["total_move"] += abs(w["move"])
        if w["side"] == "up":
            r["up"] += 1
        else:
            r["down"] += 1
    out = []
    for d in sorted(days):
        r = days[d]
        span = max(1.0, (r["last"] - r["first"]) / 3600.0)
        r["per_hour"] = round(r["waves"] / span, 2)
        r["biggest"] = round(r["biggest"], 2)
        r["total_move"] = round(r["total_move"], 2)
        out.append(r)
    return out


def trades_on_bars(bars: list[dict], mult: float, window: float,
                   min_move: float, risk: float, usd_unit: float,
                   max_hold: float = 300.0, retrace: float = 0.5,
                   entry_mode: str = "ignition") -> list[dict]:
    """معامله روی کندل، با ورود در **کندلِ شلیک**.

    `entry_mode`:
      * `ignition` (پیش‌فرض) — همان کندلی که دامنه/جهشش از آستانه رد شد.
        این همان چیزی است که مالک خواست: «نقطه شروع دیر بسته شده».
        با زیگزاگ، ورود بعد از برگشت تأیید می‌شد؛ آن‌وقت موج خوابیده بود.
      * `zigzag` — رفتار قبلی، برای مقایسه.

    استاپ: دامنه‌ی کندلِ شلیک (×۱.۲)، کفِ ۲×اسپرد. اگر کندل شلیک خودش
    غول باشد، استاپ هم غول است و حجم کوچک می‌شود — ریسک دلاری ثابت است.
    تریل: ۵۰٪ اوج، فقط بعد از اوج ≥ آستانه. خروج زمانی max_hold.
    """
    if len(bars) < 20:
        return []
    ts = [b["ts"] for b in bars]
    mids = [b["c"] for b in bars]
    n = len(ts)
    spread = 0.30

    # فهرست لحظه‌های ورود
    fires: list[tuple[int, int]] = []          # (index, side)
    if entry_mode == "ignition":
        det = detect_ignition(bars, mult, window, min_move)
        for sp in det["spots"]:
            fires.append((sp["i"], 1 if sp["side"] == "up" else -1))
    else:
        typ = typical_move(ts, mids, window)
        if typ <= 0:
            return []
        thr = max(mult * typ, min_move)
        for i in range(1, n):
            lo = i
            while lo > 0 and ts[i] - ts[lo] < window:
                lo -= 1
            move = mids[i] - mids[lo]
            if abs(move) >= thr:
                fires.append((i, 1 if move > 0 else -1))

    trades = []
    cooldown_until = -1e9
    for (i, side) in fires:
        if ts[i] < cooldown_until:
            continue
        b = bars[i]
        # استاپ از دامنه‌ی خودِ کندلِ شلیک — نه از دامنه‌ی پنج دقیقه‌ی قبل
        rng = max(b["h"] - b["l"], 2 * spread)
        stop_d = max(rng * 1.2, 2 * spread)
        entry = mids[i]
        stop = entry - side * stop_d
        best = entry
        j = i + 1
        exit_px = None
        reason = "open"
        while j < n:
            px = mids[j]
            if side * (px - entry) > side * (best - entry):
                best = px
            if (side == 1 and px <= stop) or (side == -1 and px >= stop):
                exit_px, reason = stop, "stop"
                break
            peak = side * (best - entry)
            # تریل فقط بعد از سود واقعی — نه با نویزِ نصف اسپرد
            if peak >= max(2.0 * spread, 0.5 * rng) and \
                    (peak - side * (px - entry)) >= retrace * peak:
                exit_px, reason = px, "trail"
                break
            if ts[j] - ts[i] >= max_hold:
                exit_px, reason = px, "timeout"
                break
            j += 1
        if exit_px is None or j >= n:
            j = n - 1
            exit_px, reason = mids[j], "eof"
        lots = risk / (stop_d * usd_unit) if stop_d > 0 and usd_unit > 0 else 0.0
        pnl = side * (exit_px - entry) * lots * usd_unit
        trades.append({"entry_ts": ts[i], "exit_ts": ts[j],
                       "entry": round(entry, 3), "exit": round(exit_px, 3),
                       "side": "buy" if side > 0 else "sell",
                       "stop": round(stop, 3), "stop_dist": round(stop_d, 3),
                       "lots": round(lots, 4), "pnl": round(pnl, 2),
                       "reason": reason, "hold": round(ts[j] - ts[i], 1)})
        cooldown_until = ts[j] + 60
    return trades


# ═══════════════════════════ اپ ═══════════════════════════

@dataclass
class Studio:
    bars: list[dict] = field(default_factory=list)
    source: str = ""
    symbol: str = "XAUUSD_i"
    synthetic: bool = False
    mult: float = DEFAULT_MULT
    window: float = DEFAULT_WINDOW
    min_move: float = DEFAULT_MIN_MOVE
    risk: float = 50.0
    usd_unit: float = 10.0
    cache: dict = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def set_bars(self, bars: list[dict], note: str = "") -> None:
        """داده‌ی تازه از آپلود مرورگر. کش‌ها باید پاک شوند.

        کفِ دلاری اگر «خودکار» بود باید از *همین* داده دوباره حساب شود؛
        وگرنه کفی که روی داده‌ی خالی/قبلی حساب شده بود باقی می‌ماند.
        """
        with self.lock:
            self.bars = bars
            self.cache.clear()
            self.synthetic = False
            self.source = note or "فایل آپلودی"
        if getattr(self, "auto_floor", False) and len(bars) > 20:
            self.min_move = suggest_floor(bars, self.window, self.mult, 10.0)

    def bounds(self):
        if not self.bars:
            return {"from": 0, "to": 0}
        return {"from": self.bars[0]["ts"], "to": self.bars[-1]["ts"]}

    def meta(self) -> dict:
        b = self.bounds()
        return {"symbol": self.symbol, "source": self.source,
                "synthetic": self.synthetic, "bars": len(self.bars),
                "from": b["from"], "to": b["to"],
                "version": SCRIPT_VERSION,
                "mult": self.mult, "window": self.window,
                "min_move": self.min_move, "risk": self.risk, "auto_tf": self.auto_tf(),
                "timeframes": ["auto"] + list(TFS.keys()),
                "entry_mode": "ignition", "ignition_mult": DEFAULT_MULT,
                "usd_unit": self.usd_unit}

    def waves(self, mult=None, window=None, min_move=None, max_dur=None) -> dict:
        mult = self.mult if mult is None else mult
        window = self.window if window is None else window
        min_move = self.min_move if min_move is None else min_move
        max_dur = DEFAULT_MAX_DUR if max_dur is None else max_dur
        key = ("w", round(mult, 3), round(window, 2), round(min_move, 3), round(max_dur, 1))
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        out = find_waves(self.bars, mult, window, max_dur, min_move)
        with self.lock:
            self.cache[key] = out
        return out

    def candles(self, frm=None, to=None, tf: int = 60, limit=20000) -> list[dict]:
        """کندل‌ها را در تایم‌فریم داده‌شده **تجمیع** می‌کند، نه نمونه‌برداری.

        نسخه‌ی اول وقتی تعداد کندل از سقف رد می‌شد «هر n اُمی» را برمی‌داشت.
        نتیجه: هر کندلِ نمایشی open و close از ۷۰ دقیقه فاصله داشت و نمودار
        شد یک نوار عمودی لعنتی — نه کندل، یک دروغ بصری. تجمیع درست است:
        open اولین، high بیشترین، low کمترین، close آخرین، حجم جمع.
        """
        bars = self.bars
        if frm is not None:
            bars = [b for b in bars if b["ts"] >= frm]
        if to is not None:
            bars = [b for b in bars if b["ts"] <= to]
        tf = max(1, int(tf))
        # اگر تایم‌فریم خواسته شده، همیشه تجمیع کن. نسخه‌ی قبلی اینجا
        # «اگر تعداد کم بود دست نزن» داشت با سقف ۲۰٬۰۰۰ — پس یک هفته
        # ۱۰٬۰۸۱ کندلی خام می‌ماند و نمودار با انتخاب هم‌خوان نبود.
        if tf <= 1:
            return bars[:limit]
        out: list[dict] = []
        cur_key = None
        cur = None
        for b in bars:
            k = int(b["ts"] // tf) * tf
            if k != cur_key:
                if cur is not None:
                    out.append(cur)
                cur_key = k
                cur = {"ts": k, "o": b["o"], "h": b["h"], "l": b["l"],
                       "c": b["c"], "v": b["v"]}
            else:
                cur["h"] = max(cur["h"], b["h"])
                cur["l"] = min(cur["l"], b["l"])
                cur["c"] = b["c"]
                cur["v"] += b["v"]
        if cur is not None:
            out.append(cur)
        return out

    def candles_for_tf(self, frm=None, to=None, tf_name: str | None = None) -> dict:
        """کندل‌ها را با تایم‌فریم نام‌دار (M1/M5/...) می‌دهد.

        اگر تایم‌فریم خواسته نشده باشد، خودکار انتخاب می‌شود. اگر تعداد
        کندلِ نتیجه از سقف انتقال بیشتر باشد، به تایم‌فریم درشت‌تر می‌رود
        و در `note` می‌گوید چه شد — بهتر از فرستادن ۳۵۰ هزار کندل.
        """
        if tf_name in TFS:
            want = TFS[tf_name]
        elif tf_name in (None, "", "auto"):
            want = self.auto_tf(frm, to)
        else:
            try:
                want = int(tf_name)
            except (TypeError, ValueError):
                want = self.auto_tf(frm, to)
        bars = self.candles(frm, to, want)
        note = ""
        applied = want
        if len(bars) > MAX_SENT:
            # درشت‌ترین تایم‌فریمی که زیر سقف جا شود
            for name in ("M5", "M15", "M30", "H1", "H4", "D1"):
                if TFS[name] <= want:
                    continue
                b2 = self.candles(frm, to, TFS[name])
                if len(b2) <= MAX_SENT:
                    bars, applied = b2, TFS[name]
                    note = f"{tf_name or 'خودکار'} → {name}"
                    break
        return {"tf": applied, "tf_name": _tf_name(applied),
                "requested": tf_name, "note": note,
                "count": len(bars), "candles": bars}

    def auto_tf(self, frm=None, to=None, target=400) -> int:
        """تایم‌فریمی که ناحیه را در ~target کندل جا بدهد."""
        bars = self.bars
        if frm is not None:
            bars = [b for b in bars if b["ts"] >= frm]
        if to is not None:
            bars = [b for b in bars if b["ts"] <= to]
        if len(bars) <= target:
            return 0
        base = bars[1]["ts"] - bars[0]["ts"] if len(bars) > 1 else 60
        base = max(base, 1)
        need = base * len(bars) / max(1, target)
        for tf in (60, 300, 900, 1800, 3600, 7200, 14400, 21600, 43200, 86400,
                   172800, 604800):
            if tf >= need:
                return tf
        return 604800

    def trades(self, mult=None, window=None, min_move=None) -> list[dict]:
        mult = self.mult if mult is None else mult
        window = self.window if window is None else window
        min_move = self.min_move if min_move is None else min_move
        key = ("t", round(mult, 3), round(window, 2), round(min_move, 3),
               round(self.risk, 2), round(self.usd_unit, 4))
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        out = trades_on_bars(self.bars, mult, window, min_move,
                             self.risk, self.usd_unit)
        with self.lock:
            self.cache[key] = out
        return out

    def selection(self, frm: float, to: float) -> dict:
        """داده‌ی ناحیه‌ی انتخاب‌شده: متن خام برای کپی + موج‌های همان ناحیه."""
        sel = [b for b in self.bars if frm <= b["ts"] <= to]
        lines = ["ts,iso,open,high,low,close,volume"]
        for b in sel:
            iso = datetime.fromtimestamp(b["ts"], tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            lines.append(f"{b['ts']:.0f},{iso},{b['o']:.3f},{b['h']:.3f},"
                         f"{b['l']:.3f},{b['c']:.3f},{b['v']:.0f}")
        text = "\n".join(lines)
        w = find_waves(sel, self.mult, self.window, DEFAULT_MAX_DUR, self.min_move) if len(sel) > 20 else {"waves": [], "days": [], "typical": 0}
        tr = trades_on_bars(sel, self.mult, self.window, self.min_move,
                            self.risk, self.usd_unit) if len(sel) > 20 else []
        ign = detect_ignition(sel, self.mult, self.window, self.min_move) if len(sel) > 20 else {"spots": []}
        net = round(sum(t["pnl"] for t in tr), 2)
        return {"from": frm, "to": to, "bars": len(sel),
                "ignitions": ign["spots"],
                "entry_mode": "ignition",
                "csv": text, "chars": len(text),
                "waves": w["waves"], "typical": w.get("typical", 0),
                "days": w.get("days", []),
                "trades": tr, "net": net,
                "wins": sum(1 for t in tr if t["pnl"] > 0),
                "losses": sum(1 for t in tr if t["pnl"] <= 0)}


HTML = r"""<!DOCTYPE html>
<html lang="fa" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>استودیوی موج</title>
<style>
:root{--bg:#0b1220;--panel:#101a2e;--line:rgba(148,163,184,.18);--text:#dbe6fb;
--sub:#8ea3c4;--green:#10b981;--red:#f43f5e;--accent:#3b82f6;--mono:ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,"Segoe UI",Roboto,sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:12px 16px;
border-bottom:1px solid var(--line);background:var(--panel)}
header h1{font-size:16px;margin:0 14px 0 0;font-weight:600}
.badge{font-size:12px;color:var(--sub)}
select,button{background:#0b1220;color:var(--text);border:1px solid var(--line);
border-radius:8px;padding:6px 10px;font-size:13px;cursor:pointer;font-family:inherit}
button:hover,select:hover{border-color:var(--accent)}
button.p{background:#16314f;border-color:#2a5b91}
input[type=number]{width:62px;background:#0b1220;color:var(--text);border:1px solid var(--line);
border-radius:8px;padding:5px 7px;font:inherit;font-size:13px;font-family:var(--mono)}
.cards{display:flex;flex-wrap:wrap;gap:10px;padding:12px 16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;
padding:10px 14px;min-width:110px}
.card .k{font-size:11px;color:var(--sub)}
.card .v{font-size:18px;font-weight:600;font-family:var(--mono)}
.pos{color:var(--green)}.neg{color:var(--red)}.warn{color:#fbbf24}
#chartWrap{position:relative;margin:0 16px;border:1px solid var(--line);
border-radius:10px;background:#0a0f1c;overflow:hidden}
#chart{display:block;width:100%;height:56vh;cursor:crosshair}
#toolbar{position:absolute;top:8px;left:8px;display:flex;gap:6px;z-index:5}
#selbox{position:absolute;border:1px solid var(--accent);background:rgba(59,130,246,.16);
pointer-events:none;display:none}
#readout{position:absolute;top:8px;right:8px;font-family:var(--mono);font-size:12px;
color:var(--sub);background:rgba(11,18,32,.85);padding:4px 8px;border-radius:6px;
z-index:5;pointer-events:none}
#hint{position:absolute;bottom:6px;left:8px;font-size:11px;color:var(--sub);
z-index:5;pointer-events:none}
.grid{display:grid;grid-template-columns:1.1fr .75fr .75fr;gap:12px;padding:12px 16px}
@media(max-width:1100px){.grid{grid-template-columns:1fr 1fr}}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px}
.panel h2{font-size:13px;margin:0 0 8px;color:var(--sub);font-weight:600}
table{width:100%;border-collapse:collapse;font-family:var(--mono);font-size:12px}
th,td{padding:4px 6px;text-align:right;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--sub);font-weight:500}
td:first-child,th:first-child{text-align:left}
.tw{max-height:300px;overflow:auto}
tr.zero td{color:#fbbf24}
tr.trade{cursor:pointer}tr.trade:hover{background:rgba(59,130,246,.12)}
tr.trade.sel{background:rgba(59,130,246,.22)}
pre{margin:0;background:#0a0f1c;border:1px solid var(--line);border-radius:8px;
padding:8px;font-size:11px;direction:ltr;text-align:left;max-height:270px;
overflow:auto;color:var(--sub);font-family:var(--mono)}
#selkv{font-size:12px;color:var(--sub);margin-bottom:8px;line-height:1.7}
#selkv b{color:var(--text)}
#toast{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);background:#16314f;
border:1px solid #2a5b91;padding:8px 16px;border-radius:8px;opacity:0;
transition:opacity .2s;pointer-events:none;z-index:20;font-size:13px}
#toast.on{opacity:1}
.monthly{margin:0 16px 16px}
</style></head>
<body>
<header>
  <h1>🌊 استودیوی موج</h1>
  <span class="badge" id="meta">بارگذاری…</span>
  <span class="badge" style="color:#fbbf24" id="syn" style="display:none"></span>
  <span class="badge" style="color:var(--green)">ORDERS=0</span>
  <span class="badge" id="build" style="color:#38bdf8">بیلد …</span>
  <span style="flex:1"></span>
  <label class="badge">تایم‌فریم <select id="tf"></select></label>
  <label class="badge">ضریب <input type="number" id="mult" step="0.5" value="4"></label>
  <label class="badge">پنجره <input type="number" id="win" step="10" value="60"></label>
  <label class="badge">کف دلار <input type="number" id="mm" step="0.5" value="0"></label>
  <label class="badge"><input type="checkbox" id="showTr" checked> معامله‌ها</label>
  <label class="badge" style="cursor:pointer;color:#38bdf8">📂 باز کردن فایل CSV
    <input type="file" id="fileIn" accept=".csv,.txt,text/csv,text/plain" style="display:none"></label>
  <button class="p" id="go">شمارش موج</button>
  <button id="fit">نمایش کل</button>
</header>

<div class="cards" id="cards"></div>

<div id="chartWrap">
  <div id="toolbar"><button id="zoomSel" title="زوم روی ناحیه‌ی انتخاب‌شده">زوم انتخاب</button><button id="zoomIn">＋</button><button id="zoomOut">－</button></div>
  <canvas id="chart"></canvas>
  <div id="selbox"></div>
  <div id="readout"></div>
  <div id="hint">بکش = انتخاب · «زوم انتخاب» یا دوبار کلیک = زوم روی همان ناحیه · چرخ = زوم · Shift+بکش = جابه‌جایی</div>
</div>

<div class="grid">
  <div class="panel"><h2>روز به روز <span id="dcount" class="badge"></span></h2>
    <div class="tw"><table id="days"><tbody></tbody></table></div></div>
  <div class="panel"><h2>ناحیه‌ی انتخاب‌شده</h2>
    <div id="selkv"><span>یک ناحیه بکش</span></div>
    <div style="margin-bottom:8px"><button id="copy">کپی داده</button>
      <button id="copyjson">JSON</button></div>
    <pre id="selpre">—</pre></div>
  <div class="panel"><h2>معامله‌ها <span id="tn" class="badge"></span></h2>
    <div class="tw"><table id="trades"><tbody></tbody></table></div></div>
</div>

<div class="panel monthly"><h2>موج‌ها <span id="wcount" class="badge"></span></h2>
  <div class="tw" style="max-height:260px"><table id="waves"><tbody></tbody></table></div></div>

<div id="toast"></div>
<script>
const $=s=>document.querySelector(s);
const cv=$('#chart'), ctx=cv.getContext('2d');
let META=null, BARS=[], WAVES=[], TRADES=[], DAYS=[], TF=0, TFNAME='auto';
let view={from:0,to:0}, drag=null, sel=null, SELCACHE=null, hover=null,
    LASTTS=null;   // آخرین ناحیه‌ی انتخاب‌شده، برای زوم
let dpr=window.devicePixelRatio||1;
const PL=8, PR=64, PT=10, PB=22;

const p2=n=>String(n).padStart(2,'0');
function fmtTs(t,full){const d=new Date(t*1000);
  return full?d.getUTCFullYear()+'-'+p2(d.getUTCMonth()+1)+'-'+p2(d.getUTCDate())+' '+p2(d.getUTCHours())+':'+p2(d.getUTCMinutes())
             :p2(d.getUTCMonth()+1)+'-'+p2(d.getUTCDate())+' '+p2(d.getUTCHours())+':'+p2(d.getUTCMinutes());}
const fmtMoney=v=>(v>0?'+':'')+v.toFixed(2);
function toast(m){const t=$('#toast');t.textContent=m;t.classList.add('on');
  clearTimeout(t._h);t._h=setTimeout(()=>t.classList.remove('on'),1600);}
async function j(u){const r=await fetch(u);if(!r.ok)throw new Error(await r.text());return r.json();}

async function boot(){
  META=await j('/api/meta');
  const sel=$('#tf');
  sel.innerHTML='';
  (META.timeframes||['auto']).forEach(t=>{
    const o=document.createElement('option');
    o.value=t; o.textContent = t==='auto' ? 'خودکار' : t;
    sel.appendChild(o);
  });
  TFNAME='auto'; sel.value='auto';
  $('#build').textContent='بیلد '+META.version;   // تا معلوم شود کدام نسخه در حال اجراست
  $('#mult').value=META.mult; $('#win').value=META.window; $('#mm').value=META.min_move;
  view={from:META.from,to:META.to};
  if(META.synthetic) $('#syn').textContent='⚠ ساختگی';
  if(!META.bars){
    $('#meta').textContent='داده‌ای بارگذاری نشده — «📂 باز کردن فایل CSV» را بزن';
    return;                     // بدون داده، شمارش و نمودار معنی ندارد
  }
  await loadBars(); await recount();
}

async function loadBars(){
  const d=await j('/api/candles?from='+view.from+'&to='+view.to+'&tf='+encodeURIComponent(TFNAME));
  BARS=d.candles||[]; TF=d.tf||0;
  $('#meta').textContent=`${META.symbol} · ${META.source} · ${META.bars.toLocaleString()} کندل`
    + ` · نمایش ${d.tf_name||'—'} (${BARS.length.toLocaleString()})`
    + (d.note?` · ${d.note}`:'');
  draw();
}

async function recount(){
  const q='?mult='+$('#mult').value+'&window='+$('#win').value+'&min_move='+$('#mm').value;
  const [w,t]=await Promise.all([j('/api/waves'+q),j('/api/trades'+q)]);
  WAVES=w.waves||[]; DAYS=w.days||[]; TRADES=t||[];
  renderDays(); renderWaves(); renderTrades(); renderCards(); draw();
}

function renderCards(){
  const n=TRADES.length, net=TRADES.reduce((a,t)=>a+t.pnl,0);
  const wins=TRADES.filter(t=>t.pnl>0).length;
  const wd=DAYS.filter(d=>d.bars>100).length||1;
  const zero=DAYS.filter(d=>d.waves===0).length;
  const items=[
    ['موج',WAVES.length,''],['موج/روز',(WAVES.length/wd).toFixed(1),''],
    ['روز',wd,''],['روز بی‌موج',zero,zero?'warn':''],
    ['معامله',n,''],['خالص',n?fmtMoney(net):'—',n?(net>0?'pos':'neg'):''],
    ['نرخ برد',n?((100*wins/n).toFixed(1)+'%'):'—',''],
  ];
  $('#cards').innerHTML=items.map(([k,v,c])=>
    `<div class="card"><div class="k">${k}</div><div class="v ${c}">${v}</div></div>`).join('');
}

function renderDays(){
  let h='<thead><tr><th>روز</th><th>کندل</th><th>موج</th><th>↑</th><th>↓</th><th>بزرگ</th><th>/ساعت</th></tr></thead><tbody>';
  for(const d of DAYS){
    h+=`<tr${d.waves===0?' class="zero"':''}><td>${d.date}</td><td>${d.bars}</td>`
     +`<td><b>${d.waves}</b></td><td>${d.up}</td><td>${d.down}</td>`
     +`<td>${d.biggest.toFixed(2)}</td><td>${d.per_hour.toFixed(1)}</td></tr>`;
  }
  $('#days').innerHTML=h+'</tbody>';
  $('#dcount').textContent=`(${DAYS.length} روز)`;
}

function renderWaves(){
  $('#wcount').textContent=`(${WAVES.length})`;
  let h='<thead><tr><th>#</th><th>شروع</th><th>جهت</th><th>حرکت</th><th>مدت</th><th>×معمول</th></tr></thead><tbody>';
  [...WAVES].sort((a,b)=>Math.abs(b.move)-Math.abs(a.move)).slice(0,300).forEach((w,i)=>{
    h+=`<tr><td>${i+1}</td><td>${fmtTs(w.start_ts)}</td>`
     +`<td class="${w.side==='up'?'pos':'neg'}">${w.side==='up'?'↑':'↓'}</td>`
     +`<td>${w.move.toFixed(2)}</td><td>${w.dur.toFixed(0)}s</td><td>${w.mult.toFixed(1)}×</td></tr>`;});
  $('#waves').innerHTML=h+'</tbody>';
}

function renderTrades(){
  $('#tn').textContent=TRADES.length?`(${TRADES.length})`:'';
  if(!TRADES.length){$('#trades').innerHTML='<tbody><tr><td class="badge">موجی نبود → معامله‌ای نبود</td></tr></tbody>';return;}
  let h='<thead><tr><th>ورود</th><th>ج</th><th>ورود</th><th>خروج</th><th>دلیل</th><th>سود</th></tr></thead><tbody>';
  TRADES.slice(0,300).forEach(t=>{
    h+=`<tr class="trade"><td>${fmtTs(t.entry_ts)}</td>`
     +`<td class="${t.side==='buy'?'pos':'neg'}">${t.side==='buy'?'خ':'ف'}</td>`
     +`<td>${t.entry.toFixed(2)}</td><td>${t.exit.toFixed(2)}</td><td>${t.reason}</td>`
     +`<td class="${t.pnl>0?'pos':'neg'}">${fmtMoney(t.pnl)}</td></tr>`;});
  $('#trades').innerHTML=h+'</tbody>';
}

function resize(){const w=cv.clientWidth,h=cv.clientHeight;
  cv.width=w*dpr;cv.height=h*dpr;ctx.setTransform(dpr,0,0,dpr,0,0);draw();}
function xOf(ts){const pw=cv.clientWidth-PL-PR;
  return PL+(ts-view.from)/Math.max(1e-9,view.to-view.from)*pw;}
function pxToTs(x){const pw=cv.clientWidth-PL-PR;
  return view.from+(x-PL)/pw*(view.to-view.from);}

function draw(){
  const W=cv.clientWidth,H=cv.clientHeight;
  ctx.clearRect(0,0,W,H);
  if(!BARS.length)return;
  let lo=Infinity,hi=-Infinity;
  BARS.forEach(b=>{lo=Math.min(lo,b.l);hi=Math.max(hi,b.h);});
  const pad=(hi-lo)*0.08||1; lo-=pad; hi+=pad;
  const pw=W-PL-PR, ph=H-PT-PB, y=p=>PT+(hi-p)*ph/(hi-lo);
  ctx.font='11px '+getComputedStyle(document.body).fontFamily;
  ctx.strokeStyle='rgba(148,163,184,.12)';ctx.fillStyle='#8ea3c4';ctx.lineWidth=1;
  for(let g=0;g<=5;g++){const p=lo+(hi-lo)*g/5,yy=y(p);
    ctx.beginPath();ctx.moveTo(PL,yy);ctx.lineTo(W-PR,yy);ctx.stroke();
    ctx.fillText(p.toFixed(2),W-PR+6,yy+4);}
  const vw=Math.max(1,view.to-view.from);
  for(const w of WAVES){
    if(w.start_ts>view.to||w.peak_ts<view.from)continue;
    if(Math.abs(w.peak_ts-w.start_ts)<vw*0.0003)continue;
    const x1=xOf(w.start_ts),x2=xOf(w.peak_ts);
    ctx.fillStyle=w.side==='up'?'rgba(16,185,129,.06)':'rgba(244,63,94,.06)';
    ctx.fillRect(Math.min(x1,x2),PT,Math.max(1,Math.abs(x2-x1)),ph);
  }
  const cw=Math.max(1,pw/Math.max(1,BARS.length)*0.7);
  for(const b of BARS){
    const x=xOf(b.ts); if(x<PL-1||x>W-PR+1)continue;
    const col=b.c>=b.o?'#10b981':'#f43f5e';
    ctx.strokeStyle=col;ctx.fillStyle=col;
    ctx.beginPath();ctx.moveTo(x,y(b.h));ctx.lineTo(x,y(b.l));ctx.stroke();
    const y1=y(b.o),y2=y(b.c);
    ctx.fillRect(x-cw/2,Math.min(y1,y2),Math.max(1,cw),Math.max(1,Math.abs(y2-y1)));
  }
  const labelBox=[];
  // ── معامله‌ها ──
  // زوم اوت: هر معامله تقریباً «قاچ» می‌شد و صدها دایره و برچسب دلاری روی هم
  // می‌افتاد و کندل‌ها را می‌پوشاند (گزارش مالک). حالا برچسب پول فقط وقتی
  // جا هست و در زوم بالا نوشته می‌شود؛ نشانه‌ها هم با زوم کوچک می‌شوند.
  const xr=Math.max(0.0001,(W-PL-PR)/Math.max(1,view.to-view.from));  // پیکسل بر ثانیه
  const showPnl=xr>0.02;         // کمتر از این یعنی زوم اوت سنگین → برچسب نزن
  const dotR=Math.max(1.2,Math.min(3.5,1+xr*12));
  const TR = $('#showTr').checked ? TRADES : [];
  TR.forEach(t=>{
    const x1=xOf(t.entry_ts),x2=xOf(t.exit_ts);
    if((x1<PL&&x2<PL)||(x1>W-PR&&x2>W-PR))return;
    const y1=y(t.entry),y2=y(t.exit);
    ctx.save();
    const win=t.pnl>0;
    ctx.strokeStyle=win?'rgba(16,185,129,.55)':'rgba(244,63,94,.55)';
    ctx.setLineDash([4,3]);ctx.lineWidth=1;
    ctx.beginPath();ctx.moveTo(x1,y1);ctx.lineTo(x2,y2);ctx.stroke();ctx.setLineDash([]);
    ctx.fillStyle='#3b82f6';ctx.beginPath();ctx.arc(x1,y1,dotR*0.8,0,7);ctx.fill();
    ctx.strokeStyle=win?'#10b981':'#f43f5e';ctx.lineWidth=Math.max(1,dotR*0.5);
    ctx.beginPath();ctx.arc(x2,y2,dotR*0.8,0,7);ctx.stroke();
    if(showPnl){
      // فقط جایی که برچسب روی هم نیفتد
      const lx=(x1+x2)/2-16,ly=(y1+y2)/2-6;
      if(!labelBox.some(b=>Math.abs(b.x-lx)<34&&Math.abs(b.y-ly)<11)){
        labelBox.push({x:lx,y:ly});
        ctx.font='10px monospace';ctx.fillStyle=win?'#10b981':'#f43f5e';
        ctx.fillText(fmtMoney(t.pnl),lx,ly);
      }
    }
    ctx.restore();
  });
  ctx.fillStyle='#8ea3c4';ctx.font='11px '+getComputedStyle(document.body).fontFamily;
  const step=Math.max(1,Math.floor(BARS.length/7));
  for(let i=0;i<BARS.length;i+=step)
    ctx.fillText(fmtTs(BARS[i].ts),xOf(BARS[i].ts)-24,H-6);
  if(hover&&!drag){
    ctx.strokeStyle='rgba(219,230,251,.22)';ctx.setLineDash([3,3]);
    ctx.beginPath();ctx.moveTo(hover.x,PT);ctx.lineTo(hover.x,H-PB);
    ctx.moveTo(PL,hover.y);ctx.lineTo(W-PR,hover.y);ctx.stroke();ctx.setLineDash([]);
  }
  if(sel) drawSelBox();
}

function drawSelBox(){
  const box=$('#selbox');
  const x1=Math.min(sel.x1,sel.x2),x2=Math.max(sel.x1,sel.x2);
  box.style.display='block';
  box.style.left=x1+'px';box.style.top=PT+'px';
  box.style.width=Math.max(1,x2-x1)+'px';
  box.style.height=(cv.clientHeight-PT-PB)+'px';
}

cv.addEventListener('mousedown',e=>{
  const r=cv.getBoundingClientRect(),x=e.clientX-r.left;
  drag={x1:x,x2:x,shift:e.shiftKey,from:view.from,to:view.to};
  if(!e.shiftKey){sel={x1:x,x2:x};drawSelBox();}
});
cv.addEventListener('mousemove',e=>{
  const r=cv.getBoundingClientRect(),x=e.clientX-r.left,yy=e.clientY-r.top;
  if(drag){
    if(drag.shift){
      const pw=cv.clientWidth-PL-PR;
      const shift=-(x-drag.x1)/pw*(drag.to-drag.from);
      view.from=drag.from+shift; view.to=drag.to+shift;
    } else { drag.x2=x; sel={x1:drag.x1,x2:x}; drawSelBox(); }
    draw(); return;
  }
  hover={x:x,y:yy};
  let best=null,bd=1e9;
  for(const b of BARS){const d=Math.abs(xOf(b.ts)-x);if(d<bd){bd=d;best=b;}}
  if(best&&bd<40){
    $('#readout').textContent=fmtTs(best.ts,true)
      +'  O'+best.o.toFixed(2)+' H'+best.h.toFixed(2)
      +' L'+best.l.toFixed(2)+' C'+best.c.toFixed(2);
  }
  draw();
});
cv.addEventListener('mouseleave',()=>{hover=null;$('#readout').textContent='';draw();});
cv.addEventListener('mouseup',async e=>{
  if(!drag)return;
  const r=cv.getBoundingClientRect();
  const wasShift=drag.shift;
  drag.x2=e.clientX-r.left;
  const x1=Math.min(drag.x1,drag.x2),x2=Math.max(drag.x1,drag.x2);
  drag=null;
  if(wasShift){draw();return;}
  if(Math.abs(x2-x1)<8){sel=null;$('#selbox').style.display='none';draw();return;}
  sel={x1:x1,x2:x2};            // پیکسل‌ها را نگه می‌داریم: زوم از همین استفاده می‌کند
  LASTTS={from:pxToTs(x1),to:pxToTs(x2)};
  await selectRange(LASTTS.from,LASTTS.to);
});

// زوم روی همان ناحیه‌ای که کشیده شده — خواسته‌ی صریح مالک.
async function zoomToSelection(){
  if(!LASTTS){toast('اول یک ناحیه بکش');return;}
  view={from:LASTTS.from,to:LASTTS.to};
  sel=null;$('#selbox').style.display='none';
  await loadBars();
  toast('زوم روی ناحیه‌ی انتخاب‌شده');
}
cv.addEventListener('dblclick',e=>{if(LASTTS)zoomToSelection();});
cv.addEventListener('wheel',async e=>{
  e.preventDefault();
  const r=cv.getBoundingClientRect(),mx=e.clientX-r.left;
  const pw=cv.clientWidth-PL-PR;
  const frac=Math.max(0,Math.min(1,(mx-PL)/pw));
  const anchor=view.from+frac*(view.to-view.from);
  const f=e.deltaY>0?1.3:1/1.3;
  const span=(view.to-view.from)*f;
  view.from=anchor-frac*span; view.to=anchor+(1-frac)*span;
  if(view.to-view.from>(META.to-META.from)){view.from=META.from;view.to=META.to;}
  if(view.to-view.from<600){const c=(view.from+view.to)/2;view.from=c-300;view.to=c+300;}
  await loadBars();
},{passive:false});

async function selectRange(a,b){
  const from=Math.floor(Math.min(a,b)),to=Math.ceil(Math.max(a,b));
  $('#selkv').innerHTML='در حال خواندن…';
  try{
    const d=await j('/api/selection?from='+from+'&to='+to);
    SELCACHE=d;
    $('#selkv').innerHTML=
      `${fmtTs(d.from,true)} → ${fmtTs(d.to,true)}<br>`
     +`کندل <b>${d.bars}</b> · موج <b>${d.waves.length}</b> · `
     +`شلیک <b>${(d.ignitions||[]).length}</b> · `
     +`معامله <b>${d.trades.length}</b> · خالص <b class="${d.net>0?'pos':'neg'}">${fmtMoney(d.net)}</b>`
     +`<br><span style="color:#38bdf8">«زوم انتخاب» را بزن تا نمودار روی همین بازه بیاید.</span>`
     +((d.ignitions||[]).length?`<br>شلیک‌ها: `
       +d.ignitions.map(x=>fmtTs(x.ts,true).slice(11)+' '+x.side
         +' '+x.rng_x+'×').join(' · '):'');
    $('#selpre').textContent=d.csv.slice(0,3000)+(d.chars>3000?'\n…\u200f':'');
    await copyText(d.csv,true);
    toast(`${d.bars} کندل کپی شد`);
  }catch(err){$('#selkv').innerHTML='<span class="neg">خطا: '+err.message+'</span>';}
}

async function copyText(t,silent){
  try{await navigator.clipboard.writeText(t);if(!silent)toast('کپی شد');}
  catch(e){const ta=document.createElement('textarea');ta.value=t;
    document.body.appendChild(ta);ta.select();document.execCommand('copy');ta.remove();
    if(!silent)toast('کپی شد');}
}

$('#tf').addEventListener('change',async e=>{TFNAME=e.target.value;await loadBars();
  toast('تایم‌فریم: '+(e.target.value==='auto'?'خودکار':e.target.value));});
$('#copy').onclick=()=>{if(SELCACHE)copyText(SELCACHE.csv);else toast('اول یک ناحیه بکش');};
$('#copyjson').onclick=()=>{if(!SELCACHE)return toast('اول یک ناحیه بکش');
  copyText(JSON.stringify({from:SELCACHE.from,to:SELCACHE.to,bars:SELCACHE.bars,
    waves:SELCACHE.waves,trades:SELCACHE.trades,net:SELCACHE.net},null,1));};
$('#go').onclick=recount;
$('#showTr').addEventListener('change',draw);

// انتخاب فایل از خود مرورگر — بدون مسیر، بدون ترمینال.
// مالک سه بار مسیر را کپی کرد و اپ نخواند؛ اینجا فقط با موس فایل را
// انتخاب می‌کند و همان لحظه نمودار می‌آید.
$('#fileIn').addEventListener('change',async e=>{
  const f=e.target.files&&e.target.files[0];
  if(!f)return;
  $('#meta').textContent='در حال خواندن '+f.name+' …';
  try{
    const r=await fetch('/api/load',{method:'POST',body:f});
    const d=await r.json();
    if(!r.ok||d.error){throw new Error(d.error||('HTTP '+r.status));}
    META=d.meta; BARS=[]; WAVES=[]; DAYS=[]; TRADES=[]; SELCACHE=null; LASTTS=null;
    $('#meta').textContent=`${META.symbol} · ${META.source} · ${META.bars.toLocaleString()} کندل`;
    view={from:META.from,to:META.to};
    sel=null;$('#selbox').style.display='none';
    await loadBars(); await recount();
    toast('خوانده شد: '+f.name);
  }catch(err){
    $('#meta').textContent='✗ '+err.message;
    toast('خوانده نشد: '+err.message);
  }
});
$('#fit').onclick=async()=>{view={from:META.from,to:META.to};
  sel=null;$('#selbox').style.display='none';await loadBars();};
$('#zoomSel').onclick=zoomToSelection;
window.addEventListener('keydown',e=>{
  if(e.key==='z'||e.key==='Z'){if(LASTTS)zoomToSelection();}
});
$('#zoomIn').onclick=async()=>{
  if(LASTTS){return zoomToSelection();}          // اگر انتخاب هست، همان اولویت دارد
  const c=(view.from+view.to)/2,s=(view.to-view.from)/1.6;
  view.from=c-s/2;view.to=c+s/2;await loadBars();};
$('#zoomOut').onclick=async()=>{const c=(view.from+view.to)/2,s=(view.to-view.from)*1.6;
  view.from=Math.max(META.from,c-s/2);view.to=Math.min(META.to,c+s/2);await loadBars();};
window.addEventListener('resize',resize);
boot().then(resize).catch(e=>{document.body.innerHTML=
  '<pre style="padding:20px;color:#f43f5e">'+e.message+'</pre>';});
</script></body></html>
"""


def make_handler(st: Studio):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            # هرگز کش نشود: مالک صفحه‌ی قدیمی را می‌دید و کنترل‌ها «کار
            # نمی‌کرد». با no-store، هر رفرش همان بیلدِ در حال اجراست.
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
            self.send_header("X-Studio-Build", SCRIPT_VERSION)
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            u = urlparse(self.path)
            if u.path != "/api/load":
                return self._send(404, "not found", "text/plain")
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0:
                return self._send(400, json.dumps({"error": "فایل خالی است"}),
                                  "application/json")
            if n > 200 * 1024 * 1024:
                return self._send(413, json.dumps({"error": "فایل بزرگ‌تر از ۲۰۰ مگابایت"}),
                                  "application/json")
            raw = self.rfile.read(n)
            bars, note = load_csv_text(raw)
            if not bars:
                return self._send(200, json.dumps({"error": f"خوانده نشد: {note}"}),
                                  "application/json")
            st.set_bars(bars, note)
            self._send(200, json.dumps({"ok": True, "meta": st.meta()}),
                       "application/json")

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)

            def f(k, d=None):
                v = q.get(k)
                return float(v[0]) if v else d

            try:
                if u.path == "/":
                    self._send(200, HTML, "text/html; charset=utf-8")
                elif u.path == "/api/meta":
                    self._send(200, json.dumps(st.meta()), "application/json")
                elif u.path == "/api/candles":
                    a_, b_ = f("from"), f("to")
                    raw = q.get("tf")
                    tfq = raw[0] if raw else None
                    if tfq and tfq != "auto" and tfq not in TFS:
                        tfq = None
                    out = st.candles_for_tf(a_, b_, tfq)
                    self._send(200, json.dumps(out), "application/json")
                elif u.path == "/api/waves":
                    w = st.waves(f("mult"), f("window"), f("min_move"))
                    self._send(200, json.dumps(w), "application/json")
                elif u.path == "/api/ignitions":
                    det = detect_ignition(st.bars, f("mult", st.mult),
                                          f("window", st.window),
                                          f("min_move", st.min_move))
                    self._send(200, json.dumps(det), "application/json")
                elif u.path == "/api/trades":
                    t = st.trades(f("mult"), f("window"), f("min_move"))
                    self._send(200, json.dumps(t), "application/json")
                elif u.path == "/api/selection":
                    a, b = f("from"), f("to")
                    if a is None or b is None:
                        return self._send(400, "from/to required", "text/plain")
                    self._send(200, json.dumps(st.selection(a, b)), "application/json")
                else:
                    self._send(404, "not found", "text/plain")
            except Exception as e:  # noqa: BLE001
                self._send(500, f"error: {e}", "text/plain")
    return H


def looks_like_candles(path: Path) -> bool:
    """آیا این فایل واقعاً کندل است؟ فقط نام و پسوند کافی نیست.

    بار اول `SOURCES.txt` ارت پکیج را «داده» گرفت و اپ گفت «خوانده نشد».
    حالا سرآمد باید ستون‌های قیمت داشته باشد و حداقل چند ردیف عددی باشد.
    """
    try:
        if path.stat().st_size < 2000:
            return False
        raw = path.read_bytes()[:8192]
    except OSError:
        return False
    text = raw.decode("utf-8", "replace")
    lines = [ln for ln in text.splitlines() if ln.strip()][:6]
    if len(lines) < 3:
        return False
    delim = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
    if delim == "," and lines[0].count(",") < 3:
        return False
    rows = list(csv.reader(lines, delimiter=delim))
    if not rows:
        return False
    idx, has_header = _find_cols(rows[0])
    if not ("close" in idx and ("open" in idx or "high" in idx)):
        return False
    # حداقل دو ردیف داده با اعداد معتبر
    good = 0
    for row in rows[1:4]:
        if len(row) <= max(idx.values()):
            continue
        vals = [_num(row[idx[k]]) for k in ("open", "high", "low", "close") if k in idx]
        if all(v is not None for v in vals):
            good += 1
    return good >= 2


def find_csv(start: Path, max_depth: int = 4) -> Path | None:
    """نزدیک‌ترین CSV **کندلی** از پوشه‌ی جاری، والدها، و خانه‌ی کاربر.

    فقط فایلی که سرآمدش open/high/low/close دارد. پوشه‌های آشغال
    (کش، پکیج‌ها، egg-info، Programs) کنار گذاشته می‌شوند تا دوباره
    `SOURCES.txt` انتخاب نشود.
    """
    start = start.resolve()
    skip = (".cache", ".local", ".git", "node_modules", "site-packages",
            "egg-info", "dist-info", "Programs", ".venv", "venv", "__pycache__")
    roots = [start] + list(start.parents)[:2]
    home = Path.home()
    if home not in roots:
        roots.append(home)
    seen: set[Path] = set()
    cands: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        for path in root.rglob("*"):
            if len(path.parts) - base_depth > max_depth:
                continue
            if any(sk in path.parts for sk in skip):
                continue
            if path.suffix.lower() not in (".csv", ".txt"):
                continue
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            cands.append(path)
        if cands:
            break
    if not cands:
        return None
    # ترتیب: نام طلا → اندازه‌ی بزرگ‌تر. بعد اعتبارسنجی واقعی.
    cands.sort(key=lambda c: (0 if ("xau" in c.name.lower() or "gold" in c.name.lower()) else 1,
                              -c.stat().st_size))
    for c in cands:
        if looks_like_candles(c):
            return c.resolve()
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="استودیوی موج — آفلاین، فقط خواندن، ORDERS=0")
    ap.add_argument("--csv", nargs="?", const="__auto__",
                    help="فایل CSV کندل. اگر مسیر ندهی، خودش نزدیک‌ترین CSV را پیدا می‌کند")
    ap.add_argument("--ticks", help="فایل JSONL تیک")
    ap.add_argument("--ticks-dir", help="دایرکتوری s1_ticks_<SYMBOL>_*.jsonl")
    ap.add_argument("--demo", action="store_true", help="داده‌ی ساختگی برای آزمون اپ")
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--risk", type=float, default=50.0)
    ap.add_argument("--usd-unit", type=float, default=10.0)
    ap.add_argument("--mult", type=float, default=DEFAULT_MULT)
    ap.add_argument("--window", type=float, default=DEFAULT_WINDOW)
    ap.add_argument("--min-move", type=float, default=DEFAULT_MIN_MOVE,
                    help="0 = کف خودکار از خود داده (پیشنهاد)")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8797)
    a = ap.parse_args()

    st = Studio(symbol=a.symbol, risk=a.risk, usd_unit=a.usd_unit,
                mult=a.mult, window=a.window, min_move=a.min_move)

    if a.demo:
        st.bars = demo_bars()
        st.source = "ساختگی (آزمون اپ)"
        st.synthetic = True
    elif a.csv:
        if a.csv == "__auto__":
            found = find_csv(Path.cwd())
            if not found:
                print("✗ هیچ CSV کندلی در این پوشه پیدا نکردم.", file=sys.stderr)
                print("  با --csv مسیرِ فایل را بده، یا --demo.", file=sys.stderr)
                return 2
            print(f"  خودکار پیدا شد: {found}")
            p = found
        else:
            p = Path(a.csv).expanduser()
        if not p.exists():
            # مسیر غلط تایپ شده؟ خودمان دنبال فایل بگردیم و پیشنهاد دهیم
            near = find_csv(Path.cwd())
            print(f"✗ فایل نیست: {p}", file=sys.stderr)
            if near:
                print(f"  ولی این پیدا شد: {near}", file=sys.stderr)
                print(f"  پس این را بزن:  python3 wave_studio.py --csv {near}", file=sys.stderr)
            else:
                print("  مسیر را از خروجی «ls -l» همان پوشه کپی کن.", file=sys.stderr)
            return 2
        bars, note = load_csv(p)
        if not bars:
            print("✗ از CSV کندلی خوانده نشد.", file=sys.stderr)
            return 2
        st.bars = bars
        st.source = f"{p.name} — {note}"
    elif a.ticks or a.ticks_dir:
        files: list[Path] = []
        if a.ticks:
            files = [Path(a.ticks).expanduser()]
        else:
            d = Path(a.ticks_dir).expanduser()
            files = sorted(d.glob(f"s1_ticks_{a.symbol}_*.jsonl*"))
            if not files:
                files = sorted(d.glob("*.jsonl*"))
        if not files:
            print("✗ فایل تیکی پیدا نشد.", file=sys.stderr)
            return 2
        ticks: list[dict] = []
        for fl in files:
            ticks.extend(load_jsonl_ticks(fl))
        if not ticks:
            print("✗ تیکی خوانده نشد.", file=sys.stderr)
            return 2
        st.bars = ticks_to_bars(ticks, 60)
        st.source = f"{len(files)} فایل تیک — {len(ticks):,} تیک"
    else:
        # بدون هیچ داده‌ای هم بالا می‌آید: صفحه می‌گوید «فایل CSV را باز کن»
        # و مالک با موس فایل را می‌دهد. دیگر هیچ مسیری در ترمینال لازم نیست.
        print("  داده‌ای داده نشد — صفحه را باز کن و «📂 باز کردن فایل CSV» را بزن.")

    if st.bars and len(st.bars) < 30:
        print(f"✗ فقط {len(st.bars)} کندل — کم است.", file=sys.stderr)
        return 2

    # کف دلاری: صفر یعنی «خودت از داده حساب کن». یک عدد ثابت سلیقه‌ای
    # (۱ دلار) در طلا هر نویزی را موج می‌کند و روزی ۱۴۷ موج می‌دهد.
    if st.min_move <= 0:
        st.auto_floor = True
        if st.bars:
            st.min_move = suggest_floor(st.bars, st.window, st.mult, 10.0)
        auto_floor = True
    else:
        auto_floor = False

    print("=" * 78)
    print(f"استودیوی موج   [{SCRIPT_VERSION}]   نماد {st.symbol}")
    print("=" * 78)
    print(f"  منبع:   {st.source}")
    if st.bars:
        t0 = datetime.fromtimestamp(st.bars[0]["ts"], tz=timezone.utc)
        t1 = datetime.fromtimestamp(st.bars[-1]["ts"], tz=timezone.utc)
        print(f"  کندل:   {len(st.bars):,}   {t0:%Y-%m-%d %H:%M} تا {t1:%Y-%m-%d %H:%M} UTC")
    print(f"  پارامتر موج: ضریب {st.mult} · پنجره {st.window:.0f}s · "
          f"کف {st.min_move} دلار{' (خودکار از داده)' if auto_floor else ''}")
    print(f"  تایم‌فریم نمایش: خودکار — از خام تا ۱ روز، بسته به بازه")
    print(f"  آدرس:   http://127.0.0.1:{a.port}")
    print("  ORDERS=0 — هیچ سفارشی نمی‌رود.")
    print()

    srv = ThreadingHTTPServer((a.host, a.port), make_handler(st))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  متوقف شد.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
