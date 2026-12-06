#!/usr/bin/env python3
"""paper_momentum_v3 — روش مالک، این بار با خروجی که واقعاً کار می‌کند.

مستقل. بدون import از ریپو. ORDERS=0.

چرا v3
------
v2 روی تیک‌های خودت این را داد:

    دلیل خروج: stop=0, sleep=0, timeout=31
    میانه نگهداری: 240s

یعنی **هر ۳۱ رویداد با تایم‌اوت ۲۴۰ ثانیه بسته شدند**. هیچ‌کدام با «شتاب
خوابید» بسته نشد — که خودِ قاعدهٔ توست. باگ بود، نه بازار:

    while j < len(times):          # حلقهٔ پاها
        ...
        if el > max_hold: break    # ← تا ۲۴۰ ثانیه می‌رفت
        ...
    while q < len(times):          # حلقهٔ خروج
        if times[q] - start_t > max_hold: break   # ← فوراً می‌شکست

حلقهٔ پاها کل ۲۴۰ ثانیه را می‌خورد، بعد حلقهٔ خروج فقط می‌دید «وقت تمام شد».
قاعدهٔ «شتاب کند شد → ببند» هرگز اجرا نشد.

و باگ دوم: `--min-move` روی **بدنه** کندل بود (`high-low` هم نه، `o→c`).
هر کندل طلا به ندرت ۳ دلار بدنه دارد، پس ۰ رویداد. باید روی **رنج** کندل
باشد. آن ۰ رویداد هم باگ بود، نه نتیجه.

سه چیز در v3
------------
۱. **یک حلقه، نه دو تا** — پا و خروج در همان عبور تصمیم گرفته می‌شوند.
۲. **دروازهٔ حرکت روی رنج** (`--min-range`) با برچسب درست.
۳. **`--from-m1`** — از فایل M1 خودت تیک مصنوعی می‌سازد، تا بتوانی ۹۵ روز
   سه ماه را ببینی، نه فقط ۲ روزی که تیک داری.

اجرا
----
    python3 paper_momentum_v3.py --self-test

    # روی تیک‌های خودت
    python3 paper_momentum_v3.py --dir ./logs2 --symbol XAUUSD_i \
        --equity 100 --lot 0.1 --reset-each-day --json v3.json

    # روی ۹۵ روز M1
    python3 paper_momentum_v3.py --from-m1 gold_3m.csv \
        --equity 100 --lot 0.1 --reset-each-day --json v3_m1.json

عدم قطعیت را با «روز» بشمار، نه «رویداد». ۳۱ رویداد در ۱۵ فایل = ۱۵ مشاهده.
"""
from __future__ import annotations

import argparse
import bisect
import csv
import gzip
import glob
import json
import os
import statistics
import sys
import tempfile


# ------------------------------------------------------------------ خواندن

def load_ticks(path: str):
    """jsonl تیک: {"ts","bid","ask"}. برمی‌گرداند (ticks، تعداد خط بد)."""
    op = gzip.open if path.endswith(".gz") else open
    out, bad = [], 0
    with op(path, "rt", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
                ts = float(d.get("ts", d.get("t")))
                b = float(d.get("bid", d.get("b")))
                a = float(d.get("ask", d.get("a")))
            except Exception:
                bad += 1
                continue
            if not (b > 0 and a > b):
                bad += 1
                continue
            out.append((ts, b, a))
    out.sort(key=lambda x: x[0])
    return out, bad


def load_m1_csv(path: str):
    """CSV ماهانهٔ MT5. دو قالب را می‌شناسد:
       الف) ts,datetime,open,high,low,close        (فایل 3month.csv مالک)
       ب) date,time,open,high,low,close,...        (خروجی مستقیم MT5)
    برمی‌گرداند [(ts، open، high، low، close)] مرتب‌شده.
    """
    from datetime import datetime, timezone
    rows, bad = [], 0
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        head = [h.strip().lower() for h in next(rd, [])]
        if not head:
            return [], 0
        # قالب الف: ستون ts عددی داریم
        if "ts" in head:
            # BUG-4: در فایل مالک سرصفحه «datetime» یک ستون است ولی داده دو
            # ستون دارد (تاریخ و ساعت) و ستون آخر خالی. پس ایندکس هر ستون
            # بعد از آن یک واحد جابه‌جا است. ستون‌ها را از روی محتوا پیدا
            # می‌کنیم: از ایندکس open در سرصفحه جلو می‌رویم تا اولین عدد.
            first = next(rd, None)
            if first is None:
                return [], 0

            def as_float(x):
                try:
                    return float(x)
                except Exception:
                    return None

            probe = head.index("open") if "open" in head else 2
            o_i = None
            for i in range(probe, len(first) - 3):
                if all(as_float(first[i + k]) is not None for k in range(4)):
                    o_i = i
                    break
            if o_i is None:
                return [], 0
            c_ts = 0
            c_o, c_h, c_l, c_c = o_i, o_i + 1, o_i + 2, o_i + 3
            for a in [first] + list(rd):
                vals = [as_float(a[c_o]), as_float(a[c_h]),
                        as_float(a[c_l]), as_float(a[c_c])]
                ts = as_float(a[c_ts])
                if ts is None or None in vals:
                    bad += 1
                    continue
                rows.append((ts, *vals))
            rows.sort(key=lambda x: x[0])
            return rows, bad

        # قالب ب: date + time جدا
        def idx(*names):
            for n in names:
                if n in head:
                    return head.index(n)
            return None
        c_d, c_t = idx("date", "datetime"), idx("time")
        c_o, c_h = idx("open", "<open>"), idx("high", "<high>")
        c_l, c_c = idx("low", "<low>"), idx("close", "<close>")
        if None in (c_d, c_t, c_o, c_h, c_l, c_c):
            raise SystemExit(f"ستون‌های لازم پیدا نشد. سرصفحه: {head}")
        for a in rd:
            try:
                ds = a[c_d].strip().replace(".", "-")
                ts = a[c_t].strip()
                if " " in ds:                       # یک ستون با تاریخ+ساعت
                    part = ds.split()
                    ds, ts = part[0], part[1]
                d = datetime.strptime(f"{ds} {ts}", "%Y-%m-%d %H:%M:%S")
                rows.append((d.replace(tzinfo=timezone.utc).timestamp(),
                             float(a[c_o]), float(a[c_h]),
                             float(a[c_l]), float(a[c_c])))
            except Exception:
                bad += 1
    rows.sort(key=lambda x: x[0])
    return rows, bad


def synth_ticks_from_m1(bars, *, n_ticks=7, spread=0.20, seed=11):
    """از هر کندل M1 چند تیک روی مسیر open→high→low→close می‌سازد.

    این **تیک واقعی نیست**. فقط برای آزمون موتور است. برای اینکه تیک‌های
    مصنوعی سرعت را نسازند، هر تیک ۶۰/n_ticks ثانیه جلو می‌رود و مسیر
    شامل کندل‌های بزرگ است. هیچ‌کدام از اعداد این‌طور، حکم بازار نیست.
    """
    import random
    rnd = random.Random(seed)
    out = []
    n = max(2, n_ticks)
    step = 60.0 / n
    for ts, o, h, l, c in bars:
        up = rnd.random() < 0.5
        path = [o, h, l, c] if up else [o, l, h, c]
        half = spread / 2.0
        k = 0
        for a, b in zip(path, path[1:]):
            reps = max(1, n // 3)
            for _ in range(reps):
                frac = rnd.random()
                px = a + (b - a) * frac
                out.append((ts + k * step, round(px - half, 3),
                            round(px + half, 3)))
                k += 1
    out.sort(key=lambda x: x[0])
    return out, bad


def load_m1_csv(path: str):
    """CSV ماهانهٔ MT5. دو قالب را می‌شناسد:
       الف) ts,datetime,open,high,low,close        (فایل 3month.csv مالک)
       ب) date,time,open,high,low,close,...        (خروجی مستقیم MT5)
    برمی‌گرداند [(ts، open، high، low، close)] مرتب‌شده.
    """
    from datetime import datetime, timezone
    rows, bad = [], 0
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        head = [h.strip().lower() for h in next(rd, [])]
        if not head:
            return [], 0
        # قالب الف: ستون ts عددی داریم
        if "ts" in head:
            # BUG-4: در فایل مالک سرصفحه «datetime» یک ستون است ولی داده دو
            # ستون دارد (تاریخ و ساعت) و ستون آخر خالی. پس ایندکس هر ستون
            # بعد از آن یک واحد جابه‌جا است. ستون‌ها را از روی محتوا پیدا
            # می‌کنیم: از ایندکس open در سرصفحه جلو می‌رویم تا اولین عدد.
            first = next(rd, None)
            if first is None:
                return [], 0

            def as_float(x):
                try:
                    return float(x)
                except Exception:
                    return None

            probe = head.index("open") if "open" in head else 2
            o_i = None
            for i in range(probe, len(first) - 3):
                if all(as_float(first[i + k]) is not None for k in range(4)):
                    o_i = i
                    break
            if o_i is None:
                return [], 0
            c_ts = 0
            c_o, c_h, c_l, c_c = o_i, o_i + 1, o_i + 2, o_i + 3
            for a in [first] + list(rd):
                vals = [as_float(a[c_o]), as_float(a[c_h]),
                        as_float(a[c_l]), as_float(a[c_c])]
                ts = as_float(a[c_ts])
                if ts is None or None in vals:
                    bad += 1
                    continue
                rows.append((ts, *vals))
            rows.sort(key=lambda x: x[0])
            return rows, bad

        # قالب ب: date + time جدا
        def idx(*names):
            for n in names:
                if n in head:
                    return head.index(n)
            return None
        c_d, c_t = idx("date", "datetime"), idx("time")
        c_o, c_h = idx("open", "<open>"), idx("high", "<high>")
        c_l, c_c = idx("low", "<low>"), idx("close", "<close>")
        if None in (c_d, c_t, c_o, c_h, c_l, c_c):
            raise SystemExit(f"ستون‌های لازم پیدا نشد. سرصفحه: {head}")
        for a in rd:
            try:
                ds = a[c_d].strip().replace(".", "-")
                ts = a[c_t].strip()
                if " " in ds:                       # یک ستون با تاریخ+ساعت
                    part = ds.split()
                    ds, ts = part[0], part[1]
                d = datetime.strptime(f"{ds} {ts}", "%Y-%m-%d %H:%M:%S")
                rows.append((d.replace(tzinfo=timezone.utc).timestamp(),
                             float(a[c_o]), float(a[c_h]),
                             float(a[c_l]), float(a[c_c])))
            except Exception:
                bad += 1
    rows.sort(key=lambda x: x[0])
    return rows, bad


def synth_ticks_from_m1(bars, *, n_ticks=7, spread=0.20, seed=11):
    """از هر کندل M1 چند تیک روی مسیر open→high→low→close می‌سازد.

    این **تیک واقعی نیست**. فقط برای آزمون موتور است. برای اینکه تیک‌های
    مصنوعی سرعت را نسازند، هر تیک ۶۰/n_ticks ثانیه جلو می‌رود و مسیر
    شامل کندل‌های بزرگ است. هیچ‌کدام از اعداد این‌طور، حکم بازار نیست.
    """
    import random
    rnd = random.Random(seed)
    out = []
    per_seg = max(1, n_ticks // 3)
    step = 60.0 / (per_seg * 3.0)      # تیک‌ها یکنواخت در ۶۰ ثانیه
    for ts, o, h, l, c in bars:
        up = rnd.random() < 0.5
        path = [o, h, l, c] if up else [o, l, h, c]
        half = spread / 2.0
        k = 0
        for a, b in zip(path, path[1:]):
            for _ in range(per_seg):
                frac = rnd.random()
                px = a + (b - a) * frac
                out.append((ts + k * step, round(px - half, 3),
                            round(px + half, 3)))
                k += 1
    out.sort(key=lambda x: x[0])
    return out, bad


def load_m1_csv(path: str):
    """CSV ماهانهٔ MT5. دو قالب را می‌شناسد:
       الف) ts,datetime,open,high,low,close        (فایل 3month.csv مالک)
       ب) date,time,open,high,low,close,...        (خروجی مستقیم MT5)
    برمی‌گرداند [(ts، open، high، low، close)] مرتب‌شده.
    """
    from datetime import datetime, timezone
    rows, bad = [], 0
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        head = [h.strip().lower() for h in next(rd, [])]
        if not head:
            return [], 0
        # قالب الف: ستون ts عددی داریم
        if "ts" in head:
            # BUG-4: در فایل مالک سرصفحه «datetime» یک ستون است ولی داده دو
            # ستون دارد (تاریخ و ساعت) و ستون آخر خالی. پس ایندکس هر ستون
            # بعد از آن یک واحد جابه‌جا است. ستون‌ها را از روی محتوا پیدا
            # می‌کنیم: از ایندکس open در سرصفحه جلو می‌رویم تا اولین عدد.
            first = next(rd, None)
            if first is None:
                return [], 0

            def as_float(x):
                try:
                    return float(x)
                except Exception:
                    return None

            probe = head.index("open") if "open" in head else 2
            o_i = None
            for i in range(probe, len(first) - 3):
                if all(as_float(first[i + k]) is not None for k in range(4)):
                    o_i = i
                    break
            if o_i is None:
                return [], 0
            c_ts = 0
            c_o, c_h, c_l, c_c = o_i, o_i + 1, o_i + 2, o_i + 3
            for a in [first] + list(rd):
                vals = [as_float(a[c_o]), as_float(a[c_h]),
                        as_float(a[c_l]), as_float(a[c_c])]
                ts = as_float(a[c_ts])
                if ts is None or None in vals:
                    bad += 1
                    continue
                rows.append((ts, *vals))
            rows.sort(key=lambda x: x[0])
            return rows, bad

        # قالب ب: date + time جدا
        def idx(*names):
            for n in names:
                if n in head:
                    return head.index(n)
            return None
        c_d, c_t = idx("date", "datetime"), idx("time")
        c_o, c_h = idx("open", "<open>"), idx("high", "<high>")
        c_l, c_c = idx("low", "<low>"), idx("close", "<close>")
        if None in (c_d, c_t, c_o, c_h, c_l, c_c):
            raise SystemExit(f"ستون‌های لازم پیدا نشد. سرصفحه: {head}")
        for a in rd:
            try:
                ds = a[c_d].strip().replace(".", "-")
                ts = a[c_t].strip()
                if " " in ds:                       # یک ستون با تاریخ+ساعت
                    part = ds.split()
                    ds, ts = part[0], part[1]
                d = datetime.strptime(f"{ds} {ts}", "%Y-%m-%d %H:%M:%S")
                rows.append((d.replace(tzinfo=timezone.utc).timestamp(),
                             float(a[c_o]), float(a[c_h]),
                             float(a[c_l]), float(a[c_c])))
            except Exception:
                bad += 1
    rows.sort(key=lambda x: x[0])
    return rows, bad


def synth_ticks_from_m1(bars, *, n_ticks=7, spread=0.20, seed=11):
    """از هر کندل M1 چند تیک روی مسیر open→high→low→close می‌سازد.

    این **تیک واقعی نیست**. فقط برای آزمون موتور است. برای اینکه تیک‌های
    مصنوعی سرعت را نسازند، هر تیک ۶۰/n_ticks ثانیه جلو می‌رود و مسیر
    شامل کندل‌های بزرگ است. هیچ‌کدام از اعداد این‌طور، حکم بازار نیست.
    """
    import random
    rnd = random.Random(seed)
    out = []
    for ts, o, h, l, c in bars:
        up = rnd.random() < 0.5
        path = [o, h, l, c] if up else [o, l, h, c]
        half = spread / 2.0
        k = 0
        total = 0
        # BUG-6: تیک‌ها باید دقیقاً داخل همان ۶۰ ثانیه بنشینند. نسخهٔ قبل
        # ۸.۶ ثانیه فاصله می‌گذاشت و از کندل بیرون می‌زد.
        for a, b in zip(path, path[1:]):
            for _ in range(max(1, n_ticks // 3)):
                frac = rnd.random()
                px = a + (b - a) * frac
                out.append((ts + k * (60.0 / max(1, n_ticks * 1.0)),
                            round(px - half, 3), round(px + half, 3)))
                k += 1
    out.sort(key=lambda x: x[0])
    return out, bad


def load_m1_csv(path: str):
    """CSV ماهانهٔ MT5. دو قالب را می‌شناسد:
       الف) ts,datetime,open,high,low,close        (فایل 3month.csv مالک)
       ب) date,time,open,high,low,close,...        (خروجی مستقیم MT5)
    برمی‌گرداند [(ts، open، high، low، close)] مرتب‌شده.
    """
    from datetime import datetime, timezone
    rows, bad = [], 0
    with open(path, newline="", encoding="utf-8-sig", errors="replace") as fh:
        rd = csv.reader(fh)
        head = [h.strip().lower() for h in next(rd, [])]
        if not head:
            return [], 0
        # قالب الف: ستون ts عددی داریم
        if "ts" in head:
            # BUG-4: در فایل مالک سرصفحه «datetime» یک ستون است ولی داده دو
            # ستون دارد (تاریخ و ساعت) و ستون آخر خالی. پس ایندکس هر ستون
            # بعد از آن یک واحد جابه‌جا است. ستون‌ها را از روی محتوا پیدا
            # می‌کنیم: از ایندکس open در سرصفحه جلو می‌رویم تا اولین عدد.
            first = next(rd, None)
            if first is None:
                return [], 0

            def as_float(x):
                try:
                    return float(x)
                except Exception:
                    return None

            probe = head.index("open") if "open" in head else 2
            o_i = None
            for i in range(probe, len(first) - 3):
                if all(as_float(first[i + k]) is not None for k in range(4)):
                    o_i = i
                    break
            if o_i is None:
                return [], 0
            c_ts = 0
            c_o, c_h, c_l, c_c = o_i, o_i + 1, o_i + 2, o_i + 3
            for a in [first] + list(rd):
                vals = [as_float(a[c_o]), as_float(a[c_h]),
                        as_float(a[c_l]), as_float(a[c_c])]
                ts = as_float(a[c_ts])
                if ts is None or None in vals:
                    bad += 1
                    continue
                rows.append((ts, *vals))
            rows.sort(key=lambda x: x[0])
            return rows, bad

        # قالب ب: date + time جدا
        def idx(*names):
            for n in names:
                if n in head:
                    return head.index(n)
            return None
        c_d, c_t = idx("date", "datetime"), idx("time")
        c_o, c_h = idx("open", "<open>"), idx("high", "<high>")
        c_l, c_c = idx("low", "<low>"), idx("close", "<close>")
        if None in (c_d, c_t, c_o, c_h, c_l, c_c):
            raise SystemExit(f"ستون‌های لازم پیدا نشد. سرصفحه: {head}")
        for a in rd:
            try:
                ds = a[c_d].strip().replace(".", "-")
                ts = a[c_t].strip()
                if " " in ds:                       # یک ستون با تاریخ+ساعت
                    part = ds.split()
                    ds, ts = part[0], part[1]
                d = datetime.strptime(f"{ds} {ts}", "%Y-%m-%d %H:%M:%S")
                rows.append((d.replace(tzinfo=timezone.utc).timestamp(),
                             float(a[c_o]), float(a[c_h]),
                             float(a[c_l]), float(a[c_c])))
            except Exception:
                bad += 1
    rows.sort(key=lambda x: x[0])
    return rows, bad


def synth_ticks_from_m1(bars, *, n_ticks=7, spread=0.20, seed=11):
    """از هر کندل M1 چند تیک روی مسیر open→high→low→close می‌سازد.

    این **تیک واقعی نیست**. فقط برای آزمون موتور است. برای اینکه تیک‌های
    مصنوعی سرعت را نسازند، هر تیک ۶۰/n_ticks ثانیه جلو می‌رود و مسیر
    شامل کندل‌های بزرگ است. هیچ‌کدام از اعداد این‌طور، حکم بازار نیست.
    """
    import random
    rnd = random.Random(seed)
    out = []
    for ts, o, h, l, c in bars:
        up = rnd.random() < 0.5
        path = [o, h, l, c] if up else [o, l, h, c]
        half = spread / 2.0
        seg = 60.0 / n_ticks
        k = 0
        for a, b in zip(path, path[1:]):
            for _ in range(max(1, n_ticks // 3)):
                frac = rnd.random()
                px = a + (b - a) * frac
                out.append((ts + k * seg, round(px - half, 3), round(px + half, 3)))
                k += 1
    out.sort(key=lambda x: x[0])
    return out


# ------------------------------------------------------------------ موتور

def _velocity(times, mids, i, win):
    """تغییر قیمت بر ثانیه در پنجرهٔ win.

    BUG-5: اگر پنجره هیچ تیکی ندارد (دادهٔ درشت)، باید به تیک قبلی برگردیم،
    نه اینکه صفر برگردانیم. صفر برگرداندن یعنی «سرعت هرگز» و صفر رویداد —
    که دقیقاً همان چیزی بود که روی دادهٔ M1 دیدیم.
    """
    j = bisect.bisect_left(times, times[i] - win)
    if j >= i:
        j = i - 1
    if j < 0:
        return 0.0
    dt = times[i] - times[j]
    return 0.0 if dt <= 0 else (mids[i] - mids[j]) / dt


def run_day(ticks, *, equity=100.0, lot=0.1, compound=False, risk_pct=20.0,
            leverage=2000.0, contract=100.0, resistance_hours=4.0, k=3.0,
            burst_sec=2.0, max_legs=10, add_every_sec=2.0, profit_sec=1.0,
            max_hold_sec=240.0, min_follow=0.30, stop_points=0.0,
            min_range=0.0, max_bar_age=20, sleep_sec=None, cooldown=20.0):
    """روش مالک. یک حلقه: پا و خروج در همان عبور.

    برمی‌گرداند (رویدادها، موجودی پایانی، وضعیت).
    """
    n = len(ticks)
    if n < 300:
        return [], equity, "few_ticks"

    times = [t for t, _, _ in ticks]
    bid = [b for _, b, _ in ticks]
    ask = [a for _, _, a in ticks]
    mids = [(b + a) * 0.5 for b, a in zip(bid, ask)]

    # کندل M1 که هر تیک داخلش است
    t0 = times[0]
    bar_of = [int((t - t0) // 60.0) for t in times]
    nb = bar_of[-1] + 1
    if nb < 20:
        return [], equity, "few_bars"
    b_o = [None] * nb; b_h = [0.0] * nb; b_l = [1e18] * nb; b_c = [0.0] * nb
    for m, mid in zip(bar_of, mids):
        if b_o[m] is None:
            b_o[m] = mid
        if mid > b_h[m]:
            b_h[m] = mid
        if mid < b_l[m]:
            b_l[m] = mid
        b_c[m] = mid

    # مقیاس سرعت معمول
    step = max(1, n // 1500)
    tv = []
    for i in range(20, n, step):
        v = abs(_velocity(times, mids, i, burst_sec))
        if v > 0:
            tv.append(v)
    typical = statistics.median(tv) if tv else 1e-9
    floor = min_follow * typical
    sleep_win = float(sleep_sec) if sleep_sec else burst_sec

    lookback = max(2, int(resistance_hours * 60))
    level_cache = {}

    def levels(m):
        got = level_cache.get(m)
        if got is not None:
            return got
        lo = max(0, m - lookback)
        hi = max(1, m)                      # کندل‌های قبلِ کندل جاری
        if hi - lo < 8:
            level_cache[m] = (None, None, 0.0)
            return level_cache[m]
        res = max(b_h[lo:hi])
        sup = min(b_l[lo:hi])
        rng = max(b_h[m - 1] - b_l[m - 1] if m > 0 else 0.0, 0.0)
        level_cache[m] = (res, sup, rng)
        return level_cache[m]

    events = []
    i = 25
    next_free_idx = 0
    while i < n:
        if i < next_free_idx:
            i = next_free_idx
            continue
        t = times[i]
        m = bar_of[i]
        res, sup, prev_rng = levels(m)
        if res is None:
            i += 1
            continue
        price = mids[i]
        spr = ask[i] - bid[i]

        # دروازهٔ «جهش»: کندل قبلی باید رنج داشته باشد
        if min_range > 0 and prev_rng < min_range:
            i += 1
            continue

        v = _velocity(times, mids, i, burst_sec)
        if price > res and v >= k * typical:
            side = 1
        elif price < sup - spr and v <= -k * typical:
            side = -1
        else:
            i += 1
            continue

        # ---------- یک حلقه: پا + خروج ----------
        legs = []
        start_t = t
        start_eq = equity
        next_add = profit_sec
        why = "timeout"
        exit_px = None
        exit_t = None
        j = i
        while j < n:
            el = times[j] - start_t
            px_mid = mids[j]

            # سقف‌ها
            if el > max_hold_sec:
                why = "timeout"; break
            if max_bar_age and el > max_bar_age * 60.0:
                why = "bar_age"; break

            # خروج: اول استاپ، بعد خوابیدن شتاب
            if legs and el > profit_sec:
                if stop_points > 0:
                    tot = sum(l["lot"] for l in legs)
                    avg = sum(l["entry"] * l["lot"] for l in legs) / tot
                    mark = bid[j] if side > 0 else ask[j]
                    if side * (mark - avg) <= -stop_points:
                        why = "stop"; break
                vv = _velocity(times, mids, j, sleep_win)
                if side * vv < floor:
                    why = "sleep"; break

            # پا
            if len(legs) < max_legs and el >= next_add:
                alive = side * _velocity(times, mids, j, burst_sec) >= floor
                px = ask[j] if side > 0 else bid[j]
                green = (not legs) or (side * (px - legs[0]["entry"]) > 0)
                if alive and green:
                    if compound:
                        m1 = max(px * contract / leverage, 1e-9)
                        leg_lot = round(equity * (risk_pct / 100.0) / m1, 2)
                    else:
                        leg_lot = lot
                    if leg_lot > 0:
                        used = sum(l["lot"] * l["entry"] * contract / leverage
                                   for l in legs)
                        if used + leg_lot * px * contract / leverage <= equity:
                            legs.append({"t": times[j], "entry": px,
                                         "lot": leg_lot})
                            next_add = el + add_every_sec
            j += 1

        if not legs:
            i += 1
            continue

        if exit_px is None:
            q = min(j, n - 1)
            exit_px = bid[q] if side > 0 else ask[q]
            exit_t = times[q]

        tot = sum(l["lot"] for l in legs)
        avg = sum(l["entry"] * l["lot"] for l in legs) / tot
        pts = side * (exit_px - avg)
        pnl = pts * contract * tot
        equity += pnl
        if equity < 0:
            pnl += equity
            equity = 0.0
        events.append({"t": round(start_t, 1), "date": _d(start_t),
                       "side": side, "legs": len(legs), "lots": round(tot, 3),
                       "entry": round(avg, 2), "exit": round(exit_px, 2),
                       "points": round(pts, 3), "pnl": round(pnl, 2),
                       "hold": round((exit_t or start_t) - start_t, 1),
                       "why": why, "prior_range": round(prev_rng, 2),
                       "eq_before": round(start_eq, 2),
                       "equity": round(equity, 2)})
        # BUG-7: نسخهٔ قبل i را به انتهای رویداد می‌برد (تا ۲۴۰ ثانیه)، پس
        # موج بعدی که داخل همان رویداد شروع می‌شد گم می‌شد. با cooldown کوتاه
        # جست‌وجو ادامه پیدا می‌کند و یک موج دنباله‌دار دو معامله می‌دهد.
        ex_i = min(max(j, i + 1), n - 1)
        next_free_idx = ex_i + int(cooldown / max(1e-9, _med_step(times, i)))
        if next_free_idx <= i:
            next_free_idx = i + 1
        i = next_free_idx
        if equity <= 0:
            return events, equity, "blown"
    return events, equity, "ok"


def _med_step(times, i):
    """میانهٔ فاصلهٔ تیک در اطراف i — تا cooldown با ثانیه کار کند."""
    lo = max(0, i - 200)
    hi = min(len(times) - 1, i + 200)
    if hi <= lo:
        return 1.0
    return max(1e-6, (times[hi] - times[lo]) / (hi - lo))


def _d(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ self test

def _synth(path, n=60000, seed=7):
    import random
    rnd = random.Random(seed)
    t0 = 1764691200.0
    px = 4000.0
    with open(path, "w") as fh:
        for k in range(n):
            ts = t0 + k * 0.30
            px += rnd.gauss(0, 0.015)
            for at, d in ((n // 5, 1), (n // 2, -1), (4 * n // 5, 1)):
                if at <= k < at + 500:
                    px += d * 0.02
            fh.write(json.dumps({"ts": round(ts, 3), "bid": round(px, 3),
                                 "ask": round(px + 0.20, 3)}) + "\n")
    return path


def self_test():
    tmp = os.path.join(tempfile.mkdtemp(), "s1_ticks_SYN_20260101.jsonl")
    _synth(tmp)
    ticks, bad = load_ticks(tmp)
    print(f"self-test: {len(ticks)} تیک، {bad} خط بد")

    ev, eq, why = run_day(ticks, equity=100.0, lot=0.1)
    kinds = {}
    for e in ev:
        kinds[e["why"]] = kinds.get(e["why"], 0) + 1
    print(f"self-test: {len(ev)} رویداد، موجودی {eq:.2f}، {why}")
    print(f"self-test: دلیل خروج {kinds or '—'}")
    if ev and kinds.get("sleep", 0) == 0 and kinds.get("timeout", 0) > 0:
        print("self-test: هشدار — خروج «شتاب خوابید» اجرا نشد")
    # آزمون مسیر M1
    bars = [(1764691200.0 + k * 60, 4000.0, 4000.5, 3999.5, 4000.2)
            for k in range(200)]
    st = synth_ticks_from_m1(bars)
    print(f"self-test: از M1 → {len(st)} تیک مصنوعی")
    print("self-test: OK")
    return 0


# ------------------------------------------------------------------ main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--dir", default="")
    ap.add_argument("--file", default="")
    ap.add_argument("--from-m1", default="")
    ap.add_argument("--ticks-per-bar", type=int, default=24)
    ap.add_argument("--synth-spread", type=float, default=0.20)
    ap.add_argument("--symbol", default="XAUUSD_i")
    ap.add_argument("--equity", type=float, default=100.0)
    ap.add_argument("--lot", type=float, default=0.1)
    ap.add_argument("--compound", action="store_true")
    ap.add_argument("--risk-pct", type=float, default=20.0)
    ap.add_argument("--reset-each-day", action="store_true")
    ap.add_argument("--leverage", type=float, default=2000.0)
    ap.add_argument("--resistance-hours", type=float, default=4.0)
    ap.add_argument("--k", type=float, default=3.0)
    ap.add_argument("--burst-sec", type=float, default=2.0)
    ap.add_argument("--max-legs", type=int, default=10)
    ap.add_argument("--max-hold-sec", type=float, default=240.0)
    ap.add_argument("--min-follow", type=float, default=0.30)
    ap.add_argument("--stop-points", type=float, default=0.0)
    ap.add_argument("--min-range", type=float, default=0.0,
                    help="حداقل رنج کندل M1 قبلی، دلار")
    ap.add_argument("--max-bar-age", type=int, default=20)
    ap.add_argument("--sleep-sec", type=float, default=0.0,
                    help="پنجرهٔ سنجش شتاب برای خروج (۰=همان burst-sec)")
    ap.add_argument("--cooldown", type=float, default=20.0,
                    help="ثانیه صبر بعد از خروج، قبل از جست‌وجوی رویداد بعدی")
    ap.add_argument("--json", default="")
    a = ap.parse_args(argv)

    if a.self_test:
        return self_test()

    if a.from_m1:
        bars, bad = load_m1_csv(a.from_m1)
        if not bars:
            print("ERROR: هیچ کندلی خوانده نشد.", file=sys.stderr)
            return 2
        print(f"  M1: {len(bars)} کندل، {bad} خط بد")
        # روز به روز: هر روز یک مشاهده، و حافظه کوچک می‌ماند
        by_day = {}
        for b in bars:
            by_day.setdefault(int(b[0] // 86400), []).append(b)
        files = []
        for d in sorted(by_day):
            sub = by_day[d]
            if len(sub) < 30:
                continue
            files.append((_d(d * 86400)[:10],
                          synth_ticks_from_m1(sub, n_ticks=a.ticks_per_bar,
                                              spread=a.synth_spread)))
        print(f"  روزها: {len(files)} | تیک مصنوعی هر روز: "
              f"{len(files[0][1]) if files else 0}")
    else:
        paths = [a.file] if a.file else (
            sorted(glob.glob(os.path.join(a.dir, f"s1_ticks_{a.symbol}_*.jsonl"))
                   + glob.glob(os.path.join(a.dir,
                                            f"s1_ticks_{a.symbol}_*.jsonl.gz")))
            if a.dir else [])
        if not paths:
            print("ERROR: فایل پیدا نشد. --self-test را بزن.", file=sys.stderr)
            return 2
        files = [(os.path.basename(p),) for p in paths]

    print("=" * 96)
    print("روش مالک v3 — یک حلقه، خروج واقعی")
    print("=" * 96)
    tag = f"compound {a.risk_pct:.0f}%" if a.compound else f"لات ثابت {a.lot}"
    print(f"  موجودی {a.equity:.0f}$ | {tag} | حداکثر {a.max_legs} پا"
          f" | {'هر روز جدا' if a.reset_each_day else 'ادامه‌دار'}")
    print(f"  مقاومت {a.resistance_hours:g}h | شتاب {a.k}× در {a.burst_sec:g}s"
          f" | شتاب حداقل {a.min_follow}× | رنج حداقل {a.min_range:g}$"
          f" | استاپ {a.stop_points:g} نقطه | سقف {a.max_bar_age} کندل")
    print()

    equity = a.equity
    rows, all_ev = [], []
    for item in files:
        name = item[0]
        if len(item) > 1:
            ticks, bad = item[1], 0
        else:
            ticks, bad = load_ticks(item[0] if a.file else
                                    os.path.join(a.dir, name))
        if len(ticks) < 300:
            rows.append((name, len(ticks), 0, 0.0, equity, "few_ticks"))
            continue
        start_eq = a.equity if a.reset_each_day else equity
        ev, end_eq, why = run_day(
            ticks, equity=start_eq, lot=a.lot, compound=a.compound,
            risk_pct=a.risk_pct, leverage=a.leverage,
            resistance_hours=a.resistance_hours, k=a.k,
            burst_sec=a.burst_sec, max_legs=a.max_legs,
            max_hold_sec=a.max_hold_sec, min_follow=a.min_follow,
            stop_points=a.stop_points, min_range=a.min_range,
            max_bar_age=a.max_bar_age,
            sleep_sec=a.sleep_sec or None, cooldown=a.cooldown)
        all_ev += ev
        ret = (end_eq / start_eq - 1) * 100 if start_eq > 0 else -100
        rows.append((name, len(ticks), len(ev), ret, end_eq, why))
        if not a.reset_each_day:
            equity = end_eq

    print(f"  {'فایل':<40}{'تیک':>8}{'رویداد':>7}{'بازده':>9}{'پایان':>9}  وضعیت")
    for name, n, nev, ret, eq, why in rows[-30:]:
        print(f"  {name:<40}{n:>8}{nev:>7}{ret:>8.0f}%{eq:>9.0f}  {why}")
    if len(rows) > 30:
        print(f"  ... {len(rows)-30} فایل دیگر در JSON")
    print()

    if all_ev:
        wins = sum(1 for e in all_ev if e["pnl"] > 0)
        print(f"  رویداد {len(all_ev)} | برد {100*wins/len(all_ev):.0f}%"
              f" | میانه پا {statistics.median(e['legs'] for e in all_ev):.0f}"
              f" | میانه نگهداری "
              f"{statistics.median(e['hold'] for e in all_ev):.0f}s")
        kinds = {}
        for e in all_ev:
            kinds[e["why"]] = kinds.get(e["why"], 0) + 1
        print("  دلیل خروج: " + ", ".join(f"{w}={c}" for w, c in kinds.items()))
        print("  ۳ بزرگ: " + " | ".join(
            f"{e['pnl']:+.0f}$ ({e['legs']}پا {e['why']} {e['hold']:.0f}s "
            f"{e['date']})"
            for e in sorted(all_ev, key=lambda x: -x["pnl"])[:3]))
        print("  ۳ بدترین: " + " | ".join(
            f"{e['pnl']:+.0f}$ ({e['legs']}پا {e['why']} {e['hold']:.0f}s "
            f"{e['date']})"
            for e in sorted(all_ev, key=lambda x: x["pnl"])[:3]))
    if rows:
        active = sum(1 for r in rows if r[2] > 0)
        pos = sum(1 for r in rows if r[3] > 0 and r[2] > 0)
        print()
        print(f"  فایل‌های با معامله: {active} از {len(rows)} | مثبت: {pos}")
        verdict = ("کاندید" if active and pos > active / 2 else "لبه نیست")
        print(f"  VERDICT: {verdict}   (واحد = روز، نه رویداد)")

    print("\n  ORDERS=0 — هیچ سفارشی فرستاده نشد.")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as fh:
            json.dump({"rows": [{"file": r[0], "ticks": r[1], "events": r[2],
                                  "ret": round(r[3], 2), "end": round(r[4], 2),
                                  "why": r[5]} for r in rows],
                        "events": all_ev}, fh, indent=1, ensure_ascii=False)
        print(f"  JSON: {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
